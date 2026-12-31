"""Closed algebraic data types, frozen I/O dataclasses, and typed JSON schemas for
the manual-lane orthogonal read-only compliance gate.

All public symbols here are re-exported by ``src.autoslice.manual_lane.compliance_gate``.
Strictly typed under ``mypy --strict`` with zero untyped ``dict/Mapping[str, Any|object]``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Literal, NotRequired, Protocol, TypedDict

# ---- 1. Literals & Closed Enums (Closed Algebraic Data Types) ----

ComplianceSchemaVersion = Literal["manual-lane-compliance.v1"]
ClipKind = Literal["talk", "collab", "watching", "song"]
SongMode = Literal["none", "dedicated_song", "in_talk_singing"]
EvaluationTier = Literal["deterministic_only", "deterministic_plus_llm"]
DanmakuSamplingMode = Literal["none", "full", "stratified_priority"]
CandidateAnchorStatus = Literal["unanchored", "exempt", "kept"]
Step8StopLiteral = Literal["", "COMPLIANCE_HIGH_RISK", "COMPLIANCE_SCAN_INCOMPLETE"]
FamiliarSourceTag = Literal[
    "channel_host_fans",
    "session_participants",
    "collab_guests",
    "streamer_registry",
    "accepted_knowledge_graph",
    "channel_compliance_extra",
]

COMPLIANCE_SCHEMA_VERSION: ComplianceSchemaVersion = "manual-lane-compliance.v1"
COMPLIANCE_LLM_SCHEMA_VERSION: Literal["manual-lane-compliance-llm.v1"] = "manual-lane-compliance-llm.v1"


class RiskCategory(str, Enum):
    """Five orthogonal compliance risk dimensions."""

    PRIVACY_LEAK = "privacy_leak"
    POLITICAL_ILLEGAL = "political_illegal"
    SEVERE_ABUSE_HARASSMENT = "severe_abuse_harassment"
    SENSITIVE_THIRD_PARTY = "sensitive_third_party"
    MISLEADING_EDIT = "misleading_edit"


class FindingSeverity(str, Enum):
    """Two-level finding severity (MEDIUM warn vs HIGH hard-block)."""

    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class ComplianceReasonCode(str, Enum):
    """Per-finding reason codes (disjoint from pipeline stop codes / Verdict.failed)."""

    COMPLIANCE_PRIVACY_LEAK = "COMPLIANCE_PRIVACY_LEAK"
    COMPLIANCE_POLITICAL_ILLEGAL = "COMPLIANCE_POLITICAL_ILLEGAL"
    COMPLIANCE_ABUSE_HARASSMENT = "COMPLIANCE_ABUSE_HARASSMENT"
    COMPLIANCE_SENSITIVE_THIRD_PARTY = "COMPLIANCE_SENSITIVE_THIRD_PARTY"
    COMPLIANCE_MISLEADING_EDIT = "COMPLIANCE_MISLEADING_EDIT"


CATEGORY_TO_CODE: dict[RiskCategory, ComplianceReasonCode] = {
    RiskCategory.PRIVACY_LEAK: ComplianceReasonCode.COMPLIANCE_PRIVACY_LEAK,
    RiskCategory.POLITICAL_ILLEGAL: ComplianceReasonCode.COMPLIANCE_POLITICAL_ILLEGAL,
    RiskCategory.SEVERE_ABUSE_HARASSMENT: ComplianceReasonCode.COMPLIANCE_ABUSE_HARASSMENT,
    RiskCategory.SENSITIVE_THIRD_PARTY: ComplianceReasonCode.COMPLIANCE_SENSITIVE_THIRD_PARTY,
    RiskCategory.MISLEADING_EDIT: ComplianceReasonCode.COMPLIANCE_MISLEADING_EDIT,
}
REDLINE_CATEGORIES: frozenset[RiskCategory] = frozenset(
    {RiskCategory.PRIVACY_LEAK, RiskCategory.POLITICAL_ILLEGAL}
)


class ComplianceDecision(str, Enum):
    """Closed four-state scan decision."""

    PASS = "PASS"
    WARN_MEDIUM = "WARN_MEDIUM"
    BLOCK_HIGH = "BLOCK_HIGH"
    INCOMPLETE_SUSPENDED = "INCOMPLETE_SUSPENDED"


class PipelineStopCode(str, Enum):
    """Step 8 / Step 10 pipeline stop codes (non-empty members registered in terminal.STOPS)."""

    NONE = ""
    COMPLIANCE_HIGH_RISK = "COMPLIANCE_HIGH_RISK"
    COMPLIANCE_SCAN_INCOMPLETE = "COMPLIANCE_SCAN_INCOMPLETE"
    UPLOAD_COMPLIANCE_BLOCKED = "UPLOAD_COMPLIANCE_BLOCKED"
    UPLOAD_COMPLIANCE_UNVERIFIED = "UPLOAD_COMPLIANCE_UNVERIFIED"


class EvidenceSourceKind(str, Enum):
    """In-clip observable evidence sources (physically excludes external mac_bcut_srt)."""

    SUBTITLE_CUE = "subtitle_cue"
    DANMAKU = "danmaku"
    TITLE = "title"
    COVER_TEXT = "cover_text"
    EXISTING_OCR = "existing_ocr"


# ---- 2. Per-Channel Config & Read-Only Scan Inputs (Zero selection_score / hook) ----


class ChannelComplianceRaw(TypedDict, total=False):
    """Optional ``compliance`` block inside ``profiles/<id>/manual_lane_channel.json``."""

    extra_familiar_names: list[str]
    public_safe_identifiers: list[str]
    channel_blocked_terms: list[str]
    channel_policy_notes: str


@dataclass(frozen=True)
class ChannelComplianceConfig:
    """Normalized immutable per-channel compliance overrides."""

    extra_familiar_names: tuple[str, ...] = ()
    public_safe_identifiers: tuple[str, ...] = ()
    channel_blocked_terms: tuple[str, ...] = ()
    channel_policy_notes: str = ""


@dataclass(frozen=True)
class SubtitleCueInput:
    """One finalized subtitle cue on the clip-relative clock."""

    cue_no: int
    start_s: float
    end_s: float
    text: str
    speaker: str | None = None
    is_read_aloud: bool = False
    read_aloud_sender: str | None = None


@dataclass(frozen=True)
class DanmakuLineInput:
    """One concurrent chat / SC line on the clip-relative clock."""

    t_s: float
    text: str
    msg_type: str | None = None
    sender: str | None = None


@dataclass(frozen=True)
class UnsubtitledSpanInput:
    """One approved unsubtitled span (e.g., sung lyrics or background voice)."""

    start_s: float
    end_s: float
    text: str
    reason: str = ""


@dataclass(frozen=True)
class SurroundingCueInput:
    """One whole-VOD rough-ASR cue strictly outside the clip interval."""

    source_start_ms: int
    source_end_ms: int
    rel_to_cut_s: float
    text: str


@dataclass(frozen=True)
class SurroundingContextWindow:
    """Pre-cut and post-cut surrounding VOD cues (context reference only)."""

    pre_cues: tuple[SurroundingCueInput, ...]
    post_cues: tuple[SurroundingCueInput, ...]
    window_pre_s: float = 60.0
    window_post_s: float = 60.0


@dataclass(frozen=True)
class ExistingVisualTextInput:
    """Already-persisted OCR and cover vision readings (no new video frame extraction)."""

    ocr_texts: tuple[str, ...] = ()
    cover_vision_texts: tuple[str, ...] = ()
    ocr_artifact_present: bool = False
    cover_artifact_present: bool = False


@dataclass(frozen=True)
class FamiliarRoster:
    """Verified channel familiar/colleague/guest names (strictly excludes KG candidates)."""

    verified_names: frozenset[str]
    sources_loaded: tuple[FamiliarSourceTag, ...]
    priority_names: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ComplianceScanInput:
    """Read-only, score-orthogonal compliance scan input."""

    cid: str
    kind: ClipKind
    duration_s: float
    start_ms: int | None
    end_ms: int | None
    bcut_source_zero_ms: int
    title_text: str
    cover_lines: tuple[str, ...]
    description_text: str
    tags: tuple[str, ...]
    subtitles: tuple[SubtitleCueInput, ...]
    danmaku: tuple[DanmakuLineInput, ...] | None
    unsubtitled_spans: tuple[UnsubtitledSpanInput, ...]
    surrounding_context: SurroundingContextWindow | None
    existing_visual: ExistingVisualTextInput
    familiar_roster: FamiliarRoster
    channel_config: ChannelComplianceConfig


# ---- 3. Evidence Anchors, Semantic Backend Protocol & Result Structures ----


@dataclass(frozen=True)
class EvidenceAnchor:
    """Verbatim quote anchored inside an in-clip observable source."""

    source_kind: EvidenceSourceKind
    cue_no: int | None
    timestamp_s: float
    quote: str


@dataclass(frozen=True)
class RawCandidateFinding:
    """Unfiltered candidate finding submitted by a deterministic or semantic detector."""

    category: RiskCategory
    severity: FindingSeverity
    start_s: float
    end_s: float
    evidence_refs: tuple[EvidenceAnchor, ...]
    reason: str
    missing_context: str | None = None
    mentioned_entities: tuple[str, ...] = ()
    is_original_song_lyric: bool = False


@dataclass(frozen=True)
class ComplianceFinding:
    """Anchored, floor-enforced, exemption-filtered formal compliance finding."""

    category: RiskCategory
    severity: FindingSeverity
    reason_code: ComplianceReasonCode
    start_s: float
    end_s: float
    source_start_ms: int | None
    source_end_ms: int | None
    evidence_refs: tuple[EvidenceAnchor, ...]
    reason: str
    missing_context: str | None = None


@dataclass(frozen=True)
class ModelCallRef:
    """Provenance pointer to the semantic backend call."""

    call_id: str
    model: str
    effort: str
    transport: str
    cached: bool


@dataclass(frozen=True)
class SemanticBackendOutcome:
    """Result returned by a semantic compliance evaluator."""

    completed: bool
    candidates: tuple[RawCandidateFinding, ...] = ()
    model_call: ModelCallRef | None = None
    failure_reason: str = ""
    suspend_cause: str | None = None


class ComplianceSemanticBackend(Protocol):
    """Algorithm-neutral semantic compliance evaluation protocol."""

    def evaluate(self, scan_input: ComplianceScanInput) -> SemanticBackendOutcome: ...


@dataclass(frozen=True)
class ObservationReceipt:
    """Honest observation completeness receipt (anti-masquerading contract)."""

    surrounding_context_available: bool
    pre_context_cues: int
    post_context_cues: int
    danmaku_available: bool
    danmaku_count: int
    existing_ocr_available: bool
    cover_vision_available: bool
    full_video_frames_scanned: Literal[False]
    familiar_sources_loaded: tuple[FamiliarSourceTag, ...]
    song_mode: SongMode
    evaluation_tier: EvaluationTier
    model_call: ModelCallRef | None = None
    danmaku_prompt_count: int = 0
    danmaku_sampling_mode: DanmakuSamplingMode = "none"


@dataclass(frozen=True)
class ReviewProjections:
    """Deterministic Markdown projections for pkg/ANOMALY.md and pkg/REVIEW.md."""

    anomaly_markdown: str
    review_markdown: str


@dataclass(frozen=True)
class ComplianceResult:
    """Persisted orthogonal compliance evaluation result."""

    schema_version: ComplianceSchemaVersion
    input_digest: str
    decision: ComplianceDecision
    findings: tuple[ComplianceFinding, ...]
    pipeline_stop_code: Step8StopLiteral
    observation_receipt: ObservationReceipt
    review_projections: ReviewProjections


# ---- 4. Strict JSON Persistence TypedDict Schemas ----


class EvidenceAnchorDict(TypedDict):
    source_kind: Literal["subtitle_cue", "danmaku", "title", "cover_text", "existing_ocr"]
    cue_no: int | None
    timestamp_s: float
    quote: str


class ComplianceFindingDict(TypedDict):
    category: Literal[
        "privacy_leak",
        "political_illegal",
        "severe_abuse_harassment",
        "sensitive_third_party",
        "misleading_edit",
    ]
    severity: Literal["MEDIUM", "HIGH"]
    reason_code: Literal[
        "COMPLIANCE_PRIVACY_LEAK",
        "COMPLIANCE_POLITICAL_ILLEGAL",
        "COMPLIANCE_ABUSE_HARASSMENT",
        "COMPLIANCE_SENSITIVE_THIRD_PARTY",
        "COMPLIANCE_MISLEADING_EDIT",
    ]
    start_s: float
    end_s: float
    source_start_ms: int | None
    source_end_ms: int | None
    evidence_refs: list[EvidenceAnchorDict]
    reason: str
    missing_context: str | None


class ModelCallRefDict(TypedDict):
    call_id: str
    model: str
    effort: str
    transport: str
    cached: bool


class ObservationReceiptDict(TypedDict):
    surrounding_context_available: bool
    pre_context_cues: int
    post_context_cues: int
    danmaku_available: bool
    danmaku_count: int
    existing_ocr_available: bool
    cover_vision_available: bool
    full_video_frames_scanned: Literal[False]
    familiar_sources_loaded: list[FamiliarSourceTag]
    song_mode: SongMode
    evaluation_tier: EvaluationTier
    model_call: ModelCallRefDict | None
    danmaku_prompt_count: NotRequired[int]
    danmaku_sampling_mode: NotRequired[DanmakuSamplingMode]


class ReviewProjectionsDict(TypedDict):
    anomaly_markdown: str
    review_markdown: str


class ComplianceResultJson(TypedDict):
    """Persisted JSON object written to ``<clip_dir>/compliance/result.json``."""

    schema_version: ComplianceSchemaVersion
    input_digest: str
    decision: Literal["PASS", "WARN_MEDIUM", "BLOCK_HIGH", "INCOMPLETE_SUSPENDED"]
    findings: list[ComplianceFindingDict]
    pipeline_stop_code: Step8StopLiteral
    observation_receipt: ObservationReceiptDict
    review_projections: ReviewProjectionsDict


class ComplianceStateSummary(TypedDict):
    """Compact summary stored under ``state.data["compliance"]``."""

    schema_version: ComplianceSchemaVersion
    input_digest: str
    decision: Literal["PASS", "WARN_MEDIUM", "BLOCK_HIGH", "INCOMPLETE_SUSPENDED"]
    finding_count: int
    high_count: int
    medium_count: int
    reason_codes: list[str]
    pipeline_stop_code: Step8StopLiteral
    result_relpath: str
    incomplete_reason: NotRequired[str]
