"""Deterministic fixes applied at generation, so the review lane has nothing to find that the pipeline could have fixed.

- Subtitle shape (FMR A2/A3): cues are split until each fits the lane's visual limits (lines, characters per line,
  seconds per static cue).  The limits are read from the audit's own limits module, not copied.
- Canon (FMR A8): the repo's surface canon (channel profile) is applied with its own rule functions.
- Cut boundaries (FMR A7): each cut point is snapped to a nearby silence found by ffmpeg silencedetect, with the
  same noise threshold and minimum length the lane uses.  If no silence is found the point stays and that is recorded.

Pure functions here; the ffmpeg call itself is made by the cut step on OCI3.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from itertools import accumulate, chain
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict, cast

from src.autoslice import subtitle_display_limits
from src.autoslice.subtitle_display_limits import display_width
from src.autoslice.subtitle_validation import _LEADING_PUNCT_RE
from src.autoslice.surface_canon import canonicalize_expected_value_surfaces
from src.autoslice.text.surface_canon import (
    canonicalize_caption_display_surfaces,
    canonicalize_hard_meme_surfaces,
)

from . import numeral_norm, text_overlap
from .numeral_norm import NumberHit, SpanMask
from .subtitle_shape import RELAXED, legal_breaks
from .unshapeable import UnshapeableText, unshapeable_why  # noqa: F401 - the refusal other steps catch and word

if TYPE_CHECKING:
    from .srt_text import TimedText
    from .subtitle_track import TrackCue


class SubtitleAudit(Protocol):
    DEFAULT_MAX_VISUAL_LINES: int
    DEFAULT_MAX_VISUAL_LINE_CHARS: int
    LONG_STATIC_CUE_SECONDS: float


class CanonHit(TypedDict):
    surface: str
    canonical: str
    authority: str
    count: int


class CanonEvent(CanonHit):
    cue_id: int | None


class NumberEvent(NumberHit):
    cue_id: int | None


class RepeatEvent(TypedDict):
    cue_id: int | None
    kind: str


class LoneChar(TypedDict):
    start_s: float
    end_s: float
    text: str
    action: str
    why: str


class TimedWord(TypedDict):
    abs_start_s: float
    abs_end_s: float
    text: str


class NormalizeLog(TypedDict):
    canon_replacements: list[CanonEvent]
    extra_cues_from_split: int
    adjacent_repeats: list[RepeatEvent]
    lone_chars: list[LoneChar]
    numerals: list[NumberEvent]

REPO_ROOT = Path(__file__).resolve().parents[3]
SNAP_RADIUS_S = 0.5          # the cut point may move at most this far
SNAP_PROBE_S = 1.0           # silencedetect window on each side of the point
SILENCE_NOISE_DB = -38       # as the lane's A7 check
SILENCE_MIN_S = 0.1          # as the lane's A7 check


def _audit() -> SubtitleAudit:
    return cast(SubtitleAudit, subtitle_display_limits)


def text_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


# ----- canon (FMR A8) -----------------------------------------------------------------------
_LAUGH_TOKEN = re.compile(r"[（(]\s*笑\s*[)）]")
_LAUGH_SOUND = re.compile(r"[哈呵嘿嘻]{2,}")   # 哈哈哈哈 and kin: laughter written out as a sound (U112)


def strip_laughter(text: str) -> str:
    """No laughter in the subtitle (U112, SUB-26): （笑） tokens and laughter written as sounds (哈哈哈) are removed;
    punctuation left dangling at the start of the remaining text is dropped."""
    text = _LAUGH_SOUND.sub("", _LAUGH_TOKEN.sub("", text))
    text = re.sub(r"^[\s。，、！？!?,.…]+", "", text)
    return re.sub(r"\s{2,}", " ", text).strip()


_BILIBILI_STICKER = re.compile(r"\[[\u4e00-\u9fffA-Za-z0-9]{1,12}_[\u4e00-\u9fffA-Za-z0-9]{1,12}\]")


def strip_bilibili_stickers(text: str) -> tuple[str, list[CanonHit]]:
    """Strip Bilibili official emote codes (e.g. [兔兔岛_睡觉]) from rendered subtitle/display text while raw danmaku evidence keeps them."""
    hits: list[CanonHit] = []
    for m in _BILIBILI_STICKER.finditer(text):
        hits.append({"surface": m.group(0), "canonical": "", "authority": "bilibili-sticker-strip", "count": 1})
    if not hits:
        return text, []
    cleaned = _BILIBILI_STICKER.sub("", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned, hits


def canon_text(text: str) -> tuple[str, list[CanonHit]]:
    """Apply the repo's surface canon with its own rule functions; returns the text and every replacement.
    The expected-value canon (names and works, TASK-5 item 4) runs too, so 写法 is unified and 念法 is not touched."""
    replacements: list[CanonHit] = []
    for fn in (strip_bilibili_stickers, canonicalize_hard_meme_surfaces, canonicalize_caption_display_surfaces,
               canonicalize_expected_value_surfaces):
        text, hits = fn(text)
        replacements.extend(cast(list[CanonHit], hits))
    return text, replacements


def canon_text_only(text: str) -> str:
    """Pure text-only projection of `canon_text` for algebraic idempotence verification."""
    return canon_text(text)[0]


# ----- numerals (U136) ----------------------------------------------------------------------
# Delegated to pure stdlib contract-guarded engine `numeral_norm.py`.
yuri_topic = numeral_norm.yuri_topic
numerals = numeral_norm.numerals


def _danmaku_row_in_cue_window(row: Mapping[str, object], cue: Mapping[str, object], *, gift_window_s: float, chat_before_s: float, chat_after_s: float) -> bool:
    raw_t = row.get("t_s")
    if not isinstance(raw_t, (int, float)) or isinstance(raw_t, bool) or not math.isfinite(raw_t):
        return False
    kind = str(row.get("type") or row.get("kind") or "").strip().lower()
    before_s = gift_window_s if kind in {"gift", "sc", "guard"} else chat_before_s
    cs, ce = cue.get("start_s"), cue.get("end_s")
    if isinstance(cs, (int, float)) and not isinstance(cs, bool) and isinstance(ce, (int, float)) and not isinstance(ce, bool):
        return (float(cs) - before_s) <= float(raw_t) <= (float(ce) + chat_after_s)
    return -before_s <= float(raw_t) <= 600.0 + chat_after_s


def _convertible_quantity_spans(raw: str, base_spans: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Exact [pos, r_u) spans of genuine convertible quantities in `raw` via numeral_norm's authoritative guards."""
    shield, prot_only, atom_ends = numeral_norm._build_initial_shields(raw, base_spans or None)
    out: list[tuple[int, int]] = []
    pos, n = 0, len(raw)
    while pos < n:
        if shield[pos]:
            pos += 1
            continue
        if raw[pos] in numeral_norm._N_CN and (pos == 0 or pos in atom_ends or raw[pos - 1] not in numeral_norm._N_ALL):
            k = numeral_norm._scan_maximal_cn_cluster(raw, pos)
            unit = numeral_norm._match_longest_unit(raw, k) if k > pos else None
            if unit is not None:
                hits_here: list[numeral_norm.NumberHit] = []
                nxt = numeral_norm._consume_quantity_at(raw, pos, k, unit, shield, prot_only, atom_ends, [], hits_here)
                if hits_here:
                    out.append((pos, nxt))
                pos = nxt
                continue
            if k - pos >= 2 and not (raw.startswith("零点", pos) and k > pos + 2):
                numeral_norm._mark_shield_range(shield, pos, k)
                pos = k
                continue
        pos += 1
    return out


def derive_protected_spans(clip_dir: Path | None, cues: Sequence[Mapping[str, object]]) -> list[list[tuple[int, int]] | None] | None:
    """Derive read-only per-cue protected spans (confirmed read-aloud copies + scoped viewer nicknames)."""
    if clip_dir is None or not cues or not (chat_path := clip_dir / "danmaku/lines.json").is_file():
        return None
    try:
        from . import _numeral_tables, evidence_attach, gift_names, writing_canon

        chat = json.loads(chat_path.read_text(encoding="utf-8"))
        rows = [r for r in (chat if isinstance(chat, list) else ()) if isinstance(r, Mapping)]
        copied = writing_canon._copied_positions(clip_dir, cast("Sequence[TrackCue]", cues))
        is_gram = _numeral_tables.is_grammar_numeral_or_unit
        row_senders: list[tuple[Mapping[str, object], list[str]]] = []
        all_sender_set: set[str] = set()
        for row in rows:
            here = [nm for raw_n in (row.get("sender"), row.get("user"))
                    if isinstance(raw_n, str) and len(nm := raw_n.strip()) >= 2 and not nm.isdigit() and gift_names.is_sender(nm)]
            if here:
                row_senders.append((row, here))
                all_sender_set.update(here)
        non_grammar_all = sorted((n for n in all_sender_set if not is_gram(n)), key=len, reverse=True)
        out: list[list[tuple[int, int]] | None] = []
        any_found = False
        for idx, cue in enumerate(cues, 1):
            raw = str(cue.get("text") or "")
            spans: list[tuple[int, int]] = []
            if pos_set := copied.get(idx):
                joined = writing_canon.join_lines(raw)
                raw_ns = [i for i, ch in enumerate(raw) if not ch.isspace()]
                rank_map = {p: rk for rk, p in enumerate(i for i, ch in enumerate(joined) if not ch.isspace())}
                spans.extend((raw_ns[rk], raw_ns[rk] + 1) for jp in sorted(pos_set) if (rk := rank_map.get(jp)) is not None and rk < len(raw_ns))
            # 1) Explicit thank-you sender slots (session-wide for delayed gift/SC thanks; grammar handles only match whole slot).
            for ss, se, slot_txt in [
                *((a, b, s) for a, b, s, _o, _t in gift_names.sender_places(raw)),
                *gift_names._bare_sender_places(raw),
            ]:
                if slot_txt.strip() in all_sender_set:
                    spans.append((ss, se))
                else:
                    for nick in non_grammar_all:
                        start = raw.find(nick, ss, se)
                        while start >= 0:
                            spans.append((start, start + len(nick)))
                            start = raw.find(nick, start + len(nick), se)
            # 2) Nearby active non-grammar viewer nicknames in this cue's temporal window.
            nearby = sorted({
                nick for row, here in row_senders
                if _danmaku_row_in_cue_window(row, cue, gift_window_s=gift_names.WINDOW_S,
                                              chat_before_s=evidence_attach.DANMAKU_BEFORE_S, chat_after_s=evidence_attach.DANMAKU_AFTER_S)
                for nick in here if not is_gram(nick)
            }, key=len, reverse=True)
            q_spans = _convertible_quantity_spans(raw, spans) if nearby else ()
            for nick in nearby:
                start = raw.find(nick)
                while start >= 0:
                    end = start + len(nick)
                    if not any(qs < end and qe > start and (qs < start or qe > end) for qs, qe in q_spans):
                        spans.append((start, end))
                    start = raw.find(nick, end)
            any_found = any_found or bool(spans)
            out.append(spans or None)
        return out if any_found else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def numeral_cues(
    cues: Sequence[TrackCue],
    *,
    protected_spans: Sequence[SpanMask | None] | None = None,
) -> tuple[list[TrackCue], list[NumberHit]]:
    """Apply numerals() over a cue track using local dialogue-window yuri fixed-point semantics."""
    single = None if numerals is numeral_norm.numerals else numerals
    out, hits = numeral_norm.numeral_cues(cues, protected_spans=protected_spans, single_fn=single)
    return cast("list[TrackCue]", out), hits


# ----- shape (FMR A2/A3) --------------------------------------------------------------------
_BREAK_CHARS = "，。！？、,.!?…；;：: "


def _split_point(text: str, target: float, anchors: frozenset[int] = frozenset(), level: int = 0) -> int:
    """Index whose prefix is nearest `target` in display width, at a word boundary, preferring a source-sentence
    boundary (`anchors`: indices of `text`), then a pause within 4 of it.  `level`: how much of the word protection is
    given up (subtitle_shape.legal_breaks)."""
    def allowed(i: int) -> bool:
        following = text[i:].lstrip()
        return bool(text[:i].strip()) and bool(following) and not _LEADING_PUNCT_RE.match(following)

    legal = [i for i in legal_breaks(text, level) if allowed(i)]
    if not legal:
        raise ValueError("subtitle has no legal word boundary")
    reach = list(accumulate(display_width(ch) for ch in text))          # reach[i - 1]: width of text[:i]
    pauses = [i for i in legal if text[i - 1] in _BREAK_CHARS and abs(reach[i - 1] - target) <= 4]
    return min([i for i in legal if i in anchors] or pauses or legal, key=lambda i: (abs(reach[i - 1] - target), i))


def _chunks(text: str, parts: int, anchors: frozenset[int] = frozenset(), level: int = 0) -> list[str]:
    """Split text into `parts` pieces of roughly equal display width.  `anchors`: visible-character offsets of `text`
    where a source sentence begins (the source segments count characters); a cut there is preferred."""
    pieces: list[str] = []
    rest = text
    for left in range(parts, 1, -1):
        done = text_len(text) - text_len(rest)
        here = frozenset(_index_for_visible(rest, a - done) for a in anchors if a > done)
        cut = _split_point(rest, math.ceil(display_width(rest) / left), here, level)
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    pieces.append(rest)
    return [p for p in pieces if p]


def _index_for_visible(text: str, visible: int) -> int:
    count = 0
    for index, ch in enumerate(text):
        if not ch.isspace():
            count += 1
            if count >= visible:
                return index + 1
    return len(text)


def wrap_lines(text: str, max_lines: int, max_chars: int, level: int = 0) -> list[str]:
    """Lines for one piece, each within max_chars of display width.  Caller guarantees the piece fits."""
    text = text.strip()
    if display_width(text) <= max_chars:
        return [text]
    lines = _chunks(text, max_lines, level=level)
    return lines


def _fit_pieces(text: str, need: int, min_need: int, max_need: int, audit: SubtitleAudit,
                anchors: frozenset[int] = frozenset()) -> tuple[list[str], list[list[str]]]:
    # Try the duration-driven count first, as before; if fragments merge back into an invalid long line,
    # also try the smaller feasible counts before declaring the text unsplittable.
    # A break that keeps every name and foreign word whole first; when the text has none (a run longer than a line), the
    # protection is given up level by level rather than the clip (a viewer's hyphenated Latin name of 18
    # letters after two characters stopped a clip of the first unattended round).
    for level, need in ((lv, n) for lv in RELAXED for n in chain(range(need, max_need + 1), range(min_need, need))):
        try:
            pieces = _merge_fragments([text] if need == 1 else _chunks(text, need, anchors, level))
            wrapped = [wrap_lines(piece, audit.DEFAULT_MAX_VISUAL_LINES, audit.DEFAULT_MAX_VISUAL_LINE_CHARS, level)
                       for piece in pieces]
        except ValueError:
            continue
        if all(len(lines) <= audit.DEFAULT_MAX_VISUAL_LINES
               and all(display_width(line) <= audit.DEFAULT_MAX_VISUAL_LINE_CHARS for line in lines)
               and not any(_LEADING_PUNCT_RE.match(line) for line in lines[1:])
               for lines in wrapped):
            return pieces, wrapped
    raise UnshapeableText("cannot split subtitle within visual limits without starting a line with punctuation"
                          f": {text[:60]!r}")


def _source_clock(text: str, start_s: float, end_s: float,
                  segments: Sequence[Mapping[str, float]] | None) -> list[tuple[int, int, float, float]] | None:
    """(first visible offset, end offset, start_s, end_s) per source sentence of a merged line, or None when the
    segments do not describe this text and span (the line was changed after they were made)."""
    if not segments or sum(int(seg["chars"]) for seg in segments) != text_len(text):
        return None
    if abs(float(segments[0]["start_s"]) - start_s) > 1e-6 or abs(float(segments[-1]["end_s"]) - end_s) > 1e-6:
        return None
    clock, offset = [], 0
    for seg in segments:
        clock.append((offset, offset + int(seg["chars"]), float(seg["start_s"]), float(seg["end_s"])))
        offset += int(seg["chars"])
    return clock


def _clock_time(clock: Sequence[tuple[int, int, float, float]], offset: int, *, ending: bool) -> float:
    """Time of a cut at visible `offset`: the source sentence's own edge on a sentence boundary, else the proportion
    inside the one source sentence the cut falls in."""
    for first, end, begin_s, finish_s in clock:
        if (first < offset <= end) if ending else (first <= offset < end):
            if offset == (end if ending else first):
                return finish_s if ending else begin_s
            return begin_s + (finish_s - begin_s) * (offset - first) / (end - first)
    raise ValueError("cut outside the merged line")


def split_cue(text: str, start_s: float, end_s: float, audit: SubtitleAudit,
              segments: Sequence[Mapping[str, float]] | None = None) -> list[TimedText]:
    """One or more cues covering the same span, each within the lane's visual limits.  `segments`: the source
    sentences a merged line was made of ({start_s, end_s, chars} in order); cuts then prefer their boundaries and take
    the sources' own times there, so no cut time is interpolated across two sources."""
    cap_chars = audit.DEFAULT_MAX_VISUAL_LINES * audit.DEFAULT_MAX_VISUAL_LINE_CHARS
    duration = end_s - start_s
    min_need = max(math.ceil(display_width(text) / cap_chars), 1)
    max_need = max(1, text_len(text))
    need = min(max(min_need, math.ceil(duration / audit.LONG_STATIC_CUE_SECONDS)), max_need)
    clock = _source_clock(text, start_s, end_s, segments)
    anchors = frozenset(first for first, _end, _a, _b in clock[1:]) if clock else frozenset()
    try:
        pieces, wrapped = _fit_pieces(text, need, min_need, max_need, audit, anchors)
    except ValueError:
        if not anchors:
            raise
        pieces, wrapped = _fit_pieces(text, need, min_need, max_need, audit)
    if clock:
        out: list[TimedText] = []
        offset = 0
        for piece, lines in zip(pieces, wrapped, strict=True):
            width = text_len(piece)
            out.append({"start_s": _clock_time(clock, offset, ending=False),
                        "end_s": _clock_time(clock, offset + width, ending=True), "text": "\n".join(lines)})
            offset += width
        return out
    total = sum(max(1, text_len(p)) for p in pieces)
    out = []
    cursor = start_s
    for index, (piece, lines) in enumerate(zip(pieces, wrapped, strict=True)):
        share = max(1, text_len(piece)) / total
        end = end_s if index == len(pieces) - 1 else cursor + duration * share
        out.append({"start_s": cursor, "end_s": end, "text": "\n".join(lines)})
        cursor = end
    return out


def shape_decided_cues(cues: Sequence[TimedText]) -> list[TimedText]:
    """Apply visual shape to decided text without changing its words or outside times."""
    audit = _audit()
    shaped: list[TimedText] = []
    for cue in cues:
        text = cue['text']
        if '\n' not in text and display_width(text) <= audit.DEFAULT_MAX_VISUAL_LINE_CHARS:
            shaped.append(cue)
            continue
        pieces = split_cue(' '.join(text.split()), cue['start_s'], cue['end_s'], audit,
                           cast('dict[str, Sequence[Mapping[str, float]]]', cue).get('segments'))
        if ''.join(text.split()) != ''.join(''.join(piece['text'].split()) for piece in pieces):
            raise ValueError('subtitle shaping changed decided text')
        shaped.extend(pieces)
    return shaped


def _merge_fragments(pieces: list[str]) -> list[str]:
    """A split never cuts one sentence down to a one-character piece (any character: the pieces are parts of one
    utterance, one speaker, touching; punctuation is not a character here - 「对。」 is one, as the release check reads
    it).  Lone characters between cues are join_lone_chars'."""
    merged = list(pieces)
    index = 0
    while index < len(merged) and len(merged) > 1:
        if sum(ch.isalnum() for ch in merged[index]) <= 1:
            if index > 0:
                merged[index - 1] = merged[index - 1] + merged[index]
                del merged[index]
                index -= 1
                continue
            merged[index + 1] = merged[index] + merged[index + 1]
            del merged[index]
            continue
        index += 1
    return merged


# A reading's words that belong to a neighbouring sentence are trimmed by overlap_join.trim_reading (U159: decided by
# the whole-clip readings, so a real repeat is kept); the old longest-overlap trim that lived here is gone.


def words_in_cue(words: Sequence[TimedWord], start_s: float, end_s: float) -> str:
    """Word-level timing, when a listening or ASR output has it: keep only the words whose middle lies in the cue."""
    kept = [str(w["text"]) for w in words
            if start_s - 0.5 <= (float(w["abs_start_s"]) + float(w["abs_end_s"])) / 2 <= end_s + 0.5]
    return "".join(kept).strip()


# The ASR join tolerance: two cues closer than this (or overlapping) may be one speech recorded twice (the same window
# the doubt scan uses, doubt_policy / stage_impl ±0.3 s).
ADJACENT_JOIN_S = 0.3


def _adjacent_overlap(prev_norm: str, cur_norm: str, *, min_len: int = 3) -> tuple[str, int]:
    """(kind, k) of a repeat at the join of two sentences, or ("", 0).  tail: the end of the previous sentence is the
    start of this one; head: both start with the same words.  Both at least `min_len` normalised characters."""
    for k in range(min(len(prev_norm), len(cur_norm)), min_len - 1, -1):
        if prev_norm[-k:] == cur_norm[:k]:
            return "tail", k
    for k in range(min(len(prev_norm), len(cur_norm)), min_len - 1, -1):
        if prev_norm[:k] == cur_norm[:k]:
            return "head", k
    return "", 0


def join_repeat(prev: TimedText | None, cue: TimedText) -> str:
    """A doubt reason, never an edit (TASK-9): the cue starts with the words that end (tail) or start (head) the
    previous cue and the two touch or overlap.  That is either one speech recorded by two cues or the speaker repeating
    or restarting (我们这最 / 我们最近由于…); only the adjudicator, reading both cues in context, can tell which.
    Returns the reason text, or "" when there is no such repeat."""
    if prev is None or float(cue["start_s"]) - float(prev["end_s"]) > ADJACENT_JOIN_S:
        return ""
    kind, k = _adjacent_overlap(text_overlap.key(str(prev["text"])), text_overlap.key(str(cue["text"])))
    if not kind:
        return ""
    where = "结尾" if kind == "tail" else "开头"
    return f"本句开头 {k} 个字与上一句{where}相同且两句时间相接：可能是同一段话被识别了两次，也可能是说话人重复或改口"


def release_min_cue_s() -> float:
    """The release check's shortest cue (subtitle_validation.validate_srt_text min_cue_ms), read, not copied."""
    from src.autoslice.subtitle_validation import validate_srt_text

    return cast(float, (validate_srt_text.__kwdefaults__ or {}).get("min_cue_ms", 300)) / 1000


def release_contiguous_gap_s() -> float:
    """The largest gap across which the repo's producer joins a release-rejected cue into its neighbour
    (cue_split_hygiene.merge_release_grade_cues contiguous_gap_ms), read, not copied.  A wider gap is a silence: a
    lone character is never joined across it (80-package-delivery: 不能为凑字数跨静音并句)."""
    from src.autoslice.cue_split_hygiene import merge_release_grade_cues

    return cast(float, (merge_release_grade_cues.__kwdefaults__ or {}).get("contiguous_gap_ms", 150)) / 1000


def lone_char_positions(cues: Sequence[TrackCue], *, context_verified: set[int] | None = None) -> list[int]:
    """0-based positions of the cues the release check rejects as an isolated single character
    (subtitle_validation SRT_SINGLE_CJK_CHARACTER).  The check itself decides: its closed set of standalone utterances
    (interjections, 有, 噗) and its adjacent name-echo exemption are inherited, never restated here."""
    from src.autoslice.subtitle_validation import validate_srt_text

    from .subtitle_track import format_blocks

    verdict = validate_srt_text(format_blocks(cues, labels=False), context_verified_cue_numbers=context_verified)
    return sorted({int(e["block"]) - 1 for e in verdict["errors"] if e.get("code") == "SRT_SINGLE_CJK_CHARACTER"})


def _join_text(left: str, right: str) -> str:
    """Two cues read as one line: no comma added where either side already has punctuation at the join (the joining
    of merge_release_grade_cues)."""
    if re.search(r"[，。！？!?,、…~—]$", left) or re.search(r"^[，。！？!?,、…~—]", right):
        return left + right
    return left + "，" + right


def join_lone_chars(cues: Sequence[TrackCue], *, one_speaker: bool = False,
                    clip_dir: Path | None = None) -> tuple[list[TrackCue], list[LoneChar]]:
    """No isolated content character on its own line (80-package-delivery, lidousha-srt-release-policy.v1): a cue the
 release check rejects as a lone character joins the neighbouring cue of the same speaker that touches it (gap at
 most release_contiguous_gap_s; the nearer side, the next one on a tie, as the repo's producer does). Never across
 a silence and never into another speaker's line; nothing is added. A lone character that no such neighbour can
 take is not subtitled (频道主, U138: 「对」「那」能分就分出来，不能分出来可以不进入字幕，不计入打分; an exception for
 isolated single characters only, decided by the release check itself, never widened to other cues). Two cues are
 the same speaker when both carry the same `speaker` label, or when the caller says the session has one speaker
 (`one_speaker`); unlabelled cues of a linked session are left for the step that labels them (step 4), so nothing
 is dropped before the speaker is known. The joined cue is shaped again (split_cue) so it stays within the lane's
 visual limits. Returns the cues and one row per lone character:
 {"start_s", "end_s", "text", "action": "joined_prev" | "joined_next" | "dropped" | "deferred", "why"}. The scorer
 applies the same function to the truth (score.lone_char_rule), so a dropped character counts on neither side."""
    from . import context_single_char
    from .subtitle_track import plain_text

    gap_max = release_contiguous_gap_s()
    out = [cast("TrackCue", dict(c)) for c in cues]
    rows: list[LoneChar] = []
    settled: set[tuple[float, str]] = set()

    def same(a: TrackCue, b: TrackCue) -> bool:
        return one_speaker or (bool(a.get("speaker")) and a.get("speaker") == b.get("speaker"))

    while True:
        target: tuple[int, list[tuple[float, str, int]] | None] | None = None
        verified = context_single_char.verified_cue_numbers(clip_dir, out)
        for pos in lone_char_positions(out, context_verified=verified or None):
            cue = out[pos]
            key = (round(float(cue["start_s"]), 3), str(cue["text"]))
            if key in settled:
                continue
            sides = []
            for side, nb in (("prev", pos - 1), ("next", pos + 1)):
                if not 0 <= nb < len(out):
                    continue
                gap = (float(cue["start_s"]) - float(out[nb]["end_s"]) if side == "prev"
                       else float(out[nb]["start_s"]) - float(cue["end_s"]))
                if -1e-6 <= gap <= gap_max + 1e-6 and same(cue, out[nb]):
                    sides.append((round(max(0.0, gap), 6), side, nb))
            if not sides:
                if not one_speaker and not cue.get("speaker"):
                    rows.append({"start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]),
                                 "text": plain_text(str(cue["text"])), "action": "deferred",
                                 "why": "说话人未知（联动场次，待第 4 步标出说话人后再并或不出字幕）"})
                    settled.add(key)
                    continue
                target = (pos, None)
                break
            target = (pos, sides)
            break
        if target is None:
            return out, rows
        if target[1] is None:   # no same-speaker neighbour touches it: not subtitled (U138)
            pos = target[0]
            cue = out.pop(pos)
            rows.append({"start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]),
                         "text": plain_text(str(cue["text"])), "action": "dropped",
                         "why": f"两侧没有同一说话人、间隔不超过 {gap_max:.2f} 秒的句子（不跨静音、不并进别人的话），不出字幕"})
            continue
        pos = target[0]
        cue = out[pos]
        for _gap, side, nb in sorted(target[1]):     # the nearer side first; the other when the nearer cannot take it
            first, second = (out[nb], out[pos]) if side == "prev" else (out[pos], out[nb])
            text = _join_text(plain_text(str(first["text"])), plain_text(str(second["text"])))
            start, end = float(first["start_s"]), float(second["end_s"])
            extra = {k: v for k, v in out[nb].items() if k not in {"start_s", "end_s", "text"}}
            try:
                pieces = [cast("TrackCue", dict(extra, **piece)) for piece in split_cue(text, start, end, _audit())]
            except UnshapeableText:
                continue
            rows.append({"start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]),
                         "text": plain_text(str(cue["text"])),
                         "action": f"joined_{side}", "why": f"并入同一说话人紧挨着的句子：{text}"})
            lo, hi = min(pos, nb), max(pos, nb)
            out[lo:hi + 1] = pieces
            break
        else:   # every neighbour that could take it has no layout once joined: the character stays as it is, named
            rows.append({"start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]),
                         "text": plain_text(str(cue["text"])), "action": "unjoined",
                         "why": "紧挨着的同一说话人的句子并进去后排不下（超出每条行数/每行字数的限制），保持原样，不改字"})
            settled.add((round(float(cue["start_s"]), 3), str(cue["text"])))


def contentless(text: str) -> bool:
    """A line with no content: laughter, filler sounds and punctuation only (嗯、啊、呃、哎呀、哈哈哈).  The one definition
    is package_guards.spoken_chars, the count of real speech characters step 8's check of speech without subtitles uses:
    a line with none is not speech by that check either."""
    from . import package_guards
    from .subtitle_track import plain_text

    return package_guards.spoken_chars(plain_text(text)) == 0


def drop_contentless(cues: Sequence[TrackCue]) -> tuple[list[TrackCue], list[LoneChar]]:
    """No line without content (维护者; 副句、非人声与无内容句不出字幕): a cue that `contentless` says is a sound
    only is not subtitled, whoever says it.  join_lone_chars cannot catch it: the release check lets a lone interjection
    stand as a complete utterance (subtitle_validation._CJK_SINGLE_STANDALONE_UTTERANCES), so it is never rejected and
    never in `lone_chars`.  It is not joined into a neighbour either: nothing is added to a line that has its own words.
    Run after the speakers are labelled (step 4), on the one track.  Returns the cues and one row per cue left out
    ({start_s, end_s, text, action: "dropped", why}, as join_lone_chars' rows)."""
    from .subtitle_track import plain_text

    kept: list[TrackCue] = []
    rows: list[LoneChar] = []
    for cue in cues:
        text = plain_text(str(cue["text"]))
        if contentless(text):
            rows.append({"start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]), "text": text, "action": "dropped",
                         "why": "整句只有语气词或笑声，没有内容，不出字幕（任何说话人都一样）"})
        else:
            kept.append(cue)
    return kept, rows


def release_shape(
    cues: Sequence[TrackCue],
    *,
    one_speaker: bool = False,
    clip_dir: Path | None = None,
    protected_spans: Sequence[SpanMask | None] | None = None,
) -> tuple[list[TrackCue], list[LoneChar]]:
    """The release shape of a cue list, the one function every subtitle writer passes through (step 3's assembly, the
    import, step 4's labels, a review fix): numeral_cues (U136 number spelling), _sequence (no overlap, no cue under
    the release minimum), then join_lone_chars (no isolated content character).  `one_speaker`: see join_lone_chars.
    Returns (cues, join_lone_chars' rows: what was joined or not subtitled, for the writer to record)."""
    masks = protected_spans if protected_spans is not None else derive_protected_spans(clip_dir, cues)
    return join_lone_chars(_sequence(numeral_cues(cues, protected_spans=masks)[0]), one_speaker=one_speaker, clip_dir=clip_dir)


def _sequence(cues: Sequence[TrackCue]) -> list[TrackCue]:
    """Release subtitles never overlap in time (subtitle_validation SRT_CUE_OVERLAP, the upload lane's contract) and
    no cue is shorter than the release minimum (SRT_CUE_TOO_SHORT).  Two lines that overlap (two people talking at
    once, U110) become two consecutive lines in start order, both kept: the boundary is the later line's own start, or
    later when the earlier line has not yet had its share of the shared time (by text length); each side keeps at
    least the release minimum.  No line ends later than the latest end the producer wrote (the media end is not known
    here; SRT_END_AFTER_MEDIA).  Text and every other key (speaker) are untouched."""
    min_s = release_min_cue_s()
    out = [cast("TrackCue", dict(c)) for c in sorted(cues, key=lambda c: (float(c["start_s"]), float(c["end_s"])))]
    cap = max((float(c["end_s"]) for c in out), default=0.0)
    for index in range(1, len(out)):
        a, b = out[index - 1], out[index]
        a0, a1, b0, b1 = float(a["start_s"]), float(a["end_s"]), float(b["start_s"]), float(b["end_s"])
        if b0 < a1 - 1e-9:
            la, lb = max(1, len(text_overlap.key(str(a["text"])))), max(1, len(text_overlap.key(str(b["text"]))))
            share = a0 + (min(a1, b1) - a0) * la / (la + lb)
            boundary = min(max(b0, share, a0 + min_s), cap - min_s)
            a["end_s"], b["start_s"] = boundary, boundary
            b["end_s"] = min(max(b1, boundary + min_s), cap)
    for index, cue in enumerate(out):
        need = min_s - (float(cue["end_s"]) - float(cue["start_s"]))
        if need <= 1e-9:
            continue
        nxt = out[index + 1] if index + 1 < len(out) else None
        prev = out[index - 1] if index > 0 else None
        # the shortfall comes from the free time after the cue, then from the next cue (kept at the minimum), then
        # the free time before it, then the previous cue
        free_after = (float(nxt["start_s"]) - float(cue["end_s"])) if nxt else cap - float(cue["end_s"])
        take = max(0.0, min(need, free_after))
        cue["end_s"] = float(cue["end_s"]) + take
        need -= take
        if need > 1e-9 and nxt is not None:
            give = max(0.0, min(need, float(nxt["end_s"]) - float(nxt["start_s"]) - min_s))
            cue["end_s"] = float(cue["end_s"]) + give
            nxt["start_s"] = float(nxt["start_s"]) + give
            need -= give
        if need > 1e-9:
            free_before = float(cue["start_s"]) - (float(prev["end_s"]) if prev else 0.0)
            take = max(0.0, min(need, free_before))
            cue["start_s"] = float(cue["start_s"]) - take
            need -= take
        if need > 1e-9 and prev is not None:
            give = max(0.0, min(need, float(prev["end_s"]) - float(prev["start_s"]) - min_s))
            prev["end_s"] = float(prev["end_s"]) - give
            cue["start_s"] = float(cue["start_s"]) - give
    return out


def shape_cues(
    cues: Sequence[TimedText],
    *,
    protected_spans: Sequence[SpanMask | None] | None = None,
) -> list[TrackCue]:
    """Canon, number spelling, split and wrap only: the shape of new text for some cues of a list (a review fix), before
    the whole list takes its release shape (release_shape).  Never joins or drops a lone character: that needs the
    neighbours."""
    return normalize_cues(cues, release_shape=False, protected_spans=protected_spans)[0]


def normalize_cues(
    cues: Sequence[TimedText],
    *,
    one_speaker: bool = False,
    release_shape: bool = True,
    protected_spans: Sequence[SpanMask | None] | None = None,
    clip_dir: Path | None = None,
) -> tuple[list[TrackCue], NormalizeLog]:
    """Canon every cue, split and wrap to the lane's visual limits, then the release shape (overlapping lines become
    consecutive, a lone content character joins its same-speaker neighbour: release_shape; `one_speaker` as there).
    The words are the producer's (adjudicator, reviewer fix, import): a repeat at a join is listed in the log
    (`adjacent_repeats`) and never removed here (TASK-9: CPA's choice stands; the old removal deleted real restarts
    such as 我们最近由于… after 我们这最).  Keys other than time and text (speaker) go to every piece.  Returns the
    cues and a log (`lone_chars`: join_lone_chars' rows)."""
    audit = _audit()
    out: list[TrackCue] = []
    replaced: list[CanonEvent] = []
    dups: list[RepeatEvent] = []
    split = 0
    prev: TimedText | None = None
    canoned_cues: list[dict[str, object]] = []
    canon_hits_per_cue: list[list[CanonHit]] = []
    for cue in cues:
        text, hits = canon_text(str(cue["text"]))
        canoned_cues.append(dict(cue, text=text))
        canon_hits_per_cue.append(hits)
    masks = protected_spans if protected_spans is not None else derive_protected_spans(clip_dir, canoned_cues)
    local_yuri = numeral_norm.compute_local_yuri(canoned_cues, protected_spans=masks)
    number_hits: list[NumberEvent] = []
    for idx, (cue, canon_cue, hits, yuri_flag) in enumerate(zip(cues, canoned_cues, canon_hits_per_cue, local_yuri, strict=True)):
        text = str(canon_cue["text"])
        mask = masks[idx] if (masks is not None and idx < len(masks)) else None
        if mask is None:
            text, nums = numerals(text, yuri=yuri_flag)
        else:
            text, nums = numerals(text, yuri=yuri_flag, protected_spans=mask)
        number_hits.extend(cast(NumberEvent, dict(h, cue_id=cue.get("id"))) for h in nums)
        replaced.extend(cast(CanonEvent, dict(h, cue_id=cue.get("id"))) for h in hits)
        plain = " ".join(text.split())
        if not text_overlap.key(plain):
            continue
        here: TimedText = {"start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]), "text": plain}
        if join_repeat(prev, here):
            dups.append({"cue_id": cast("int | None", cue.get("id")),
                         "kind": _adjacent_overlap(text_overlap.key(cast("TimedText", prev)["text"]), text_overlap.key(plain))[0]})
        prev = here
        extra = {k: v for k, v in cue.items() if k not in {"id", "start_s", "end_s", "text"}}
        pieces = split_cue(plain, here["start_s"], here["end_s"], audit)
        if len(pieces) > 1:
            split += len(pieces) - 1
        out.extend(cast("TrackCue", dict(extra, **piece)) for piece in pieces)
    shaped, lone = join_lone_chars(_sequence(out), one_speaker=one_speaker, clip_dir=clip_dir) if release_shape else (out, [])
    return shaped, {"canon_replacements": replaced, "extra_cues_from_split": split, "adjacent_repeats": dups,
                    "lone_chars": lone, "numerals": number_hits}


# ----- silence snapping (FMR A7) ------------------------------------------------------------
def silence_intervals(log_text: str, window_start_s: float) -> list[tuple[float, float]]:
    """Absolute (start, end) of each silence reported by silencedetect; end is inf when unterminated."""
    starts = [float(m) for m in re.findall(r"silence_start: (-?[\d.]+)", log_text)]
    ends = [float(m) for m in re.findall(r"silence_end: (-?[\d.]+)", log_text)]
    out: list[tuple[float, float]] = []
    for index, start in enumerate(starts):
        end = ends[index] if index < len(ends) else math.inf
        out.append((max(0.0, start + window_start_s), end + window_start_s if math.isfinite(end) else math.inf))
    return out


def snap_point(point_s: float, intervals: Sequence[tuple[float, float]], *, role: str) -> float | None:
    """Closest moment to `point_s`, within SNAP_RADIUS_S, that the lane's silence test accepts.

    role "start": the cut begins inside a silence that lasts at least SILENCE_MIN_S from that moment.
    role "end": the cut ends inside a silence that has lasted at least SILENCE_MIN_S before that moment.
    Returns None when no silence qualifies (the point then stays as it was).
    """
    lo, hi = point_s - SNAP_RADIUS_S, point_s + SNAP_RADIUS_S
    best: float | None = None
    for start, end in intervals:
        if role == "start":
            a, b = max(start, lo), min(end - SILENCE_MIN_S, hi)
        else:
            a, b = max(start + SILENCE_MIN_S, lo), min(end, hi)
        if a <= b + 1e-9:
            candidate = min(max(point_s, a), b)
            if best is None or abs(candidate - point_s) < abs(best - point_s):
                best = candidate
    return best
