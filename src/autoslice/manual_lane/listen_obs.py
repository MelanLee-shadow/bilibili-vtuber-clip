"""The subtitle agents' listening as one table of observations shared by all runs of a clip.

An observation is what one listening model heard in one window of the clip's audio.  The listening prompt carries
only the window's lead and tail (listen_single.md), never the agent's reason or any candidate, so the result depends
on nothing but the audio, the model, the window, the speed and the prompt: the three runs of a clip share it.

`window_of`   the window of a set of cues (core = their span, audio = core plus fixed margins).
`ask_blocks`  what an ask hears: the fixed block (blocks_of, the rule table's cap) holding each asked cue, one window per block.
`obs_key`     the exact identity of one observation; equal keys only, no tolerance matching.
`second_sample_reason`  whether a further independent sample of the same window is asked, from a rule table.
`hear`        the table: the stored successful result, else one listening inside the clip's lock, stored if it worked.

The table is `listen/obs/<key>.json` under the clip; the listening window, and so every local and remote file of the
listening, is named after the key (`window_name`), never after the run that asked."""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path

from src.autoslice.text import listen_marks

from . import channel
from .step_io import PROMPTS, _local, _write_atomic
from .text_overlap import letters

NAME_PREFIX = 'AG'      # the name of every window the subtitle agent asked for (cost_summary reads its receipts by it)
SAMPLES = 2             # at most this many independent samples of one window
_TAGS = re.compile('|'.join((listen_marks.NOTE, listen_marks.UNSURE, r'\?')))    # non-speech marks the listening model writes (text.listen_marks): 【哼唱】, （?）; and a bare ?
_CLIP_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_CLIP_LOCKS_GUARD = threading.Lock()


def clip_lock(ctx, what):
    """The runs of one clip share the clip's files: one listening pass at a time (the remote listening directory),
    one reading of the session chat at a time (its downloaded segments)."""
    with _CLIP_LOCKS_GUARD:
        return _CLIP_LOCKS.setdefault((str(ctx.clip_dir), what), threading.Lock())


def listen_prompt_name(linked: bool = False) -> str:
    return 'listen_collab.md' if linked else 'listen_single.md'


def listen_prompt(*, linked: bool = False) -> str:
    """The listening prompt with the channel's fixed fields and shared parts filled; {lead} and {tail} still open."""
    return channel.fill((PROMPTS / listen_prompt_name(linked)).read_text(encoding='utf-8'))


def prompt_sha256(*, linked: bool = False) -> str:
    return hashlib.sha256(listen_prompt(linked=linked).encode('utf-8')).hexdigest()


def clip_audio_sha256(ctx) -> str:
    """The identity of this clip's cut: the sha256 of the ffprobe record step 2 writes with it (size, duration and
    streams of cut.mp4).  The audio itself stays on the media host; a new cut gives a new record and so new keys."""
    return hashlib.sha256((ctx.clip_dir / 'cut/probe.json').read_bytes()).hexdigest()


def window_of(cue_ids: Sequence[int], bcut: Sequence[Mapping], cut_len: float, rules: Mapping) -> dict[str, list[float]]:
    """{audio, core} of the asked cues: core runs from the earliest start to the latest end of those cues, audio is
    core widened by the rule's margins; both are clamped to [0, cut_len].  The cue ids' order and the asker make no
    difference.  Times are in whole milliseconds, the clip's own resolution."""
    by_id = {c['id']: c for c in bcut}
    cues = [by_id[i] for i in cue_ids]
    start, end = max(0.0, min(c['start_s'] for c in cues)), min(cut_len, max(c['end_s'] for c in cues))
    if not start < end:
        raise ValueError('the asked cues have no time inside the clip')
    return {'audio': [round(max(0.0, start - rules['margin_before_s']), 3), round(min(cut_len, end + rules['margin_after_s']), 3)],
            'core': [round(start, 3), round(end, 3)]}


def blocks_of(bcut: Sequence[Mapping], cut_len: float, cap_s: float, min_s: float) -> tuple[tuple[int, ...], ...]:
    """The clip's cues cut into blocks, in time order, each a tuple of cue ids.  Cues with no time inside [0, cut_len]
    are dropped; the rest, ordered by (start, id), are one block, and a block longer than `cap_s` (earliest start to
    latest end) that has more than one cue is cut in two at a boundary between cues.  The gap at a boundary is the
    next cue's start minus the latest end of the cues before it (negative where they overlap).  Cuts leaving both
    sides at least `min_s` long are preferred; with none of those every boundary is a candidate.  The widest gap wins;
    a tie goes to the cut nearest the block's time midpoint (the middle of the gap is the cut's time), then to the
    earlier one.  Both sides are cut again the same way."""
    cues = sorted((c for c in bcut if c['end_s'] > 0 and c['start_s'] < cut_len), key=lambda c: (c['start_s'], c['id']))
    return _cut(cues, cap_s, min_s) if cues else ()


def _cut(cues: Sequence[Mapping], cap_s: float, min_s: float) -> tuple[tuple[int, ...], ...]:
    start, end = cues[0]['start_s'], max(c['end_s'] for c in cues)
    if len(cues) == 1 or end - start <= cap_s:
        return (tuple(c['id'] for c in cues),)
    middle = (start + end) / 2
    cuts = []         # (gap, distance of the cut's time from the block's middle, position, both sides long enough)
    before = cues[0]['end_s']
    for i in range(1, len(cues)):
        left_end = before                       # the latest end among cues[:i]
        gap = cues[i]['start_s'] - left_end
        long_enough = left_end - start >= min_s and max(c['end_s'] for c in cues[i:]) - cues[i]['start_s'] >= min_s
        cuts.append((gap, abs((left_end + cues[i]['start_s']) / 2 - middle), i, long_enough))
        before = max(before, cues[i]['end_s'])
    pool = [c for c in cuts if c[3]] or cuts
    _gap, _away, at, _ok = min(pool, key=lambda c: (-c[0], c[1], c[2]))
    return _cut(cues[:at], cap_s, min_s) + _cut(cues[at:], cap_s, min_s)


def covering(blocks: Sequence[Sequence[int]], cue_ids: Sequence[int]) -> tuple[tuple[int, ...], ...]:
    """The blocks that hold any of the asked cues, in time order."""
    asked = set(cue_ids)
    return tuple(tuple(b) for b in blocks if not asked.isdisjoint(b))


def ask_blocks(cue_ids: Sequence[int], bcut: Sequence[Mapping], cut_len: float, rules: Mapping) -> list[dict]:
    """The audio an ask for these cues hears, the one definition: the blocks of the clip (`blocks_of` with the rule table's
    cap and minimum) that hold any asked cue, in time order, each with the window of the whole block: {cue_ids: the
    block's cues, asked: those of them that were asked, audio, core, asked_window: the window of the asked cues alone, only
    for the screen's question whether they are already answered}.  Asking for any other cue of a block asks for the same
    window."""
    cap = rules['blocks']
    found = covering(blocks_of(bcut, cut_len, cap['cap_s'], cap['min_s']), cue_ids)
    if not found:
        raise ValueError('the asked cues have no time inside the clip')
    return [{'cue_ids': list(block), 'asked': [i for i in sorted(set(cue_ids)) if i in block],
             **window_of(block, bcut, cut_len, rules),
             'asked_window': window_of([i for i in block if i in cue_ids], bcut, cut_len, rules)} for block in found]


def model_id(model: Mapping) -> str:
    return f"{model['slug']}:{model['name']}"


def obs_key(clip_audio_sha256: str, model: str, sent_audio: Sequence[float], sent_core: Sequence[float], tempo: float,
            listen_prompt_sha256: str, sample: int) -> str:
    """The identity of one observation.  A key is equal or it is another observation: the times and the speed are
    compared as they are, nothing near enough counts (that matching is not transitive: it would depend on who asked first)."""
    payload = [clip_audio_sha256, model, list(sent_audio), list(sent_core), tempo, listen_prompt_sha256, int(sample)]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode('utf-8')).hexdigest()


def window_name(key: str) -> str:
    return NAME_PREFIX + key


def _lines(record: Mapping) -> list[str]:
    return [str(line.get('text', '')) if isinstance(line, Mapping) else str(line) for line in record.get('lines') or []]


def spoken(record: Mapping | None) -> bool:
    """Whether the heard record has a line of speech (a line that is only a mark such as 【哼唱】 is not)."""
    return record is not None and any(letters(_TAGS.sub('', text)) for text in _lines(record))


def second_sample_reason(sample0: Mapping | None, cue_ids: Sequence[int], readings: Mapping, name_hints: Mapping,
                         rules: Mapping) -> str | None:
    """Why a second independent sample of this window is asked, or None.  `sample0` is the first sample's record (None:
    nothing was heard, nothing to repeat).  The rule table is `rules['second_sample']['rules']`; a rule is on when true:
    sample0_empty (no spoken line was heard) and name_candidate (an asked cue has a proper-name or person-name candidate
    in `name_hints`, {cue id: names}).  `readings` is each cue's text by the recognisers: no rule reads it, because
    drafts that disagree are no reason to listen again (the agents ask for that themselves)."""
    table = rules['second_sample']['rules']
    if sample0 is None:
        return None
    if table.get('sample0_empty') and not spoken(sample0):
        return 'sample0_empty'
    if table.get('name_candidate') and any(name_hints.get(i) for i in cue_ids):
        return 'name_candidate'
    return None


def differences(first: Mapping, second: Mapping) -> list[dict[str, str]]:
    """Where two samples' texts differ: [{'before', 'sample0', 'sample1'}], empty when they read the same."""
    a, b = (''.join(_lines(r)) for r in (first, second))
    return [{'before': a[max(0, i1 - 6):i1], 'sample0': a[i1:i2], 'sample1': b[j1:j2]}
            for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if tag != 'equal']


def success(result: Mapping | None) -> bool:
    """A result the table keeps: the model answered and there is something in the answer."""
    record = result.get('record') if result else None
    return isinstance(record, Mapping) and record.get('status') == 'OK' and bool(record.get('lines'))


def table_path(ctx, key: str) -> Path:
    return _local(ctx, f'listen/obs/{key}.json')


def stored_form(result: Mapping) -> dict:
    """What the table keeps of a result: everything of the observation, nothing of the asker (its cue ids and reasons)."""
    window = result['window']
    return {**result, 'window': {k: window[k] for k in ('win', 'audio', 'core', 'tempo')}}


def shared_result(stored: Mapping, window: Mapping, *, with_usage: bool = False) -> dict:
    """A stored observation as the asking run's result: its own window, and its usage only for the run that records it
    (`claim`); any other run is not charged and a cost summary does not count it twice."""
    return {'window': dict(window), **{k: v for k, v in stored.items() if k != 'window' and (with_usage or k != 'usage')}}


def hear(path: Path, lock, listen: Callable[[], tuple[dict | None, str]]) -> tuple[dict | None, str, bool]:
    """(result, problem, reused).  The table's stored result when there is one; else `listen()` once, inside `lock`
    (every run of the clip takes the same one, and a run that waited for it finds what the one before it stored), and
    a result that `success` is stored, its usage not yet recorded by any trace.  A failed, empty or PENDING one is not: the
    next asker hears again."""
    with lock:
        if path.is_file():
            return json.loads(path.read_text(encoding='utf-8'))['result'], '', True
        result, problem = listen()
        if success(result):
            _write_atomic(path, json.dumps({'result': stored_form(result), 'usage_recorded': False}, ensure_ascii=False, indent=1))
        return result, problem, False


def claim(path: Path, lock) -> bool:
    """Whether the trace that is recording this stored observation is the one that records its usage: the first to ask
    is, and the table is marked, so that the usage of an observation is in exactly one trace, whichever run heard it, took
    it up after a suspension, or came by while it was being recorded.  Under the same lock as `hear`."""
    with lock:
        doc = json.loads(path.read_text(encoding='utf-8'))
        if doc['usage_recorded']:
            return False
        _write_atomic(path, json.dumps({**doc, 'usage_recorded': True}, ensure_ascii=False, indent=1))
        return True
