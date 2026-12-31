"""Bounded automatic rebuilds of step 6: a forced cover-layout repeat (the same words on another composition) and a sent-back
pair (`words`: only step 6 writes the title and its cover words, so review, the layout and step 6's own checks never rewrite
them; they send the clip back here with why, and step 6's writer writes the pair again knowing it).  The pass they start keeps
the frame (cover_kept) and changes only words, line breaks or the composition, so it spends none of the cover's frame-retry
budget (`used`, COVER_RETRIES: for trying another frame; admin 12-12, finish-4 finding 2).  They are bounded on their own:
COVER_RETRIES send-backs per chain (`sent_back`, from the first send-back to the review that passes)."""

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
                "detail", "review_reuse_only", "words"):
        retry.pop(key, None)


def sendbacks_left(ctx):
    """How many more send-backs this chain may make (a chain starts at its first send-back: the count starts again)."""
    from .step6_cover import COVER_RETRIES

    state = ctx.state.data.setdefault("cover_retry", {})
    return COVER_RETRIES - (state.get("sent_back", 0) if state.get("active") else 0)


def _sent(state):
    state["sent_back"] = (state.get("sent_back", 0) if state.get("active") else 0) + 1
    state["rewinds"] = state.get("rewinds", 0) + 1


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


def words_sent_back(ctx):
    """Why the pair step 6 is about to write was sent back ([] when it was not): the step-6 writer reads it."""
    words = (ctx.state.data.get("cover_retry") or {}).get("words") or {}
    return [str(x) for x in words.get("why") or [] if str(x).strip()]


def words_written(ctx):
    """Step 6 wrote the pair again: the reasons it was sent back are spent (the count of send-backs stays)."""
    retry = ctx.state.data.get("cover_retry") or {}
    if retry.pop("words", None) is not None:
        with ctx.state.lock:
            ctx.state.save()


def request(ctx, detail, *, by, cpa=(), process=(), pending=None, words=None):
    """Send the clip back to step 6.  Without `words`: the accepted words on another composition (the selected one is
    rejected).  With `words` (the reasons the pair is sent back): step 6 writes the title and its cover words again as one
    pair, told why (words_sent_back), and the old pair is not carried as a candidate (a fresh-title request)."""
    from .step6_cover import COVER_RETRIES

    state = ctx.state.data.get("cover_retry") or {}
    if state.get("pending_by") == by:
        return resume(ctx, cpa=cpa, process=process)
    if words is not None:
        return _send_back_words(ctx, detail, by=by, cpa=cpa, process=process, pending=pending, why=words)
    tid = selected_layout(ctx)
    if not tid:
        return _fail("COVER_LAYOUTS_EXHAUSTED", f"{detail}；无法确定被复审否掉的构图，不自动重做", cpa=list(cpa))
    state = ctx.state.data.setdefault("cover_retry", {})
    if sendbacks_left(ctx) <= 0:
        why = "仍无法核实人脸" if any(code in detail for code in ("COVER_FACE_EVIDENCE_MISSING", "GUEST_FACE_UNVERIFIED")) else "仍只有强制重复"
        note = f"已自动回第 6 步 {state.get('rewinds', 0)} 次{why}；本轮退回次数（{COVER_RETRIES}）已用完：{detail}"
        return _fail("COVER_LAYOUTS_EXHAUSTED", note, cpa=list(cpa), process=[*process, note])
    with ctx.state.lock:
        _sent(state)
        state["rejected"] = list(dict.fromkeys([*(state.get("rejected") or []), tid]))
        state.update(active=True, pending_by=by, detail=detail, pending_cpa=list(cpa), pending_process=list(process))
        state.pop("released", None)      # another composition on the frame it worked on (cover_kept)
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


def _send_back_words(ctx, detail, *, by, cpa, process, pending, why):
    from . import title_acceptance
    from .step6_cover import COVER_RETRIES

    ClipRetryBudget(ctx, COVER_RETRIES, fresh=True)      # the first send-back of a chain starts the frame-retry budget afresh
    state = ctx.state.data["cover_retry"]
    if sendbacks_left(ctx) <= 0:
        note = f"题封已退回第 6 步 {state.get('rewinds', 0)} 次，本轮退回次数（{COVER_RETRIES}）已用完：{detail}"
        return _fail("PAIR_SENT_BACK_EXHAUSTED", note, cpa=list(cpa), process=[*process, note])
    title_file = ctx.clip_dir / "title/title.txt"
    previous = title_file.read_text(encoding="utf-8").strip() if title_file.is_file() else ""
    with ctx.state.lock:
        _sent(state)
        state.update(active=True, pending_by=by, detail=detail, pending_cpa=list(cpa), pending_process=list(process),
                     words={"by": by, "why": [str(x) for x in why if str(x).strip()]})
        state.pop("released", None)      # the new words go on the frame it worked on (cover_kept)
        state.pop("review_call", None)      # the review reads the new pair afresh
        prior = (pending or {}).get("prior_changes") or {}
        state["pending_steps"] = list(("burn", *REWIND) if prior.get("subtitles") or prior.get("speakers") else REWIND)
        # Step-9 review objects to a hard fault in the words themselves (may be the title), so forbid repeating the
        # rejected title (`review-sent-back-*`); cover-only send-backs (`pair-sent-back-*`) keep a good title body open.
        prefix = "review-sent-back" if by == "review" else "pair-sent-back"
        fresh = {"request": f"{prefix}-{state['rewinds']}", "attempt": 0}
        if previous:
            fresh["previous_title"] = previous
        ctx.state.data[title_acceptance.FRESH_TITLE_KEY] = fresh
        record = ctx.state.data.get("review")
        if isinstance(record, dict) and record.get("rebuild"):
            record["rebuild"] = False
            record.pop("pending_rewind", None)
        ctx.state.save()
    return resume(ctx, cpa=cpa, process=process)
