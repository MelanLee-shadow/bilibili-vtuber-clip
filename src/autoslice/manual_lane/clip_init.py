"""A selection entry becomes a clip's state: the one definition `init` and `discover` share.

The entry is a candidate as the selection step writes it (`input_pool` of a selection result): its recording is named by
`source.path` (or, in the older hand-made shape, `segment_path`), its cues by the first and last of `cue_ids` (or, failing
those, `selection_scorecard.start_cue/end_cue`). The clip's recording keeps its media suffix. Its BCUT is the
whole-recording subtitle file (`bcut_srt`, the state key is still called `mac_bcut_srt`), with `bcut_source_zero_ms` the
recording time of the file's zero.

A clip's cue numbers, its milliseconds and its subtitle file must name the same stretch: `create_clip_state` stops, and says
which, when they do not (`cue_window_problem`).
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from .layout import layout
from .publication_id import lineage
from .srt_text import parse_srt
from .state import ClipState, StateError, TitlePitchInfo, bcut_source_zero_ms, clip_run_lock, sha256_file

if TYPE_CHECKING:
    from src.autoslice.base.cpa_gemini_client import JsonValue

    from .config import SessionConfig
    from .state import ClipInfo


class CandidateQuality(TypedDict, total=False):
    reason: str


class SelectionScorecard(TypedDict, total=False):
    start_cue: str | int | float
    end_cue: str | int | float
    candidate_quality: CandidateQuality


class Peak(TypedDict):
    """One of the moments of a candidate the selection says most deserve to be seen (the entry's `peaks`, core_draws)."""
    quote: str      # the words, as the selection's transcript has them
    who: str        # who says them, "" when the selection cannot tell
    at_ms: int      # about when: on the recording's clock; a joined clip's on the joined clock (step 6 reads no time)
    why: str


class EntrySource(TypedDict, total=False):
    path: str


class SelectionEntry(TypedDict):
    cid: str
    start_ms: str | int | float
    end_ms: str | int | float
    segment_path: NotRequired[str]
    source: NotRequired[EntrySource]
    cue_ids: NotRequired[list[str | int]]
    selection_scorecard: NotRequired[SelectionScorecard]
    hook: NotRequired[JsonValue]
    owner_mark: NotRequired[JsonValue]   # discover_select: the owner's mark in the chat this candidate was seated for
    peaks: NotRequired[JsonValue]        # core_draws.label: the candidate's key moments [{quote, who, at_ms, why}], at_ms on
                                         # the recording's clock (a joined clip: on the joined clock); the title step's landing
    title_pitch: NotRequired[TitlePitchInfo]  # discover_title_pitch: pre-pitched title+cover card & tightening anchor
    seat_bounds: NotRequired[dict[str, int]]  # discover_overlap: outer ms walls against seated neighbours on the same recording


class SelectionDocument(TypedDict):
    input_pool: NotRequired[list[SelectionEntry]]


def _entry_in(data: SelectionDocument, cid: str) -> SelectionEntry | None:
    # discover's clip id is the candidate's id plus the recording start (lane_cid: _MMDDHHMM); the recording's own
    # selection file (recall.json) names the candidate without it -- goldfish 4 had to edit the file to init a clip
    bare = re.sub(r"_\d{8}$", "", cid)
    return next((entry for entry in data.get("input_pool", []) if entry.get("cid") in (cid, bare)), None)


def selection_entry(selection_path: Path, cid: str) -> SelectionEntry:
    """The entry of `cid` in a selection file (StateError when it is not there)."""
    entry = _entry_in(cast(SelectionDocument, json.loads(Path(selection_path).read_text(encoding="utf-8"))), cid)
    if entry is None:
        raise StateError(f"candidate {cid} not found in {selection_path}")
    return entry


def clip_entry(clip: ClipInfo) -> SelectionEntry | None:
    """The entry of a clip in the selection file `init` made it from; None for a clip made without one (by hand, in
    tests).  A successor keeps the file of the clip it was made from (revise_run copies `selection_file`; a trimmed
    clip's own file names the trimmed clip), so the clip id is looked up, then the ids it was made from, nearest first
    (publication_id.lineage: `a_trim_r4` -> `a_trim` -> `a`).  A file that is gone or names none of them is an error."""
    path = clip.get("selection_file")
    if not path:
        return None
    if not Path(path).is_file():
        raise StateError(f"selection file of {clip.get('cid')} is gone: {path}")
    data = cast(SelectionDocument, json.loads(Path(path).read_text(encoding="utf-8")))
    cid = str(clip.get("cid") or "")
    for name in sorted(lineage(cid), key=len, reverse=True):
        if (entry := _entry_in(data, name)) is not None:
            return entry
    raise StateError(f"candidate {cid} (nor any clip it was made from) not found in {path}")


def owner_marked(clip: ClipInfo) -> bool:
    """The clip was seated for the channel owner's mark in the chat (discover_select: an entry with `the channel's request), read from the selection file `init` made it from (clip_entry)."""
    entry = clip_entry(clip)
    return bool(entry and entry.get("owner_mark"))


def entry_reason(entry: SelectionEntry) -> str:
    """The selection's most detailed account of why this stretch was chosen and what must stay in it
    (`selection_scorecard.candidate_quality.reason`); "" when the entry carries none (a hand-made or compiled entry)."""
    return str((entry.get("selection_scorecard") or {}).get("candidate_quality", {}).get("reason") or "")


class SelectionNotes(TypedDict):
    hook: str
    reason: str
    peaks: list[Peak]
    title_pitch: NotRequired[TitlePitchInfo]


def selection_notes(clip: ClipInfo) -> SelectionNotes:
    """What the selection wrote down about a clip, for the title step: the hook, the detailed reason, the peaks, and any
    pre-pitched Title-First card (`title_pitch`), as `clip_from_entry` stored them.  A state made before the reason was
    stored (no `selection_reason` key, revisions of such a clip too) reads it from its selection file (clip_entry)."""
    entry: SelectionEntry | None = None
    reason = clip.get("selection_reason")
    if reason is None:
        entry = clip_entry(clip)
        reason = entry_reason(entry) if entry else ""
    pitch = clip.get("title_pitch")
    if pitch is None and entry is None and clip.get("selection_file"):
        try:
            entry = clip_entry(clip)
        except StateError:
            entry = None
    if pitch is None and entry is not None:
        pitch = entry.get("title_pitch")
    notes: SelectionNotes = {
        "hook": str(clip.get("hook") or ""),
        "reason": str(reason or ""),
        "peaks": cast("list[Peak]", list(clip.get("peaks") or [])),
    }
    if isinstance(pitch, Mapping) and str(pitch.get("title_body") or "").strip():
        notes["title_pitch"] = cast(TitlePitchInfo, dict(pitch))
    return notes


def entry_source_name(entry: SelectionEntry) -> str:
    """The selected recording, including its container. Legacy inputs default to FLV."""
    path = entry.get("segment_path") or entry.get("source", {}).get("path")
    if not path:
        raise StateError(f"candidate {entry['cid']} names no recording (source.path or segment_path)")
    source = Path(path)
    return source.name if source.suffix.lower() == ".mp4" else source.stem + ".flv"


def entry_cues(entry: SelectionEntry) -> tuple[int, int]:
    """The candidate's first and last cue number, in the numbers of the recording's subtitle file.  `cue_ids` are those
    numbers; the scorecard's `start_cue/end_cue` are the selector's positions in the cues of the one call that made the
    card (a recall over the lines around a clue counts from 1 again), so they are read only when the entry has no
    `cue_ids` (a compilation's entry, which is made on the joined file's own numbers)."""
    ids = entry.get("cue_ids") or []
    if ids:
        return int(ids[0]), int(ids[-1])
    card = entry.get("selection_scorecard") or {}
    if "start_cue" in card and "end_cue" in card:
        return int(card["start_cue"]), int(card["end_cue"])
    raise StateError(f"candidate {entry['cid']} names no cues (cue_ids or selection_scorecard.start_cue/end_cue)")


def in_file_numbers(card: dict[str, Any] | None, cues: Sequence[Any]) -> dict[str, Any] | None:
    """The scorecard with its window stated in the subtitle file's numbers, those of the candidate's final `cues`.  The
    selector numbers the window by position in the cues of its own call (a recall over the lines around a clue counts from
    1 again), and an audience-payoff extension may grow the window after the card was made."""
    if card is None:
        return None
    return {**card, "start_cue": int(cues[0].cue_id), "end_cue": int(cues[-1].cue_id)}


CUE_MS_TOLERANCE_MS = 5000      # how far a clip's start or end may lie outside the span of the cue it is numbered by


def cue_window_problem(clip: ClipInfo) -> str:
    """Why the clip's cue numbers, milliseconds and subtitle file do not name one stretch; "" when they do.  The start
    must fall in the span of cue `start_cue` of `mac_bcut_srt` and the end in that of `end_cue`, each within
    `CUE_MS_TOLERANCE_MS` (the cut is later snapped to a silence by at most half a second; a compilation ends a little
    after its last line)."""
    path = Path(clip["mac_bcut_srt"])
    if not path.is_file():
        return f"subtitle file {path} is not there"
    zero_s = bcut_source_zero_ms(clip) / 1000
    spans = {cue["id"]: (cue["start_s"] + zero_s, cue["end_s"] + zero_s) for cue in parse_srt(path.read_text(encoding="utf-8"))}
    slack_s = CUE_MS_TOLERANCE_MS / 1000
    for role, number, ms in (("start", clip["start_cue"], clip["start_ms"]), ("end", clip["end_cue"], clip["end_ms"])):
        if number not in spans:
            return f"{role}_cue {number} is not a cue of {path.name} ({len(spans)} cues)"
        low, high = spans[number]
        if not low - slack_s <= ms / 1000 <= high + slack_s:
            return (f"{role}_cue {number} of {path.name} is at {low:.1f}-{high:.1f}s but {role}_ms is {ms / 1000:.1f}s: "
                    f"the numbers and the milliseconds are not the same stretch")
    return ""


def clip_from_entry(entry: SelectionEntry, *, cid: str, recording_date: str, bcut_srt: Path, bcut_source_zero_ms: int,
                    remote_root: str | None, source_dir: str | None, selection_file: Path) -> ClipInfo:
    """The clip block of the state file for `entry`.  The clip's work directory on the media host is `<remote_root>/<cid>`
    (default root: the session's directory `<work_root>/<recording date>`)."""
    start_cue, end_cue = entry_cues(entry)
    clip = {
        "cid": cid,
        "recording_date": recording_date,
        "source_name": entry_source_name(entry),
        "start_ms": int(entry["start_ms"]),
        "end_ms": int(entry["end_ms"]),
        "start_cue": start_cue,
        "end_cue": end_cue,
        "proposal": {"start_cue": start_cue, "end_cue": end_cue},
        "hook": str(entry.get("hook", "")),
        "selection_reason": entry_reason(entry),
        **({"peaks": entry["peaks"]} if entry.get("peaks") else {}),
        **({"title_pitch": dict(entry["title_pitch"])} if isinstance(entry.get("title_pitch"), Mapping) else {}),
        **({"seat_bounds": dict(entry["seat_bounds"])} if entry.get("seat_bounds") else {}),
        "mac_bcut_srt": str(bcut_srt),
        "bcut_source_zero_ms": bcut_source_zero_ms,
        "remote_dir": f"{remote_root or layout().session_root(recording_date)}/{cid}",
        **({"source_dir": source_dir} if source_dir else {}),
        "selection_file": str(selection_file),
        "selection_sha256": sha256_file(selection_file),
    }
    return cast("ClipInfo", clip)


def realign_clip_cues(state: ClipState) -> tuple[tuple[int, int], tuple[int, int]]:
    """Give a clip made with cue numbers of another numbering (the selection's own positions, not the subtitle file's) the
    numbers of its selection entry; returns (old, new).  Only for a clip whose boundary step has not passed: that step reads
    the numbers.  Nothing is written when the entry's numbers do not fit the clip's milliseconds either.  The boundary step
    then runs again on the next round (its answer is cached by prompt, and the prompt changes with the lines shown)."""
    clip = state.data["clip"]
    if state.step("boundary").get("status") == "DONE":
        raise StateError(f"{clip['cid']}: its boundary step is done on the numbers it has; redo from the boundary step instead")
    entry = clip_entry(clip)
    if entry is None:
        raise StateError(f"{clip['cid']} was made without a selection entry: there are no other numbers to give it")
    old, new = (int(clip["start_cue"]), int(clip["end_cue"])), entry_cues(entry)
    if problem := cue_window_problem(cast("ClipInfo", {**clip, "start_cue": new[0], "end_cue": new[1]})):
        raise StateError(f"CUE_WINDOW_MISMATCH: {clip['cid']}: its entry's numbers {new[0]}-{new[1]} do not fit either: {problem}")
    if new != old:
        clip.update(start_cue=new[0], end_cue=new[1], proposal={"start_cue": new[0], "end_cue": new[1]})
        state.save()
    return old, new


def cmd_realign_cues(args: argparse.Namespace) -> int:
    state_path = Path(args.task_dir) / "state" / f"{args.cid}.json"
    with clip_run_lock(state_path):      # a running process holds the clip's state: not written under it
        old, new = realign_clip_cues(ClipState.load(state_path))
    print(json.dumps({"cid": args.cid, "start_cue": {"was": old[0], "now": new[0]}, "end_cue": {"was": old[1], "now": new[1]}},
                     ensure_ascii=False))
    return 0


def with_realign_cues(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """`parser` with the `realign-cues` command added to its sub-commands."""
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    p = sub.add_parser("realign-cues", help="give a clip whose boundary step has not passed the cue numbers of its selection "
                       "entry (a clip made before the entry's numbers and the subtitle file's were kept apart)")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.set_defaults(func=cmd_realign_cues)
    return parser


def create_clip_state(task: Path, clip: ClipInfo, session: SessionConfig) -> ClipState:
    """`state/<cid>.json` of the task for `clip` and the session (an existing state file is never overwritten).  The one
    way in for a candidate: a clip whose cue numbers, milliseconds and subtitle file are not one stretch gets no state."""
    if problem := cue_window_problem(clip):
        raise StateError(f"CUE_WINDOW_MISMATCH: candidate {clip['cid']}: {problem}")
    state = ClipState.create(task / "state" / f"{clip['cid']}.json", clip=clip, session=session.as_session_block())
    state.data["released"] = [dict(item) for item in session.released]
    state.save()
    return state
