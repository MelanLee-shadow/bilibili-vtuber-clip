"""When a line's own words were said, read from the recognisers' cue times.

A subtitle list is one line after another, so where two voices overlap the lines are placed in turn and a line can sit
later than its words (normalize._sequence).  That is right while both lines are shown.  When one of them is not shown
(the watched video's own lines, step 5), the shown line has no reason to wait for it: its time is the time of its own
words, and the recognisers heard those words with their own cue times.
"""
from __future__ import annotations

from collections.abc import Sequence

from . import text_overlap
from .srt_text import SrtCue


def _one_saying(found: list[int], cues: Sequence[SrtCue], want: str, near: tuple[float, float]) -> list[int]:
    """Of the cues of one recogniser that carry the line (positions in the track), those of the one saying of it that is
    nearest `near` (the line's own time in the list): the saying that overlaps it most, else the one closest to it, and
    the cues beside it only while they add letters of the line the saying lacks.  The same words said again nearby (the
    host repeats a line of the video; 926880: 「我不想和你谈恋爱」 heard twice within five seconds) are another saying."""
    lo, hi = near

    def apart(k: int) -> tuple[float, float]:
        a, b = float(cues[k]["start_s"]), float(cues[k]["end_s"])
        return max(0.0, max(a, lo) - min(b, hi)), -max(0.0, min(b, hi) - max(a, lo))

    def cover(ks: list[int]) -> int:
        return text_overlap.shared(want, "".join(text_overlap.key(cues[k]["text"]) for k in sorted(ks)), 2)

    chosen = [min(found, key=apart)]
    while True:
        gains = [(cover([*chosen, k]) - cover(chosen), k) for k in (min(chosen) - 1, max(chosen) + 1) if k in found]
        gain, k = max(gains, default=(0, 0))
        if gain <= 0:
            return sorted(chosen)
        chosen.append(k)


def spoken_span(text: str, tracks: Sequence[Sequence[SrtCue]], lo: float, hi: float,
                near: tuple[float, float] | None = None) -> tuple[float, float] | None:
    """(start, end) of the recogniser cues that carry `text`, looked for between `lo` and `hi`; None when no recogniser
    heard at least half of the line there.  A cue carries the line when at least half of the cue's letters are the
    line's (a cue that is mostly somebody else's words is not hers).  Of the recognisers, the one whose cues cover the
    most of the line is read; equal cover: the shorter span.  With `near` (where the list has the line) only the one
    saying of it nearest there is read, not every place in the window where the same words are heard."""
    want = text_overlap.key(text)
    if len(want) < 2:
        return None
    best: tuple[float, float, tuple[float, float]] | None = None
    for cues in tracks:
        found = [k for k, c in enumerate(cues) if float(c["end_s"]) > lo and float(c["start_s"]) < hi
                 and 2 * text_overlap.shared(text_overlap.key(c["text"]), want, 2) >= len(text_overlap.key(c["text"])) > 0]
        if near is not None and found:
            found = _one_saying(found, cues, want, near)
        own = [cues[k] for k in found]
        if not own:
            continue
        cover = text_overlap.shared(want, "".join(text_overlap.key(c["text"]) for c in own), 2) / len(want)
        span = (float(own[0]["start_s"]), float(own[-1]["end_s"]))
        key = (cover, span[0] - span[1], span)
        if 2 * cover >= 1 and (best is None or key[:2] > best[:2]):
            best = key
    return best[2] if best else None
