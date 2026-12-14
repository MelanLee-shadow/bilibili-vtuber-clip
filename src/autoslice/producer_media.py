"""Media execution, provenance, and rollback transactions for the producer."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .channel_profile import load_channel_profile
from .shadow_review import _sha256

ROOT = Path(__file__).resolve().parents[2]
CHANNEL_PROFILE = load_channel_profile(ROOT)


def run(cmd: list[str], *, timeout: int = 3600) -> None:
    completed = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)
    if completed.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed rc={completed.returncode}: {completed.stderr[-400:]}")


def _validated_burned_artifact(record: dict) -> Path:
    """Return the exact burn bound into the record, never a directory glob."""

    preview = record.get("burned_preview")
    if not isinstance(preview, dict) or preview.get("status") != "BURNED":
        raise RuntimeError(f"FINAL_SUBTITLE_BURN_NOT_READY: {preview}")
    value = preview.get("path")
    burned = Path(str(value)) if value else None
    if burned is None or not burned.is_file():
        raise RuntimeError(f"FINAL_SUBTITLE_BURN_MISSING: {value}")
    actual = "sha256:" + _sha256(burned)
    expected_preview = preview.get("burned_sha256")
    expected_record = (record.get("artifact_hashes") or {}).get("burned_video_sha256")
    if expected_preview != actual or expected_record != actual:
        raise RuntimeError(
            f"FINAL_SUBTITLE_BURN_HASH_MISMATCH: preview={expected_preview} "
            f"record={expected_record} actual={actual}"
        )
    return burned


def _validated_burned_ass_artifact(record: dict) -> Path:
    """Return the exact ASS used by the final burn and bound by the record."""

    preview = record.get("burned_preview")
    if not isinstance(preview, dict) or preview.get("status") != "BURNED":
        raise RuntimeError(f"FINAL_SUBTITLE_BURN_NOT_READY: {preview}")
    value = preview.get("ass_path")
    burned_ass = Path(str(value)) if value else None
    if burned_ass is None or not burned_ass.is_file():
        raise RuntimeError(f"FINAL_SUBTITLE_BURN_ASS_MISSING: {value}")
    actual = "sha256:" + _sha256(burned_ass)
    expected_record = (record.get("artifact_hashes") or {}).get("ass_sha256")
    if expected_record != actual:
        raise RuntimeError(
            "FINAL_SUBTITLE_BURN_ASS_HASH_MISMATCH: "
            f"record={expected_record} actual={actual}"
        )
    return burned_ass


RECUT_PROVENANCE_SCHEMA = (
    f"{CHANNEL_PROFILE.profile_id}-speaker-recut-provenance.v1"
)


def _absent_source_media_error(source: Path) -> str:
    """Name the two absent-source modes the producer must not conflate.

    A recording that vanished after selection can never be produced: retrying
    it forever only burns ticks and, because the runner treats a recoverable
    failure as an outage, halts the rest of the batch.  An unreachable
    recording mount looks identical at the file level but does recover once the
    mount watchdog restores it, so it must stay retryable.  The parent
    directory separates them: it is readable exactly when the mount is live.
    """

    parent = source.parent
    try:
        readable_root = parent.is_dir() and next(parent.iterdir(), None) is not None
    except OSError:
        readable_root = False
    if readable_root:
        return f"SOURCE_MEDIA_MISSING: {source}"
    return f"SOURCE_RECORDING_ROOT_UNAVAILABLE: {source}"


def _valid_cached_provenance(
    path: Path, *, expected_without_output_hash: dict, output: Path
) -> bool:
    if not path.is_file() or not output.is_file():
        return False
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    expected = {
        **expected_without_output_hash,
        "output_sha256": _sha256(output),
    }
    return document == expected
