"""Idempotent post-publication reconciliation for registry and runner state.

The upload ledger is intentionally not an authority here.  New-BV
reconciliation accepts only the hash-bound manifest plus the complete
``VERIFIED_PUBLIC``/season/uploaded evidence closure.  Same-BV reconciliation
accepts only a create-only ``same-bv-repair-completed.v1`` receipt, or the
narrow unchanged-CID ``same-bv-cover-repair-completed.v1`` receipt.  Each
successful reconciliation writes a durable runtime registry overlay before it
projects the same truth into the deployed registry and every matching daily
state file.
"""

from __future__ import annotations

from src.autoslice.evidence_identity import file_sha256 as _evidence_file_sha256
import json
import re
from collections.abc import Mapping
from pathlib import Path


from .publication_state_projection import RECONCILIATION_SCHEMA, PublicationReconciliationError, _DATE_RX, publication_recovery_sidecar_path, runtime_registry_path, validate_runtime_registry_entry  # noqa: F401


_SHA256_RX = re.compile(r"^[0-9a-f]{64}$")


def sha256_file(path: Path) -> str:
    digest = _evidence_file_sha256(path)
    return digest


def _load_object(path: Path, label: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PublicationReconciliationError(
            f"{label} unreadable: {exc}"
        ) from exc
    if not isinstance(value, dict):
        raise PublicationReconciliationError(f"{label} is not an object")
    return value


def _sha_entry(path: Path) -> dict[str, object]:
    resolved = path.resolve()
    return {
        "path": str(resolved),
        "sha256": sha256_file(resolved),
        "bytes": resolved.stat().st_size,
    }


def _validate_sha_entry(value: object, label: str) -> Path:
    if not isinstance(value, Mapping):
        raise PublicationReconciliationError(f"{label} binding is missing")
    path = Path(str(value.get("path") or ""))
    if not path.is_file():
        raise PublicationReconciliationError(f"{label} missing: {path}")
    actual_sha = sha256_file(path)
    actual_bytes = path.stat().st_size
    if value.get("sha256") != actual_sha or value.get("bytes") != actual_bytes:
        raise PublicationReconciliationError(f"{label} hash/bytes drifted")
    return path.resolve()


def _manifest_binding(manifest: dict, manifest_path: Path) -> dict:
    manifest_path = manifest_path.resolve()
    if _load_object(manifest_path, "authorized manifest") != manifest:
        raise PublicationReconciliationError(
            "in-memory manifest differs from bound manifest bytes"
        )
    return _sha_entry(manifest_path)


def _normalise_tags(value: object) -> list[str]:
    if isinstance(value, str):
        return sorted(part.strip() for part in value.split(",") if part.strip())
    if isinstance(value, list):
        return sorted(str(part).strip() for part in value if str(part).strip())
    return []


def _validate_new_public_evidence(
    *,
    manifest: dict,
    manifest_path: Path,
    bvid: str,
    public_verify_path: Path,
    season_verify_path: Path,
    uploaded_path: Path,
) -> tuple[dict, int, int]:
    manifest_binding = _manifest_binding(manifest, manifest_path)
    public = _load_object(public_verify_path, "public verify evidence")
    season = _load_object(season_verify_path, "season verify evidence")
    uploaded = _load_object(uploaded_path, "uploaded completion evidence")
    title = str(manifest.get("title") or "")
    video = manifest.get("video") if isinstance(manifest.get("video"), Mapping) else {}
    cover = manifest.get("cover") if isinstance(manifest.get("cover"), Mapping) else {}
    if (
        manifest.get("manifest_version") != 3
        or not title
        or not str(bvid or "")
        or not _SHA256_RX.fullmatch(str(video.get("sha256") or ""))
        or not _SHA256_RX.fullmatch(str(cover.get("sha256") or ""))
    ):
        raise PublicationReconciliationError(
            "authorized manifest publication identity is incomplete"
        )
    public_view = public.get("public_view")
    public_tags = public.get("public_tags")
    member = public.get("member_archive")
    section = public.get("section_api")
    expected = public.get("expected")
    if (
        public.get("schema_version")
        != "authorized-upload-public-verify.v2"
        or public.get("status") != "VERIFIED_PUBLIC"
        or public.get("bvid") != bvid
        or public.get("manifest_title") != title
        or public.get("problems") != []
        or not isinstance(expected, Mapping)
        or not isinstance(public_view, Mapping)
        or public_view.get("code") != 0
        or public_view.get("state") != 0
        or public_view.get("title") != title
        or public_view.get("desc") != expected.get("description")
        or public_view.get("tid") != expected.get("tid")
        or public_view.get("copyright") != expected.get("copyright")
        or not isinstance(public_view.get("aid"), int)
        or isinstance(public_view.get("aid"), bool)
        or not isinstance(public_view.get("cid"), int)
        or isinstance(public_view.get("cid"), bool)
        or not isinstance(member, Mapping)
        or member.get("aid") != public_view.get("aid")
        or member.get("bvid") not in (None, bvid)
        or member.get("title") != title
        or member.get("desc") != expected.get("description")
        or member.get("tid") != expected.get("tid")
        or member.get("copyright") != expected.get("copyright")
        or member.get("source") != expected.get("source")
        or expected.get("title") != title
        or _normalise_tags(public_tags) != _normalise_tags(expected.get("tags"))
        or _normalise_tags(member.get("tag"))
        != _normalise_tags(expected.get("tags"))
    ):
        raise PublicationReconciliationError(
            "public verify evidence is not a complete exact VERIFIED_PUBLIC closure"
        )
    season_block = manifest.get("season")
    if season_block is None:
        if (
            season.get("schema_version")
            != "authorized-upload-season-verify.v1"
            or season.get("status") != "SEASON_OPTED_OUT"
            or season.get("bvid") != bvid
            or season.get("season_binding") is not None
        ):
            raise PublicationReconciliationError(
                "season opt-out evidence is incomplete"
            )
    else:
        if (
            not isinstance(season_block, Mapping)
            or season.get("schema_version")
            != "authorized-upload-season-verify.v1"
            or season.get("status") != "IN_SEASON_PUBLIC"
            or season.get("bvid") != bvid
            or season.get("title") != title
            or season.get("aid") != public_view.get("aid")
            or season.get("cid") != public_view.get("cid")
            or public_view.get("is_season_display") is not True
            or not isinstance(section, Mapping)
            or section.get("code") != 0
            or section.get("episode_match_count") != 1
            or section.get("episode_titles") != [title]
        ):
            raise PublicationReconciliationError(
                "season/exact-section evidence is not complete"
            )
    if (
        uploaded.get("schema_version") != "authorized-upload-result.v3"
        or uploaded.get("status") != "VERIFIED_PUBLIC"
        or uploaded.get("bvid") != bvid
        or uploaded.get("aid") != public_view.get("aid")
        or uploaded.get("cid") != public_view.get("cid")
        or uploaded.get("title") != title
        or uploaded.get("video_sha256") != video.get("sha256")
        or uploaded.get("cover_sha256") != cover.get("sha256")
        or uploaded.get("manifest") != manifest_binding["path"]
        or uploaded.get("manifest_sha256") != manifest_binding["sha256"]
        or uploaded.get("public_verify")
        != str(public_verify_path.resolve())
        or uploaded.get("public_verify_sha256")
        != sha256_file(public_verify_path)
    ):
        raise PublicationReconciliationError(
            "uploaded completion evidence does not bind VERIFIED_PUBLIC bytes"
        )
    evidence = {
        "manifest": manifest_binding,
        "public_verify": {
            **_sha_entry(public_verify_path),
            "payload": public,
        },
        "season_verify": {
            **_sha_entry(season_verify_path),
            "payload": season,
        },
        "uploaded": {**_sha_entry(uploaded_path), "payload": uploaded},
    }
    return evidence, int(public_view["aid"]), int(public_view["cid"])


def authority_sidecar_path(manifest_path: Path) -> Path:
    name = manifest_path.name
    suffix = ".upload_manifest.json"
    stem = name[: -len(suffix)] if name.endswith(suffix) else name
    return manifest_path.parent / f"{stem}.publication_reconciliation.json"
