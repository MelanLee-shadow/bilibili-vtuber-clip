"""What the step 9 review rewrote, settled before it is written: the table's canonical writing first, then every pronoun of
a rewritten sentence (entity_settle.settle_edits), then every noun it wrote (noun_review.settle_edits, no model).  One function so that stage_package.py has one call for both."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from . import entity_lookup, entity_settle, knowledge_observe, noun_review, writing_canon
from .runner import Ctx

if TYPE_CHECKING:
    from .stage_package import ReviewApplied
    from .subtitle_track import TrackCue


def settle_edits(ctx: Ctx, edited: dict[int, TrackCue], track: Sequence[TrackCue], changed: ReviewApplied,
                 *, reviewed_cues: frozenset[int] = frozenset()) -> dict[int, TrackCue]:
    edited = writing_canon.settle_edits(ctx, edited, track, changed, reviewed_cues=reviewed_cues)
    edited = entity_settle.settle_edits(ctx, edited, track, changed, graph=knowledge_observe.graph(), lookup=entity_lookup.make(ctx))
    return noun_review.settle_edits(ctx, edited, track, changed, graph=knowledge_observe.graph())
