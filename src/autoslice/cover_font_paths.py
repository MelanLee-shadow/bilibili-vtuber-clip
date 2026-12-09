"""Filesystem-only font path resolution for cover rendering."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def resolve_cover_fonts_dir(
    media_path: Path | None,
    *,
    channel_profile: Any,
    root: Path,
) -> Path | None:
    """Resolve selected-profile fonts while retaining runtime fallbacks."""

    candidates: list[Path] = []
    env_value = os.environ.get("AUTOSLICE_FONTS_DIR") or os.environ.get(
        "LIDOUSHA_FONTS_DIR"
    )
    if env_value:
        candidates.append(Path(env_value))
    if media_path is not None:
        for parent in [media_path.parent, *media_path.parents]:
            candidates.append(parent / "fonts")
    candidates.extend(
        [
            channel_profile.asset_directory("fonts", repo_root=root),
            root / "assets" / "fonts",
            root / "assets",
            Path("/app/assets/fonts"),
            Path("/opt/bilive/app/assets/fonts"),
            Path("/app/assets"),
            Path("/opt/bilive/app/assets"),
        ]
    )
    return next(
        (candidate for candidate in candidates if candidate.is_dir()),
        None,
    )


def cover_fallback_font_candidates(
    *,
    channel_profile: Any,
    root: Path,
) -> list[Path]:
    return [
        candidate
        for candidate in (
            channel_profile.asset_directory("fonts", repo_root=root)
            / "SmileySans-Oblique.ttf",
        )
        if candidate.is_file()
    ]
