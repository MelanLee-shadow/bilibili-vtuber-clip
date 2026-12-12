"""The persisted `redo --fresh-title` request of a clip, read and cleared by step 6's title half (split out of step6_title)."""

from __future__ import annotations

import json
import uuid
from typing import cast

from . import title_acceptance
from .input_guard import InputUnreadable
from .runner import Ctx


def fresh_title_request(ctx: Ctx) -> tuple[bool, str, int, str]:
    """(want_fresh, previous_title, attempt, request_id): read any persisted `fresh_title` request written by
    `redo --fresh-title` from clip state (memory or disk); when active, increment and persist `attempt` (and assign a
    unique `request` id if absent) so every round and every retry of the same request carries a distinct prompt and
    cannot replay an earlier round's or attempt's cached answer."""
    from .state import ClipState, StateError

    raw: object = ctx.state.data.get(title_acceptance.FRESH_TITLE_KEY)
    if not raw and ctx.state.path.is_file():
        try:
            disk_raw = json.loads(ctx.state.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:  # a `redo --fresh-title` request would be missed and the old title kept
            raise InputUnreadable("本片状态（有没有换新标题的请求）", exc) from exc
        if isinstance(disk_raw, dict):
            raw = disk_raw.get(title_acceptance.FRESH_TITLE_KEY)
    if not raw:
        return False, "", 0, ""
    prev = ""
    prev_attempt = 0
    req_id = ""
    if isinstance(raw, dict):
        if isinstance(raw.get("previous_title"), str):
            prev = raw["previous_title"].strip()
        if isinstance(raw.get("attempt"), int) and not isinstance(raw.get("attempt"), bool):
            prev_attempt = raw["attempt"]
        if isinstance(raw.get("request"), str):
            req_id = raw["request"].strip()
    if not prev:
        loaded = title_acceptance.load_receipt(ctx.clip_dir)
        if loaded.receipt is not None:
            prev = str(loaded.receipt["title"]).strip()
        elif (title_file := ctx.clip_dir / "title/title.txt").is_file():
            prev = title_file.read_text(encoding="utf-8").strip()
    if not req_id:
        req_id = uuid.uuid4().hex[:8]
    attempt = prev_attempt + 1
    updated: dict[str, object] = {"request": req_id, "attempt": attempt}
    if prev:
        updated["previous_title"] = prev
    with ctx.state.lock:
        cast("dict[str, object]", ctx.state.data)[title_acceptance.FRESH_TITLE_KEY] = updated
        if ctx.state.path.is_file():
            try:
                disk = ClipState.load(ctx.state.path)
            except StateError:
                disk = None
            if disk is not None:
                cast("dict[str, object]", disk.data)[title_acceptance.FRESH_TITLE_KEY] = updated
                disk.save()
    return True, prev, attempt, req_id


def clear_fresh_title_flag(ctx: Ctx) -> None:
    """Clear the persisted `fresh_title` request once step 6 has produced a title, keeping disk state intact."""
    from .state import ClipState, StateError

    with ctx.state.lock:
        had_mem = title_acceptance.FRESH_TITLE_KEY in ctx.state.data
        if had_mem:
            cast("dict[str, object]", ctx.state.data).pop(title_acceptance.FRESH_TITLE_KEY, None)
        if ctx.state.path.is_file():
            try:
                disk = ClipState.load(ctx.state.path)
            except StateError:
                disk = None
            if disk is not None and title_acceptance.FRESH_TITLE_KEY in disk.data:
                cast("dict[str, object]", disk.data).pop(title_acceptance.FRESH_TITLE_KEY, None)
                disk.save()
                return
        if had_mem:
            ctx.state.save()
