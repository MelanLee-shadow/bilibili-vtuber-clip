"""The other uploaders' clips of the same session, as step 0's duplicate check recorded them (dedup/result.json): the one
reader of that record for the steps that learn from them (collab_guests.peer_titles: who a 【】 names; the lean title
reading: the angles the other clippers took)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PEER_VIDEOS = "dedup/result.json"              # step 0: other uploaders' clips of the session


def videos(clip_dir: Path) -> list[dict[str, Any]]:
    """The videos step 0 recorded for this clip's session (`videos`, in the file's order); [] when it recorded none."""
    path = clip_dir / PEER_VIDEOS
    if not path.exists():
        return []
    return [v for v in json.loads(path.read_text(encoding="utf-8")).get("videos") or [] if isinstance(v, dict)]


def titles(clip_dir: Path) -> list[str]:
    """Their titles, as written, in the file's order."""
    return [title for v in videos(clip_dir) if (title := str(v.get("title") or "").strip())]
