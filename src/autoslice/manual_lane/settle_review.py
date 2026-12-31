"""What the step 9 review rewrote, settled before it is written: the table's canonical writing first, then every pronoun of
a rewritten sentence (entity_settle.settle_edits), then its gift place (gift_names.settle_edits); before all of them a listening mark is taken out of a rewrite, or the rewrite refused (listen_mark_entry.settle_edits).  One function so that stage_package.py has one call for all."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

from . import entity_lookup, entity_settle, gift_names, knowledge_observe, listen_mark_entry, semantic_challenge, writing_canon
from .runner import Ctx

if TYPE_CHECKING:
    from .stage_package import ReviewApplied
    from .subtitle_track import TrackCue


def settle_edits(ctx: Ctx, edited: dict[int, TrackCue], track: Sequence[TrackCue], changed: ReviewApplied,
                 *, reviewed_cues: frozenset[int] = frozenset(),
                 rejected_cues: set[int] | None = None) -> dict[int, TrackCue]:
    cleaned = {n: cast("TrackCue", {k: v for k, v in c.items() if k != "noun_questions"}) for n, c in edited.items()}
    cleaned = listen_mark_entry.settle_edits(cleaned, track, changed["skipped"], rejected=rejected_cues)
    cleaned = writing_canon.settle_edits(ctx, cleaned, track, changed, reviewed_cues=reviewed_cues)
    settled = entity_settle.settle_edits(ctx, cleaned, track, changed, graph=knowledge_observe.graph(), lookup=entity_lookup.make(ctx))
    settled = cast("dict[int, TrackCue]", gift_names.settle_edits(ctx, settled, track, changed["skipped"], rejected=rejected_cues))      # a gift name is the closed list's, in a rewrite too
    shaped = writing_canon.refuse_unshapeable_edits(settled, track, reviewed_cues, changed["skipped"], rejected=rejected_cues)   # last: the final texts
    semantic_challenge.attest_review_edits(ctx, shaped, track, cast("semantic_challenge.ReviewEditLog", changed))
    return shaped
