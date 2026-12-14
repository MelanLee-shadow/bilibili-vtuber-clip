"""What is left of the review's cover transaction: only step 6 writes the pair now (review_pair_objection sends it back),
so the review never adopts or redraws a cover.  A transaction an earlier version left on disk is still guarded
(pending_guard), replayed after a crash (recover) and cleared (finish); the cover mend's one CPA answer (_ask_mend) and
kept_published_cover are shared helpers."""
from __future__ import annotations

import hashlib
import json
import shutil

from . import cover_import
from .step_io import _ask_cpa, _cpa_ok, _fail, _json_from_text, _log, _write_atomic, failure_line

NOT_APPLIED = "REVIEW_COVER_NOT_APPLIED"


def _pending_path(ctx):
    return ctx.clip_dir / "cover/review-cover-pending.json"


def _version():
    from .auto_run import deployed_version

    return deployed_version()


def _pending(ctx):
    path = _pending_path(ctx)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    # A new, successfully produced cover or an owner-imported one supersedes a failed proposal.
    image = ctx.clip_dir / "cover/cover.png"
    if cover_import.imported_cover(ctx) is not None or (
        data["status"] == "failed" and image.is_file()
        and ctx.state.step("title_cover").get("status") == "DONE"
        and (ctx.state.step("title_cover").get("at") != data["title_cover_at"]
             or "title_cover" in (ctx.state.data.get("rewind") or {}).get("steps", []))
        and hashlib.sha256(image.read_bytes()).hexdigest() != data["image_sha256"]
    ):
        path.unlink()
        return None
    if data["status"] == "active":      # an earlier version's review cover change: nothing applies it now (only step 6 writes)
        finish(ctx)
        return None
    version = _version() if data["status"] == "failed" else ""
    if version and version != data["version"]:
        data.update(status="active", version=version)
        _write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))
        retry = ctx.state.data.get("cover_retry") or {}
        if not retry.get("active") and retry.get("review_text_used"):
            with ctx.state.lock:
                retry["review_reuse_only"] = True
                ctx.state.save()
    return data


def pending_guard(ctx, *, active=False):
    """Refuse to finish an unresolved review, including after a restart or a package rebuild."""
    if (ctx.state.data.get("cover_retry") or {}).get("pending_by") == "review":
        from .cover_rewind import resume
        return resume(ctx)
    pending = _pending(ctx)
    if pending and (active or pending["status"] == "failed"):
        retry = ctx.state.data.get("cover_retry") or {}
        if (active and retry.get("active") and pending["status"] == "failed"
                and "title_cover" in (ctx.state.data.get("rewind") or {}).get("steps", [])
                and ctx.state.step("title_cover").get("status") == "DONE"
                and str(pending.get("detail") or "").startswith(("RECENT_REPEAT_FORCED", "COVER_FACE_EVIDENCE_MISSING"))):
            from .cover_rewind import request
            return request(ctx, str(pending["detail"]) + "；重做后封面未变化", by="package", pending=pending)
        reason = NOT_APPLIED if pending["status"] == "failed" else "REVIEW_COVER_INCOMPLETE"
        return _fail(reason, pending.get("detail") or "复审封面修改尚未完成，不封存", cpa=pending.get("cpa", []))
    return None


def resumed_review(ctx):
    pending = _pending(ctx)
    if pending and pending["status"] == "active" and pending.get("review_call"):
        return {**pending["review_call"], "cached": True}
    retry = ctx.state.data.get("cover_retry") or {}
    if retry.get("active") and retry.get("review_call"):
        return {**retry["review_call"], "cached": True}
    return None


def with_prior_calls(outcome, calls):
    outcome.cpa = [*calls, *outcome.cpa]
    return outcome


def _ask_mend(ctx, call_id, prompt, problem, cpa_calls, *, cache_only=False, rejected_out=None):
    """One bounded answer using the step-6 format gate; rejected answers count as this attempt."""
    if cache_only:
        from .step_io import _cpa_cache_path, _cpa_settings_of
        model, effort, tokens, _ = _cpa_settings_of("cover-text-fix")
        cache = _cpa_cache_path(ctx, prompt, effort=effort, model=model, max_output_tokens=tokens)
        try:
            record = json.loads(cache.read_text(encoding="utf-8"))
            value = _json_from_text(record["response_text"])
            if not _cpa_ok(record) or problem(value):
                raise ValueError("cached rewrite is not valid")
        except (OSError, ValueError, TypeError, KeyError):
            return None, ["先前改写没有可复用的缓存；原有预算已用完"], False
        cpa_calls.append(_log({**record, "call_id": call_id, "cached": True, "cache_path": str(cache)}))
        return value, [], False
    record = _ask_cpa(ctx, call_id, prompt, purpose="cover-text-fix", max_attempts=1, transport_tries=1,
                      accepts=lambda value: f"COVER_TEXT_SHAPE ({found})" if (found := problem(value)) else "")
    logged = _log(record)
    rejected = logged.get("rejected_answers") or []
    if rejected:
        logged["tolerated"] = True
    cpa_calls.append(logged)
    if rejected:
        if rejected_out is not None:
            path = ctx.clip_dir / "cpa" / f"{call_id}.rejected-{rejected[-1]['attempt']}.completion.txt"
            try:
                rejected_out.append(_json_from_text(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass  # the format refusal remains authoritative even when its completion cannot be recovered
        return None, [f"改写格式未通过：{item['reason']}" for item in rejected], False
    if not _cpa_ok(record):
        return None, [failure_line(record)], True
    return _json_from_text(record["response_text"]), [], False


def _transaction_dir(ctx):
    return ctx.clip_dir / "cover/review-transaction"


def finish(ctx):
    """Discard this step's recovery copy after the rewind request has been saved."""
    root = _transaction_dir(ctx)
    if root.exists():
        shutil.rmtree(root)
    _pending_path(ctx).unlink(missing_ok=True)


def recover(ctx):
    """An interrupted application is replayed from the exact files seen by the review."""
    root = _transaction_dir(ctx)
    marker = root / "pending.json"
    if not marker.exists():
        return
    entries = json.loads(marker.read_text(encoding="utf-8"))
    for index, entry in enumerate(entries):
        target = ctx.clip_dir / entry["path"]
        if entry["exists"]:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / str(index), target)
        else:
            target.unlink(missing_ok=True)
    shutil.rmtree(root)


def kept_published_cover(ctx):
    """A revision keeps the published cover (cover_import.adopt of the published one): its words are not the writer's."""
    if not ctx.state.data.get("revised_from"):
        return False
    path = ctx.clip_dir / "cover/cand/choose.json"
    if not path.is_file():
        return False
    choice = json.loads(path.read_text(encoding="utf-8"))
    return choice.get("source") == "imported" and choice.get("decided_by") == "修订沿用已发布的封面"
