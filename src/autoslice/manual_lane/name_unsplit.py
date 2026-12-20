"""A name is one piece in the subtitles: no punctuation inside it and no line break between its parts (the channel's request; a name also never runs over two sentences).

The knowledge graph gives a name its `reading` (node.subtitle.reading: the syllable groups the name is spoken as, e.g.
awawa is spoken "awa awa", 安晚awa "安晚 awa awa").  A transcript that writes those groups one after the other, with
nothing between them but spaces and punctuation, wrote the name once, in pieces; it becomes the name's writing
(node.names.subtitle).  Nothing here is about one name: the table is the graph's.

- in one sentence: the groups and what stands between them are replaced by the writing;
- over two sentences (a sentence break counts as punctuation): only between sentences of one speaker that touch.  The
  whole name goes into the later sentence when that one has words after the name, else into the earlier one; the
  moved characters take their share of time with them (the time of a cut by character count, as normalize.split_cue
  gives it); a sentence left with no words is left out and the other takes its time;
- a place the caller says is a copy of what a viewer wrote (read_aloud_copy) is never touched.

`unsplit` is pure: step 3 (writing_canon.settle_step3), step 4 and the review's write (writing_canon.release_shape) call it
on their cues, and step 8 (writing_canon.not_canonical) refuses a package in which it would still change something.
Run on its own result it changes nothing.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from src.autoslice.knowledge.knowledge_graph import load_graph

from . import channel
from .normalize import text_len

if TYPE_CHECKING:
    from .subtitle_track import TrackCue

TOUCHING = "\x1f"        # between two sentences that may be one name's two halves (one speaker, touching)
APART = "\x1e"           # between two sentences that may not
_BETWEEN = r"(?:(?!\x1e)[\W_])*"        # spaces, punctuation, symbols and a TOUCHING break; never an APART one
_CONTENT = re.compile(r"\w")


@dataclass(frozen=True)
class Reading:
    name: str                  # the node's display name
    canonical: str             # its writing in subtitles (names.subtitle)
    reading: str               # the syllable groups, as the graph has them
    groups: tuple[str, ...]


@dataclass
class Merge:
    written: str               # what the transcript had, a sentence break shown as ｜
    canonical: str
    name: str
    reading: str
    first: int                 # number (1-based) of the first sentence it was found in, among the cues given
    cue: int = 0               # number of the sentence that holds the name now, among the cues returned
    sentence: str = ""         # that sentence's text now, on one line


@dataclass
class Result:
    cues: list[TrackCue]
    touched: list[bool]        # per returned cue: its words changed, its text is one line again and must be laid out
    merges: list[Merge] = field(default_factory=list)


@lru_cache(maxsize=4)
def _readings_in(root: Path) -> tuple[Reading, ...]:
    if not (root / "knowledge/nodes.jsonl").is_file():      # a channel that has no graph yet has no readings
        return ()
    found = []
    for node in load_graph(root).nodes.values():
        spec = (node.subtitle or {}).get("reading")
        if spec is None or node.status != "accepted":
            continue
        groups = tuple(str(spec).split())
        if len(groups) < 2:
            raise ValueError(f"{node.id}: subtitle.reading {spec!r} must hold two or more groups")
        found.append(Reading(node.names["display"], node.names.get("subtitle") or node.names["display"], str(spec), groups))
    return tuple(found)


def readings() -> tuple[Reading, ...]:
    """The active channel's names that have a reading."""
    return _readings_in(Path(channel.ASSETS))


def reading_of(canonical: str) -> str | None:
    return next((r.reading for r in readings() if r.canonical == canonical), None)


def _pattern(reading: Reading) -> re.Pattern[str]:
    def group(text: str) -> str:
        left = r"(?<![A-Za-z0-9])" if text[0].isascii() and text[0].isalnum() else ""
        right = r"(?![A-Za-z0-9])" if text[-1].isascii() and text[-1].isalnum() else ""
        return f"{left}{re.escape(text)}{right}"

    return re.compile(_BETWEEN.join(group(g) for g in reading.groups), re.IGNORECASE)


@dataclass
class _Cue:
    src: dict[str, Any]
    text: str
    prot: set[int]
    first: int
    touched: bool = False


@dataclass(frozen=True)
class _Hit:
    start: int
    end: int
    reading: Reading
    offsets: list[int]         # where each cue's words begin in the stream
    stream: str


def _stream(work: Sequence[_Cue], joined: Sequence[bool]) -> tuple[str, list[int]]:
    parts, offsets, at = [], [], 0
    for k, cue in enumerate(work):
        offsets.append(at)
        parts.append(cue.text)
        at += len(cue.text)
        if k + 1 < len(work):
            parts.append(TOUCHING if joined[k] else APART)
            at += 1
    return "".join(parts), offsets


def _first_hit(work: Sequence[_Cue], patterns: Sequence[tuple[Reading, re.Pattern[str]]],
               joined: Sequence[bool]) -> _Hit | None:
    """The first place in the text, left to right, where a name stands in pieces and no character of it is protected.  A
    protected place keeps the shorter reading inside it from being taken instead."""
    stream, offsets = _stream(work, joined)
    found = sorted(((m.start(), m.end(), r) for r, p in patterns for m in p.finditer(stream)),
                   key=lambda x: (x[0], -(x[1] - x[0])))
    taken: list[tuple[int, int, Reading]] = []
    for start, end, reading in found:
        if not taken or start >= taken[-1][1]:
            taken.append((start, end, reading))
    for start, end, reading in taken:
        if not any(start <= offsets[k] + p < end for k, cue in enumerate(work) for p in cue.prot):
            return _Hit(start, end, reading, offsets, stream)
    return None


def _edit(cue: _Cue, a: int, b: int, ins: str) -> None:
    cue.prot = {p + len(ins) - (b - a) if p >= b else p for p in cue.prot}
    cue.text = cue.text[:a] + ins + cue.text[b:]
    cue.touched = True


def _merge(work: list[_Cue], hit: _Hit, min_s: float) -> tuple[_Cue, Merge]:
    """Write the name once.  The sentences it stood in are work[i..j]; `target` is the one that holds it afterwards."""
    i = bisect_right(hit.offsets, hit.start) - 1
    j = bisect_right(hit.offsets, hit.end - 1) - 1
    spans = [(max(hit.start, hit.offsets[k]) - hit.offsets[k],
              min(hit.end, hit.offsets[k] + len(work[k].text)) - hit.offsets[k]) for k in range(i, j + 1)]
    old = [(float(c.src["start_s"]), float(c.src["end_s"]), c.text) for c in work[i:j + 1]]
    removed = [text_len(c.text[a:b]) for c, (a, b) in zip(work[i:j + 1], spans, strict=True)]
    after = work[j].text[spans[-1][1]:]
    target = j if i == j or _CONTENT.search(after) else i
    canonical = hit.reading.canonical
    merge = Merge(hit.stream[hit.start:hit.end].replace(TOUCHING, "｜"), canonical, hit.reading.name,
                  hit.reading.reading, work[i].first)
    for k in range(i, j + 1):
        cue, (a, b) = work[k], spans[k - i]
        if k == target:
            _edit(cue, a, b, canonical + (after.strip() if k < j else ""))
        elif k == j:                    # the earlier sentence took the name and what followed it
            _edit(cue, 0, len(cue.text), "")
        else:
            _edit(cue, a, b, "")
            cue.text = cue.text.rstrip()
    keep = [k for k in range(i, j + 1) if k == target or _CONTENT.search(work[k].text)]
    if len(keep) == 1:
        work[keep[0]].src["start_s"], work[keep[0]].src["end_s"] = old[0][0], old[-1][1]
    else:                               # the cut moves with the characters that moved
        (a_s, a_e, a_text), (b_s, b_e, b_text) = old[0], old[-1]
        cut = (a_e - (a_e - a_s) * removed[0] / max(1, text_len(a_text)) if target == j
               else b_s + (b_e - b_s) * removed[-1] / max(1, text_len(b_text)))
        low, high = a_s + min_s, b_e - min_s
        cut = min(max(cut, low), high) if low <= high else (a_s + b_e) / 2
        work[i].src["end_s"], work[j].src["start_s"] = cut, cut
    holder = work[target]
    work[i:j + 1] = [work[k] for k in keep]
    return holder, merge


def unsplit(cues: Sequence[TrackCue], *, flat: Callable[[TrackCue], str], same: Callable[[TrackCue, TrackCue], bool],
            min_s: float, gap_max: float, protected: Mapping[int, set[int]] | None = None,
            names: Sequence[Reading] | None = None) -> Result:
    """`cues` with every name that stands in pieces written once.  `flat`: a cue's words on one line; `same`: two
    neighbouring cues have one speaker; `protected`: per cue number (1-based) the offsets, in `flat`, of characters that
    are copies; `min_s` and `gap_max`: the release check's shortest cue and the widest gap that still touches.  A cue whose
    words changed is returned on one line (`touched`) for the caller to lay out; the rest are as they came."""
    patterns = [(r, _pattern(r)) for r in (readings() if names is None else names)]
    work = [_Cue(dict(c), flat(c), set((protected or {}).get(n, ())), n) for n, c in enumerate(cues, 1)]
    done: list[tuple[_Cue, Merge]] = []
    while patterns:
        joined = [same(a.src, b.src) and -1e-6 <= float(b.src["start_s"]) - float(a.src["end_s"]) <= gap_max + 1e-6
                  for a, b in zip(work, work[1:], strict=False)]
        if (hit := _first_hit(work, patterns, joined)) is None:
            break
        done.append(_merge(work, hit, min_s))
    where = {id(c): n for n, c in enumerate(work, 1)}
    for cue, merge in done:
        merge.cue, merge.sentence = where[id(cue)], cue.text
    return Result([cast("TrackCue", dict(c.src, text=c.text) if c.touched else c.src) for c in work],
                  [c.touched for c in work], [m for _c, m in done])
