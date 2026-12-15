"""What the batch's cover lock covers: reading the covers already chosen, choosing this clip's composition and style, and
writing that choice where the next clip reads it (cover_scope's history).  Nothing else of step 6 holds it, so the next
clip starts its own choice as soon as this one has claimed its composition and style, and both draw at once.

A claim is a history row (`chosen.route` = "claim") naming the composition and the first style the rotation will try for
these words (cover_style_rotation.select_style's order: the content hash, recent styles skipped); the finished cover's
row replaces it (the latest row of a clip wins).  A step that changes composition (a fallback) claims again under the
lock.  A sandbox has its own work root (layout.task_work_root), so its claims, history and lock are not production's."""
from __future__ import annotations

import hashlib
from collections.abc import Sequence

from .. import cover_style_rotation
from . import cover_scope


def planned_style(ctx, recent_style_ids: Sequence[str]) -> str | None:
    """The style the renderer tries first for this clip's words (it may still skip it for contrast or fit)."""
    table = cover_style_rotation.load_table(cover_style_rotation.REPO_TABLE)
    styles = list(table["styles"])
    if not styles:
        return None
    sha = hashlib.sha256((ctx.clip_dir / "subs/final.srt").read_bytes()).hexdigest()
    excluded = cover_style_rotation.recent_exclusions(table, recent_style_ids)
    base = int(sha[:16], 16) % len(styles)
    order = [styles[(base + k) % len(styles)] for k in range(len(styles))]
    return next((str(s["style_id"]) for s in order if s["style_id"] not in excluded), str(order[0]["style_id"]))


def recent_styles(ctx) -> list[str]:
    """The styles the last covers took across shared on-host tasks (step6_cover.cover_plan's rotation reads the same)."""
    from .step6_cover import COVER_RECENT_STYLES, _lane_covers

    return [str(c["style_id"]) for c in cover_scope.visual_covers(ctx, _lane_covers(ctx)) if c.get("style_id")][-COVER_RECENT_STYLES:]


def claim(ctx, template_id: str, style_id: str | None) -> None:
    """Write this clip's composition and style into the history the next clip reads (the caller holds the cover lock)."""
    from .step6_cover import utc_now_iso

    cover_scope.note(ctx, {"method": "skill.candidates", "at": utc_now_iso(),
                           "recording_date": ctx.session.get("recording_date"),
                           "chosen": {"route": "claim", "template_id": template_id, "style_id": style_id}})


def claim_current(ctx, recent_style_ids: Sequence[str]) -> str | None:
    """Claim the composition step 6 is about to try (its layout intent's current one) and its first style; the caller holds
    the lock.  Returns the claimed composition, None when no composition is left."""
    from . import cover_layout_feedback

    template = cover_layout_feedback.current(ctx._cover_layout_intent)
    if template is None:
        return None
    claim(ctx, template["template_id"], planned_style(ctx, recent_style_ids))
    return str(template["template_id"])
