from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgyChunkAttestation:
    chunk_index: int
    media_start_ms: int
    media_end_ms: int
    media_sha256: str
    draft_srt_sha256: str
    refined_srt_sha256: str
    executed_provider: str
    timing_validated: bool
    audio_input_attested: bool


class AgyRunnerError(RuntimeError):
    """Agy runner failure with a machine-distinguishable reason code.

    ``AGY_EMPTY_OUTPUT`` (rc=0 but no output written — the documented
    antigravity print-mode failure) must not be conflated with ``AGY_TIMEOUT``
    or ``AGY_FAILED_RC``: they need different fixes and the review evidence
    has to say which one actually happened.
    """

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        retry_after_seconds: int | None = None,
    ):
        super().__init__(message)
        self.reason_code = reason_code
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class SourceContextExecutionResult:
    decision: str
    reason_codes: tuple[str, ...]
    context_media_path: str | None
    context_draft_srt_path: str | None
    context_refined_srt_path: str | None
    jingting_manifest_path: str | None
    review_required_path: str
    source_cues_path: str | None
    jingting_done: bool = False
