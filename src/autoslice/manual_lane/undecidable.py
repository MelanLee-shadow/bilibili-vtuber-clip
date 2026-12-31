"""The clip whose review ends in 「定不下」: a terminal answer the lane recognises (REQUIREMENTS §6, U58, H31).

Step 9 does not seal a package while a sentence is still `doubt_policy.HOLD_RULE` (定不下且影响意思).  Before 12-06 nothing
else knew that this is where such a clip ends: a clip with a held sentence after every listening level looked unfinished
to the round, stopped at the upload step again and again as "stuck", and kept its day's recordings from being reclaimed.

One definition, read from the clip's products and not stored anywhere (a resumed lane reads products, so a clip that
already ended this way needs no migration): `undecidable(state, clip_dir)` returns the held sentences `[{"id", "sentence"}]`
when all of these hold, else `[]`:

1. the clip is not SUPERSEDED and its review (step 9) is DONE;
2. a sentence of its current doubt table is still held (`doubt_policy.holds`, the one rule step 3, the package and step 9
   use: the table is read as `stage_package.current_doubts` reads it);
3. no listening level is left: a sentence listening can still settle (`doubt_policy.audio_holds`) with fewer than
   `wide_held.MAX_ROUNDS` post-review rounds done means step 9 has more to do.  A pure spelling doubt (homophone) cannot be
   settled by listening, so it is final once the review is;
4. the owner has not listened since: a label imported by `listen-import` (`state.reviewer_labels`) after the review finished that
   names one of the held sentences reopens the whole clip (the labels reach the subtitles only when step 3 runs again).

`import-subtitles` and `redo --from 9` (or any earlier step) forget the review step, so 1 no longer holds and the clip is
ordinary again: no field is stored, none to clear.

This is one of the clip's endings; `terminal.py` is the one definition of what ends a clip and of whether its day is done with
it, and the round, the day's reclaims and `status` ask it (not this module): `terminal.ends` (not run again, not counted as stuck,
never reaches the upload step), `terminal.day_done` (the day's recordings and discovery media are reclaimed even though the clip
is not published, but only while the clip's own package `pkg/final.mp4` is still there, `kept_for_redo`: the owner can still fix
it later from the package and the original on 115), `terminal.where/notes/lines` (`status`'s class 「定不下（不发）」).  Only
`cli listen-queue` asks `ids` here: its held sentences are put on the listening page for the owner to hear if he wants; nothing is
sent to him.  The clip's package is not deleted here.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from . import doubt_policy
from .reselect import SUPERSEDED
from .runner import Ctx
from .stage_package import REVIEW_KEY, current_doubts
from .wide_held import MAX_ROUNDS, has_incomplete_asr_for_holds

if TYPE_CHECKING:
    from .adapters import Adapters
    from .state import ClipState

PACKAGE_VIDEO = "pkg/final.mp4"      # the delivered video of the clip: what a redo from the package reads


class Undecided(TypedDict):
    id: str
    sentence: str


def undecidable(state: ClipState, clip_dir: Path) -> list[Undecided]:
    """The sentences that make the clip's review end in 「定不下」; empty when the clip is not in that terminal state."""
    if state.data["clip"].get("status") == SUPERSEDED or state.step("review").get("status") != "DONE":
        return []
    if not (clip_dir / "subs/doubts.json").is_file() or not (clip_dir / "subs/final.srt").is_file():
        return []      # no doubt table to read: not claimed (a clip whose products are not on this machine)
    ctx = Ctx(state=state, session=state.data["session"], clip_dir=clip_dir, remote_dir="", adapters=cast("Adapters", None))
    doubts, _numbers = current_doubts(ctx)
    held = doubt_policy.holds(doubts)
    if not held:
        return []
    wide = state.data.get(REVIEW_KEY, {}).get("wide_held") or {}
    rounds = wide.get("rounds", [])
    a_holds = doubt_policy.audio_holds(doubts)
    if a_holds and (len(rounds) < MAX_ROUNDS or has_incomplete_asr_for_holds(clip_dir, wide, a_holds)):
        return []
    ids = {str(d["id"]) for d in held}
    labels = state.data.get("reviewer_labels") or {}
    reviewed_at = str(state.step("review").get("at") or "")
    if str(labels.get("imported_at") or "") > reviewed_at and any(str(row["doubt_id"]) in ids for row in labels.get("labels", [])):
        return []
    return [{"id": str(d["id"]), "sentence": str(d.get("final_text") or d.get("current") or "")} for d in held]


def kept_for_redo(state: ClipState, clip_dir: Path) -> bool:
    """Whether the clip's day may stop waiting for it: it ended in 「定不下」 and its own package is still there."""
    return bool(undecidable(state, clip_dir)) and (clip_dir / PACKAGE_VIDEO).is_file()


def ids(state: ClipState, clip_dir: Path) -> set[str]:
    """The sentences `listen-queue` puts on the listening page for the owner."""
    return {d["id"] for d in undecidable(state, clip_dir)}
