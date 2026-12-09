"""Interval-overlap judgement and neighbour boundary walls for `discover_select` and `step_cut`.

Why this exists (2010-06-04 13-00-46 `semantictalk_002580_789580` and 2010-06-09 22-38-24 `semantictalk_0520800_1795660`):
within one recall call, `full_session_candidate_selector._overlaps_selected` allows adjacent talk stories to share a short
transition (`overlap / shorter < 0.5`), whereas secondary clue re-asks (`_reask_clues`) recall in a local window without
seeing the base pool and often include 10-60 s of the neighbouring story's transition.  Seating previously rejected on a
1 ms touch (`start < e and s < end`), dropping distinct stories over an 11 s handoff clasp.

A candidate is covered by `taken` (`overlaps_taken` -> True, rejected as `OVERLAPS_SEATED`) unless every span of it that
touches `taken` satisfies all domain invariants:
1. Owner-mark pin: if `entry` carries `owner_mark.at_ms`, that marked timestamp is not already inside `taken`.
2. Pairwise non-duplication: against every touched `taken` span, `overlap < 0.5 * min(dur_candidate, dur_taken)`.
3. Independent contiguous body: subtracting all `taken` spans on that recording leaves a contiguous uncovered stretch
   strictly over half the candidate's length, and at least `CLIP_MIN_SECONDS` when the candidate itself is at least
   `CLIP_MIN_SECONDS` and not exempt (`exempt_min_duration=True` for owner marks and must-cut draws).
4. Uncovered lead peak: for a single-span candidate carrying `peaks`, `peaks[0]["at_ms"]` (its primary highlight) is not
   already inside `taken`.

Once the day's seats are chosen, `attach_seat_bounds` records symmetric `[min_start_ms, max_end_ms]` walls against built
and co-seated clips of the same recording so `step1_boundary` never widens a clip into a seated neighbour (or any deeper
into a shared transition clasp).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypedDict

from .gates import CLIP_MIN_SECONDS

if TYPE_CHECKING:
    from .srt_text import SrtCue

Span = tuple[str, int, int]


class SeatBounds(TypedDict, total=False):
    min_start_ms: int
    max_end_ms: int


def free_stretches(start: int, end: int, intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sub-intervals of `[start, end)` left uncovered after subtracting `intervals`."""
    pieces: list[tuple[int, int]] = [(start, end)] if start < end else []
    for s, e in intervals:
        if s >= e:
            continue
        nxt: list[tuple[int, int]] = []
        for a, b in pieces:
            if e <= a or s >= b:
                nxt.append((a, b))
            else:
                if a < s:
                    nxt.append((a, s))
                if e < b:
                    nxt.append((e, b))
        pieces = nxt
    return pieces


def _int_field(mapping: object, key: str) -> int | None:
    if not isinstance(mapping, Mapping):
        return None
    val = mapping.get(key)
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return int(val)
    return None


def overlaps_taken(
    entry: Mapping[str, Any],
    spans: Sequence[Span],
    taken: Sequence[Span],
    *,
    exempt_min_duration: bool = False,
) -> bool:
    """Whether `entry` is already covered by `taken` (True -> `OVERLAPS_SEATED` / `OWNER_MARK_ALREADY_BUILT`)."""
    mark_ms = _int_field(entry.get("owner_mark"), "at_ms")
    peaks = entry.get("peaks")
    lead_peak_ms = _int_field(peaks[0], "at_ms") if isinstance(peaks, Sequence) and peaks else None
    min_free_ms = round(CLIP_MIN_SECONDS * 1000)

    for name, start, end in spans:
        same = [(s, e) for n, s, e in taken if n == name and start < e and s < end]
        if not same:
            continue
        if mark_ms is not None and start <= mark_ms <= end and any(s <= mark_ms <= e for s, e in same):
            return True
        dur = end - start
        if dur <= 0:
            return True
        for s, e in same:
            overlap = min(end, e) - max(start, s)
            shorter = min(dur, e - s)
            if shorter <= 0 or overlap * 2 >= shorter:
                return True
        best_free = max((b - a for a, b in free_stretches(start, end, same)), default=0)
        if best_free * 2 <= dur:
            return True
        if not exempt_min_duration and dur >= min_free_ms and best_free < min_free_ms:
            return True
        if len(spans) == 1 and lead_peak_ms is not None and start <= lead_peak_ms < end:
            if any(s <= lead_peak_ms < e for s, e in same):
                return True
    return False


def seat_bounds(spans: Sequence[Span], others: Sequence[Span]) -> SeatBounds:
    """Hard outer millisecond walls on a single-span candidate so step 1 never expands into `others`."""
    if len(spans) != 1:
        return {}
    name, start, end = spans[0]
    left_walls: list[int] = []
    right_walls: list[int] = []
    for n, s, e in others:
        if n != name or s >= e:
            continue
        if e <= start:
            left_walls.append(e)
        elif s <= start < e:
            left_walls.append(start)
        if s >= end:
            right_walls.append(s)
        elif s < end <= e:
            right_walls.append(end)
    bounds: SeatBounds = {}
    if left_walls:
        bounds["min_start_ms"] = max(left_walls)
    if right_walls:
        bounds["max_end_ms"] = min(right_walls)
    return bounds


def attach_seat_bounds(
    seated: Sequence[dict[str, Any]],
    built_spans: Sequence[Span],
    spans_of: Callable[[Mapping[str, Any]], Sequence[Span]],
) -> list[dict[str, Any]]:
    """Attach symmetric `seat_bounds` against `built_spans` and co-seated clips of the same recording."""
    per_item = [list(spans_of(e)) for e in seated]
    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(seated):
        others = [*built_spans, *(sp for j, sps in enumerate(per_item) if j != idx for sp in sps)]
        bounds = seat_bounds(per_item[idx], others)
        out.append({**entry, "seat_bounds": bounds} if bounds else entry)
    return out


def bounded_cues(
    cues: Sequence[SrtCue],
    proposal: tuple[int, int],
    bounds: Mapping[str, object] | None,
    *,
    zero_ms: int = 0,
) -> list[SrtCue]:
    """Filter context cues outside `proposal` that would cross `bounds` into a seated neighbour."""
    if not isinstance(bounds, Mapping) or not bounds:
        return list(cues)
    min_start = _int_field(bounds, "min_start_ms")
    max_end = _int_field(bounds, "max_end_ms")
    if min_start is None and max_end is None:
        return list(cues)
    p_start, p_end = proposal
    kept: list[SrtCue] = []
    for cue in cues:
        cid = int(cue["id"])
        if p_start <= cid <= p_end:
            kept.append(cue)
            continue
        if cid < p_start and min_start is not None and zero_ms + round(float(cue["start_s"]) * 1000) < min_start:
            continue
        if cid > p_end and max_end is not None and zero_ms + round(float(cue["end_s"]) * 1000) > max_end:
            continue
        kept.append(cue)
    return kept
