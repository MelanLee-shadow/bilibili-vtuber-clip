"""What the step 9 review rewrote, settled before it is written: the table's canonical writing first, then every pronoun of
a rewritten sentence (entity_settle.settle_edits).  One function so that stage_package.py has one call for both."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

from . import entity_lookup, entity_settle, knowledge_observe, writing_canon
from .runner import Ctx

if TYPE_CHECKING:
    from .stage_package import ReviewApplied
    from .subtitle_track import TrackCue


def settle_edits(ctx: Ctx, edited: dict[int, TrackCue], track: Sequence[TrackCue], changed: ReviewApplied,
                 *, reviewed_cues: frozenset[int] = frozenset()) -> dict[int, TrackCue]:
    cleaned = {n: cast("TrackCue", {k: v for k, v in c.items() if k != "noun_questions"}) for n, c in edited.items()}
    cleaned = writing_canon.settle_edits(ctx, cleaned, track, changed, reviewed_cues=reviewed_cues)
    return entity_settle.settle_edits(ctx, cleaned, track, changed, graph=knowledge_observe.graph(), lookup=entity_lookup.make(ctx))
