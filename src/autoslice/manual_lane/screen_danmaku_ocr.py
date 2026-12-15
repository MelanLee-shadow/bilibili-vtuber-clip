"""Upfront 1-call Vision + Local-OCR screen layout survey & danmaku extraction.

Runs for ALL clips (both with native `.xml` danmaku and without):
- Clips WITH native `.xml`: `ensure_screen_layout` runs `survey_screen_ocr.py --layout-only --known-chat ...`
  once per clip to produce `subs/screen_layout.json`, never touching native `.xml` `danmaku/lines.json`.
- Clips WITHOUT native events (including a header-only replay XML): `fallback_timeline` surveys the layout AND runs dense per-zone local RapidOCR
  to populate `danmaku/lines.json` with `clock="screen", source="screen_ocr"` rows.
"""
from __future__ import annotations

import json
import shlex
from collections.abc import Sequence
from typing import Any

from .adapters import LocalRemote, SshRemote, remote_python, root_script
from .runner import Ctx
from .step_io import REMOTE_TOOLS, _local, _run_remote, put_pick_frame

LAYOUT_FILE = "subs/screen_layout.json"
CACHE_FILE = "subs/screen_danmaku.json"
REMOTE_SCRIPT = "survey_screen_ocr.py"


def _run_survey(
    ctx: Ctx,
    cut_len: float,
    *,
    layout_only: bool,
    known_chat: Sequence[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
    rd = ctx.remote_dir
    remote_dir = f"{rd}/screen_ocr"
    script_name = "s3-screen-layout" if layout_only else "s3-screen-danmaku"
    try:
        put_pick_frame(ctx, remote_dir)
        for name in ("ocr_frames.py", REMOTE_SCRIPT):
            ctx.adapters.remote.put(REMOTE_TOOLS / name, f"{remote_dir}/{name}")
        extra_flags = " --layout-only" if layout_only else ""
        if known_chat:
            known_local = _local(ctx, "subs/_known_chat_for_layout.json")
            known_local.write_text(
                json.dumps([{"t_s": r.get("t_s", 0), "text": r.get("text", "")} for r in known_chat[:250]], ensure_ascii=False),
                encoding="utf-8",
            )
            ctx.adapters.remote.put(known_local, f"{remote_dir}/known_chat.json")
            known_local.unlink(missing_ok=True)
            extra_flags += f" --known-chat {shlex.quote(remote_dir + '/known_chat.json')}"

        cmd = remote_python(
            f"{shlex.quote(remote_dir + '/' + REMOTE_SCRIPT)} "
            f"{shlex.quote(rd + '/cut/cut.mp4')} "
            f"{shlex.quote(remote_dir + '/frames')} "
            f"{shlex.quote(remote_dir + '/layout.json')} "
            f"{shlex.quote(remote_dir + '/lines.json')} "
            f"{max(0.5, float(cut_len)):.3f}{extra_flags}"
        )
        if isinstance(ctx.adapters.remote, (SshRemote, LocalRemote)):
            from .step3_materials import hybrid_vision_command
            exec_block = root_script(hybrid_vision_command(cmd, rd), env=["cpa"], optional=True, owned=remote_dir, recursive=True)
        else:
            exec_block = f"{cmd}\n"
        body = f"mkdir -p {shlex.quote(remote_dir + '/frames')}\n{exec_block}"
        res = _run_remote(ctx, script_name, body, timeout=600)
        if res.rc != 0:
            return None, None
        layout_local = _local(ctx, LAYOUT_FILE)
        ctx.adapters.remote.get(f"{remote_dir}/layout.json", layout_local)
        layout_doc = json.loads(layout_local.read_text(encoding="utf-8"))
        rows: list[dict[str, Any]] = []
        if not layout_only:
            lines_local = _local(ctx, "subs/_screen_lines_raw.json")
            ctx.adapters.remote.get(f"{remote_dir}/lines.json", lines_local)
            rows = json.loads(lines_local.read_text(encoding="utf-8"))
            lines_local.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError, KeyError):
        return None, None

    if not isinstance(layout_doc, dict) or layout_doc.get("available") is not True:
        return None, None
    return layout_doc, rows


def _can_survey(ctx: Ctx) -> bool:
    return isinstance(ctx.adapters.remote, (SshRemote, LocalRemote)) or (ctx.clip_dir / "cut/cut.mp4").is_file()


def surveyed_rows(ctx, cut_len, rows, *, empty_session):
    """A replay XML can contain just a room identifier. Survey once, retaining real native records."""
    if empty_session and _can_survey(ctx):
        return fallback_timeline(ctx, cut_len) or []
    ensure_screen_layout(ctx, cut_len, known_chat=rows)
    return rows


def ensure_screen_layout(
    ctx: Ctx,
    cut_len: float,
    *,
    known_chat: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    layout_path = ctx.clip_dir / LAYOUT_FILE
    if layout_path.is_file():
        try:
            doc = json.loads(layout_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("available") is True:
                return doc
        except (OSError, ValueError):
            pass
    if not _can_survey(ctx):
        return None
    doc, _ = _run_survey(ctx, cut_len, layout_only=True, known_chat=known_chat)
    return doc


def load_zones(clip_dir) -> dict[str, Any] | None:
    path = clip_dir / LAYOUT_FILE
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    zones = doc.get("zones") if isinstance(doc, dict) and doc.get("available") is True else None
    return zones if isinstance(zones, dict) else None


def fallback_timeline(ctx: Ctx, cut_len: float) -> list[dict[str, Any]] | None:
    cache_path = ctx.clip_dir / CACHE_FILE
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("available") is True and isinstance(cached.get("rows"), list):
                return cached["rows"]
        except (OSError, ValueError):
            pass
    layout_doc, rows = _run_survey(ctx, cut_len, layout_only=False)
    if layout_doc is None or not isinstance(rows, list):
        return None
    _local(ctx, CACHE_FILE).write_text(
        json.dumps({"available": True, "layout": layout_doc, "rows": rows}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    return rows
