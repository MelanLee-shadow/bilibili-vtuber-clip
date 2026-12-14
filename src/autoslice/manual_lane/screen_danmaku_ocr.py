"""Upfront local-OCR screen layout survey & danmaku extraction when native .xml chat is absent."""
from __future__ import annotations

import json
import shlex
from typing import Any

from .adapters import remote_python
from .runner import Ctx
from .step_io import REMOTE_TOOLS, _local, _run_remote, put_pick_frame

LAYOUT_FILE = "subs/screen_layout.json"
CACHE_FILE = "subs/screen_danmaku.json"
REMOTE_SCRIPT = "survey_screen_ocr.py"


def fallback_timeline(ctx: Ctx, cut_len: float) -> list[dict[str, Any]] | None:
    """Return screen-OCR chat rows when native `.xml` is unavailable and local RapidOCR is installed, else None."""
    cache_path = ctx.clip_dir / CACHE_FILE
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("available") is True and isinstance(cached.get("rows"), list):
                return cached["rows"]
        except (OSError, ValueError):
            pass

    rd = ctx.remote_dir
    remote_dir = f"{rd}/screen_ocr"
    try:
        put_pick_frame(ctx, remote_dir)
        for name in ("ocr_frames.py", REMOTE_SCRIPT):
            ctx.adapters.remote.put(REMOTE_TOOLS / name, f"{remote_dir}/{name}")
        cmd = remote_python(
            f"{shlex.quote(remote_dir + '/' + REMOTE_SCRIPT)} "
            f"{shlex.quote(rd + '/cut/cut.mp4')} "
            f"{shlex.quote(remote_dir + '/frames')} "
            f"{shlex.quote(remote_dir + '/layout.json')} "
            f"{shlex.quote(remote_dir + '/lines.json')} "
            f"{max(0.5, float(cut_len)):.3f}"
        )
        body = f"mkdir -p {shlex.quote(remote_dir + '/frames')}\n{cmd}\n"
        res = _run_remote(ctx, "s3-screen-danmaku", body, timeout=600)
        if res.rc != 0:
            return None
        layout_local = _local(ctx, LAYOUT_FILE)
        lines_local = _local(ctx, "subs/_screen_lines_raw.json")
        ctx.adapters.remote.get(f"{remote_dir}/layout.json", layout_local)
        ctx.adapters.remote.get(f"{remote_dir}/lines.json", lines_local)
        layout_doc = json.loads(layout_local.read_text(encoding="utf-8"))
        rows = json.loads(lines_local.read_text(encoding="utf-8"))
        lines_local.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError):
        return None

    if not isinstance(layout_doc, dict) or layout_doc.get("available") is not True or not isinstance(rows, list):
        return None

    _local(ctx, CACHE_FILE).write_text(
        json.dumps({"available": True, "layout": layout_doc, "rows": rows}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    return rows
