"""Capture and validate the timing of a burned talk subtitle track.

The gate is deliberately timing-only.  It uses the verified upstream witness or an
external media transcription and delegates correspondence
classification to :mod:`subtitle_audio_correspondence`.  No provider output
is used to edit subtitle text.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TypedDict

from scripts.free_asr_client import to_srt as _bcut_to_srt
from scripts.free_asr_client import transcribe_bcut as _transcribe_bcut

from src.autoslice.anchor_timing_verdict import INSUFFICIENT_RESOLUTION, blocks_delivery, insufficiency_resolution_of
from src.autoslice.base.audio_receipt import (
    LOCAL_WITNESS_BUNDLE_SCHEMA, UNAVAILABLE_STATUS, UNVERIFIED_TIMING_STATUS, LocalWitnessBundle,
)
from src.autoslice.final_subtitle_audio_artifacts import PROVIDER_NAME as PROVIDER_NAME, FinalSubtitleAudioGateError as FinalSubtitleAudioGateError, _artifact_paths, _canonical_sha, _expected_receipt, _frozen_receipt_metadata_compatibility, _intro_offset_ms, _read_json, _regular_file, _resolve_evidence_paths, _safe_candidate_id, _semantic, _write_bytes_atomic, _write_json_atomic  # noqa: F401
from src.autoslice.producer_media import _validated_burned_artifact
from src.autoslice.subtitle_audio_correspondence import (
    ANCHOR_UNIQUENESS_POLICY,
    CorrespondenceInputError,
    anchor_uniqueness_policy_of,
    check_subtitle_audio_correspondence,
    sha256_file,
)
from src.autoslice.subtitle_audio_masked import masked_writings_of, normalized as _masked


GATE_SCHEMA_VERSION = "final-subtitle-audio-gate.v1"
PROVENANCE_SCHEMA_VERSION = "subtitle-audio-correspondence-provenance.v1"
JIANYING_PROVIDER_NAME, XASR_PROVIDER_NAME = "jianying", "local_xasr"
LOCAL_BCUT_PROVIDER_NAME = "local_pcm_upstream_bcut"
LOCAL_JIANYING_PROVIDER_NAME, LOCAL_XASR_PROVIDER_NAME = "local_pcm_upstream_jianying", "local_pcm_upstream_local_xasr"
LOCAL_PROVIDERS = frozenset({LOCAL_BCUT_PROVIDER_NAME, LOCAL_JIANYING_PROVIDER_NAME, LOCAL_XASR_PROVIDER_NAME})
ALLOWED_PROVIDERS = frozenset({PROVIDER_NAME, JIANYING_PROVIDER_NAME, XASR_PROVIDER_NAME, *LOCAL_PROVIDERS})
VERIFICATION_LOCAL_PCM_UPSTREAM = "local_pcm_and_upstream_asr"
VERIFICATION_ONLINE_FALLBACK = "online_asr_fallback"
VERIFICATION_DUAL_UNAVAILABLE = "dual_provider_unavailable"


class UnavailableAudioCorrespondence(TypedDict):
    schema_version: str
    candidate_id: str
    output_dir: str
    provider: str
    verification_mode: str
    status: str
    timing_status: str
    text_correctness_status: str
    auto_publish_allowed: bool
    reason_codes: list[str]
    actual_media_sha256: str
    final_srt_sha256: str
    intro_offset_ms: int
    providers_attempted: list[str]
    errors: list[str]


@dataclass(frozen=True)
class FinalSubtitleAudioGateAdapters:
    """Injectable seams for tests; production defaults are ffmpeg and BCUT."""

    extract_audio: Callable[[Path, Path], None]
    transcribe_bcut: Callable[[bytes], dict[str, Any]]
    to_srt: Callable[[dict[str, Any]], str]


def _default_extract_audio(media: Path, output: Path) -> None:
    # Caller input is data, never FFmpeg keyboard commands (q can exit with rc=0).
    completed = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(media),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "64k",
            str(output),
        ],
        stdin=subprocess.DEVNULL,
        check=False,
        capture_output=True,
        text=True,
        timeout=900,
    )
    if completed.returncode != 0 or not output.is_file():
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_FFMPEG_FAILED: "
            f"rc={completed.returncode}: {completed.stderr[-800:]}"
        )

    _validate_extracted_audio_media(output)


def _validate_extracted_audio_media(output: Path) -> None:
    """Require decodable mono MP3, not speech or a provider's success claim.

    This is the extraction boundary only. Positive frames do not prove complete
    source coverage or correct subtitle text; those remain independent checks.
    Silence is valid. The short AV witness validator cannot be used
    here because it deliberately requires a separate black-video stream.
    """
    try:
        audio = _regular_file(output, label="FINAL_SUBTITLE_AUDIO_EXTRACTED")
        if audio.stat().st_size == 0:
            raise ValueError("empty extraction")
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-count_frames", "-show_entries",
             "stream=codec_type,codec_name,duration,sample_rate,channels,nb_read_frames",
             "-of", "json", str(audio)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=900, check=False,
        )
        if probe.returncode != 0 or probe.stderr.strip():
            raise ValueError("decode probe failed")
        payload = json.loads(probe.stdout)
        streams = payload.get("streams") if isinstance(payload, dict) else None
        if not isinstance(streams, list) or len(streams) != 1:
            raise ValueError("extraction stream count mismatch")
        stream = streams[0]
        if not isinstance(stream, dict):
            raise ValueError("malformed extraction stream")
        duration = float(stream["duration"])
        if (stream.get("codec_type") != "audio" or stream.get("codec_name") != "mp3"
                or int(stream["sample_rate"]) != 16_000 or int(stream["channels"]) != 1
                or int(stream["nb_read_frames"]) <= 0
                or not math.isfinite(duration) or duration <= 0):
            raise ValueError("extraction has no valid decoded audio")
    except (OSError, ValueError, TypeError, KeyError, OverflowError, subprocess.TimeoutExpired) as exc:
        # Keep the existing extraction failure class; do not retain a tool's
        # arbitrary output or turn unusable bytes into a provider retry.
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_FFMPEG_FAILED: extracted audio decode validation failed"
        ) from exc


_DEFAULT_ADAPTERS = FinalSubtitleAudioGateAdapters(
    extract_audio=_default_extract_audio,
    transcribe_bcut=_transcribe_bcut,
    to_srt=_bcut_to_srt,
)


def _sha256(path: Path) -> str:
    return sha256_file(path)


def _validate_artifacts(
    record: Mapping[str, object],
    *,
    actual_media: Path,
    final_srt: Path,
    package_dir: Path | None = None,
    candidate_id: str | None = None,
    package_stem: str | None = None,
    require_pass: bool,
    allow_frozen_receipt_metadata_compatibility: bool = False,
) -> dict[str, Any]:
    expected_intro = _intro_offset_ms(record)
    stem, paths = _resolve_evidence_paths(
        record,
        candidate_id=candidate_id,
        package_dir=package_dir,
        package_stem=(package_stem or final_srt.stem) if package_dir is not None else None,
    )
    media_sha256 = _sha256(actual_media)
    final_sha256 = _sha256(final_srt)
    evidence = record["subtitle_audio_correspondence"]
    assert isinstance(evidence, Mapping)
    envelope = _read_json(paths["correspondence"], label="subtitle_audio_correspondence")
    if envelope.get("schema_version") != GATE_SCHEMA_VERSION:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_CORRESPONDENCE_SCHEMA_UNSUPPORTED")
    if envelope.get("candidate_id") != stem:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_CANDIDATE_ID_DRIFT")
    envelope_provider = envelope.get("provider")
    if not isinstance(envelope_provider, str) or envelope_provider not in ALLOWED_PROVIDERS:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PROVIDER_INVALID")
    if _canonical_sha(envelope.get("actual_media_sha256"), label="actual_media") != media_sha256:
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_MEDIA_HASH_DRIFT: "
            f"bound={envelope.get('actual_media_sha256')} observed={media_sha256}"
        )
    if _canonical_sha(envelope.get("final_srt_sha256"), label="final_srt") != final_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_FINAL_SRT_HASH_DRIFT")
    if _canonical_sha(envelope.get("witness_srt_sha256"), label="witness_srt") != _sha256(paths["witness_srt"]):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_WITNESS_HASH_DRIFT")
    if envelope.get("intro_offset_ms") != expected_intro:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_ENVELOPE_INTRO_OFFSET_DRIFT")

    for key, observed, label in (
        ("actual_media_sha256", media_sha256, "record_media"),
        ("final_srt_sha256", final_sha256, "record_final_srt"),
    ):
        declared = evidence.get(key)
        if declared is not None and _canonical_sha(declared, label=label) != observed:
            raise FinalSubtitleAudioGateError(
                f"FINAL_SUBTITLE_AUDIO_RECORD_{key.upper()}_DRIFT"
            )

    provenance = _read_json(paths["provenance"], label="subtitle_audio_provenance")
    if provenance.get("schema_version") != PROVENANCE_SCHEMA_VERSION:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PROVENANCE_SCHEMA_UNSUPPORTED")
    if _canonical_sha(provenance.get("actual_media_sha256"), label="provenance_media") != media_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PROVENANCE_MEDIA_HASH_DRIFT")
    if provenance.get("provider") != envelope_provider:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PROVENANCE_PROVIDER_INVALID")
    if envelope_provider in LOCAL_PROVIDERS:
        local_pcm = provenance.get("local_pcm_verification")
        upstream = provenance.get("upstream_binding")
        if (
            not isinstance(local_pcm, Mapping)
            or local_pcm.get("status") != "PASS"
            or _canonical_sha(local_pcm.get("actual_media_sha256"), label="local_pcm_media") != media_sha256
            or local_pcm.get("intro_offset_ms") != expected_intro
        ):
            raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_LOCAL_PCM_BINDING_INVALID")
        if not isinstance(upstream, Mapping) or upstream.get("status") != "BOUND":
            raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_UPSTREAM_BINDING_INVALID")
    envelope_audio_sha256 = _canonical_sha(envelope.get("audio_sha256"), label="audio")
    provenance_audio_sha256 = _canonical_sha(provenance.get("audio_sha256"), label="provenance_audio")
    if envelope_audio_sha256 != provenance_audio_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_AUDIO_HASH_BINDING_DRIFT")
    timebase = provenance.get("timebase")
    expected_timebase = {
        "unit": "ms",
        "final_srt": "delivery_local_ms",
        "witness_srt": "actual_media_local_ms",
        "intro_offset_application": "add_once_to_final_srt",
    }
    if not isinstance(timebase, Mapping):
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_INTRO_OFFSET_DRIFT: "
            f"expected={expected_intro} provenance={timebase!r}"
        )
    for key, expected in expected_timebase.items():
        if timebase.get(key) != expected:
            raise FinalSubtitleAudioGateError(
                f"FINAL_SUBTITLE_AUDIO_PROVENANCE_TIMEBASE_INVALID: {key}"
            )
    if timebase.get("declared_intro_offset_ms") != expected_intro:
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_INTRO_OFFSET_DRIFT: "
            f"expected={expected_intro} provenance={timebase!r}"
        )

    witness_sha256 = _sha256(paths["witness_srt"])
    if _canonical_sha(provenance.get("witness_srt_sha256"), label="provenance_witness") != witness_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PROVENANCE_WITNESS_HASH_DRIFT")
    raw_sha256 = _sha256(paths["raw_result"])
    if _canonical_sha(envelope.get("raw_result_sha256"), label="raw_result") != raw_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RAW_RESULT_HASH_DRIFT")
    try:
        raw_result = _read_json(paths["raw_result"], label="subtitle_audio_bcut_raw")
        derived_witness = _bcut_to_srt(raw_result).encode("utf-8")
    except FinalSubtitleAudioGateError:
        raise
    except Exception as exc:
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_RAW_RESULT_TO_SRT_FAILED: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    try:
        witness_bytes = paths["witness_srt"].read_bytes()
    except OSError as exc:
        raise FinalSubtitleAudioGateError(
            f"FINAL_SUBTITLE_AUDIO_WITNESS_READ_FAILED: {exc}"
        ) from exc
    if derived_witness != witness_bytes:
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_WITNESS_DERIVATION_DRIFT: "
            "canonical BCUT raw result does not reproduce witness SRT"
        )

    evidence_witness = evidence.get("witness_srt_sha256")
    if evidence_witness is not None and _canonical_sha(
        evidence_witness, label="record_witness"
    ) != witness_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECORD_WITNESS_HASH_DRIFT")
    evidence_raw = evidence.get("raw_result_sha256")
    if evidence_raw is not None and _canonical_sha(
        evidence_raw, label="record_raw_result"
    ) != raw_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECORD_RAW_RESULT_HASH_DRIFT")
    evidence_audio = evidence.get("audio_sha256")
    if evidence_audio is not None and _canonical_sha(
        evidence_audio, label="record_audio"
    ) != envelope_audio_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECORD_AUDIO_HASH_DRIFT")

    # New captures assess wording (ASSESSED + nominations); frozen historical receipts declare UNASSESSED and
    # are re-derived in their original shape (deterministic, so the declaration cannot hide a count).  The
    # anchor-uniqueness and insufficient-anchors rules are the ones the stored receipt declares; unknown is refused.
    stored_declared = _expected_receipt(envelope).get("text_correctness_status")
    try:
        receipt = check_subtitle_audio_correspondence(
            final_srt,
            actual_media,
            paths["witness_srt"],
            paths["provenance"],
            intro_offset_ms=expected_intro,
            assess_text=stored_declared == "ASSESSED",
            anchor_uniqueness=anchor_uniqueness_policy_of(_expected_receipt(envelope)),
            masked_writings=masked_writings_of(_expected_receipt(envelope)),
            insufficiency_resolution=insufficiency_resolution_of(_expected_receipt(envelope)),
        )
    except CorrespondenceInputError as exc:
        raise FinalSubtitleAudioGateError(
            f"FINAL_SUBTITLE_AUDIO_CORRESPONDENCE_INPUT_INVALID: {exc}"
        ) from exc
    stored_receipt = _expected_receipt(envelope)
    if allow_frozen_receipt_metadata_compatibility:
        record_receipt = _expected_receipt(evidence)
        declared_receipt_sha = evidence.get("receipt_sha256")
        expected_receipt_sha = "sha256:" + hashlib.sha256(
            (json.dumps(record_receipt, ensure_ascii=False, sort_keys=True) + "\n").encode(
                "utf-8"
            )
        ).hexdigest()
        if declared_receipt_sha != expected_receipt_sha:
            raise FinalSubtitleAudioGateError(
                "FINAL_SUBTITLE_AUDIO_RECORD_RECEIPT_HASH_DRIFT"
            )
        if _semantic(record_receipt) != _semantic(stored_receipt):
            raise FinalSubtitleAudioGateError(
                "FINAL_SUBTITLE_AUDIO_RECORD_RECEIPT_DRIFT"
            )
    receipt_matches = _semantic(stored_receipt) == _semantic(receipt)
    if not receipt_matches and allow_frozen_receipt_metadata_compatibility:
        receipt_matches = _frozen_receipt_metadata_compatibility(
            stored_receipt,
            receipt,
        )
    if not receipt_matches:
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_RECEIPT_DRIFT: deterministic receipt changed"
        )
    for key in ("status", "timing_status", "text_correctness_status"):
        declared = evidence.get(key)
        if declared is not None and declared != receipt.get(key):
            raise FinalSubtitleAudioGateError(
                f"FINAL_SUBTITLE_AUDIO_RECORD_{key.upper()}_DRIFT"
            )
    if evidence.get("candidate_id") not in (None, stem):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECORD_CANDIDATE_ID_DRIFT")
    if evidence.get("actual_media_sha256") not in (None, media_sha256):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECORD_MEDIA_HASH_DRIFT")
    if evidence.get("intro_offset_ms") not in (None, expected_intro):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_RECORD_INTRO_OFFSET_DRIFT")
    if require_pass and blocks_delivery(receipt.get("status"), receipt.get("timing_status")):
        raise FinalSubtitleAudioGateError(
            "FINAL_SUBTITLE_AUDIO_TIMING_BLOCK: "
            + ",".join(str(code) for code in receipt.get("reason_codes") or ["unknown"])
        )
    return receipt


def _record_evidence(
    *,
    record: dict[str, Any],
    candidate_id: str,
    output_dir: Path,
    paths: Mapping[str, Path],
    media_sha256: str,
    final_sha256: str,
    audio_sha256: str,
    raw_sha256: str,
    receipt: Mapping[str, object],
    cache_reused: bool,
    provider: str = PROVIDER_NAME,
    provider_route: str = "scripts.free_asr_client.transcribe_bcut",
    verification_mode: str | None = None,
    auto_publish_allowed: bool = True,
) -> dict[str, Any]:
    witness_sha256 = _sha256(paths["witness_srt"])
    provenance_sha256 = _sha256(paths["provenance"])
    correspondence_sha256 = _sha256(paths["correspondence"])
    evidence = {
        "schema_version": GATE_SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "output_dir": str(output_dir),
        "provider": provider,
        "provider_route": provider_route,
        **({"verification_mode": verification_mode} if verification_mode else {}),
        "auto_publish_allowed": auto_publish_allowed,
        "status": receipt.get("status"),
        "timing_status": receipt.get("timing_status"),
        "text_correctness_status": receipt.get("text_correctness_status"),
        "reason_codes": list(receipt.get("reason_codes") or []),
        "actual_media_sha256": media_sha256,
        "final_srt_sha256": final_sha256,
        "witness_srt_sha256": witness_sha256,
        "audio_sha256": audio_sha256,
        "raw_result_sha256": raw_sha256,
        "intro_offset_ms": receipt.get("timebase", {}).get("intro_offset_ms") if isinstance(receipt.get("timebase"), Mapping) else None,
        "cache_reused": cache_reused,
        "witness_srt_path": str(paths["witness_srt"]),
        "provenance_path": str(paths["provenance"]),
        "correspondence_path": str(paths["correspondence"]),
        "raw_result_path": str(paths["raw_result"]),
        "receipt": dict(receipt),
        "receipt_sha256": "sha256:" + hashlib.sha256(
            (json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        ).hexdigest(),
    }
    record["subtitle_audio_correspondence"] = evidence
    hashes = record.setdefault("artifact_hashes", {})
    if isinstance(hashes, dict):
        hashes.update(
            {
                "subtitle_audio_witness_srt_sha256": witness_sha256,
                "subtitle_audio_provenance_sha256": provenance_sha256,
                "subtitle_audio_correspondence_sha256": correspondence_sha256,
                "subtitle_audio_bcut_raw_sha256": raw_sha256,
                "subtitle_audio_extracted_audio_sha256": audio_sha256,
            }
        )
    return record


def _load_cache(
    record: dict[str, Any],
    *,
    candidate_id: str,
    final_srt: Path,
    actual_media: Path,
    output_dir: Path,
    expected_intro: int,
    masked_writings: Sequence[str] = (),
    allowed_providers: frozenset[str] = frozenset({PROVIDER_NAME}),
) -> dict[str, Any] | None:
    paths = _artifact_paths(output_dir, candidate_id)
    if not all(path.is_file() and not path.is_symlink() for path in paths.values()):
        return None
    try:
        envelope = _read_json(paths["correspondence"], label="cached subtitle_audio_correspondence")
        cached_provider = envelope.get("provider")
        if (
            envelope.get("candidate_id") != candidate_id
            or not isinstance(cached_provider, str)
            or cached_provider not in allowed_providers
        ):
            return None
        if _canonical_sha(envelope.get("actual_media_sha256"), label="cached_media") != _sha256(actual_media):
            return None
        if _canonical_sha(envelope.get("final_srt_sha256"), label="cached_final_srt") != _sha256(final_srt):
            return None
        if envelope.get("intro_offset_ms") != expected_intro:
            return None
        _canonical_sha(envelope.get("audio_sha256"), label="cached_audio")
        cached_record = dict(record)
        cached_record["subtitle_audio_correspondence"] = {
            "schema_version": GATE_SCHEMA_VERSION,
            "candidate_id": candidate_id,
            "output_dir": str(output_dir),
            "actual_media_sha256": envelope.get("actual_media_sha256"),
            "final_srt_sha256": envelope.get("final_srt_sha256"),
            "intro_offset_ms": envelope.get("intro_offset_ms"),
            "receipt": envelope.get("receipt"),
        }
        receipt = _validate_artifacts(cached_record, actual_media=actual_media, final_srt=final_srt, package_dir=output_dir,
                                      candidate_id=candidate_id, package_stem=candidate_id, require_pass=False)
        if (anchor_uniqueness_policy_of(receipt) != ANCHOR_UNIQUENESS_POLICY
                or insufficiency_resolution_of(receipt) != INSUFFICIENT_RESOLUTION or masked_writings_of(receipt) != _masked(masked_writings)):
            # The cached observation was validated under the rules its receipt declares; a capture emits the
            # current rules, so only the receipt is recomputed from that observation (no provider call).
            previous_receipt_sha256 = "sha256:" + hashlib.sha256(
                (json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
            ).hexdigest()
            upgraded = check_subtitle_audio_correspondence(
                final_srt,
                actual_media,
                paths["witness_srt"],
                paths["provenance"],
                intro_offset_ms=expected_intro,
                assess_text=True,
                masked_writings=masked_writings,
            )
            envelope = dict(envelope)
            envelope["receipt"] = upgraded
            envelope["receipt_policy_upgrade"] = {
                "from_anchor_uniqueness": anchor_uniqueness_policy_of(receipt),
                "to_anchor_uniqueness": ANCHOR_UNIQUENESS_POLICY,
                "previous_receipt_sha256": previous_receipt_sha256,
                "previous_status": receipt.get("status"), **({"to_masked_writings": list(_masked(masked_writings))} if masked_writings else {}),
                "provider_calls": 0,
            }
            _write_json_atomic(paths["correspondence"], envelope)
            cached_record["subtitle_audio_correspondence"]["receipt"] = upgraded
            receipt = _validate_artifacts(cached_record, actual_media=actual_media, final_srt=final_srt,
                                          package_dir=output_dir, candidate_id=candidate_id, package_stem=candidate_id,
                                          require_pass=False)
    except (FinalSubtitleAudioGateError, CorrespondenceInputError, OSError, ValueError):
        return None
    return {"paths": paths, "envelope": envelope, "receipt": receipt}


def capture_final_subtitle_audio_check(
    record: dict[str, Any],
    final_srt: str | Path,
    output_dir: str | Path,
    candidate_id: str,
    *,
    adapters: FinalSubtitleAudioGateAdapters | None = None,
    masked_writings: Sequence[str] = (),     # the channel's Latin-letter names (subtitle_audio_masked)
    provider: str = PROVIDER_NAME,
    provider_route: str = "scripts.free_asr_client.transcribe_bcut",
    verification_mode: str | None = None,
    cache_providers: frozenset[str] | None = None,
    preextracted_audio: bytes | None = None,
) -> dict[str, Any]:
    """Capture or safely resume the exact burned-media timing witness.

    The returned object is the same record mapping with a bound
    ``subtitle_audio_correspondence`` entry.  A timing ``BLOCK`` is retained
    in that entry so the producer can persist evidence before refusing stage;
    media/provider failures raise :class:`FinalSubtitleAudioGateError`.
    """

    if provider not in ALLOWED_PROVIDERS:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PROVIDER_INVALID")
    candidate_id = _safe_candidate_id(candidate_id)
    final_path = _regular_file(final_srt, label="FINAL_SUBTITLE_AUDIO_FINAL_SRT")
    try:
        burned = _validated_burned_artifact(record)
    except Exception as exc:  # the producer media helper supplies the detail
        raise FinalSubtitleAudioGateError(
            f"FINAL_SUBTITLE_AUDIO_BURN_BINDING_INVALID: {exc}"
        ) from exc
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    if output.is_symlink() or not output.is_dir():
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_OUTPUT_DIR_INVALID")
    expected_intro = _intro_offset_ms(record)
    cached = _load_cache(
        record,
        candidate_id=candidate_id,
        final_srt=final_path,
        actual_media=burned,
        output_dir=output,
        expected_intro=expected_intro,
        masked_writings=masked_writings,
        allowed_providers=cache_providers or frozenset({provider}),
    )
    if cached is not None:
        cached_env = cached["envelope"]
        return _record_evidence(
            record=record,
            candidate_id=candidate_id,
            output_dir=output,
            paths=cached["paths"],
            media_sha256=_sha256(burned),
            final_sha256=_sha256(final_path),
            audio_sha256=str(cached_env.get("audio_sha256")),
            raw_sha256=_sha256(cached["paths"]["raw_result"]),
            receipt=cached["receipt"],
            cache_reused=True,
            provider=str(cached_env.get("provider") or provider),
            provider_route=str(cached_env.get("provider_route") or provider_route),
            verification_mode=str(cached_env.get("verification_mode")) if cached_env.get("verification_mode") else verification_mode,
        )

    selected = adapters or _DEFAULT_ADAPTERS
    paths = _artifact_paths(output, candidate_id, provider=provider)
    media_sha256 = _sha256(burned)
    final_sha256 = _sha256(final_path)
    if preextracted_audio is not None:
        audio_bytes = preextracted_audio
    else:
        with tempfile.TemporaryDirectory(prefix=f".{candidate_id}.subtitle-audio-", dir=output) as temp_name:
            audio_path = Path(temp_name) / "input.mp3"
            try:
                selected.extract_audio(burned, audio_path)
                audio_path = _regular_file(audio_path, label="FINAL_SUBTITLE_AUDIO_EXTRACTED_AUDIO")
                audio_bytes = audio_path.read_bytes()
            except FinalSubtitleAudioGateError:
                raise
            except (OSError, RuntimeError) as exc:
                raise FinalSubtitleAudioGateError(
                    f"FINAL_SUBTITLE_AUDIO_EXTRACTION_FAILED: {exc}"
                ) from exc
    audio_sha256 = "sha256:" + hashlib.sha256(audio_bytes).hexdigest()
    try:
        raw_result = selected.transcribe_bcut(audio_bytes)
    except Exception as exc:  # provider errors must fail the producer gate
        raise FinalSubtitleAudioGateError(
            f"FINAL_SUBTITLE_AUDIO_BCUT_FAILED: {type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(raw_result, dict):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_BCUT_RESULT_INVALID")
    try:
        witness_text = selected.to_srt(raw_result)
    except Exception as exc:
        raise FinalSubtitleAudioGateError(
            f"FINAL_SUBTITLE_AUDIO_BCUT_TO_SRT_FAILED: {type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(witness_text, str):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_WITNESS_SRT_INVALID")
    raw_bytes = (json.dumps(raw_result, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    raw_sha256 = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    witness_bytes = witness_text.encode("utf-8")
    witness_sha256 = "sha256:" + hashlib.sha256(witness_bytes).hexdigest()
    other_raw = output / (
        f"{candidate_id}.subtitle-audio-bcut.raw.json"
        if provider != PROVIDER_NAME
        else f"{candidate_id}.subtitle-audio-raw.json"
    )
    other_raw.unlink(missing_ok=True)
    provenance = {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "actual_media_sha256": media_sha256,
        "witness_srt_sha256": witness_sha256,
        "audio_sha256": audio_sha256,
        "audio_format": "mp3",
        "provider": provider,
        "provider_route": provider_route,
        **({"verification_mode": verification_mode} if verification_mode else {}),
        "timebase": {
            "unit": "ms",
            "final_srt": "delivery_local_ms",
            "witness_srt": "actual_media_local_ms",
            "intro_offset_application": "add_once_to_final_srt",
            "declared_intro_offset_ms": expected_intro,
        },
    }
    _write_bytes_atomic(paths["raw_result"], raw_bytes)
    _write_bytes_atomic(paths["witness_srt"], witness_bytes)
    _write_json_atomic(paths["provenance"], provenance)
    try:
        receipt = check_subtitle_audio_correspondence(
            final_path,
            burned,
            paths["witness_srt"],
            paths["provenance"],
            intro_offset_ms=expected_intro,
            assess_text=True,
            masked_writings=masked_writings,
        )
    except CorrespondenceInputError as exc:
        receipt = {
            "schema_version": "final-subtitle-audio-correspondence-error.v1",
            "status": "BLOCK",
            "timing_status": "BLOCK",
            "text_correctness_status": "UNASSESSED",
            "reason_codes": [exc.reason_code],
            "error": exc.detail,
        }
    envelope = {
        "schema_version": GATE_SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "provider": provider,
        "provider_route": provider_route,
        **({"verification_mode": verification_mode} if verification_mode else {}),
        "actual_media_sha256": media_sha256,
        "final_srt_sha256": final_sha256,
        "witness_srt_sha256": witness_sha256,
        "audio_sha256": audio_sha256,
        "raw_result_sha256": raw_sha256,
        "intro_offset_ms": expected_intro,
        "receipt": receipt,
    }
    _write_json_atomic(paths["correspondence"], envelope)
    _record_evidence(
        record=record,
        candidate_id=candidate_id,
        output_dir=output,
        paths=paths,
        media_sha256=media_sha256,
        final_sha256=final_sha256,
        audio_sha256=audio_sha256,
        raw_sha256=raw_sha256,
        receipt=receipt,
        cache_reused=False,
        provider=provider,
        provider_route=provider_route,
        verification_mode=verification_mode,
    )
    return record


def capture_local_subtitle_audio_check(
    record: dict[str, Any],
    final_srt: str | Path,
    output_dir: str | Path,
    candidate_id: str,
    *,
    bundle: LocalWitnessBundle,
    masked_writings: Sequence[str] = (),
) -> dict[str, Any]:
    """Capture a deterministic local PCM + bound upstream ASR witness with zero network calls."""

    if bundle.get("schema_version") != LOCAL_WITNESS_BUNDLE_SCHEMA:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_LOCAL_BUNDLE_SCHEMA_INVALID")
    if bundle.get("status") != "PASS":
        code = str(bundle.get("error_code") or "LOCAL_PCM_VERIFICATION_REJECTED")
        detail = str(bundle.get("error_detail") or "local audio verification failed")
        raise FinalSubtitleAudioGateError(f"FINAL_SUBTITLE_AUDIO_LOCAL_REJECTED: {code}: {detail}")
    provider = str(bundle.get("provider") or "")
    if provider not in LOCAL_PROVIDERS:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_PROVIDER_INVALID")
    candidate_id = _safe_candidate_id(candidate_id)
    final_path = _regular_file(final_srt, label="FINAL_SUBTITLE_AUDIO_FINAL_SRT")
    try:
        burned = _validated_burned_artifact(record)
    except Exception as exc:
        raise FinalSubtitleAudioGateError(f"FINAL_SUBTITLE_AUDIO_BURN_BINDING_INVALID: {exc}") from exc
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    if output.is_symlink() or not output.is_dir():
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_OUTPUT_DIR_INVALID")
    expected_intro = _intro_offset_ms(record)
    media_sha256 = _sha256(burned)
    final_sha256 = _sha256(final_path)
    if _canonical_sha(bundle.get("actual_media_sha256"), label="bundle_media") != media_sha256:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_MEDIA_HASH_DRIFT")
    if bundle.get("intro_offset_ms") != expected_intro:
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_INTRO_OFFSET_DRIFT")
    local_pcm = bundle.get("local_pcm_verification")
    upstream = bundle.get("upstream_binding")
    utterances = bundle.get("utterances")
    if not isinstance(local_pcm, Mapping) or local_pcm.get("status") != "PASS":
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_LOCAL_PCM_BINDING_INVALID")
    if not isinstance(upstream, Mapping) or upstream.get("status") != "BOUND":
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_UPSTREAM_BINDING_INVALID")
    if not isinstance(utterances, list):
        raise FinalSubtitleAudioGateError("FINAL_SUBTITLE_AUDIO_LOCAL_UTTERANCES_INVALID")
    audio_sha256 = _canonical_sha(bundle.get("final_pcm_sha256"), label="final_pcm")
    raw_doc = {"utterances": utterances}
    witness_text = _bcut_to_srt(raw_doc)
    raw_bytes = (json.dumps(raw_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    raw_sha256 = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    witness_bytes = witness_text.encode("utf-8")
    witness_sha256 = "sha256:" + hashlib.sha256(witness_bytes).hexdigest()
    paths = _artifact_paths(output, candidate_id, provider=provider)
    other_raw = output / (
        f"{candidate_id}.subtitle-audio-bcut.raw.json"
        if provider != PROVIDER_NAME
        else f"{candidate_id}.subtitle-audio-raw.json"
    )
    other_raw.unlink(missing_ok=True)
    route = "autoslice.manual_lane.fmr_witness_reuse.build_local_witness"
    provenance = {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "actual_media_sha256": media_sha256,
        "witness_srt_sha256": witness_sha256,
        "audio_sha256": audio_sha256,
        "audio_format": "pcm_s16le_16k_mono",
        "provider": provider,
        "provider_route": route,
        "verification_mode": VERIFICATION_LOCAL_PCM_UPSTREAM,
        "local_pcm_verification": dict(local_pcm),
        "upstream_binding": dict(upstream),
        "timebase": {
            "unit": "ms",
            "final_srt": "delivery_local_ms",
            "witness_srt": "actual_media_local_ms",
            "intro_offset_application": "add_once_to_final_srt",
            "declared_intro_offset_ms": expected_intro,
        },
    }
    _write_bytes_atomic(paths["raw_result"], raw_bytes)
    _write_bytes_atomic(paths["witness_srt"], witness_bytes)
    _write_json_atomic(paths["provenance"], provenance)
    try:
        receipt = check_subtitle_audio_correspondence(
            final_path,
            burned,
            paths["witness_srt"],
            paths["provenance"],
            intro_offset_ms=expected_intro,
            assess_text=True,
            masked_writings=masked_writings,
        )
    except CorrespondenceInputError as exc:
        receipt = {
            "schema_version": "final-subtitle-audio-correspondence-error.v1",
            "status": "BLOCK",
            "timing_status": "BLOCK",
            "text_correctness_status": "UNASSESSED",
            "reason_codes": [exc.reason_code],
            "error": exc.detail,
        }
    envelope = {
        "schema_version": GATE_SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "provider": provider,
        "provider_route": route,
        "verification_mode": VERIFICATION_LOCAL_PCM_UPSTREAM,
        "actual_media_sha256": media_sha256,
        "final_srt_sha256": final_sha256,
        "witness_srt_sha256": witness_sha256,
        "audio_sha256": audio_sha256,
        "raw_result_sha256": raw_sha256,
        "intro_offset_ms": expected_intro,
        "receipt": receipt,
    }
    _write_json_atomic(paths["correspondence"], envelope)
    _record_evidence(
        record=record,
        candidate_id=candidate_id,
        output_dir=output,
        paths=paths,
        media_sha256=media_sha256,
        final_sha256=final_sha256,
        audio_sha256=audio_sha256,
        raw_sha256=raw_sha256,
        receipt=receipt,
        cache_reused=False,
        provider=provider,
        provider_route=route,
        verification_mode=VERIFICATION_LOCAL_PCM_UPSTREAM,
        auto_publish_allowed=True,
    )
    return record


def build_unavailable_audio_correspondence(
    *,
    candidate_id: str,
    output_dir: Path,
    actual_media: Path,
    final_srt: Path,
    intro_offset_ms: int,
    providers_attempted: Sequence[str],
    errors: Sequence[str],
) -> UnavailableAudioCorrespondence:
    """Explicit unverified correspondence record when both online fallback recognisers are unavailable."""

    return {
        "schema_version": GATE_SCHEMA_VERSION,
        "candidate_id": _safe_candidate_id(candidate_id),
        "output_dir": str(output_dir),
        "provider": "none",
        "verification_mode": (VERIFICATION_DUAL_UNAVAILABLE if len(set(providers_attempted)) >= 2
                              else "provider_unavailable"),
        "status": UNAVAILABLE_STATUS,
        "timing_status": UNVERIFIED_TIMING_STATUS,
        "text_correctness_status": "UNASSESSED",
        "auto_publish_allowed": False,
        "reason_codes": ["FMR_A4_AUDIO_WITNESS_UNAVAILABLE"],
        "actual_media_sha256": _sha256(actual_media),
        "final_srt_sha256": _sha256(final_srt),
        "intro_offset_ms": intro_offset_ms,
        "providers_attempted": list(providers_attempted),
        "errors": [str(err)[:240] for err in errors],
    }


def validate_final_subtitle_audio_check(
    record: Mapping[str, object],
    final_srt: str | Path,
    actual_media: str | Path,
    package_root: str | Path | None = None,
    *,
    candidate_id: str | None = None,
    allow_frozen_receipt_metadata_compatibility: bool = False,
) -> dict[str, Any]:
    """Re-run only deterministic validation; never calls BCUT or ffmpeg."""

    media_path = _regular_file(actual_media, label="FINAL_SUBTITLE_AUDIO_ACTUAL_MEDIA")
    final_path = _regular_file(final_srt, label="FINAL_SUBTITLE_AUDIO_FINAL_SRT")
    explicit_package = package_root is not None
    package = Path(package_root) if explicit_package else None
    package_stem: str | None = (
        str(candidate_id) if explicit_package and candidate_id else final_path.stem
    ) if explicit_package else None
    if package is None:
        evidence = record.get("subtitle_audio_correspondence")
        if isinstance(evidence, Mapping):
            raw_output = evidence.get("output_dir")
            if isinstance(raw_output, str) and raw_output:
                package = Path(raw_output)
                package_stem = str(evidence.get("candidate_id") or "") or None
    return _validate_artifacts(
        record,
        actual_media=media_path,
        final_srt=final_path,
        package_dir=package,
        candidate_id=candidate_id,
        package_stem=package_stem,
        require_pass=True,
        allow_frozen_receipt_metadata_compatibility=(
            allow_frozen_receipt_metadata_compatibility
        ),
    )
