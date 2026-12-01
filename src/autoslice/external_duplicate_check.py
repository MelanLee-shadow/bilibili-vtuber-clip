"""Public, credential-free clip comparison. Only positive complete proof blocks.

No login, video download, publication, or queue integration is performed here.
When captions are unavailable, only the public audio representation is temporarily
downloaded and transcribed by the existing free ASR client, then deleted.
Caption differences alone are not proof of extra video: absent/edited captions,
ambiguous repeated dialogue, speed changes and uncertain timing stay UNKNOWN.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import datetime as dt
from difflib import SequenceMatcher
import hashlib
import html
import json
import math
import os
import importlib
import statistics
from pathlib import Path
import re
import signal
import subprocess
import time
import tempfile
from typing import Iterator, Literal, TypeAlias, cast
import unicodedata
import urllib.parse
from zoneinfo import ZoneInfo

from src.autoslice.acoustic_pinyin import text_pinyin_tokens
from src.autoslice.bilibili_wbi import signed_params
from src.autoslice.chat_event_timing import recording_start_epoch_ms
from src.autoslice.community_comment_discovery import fetch_wbi_mixin_key
from src.autoslice.timely_term_crawler import BILIBILI_USER_AGENT, WHOLE_RANGE, BoundedHttpClient, CrawlError

Json: TypeAlias = 'None | bool | int | float | str | list[Json] | dict[str, Json]'
JsonMap: TypeAlias = dict[str, Json]
Decision: TypeAlias = Literal['FULL_DUPLICATE', 'HAS_EXTRA', 'NONE_FOUND', 'UNKNOWN']
API = 'https://api.bilibili.com'
_BVID = re.compile(r'BV[0-9A-Za-z]{10}\Z')
_TIME = re.compile(r'(\d{2,}):(\d{2}):(\d{2})[,.](\d{3})')
MAX_EXTERNAL_SPEED = 1.5
DURATION_MARGIN_SECONDS = 3.0
SENTENCE_CHARACTER_COVERAGE = 0.8
FULL_CHARACTER_COVERAGE = 0.9
MIN_INFORMATIVE_CHARACTERS = 6
MAX_SUBSTITUTION_RUN = 2
# A video this long is a stream recording or a day's compilation, not a clip of the moment: not transcribed, never "covers".
LONGEST_CLIP_SECONDS = 1800.0
# Timeline evidence for a clip someone edited (N8: on 11-24 another uploader cut 17 s out of the middle of the
# moment we clipped, so no single offset fits and the clip stayed UNKNOWN).  The same free ASR on the same speech lines up sentence by
# sentence at one offset; a cut or an insertion shows as a jump of that offset.  A run is at least MIN_RUN_SENTENCES
# consecutive found sentences whose offsets agree within RUN_OFFSET_TOLERANCE_SECONDS (ASR sentence timing, both sides).
RUN_OFFSET_TOLERANCE_SECONDS = 1.0
MIN_RUN_SENTENCES = 3
# With no run at all, the external clip holds none of our speech - if ours has this many sentences to be found, no more
# than a stray few of them were found at all, and the external transcript is not near empty.  Found sentences that line up
# at no single offset (a clip played faster, or with a cut between every sentence) are not absence: they stay UNKNOWN.
# Calibrated on the 140 saved comparisons of 11-21..11-25: where the clip held none of ours, at most 6.4 % of our sentences
# were found (common phrases) and the sparsest transcript, a song clip, had 1.03 characters a second.
MIN_SENTENCES_FOR_ABSENCE = 10
MAX_STRAY_FOUND_RATIO = 0.1
MIN_EXTERNAL_CHARACTERS_PER_SECOND = 1.0
SCHEMA_VERSION = 'external-duplicate-check.v2'   # v2: NONE_FOUND, overlap, unknown_reasons, timeline_runs, outside_sentences


def duration_evidence(own_duration: float, external_duration: float) -> JsonMap:
    """H62 operational bound, conditional on the documented 1.5x speed cap."""
    if not all(math.isfinite(v) and v > 0 for v in (own_duration, external_duration)):
        raise ValueError('invalid media duration')
    capacity = external_duration * MAX_EXTERNAL_SPEED + DURATION_MARGIN_SECONDS
    return {'max_external_speed': MAX_EXTERNAL_SPEED, 'margin_seconds': DURATION_MARGIN_SECONDS,
            'external_capacity_seconds': capacity,
            'extra_seconds_lower_bound': max(0.0, own_duration - capacity),
            'proves_extra': own_duration > capacity + 0.001,
            'assumption': 'external edit speed <= 1.5x; not an unrestricted content proof'}


# Each free recogniser gets this long, waiting out its rate limit included, for one part's audio; then the next one is tried.
# A throttled bcut otherwise holds the part for up to RATE_LIMIT_BUDGET_S per request (11-30: three clips' parts each sat in
# it for the whole 900 s of a round while jianying, never reached, answers in seconds).  Observed answers: 6-14 s, 113 s
# after a throttle.
RECOGNISER_SECONDS = 120.0


class PublicAudioASR:
    """Bounded audio-only download; retain receipts/transcript, never media bytes."""

    def __init__(self, *, work_dir: Path | None = None, evidence_dir: Path | None = None) -> None:
        self.work_dir = work_dir
        self.evidence_dir = evidence_dir
        self.cache: dict[tuple[str, int], tuple[list[Cue], JsonMap]] = {}

    def transcribe(self, api: PublicBilibili, bvid: str, cid: int) -> tuple[list[Cue], JsonMap]:
        cache_key = (bvid, cid)
        if cache_key in self.cache:
            return self.cache[cache_key]
        receipt: JsonMap = {'bvid': bvid, 'cid': cid, 'status': 'UNKNOWN', 'temporary_audio_deleted': True}
        temporary_path: Path | None = None
        cues: list[Cue] = []
        free_asr = importlib.import_module('scripts.free_asr_client')
        try:
            url = api.audio_url(bvid, cid)
            receipt['url'] = url
            # The transport checks the Referer header for safety only (not against
            # the host allowlist). audio_url has already constrained the media endpoint to the CDN.
            client = BoundedHttpClient(allowed_hosts=frozenset({'bilivideo.com', 'bilivideo.cn', 'bilibili.com'}),
                                       max_requests=1, max_response_bytes=32 * 1024 * 1024,
                                       timeout_seconds=60, now=api.now)
            response = client.fetch(url, headers={'User-Agent': BILIBILI_USER_AGENT, 'Range': WHOLE_RANGE,
                                                  'Referer': f'https://www.bilibili.com/video/{bvid}/'})
            sound = response.body
            if response.stale or not sound:
                raise CrawlError('EMPTY_OR_STALE_PUBLIC_AUDIO')
            receipt.update({'size_bytes': len(sound), 'sha256': hashlib.sha256(sound).hexdigest(),
                            'content_type': response.content_type, 'fetched_at': response.fetched_at.isoformat()})
            if self.work_dir is not None:
                self.work_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='external-audio-', dir=self.work_dir) as temporary:
                temporary_path = Path(temporary)
                media = Path(temporary) / 'audio.m4s'
                media.write_bytes(sound)
                # Pipe conversion output: ffmpeg has no network input or retained MP3.
                converted = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                                            '-protocol_whitelist', 'file,pipe', '-i', str(media), '-vn',
                                            '-ac', '1', '-ar', '16000', '-c:a', 'libmp3lame', '-b:a', '64k',
                                            '-f', 'mp3', 'pipe:1'], capture_output=True, check=True, timeout=120).stdout
                receipt['asr_input_sha256'] = hashlib.sha256(converted).hexdigest()
                # Existing auto chain is bcut first, then jianying; no credentials.
                result = obj(cast(Json, free_asr.transcribe(converted, 'auto', poll_timeout=180, budget_s=RECOGNISER_SECONDS,
                                                          log=lambda _message: None)), 'ASR result')
                utterances = result.get('utterances')
                if not isinstance(utterances, list):
                    raise ValueError('ASR utterances unavailable')
                cues = []
                for value in utterances:
                    segment = obj(value, 'ASR segment')
                    cues.append(Cue(number(segment.get('start_time')) / 1000,
                                    number(segment.get('end_time')) / 1000, string(segment.get('transcript'))))
                validate_cues(cues)
                receipt.update({'status': 'TRANSCRIBED', 'provider': result.get('provider'),
                                'elapsed_s': result.get('elapsed_s'), 'utterances': utterances})
        except free_asr.AsrBudgetExhausted as exc:
            # Neither recogniser answered in its time: not a finding about this clip, so not an UNKNOWN verdict either.
            cues = []
            receipt.update({'status': 'UNFINISHED', 'reason': f'AUDIO_ASR_TIME_LIMIT: {exc}'})
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            cues = []
            receipt['reason'] = f'AUDIO_ASR_FAILED: {type(exc).__name__}: {exc}'
        finally:
            deleted = temporary_path is None or not temporary_path.exists()
            receipt['temporary_audio_deleted'] = deleted
            if not deleted:
                cues = []
                receipt.update({'status': 'UNKNOWN', 'reason': 'TEMPORARY_AUDIO_CLEANUP_FAILED'})
        if self.evidence_dir is not None:
            self.evidence_dir.mkdir(parents=True, exist_ok=True)
            (self.evidence_dir / f'{bvid}-{cid}.json').write_text(
                json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        self.cache[cache_key] = (cues, receipt)
        return cues, receipt


def plain(value: str) -> str:
    return html.unescape(re.sub(r'<[^>]*>', '', value)).strip()


def key(value: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKC', plain(value)).casefold()
                   if unicodedata.category(c)[0] in {'L', 'N'})


def obj(value: Json, label: str) -> JsonMap:
    if not isinstance(value, dict):
        raise ValueError(f'{label}: expected object')
    return value


def number(value: Json) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('expected finite number')
    return float(value)


def string(value: Json) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError('expected nonempty string')
    return value


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str

    def __post_init__(self) -> None:
        if not math.isfinite(self.start) or not math.isfinite(self.end) or self.start < 0 or self.end <= self.start:
            raise ValueError('invalid subtitle time')
        if not self.text.strip():
            raise ValueError('empty subtitle text')


def parse_srt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    for block in re.split(r'\n\s*\n', text.replace('\r\n', '\n').strip().lstrip('\ufeff')):
        lines = block.splitlines()
        if not lines:
            continue
        if lines[0].strip().isdigit():
            lines = lines[1:]
        if not lines or '-->' not in lines[0] or len(lines) < 2:
            raise ValueError('invalid SRT block')
        times = _TIME.findall(lines[0])
        if len(times) != 2:
            raise ValueError('invalid SRT timestamp')
        seconds = [int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000 for h, m, s, ms in times]
        cues.append(Cue(seconds[0], seconds[1], plain(' '.join(lines[1:]))))
    validate_cues(cues)
    return cues


def validate_cues(cues: list[Cue]) -> None:
    if not cues or len(cues) > 5000 or sum(len(c.text) for c in cues) > 60000:
        raise ValueError('empty or oversized subtitle track')
    if any(a.start > b.start for a, b in zip(cues, cues[1:])):
        raise ValueError('subtitle track is not ordered')


@dataclass(frozen=True)
class Package:
    candidate_id: str
    recording_date: dt.date
    participants: tuple[tuple[str, ...], ...]
    source_intervals: tuple[JsonMap, ...]
    duration_seconds: float
    cues: tuple[Cue, ...]
    subtitle_sha256: str
    subtitle_stage: Literal['final', 'source_preview']
    own_uploader_mids: tuple[int, ...]
    search_terms: tuple[str, ...] = ()


def load_package(path: Path) -> Package:
    data = obj(cast(Json, json.loads(path.read_text(encoding='utf-8'))), 'package')
    groups = data.get('participants')
    if not isinstance(groups, list) or len(groups) < 1:
        raise ValueError('participants must contain streamer and any guests, each with aliases')
    participants = []
    for group in groups:
        if not isinstance(group, list) or not group:
            raise ValueError('each participant needs at least one name')
        participants.append(tuple(string(v) for v in group))
    intervals = data.get('source_intervals')
    if not isinstance(intervals, list) or not intervals:
        raise ValueError('source_intervals required')
    sources = []
    for value in intervals:
        interval = obj(value, 'source interval')
        string(interval.get('recording'))
        if not 0 <= number(interval.get('start_seconds')) < number(interval.get('end_seconds')):
            raise ValueError('invalid source interval')
        sources.append(interval)
    duration = number(data.get('duration_seconds'))
    if duration <= 0:
        raise ValueError('duration_seconds must be positive')
    srt_path = path.parent / string(data.get('srt'))
    raw = srt_path.read_bytes()
    cues = parse_srt(raw.decode('utf-8-sig'))
    if max(c.end for c in cues) > duration + 0.001:
        raise ValueError('SRT extends beyond package duration')
    stage = data.get('subtitle_stage', 'final')
    if stage not in ('final', 'source_preview'):
        raise ValueError('unknown subtitle_stage')
    mids = data.get('own_uploader_mids', [])
    if not isinstance(mids, list) or any(type(mid) is not int or mid <= 0 for mid in mids):
        raise ValueError('own_uploader_mids must be positive integers')
    terms = data.get('search_terms', [])
    if not isinstance(terms, list):
        raise ValueError('search_terms must be a list')
    return Package(string(data.get('candidate_id')), dt.date.fromisoformat(string(data.get('recording_date'))),
                   tuple(participants), tuple(sources), duration, tuple(cues), hashlib.sha256(raw).hexdigest(),
                   cast(Literal['final', 'source_preview'], stage), tuple(cast(int, mid) for mid in mids),
                   tuple(string(term) for term in terms))


@dataclass(frozen=True)
class SentenceAlignment:
    sentence: Cue
    matched_characters: int
    substituted_characters: int
    unmapped_characters: int
    coverage_ratio: float
    covered: bool
    external_start_seconds: float | None
    external_end_seconds: float | None


@dataclass(frozen=True)
class TimelineRun:
    """Consecutive own sentences found in the external track at one offset (external time = own time + offset)."""
    own_start: float
    own_end: float
    offset_seconds: float
    sentences: int


@dataclass(frozen=True)
class Comparison:
    decision: Decision
    reason: str
    covered_sentences: int
    total_sentences: int
    coverage_ratio: float
    extra_sentences: tuple[Cue, ...] = ()
    unmatched_sentences: tuple[Cue, ...] = ()
    extra_seconds: float = 0.0
    offset_range_seconds: tuple[float, ...] = ()
    character_coverage_ratio: float = 0.0
    sentence_alignments: tuple[SentenceAlignment, ...] = ()
    unmatched_seconds: float = 0.0
    timeline_runs: tuple[TimelineRun, ...] = ()
    shared_seconds: float = 0.0          # own seconds inside the runs: speech the external clip also has
    outside_sentences: tuple[Cue, ...] = ()   # own sentences outside every run (not shown to be in the external clip)
    outside_seconds: float = 0.0


def _compare_exact(own: tuple[Cue, ...], own_duration: float, external: list[Cue], external_duration: float) -> Comparison:
    """Compare one track at a time; never combine different external clips.

    Exact normalized characters handle different caption line breaks. Distinct
    informative anchors establish a constant offset at shared cue boundaries.
    FULL requires exact millisecond timing and containment of the *whole* media
    interval, including uncaptioned margins. Missing text inside an aligned
    external interval is uncertain, not evidence of extra video.
    """
    validate_cues(list(own))
    validate_cues(external)
    if own_duration < max(c.end for c in own) or external_duration < max(c.end for c in external):
        raise ValueError('caption exceeds media duration')
    own_keys = [key(c.text) for c in own]
    ext_keys = [key(c.text) for c in external]
    a, b = ''.join(own_keys), ''.join(ext_keys)
    total = len(own)
    if not a or not b:
        return Comparison('UNKNOWN', 'NO_LEXICAL_CONTENT', 0, total, 0)
    ext_starts, ext_ends = {}, {}
    pos = 0
    for cue, text in zip(external, ext_keys):
        if text:
            ext_starts[pos] = cue.start
            pos += len(text)
            ext_ends[pos] = cue.end
    full_pos = b.find(a)
    if full_pos >= 0:
        if b.find(a, full_pos + 1) >= 0:
            return Comparison('UNKNOWN', 'AMBIGUOUS_REPEATED_DIALOGUE', 0, total, 0)
        mapping = {i: i + full_pos for i in range(len(a))}
    else:
        mapping = {block.a + i: block.b + i
                   for block in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
                   for i in range(block.size)}
    covered, unmatched, anchors, informative = [], [], [], set()
    pos = 0
    for cue, text in zip(own, own_keys):
        end = pos + len(text)
        start_ext = mapping.get(pos)
        matches = bool(text) and start_ext is not None and all(mapping.get(i) == start_ext + i - pos for i in range(pos, end))
        if matches and start_ext is not None:
            covered.append(cue)
            if start_ext in ext_starts:
                anchors.append(ext_starts[start_ext] - cue.start)
            if start_ext + len(text) in ext_ends:
                anchors.append(ext_ends[start_ext + len(text)] - cue.end)
            if len(text) >= 6 and b.count(text) == 1 and a.count(text) == 1:
                informative.add(text)
        else:
            unmatched.append(cue)
        pos = end
    ratio = len(covered) / total
    common = (len(covered), total, ratio)
    if len(informative) < 2 or len(anchors) < 2:
        return Comparison('UNKNOWN', 'INSUFFICIENT_UNIQUE_TIMING_ANCHORS', *common, unmatched_sentences=tuple(unmatched))
    low, high = min(anchors), max(anchors)
    offsets = (round(low, 6), round(high, 6))
    if high - low > 0.25:
        return Comparison('UNKNOWN', 'EDITED_OR_INCONSISTENT_TIMELINE', *common,
                          unmatched_sentences=tuple(unmatched), offset_range_seconds=offsets)
    extra_seconds = max(0.0, -high) + max(0.0, own_duration + low - external_duration)
    extra = tuple(c for c in unmatched if c.end + high <= 0 or c.start + low >= external_duration)
    if extra_seconds > 0.001 or extra:
        return Comparison('HAS_EXTRA', 'ALIGNED_MEDIA_EXTENDS_BEYOND_EXTERNAL', *common, extra,
                          tuple(unmatched), round(extra_seconds, 6), offsets)
    if not unmatched and full_pos >= 0 and high - low < 0.000001 and low >= 0 and high + own_duration <= external_duration + 0.000001:
        return Comparison('FULL_DUPLICATE', 'ALL_SENTENCES_AND_WHOLE_INTERVAL_COVERED', *common,
                          offset_range_seconds=offsets)
    return Comparison('UNKNOWN', 'CAPTION_DIFFERENCE_OR_BOUNDARY_UNCERTAINTY', *common,
                      unmatched_sentences=tuple(unmatched), offset_range_seconds=offsets)


def _character_mapping(a: str, b: str) -> tuple[dict[int, int], set[int]]:
    """One monotone, one-to-one mapping; short replacements need exact context.

    No phonetic dictionary rewrites the evidence. An isolated ASR homophone or
    similar glyph is tolerated as a substitution, with its original text kept.
    Insertions/deletions remain unmapped and cannot support complete proof.
    """
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    opcodes = matcher.get_opcodes()
    mapping: dict[int, int] = {}
    substituted: set[int] = set()
    for index, (kind, i, end, j, stop) in enumerate(opcodes):
        if kind == 'equal':
            mapping.update((p, j + p - i) for p in range(i, end))
        elif kind == 'replace' and 0 < end - i == stop - j <= MAX_SUBSTITUTION_RUN:
            left = opcodes[index - 1] if index else None
            right = opcodes[index + 1] if index + 1 < len(opcodes) else None
            context = sum(op[2] - op[1] for op in (left, right) if op is not None and op[0] == 'equal')
            if context >= MIN_INFORMATIVE_CHARACTERS:
                mapping.update((p, j + p - i) for p in range(i, end))
                substituted.update(range(i, end))
    return mapping, substituted


def _cue_seconds(cues: list[Cue]) -> float:
    """Duration of the union, so overlapping subtitles are not double counted."""
    seconds, end = 0.0, 0.0
    for cue in cues:
        seconds += max(0.0, cue.end - max(end, cue.start))
        end = max(end, cue.end)
    return round(seconds, 6)


def _char_times(cues: list[Cue] | tuple[Cue, ...], keys: list[str]) -> list[float]:
    """Each normalized character's time, spread evenly over its cue (ASR gives times per sentence, not per character)."""
    times: list[float] = []
    for cue, text in zip(cues, keys):
        step = (cue.end - cue.start) / len(text) if text else 0.0
        times.extend(cue.start + i * step for i in range(len(text)))
    return times


def timeline_runs(points: list[tuple[Cue, float]]) -> tuple[TimelineRun, ...]:
    """The runs among found sentences (in own order, each with its offset): consecutive sentences at one offset; groups
    shorter than MIN_RUN_SENTENCES are strays (a common phrase found elsewhere) and dropped, and the neighbours they parted
    are joined again when their offsets agree."""
    groups: list[list[tuple[Cue, float]]] = []
    for point in points:
        if groups and abs(point[1] - statistics.median(o for _, o in groups[-1])) <= RUN_OFFSET_TOLERANCE_SECONDS:
            groups[-1].append(point)
        else:
            groups.append([point])
    merged: list[list[tuple[Cue, float]]] = []
    for group in (g for g in groups if len(g) >= MIN_RUN_SENTENCES):
        if merged and abs(statistics.median(o for _, o in merged[-1]) - statistics.median(o for _, o in group)) <= RUN_OFFSET_TOLERANCE_SECONDS:
            merged[-1].extend(group)
        else:
            merged.append(list(group))
    return tuple(TimelineRun(g[0][0].start, g[-1][0].end, round(statistics.median(o for _, o in g), 3), len(g)) for g in merged)


def extend_runs(runs: tuple[TimelineRun, ...], partial: list[tuple[Cue, float]]) -> tuple[TimelineRun, ...]:
    """A sentence the two ASRs spelled too differently to count as found, whose matched characters still sit at the nearest
    run's offset, is that run's too: the run's span grows to take it in.  Partial sentences never start a run."""
    grown = list(runs)
    for cue, offset in partial:
        if not grown:
            break
        i = min(range(len(grown)), key=lambda n: max(grown[n].own_start - cue.end, cue.start - grown[n].own_end, 0.0))
        run = grown[i]
        if abs(offset - run.offset_seconds) <= RUN_OFFSET_TOLERANCE_SECONDS:
            grown[i] = replace(run, own_start=min(run.own_start, cue.start), own_end=max(run.own_end, cue.end))
    return tuple(grown)


def timeline_gaps(runs: tuple[TimelineRun, ...], own_duration: float, external_duration: float) -> list[tuple[float, float, float]]:
    """(own start, own end, seconds) of own media the external clip has no room for, even played MAX_EXTERNAL_SPEED faster:
    before the first run, between two runs (an edit that cut the middle), after the last."""
    gaps = []
    own_at, ext_at = 0.0, 0.0
    for run in (*runs, None):
        own_next = own_duration if run is None else run.own_start
        ext_next = external_duration if run is None else run.own_start + run.offset_seconds
        missing = (own_next - own_at) - MAX_EXTERNAL_SPEED * max(0.0, ext_next - ext_at) - RUN_OFFSET_TOLERANCE_SECONDS
        if missing > 0.001:
            gaps.append((own_at, own_next, round(missing, 6)))
        if run is not None:
            own_at, ext_at = run.own_end, run.own_end + run.offset_seconds
    return gaps


def compare(own: tuple[Cue, ...], own_duration: float, external: list[Cue], external_duration: float) -> Comparison:
    """Add tolerant character coverage without relaxing the media/timing gates."""
    exact = _compare_exact(own, own_duration, external, external_duration)
    own_keys, ext_keys = [key(c.text) for c in own], [key(c.text) for c in external]
    a, b = ''.join(own_keys), ''.join(ext_keys)
    if not a or not b:
        return exact
    mapping, substituted = _character_mapping(a, b)
    starts: dict[int, float] = {}
    ends: dict[int, float] = {}
    char_cues: list[Cue] = []
    pos = 0
    for cue, text in zip(external, ext_keys):
        if text:
            starts[pos] = cue.start
            pos += len(text)
            ends[pos] = cue.end
            char_cues.extend([cue] * len(text))
    own_times, ext_times = _char_times(own, own_keys), _char_times(external, ext_keys)
    rows, covered, unmatched, anchors, informative = [], [], [], [], set()
    points: list[tuple[Cue, float]] = []
    partial: list[tuple[Cue, float]] = []
    pos = 0
    for cue, text in zip(own, own_keys):
        end = pos + len(text)
        aligned = [mapping[p] for p in range(pos, end) if p in mapping]
        replacements = len(substituted.intersection(range(pos, end)))
        matched = len(aligned) - replacements
        # Penalize inserted external text as well as absent own characters.
        span = b[aligned[0]:aligned[-1] + 1] if aligned else ''
        ratio = matched / max(len(text), len(span), 1)
        is_covered = bool(text) and ratio >= SENTENCE_CHARACTER_COVERAGE
        if len(text) < MIN_INFORMATIVE_CHARACTERS:
            is_covered = matched == len(text) > 0 and len(span) == len(text)
        rows.append(SentenceAlignment(cue, matched, replacements, len(text) - len(aligned),
                                      ratio, is_covered, char_cues[aligned[0]].start if aligned else None,
                                      char_cues[aligned[-1]].end if aligned else None))
        if is_covered:
            covered.append(cue)
            points.append((cue, statistics.median(ext_times[mapping[p]] - own_times[p] for p in range(pos, end) if p in mapping)))
            start_ext, end_ext = mapping.get(pos), mapping.get(end - 1)
            if start_ext is not None and start_ext in starts:
                anchors.append(starts[start_ext] - cue.start)
            if end_ext is not None and end_ext + 1 in ends:
                anchors.append(ends[end_ext + 1] - cue.end)
            if matched >= MIN_INFORMATIVE_CHARACTERS and a.count(text) == 1 and b.count(span) == 1:
                informative.add(text)
        else:
            unmatched.append(cue)
            if matched >= 2:
                partial.append((cue, statistics.median(ext_times[mapping[p]] - own_times[p] for p in range(pos, end) if p in mapping)))
        pos = end
    character_ratio = (len(mapping) - len(substituted)) / len(a)
    runs = extend_runs(timeline_runs(points), partial)
    external_density = len(b) / external_duration if external_duration > 0 else 0.0
    spans = [(r.own_start, r.own_end) for r in runs]
    outside = tuple(c for c in own if not any(c.start < e and c.end > s for s, e in spans))
    result = replace(exact, covered_sentences=len(covered), coverage_ratio=len(covered) / len(own),
                     unmatched_sentences=tuple(unmatched), character_coverage_ratio=character_ratio,
                     sentence_alignments=tuple(rows), unmatched_seconds=_cue_seconds(unmatched),
                     timeline_runs=runs, shared_seconds=round(sum(e - s for s, e in spans), 6),
                     outside_sentences=outside, outside_seconds=_cue_seconds(list(outside)))
    if exact.decision != 'UNKNOWN' or exact.reason == 'AMBIGUOUS_REPEATED_DIALOGUE':
        return result
    if len(informative) < 2 or len(anchors) < 2:
        return _timeline_decision(replace(result, reason='INSUFFICIENT_UNIQUE_TIMING_ANCHORS'), own, own_duration, external_duration,
                                  external_density)
    low, high = min(anchors), max(anchors)
    result = replace(result, offset_range_seconds=(round(low, 6), round(high, 6)))
    if high - low > 0.25:
        return _timeline_decision(replace(result, reason='EDITED_OR_INCONSISTENT_TIMELINE'), own, own_duration, external_duration,
                                  external_density)
    extra_seconds = max(0.0, -high) + max(0.0, own_duration + low - external_duration)
    extra = tuple(c for c in unmatched if c.end + high <= 0 or c.start + low >= external_duration)
    if extra_seconds > 0.001 or extra:
        return replace(result, decision='HAS_EXTRA', reason='CHARACTER_ALIGNED_MEDIA_EXTENDS_BEYOND_EXTERNAL',
                       extra_sentences=extra, extra_seconds=round(extra_seconds, 6))
    first = mapping.get(0)
    continuous = first is not None and all(mapping.get(i) == first + i for i in range(len(a)))
    # Similar spelling can also be a genuinely different utterance (来/不).
    # Only independently phonetic-compatible replacements support blocking;
    # absent optional pinyin data leaves fuzzy evidence diagnostic-only.
    same_sound = all((tokens := text_pinyin_tokens(a[p])) is not None and bool(tokens)
                     and tokens == text_pinyin_tokens(b[mapping[p]]) for p in substituted)
    if (not unmatched and continuous and character_ratio >= FULL_CHARACTER_COVERAGE
            and same_sound
            and high - low < 0.000001 and low >= 0 and high + own_duration <= external_duration + 0.000001):
        return replace(result, decision='FULL_DUPLICATE', reason='CHARACTER_ALIGNED_ALL_SENTENCES_AND_WHOLE_INTERVAL_COVERED')
    return replace(result, reason='CAPTION_DIFFERENCE_OR_BOUNDARY_UNCERTAINTY')


def _timeline_decision(result: Comparison, own: tuple[Cue, ...], own_duration: float, external_duration: float,
                       external_density: float) -> Comparison:
    """When no single offset fits: the runs still prove what of ours the external clip lacks (HAS_EXTRA), or, with no run in
    a clip of ours long enough to be found, hardly any of it found and a transcript of the external clip that is not near
    empty, that it holds none of our speech.  Otherwise the reason stands (UNKNOWN), or names what kept absence unproven."""
    if not result.timeline_runs:
        if len(own) < MIN_SENTENCES_FOR_ABSENCE:
            return result
        if result.covered_sentences > MAX_STRAY_FOUND_RATIO * len(own):
            return replace(result, reason='FOUND_SENTENCES_WITHOUT_TIMELINE_RUN')
        if external_density < MIN_EXTERNAL_CHARACTERS_PER_SECOND:
            return replace(result, reason='EXTERNAL_TRANSCRIPT_TOO_SPARSE')
        return replace(result, decision='HAS_EXTRA', reason='NO_SHARED_SPEECH', extra_sentences=own,
                       extra_seconds=round(own_duration, 6))
    gaps = timeline_gaps(result.timeline_runs, own_duration, external_duration)
    if not gaps:
        return result
    return replace(result, decision='HAS_EXTRA', reason='TIMELINE_PROVES_EXTRA',
                   extra_sentences=tuple(c for c in own if any(s <= c.start and c.end <= e for s, e, _ in gaps)),
                   extra_seconds=round(sum(m for *_, m in gaps), 6))


NAME_QUERY_PAGES = 3    # the host's bare name, newest first: other people's clips of a stream rarely carry its date


def queries(package: Package) -> list[str]:
    """The host's bare name first (four clips of 花礼's 千舰嗦面 were public before the check, none dated, and
    the dated queries found none), then the dated and guest queries, then the package's topic terms."""
    host, *guests = package.participants
    day = package.recording_date.strftime('%Y%m%d')
    result = [host[0], ' '.join([host[0], *(g[0] for g in guests), day])]
    for group in guests:
        result.extend(f'{host[0]} {alias}' for alias in group)
    result.extend((f'{host[0]} {day}', f'{host[0]} {package.recording_date:%m.%d}'))
    result.extend(f'{host[0]} {term}' for term in package.search_terms)
    return list(dict.fromkeys(result))[:8]


class PublicBilibili:
    def __init__(self, client: BoundedHttpClient, *, now: dt.datetime, evidence_dir: Path | None = None) -> None:
        self.client = client
        self.now = now
        self.evidence_dir = evidence_dir
        self.mixin = ''
        self.search_attempts: list[Json] = []

    def get(self, url: str) -> JsonMap:
        response = self.client.fetch(url, headers={'User-Agent': BILIBILI_USER_AGENT, 'Referer': 'https://www.bilibili.com/'})
        if response.stale:
            raise CrawlError('STALE_RESPONSE')
        if self.evidence_dir is not None:
            self.evidence_dir.mkdir(parents=True, exist_ok=True)
            name = hashlib.sha256(url.encode()).hexdigest()
            (self.evidence_dir / f'{name}.json').write_text(json.dumps({
                'url': url, 'fetched_at': response.fetched_at.isoformat(),
                'body': response.body.decode('utf-8'), 'content_type': response.content_type,
            }, ensure_ascii=False), encoding='utf-8')
        data = obj(cast(Json, json.loads(response.body)), 'response')
        if 'code' in data and data['code'] != 0:
            raise CrawlError(f'BILIBILI_CODE_{data["code"]}')
        return data

    def signed_get(self, endpoint: str, params: JsonMap) -> JsonMap:
        if not self.mixin:
            self.mixin, fresh = fetch_wbi_mixin_key(self.client, endpoint=API + '/x/web-interface/nav')
            if not fresh:
                raise CrawlError('STALE_WBI_BOOTSTRAP')
        return self.get(API + endpoint + '?' + urllib.parse.urlencode(signed_params(params, mixin_key=self.mixin, signed_at=self.now)))

    def search(self, query: str, page: int = 1) -> list[JsonMap]:
        params: JsonMap = {
            'search_type': 'video', 'keyword': query, 'page': page, 'page_size': 20,
            'order': 'pubdate', 'platform': 'pc', 'web_location': 1430654,
        }
        self.search_attempts = []
        # The WBI endpoint can return code=0 with only data.v_voucher.
        # Use the other public search endpoint, never solve a challenge or login.
        for route in ('public_wbi_api', 'public_search_api'):
            attempt: JsonMap = {'route': route}
            self.search_attempts.append(attempt)
            try:
                payload = (self.signed_get('/x/web-interface/wbi/search/type', params)
                           if route == 'public_wbi_api' else self.get(
                               API + '/x/web-interface/search/type?' + urllib.parse.urlencode(params)))
                data = obj(payload.get('data'), 'search data')
                attempt.update({'code': payload.get('code'), 'data_fields': sorted(data)})
                if data.get('v_voucher'):
                    raise CrawlError('BILIBILI_SEARCH_VERIFICATION_REQUIRED: data.v_voucher')
                rows = data.get('result')
                if rows is None and data.get('numResults') == 0:
                    rows = []
                if not isinstance(rows, list):
                    raise ValueError('invalid search results')
                result = [obj(row, 'search row') for row in rows]
                attempt['count'] = len(result)
                return result
            except (OSError, ValueError, CrawlError) as exc:
                attempt['error'] = str(exc)
        raise CrawlError('PUBLIC_SEARCH_UNAVAILABLE: ' + '; '.join(
            str(obj(attempt, 'search attempt')['error']) for attempt in self.search_attempts))

    def view(self, bvid: str) -> JsonMap:
        return obj(self.get(API + '/x/web-interface/view?' + urllib.parse.urlencode({'bvid': bvid})).get('data'), 'video')

    def pages(self, bvid: str) -> list[Json]:
        pages = self.get(API + '/x/player/pagelist?' + urllib.parse.urlencode({'bvid': bvid})).get('data')
        if not isinstance(pages, list) or not pages:
            raise CrawlError('PUBLIC_PAGES_UNAVAILABLE')
        return pages

    def audio_url(self, bvid: str, cid: int) -> str:
        payload = self.signed_get('/x/player/wbi/playurl', {
            'bvid': bvid, 'cid': cid, 'fnval': 16, 'fnver': 0, 'fourk': 0,
        })
        dash = obj(obj(payload.get('data'), 'playurl').get('dash'), 'DASH')
        tracks = dash.get('audio')
        if not isinstance(tracks, list) or not tracks:
            raise CrawlError('PUBLIC_AUDIO_UNAVAILABLE')
        # Read only DASH.audio; muxed durl and DASH.video are never downloaded.
        audio = [obj(track, 'audio') for track in tracks]
        for track in sorted(audio, key=lambda t: number(t.get('bandwidth', 0))):
            alternatives = track.get('backupUrl') or track.get('backup_url') or []
            urls = [track.get('baseUrl') or track.get('base_url')]
            if isinstance(alternatives, list):
                urls.extend(alternatives)
            for value in urls:
                if not isinstance(value, str):
                    continue
                parsed = urllib.parse.urlsplit(value)
                host = parsed.hostname or ''
                if (parsed.scheme == 'https' and not parsed.username and not parsed.password and not parsed.port
                        and any(host == h or host.endswith('.' + h) for h in ('bilivideo.com', 'bilivideo.cn'))):
                    return value
        raise CrawlError('UNSAFE_PUBLIC_AUDIO_URL')

    def subtitles(self, bvid: str, cid: int) -> list[Cue]:
        payload = self.signed_get('/x/player/wbi/v2', {'bvid': bvid, 'cid': cid})
        subtitles = obj(obj(payload.get('data'), 'player').get('subtitle'), 'subtitle').get('subtitles')
        if not isinstance(subtitles, list) or not subtitles:
            raise CrawlError('PUBLIC_SUBTITLE_UNAVAILABLE')
        tracks = [obj(t, 'track') for t in subtitles]
        tracks.sort(key=lambda t: not str(t.get('lan', '')).startswith('zh'))
        url = string(tracks[0].get('subtitle_url'))
        if url.startswith('//'):
            url = 'https:' + url
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ''
        if (parsed.scheme != 'https' or not (host == 'hdslb.com' or host.endswith('.hdslb.com'))
                or not parsed.path.startswith(('/bfs/subtitle/', '/bfs/ai_subtitle/'))
                or not parsed.path.endswith('.json')):
            raise CrawlError('UNSAFE_SUBTITLE_URL')
        body = self.get(url).get('body')
        if not isinstance(body, list):
            raise ValueError('invalid subtitle body')
        cues = []
        for item in body:
            cue = obj(item, 'cue')
            cues.append(Cue(number(cue.get('from')), number(cue.get('to')), string(cue.get('content'))))
        validate_cues(cues)
        return cues


def broadcast_day_start(day: dt.date) -> float:
    """When the recording's broadcast day began (U429: 04:00 Beijing, the lane's discover rule): nothing of its streams was
    public before then."""
    from src.autoslice.manual_lane.lane_rules import rules

    hour = int(rules('discover')['broadcast_day_start_hour'])
    return dt.datetime.combine(day, dt.time(hour), ZoneInfo('Asia/Shanghai')).timestamp()


def same_session(package: Package, metadata: JsonMap) -> bool:
    text = str(metadata.get('title', '')) + ' ' + str(metadata.get('desc', ''))
    normalized = key(text)
    if not all(any(key(alias) in normalized for alias in group) for group in package.participants):
        return False
    day = package.recording_date
    # Dated titles/descriptions are evidence, query membership alone is not.
    dates = re.findall(r'(?<!\d)(20\d{2})[.年/\-]?(\d{2})[.月/\-]?(\d{2})(?!\d)', text)
    if dates:
        return (str(day.year), f'{day.month:02}', f'{day.day:02}') in dates
    return bool(re.search(rf'(?<!\d){day.month:02}[./\-]{day.day:02}(?!\d)', text)) and dt.datetime.fromtimestamp(number(metadata.get('pubdate')), ZoneInfo('Asia/Shanghai')).year == day.year


def duration_seconds(value: Json) -> float:
    if isinstance(value, str):
        parts = value.strip().split(':')
        if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
            raise ValueError('invalid video duration')
        seconds = 0.0
        for part in parts:
            seconds = seconds * 60 + int(part)
        return seconds
    return number(value)


def source_moment(package: Package) -> float | None:
    """When the package's earliest speech happened (its recording's start, from the recording's name, plus the offset), or
    None when a recording's name does not tell its start.  A video published before then cannot hold any of it."""
    moments = []
    for interval in package.source_intervals:
        start = recording_start_epoch_ms(string(interval.get('recording')))
        if start is None:
            return None
        moments.append(start / 1000 + number(interval.get('start_seconds')))
    return min(moments)


def part_overlap(part: JsonMap) -> str:
    """SOME: a timeline run (or the complete proof) shows the external part holds our speech; NONE: compared, no run at all;
    UNDETERMINED: not compared (no transcript) or too little of ours to tell."""
    if part.get('decision') == 'FULL_DUPLICATE' or part.get('timeline_runs'):
        return 'SOME'
    return 'NONE' if part.get('reason') == 'NO_SHARED_SPEECH' else 'UNDETERMINED'


def overlap_summary(package: Package, videos: list[Json], *, search_complete: bool) -> JsonMap:
    """Whether other people's clips already have this moment (20-selection §2b, N8):
    OVERLAP names the clip that shares the most of ours; NO_OVERLAP and NONE_FOUND need the whole bounded search done and
    every found clip compared; otherwise UNDETERMINED with each clip's reason."""
    inspected = [obj(v, 'video') for v in videos if not obj(v, 'video').get('excluded')]
    largest: JsonMap | None = None
    for video in inspected:
        parts = video.get('parts')
        for value in parts if isinstance(parts, list) else []:
            part = obj(value, 'part')
            shared = number(part.get('shared_seconds') or 0)
            if part_overlap(part) == 'SOME' and (largest is None or shared > number(largest['shared_seconds'])):
                outside = part.get('outside_sentences')
                largest = {'bvid': video['bvid'], 'title': video.get('title'), 'uploader': video.get('uploader'),
                           'published_at': video.get('published_at'), 'shared_seconds': round(shared, 1),
                           'own_seconds': package.duration_seconds,
                           'outside_sentences': len(outside) if isinstance(outside, (list, tuple)) else None,
                           'outside_seconds': part.get('outside_seconds'), 'extra_seconds': part.get('extra_seconds')}
    undetermined = [{'bvid': v['bvid'], 'reason': v.get('reason')} for v in inspected if v.get('overlap') == 'UNDETERMINED']
    if largest is not None:
        verdict = 'OVERLAP'
    elif not search_complete or undetermined:
        verdict = 'UNDETERMINED'
    else:
        verdict = 'NO_OVERLAP' if inspected else 'NONE_FOUND'
    return {'verdict': verdict, 'largest': largest, 'undetermined': cast(list[Json], undetermined)}


class _RecheckDeadline(BaseException):
    """A budget expiration is not an audio/ASR failure and must bypass provider failover."""


class _AudioUnfinished(Exception):
    """No recogniser answered for one part in its time: this candidate is left for the next run, the others go on."""

    def __init__(self, bvid: str, cid: int, part: int, reason: str) -> None:
        super().__init__(reason)
        self.entry: JsonMap = {'bvid': bvid, 'cid': cid, 'part': part, 'reason': reason}


@contextmanager
def _within_budget(deadline: float | None) -> Iterator[None]:
    if deadline is None:
        yield
        return
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _RecheckDeadline
    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError('recheck cannot replace an existing alarm')
    previous = signal.getsignal(signal.SIGALRM)

    def expired(_signum: int, _frame: object) -> None:
        raise _RecheckDeadline

    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


PROGRESS_SCHEMA = 'external-recheck-progress.v2'


@dataclass
class _Progress:
    """What an interrupted comparison keeps for the next run on the same manifest: one row per compared candidate, and the
    transcript text (no audio) of the parts of a candidate not finished yet.  `retry` names the candidates compared in an
    earlier run whose row is compared again in this one (verdict UNKNOWN, or older than the allowed age)."""
    path: Path | None
    manifest_sha256: str | None
    videos: dict[str, JsonMap]
    parts: dict[str, JsonMap]
    retry: frozenset[str]
    reset_reason: str | None = None     # set when the progress file could not be read and the comparison starts over

    def record(self, bvid: str, item: JsonMap) -> None:
        """Save a finished candidate (its parts' transcripts are no longer needed), then count it."""
        videos = {**self.videos, bvid: item}
        parts = {k: v for k, v in self.parts.items() if not k.startswith(bvid + ':')}
        if self.path is not None:
            assert self.manifest_sha256 is not None
            _save_progress(self.path, self.manifest_sha256, videos, parts)
        self.videos, self.parts = videos, parts

    def keep_part(self, key: str, entry: JsonMap) -> None:
        parts = {**self.parts, key: entry}
        if self.path is not None:
            assert self.manifest_sha256 is not None
            _save_progress(self.path, self.manifest_sha256, self.videos, parts)
        self.parts = parts

    @property
    def completed_parts(self) -> int:
        return sum(len(cast(list[Json], row.get('parts') or [])) for row in self.videos.values()) + len(self.parts)

    @property
    def oldest_compared_epoch(self) -> float | None:
        epochs = [number(row['compared_epoch']) for row in self.videos.values() if 'compared_epoch' in row]
        return min(epochs) if epochs else None


def _progress(path: Path | None, manifest_sha256: str | None, max_age_seconds: float | None) -> _Progress:
    if path is None:
        if manifest_sha256 is not None or max_age_seconds is not None:
            raise ValueError('manifest sha256 and maximum age require a progress path')
        return _Progress(None, None, {}, {}, frozenset())
    if not isinstance(manifest_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', manifest_sha256):
        raise ValueError('progress requires a manifest sha256')
    if max_age_seconds is None or not math.isfinite(max_age_seconds) or max_age_seconds <= 0:
        raise ValueError('progress requires a positive maximum age')
    notes: list[str] = []
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(saved, dict) or not str(saved.get('schema', '')).startswith('external-recheck-progress.'):
                raise ValueError('not a recheck progress file')
        except ValueError as exc:
            # Not progress at all: kept beside the old name for a look, and the comparison starts over (the same candidate
            # would otherwise fail on every later run).
            notes.append(f'进度文件不可读，已重来；原文件留在 {_set_aside(path)}：{exc}')
        else:
            kept = _read_progress(saved, manifest_sha256, max_age_seconds, notes)
            if kept is not None:
                return _Progress(path, manifest_sha256, *kept, reset_reason='；'.join(notes) or None)
    _save_progress(path, manifest_sha256, {}, {})
    return _Progress(path, manifest_sha256, {}, {}, frozenset(), '；'.join(notes) or None)


def _set_aside(path: Path) -> Path:
    """Rename `path` to a name of its own in the same directory (a timestamp, a counter if that name exists)."""
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    aside = path.with_name(f'{path.name}.unreadable-{stamp}')
    counter = 1
    while aside.exists():
        counter += 1
        aside = path.with_name(f'{path.name}.unreadable-{stamp}-{counter}')
    path.rename(aside)
    return aside


def _row_error(bvid: str, row: Json) -> str | None:
    """Why a saved row cannot be used, or None.  A row is judged by itself."""
    if not isinstance(row, dict) or row.get('bvid') != bvid:
        return 'row is not an object of this candidate'
    if not isinstance(row.get('decision'), str):
        return 'no decision'
    if not (row.get('parts') is None or isinstance(row.get('parts'), list)):
        return 'parts is not a list'
    stamp = row.get('compared_epoch')
    if stamp is not None and (isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp)):
        return 'invalid compared_epoch'
    return None


def _part_error(entry: Json) -> str | None:
    cues = entry.get('cues') if isinstance(entry, dict) else None
    if not isinstance(cues, list):
        return 'no cues'
    try:
        for cue in cues:
            _kept_cue(cue)
    except ValueError as exc:
        return f'invalid cue ({exc})'
    return None


def _read_progress(saved: JsonMap, manifest_sha256: str, max_age_seconds: float,
                   notes: list[str]) -> tuple[dict[str, JsonMap], dict[str, JsonMap], frozenset[str]] | None:
    """The saved rows still good, the kept transcripts, and the rows to compare again, of a file that parsed.  Progress of
    another manifest or schema is nothing to keep (None).  Row by row: a row (or kept part) that cannot be used is dropped and named in
    `notes`; a valid row stays, so a proven full duplicate is never lost to damage elsewhere in the file."""
    if saved.get('schema') != PROGRESS_SCHEMA or saved.get('manifest_sha256') != manifest_sha256:
        return None
    rows, parts = saved.get('videos'), saved.get('parts')
    if not isinstance(rows, dict):
        notes.append('进度文件的 videos 不可读，已丢弃')
        rows = {}
    if not isinstance(parts, dict):
        notes.append('进度文件的 parts 不可读，已丢弃')
        parts = {}
    now = time.time()
    keep: dict[str, JsonMap] = {}
    retry: set[str] = set()
    for bvid, row in rows.items():
        error = _row_error(bvid, row)
        if error is not None:
            notes.append(f'进度行 {bvid} 不可读已丢弃：{error}')
            continue
        row = cast(JsonMap, row)
        # A proven full duplicate is never compared away again: a clip published later cannot make it less so.
        proven = row.get('decision') == 'FULL_DUPLICATE'
        stamp = row.get('compared_epoch')
        fresh = stamp is not None and 0 <= now - cast(float, stamp) <= max_age_seconds
        unknown = row.get('decision') == 'UNKNOWN' and not row.get('excluded')
        if proven or (fresh and not unknown):
            keep[bvid] = row
        else:
            retry.add(bvid)
    kept_parts: dict[str, JsonMap] = {}
    for key, entry in parts.items():
        error = _part_error(entry)
        if error is not None:
            notes.append(f'已存的字幕片段 {key} 不可读已丢弃：{error}')
        else:
            kept_parts[key] = cast(JsonMap, entry)
    return keep, kept_parts, frozenset(retry)


def _save_progress(path: Path, manifest_sha256: str, videos: dict[str, JsonMap], parts: dict[str, JsonMap]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({'schema': PROGRESS_SCHEMA, 'manifest_sha256': manifest_sha256,
                       'videos': videos, 'parts': parts}, ensure_ascii=False, indent=2) + '\n'
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _kept_cue(value: Json) -> Cue:
    row = obj(value, 'cue')
    return Cue(start=number(row.get('start')), end=number(row.get('end')), text=string(row.get('text')))


def _unfinished(package: Package, progress: _Progress, *, search_status: str, completed: int, remaining: int | None,
                stalled: JsonMap | None = None, left_over: list[JsonMap] | None = None) -> JsonMap:
    """The comparison ran out of time.  Never `complete`; but a full duplicate already proven for this manifest is not lost:
    the result then says so and blocks the upload as a duplicate, not as a comparison still to finish."""
    videos = list(progress.videos.values())
    proven = [v for v in videos if v.get('decision') == 'FULL_DUPLICATE']
    result: JsonMap = {
        'candidate_id': package.candidate_id, 'search_status': search_status, 'complete': False,
        'completed_count': completed, 'remaining_count': remaining, 'completed_parts': progress.completed_parts,
        'videos': cast(list[Json], videos)}
    if proven:
        result.update({'decision': 'FULL_DUPLICATE', 'block_upload': package.subtitle_stage == 'final',
                       'reason': 'FULL_DUPLICATE_PROVEN_BEFORE_THE_TIME_LIMIT'})
    else:
        result.update({'decision': 'INCOMPLETE', 'block_upload': True})
    if progress.reset_reason is not None:
        result['progress_reset'] = progress.reset_reason
    if left_over:
        result['unfinished_parts'] = cast(Json, left_over)
    if stalled is not None:
        result['stalled_part'] = cast(Json, stalled)
        result['summary'] = (f"{stalled['bvid']} part {stalled['part']} (cid {stalled['cid']}) alone used the whole time limit "
                             'and cannot be finished by repeating the run')
    return result


def check(package: Package, api: PublicBilibili, *, max_videos: int = 20,
          audio_asr: PublicAudioASR | None = None, progress_path: Path | None = None,
          manifest_sha256: str | None = None, budget_seconds: float | None = None,
          max_age_seconds: float | None = None) -> JsonMap:
    if not 1 <= max_videos <= 50:
        raise ValueError('max_videos must be 1..50')
    if budget_seconds is not None and (not math.isfinite(budget_seconds) or budget_seconds <= 0):
        raise ValueError('budget_seconds must be positive and finite')
    deadline = time.monotonic() + budget_seconds if budget_seconds is not None else None
    try:
        with _within_budget(deadline):
            progress = _progress(progress_path, manifest_sha256, max_age_seconds)
    except _RecheckDeadline:
        return {'candidate_id': package.candidate_id, 'search_status': 'INCOMPLETE', 'decision': 'INCOMPLETE',
                'complete': False, 'block_upload': True, 'completed_count': 0, 'remaining_count': None, 'videos': []}
    earliest = broadcast_day_start(package.recording_date)
    discovered: dict[str, JsonMap] = {}
    searches: list[Json] = []
    host_keys = [key(alias) for alias in package.participants[0] if key(alias)]
    off_topic = 0
    name_query_exhausted = False
    search_incomplete = False
    for query in queries(package):
        pages = NAME_QUERY_PAGES if query == package.participants[0][0] else 1
        for page in range(1, pages + 1):
            try:
                with _within_budget(deadline):
                    rows = api.search(query, page)
                searches.append({'query': query, 'page': page, 'count': len(rows), 'attempts': api.search_attempts})
            except _RecheckDeadline:
                search_incomplete = True
                break
            except (OSError, ValueError, CrawlError) as exc:
                searches.append({'query': query, 'page': page, 'error': str(exc), 'attempts': api.search_attempts})
                break
            for row in rows:
                bvid = str(row.get('bvid', ''))
                if not _BVID.fullmatch(bvid) or number(row.get('pubdate')) < earliest:
                    continue
                # Search matches words apart (「花礼 20261118」 brought 朱一龙工作室): a clip of this host names her, in its
                # title or its tags (11-24: three clips of the stream carried her only in the tags, their titles a group name).
                if not any(k in key(plain(f"{row.get('title', '')} {row.get('tag', '')}")) for k in host_keys):
                    off_topic += bvid not in discovered
                    continue
                discovered.setdefault(bvid, row)
            if len(rows) < 20 or not rows or number(rows[-1].get('pubdate')) < earliest:
                name_query_exhausted = name_query_exhausted or query == package.participants[0][0]
                break
        if search_incomplete:
            break
    if search_incomplete:
        return _unfinished(package, progress, search_status='INCOMPLETE',
                           completed=sum(bvid in progress.videos for bvid in discovered), remaining=None)
    moment = source_moment(package)
    videos: list[Json] = []
    decisions: list[str] = []

    def listed(bvid: str, row: JsonMap) -> JsonMap:
        return {'bvid': bvid, 'url': f'https://www.bilibili.com/video/{bvid}/',
                'title': plain(str(row.get('title', ''))), 'uploader': row.get('author'),
                'uploader_mid': row.get('mid'), 'duration': row.get('duration'),
                'duration_seconds': None,
                'published_at': dt.datetime.fromtimestamp(number(row.get('pubdate')), dt.timezone.utc).isoformat(),
                'decision': 'UNKNOWN', 'overlap': 'UNDETERMINED'}

    # A video published before the moment happened cannot hold it: settled from the search's own publish time (the same one
    # the broadcast-day filter above trusts), before max_videos, so earlier clips of the day never take the places of the
    # clips that came after the moment (N8 review: 443680's 21st result was another stream's clip from the day before).
    candidates: list[tuple[str, JsonMap]] = []
    earlier: list[tuple[str, JsonMap]] = []
    for bvid, row in discovered.items():
        (candidates if moment is None or number(row.get('pubdate')) >= moment else earlier).append((bvid, row))

    working: list[Json] = []        # [bvid, cid, part number, first fetch of this run] of the part being fetched
    fetched: list[int] = []

    def inspect(bvid: str, row: JsonMap) -> JsonMap:
        item = listed(bvid, row)
        # A duration proof of extra (H62) decides HAS_EXTRA, but the clip is still compared: whether it already has our
        # moment (overlap, 20-selection §2b) is only seen in its speech.
        bound: tuple[JsonMap, str] | None = None
        try:
            try:
                item['duration_seconds'] = duration_seconds(row.get('duration'))
            except ValueError:
                pass  # The authoritative view response can still provide it.
            # Search's aggregate duration remains useful if the details endpoint
            # is unavailable. It can only prove HAS_EXTRA under the stated cap.
            try:
                search_bound = duration_evidence(package.duration_seconds, number(item.get('duration_seconds')))
                if search_bound['proves_extra']:
                    bound = (search_bound, 'public_search')
            except ValueError:
                pass
            try:
                metadata = api.view(bvid)
            except (OSError, ValueError, CrawlError) as exc:
                item['metadata_error'] = str(exc)
                if audio_asr is None:
                    raise
                # Public pagelist can supply a CID without login; missing full
                # metadata still cannot authorize FULL_DUPLICATE blocking.
                metadata = {'bvid': bvid, 'title': plain(str(row.get('title', ''))),
                            'desc': '', 'owner': {'mid': row.get('mid'), 'name': row.get('author')},
                            'pubdate': row.get('pubdate'), 'duration': item.get('duration_seconds'),
                            'pages': api.pages(bvid)}
            if metadata.get('bvid') != bvid:
                raise ValueError('VIDEO_RESPONSE_IDENTITY_MISMATCH')
            owner = obj(metadata.get('owner'), 'owner')
            if type(owner.get('mid')) is not int or number(owner.get('mid')) <= 0:
                raise ValueError('INVALID_UPLOADER_IDENTITY')
            item.update({'title': metadata.get('title'), 'uploader': owner.get('name'), 'uploader_mid': owner.get('mid'),
                         'duration': metadata.get('duration'),
                         'duration_seconds': duration_seconds(metadata.get('duration')),
                         'published_at': dt.datetime.fromtimestamp(number(metadata.get('pubdate')), dt.timezone.utc).isoformat()})
            if number(metadata.get('pubdate')) < earliest or owner.get('mid') in package.own_uploader_mids:
                item['reason'] = 'EXCLUDED_OLD_OR_OWN_UPLOAD'
                item['excluded'] = True
                return item
            confirmed = same_session(package, metadata)
            item['same_session_confirmed'] = confirmed
            view_bound = duration_evidence(package.duration_seconds, number(item.get('duration_seconds')))
            item['duration_evidence'] = view_bound
            if view_bound['proves_extra']:
                bound = (view_bound, 'public_view' if 'metadata_error' not in item else 'public_search')
            if number(item.get('duration_seconds')) > LONGEST_CLIP_SECONDS:
                # 90-publish: a recording is not compared and is not someone's clip of the moment.
                item.update({'reason': 'LONG_VIDEO_NOT_A_CLIP', 'excluded': True})
                return item
            if moment is not None and number(metadata.get('pubdate')) < moment:
                item.update({'decision': 'HAS_EXTRA', 'reason': 'PUBLISHED_BEFORE_SOURCE_MOMENT', 'overlap': 'NONE'})
                return item
            pages = metadata.get('pages')
            if not isinstance(pages, list) or not pages:
                raise ValueError('video pages unavailable')
            comparisons: list[Json] = []
            for number_of_part, page_value in enumerate(pages[:4], 1):
                page = obj(page_value, 'page')
                part: JsonMap = {'cid': page.get('cid'), 'duration_seconds': page.get('duration'), 'decision': 'UNKNOWN'}
                try:
                    cid = int(number(page.get('cid')))
                    kept = progress.parts.get(f'{bvid}:{cid}')
                    if kept is not None:
                        # The transcript of this part was fetched in an earlier run that ran out of time inside the candidate.
                        kept_cues = kept['cues']
                        if not isinstance(kept_cues, list):
                            raise ValueError('invalid recheck progress cues')
                        cues = [_kept_cue(c) for c in kept_cues]
                        part.update({k: kept[k] for k in ('transcript_source', 'public_subtitle_error', 'audio_receipt') if k in kept})
                    else:
                        working[:] = [bvid, cid, number_of_part, not fetched]
                        fetched.append(cid)
                        try:
                            cues = api.subtitles(bvid, cid)
                            part['transcript_source'] = 'public_subtitle'
                        except (OSError, ValueError, CrawlError) as exc:
                            part['public_subtitle_error'] = str(exc)
                            if audio_asr is None:
                                raise
                            cues, receipt = audio_asr.transcribe(api, bvid, cid)
                            if receipt.get('status') == 'UNFINISHED':
                                raise _AudioUnfinished(bvid, cid, number_of_part, str(receipt.get('reason')))
                            part['audio_receipt'] = receipt
                            part['transcript_source'] = 'free_audio_asr'
                            if not cues:
                                raise CrawlError(str(receipt.get('reason', 'AUDIO_ASR_EMPTY')))
                        progress.keep_part(f'{bvid}:{cid}', {
                            'cues': cast(list[Json], [asdict(cue) for cue in cues]),
                            **{k: part[k] for k in ('transcript_source', 'public_subtitle_error', 'audio_receipt') if k in part}})
                    comparison = compare(package.cues, package.duration_seconds, cues, number(page.get('duration')))
                    part.update(cast(JsonMap, asdict(comparison)))
                    part['subtitle_cues'] = cast(list[Json], [asdict(cue) for cue in cues])
                    if comparison.decision == 'FULL_DUPLICATE' and (not confirmed or not package.own_uploader_mids or 'metadata_error' in item):
                        part.update({'decision': 'UNKNOWN', 'reason': 'SESSION_OR_OWN_UPLOADER_UNCONFIRMED'})
                except (OSError, ValueError, CrawlError) as exc:
                    part['reason'] = str(exc)
                part['overlap'] = part_overlap(part)
                comparisons.append(part)
            part_decisions = [obj(v, 'part').get('decision') for v in comparisons]
            part_overlaps = [obj(v, 'part').get('overlap') for v in comparisons]
            decision = 'FULL_DUPLICATE' if 'FULL_DUPLICATE' in part_decisions else ('HAS_EXTRA' if part_decisions and all(d == 'HAS_EXTRA' for d in part_decisions) and len(pages) <= 4 else 'UNKNOWN')
            overlap = 'SOME' if 'SOME' in part_overlaps else ('NONE' if all(o == 'NONE' for o in part_overlaps) and len(pages) <= 4 else 'UNDETERMINED')
            item.update({'decision': decision, 'overlap': overlap, 'parts': comparisons, 'parts_truncated': len(pages) > 4})
            if decision == 'UNKNOWN':
                item['reason'] = '; '.join(str(obj(v, 'part').get('reason')) for v in comparisons)
        except (OSError, ValueError, CrawlError) as exc:
            item['reason'] = str(exc)
        if bound is not None and item['decision'] != 'FULL_DUPLICATE':
            item.update({'decision': 'HAS_EXTRA', 'reason': 'DURATION_LOWER_BOUND', 'duration_evidence': bound[0],
                         'duration_source': bound[1]})
        return item

    # Older clips are decided from search metadata; the remaining clips are examined oldest first.
    selected = sorted(candidates, key=lambda kv: number(kv[1].get('pubdate')))[:max_videos]
    pending = [(bvid, row, True) for bvid, row in earlier] + [(bvid, row, False) for bvid, row in selected]
    # Candidates compared before and due again (UNKNOWN, or older than the allowed age) come after the ones not yet compared.
    pending.sort(key=lambda entry: entry[0] in progress.retry)
    left_over: list[JsonMap] = []
    for bvid, row, is_earlier in pending:
        if bvid not in progress.videos:
            try:
                with _within_budget(deadline):
                    if is_earlier and row.get('mid') in package.own_uploader_mids:
                        item = {**listed(bvid, row), 'reason': 'EXCLUDED_OLD_OR_OWN_UPLOAD', 'excluded': True}
                    elif is_earlier:
                        item = {**listed(bvid, row), 'decision': 'HAS_EXTRA', 'reason': 'PUBLISHED_BEFORE_SOURCE_MOMENT',
                                'overlap': 'NONE', 'published_at_source': 'public_search'}
                    else:
                        item = inspect(bvid, row)
                    item['compared_epoch'] = time.time()
                    progress.record(bvid, item)
            except _RecheckDeadline:
                completed = sum(key in progress.videos for key, _, _ in pending)
                stalled: JsonMap | None = None
                if working and working[3] and working[0] == bvid:
                    stalled = {'bvid': bvid, 'cid': working[1], 'part': working[2]}
                return _unfinished(package, progress, search_status='SUCCESS', completed=completed,
                                   remaining=len(pending) - completed, stalled=stalled, left_over=left_over)
            except _AudioUnfinished as unfinished:
                left_over.append(unfinished.entry)
                continue
        item = progress.videos[bvid]
        videos.append(item)
        if not item.get('excluded'):
            decisions.append(str(item['decision']))
    if left_over:
        completed = sum(key in progress.videos for key, _, _ in pending)
        return _unfinished(package, progress, search_status='SUCCESS', completed=completed,
                           remaining=len(pending) - completed, left_over=left_over)
    # A full duplicate proven in an earlier run counts whether or not this run's search found the clip again.
    listed_now = {bvid for bvid, _, _ in pending}
    for bvid, item in progress.videos.items():
        if bvid not in listed_now and item.get('decision') == 'FULL_DUPLICATE':
            videos.append({**item, 'carried_from_progress': True})
            decisions.append('FULL_DUPLICATE')
    search_failed = any('error' in obj(s, 'search') for s in searches)
    truncated = len(candidates) > max_videos
    if 'FULL_DUPLICATE' in decisions:
        decision = 'FULL_DUPLICATE'
    elif decisions and all(d == 'HAS_EXTRA' for d in decisions) and not search_failed and not truncated:
        decision = 'HAS_EXTRA'
    elif not decisions and not search_failed and name_query_exhausted:
        decision = 'NONE_FOUND'
    else:
        decision = 'UNKNOWN'
    unknown_reasons: list[Json] = []
    if decision == 'UNKNOWN':
        if search_failed:
            unknown_reasons.append('SEARCH_FAILED')
        if not name_query_exhausted and not search_failed:
            unknown_reasons.append('SEARCH_WINDOW_NOT_EXHAUSTED')
        if truncated:
            unknown_reasons.append('VIDEOS_TRUNCATED')
        unknown_reasons.extend(f"{obj(v, 'video')['bvid']}: {obj(v, 'video').get('reason')}" for v in videos
                               if obj(v, 'video').get('decision') == 'UNKNOWN' and not obj(v, 'video').get('excluded'))
    return {
        'schema_version': SCHEMA_VERSION, 'candidate_id': package.candidate_id, 'complete': True,
        'completed_parts': progress.completed_parts,
        'oldest_compared_epoch': progress.oldest_compared_epoch if progress.oldest_compared_epoch is not None else time.time(),
        'duration_policy': {'max_external_speed': MAX_EXTERNAL_SPEED, 'margin_seconds': DURATION_MARGIN_SECONDS},
        'checked_at': api.now.isoformat(), 'recording_date': package.recording_date.isoformat(),
        'subtitle_stage': package.subtitle_stage, 'subtitle_sha256': package.subtitle_sha256,
        'source_intervals': list(package.source_intervals), 'duration_seconds': package.duration_seconds,
        'decision': decision, 'block_upload': decision == 'FULL_DUPLICATE' and package.subtitle_stage == 'final',
        'reason': {'FULL_DUPLICATE': 'SINGLE_EXTERNAL_CLIP_PROVES_FULL_COVERAGE',
                   'HAS_EXTRA': 'EXTRA_PROVEN_AGAINST_EACH_INSPECTED_CLIP',
                   'NONE_FOUND': 'BOUNDED_SEARCH_FOUND_NO_OTHER_CLIP'}.get(decision, 'SEARCH_OR_PUBLIC_SUBTITLE_OR_ALIGNMENT_INCOMPLETE'),
        'unknown_reasons': unknown_reasons,
        'overlap': overlap_summary(package, videos, search_complete=not search_failed and not truncated and name_query_exhausted),
        'search_status': 'UNKNOWN' if search_failed else 'SUCCESS',
        'search_window_exhausted': name_query_exhausted,
        'searches': searches, 'videos': videos, 'discovered_videos': len(discovered), 'off_topic_results': off_topic,
        'videos_truncated': truncated,
        'scope': 'bounded public search; not an exhaustive inventory or upload authorization',
        **({'progress_reset': progress.reset_reason} if progress.reset_reason is not None else {}),
    }
