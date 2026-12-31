"""Pure deterministic contract-checked evaluation kernel for the manual-lane compliance gate.

Zero disk I/O, zero network calls, zero streamer/clip hardcoding. Every public
function carries non-vacuous ``@icontract`` specifications and is protected by
``config/contract_gate.v1.json`` and ``specs/ComplianceGateSpec.hs``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Sequence
from typing import Literal, TypedDict

try:
    from .compliance_codec import (
        ANOMALY_COMPLIANCE_HEADING as ANOMALY_COMPLIANCE_HEADING,
        DISSENT_HEADING_PREFIX as DISSENT_HEADING_PREFIX,
        DISSENT_OWNER_HEADING as DISSENT_OWNER_HEADING,
        DISSENT_REVIEWER_HEADING as DISSENT_REVIEWER_HEADING,
        REVIEW_COMPLIANCE_HEADING as REVIEW_COMPLIANCE_HEADING,
        build_state_summary as build_state_summary,
        decide_upload_compliance_algebra as decide_upload_compliance_algebra,
        deserialize_compliance_result as deserialize_compliance_result,
        inject_review_compliance_section as inject_review_compliance_section,
        render_review_projections as render_review_projections,
        serialize_compliance_result as serialize_compliance_result,
    )
    from .compliance_detectors import (
        ADJACENT_PII_WINDOW_GAP_S as ADJACENT_PII_WINDOW_GAP_S,
        CLOCK_EPSILON_S as CLOCK_EPSILON_S,
        PROMPT_DANMAKU_BUDGET as PROMPT_DANMAKU_BUDGET,
        PROMPT_FAMILIAR_BUDGET as PROMPT_FAMILIAR_BUDGET,
        parse_blocked_term_spec as parse_blocked_term_spec,
        scan_deterministic_candidates as scan_deterministic_candidates,
        scan_published_retitle_redlines as scan_published_retitle_redlines,
        select_prompt_danmaku as select_prompt_danmaku,
        select_prompt_familiar_names as select_prompt_familiar_names,
    )
    from .compliance_types import (
        CATEGORY_TO_CODE,
        COMPLIANCE_SCHEMA_VERSION,
        REDLINE_CATEGORIES,
        CandidateAnchorStatus,
        ChannelComplianceConfig,
        ChannelComplianceRaw,
        ComplianceDecision,
        ComplianceFinding,
        ComplianceReasonCode,
        ComplianceResult,
        ComplianceScanInput,
        ComplianceSemanticBackend,
        DanmakuSamplingMode,
        EvidenceAnchor,
        EvidenceSourceKind,
        FamiliarRoster,
        FindingSeverity,
        ModelCallRef,
        ObservationReceipt,
        RawCandidateFinding,
        RiskCategory,
        SemanticBackendOutcome,
        SongMode,
        Step8StopLiteral,
        SubtitleCueInput,
        SurroundingContextWindow,
        SurroundingCueInput,
        UnsubtitledSpanInput,
    )
    from .single_vod_clause_split import icontract
except ImportError:  # pragma: no cover - direct file load by contract-gate law verifier
    import sys as _sys
    from pathlib import Path as _Path

    _repo_root = str(_Path(__file__).resolve().parents[3])
    if _repo_root not in _sys.path:
        _sys.path.insert(0, _repo_root)
    from src.autoslice.manual_lane.compliance_codec import (
        ANOMALY_COMPLIANCE_HEADING as ANOMALY_COMPLIANCE_HEADING,
        DISSENT_HEADING_PREFIX as DISSENT_HEADING_PREFIX,
        DISSENT_OWNER_HEADING as DISSENT_OWNER_HEADING,
        DISSENT_REVIEWER_HEADING as DISSENT_REVIEWER_HEADING,
        REVIEW_COMPLIANCE_HEADING as REVIEW_COMPLIANCE_HEADING,
        build_state_summary as build_state_summary,
        decide_upload_compliance_algebra as decide_upload_compliance_algebra,
        deserialize_compliance_result as deserialize_compliance_result,
        inject_review_compliance_section as inject_review_compliance_section,
        render_review_projections as render_review_projections,
        serialize_compliance_result as serialize_compliance_result,
    )
    from src.autoslice.manual_lane.compliance_detectors import (
        ADJACENT_PII_WINDOW_GAP_S as ADJACENT_PII_WINDOW_GAP_S,
        CLOCK_EPSILON_S as CLOCK_EPSILON_S,
        PROMPT_DANMAKU_BUDGET as PROMPT_DANMAKU_BUDGET,
        PROMPT_FAMILIAR_BUDGET as PROMPT_FAMILIAR_BUDGET,
        parse_blocked_term_spec as parse_blocked_term_spec,
        scan_deterministic_candidates as scan_deterministic_candidates,
        scan_published_retitle_redlines as scan_published_retitle_redlines,
        select_prompt_danmaku as select_prompt_danmaku,
        select_prompt_familiar_names as select_prompt_familiar_names,
    )
    from src.autoslice.manual_lane.compliance_types import (
        CATEGORY_TO_CODE,
        COMPLIANCE_SCHEMA_VERSION,
        REDLINE_CATEGORIES,
        CandidateAnchorStatus,
        ChannelComplianceConfig,
        ChannelComplianceRaw,
        ComplianceDecision,
        ComplianceFinding,
        ComplianceReasonCode,
        ComplianceResult,
        ComplianceScanInput,
        ComplianceSemanticBackend,
        DanmakuSamplingMode,
        EvidenceAnchor,
        EvidenceSourceKind,
        FamiliarRoster,
        FindingSeverity,
        ModelCallRef,
        ObservationReceipt,
        RawCandidateFinding,
        RiskCategory,
        SemanticBackendOutcome,
        SongMode,
        Step8StopLiteral,
        SubtitleCueInput,
        SurroundingContextWindow,
        SurroundingCueInput,
        UnsubtitledSpanInput,
    )
    from src.autoslice.manual_lane.single_vod_clause_split import icontract

MISSING_BCUT_HONEST_PREFIX = "原录播前后邻近转写不可达，仅据片内悬空争议表态/弹幕反差提示人工复核："

DANMAKU_MATCH_TOLERANCE_S = 1.0
SUBTITLE_TS_CALIBRATE_GAP_S = 2.0
ADJACENT_MERGE_GAP_S = 2.0

_SPACE_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_SONG_REASON_RE = re.compile(r"(?:歌|唱|哼|曲|lyric|song|bgm)", re.IGNORECASE)


class _DigestSurroundingDict(TypedDict):
    pre: list[tuple[int, int, str]]
    post: list[tuple[int, int, str]]


class _DigestVisualDict(TypedDict):
    ocr_present: bool
    cover_present: bool
    ocr: list[str]
    cover: list[str]


class _DigestChannelConfigDict(TypedDict):
    extra_familiar_names: list[str]
    public_safe_identifiers: list[str]
    channel_blocked_terms: list[str]
    channel_policy_notes: str


class _DigestPayload(TypedDict):
    schema: Literal["manual-lane-compliance-digest.v1"]
    kind: str
    duration_ms: int
    start_ms: int | None
    end_ms: int | None
    bcut_source_zero_ms: int
    title_text: str
    cover_lines: list[str]
    tags: list[str]
    subtitles: list[tuple[int, int, int, str, str, bool, str]]
    danmaku: list[tuple[int, str, str, str]] | None
    unsubtitled_spans: list[tuple[int, int, str, str]]
    surrounding_context: _DigestSurroundingDict | None
    existing_visual: _DigestVisualDict
    familiar_verified: list[str]
    channel_config: _DigestChannelConfigDict


def _clean_ws(text: str) -> str:
    return " ".join(text.strip().split())


def _strip_outer_quotes(text: str) -> str:
    cur = text.strip()
    for lo, hi in (("「", "」"), ("『", "』"), ('"', '"'), ("“", "”"), ("'", "'")):
        if len(cur) >= 3 and cur.startswith(lo) and cur.endswith(hi):
            return cur[1:-1].strip()
    return cur


def _resolve_quote_in_source(quote: str, source_text: str) -> str | None:
    """Return the exact verbatim substring found in ``_clean_ws(source_text)`` (writing back stripped outer quotes)."""
    q = _clean_ws(quote)
    if not q:
        return None
    src = _clean_ws(source_text)
    if q in src:
        return q
    stripped = _strip_outer_quotes(q)
    if stripped and len(stripped) >= 2 and stripped in src:
        return stripped
    return None


def _unsubtitled_overlap(start_s: float, end_s: float, spans: Sequence[UnsubtitledSpanInput]) -> float:
    covered = sum(max(0.0, min(end_s, sp.end_s) - max(start_s, sp.start_s)) for sp in spans)
    return covered / max(end_s - start_s, 0.001)


@icontract.require(lambda text: isinstance(text, str))
@icontract.ensure(
    lambda result: isinstance(result, str)
    and result == _SPACE_PUNCT_RE.sub("", unicodedata.normalize("NFKC", result)).casefold()
)
def normalize_entity_key(text: str) -> str:
    """Idempotent NFKC + punctuation/whitespace removal + casefold key."""
    return _SPACE_PUNCT_RE.sub("", unicodedata.normalize("NFKC", text).strip()).casefold()


@icontract.ensure(
    lambda result: all(bool(x.strip()) for x in result.extra_familiar_names)
    and all(bool(x.strip()) for x in result.public_safe_identifiers)
    and all(bool(x.strip()) for x in result.channel_blocked_terms)
    and result.channel_policy_notes == result.channel_policy_notes.strip()
)
def parse_channel_compliance_config(raw: ChannelComplianceRaw | None) -> ChannelComplianceConfig:
    """Parse optional per-channel ``compliance`` block into immutable defaults."""
    if raw is None:
        return ChannelComplianceConfig()

    def _clean(items: Sequence[str] | None) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s for x in (items or ()) if (s := str(x).strip())))

    return ChannelComplianceConfig(
        extra_familiar_names=_clean(raw.get("extra_familiar_names")),
        public_safe_identifiers=_clean(raw.get("public_safe_identifiers")),
        channel_blocked_terms=_clean(raw.get("channel_blocked_terms")),
        channel_policy_notes=str(raw.get("channel_policy_notes") or "").strip(),
    )


@icontract.require(lambda scan_input: math.isfinite(scan_input.duration_s) and scan_input.duration_s >= 0.0)
@icontract.ensure(lambda result: len(result) == 64 and all(ch in "0123456789abcdef" for ch in result))
def compute_input_digest(scan_input: ComplianceScanInput) -> str:
    """Path- and description-independent SHA-256 commitment over compliance-relevant inputs."""
    surrounding_obj: _DigestSurroundingDict | None = (
        {
            "pre": [(s.source_start_ms, s.source_end_ms, s.text) for s in scan_input.surrounding_context.pre_cues],
            "post": [(s.source_start_ms, s.source_end_ms, s.text) for s in scan_input.surrounding_context.post_cues],
        }
        if scan_input.surrounding_context is not None
        else None
    )
    payload: _DigestPayload = {
        "schema": "manual-lane-compliance-digest.v1",
        "kind": scan_input.kind,
        "duration_ms": round(scan_input.duration_s * 1000.0),
        "start_ms": scan_input.start_ms,
        "end_ms": scan_input.end_ms,
        "bcut_source_zero_ms": scan_input.bcut_source_zero_ms,
        "title_text": scan_input.title_text.strip(),
        "cover_lines": [line.strip() for line in scan_input.cover_lines],
        "tags": sorted({t.strip() for t in scan_input.tags if t.strip()}),
        "subtitles": [
            (
                c.cue_no,
                round(c.start_s * 1000.0),
                round(c.end_s * 1000.0),
                c.text,
                c.speaker or "",
                c.is_read_aloud,
                c.read_aloud_sender or "",
            )
            for c in scan_input.subtitles
        ],
        "danmaku": (
            None
            if scan_input.danmaku is None
            else [(round(d.t_s * 1000.0), d.text, d.msg_type or "", d.sender or "") for d in scan_input.danmaku]
        ),
        "unsubtitled_spans": [
            (round(u.start_s * 1000.0), round(u.end_s * 1000.0), u.text, u.reason)
            for u in scan_input.unsubtitled_spans
        ],
        "surrounding_context": surrounding_obj,
        "existing_visual": {
            "ocr_present": scan_input.existing_visual.ocr_artifact_present,
            "cover_present": scan_input.existing_visual.cover_artifact_present,
            "ocr": list(scan_input.existing_visual.ocr_texts),
            "cover": list(scan_input.existing_visual.cover_vision_texts),
        },
        "familiar_verified": sorted(scan_input.familiar_roster.verified_names),
        "channel_config": {
            "extra_familiar_names": list(scan_input.channel_config.extra_familiar_names),
            "public_safe_identifiers": list(scan_input.channel_config.public_safe_identifiers),
            "channel_blocked_terms": list(scan_input.channel_config.channel_blocked_terms),
            "channel_policy_notes": scan_input.channel_config.channel_policy_notes,
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@icontract.require(
    lambda clip_rel_s, start_ms: math.isfinite(clip_rel_s)
    and clip_rel_s >= 0.0
    and (start_ms is None or start_ms >= 0)
)
@icontract.ensure(
    lambda clip_rel_s, start_ms, result: (start_ms is None and result is None)
    or (start_ms is not None and result is not None and result == start_ms + round(clip_rel_s * 1000) and result >= start_ms)
)
def map_rel_s_to_source_ms(clip_rel_s: float, start_ms: int | None) -> int | None:
    """Order-preserving affine mapping from clip-relative seconds to source-absolute milliseconds."""
    return None if start_ms is None else start_ms + round(clip_rel_s * 1000.0)


@icontract.require(
    lambda start_ms, end_ms, window_pre_s, window_post_s: 0 <= start_ms < end_ms
    and window_pre_s >= 0.0
    and window_post_s >= 0.0
)
@icontract.ensure(
    lambda start_ms, end_ms, result: all(c.source_end_ms <= start_ms and c.rel_to_cut_s <= 0.0 for c in result.pre_cues)
    and all(c.source_start_ms >= end_ms and c.rel_to_cut_s >= 0.0 for c in result.post_cues)
)
def extract_surrounding_window(
    raw_bcut_cues: Sequence[tuple[float, float, str]],
    *,
    start_ms: int,
    end_ms: int,
    bcut_source_zero_ms: int = 0,
    window_pre_s: float = 60.0,
    window_post_s: float = 60.0,
) -> SurroundingContextWindow:
    """Extract strictly external pre/post cues with single-pass ``bcut_source_zero_ms`` shift."""
    pre_lo_ms = max(0, start_ms - round(window_pre_s * 1000.0))
    post_hi_ms = end_ms + round(window_post_s * 1000.0)
    pre: list[SurroundingCueInput] = []
    post: list[SurroundingCueInput] = []
    for raw_start_s, raw_end_s, raw_text in raw_bcut_cues:
        txt = _clean_ws(raw_text)
        if not txt or not (math.isfinite(raw_start_s) and math.isfinite(raw_end_s)):
            continue
        c_start_ms = round(raw_start_s * 1000.0) + bcut_source_zero_ms
        c_end_ms = round(raw_end_s * 1000.0) + bcut_source_zero_ms
        if c_end_ms < c_start_ms:
            continue
        if pre_lo_ms <= c_end_ms <= start_ms:
            pre.append(SurroundingCueInput(c_start_ms, c_end_ms, round((c_end_ms - start_ms) / 1000.0, 3), txt))
        elif end_ms <= c_start_ms <= post_hi_ms:
            post.append(SurroundingCueInput(c_start_ms, c_end_ms, round((c_start_ms - end_ms) / 1000.0, 3), txt))
    return SurroundingContextWindow(tuple(pre), tuple(post), window_pre_s, window_post_s)


@icontract.ensure(
    lambda category, result: result.value.startswith("COMPLIANCE_")
    and CATEGORY_TO_CODE[category] == result
)
def reason_code_for_category(category: RiskCategory) -> ComplianceReasonCode:
    """Bijection mapping each ``RiskCategory`` to its unique ``ComplianceReasonCode``."""
    return CATEGORY_TO_CODE[category]


@icontract.ensure(
    lambda category, severity, result: (
        result == FindingSeverity.HIGH if category in REDLINE_CATEGORIES else result == severity
    )
)
def enforce_severity_floor(category: RiskCategory, severity: FindingSeverity) -> FindingSeverity:
    """P3: Redline dimensions D1 and D2 are never downgraded below HIGH."""
    return FindingSeverity.HIGH if category in REDLINE_CATEGORIES else severity


@icontract.ensure(
    lambda scan_input, result: (scan_input.kind == "song" and result == "dedicated_song")
    or (scan_input.kind != "song" and result in ("none", "in_talk_singing"))
)
def detect_song_mode(scan_input: ComplianceScanInput) -> SongMode:
    """Mechanically classify dedicated song cut vs in-talk singing."""
    if scan_input.kind == "song":
        return "dedicated_song"
    for sp in scan_input.unsubtitled_spans:
        if sp.end_s > sp.start_s and (not sp.reason or _SONG_REASON_RE.search(sp.reason)):
            return "in_talk_singing"
    return "none"


@icontract.ensure(
    lambda candidate, result: (candidate.category != RiskCategory.SENSITIVE_THIRD_PARTY and not result)
    or candidate.category == RiskCategory.SENSITIVE_THIRD_PARTY
)
def is_familiar_entity_exempt(candidate: RawCandidateFinding, roster: FamiliarRoster) -> bool:
    """P4: Dimension-local exemption applying ONLY to ``SENSITIVE_THIRD_PARTY``."""
    if candidate.category != RiskCategory.SENSITIVE_THIRD_PARTY:
        return False
    entities = [k for e in candidate.mentioned_entities if (k := normalize_entity_key(e))]
    if not entities:
        return False
    norm_verified = {k for v in roster.verified_names if (k := normalize_entity_key(v))}
    return all(e in norm_verified for e in entities)


@icontract.require(lambda scan_input: math.isfinite(scan_input.duration_s) and scan_input.duration_s >= 0.0)
@icontract.ensure(lambda result: all(len(c.evidence_refs) >= 1 and bool(c.reason.strip()) for c in result))
def detect_deterministic_candidates(scan_input: ComplianceScanInput) -> tuple[RawCandidateFinding, ...]:
    """High-precision deterministic redline detector (subtitles, cross-cue PII, danmaku, title/tags, cover, OCR)."""
    return scan_deterministic_candidates(scan_input)


def _calibrate_cue_ts(ts: float, cue: SubtitleCueInput, max_s: float) -> float:
    lo = round(max(0.0, cue.start_s), 3)
    hi = round(max(lo, min(max_s, cue.end_s)), 3)
    if lo <= ts <= hi:
        return ts
    if lo - SUBTITLE_TS_CALIBRATE_GAP_S <= ts < lo:
        return lo
    if hi < ts <= hi + SUBTITLE_TS_CALIBRATE_GAP_S:
        return hi
    return lo


def _first_resolved_quote(q: str, texts: Sequence[str]) -> str | None:
    for src in texts:
        if (matched := _resolve_quote_in_source(q, src)) is not None:
            return matched
    return None


def _validate_non_subtitle_anchor(
    anchor: EvidenceAnchor,
    q: str,
    ts: float,
    scan_input: ComplianceScanInput,
    vis_pool: tuple[str, ...],
) -> EvidenceAnchor | None:
    if anchor.cue_no is not None:
        return None
    if anchor.source_kind == EvidenceSourceKind.DANMAKU:
        if scan_input.danmaku is None:
            return None
        nearby = [b.text for b in scan_input.danmaku if abs(b.t_s - anchor.timestamp_s) <= DANMAKU_MATCH_TOLERANCE_S]
        matched = _first_resolved_quote(q, nearby)
        return EvidenceAnchor(EvidenceSourceKind.DANMAKU, None, ts, matched) if matched is not None else None
    if anchor.source_kind == EvidenceSourceKind.TITLE:
        matched = _first_resolved_quote(q, (scan_input.title_text, *scan_input.tags))
        return EvidenceAnchor(EvidenceSourceKind.TITLE, None, ts, matched) if matched is not None else None
    if anchor.source_kind == EvidenceSourceKind.COVER_TEXT:
        matched = _first_resolved_quote(q, scan_input.cover_lines)
        return EvidenceAnchor(EvidenceSourceKind.COVER_TEXT, None, ts, matched) if matched is not None else None
    if anchor.source_kind == EvidenceSourceKind.EXISTING_OCR:
        matched = _first_resolved_quote(q, vis_pool)
        return EvidenceAnchor(EvidenceSourceKind.EXISTING_OCR, None, ts, matched) if matched is not None else None
    return None


def _validate_one_anchor(
    anchor: EvidenceAnchor,
    cue_by_no: dict[int, SubtitleCueInput],
    scan_input: ComplianceScanInput,
    vis_pool: tuple[str, ...],
    max_s: float,
) -> EvidenceAnchor | None:
    if not math.isfinite(anchor.timestamp_s) or not (0.0 <= anchor.timestamp_s <= max_s):
        return None
    q = _clean_ws(anchor.quote)
    if not q:
        return None
    ts = round(anchor.timestamp_s, 3)
    if anchor.source_kind == EvidenceSourceKind.SUBTITLE_CUE:
        if anchor.cue_no is None or anchor.cue_no not in cue_by_no:
            return None
        cue = cue_by_no[anchor.cue_no]
        matched = _resolve_quote_in_source(q, cue.text)
        if matched is None:
            return None
        return EvidenceAnchor(EvidenceSourceKind.SUBTITLE_CUE, anchor.cue_no, _calibrate_cue_ts(ts, cue, max_s), matched)
    return _validate_non_subtitle_anchor(anchor, q, ts, scan_input, vis_pool)


def _validate_anchors(candidate: RawCandidateFinding, scan_input: ComplianceScanInput, max_s: float) -> list[EvidenceAnchor]:
    cue_by_no = {c.cue_no: c for c in scan_input.subtitles}
    vis_pool = (*scan_input.existing_visual.ocr_texts, *scan_input.existing_visual.cover_vision_texts)
    return [
        resolved
        for a in candidate.evidence_refs
        if (resolved := _validate_one_anchor(a, cue_by_no, scan_input, vis_pool, max_s)) is not None
    ]


@icontract.require(lambda scan_input: math.isfinite(scan_input.duration_s) and scan_input.duration_s >= 0.0)
@icontract.ensure(
    lambda result: (result[0] == "kept" and result[1] is not None)
    or (result[0] in ("unanchored", "exempt") and result[1] is None)
)
def evaluate_candidate_anchor_status(
    candidate: RawCandidateFinding,
    scan_input: ComplianceScanInput,
) -> tuple[CandidateAnchorStatus, ComplianceFinding | None]:
    """Single source of truth for candidate anchoring, song/familiar exemption, and severity floor."""
    max_s = scan_input.duration_s + CLOCK_EPSILON_S
    if (
        not (math.isfinite(candidate.start_s) and math.isfinite(candidate.end_s))
        or candidate.start_s < 0.0
        or candidate.end_s < candidate.start_s
        or candidate.end_s > max_s
    ):
        return "unanchored", None
    reason = candidate.reason.strip()
    if not reason:
        return "unanchored", None
    valid_anchors = _validate_anchors(candidate, scan_input, max_s)
    if not valid_anchors:
        return "unanchored", None

    missing_ctx: str | None = None
    if candidate.category == RiskCategory.MISLEADING_EDIT:
        raw_mc = (candidate.missing_context or "").strip()
        if not raw_mc:
            return "unanchored", None
        if scan_input.surrounding_context is None and not raw_mc.startswith("原录播前后邻近转写不可达"):
            raw_mc = f"{MISSING_BCUT_HONEST_PREFIX}{raw_mc}"
        missing_ctx = raw_mc
    elif candidate.missing_context is not None and candidate.missing_context.strip():
        missing_ctx = candidate.missing_context.strip()

    start_s, end_s = round(candidate.start_s, 3), round(candidate.end_s, 3)
    in_song_carrier = (
        scan_input.kind == "song"
        or _unsubtitled_overlap(start_s, end_s, scan_input.unsubtitled_spans) >= 0.5
        or (detect_song_mode(scan_input) == "in_talk_singing" and candidate.is_original_song_lyric)
    )
    has_non_lyric_anchor = any(a.source_kind != EvidenceSourceKind.SUBTITLE_CUE for a in valid_anchors)
    if in_song_carrier and candidate.is_original_song_lyric and not has_non_lyric_anchor:
        return "exempt", None
    if is_familiar_entity_exempt(candidate, scan_input.familiar_roster):
        return "exempt", None

    finding = ComplianceFinding(
        category=candidate.category,
        severity=enforce_severity_floor(candidate.category, candidate.severity),
        reason_code=reason_code_for_category(candidate.category),
        start_s=start_s,
        end_s=end_s,
        source_start_ms=map_rel_s_to_source_ms(start_s, scan_input.start_ms),
        source_end_ms=map_rel_s_to_source_ms(end_s, scan_input.start_ms),
        evidence_refs=tuple(dict.fromkeys(valid_anchors)),
        reason=reason,
        missing_context=missing_ctx,
    )
    return "kept", finding


@icontract.require(lambda scan_input: math.isfinite(scan_input.duration_s) and scan_input.duration_s >= 0.0)
@icontract.ensure(
    lambda candidates, scan_input, result: (
        result
        if not candidates
        else result
        == any(evaluate_candidate_anchor_status(c, scan_input)[0] in ("kept", "exempt") for c in candidates)
    )
)
def candidates_satisfy_anchor_contract(
    candidates: Sequence[RawCandidateFinding],
    scan_input: ComplianceScanInput,
) -> bool:
    """Single-source-of-truth contract predicate shared by ``CpaComplianceSemanticBackend._accepts``
    and ``evaluate_compliance`` (eliminates P0-1 cache-poisoning divergence)."""
    if not candidates:
        return True
    return any(evaluate_candidate_anchor_status(c, scan_input)[0] in ("kept", "exempt") for c in candidates)


@icontract.require(lambda scan_input: math.isfinite(scan_input.duration_s) and scan_input.duration_s >= 0.0)
@icontract.ensure(
    lambda scan_input, result: result is None
    or (
        len(result.evidence_refs) >= 1
        and 0.0 <= result.start_s <= result.end_s <= scan_input.duration_s + CLOCK_EPSILON_S
        and result.reason_code == reason_code_for_category(result.category)
        and (result.category not in REDLINE_CATEGORIES or result.severity == FindingSeverity.HIGH)
        and (
            result.category != RiskCategory.MISLEADING_EDIT
            or (result.missing_context is not None and bool(result.missing_context.strip()))
        )
    )
)
def anchor_and_filter_candidate(
    candidate: RawCandidateFinding,
    scan_input: ComplianceScanInput,
) -> ComplianceFinding | None:
    """Validate anchoring, song protection, familiar D4 exemption, and redline severity floor."""
    _, finding = evaluate_candidate_anchor_status(candidate, scan_input)
    return finding


@icontract.ensure(
    lambda findings, semantic_backend_completed, result: (
        (any(f.severity == FindingSeverity.HIGH for f in findings) and result == (ComplianceDecision.BLOCK_HIGH, "COMPLIANCE_HIGH_RISK"))
        or (not any(f.severity == FindingSeverity.HIGH for f in findings) and not semantic_backend_completed and result == (ComplianceDecision.INCOMPLETE_SUSPENDED, "COMPLIANCE_SCAN_INCOMPLETE"))
        or (not any(f.severity == FindingSeverity.HIGH for f in findings) and semantic_backend_completed and len(findings) > 0 and result == (ComplianceDecision.WARN_MEDIUM, ""))
        or (len(findings) == 0 and semantic_backend_completed and result == (ComplianceDecision.PASS, ""))
    )
)
def aggregate_compliance_decision(
    findings: Sequence[ComplianceFinding],
    *,
    semantic_backend_completed: bool,
) -> tuple[ComplianceDecision, Step8StopLiteral]:
    """P2 & P9: Bounded join-semilattice aggregation with HIGH absorption and Fail-Closed incomplete state."""
    if any(f.severity == FindingSeverity.HIGH for f in findings):
        return ComplianceDecision.BLOCK_HIGH, "COMPLIANCE_HIGH_RISK"
    if not semantic_backend_completed:
        return ComplianceDecision.INCOMPLETE_SUSPENDED, "COMPLIANCE_SCAN_INCOMPLETE"
    if findings:
        return ComplianceDecision.WARN_MEDIUM, ""
    return ComplianceDecision.PASS, ""


def _merge_adjacent_findings(findings: Sequence[ComplianceFinding]) -> tuple[ComplianceFinding, ...]:
    ordered = sorted(findings, key=lambda f: (f.start_s, f.end_s, f.reason_code.value))
    merged: list[ComplianceFinding] = []
    for item in ordered:
        if merged and merged[-1].category == item.category and item.start_s - merged[-1].end_s <= ADJACENT_MERGE_GAP_S:
            prev = merged[-1]
            sev = FindingSeverity.HIGH if FindingSeverity.HIGH in (prev.severity, item.severity) else FindingSeverity.MEDIUM
            mc_parts = list(dict.fromkeys(x for x in (prev.missing_context, item.missing_context) if x))
            src_end = (
                max(prev.source_end_ms, item.source_end_ms)
                if prev.source_end_ms is not None and item.source_end_ms is not None
                else (prev.source_end_ms if prev.source_end_ms is not None else item.source_end_ms)
            )
            merged[-1] = ComplianceFinding(
                category=prev.category,
                severity=sev,
                reason_code=prev.reason_code,
                start_s=prev.start_s,
                end_s=max(prev.end_s, item.end_s),
                source_start_ms=prev.source_start_ms,
                source_end_ms=src_end,
                evidence_refs=tuple(dict.fromkeys((*prev.evidence_refs, *item.evidence_refs))),
                reason="；".join(dict.fromkeys([prev.reason, item.reason])),
                missing_context="；".join(mc_parts) if mc_parts else None,
            )
        else:
            merged.append(item)
    return tuple(merged)


@icontract.require(lambda scan_input: math.isfinite(scan_input.duration_s) and scan_input.duration_s >= 0.0)
@icontract.ensure(
    lambda scan_input, result: result.schema_version == COMPLIANCE_SCHEMA_VERSION
    and len(result.input_digest) == 64
    and result.observation_receipt.full_video_frames_scanned is False
    and result.observation_receipt.surrounding_context_available == (scan_input.surrounding_context is not None)
    and result.observation_receipt.danmaku_available == (scan_input.danmaku is not None)
    and result.observation_receipt.danmaku_prompt_count <= result.observation_receipt.danmaku_count
    and (
        result.observation_receipt.danmaku_available
        or (result.observation_receipt.danmaku_prompt_count == 0 and result.observation_receipt.danmaku_sampling_mode == "none")
    )
    and (
        result.observation_receipt.evaluation_tier != "deterministic_only"
        or result.decision in (ComplianceDecision.BLOCK_HIGH, ComplianceDecision.INCOMPLETE_SUSPENDED)
    )
)
def evaluate_compliance(
    scan_input: ComplianceScanInput,
    *,
    backend: ComplianceSemanticBackend | None = None,
) -> ComplianceResult:
    """Run deterministic redlines + optional semantic backend through the anchor/exemption/semilattice kernel."""
    digest = compute_input_digest(scan_input)
    det_findings = [
        kept for cand in detect_deterministic_candidates(scan_input) if (kept := anchor_and_filter_candidate(cand, scan_input)) is not None
    ]
    has_det_high = any(f.severity == FindingSeverity.HIGH for f in det_findings)
    sem_findings: list[ComplianceFinding] = []
    sem_completed = False
    model_call: ModelCallRef | None = None

    if not has_det_high and backend is not None:
        outcome: SemanticBackendOutcome = backend.evaluate(scan_input)
        model_call = outcome.model_call
        if outcome.completed:
            statuses = [evaluate_candidate_anchor_status(cand, scan_input) for cand in outcome.candidates]
            sem_findings.extend(kept for _, kept in statuses if kept is not None)
            sem_completed = candidates_satisfy_anchor_contract(outcome.candidates, scan_input)

    merged = _merge_adjacent_findings([*det_findings, *sem_findings])
    decision, stop_code = aggregate_compliance_decision(merged, semantic_backend_completed=sem_completed)
    eval_tier: Literal["deterministic_only", "deterministic_plus_llm"] = (
        "deterministic_plus_llm" if sem_completed else "deterministic_only"
    )
    if sem_completed:
        sel_dm, dm_mode, _, _ = select_prompt_danmaku(scan_input.danmaku)
        dm_prompt_count = len(sel_dm)
    else:
        dm_mode_none: DanmakuSamplingMode = "none"
        dm_mode = dm_mode_none
        dm_prompt_count = 0

    sc = scan_input.surrounding_context
    receipt = ObservationReceipt(
        surrounding_context_available=(sc is not None),
        pre_context_cues=len(sc.pre_cues) if sc is not None else 0,
        post_context_cues=len(sc.post_cues) if sc is not None else 0,
        danmaku_available=(scan_input.danmaku is not None),
        danmaku_count=len(scan_input.danmaku) if scan_input.danmaku is not None else 0,
        existing_ocr_available=scan_input.existing_visual.ocr_artifact_present,
        cover_vision_available=scan_input.existing_visual.cover_artifact_present,
        full_video_frames_scanned=False,
        familiar_sources_loaded=scan_input.familiar_roster.sources_loaded,
        song_mode=detect_song_mode(scan_input),
        evaluation_tier=eval_tier,
        model_call=model_call,
        danmaku_prompt_count=dm_prompt_count,
        danmaku_sampling_mode=dm_mode,
    )
    return ComplianceResult(
        schema_version=COMPLIANCE_SCHEMA_VERSION,
        input_digest=digest,
        decision=decision,
        findings=merged,
        pipeline_stop_code=stop_code,
        observation_receipt=receipt,
        review_projections=render_review_projections(merged),
    )
