"""Reuse the layout survey. OCR the chat on missing feeds, or supplement SC on imported replays."""
from __future__ import annotations

import json
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from ..text.chat_read_aloud_match import chat_end_s, normalize_chat_text
from .adapters import LocalRemote, SshRemote, remote_python, root_script
from .recorder_events import Danmaku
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
    known_chat: Sequence[Danmaku] | None = None,
    known_layout: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None, str]:
    """(layout, rows, why it failed).  No layout and no reason: the host has neither OCR nor a vision model, nothing went
    wrong; no layout and a reason: the survey itself failed."""
    rd = ctx.remote_dir
    remote_dir = f"{rd}/screen_ocr"
    script_name = "s3-screen-layout" if layout_only else "s3-screen-danmaku"
    try:
        put_pick_frame(ctx, remote_dir)
        for name in ("ocr_frames.py", REMOTE_SCRIPT):
            ctx.adapters.remote.put(REMOTE_TOOLS / name, f"{remote_dir}/{name}")
        extra_flags = " --layout-only" if layout_only else ""
        if known_chat and not known_layout:
            known_local = _local(ctx, "subs/_known_chat_for_layout.json")
            known_local.write_text(
                json.dumps([{"t_s": r.get("t_s", 0), "text": r.get("text", "")} for r in known_chat[:250]], ensure_ascii=False),
                encoding="utf-8",
            )
            ctx.adapters.remote.put(known_local, f"{remote_dir}/known_chat.json")
            known_local.unlink(missing_ok=True)
            extra_flags += f" --known-chat {shlex.quote(remote_dir + '/known_chat.json')}"
        if known_layout:
            kl_local = _local(ctx, "subs/_known_layout_for_ocr.json")
            kl_local.write_text(json.dumps({"zones": known_layout["zones"]}, ensure_ascii=False), encoding="utf-8")
            ctx.adapters.remote.put(kl_local, f"{remote_dir}/known_layout.json")
            kl_local.unlink(missing_ok=True)
            extra_flags += f" --known-layout {shlex.quote(remote_dir + '/known_layout.json')}"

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
            exec_block = root_script(
                cmd if known_layout else hybrid_vision_command(cmd, rd),
                env=[] if known_layout else ["cpa"], optional=True, owned=remote_dir, recursive=True,
            )
        else:
            exec_block = f"{cmd}\n"
        body = f"mkdir -p {shlex.quote(remote_dir + '/frames')}\n{exec_block}"
        res = _run_remote(ctx, script_name, body, timeout=600)
        if res.rc != 0:
            return None, None, f"分区脚本退出码 {res.rc}：{(res.stdout + res.stderr)[-300:]}"
        layout_local = _local(ctx, "subs/_ocr_run.json" if known_layout else LAYOUT_FILE)
        ctx.adapters.remote.get(f"{remote_dir}/layout.json", layout_local)
        layout_doc = json.loads(layout_local.read_text(encoding="utf-8"))
        if known_layout:
            layout_local.unlink(missing_ok=True)
        if not isinstance(layout_doc, dict) or layout_doc.get("available") not in (True, False):
            return None, None, f"分区结果读回来的形状不对：{str(layout_doc)[:200]}"
        if layout_doc["available"] is False:
            return None, None, ""
        if not layout_only and layout_doc.get("dense_available") is False:
            return layout_doc, [], ""
        rows: list[dict[str, Any]] = []
        if not layout_only:
            lines_local = _local(ctx, "subs/_screen_lines_raw.json")
            ctx.adapters.remote.get(f"{remote_dir}/lines.json", lines_local)
            rows = json.loads(lines_local.read_text(encoding="utf-8"))
            lines_local.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        return None, None, f"{type(exc).__name__}: {str(exc)[-300:]}"

    return known_layout or layout_doc, rows, ""


def _can_survey(ctx: Ctx) -> bool:
    return isinstance(ctx.adapters.remote, (SshRemote, LocalRemote)) or (ctx.clip_dir / "cut/cut.mp4").is_file()


def public_replay(clip_dir: Path) -> bool:
    """Both the public XML endpoint and the importer supply ordinary comments only."""
    path = clip_dir / "danmaku/recording.xml"
    if not path.is_file():
        return False
    with path.open("rb") as xml:
        header = xml.read(4096).partition(b"<d ")[0]
    source = header.partition(b"<source>")[2].partition(b"</source>")[0].strip()
    return source == b"k-v" or source.startswith(b"official-replay:")


def surveyed_rows(ctx: Ctx, cut_len: float, rows: list[Danmaku], *, empty_session: bool) -> list[Danmaku]:
    """Survey layout and on-screen paid messages; retain native ordinary chat when XML events exist."""
    if not _can_survey(ctx):
        return rows
    if empty_session:
        return cast("list[Danmaku]", fallback_timeline(ctx, cut_len) or [])
    if not public_replay(ctx.clip_dir):
        ensure_screen_layout(ctx, cut_len, known_chat=rows)
        return rows
    screen_rows = fallback_timeline(ctx, cut_len, known_chat=rows)
    if not screen_rows:
        return rows
    paid = [row for row in rows if row.get("type") == "sc"]
    merged = list(rows)
    for row in screen_rows:
        if row.get("type") != "sc" or not (key := normalize_chat_text(row.get("text", ""))):
            continue
        if any(
            row["t_s"] - 15 <= native["t_s"] <= chat_end_s(row) + 2
            and normalize_chat_text(native["text"]) == key
            and (not native.get("sender") or not row.get("sender") or native["sender"] == row["sender"])
            for native in paid
        ):
            continue
        merged.append(cast(Danmaku, row))
    return merged


def _read_existing_layout(clip_dir: Path) -> dict[str, Any] | None:
    layout_path = clip_dir / LAYOUT_FILE
    if not layout_path.is_file():
        return None
    try:
        doc = json.loads(layout_path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and doc.get("available") is True:
            return doc
    except (OSError, ValueError):
        pass
    return None


def ensure_screen_layout(
    ctx: Ctx,
    cut_len: float,
    *,
    known_chat: Sequence[Danmaku] | None = None,
) -> dict[str, Any] | None:
    existing = _read_existing_layout(ctx.clip_dir)
    if existing is not None:
        return existing
    if not _can_survey(ctx):
        return None
    doc, _, _ = _run_survey(ctx, cut_len, layout_only=True, known_chat=known_chat)
    return doc


def survey_for_replies(ctx: Ctx) -> str:
    """Make sure the clip has its screen layout before step 5 places the host's answered viewer quotes.  "" when it
    has one or the host cannot survey at all (the card step says so); otherwise why the survey failed."""
    if _read_existing_layout(ctx.clip_dir) is not None or not _can_survey(ctx):
        return ""
    from .transcript_cut_guard import _probe_duration

    try:
        length = _probe_duration(ctx.clip_dir)
    except (OSError, ValueError) as exc:
        return f"读不了 cut/probe.json 里的片长：{type(exc).__name__}: {exc}"
    if length is None:
        return "cut/probe.json 里没有片长，不知道分区该取哪几帧"
    return _run_survey(ctx, length, layout_only=True)[2]


def load_zones(clip_dir: Path) -> dict[str, Any] | None:
    doc = _read_existing_layout(clip_dir)
    zones = doc.get("zones") if isinstance(doc, dict) else None
    return zones if isinstance(zones, dict) else None


def fallback_timeline(
    ctx: Ctx,
    cut_len: float,
    *,
    known_chat: Sequence[Danmaku] | None = None,
) -> list[dict[str, Any]] | None:
    cache_path = ctx.clip_dir / CACHE_FILE
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            stale_wrap = (
                isinstance(cached, dict)
                and isinstance(cached.get("layout"), dict)
                and (cached["layout"].get("zones") or {}).get("chat_style") in {"stacked_bubble", "header_time_body"}
                and cached.get("parser_version") != 2
            )
            if not stale_wrap and isinstance(cached, dict) and cached.get("available") is True and isinstance(cached.get("rows"), list):
                if not (ctx.clip_dir / LAYOUT_FILE).is_file() and isinstance(cached.get("layout"), dict):
                    _local(ctx, LAYOUT_FILE).write_text(
                        json.dumps(cached["layout"], ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8",
                    )
                return cached["rows"]
        except (OSError, ValueError):
            pass
    existing_layout = _read_existing_layout(ctx.clip_dir)
    if existing_layout and not isinstance(existing_layout.get("zones"), dict):
        existing_layout = None
    layout_doc, rows, _ = _run_survey(
        ctx,
        cut_len,
        layout_only=False,
        known_chat=known_chat,
        known_layout=existing_layout,
    )
    if layout_doc is None or not isinstance(rows, list):
        return None
    if layout_doc.get("dense_available") is False:
        return rows  # Keep the layout, but retry unavailable OCR rather than caching a false negative.
    _local(ctx, CACHE_FILE).write_text(
        json.dumps({"available": True, "parser_version": 2, "layout": layout_doc, "rows": rows}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    return rows
