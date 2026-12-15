"""The on-host manual-lane cover lock and a compact cross-task selection history."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from . import channel
from .layout import LANE_DIR, layout
from .step6_cover_types import ROTATION_KEYS

if TYPE_CHECKING:
    from .step6_cover_types import CoverRoute, RecentCover


def shared_root(clip_dir: Path, remote: object = None) -> Path | None:
    """On the media host all tasks use its lane root; remote controllers outside it retain their own batch boundary."""
    from .adapters import LocalRemote

    task = Path(clip_dir).parent.parent
    root = Path(layout().work_root) / LANE_DIR
    if task.parent.resolve() == root.resolve() or isinstance(remote, LocalRemote):
        if not root.is_dir():
            raise FileNotFoundError(f"the shared cover-history root does not exist: {root}")
        return root
    return None


def for_context(ctx: object) -> Path | None:
    adapters = getattr(ctx, "adapters", None)
    return shared_root(getattr(ctx, "clip_dir"), getattr(adapters, "remote", None))


def _history(root: Path) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", channel.PROFILE_ID):
        raise ValueError("invalid channel profile for cover history")
    return root / f".cover-history-{channel.PROFILE_ID}.jsonl"


def recent(ctx: object) -> list[dict[str, Any]]:
    """The latest recorded selection for each clip, excluding the clip currently being rebuilt."""
    root = for_context(ctx)
    if root is None or not (path := _history(root)).is_file():
        return []
    clip = Path(getattr(ctx, "clip_dir"))
    own = (str(clip.parent.parent.resolve()), clip.name)
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if (not isinstance(row, dict) or not isinstance(row.get("task"), str) or not isinstance(row.get("cid"), str)
                or not isinstance(row.get("route"), dict) or not isinstance(row.get("written_ns"), int)):
            raise ValueError(f"invalid shared cover history: {path}")
        latest[(row["task"], row["cid"])] = row
    return [row for key, row in latest.items() if key != own]


def visual_covers(ctx: object, own: Sequence[RecentCover]) -> list[RecentCover]:
    """Merge `own` channel covers with other channels' on-host covers for shared visual rotation (layout, style, font)."""
    root = for_context(ctx)
    if root is None:
        return list(own)
    from . import layout as layout_mod
    from .step6_cover import actual_template, legacy_template, superseded

    clip = Path(getattr(ctx, "clip_dir"))
    own_task = clip.parent.parent
    extra: dict[tuple[str, str, str, str], tuple[str, int, RecentCover]] = {}
    raw_rows: list[tuple[str, str, CoverRoute, int]] = []
    for hpath in sorted(root.glob(".cover-history-*.jsonl")):
        if not hpath.is_file() or hpath == _history(root):
            continue
        for line in hpath.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if (isinstance(row, dict) and isinstance(row.get("task"), str) and isinstance(row.get("cid"), str)
                    and isinstance(row.get("route"), dict) and isinstance(row.get("written_ns"), int)):
                tpath = Path(row["task"])
                if not superseded(tpath, row["cid"]) and layout_mod.task_work_root(tpath) is None:
                    raw_rows.append((row["task"], row["cid"], cast("CoverRoute", row["route"]), row["written_ns"]))
    for cpath in root.glob("*/clips/*/title/candidates.json"):
        peer_task, other_clip = cpath.parents[3], cpath.parents[1]
        if peer_task == own_task or superseded(peer_task, other_clip.name) or layout_mod.task_work_root(peer_task) is not None:
            continue
        try:
            doc = json.loads(cpath.read_text(encoding="utf-8"))
            mtime = cpath.stat().st_mtime_ns
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and isinstance(doc.get("cover_route"), dict):
            raw_rows.append((str(peer_task.resolve()), other_clip.name, cast("CoverRoute", doc["cover_route"]), mtime))
    for task_name, cid, route, stamp in raw_rows:
        if route.get("method") != "skill.candidates" or not route.get("chosen") or not route.get("at"):
            continue
        names = (route.get("peers") or {}).get("names") or []
        if not names or names[0] == channel.HOST:
            continue
        chosen = route["chosen"]
        tid = actual_template(chosen) or chosen.get("template_id") or legacy_template(chosen)
        cover: RecentCover = {
            "cid": cid, "at": route["at"], "route": chosen.get("route") or "", "main_emote": chosen.get("main_emote"),
            "recording_date": route.get("recording_date"), "style_id": chosen.get("style_id"),
            "host_side": chosen.get("host_side"), "layout": chosen.get("layout"),
            "composition_key": chosen.get("composition_key"), "background_id": chosen.get("background_id"),
            "font_id": chosen.get("font_id"), "template_id": tid, "base_frame": route.get("base_frame"), "guest_assets": {},
        }
        extra[(task_name, cid, str(route["at"]), str(tid))] = (str(route["at"]), stamp, cover)
    if not extra:
        return list(own)
    merged = [(str(c.get("at") or ""), i, c) for i, c in enumerate(own)] + list(extra.values())
    return [c for _, _, c in sorted(merged, key=lambda item: item[:2])]


def note(ctx: object, route: Mapping[str, Any]) -> None:
    """Append a selected cover while the caller holds the shared lock, before publishing the local candidate record."""
    root = for_context(ctx)
    if root is None:
        return
    clip = Path(getattr(ctx, "clip_dir"))
    chosen = route.get("chosen") or {}
    if not isinstance(chosen, Mapping) or not chosen.get("template_id") or not route.get("at"):
        raise ValueError("selected cover has no template or timestamp")
    guests = route.get("guests") or {}
    on_cover = guests.get("on_cover") or [] if isinstance(guests, Mapping) else []
    compact = {"method": "skill.candidates", "at": route["at"], "recording_date": route.get("recording_date"),
               "chosen": {k: chosen.get(k) for k in ROTATION_KEYS},       # the fields the rotation reads back
               "peers": {"names": [channel.HOST]}, "base_frame": route.get("base_frame"),
               "guests": {"on_cover": [{"name": g["name"], "asset_id": g["asset_id"]}
                                       for g in on_cover if isinstance(g, Mapping) and g.get("name") and g.get("asset_id")]}}
    row = {"task": str(clip.parent.parent.resolve()), "cid": clip.name, "written_ns": time.time_ns(), "route": compact}
    with _history(root).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
