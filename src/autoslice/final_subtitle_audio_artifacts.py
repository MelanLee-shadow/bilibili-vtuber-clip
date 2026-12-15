"""Canonical file paths, atomic I/O and receipt compatibility for subtitle-audio evidence."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping


PROVIDER_NAME = "bcut"

_CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_PATH_KEYS = {
    "path",
    "audio_path",
    "final_srt_path",
    "actual_media_path",
    "witness_srt_path",
    "provenance_path",
    "raw_result_path",
    "correspondence_path",
}

_FROZEN_RECEIPT_COMPOSITE_POLICY = {
    "composite_enabled_when_single_coverage_insufficient": True,
    "composite_max_cues_per_side": 2,
    "composite_gap_min_ms": 0,
    "composite_gap_max_ms": 250,
    "composite_match": "exact_normalized_only",
    "composite_counts_as_one_anchor": True,
    "composite_requires_unique_text": True,
}
_FROZEN_RECEIPT_ADDED_POLICY_KEYS = frozenset(_FROZEN_RECEIPT_COMPOSITE_POLICY)


class FinalSubtitleAudioGateError(ValueError):
    """A burned talk package cannot pass the final subtitle-audio gate."""


def _regular_file(value: object, *, label: str) -> Path:
    path = Path(str(value)) if isinstance(value, (str, Path)) else Path("")
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise FinalSubtitleAudioGateError(f"{label}_UNAVAILABLE: {path}: {exc}") from exc
    if path.is_symlink() or not resolved.is_file():
        raise FinalSubtitleAudioGateError(f"{label}_NOT_REGULAR_FILE: {path}")
    return resolved


def _safe_candidate_id(candidate_id: str) -> str:
    if not isinstance(candidate_id, str) or not _CANDIDATE_ID_RE.fullmatch(candidate_id):
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_CANDIDATE_ID_INVALID: expected a simple file stem"
        )
    return candidate_id


def _artifact_paths(
    output_dir: Path, candidate_id: str, *, provider: str | None = None
) -> dict[str, Path]:
    stem = _safe_candidate_id(candidate_id)
    return _artifact_paths_for_stem(output_dir, stem, provider=provider)


def _raw_result_filename(output_dir: Path, stem: str, provider: str | None) -> str:
    bcut_name = f"{stem}.subtitle-audio-bcut.raw.json"
    generic_name = f"{stem}.subtitle-audio-raw.json"
    if provider == PROVIDER_NAME:
        return bcut_name
    if provider is not None:
        return generic_name
    correspondence = output_dir / f"{stem}.subtitle-audio-correspondence.json"
    if correspondence.is_file() and not correspondence.is_symlink():
        try:
            doc = json.loads(correspondence.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("provider"), str):
                declared = doc["provider"]
                if declared != PROVIDER_NAME and (output_dir / generic_name).is_file():
                    return generic_name
                if declared == PROVIDER_NAME and (output_dir / bcut_name).is_file():
                    return bcut_name
        except (OSError, UnicodeError, json.JSONDecodeError):
            pass
    if (output_dir / generic_name).is_file() and not (output_dir / bcut_name).is_file():
        return generic_name
    return bcut_name


def _artifact_paths_for_stem(
    output_dir: Path, stem: str, *, provider: str | None = None
) -> dict[str, Path]:
    """Build canonical evidence paths for a safe filename stem.

    Capture uses the restricted candidate id.  Delivery can rename the SRT
    basename (including to a Unicode title), so validation uses the supplied
    final SRT stem after checking that it cannot escape the package root.
    """

    if not isinstance(stem, str) or not stem or stem in {".", ".."}:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PACKAGE_STEM_INVALID")
    if Path(stem).name != stem or any(part in {"", ".", ".."} for part in Path(stem).parts):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PACKAGE_STEM_INVALID")
    return {
        "witness_srt": output_dir / f"{stem}.subtitle-audio-witness.srt",
        "provenance": output_dir / f"{stem}.subtitle-audio-provenance.json",
        "correspondence": output_dir / f"{stem}.subtitle-audio-correspondence.json",
        "raw_result": output_dir / _raw_result_filename(output_dir, stem, provider),
    }


def _intro_offset_ms(record: Mapping[str, object]) -> int:
    preview = record.get("burned_preview")
    if not isinstance(preview, Mapping):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_BURN_BINDING_MISSING")
    branding = preview.get("branding_intro")
    if branding is None:
        return 0
    if not isinstance(branding, Mapping):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_BRANDING_INTRO_INVALID")
    value = branding.get("intro_offset_ms")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_INTRO_OFFSET_INVALID: expected non-negative integer ms"
        )
    return value


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_json_atomic(path: Path, document: Mapping[str, object]) -> None:
    _write_bytes_atomic(
        path,
        (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        ),
    )


def _read_json(path: Path, *, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FinalSubtitleAudioGateError(f"{label}_JSON_INVALID: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise FinalSubtitleAudioGateError(f"{label}_JSON_NOT_OBJECT: {path}")
    return value


def _canonical_sha(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise FinalSubtitleAudioGateError(f"{label}_SHA256_MISSING")
    value = value.strip().lower()
    if value.startswith("sha256:"):
        value = value[7:]
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise FinalSubtitleAudioGateError(f"{label}_SHA256_INVALID")
    return "sha256:" + value


def _semantic(value: object) -> object:
    """Drop only relocatable path values before receipt comparison."""

    if isinstance(value, Mapping):
        return {
            str(key): _semantic(item)
            for key, item in value.items()
            if str(key) not in _PATH_KEYS and not str(key).endswith("_path")
        }
    if isinstance(value, list):
        return [_semantic(item) for item in value]
    return value


def _expected_receipt(evidence: Mapping[str, object]) -> Mapping[str, object]:
    receipt = evidence.get("receipt")
    if not isinstance(receipt, Mapping):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECEIPT_MISSING")
    return receipt


def _frozen_receipt_metadata_compatibility(
    stored_receipt: Mapping[str, object],
    current_receipt: Mapping[str, object],
) -> bool:
    """Allow one known v1 receipt-shape extension for frozen plan resumes.

    The old receipt remains the authority.  Only metadata emitted by the
    composite-anchor implementation may be projected away, and the new
    receipt must prove that every selected anchor is still a single cue whose
    index arrays agree with its legacy scalar indices.  This is deliberately
    separate from normal validation so a new capture cannot use the frozen
    compatibility path.
    """

    stored = _semantic(stored_receipt)
    current = _semantic(current_receipt)
    if not isinstance(stored, dict) or not isinstance(current, dict):
        return False

    stored_coverage = stored.get("anchor_coverage")
    stored_policy = stored.get("anchor_policy")
    stored_anchors = stored.get("anchors")
    if not isinstance(stored_coverage, dict) or "cue_ids" in stored_coverage:
        return False
    if not isinstance(stored_policy, dict):
        return False
    if _FROZEN_RECEIPT_ADDED_POLICY_KEYS.intersection(stored_policy):
        return False
    if not isinstance(stored_anchors, list):
        return False
    for anchor in stored_anchors:
        if not isinstance(anchor, dict):
            return False
        if any(key in anchor for key in ("anchor_kind", "final_cue_indices", "witness_cue_indices")):
            return False
        if not all(isinstance(anchor.get(key), str) for key in ("final_cue_index", "witness_cue_index")):
            return False
        if "+" in anchor["final_cue_index"] or "+" in anchor["witness_cue_index"]:
            return False

    current_coverage = current.get("anchor_coverage")
    current_policy = current.get("anchor_policy")
    current_anchors = current.get("anchors")
    if not isinstance(current_coverage, dict) or not isinstance(current_policy, dict):
        return False
    if not isinstance(current_anchors, list) or len(current_anchors) != len(stored_anchors):
        return False
    cue_ids = current_coverage.get("cue_ids")
    if not isinstance(cue_ids, dict) or set(cue_ids) != {"start", "middle", "end"}:
        return False
    if any(current_policy.get(key) != value for key, value in _FROZEN_RECEIPT_COMPOSITE_POLICY.items()):
        return False

    for anchor in current_anchors:
        if not isinstance(anchor, dict) or anchor.get("anchor_kind") != "single":
            return False
        final_index = anchor.get("final_cue_index")
        witness_index = anchor.get("witness_cue_index")
        if not isinstance(final_index, str) or not isinstance(witness_index, str):
            return False
        if "+" in final_index or "+" in witness_index:
            return False
        if anchor.get("final_cue_indices") != [final_index]:
            return False
        if anchor.get("witness_cue_indices") != [witness_index]:
            return False

    for bucket in ("start", "middle", "end"):
        bucket_ids = current_coverage.get(bucket)
        if not isinstance(bucket_ids, list) or not all(isinstance(item, str) for item in bucket_ids):
            return False
        expected_ids = [
            anchor["final_cue_indices"]
            for anchor in current_anchors
            if anchor.get("final_cue_index") in bucket_ids
        ]
        if cue_ids[bucket] != expected_ids:
            return False

    projected_current = dict(current)
    projected_coverage = dict(current_coverage)
    projected_coverage.pop("cue_ids", None)
    projected_current["anchor_coverage"] = projected_coverage
    projected_policy = dict(current_policy)
    for key in _FROZEN_RECEIPT_ADDED_POLICY_KEYS:
        projected_policy.pop(key, None)
    projected_current["anchor_policy"] = projected_policy
    projected_current["anchors"] = [
        {
            key: value
            for key, value in anchor.items()
            if key not in ("anchor_kind", "final_cue_indices", "witness_cue_indices")
        }
        for anchor in current_anchors
    ]
    return projected_current == stored


def _resolve_evidence_paths(
    record: Mapping[str, object],
    *,
    candidate_id: str | None,
    package_dir: Path | None,
    package_stem: str | None = None,
) -> tuple[str, dict[str, Path]]:
    evidence = record.get("subtitle_audio_correspondence")
    if not isinstance(evidence, Mapping):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECORD_BINDING_MISSING")
    stem = _safe_candidate_id(
        candidate_id or str(evidence.get("candidate_id") or record.get("candidate_id") or "")
    )
    if package_dir is not None:
        package_paths = _artifact_paths_for_stem(package_dir, package_stem or stem)
        if not all(path.is_file() and not path.is_symlink() for path in package_paths.values()):
            raise FinalSubtitleAudioGateError(
                "FINAL_SUBTITLE_AUDIO_PACKAGE_EVIDENCE_MISSING: "
                f"expected canonical evidence for {stem!r} inside {package_dir}"
            )
        return stem, package_paths
    paths = {
        key: evidence.get(f"{key}_path")
        for key in ("witness_srt", "provenance", "correspondence", "raw_result")
    }
    if not all(isinstance(value, str) and value for value in paths.values()):
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_EVIDENCE_PATHS_MISSING: package copy or original paths required"
        )
    return stem, {key: _regular_file(value, label=f"subtitle_audio_{key}") for key, value in paths.items()}
