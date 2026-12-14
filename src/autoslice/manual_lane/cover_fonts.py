"""Cover multi-font pool staging, recent-font history, and SHA-256 resolution."""

from __future__ import annotations

import hashlib
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from ..cover_style_rotation import REPO_TABLE, load_table

RECENT_FONT_WINDOW = 1


def font_pool() -> dict[str, dict[str, str]]:
    table = load_table(REPO_TABLE)
    raw = table.get("font_pool")
    return dict(raw) if isinstance(raw, dict) else {}


def routing_enabled() -> bool:
    """Whether covers choose their font by type (the style table's `font_routing.enabled`: the one switch the job and
    the renderer read; 12-12: the job passed True while the table said false)."""
    routing = load_table(REPO_TABLE).get("font_routing")
    return bool(routing.get("enabled")) if isinstance(routing, dict) else bool(routing)


def recent_font_ids(covers: Sequence[Mapping[str, object]]) -> list[str]:
    ids = [str(fid).strip() for c in covers if (fid := c.get("font_id")) and str(fid).strip()]
    return ids[-RECENT_FONT_WINDOW:] if ids else []


def remote_stage_script(cover_font_remote: str, rd: str) -> str:
    """Stage the primary cover font and any sibling verified pool fonts into `<rd>/cover/fonts/`.

    Preserves the exact `mkdir -p <rd>/cover/fonts <rd>/cover/cand` leading line that test harnesses parse.
    """
    primary = PurePosixPath(cover_font_remote)
    parent = str(primary.parent)
    pool_files = sorted({meta["file"] for meta in font_pool().values() if isinstance(meta.get("file"), str)} - {primary.name})
    extra = "".join(
        f"if [ -f {shlex.quote(f'{parent}/{name}')} ]; then cp {shlex.quote(f'{parent}/{name}')} {rd}/cover/fonts/{shlex.quote(name)}; fi\n"
        for name in pool_files
    )
    return (
        f"mkdir -p {rd}/cover/fonts {rd}/cover/cand\n"
        f"cp {cover_font_remote} {rd}/cover/fonts/{primary.name}\n"
        + extra
    )


def resolve_font_for_sha(default_font: str, want_sha: str | None) -> str:
    """Resolve the local/staged font file in `dirname(default_font)` matching `want_sha`, or `default_font`."""
    if not want_sha:
        return default_font
    base = Path(default_font)
    for fid, meta in font_pool().items():
        if meta.get("sha256") == want_sha and meta.get("file"):
            cand = str(PurePosixPath(str(base.parent)) / meta["file"])
            if not base.parent.exists() or Path(cand).is_file():
                return cand
    if base.parent.is_dir():
        for cand_p in sorted(base.parent.iterdir()):
            if cand_p.is_file() and cand_p.suffix.lower() in (".ttf", ".otf"):
                if hashlib.sha256(cand_p.read_bytes()).hexdigest() == want_sha:
                    return str(cand_p)
    return default_font
