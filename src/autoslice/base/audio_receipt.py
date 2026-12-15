"""Timing receipt types and decisions shared by local checks, review and upload."""

from collections.abc import Mapping
from typing import NotRequired, TypedDict

LOCAL_WITNESS_BUNDLE_SCHEMA = "local-pcm-upstream-witness.v1"
UNAVAILABLE_STATUS = "UNAVAILABLE"
UNVERIFIED_TIMING_STATUS = "UNVERIFIED"
_DELIVERABLE = frozenset({("PASS", "PASS"), ("INSUFFICIENT", "INSUFFICIENT")})


def blocks_delivery(status: object, timing_status: object) -> bool:
    """True unless the receipt is a full PASS or an INSUFFICIENT without contradiction."""
    return (status, timing_status) not in _DELIVERABLE


class LocalWitnessUtterance(TypedDict):
    start_time: int
    end_time: int
    transcript: str
    words: list[str]


class LocalPcmWindow(TypedDict):
    label: str
    cut_start_ms: int
    cut_end_ms: int
    corr_r: float
    measured_offset_ms: float
    offset_error_ms: float


class LocalPcmVerification(TypedDict):
    status: str
    actual_media_sha256: str
    cut_media_sha256: str
    final_pcm_sha256: str
    cut_pcm_sha256: str
    intro_offset_ms: int
    cut_duration_ms: int
    final_duration_ms: int
    exact_pcm_match: bool
    min_corr_r: float
    max_abs_offset_error_ms: float
    window_drift_ms: float
    windows: list[LocalPcmWindow]
    intro_check: NotRequired[str]
    piece_checks: NotRequired[int]


class UpstreamAsrBinding(TypedDict):
    status: str
    mode: str
    upstream_provider: str
    source_name: str
    start_ms: int
    end_ms: int
    cue_count: int
    origin_cid: NotRequired[str]
    piece_count: NotRequired[int]


class LocalWitnessBundle(TypedDict, total=False):
    schema_version: str
    status: str
    error_code: str
    error_detail: str
    provider: str
    actual_media_sha256: str
    final_pcm_sha256: str
    intro_offset_ms: int
    local_pcm_verification: LocalPcmVerification
    upstream_binding: UpstreamAsrBinding
    utterances: list[LocalWitnessUtterance]


def audio_correspondence_publish_verdict(corr: object) -> tuple[str, str]:
    """Classify ``record['subtitle_audio_correspondence']`` for upload admission.

    Returns ``('OK', '')``, ``('UNVERIFIED', reason)``, or ``('BLOCK', reason)``.
    Normal local PCM + upstream ASR packages carry ``status='PASS'`` (or non-blocking
    ``'INSUFFICIENT'``) and ``auto_publish_allowed=True``, so they return ``('OK', '')``
    without probing any online ASR service.
    """

    if not isinstance(corr, Mapping) or not corr:
        return ("UNVERIFIED", "record.json 缺少声文对应回执（subtitle_audio_correspondence）")
    status = corr.get("status")
    timing_status = corr.get("timing_status")
    if status == UNAVAILABLE_STATUS and timing_status == UNVERIFIED_TIMING_STATUS:
        attempted = ", ".join(str(p) for p in (corr.get("providers_attempted") or []))
        return ("UNVERIFIED", f"成片声文对应未核验（尝试过的识别服务：{attempted}），保留复审成品，禁止自动投稿")
    if blocks_delivery(status, timing_status) or corr.get("auto_publish_allowed") is False:
        return ("BLOCK", f"成片声文时间对应阻断（status={status!r}, timing_status={timing_status!r}）：禁止上传")
    return ("OK", "")
