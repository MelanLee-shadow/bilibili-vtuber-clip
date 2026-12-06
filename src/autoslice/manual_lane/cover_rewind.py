"""Bounded automatic rebuild when review cannot avoid a forced cover-layout repeat."""

from __future__ import annotations

import json

from .cover_redo import ClipRetryBudget
from .runner import StepOutcome
from .step_io import _fail

REWIND = ("title_cover", "tags", "package", "review")


def forget_review(state):
    """Discard an explicitly superseded review request without replenishing this clip's spent budget."""
    retry = state.data.get("cover_retry") or {}
    for key in ("active", "rejected", "pending_by", "pending_steps", "pending_cpa", "pending_process", "review_call",
                "detail", "review_reuse_only"):
        retry.pop(key, None)


def selected_layout(ctx):
    path = ctx.clip_dir / "cover/cand/choose.json"
    if not path.is_file():
        return None
    choice = json.loads(path.read_text(encoding="utf-8"))
    review = choice.get("review_render") or {}
    row = next((r for r in choice.get("rows") or [] if r.get("id") == choice.get("chosen")), {})
    return (review.get("template_id") or (review.get("render") or {}).get("template_id")
            or (row.get("cover_layout") or {}).get("template_id") or (row.get("render") or {}).get("template_id"))


def resume(ctx, *, cpa=None, process=None):
    state = ctx.state.data.get("cover_retry") or {}
    note = f"已自动回第 6 步 {state.get('rewinds', 0)} 次：{state.get('detail', '')}"
    return StepOutcome(True, cpa=list(cpa if cpa is not None else state.get("pending_cpa") or []),
                       process=[*(process if process is not None else state.get("pending_process") or []), note], note=note,
                       rewind=tuple(state.get("pending_steps") or REWIND))


def request(ctx, detail, *, by, cpa=(), process=(), pending=None):
    from .step6_cover import COVER_RETRIES

    state = ctx.state.data.get("cover_retry") or {}
    if state.get("pending_by") == by:
        return resume(ctx, cpa=cpa, process=process)
    tid = selected_layout(ctx)
    if not tid:
        return _fail("COVER_LAYOUTS_EXHAUSTED", f"{detail}；无法确定被复审否掉的构图，不自动重做", cpa=list(cpa))
    budget = ClipRetryBudget(ctx, COVER_RETRIES)
    state = ctx.state.data["cover_retry"]
    if budget.left() <= 0:
        why = "仍无法核实人脸" if any(code in detail for code in ("COVER_FACE_EVIDENCE_MISSING", "GUEST_FACE_UNVERIFIED")) else "仍只有强制重复"
        note = f"已自动回第 6 步 {state.get('rewinds', 0)} 次{why}；封面共用重试预算已用完：{detail}"
        return _fail("COVER_LAYOUTS_EXHAUSTED", note, cpa=list(cpa), process=[*process, note])
    with ctx.state.lock:
        state["used"] = budget.used + 1
        state["rewinds"] = state.get("rewinds", 0) + 1
        state["rejected"] = list(dict.fromkeys([*(state.get("rejected") or []), tid]))
        state.update(active=True, pending_by=by, detail=detail, pending_cpa=list(cpa), pending_process=list(process))
        prior = (pending or {}).get("prior_changes") or {}
        state["pending_steps"] = list(("burn", *REWIND) if prior.get("subtitles") or prior.get("speakers") else REWIND)
        if (pending or {}).get("review_call"):
            state["review_call"] = pending["review_call"]
        record = ctx.state.data.get("review")
        if isinstance(record, dict) and record.get("rebuild"):
            record["rebuild"] = False
            record.pop("pending_rewind", None)
        ctx.state.save()
    return resume(ctx, cpa=cpa, process=process)
