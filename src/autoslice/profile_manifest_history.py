"""Git-independent raw manifest history and the asset-only extension relation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import cast

from .profile.profile_manifest_history import HISTORY as HISTORY, _DIGEST as _DIGEST, _document as _document, _archive_bytes as _archive_bytes


HISTORY_SCHEMA = "autoslice-profile-manifest-history.v1"


def _index(repo: Path) -> dict[str, list[str]]:
    document = _document((repo / HISTORY / "index.json").read_bytes())
    if set(document) != {"schema_version", "manifests"} or document["schema_version"] != HISTORY_SCHEMA:
        raise ValueError("invalid manifest history index schema")
    manifests = document["manifests"]
    if not isinstance(manifests, dict):
        raise ValueError("manifest history manifests must be an object")
    result: dict[str, list[str]] = {}
    for locator, entries in manifests.items():
        if (not isinstance(locator, str) or not locator or '\x00' in locator or '\\' in locator
                or ".." in Path(locator).parts
                or Path(locator).as_posix() != locator):
            raise ValueError("invalid manifest history locator")
        if (not isinstance(entries, list) or not entries
                or any(not isinstance(item, str) or _DIGEST.fullmatch(item) is None for item in entries)):
            raise ValueError("manifest history must contain raw sha256 entries")
        history = cast(list[str], entries)
        for digest in history:
            _archive_bytes(repo, digest)
        result[locator] = history
    return result


def _manifest_locator(repo: Path, manifest: Path) -> str:
    resolved = manifest.resolve()
    try:
        return resolved.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def validate_manifest_history(repo: Path, manifest: Path) -> None:
    """The accepted current version is already archived, preserving every predecessor."""
    locator = _manifest_locator(repo, manifest)
    history = _index(repo).get(locator, [])
    current = hashlib.sha256(manifest.read_bytes()).hexdigest()
    if not history or history[-1] != current:
        raise ValueError("manifest history not updated; archive the new version while retaining previous bytes")


def archive_manifest(repo: Path, manifest: Path) -> str:
    """Register a new version only after verifying all previously registered raw bytes."""
    locator = _manifest_locator(repo, manifest)
    index = repo / HISTORY / "index.json"
    manifests = _index(repo) if index.exists() else {}
    raw = manifest.read_bytes()
    _document(raw)
    digest = hashlib.sha256(raw).hexdigest()
    target = repo / HISTORY / f"{digest}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        _archive_bytes(repo, digest)
    else:
        with target.open("xb") as output:
            output.write(raw)
    history = manifests.setdefault(locator, [])
    if not history or history[-1] != digest:
        history.append(digest)
    temporary = index.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"schema_version": HISTORY_SCHEMA, "manifests": manifests},
                                    indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(index)
    return digest
