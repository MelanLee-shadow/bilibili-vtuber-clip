"""Private, source-bound shabutton catalog fetched by the approved shared script."""

from __future__ import annotations
import os
from pathlib import Path
from urllib.parse import quote

from .title_cover_private import private_root

MANIFEST_UNDER_ROOT = "shabutton/source-manifest.json"
FETCH_SHA256 = "sha256:b32ebc7051e4bc6d854c86b6123f242a3d5ef66b9334083c72824412a2606709"
PAGE = "https://lu-91015.github.io/shadowlee.github.io/"
IMAGE_BASE = PAGE + "assets/images/emotes/"


def manifest_path() -> Path:
    return Path(os.environ.get("LIDOUSHA_SHABUTTON_MANIFEST") or private_root() / MANIFEST_UNDER_ROOT)


def validate_manifest(value: object) -> list[dict]:
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != "lidousha-shabutton-assets.v1"
        or value.get("fetch_script_sha256") != FETCH_SHA256
        or value.get("source_page") != PAGE
    ):
        raise ValueError("SHABUTTON_SOURCE_MANIFEST_INVALID")
    entries = value.get("entries")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 512:
        raise ValueError("SHABUTTON_CATALOG_INVALID")
    ids = set()
    for row in entries:
        if not isinstance(row, dict):
            raise ValueError("SHABUTTON_CATALOG_SOURCE_INVALID")
        name = str(row.get("file") or "")
        if (
            Path(name).name != name
            or name in {"", ".", ".."}
            or not str(row.get("id") or "").startswith("shabutton:")
            or row["id"] in ids
            or row.get("source_url") != IMAGE_BASE + quote(name)
        ):
            raise ValueError("SHABUTTON_CATALOG_SOURCE_INVALID")
        ids.add(row["id"])
    return entries
