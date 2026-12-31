"""Pure contract-checked projections, REVIEW.md injection, strict JSON codec, and Step 10 algebra
for the manual-lane orthogonal compliance gate.

Zero disk I/O, zero network calls, zero untyped dicts.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Literal, cast

try:
    from src.autoslice.base.cpa_gemini_client import JsonMap, JsonValue

    from .compliance_types import (
        CATEGORY_TO_CODE,
        COMPLIANCE_SCHEMA_VERSION,
        REDLINE_CATEGORIES,
        ComplianceDecision,
        ComplianceFinding,
        ComplianceFindingDict,
        ComplianceReasonCode,
        ComplianceResult,
        ComplianceResultJson,
        ComplianceStateSummary,
        DanmakuSamplingMode,
        EvidenceAnchor,
        EvidenceAnchorDict,
        EvidenceSourceKind,
        FamiliarSourceTag,
        FindingSeverity,
        ModelCallRef,
        ModelCallRefDict,
        ObservationReceipt,
        ObservationReceiptDict,
        PipelineStopCode,
        ReviewProjections,
        ReviewProjectionsDict,
        RiskCategory,
        SongMode,
        Step8StopLiteral,
    )
    from .single_vod_clause_split import icontract
except ImportError:  # pragma: no cover - direct file load by contract-gate
    import sys as _sys
    from pathlib import Path as _Path

    _repo_root = str(_Path(__file__).resolve().parents[3])
    if _repo_root not in _sys.path:
        _sys.path.insert(0, _repo_root)
    from src.autoslice.base.cpa_gemini_client import JsonMap, JsonValue
    from src.autoslice.manual_lane.compliance_types import (
        CATEGORY_TO_CODE,
        COMPLIANCE_SCHEMA_VERSION,
        REDLINE_CATEGORIES,
        ComplianceDecision,
        ComplianceFinding,
        ComplianceFindingDict,
        ComplianceReasonCode,
        ComplianceResult,
        ComplianceResultJson,
        ComplianceStateSummary,
        DanmakuSamplingMode,
        EvidenceAnchor,
        EvidenceAnchorDict,
        EvidenceSourceKind,
        FamiliarSourceTag,
        FindingSeverity,
        ModelCallRef,
        ModelCallRefDict,
        ObservationReceipt,
        ObservationReceiptDict,
        PipelineStopCode,
        ReviewProjections,
        ReviewProjectionsDict,
        RiskCategory,
        SongMode,
        Step8StopLiteral,
    )
    from src.autoslice.manual_lane.single_vod_clause_split import icontract

ANOMALY_COMPLIANCE_HEADING = "### 合规风险扫描告警（按秒位复核，中危不拦封存）"
REVIEW_COMPLIANCE_HEADING = "## 合规风险复核告警（中危）"
DISSENT_OWNER_HEADING = "## 复审的异议（频道主已定下的内容，按频道主定稿规则保留）"
DISSENT_REVIEWER_HEADING = "## 复审的异议（审稿人定题，按定稿规则保留）"
DISSENT_HEADING_PREFIX = "## 复审的异议（"

_FAMILIAR_SOURCE_TAGS: frozenset[str] = frozenset(
    {
        "channel_host_fans",
        "session_participants",
        "collab_guests",
        "streamer_registry",
        "accepted_knowledge_graph",
        "channel_compliance_extra",
    }
)


def _fmt_mmss(sec: float) -> str:
    clamped = max(0.0, sec)
    mins = int(clamped // 60)
    rem = clamped - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


def _is_dissent_heading(line: str) -> bool:
    s = line.strip()
    return s in (DISSENT_OWNER_HEADING, DISSENT_REVIEWER_HEADING) or s.startswith(DISSENT_HEADING_PREFIX)


def _trim_blank_edges(lines: list[str]) -> list[str]:
    lo, hi = 0, len(lines)
    while lo < hi and not lines[lo].strip():
        lo += 1
    while hi > lo and not lines[hi - 1].strip():
        hi -= 1
    return lines[lo:hi]


def _format_anchor_text(anchor: EvidenceAnchor) -> str:
    if anchor.source_kind == EvidenceSourceKind.SUBTITLE_CUE:
        return f"字幕第 {anchor.cue_no} 句 ({anchor.timestamp_s:.1f}s)「{anchor.quote}」"
    if anchor.source_kind == EvidenceSourceKind.DANMAKU:
        return f"弹幕 ({anchor.timestamp_s:.1f}s)「{anchor.quote}」"
    if anchor.source_kind == EvidenceSourceKind.TITLE:
        return f"标题/标签「{anchor.quote}」"
    if anchor.source_kind == EvidenceSourceKind.COVER_TEXT:
        return f"封面字「{anchor.quote}」"
    return f"已有画面文字「{anchor.quote}」"


def _render_finding_bullets(findings: Sequence[ComplianceFinding]) -> list[str]:
    lines: list[str] = []
    for f in findings:
        span_mmss = f"{_fmt_mmss(f.start_s)}–{_fmt_mmss(f.end_s)}"
        lines.append(
            f"- [{span_mmss} / {f.start_s:.1f}s–{f.end_s:.1f}s] `{f.reason_code.value}`（{f.severity.value}）：{f.reason}"
        )
        ev_str = "；".join(_format_anchor_text(a) for a in f.evidence_refs)
        lines.append(f"  - 证据锚点：{ev_str}")
        if f.missing_context:
            lines.append(f"  - 缺失前后语境：{f.missing_context}")
    return lines


@icontract.ensure(
    lambda findings, result: (len(findings) == 0 and result.anomaly_markdown == "" and result.review_markdown == "")
    or (len(findings) > 0 and ANOMALY_COMPLIANCE_HEADING in result.anomaly_markdown)
)
def render_review_projections(findings: Sequence[ComplianceFinding]) -> ReviewProjections:
    """Render deterministic Markdown sections for ``pkg/ANOMALY.md`` and ``pkg/REVIEW.md``."""
    if not findings:
        return ReviewProjections(anomaly_markdown="", review_markdown="")
    ordered = sorted(findings, key=lambda f: (f.start_s, f.end_s, f.reason_code.value))
    anomaly_md = "\n".join([ANOMALY_COMPLIANCE_HEADING, *_render_finding_bullets(ordered)])
    medium_only = [f for f in ordered if f.severity == FindingSeverity.MEDIUM]
    review_md = (
        "\n".join([REVIEW_COMPLIANCE_HEADING, *_render_finding_bullets(medium_only)])
        if medium_only
        else ""
    )
    return ReviewProjections(anomaly_markdown=anomaly_md, review_markdown=review_md)


def _review_compliance_postcondition(compliance_section_md: str, result: str) -> bool:
    lines = [ln.strip() for ln in result.splitlines()]
    comp_indices = [i for i, ln in enumerate(lines) if ln == REVIEW_COMPLIANCE_HEADING]
    if len(comp_indices) > 1:
        return False
    if compliance_section_md.strip() and not comp_indices:
        return False
    if not compliance_section_md.strip() and comp_indices:
        return False
    if comp_indices:
        dissent_indices = [i for i, ln in enumerate(lines) if _is_dissent_heading(ln)]
        if dissent_indices and comp_indices[0] >= dissent_indices[0]:
            return False
    return True


@icontract.require(
    lambda review_md_text, compliance_section_md: isinstance(review_md_text, str)
    and isinstance(compliance_section_md, str)
)
@icontract.ensure(
    lambda compliance_section_md, result: _review_compliance_postcondition(compliance_section_md, result)
)
def inject_review_compliance_section(review_md_text: str, compliance_section_md: str) -> str:
    """P11: Idempotently inject compliance warning strictly BEFORE any dissent_register tail."""
    raw_lines = review_md_text.splitlines()
    split_idx = next((i for i, ln in enumerate(raw_lines) if _is_dissent_heading(ln)), None)
    if split_idx is None:
        before_dissent = raw_lines
        dissent_tail: list[str] = []
    else:
        before_dissent = raw_lines[:split_idx]
        dissent_tail = _trim_blank_edges(raw_lines[split_idx:])

    stripped_body: list[str] = []
    i = 0
    while i < len(before_dissent):
        if before_dissent[i].strip() == REVIEW_COMPLIANCE_HEADING:
            i += 1
            while i < len(before_dissent) and not before_dissent[i].lstrip().startswith("## "):
                i += 1
            continue
        stripped_body.append(before_dissent[i])
        i += 1
    clean_body = _trim_blank_edges(stripped_body)

    comp_lines = _trim_blank_edges(compliance_section_md.splitlines())
    comp_block: list[str] = []
    if comp_lines:
        comp_block = comp_lines if comp_lines[0].strip() == REVIEW_COMPLIANCE_HEADING else [REVIEW_COMPLIANCE_HEADING, *comp_lines]

    parts = ["\n".join(block) for block in (clean_body, comp_block, dissent_tail) if block]
    return ("\n\n".join(parts) + "\n") if parts else ""


@icontract.ensure(
    lambda result: result["schema_version"] == COMPLIANCE_SCHEMA_VERSION
    and result["observation_receipt"]["full_video_frames_scanned"] is False
)
def serialize_compliance_result(compliance_result: ComplianceResult) -> ComplianceResultJson:
    """Serialize a ``ComplianceResult`` into strictly typed JSON-ready TypedDict form."""
    findings_json: list[ComplianceFindingDict] = []
    for f in compliance_result.findings:
        anchors: list[EvidenceAnchorDict] = [
            {"source_kind": a.source_kind.value, "cue_no": a.cue_no, "timestamp_s": a.timestamp_s, "quote": a.quote}
            for a in f.evidence_refs
        ]
        findings_json.append(
            {
                "category": f.category.value,
                "severity": f.severity.value,
                "reason_code": f.reason_code.value,
                "start_s": f.start_s,
                "end_s": f.end_s,
                "source_start_ms": f.source_start_ms,
                "source_end_ms": f.source_end_ms,
                "evidence_refs": anchors,
                "reason": f.reason,
                "missing_context": f.missing_context,
            }
        )
    mc = compliance_result.observation_receipt.model_call
    mc_dict: ModelCallRefDict | None = (
        {"call_id": mc.call_id, "model": mc.model, "effort": mc.effort, "transport": mc.transport, "cached": mc.cached}
        if mc is not None
        else None
    )
    rec = compliance_result.observation_receipt
    receipt_json: ObservationReceiptDict = {
        "surrounding_context_available": rec.surrounding_context_available,
        "pre_context_cues": rec.pre_context_cues,
        "post_context_cues": rec.post_context_cues,
        "danmaku_available": rec.danmaku_available,
        "danmaku_count": rec.danmaku_count,
        "existing_ocr_available": rec.existing_ocr_available,
        "cover_vision_available": rec.cover_vision_available,
        "full_video_frames_scanned": False,
        "familiar_sources_loaded": list(rec.familiar_sources_loaded),
        "song_mode": rec.song_mode,
        "evaluation_tier": rec.evaluation_tier,
        "model_call": mc_dict,
        "danmaku_prompt_count": rec.danmaku_prompt_count,
        "danmaku_sampling_mode": rec.danmaku_sampling_mode,
    }
    proj_json: ReviewProjectionsDict = {
        "anomaly_markdown": compliance_result.review_projections.anomaly_markdown,
        "review_markdown": compliance_result.review_projections.review_markdown,
    }
    return {
        "schema_version": compliance_result.schema_version,
        "input_digest": compliance_result.input_digest,
        "decision": compliance_result.decision.value,
        "findings": findings_json,
        "pipeline_stop_code": compliance_result.pipeline_stop_code,
        "observation_receipt": receipt_json,
        "review_projections": proj_json,
    }


def _req_map(val: JsonValue, label: str) -> JsonMap:
    if not isinstance(val, dict):
        raise ValueError(f"{label} must be a JSON object")
    return val


def _req_str(m: JsonMap, key: str) -> str:
    val = m.get(key)
    if not isinstance(val, str):
        raise ValueError(f"{key} must be a string")
    return val


def _req_bool(m: JsonMap, key: str) -> bool:
    val = m.get(key)
    if not isinstance(val, bool):
        raise ValueError(f"{key} must be a bool")
    return val


def _req_int(m: JsonMap, key: str) -> int:
    val = m.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{key} must be an int")
    return val


def _opt_int(m: JsonMap, key: str) -> int | None:
    val = m.get(key)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{key} must be int or None")
    return val


def _req_float(m: JsonMap, key: str) -> float:
    val = m.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        raise ValueError(f"{key} must be a finite float")
    return float(val)


def _parse_finding_dict(item: JsonValue) -> ComplianceFinding:
    fm = _req_map(item, "finding")
    cat = RiskCategory(_req_str(fm, "category"))
    sev = FindingSeverity(_req_str(fm, "severity"))
    code = ComplianceReasonCode(_req_str(fm, "reason_code"))
    if code != CATEGORY_TO_CODE[cat]:
        raise ValueError("finding reason_code mismatch")
    if cat in REDLINE_CATEGORIES and sev != FindingSeverity.HIGH:
        raise ValueError("redline category cannot be below HIGH")
    raw_anchors = fm.get("evidence_refs")
    if not isinstance(raw_anchors, list) or not raw_anchors:
        raise ValueError("finding evidence_refs must be non-empty list")
    anchors = [
        EvidenceAnchor(
            source_kind=EvidenceSourceKind(_req_str(am, "source_kind")),
            cue_no=_opt_int(am, "cue_no"),
            timestamp_s=_req_float(am, "timestamp_s"),
            quote=_req_str(am, "quote"),
        )
        for a_item in raw_anchors
        for am in (_req_map(a_item, "anchor"),)
    ]
    mc_val = fm.get("missing_context")
    if mc_val is not None and not isinstance(mc_val, str):
        raise ValueError("missing_context must be str or None")
    if cat == RiskCategory.MISLEADING_EDIT and not (mc_val and mc_val.strip()):
        raise ValueError("misleading_edit requires non-empty missing_context")
    return ComplianceFinding(
        category=cat,
        severity=sev,
        reason_code=code,
        start_s=_req_float(fm, "start_s"),
        end_s=_req_float(fm, "end_s"),
        source_start_ms=_opt_int(fm, "source_start_ms"),
        source_end_ms=_opt_int(fm, "source_end_ms"),
        evidence_refs=tuple(anchors),
        reason=_req_str(fm, "reason"),
        missing_context=mc_val,
    )


def _parse_receipt_dict(raw_rm: JsonValue) -> ObservationReceipt:
    rm = _req_map(raw_rm, "observation_receipt")
    if _req_bool(rm, "full_video_frames_scanned") is not False:
        raise ValueError("full_video_frames_scanned must be False in V1")
    raw_sources = rm.get("familiar_sources_loaded")
    if not isinstance(raw_sources, list):
        raise ValueError("familiar_sources_loaded must be a list")
    sources: list[FamiliarSourceTag] = []
    for s in raw_sources:
        if not isinstance(s, str) or s not in _FAMILIAR_SOURCE_TAGS:
            raise ValueError(f"invalid familiar source tag: {s!r}")
        sources.append(cast(FamiliarSourceTag, s))
    song_raw = _req_str(rm, "song_mode")
    if song_raw not in ("none", "dedicated_song", "in_talk_singing"):
        raise ValueError(f"invalid song_mode: {song_raw!r}")
    tier_raw = _req_str(rm, "evaluation_tier")
    if tier_raw not in ("deterministic_only", "deterministic_plus_llm"):
        raise ValueError(f"invalid evaluation_tier: {tier_raw!r}")
    mc_raw = rm.get("model_call")
    model_call: ModelCallRef | None = None
    if mc_raw is not None:
        mcm = _req_map(mc_raw, "model_call")
        model_call = ModelCallRef(
            call_id=_req_str(mcm, "call_id"),
            model=_req_str(mcm, "model"),
            effort=_req_str(mcm, "effort"),
            transport=_req_str(mcm, "transport"),
            cached=_req_bool(mcm, "cached"),
        )
    danmaku_avail = _req_bool(rm, "danmaku_available")
    danmaku_cnt = _req_int(rm, "danmaku_count")
    raw_dm_prompt = rm.get("danmaku_prompt_count")
    if raw_dm_prompt is None:
        dm_prompt_cnt = 0 if not danmaku_avail or tier_raw == "deterministic_only" else danmaku_cnt
    elif isinstance(raw_dm_prompt, bool) or not isinstance(raw_dm_prompt, int) or raw_dm_prompt < 0:
        raise ValueError("danmaku_prompt_count must be a non-negative int")
    else:
        dm_prompt_cnt = raw_dm_prompt
    raw_dm_mode = rm.get("danmaku_sampling_mode")
    if raw_dm_mode is None:
        dm_mode: DanmakuSamplingMode = (
            "none" if (not danmaku_avail or tier_raw == "deterministic_only") else "full"
        )
    elif isinstance(raw_dm_mode, str) and raw_dm_mode in ("none", "full", "stratified_priority"):
        dm_mode = cast(DanmakuSamplingMode, raw_dm_mode)
    else:
        raise ValueError(f"invalid danmaku_sampling_mode: {raw_dm_mode!r}")
    return ObservationReceipt(
        surrounding_context_available=_req_bool(rm, "surrounding_context_available"),
        pre_context_cues=_req_int(rm, "pre_context_cues"),
        post_context_cues=_req_int(rm, "post_context_cues"),
        danmaku_available=danmaku_avail,
        danmaku_count=danmaku_cnt,
        existing_ocr_available=_req_bool(rm, "existing_ocr_available"),
        cover_vision_available=_req_bool(rm, "cover_vision_available"),
        full_video_frames_scanned=False,
        familiar_sources_loaded=tuple(sources),
        song_mode=cast(SongMode, song_raw),
        evaluation_tier=cast(Literal["deterministic_only", "deterministic_plus_llm"], tier_raw),
        model_call=model_call,
        danmaku_prompt_count=dm_prompt_cnt,
        danmaku_sampling_mode=dm_mode,
    )


@icontract.require(lambda payload: isinstance(payload, str) and bool(payload.strip()))
@icontract.ensure(
    lambda result: result.schema_version == COMPLIANCE_SCHEMA_VERSION
    and result.observation_receipt.full_video_frames_scanned is False
)
def deserialize_compliance_result(payload: str) -> ComplianceResult:
    """Strictly validate and deserialize a persisted compliance result JSON string."""
    raw: JsonValue = json.loads(payload)
    doc = _req_map(raw, "result")
    if _req_str(doc, "schema_version") != COMPLIANCE_SCHEMA_VERSION:
        raise ValueError("unsupported schema_version")
    digest = _req_str(doc, "input_digest")
    if len(digest) != 64 or not all(ch in "0123456789abcdef" for ch in digest):
        raise ValueError("invalid input_digest")
    decision = ComplianceDecision(_req_str(doc, "decision"))
    stop_raw = _req_str(doc, "pipeline_stop_code")
    if stop_raw not in ("", "COMPLIANCE_HIGH_RISK", "COMPLIANCE_SCAN_INCOMPLETE"):
        raise ValueError(f"invalid pipeline_stop_code: {stop_raw!r}")
    stop_lit = cast(Step8StopLiteral, stop_raw)

    raw_findings = doc.get("findings")
    if not isinstance(raw_findings, list):
        raise ValueError("findings must be a list")
    findings = tuple(_parse_finding_dict(item) for item in raw_findings)
    receipt = _parse_receipt_dict(doc.get("observation_receipt"))
    pm = _req_map(doc.get("review_projections"), "review_projections")
    return ComplianceResult(
        schema_version=COMPLIANCE_SCHEMA_VERSION,
        input_digest=digest,
        decision=decision,
        findings=findings,
        pipeline_stop_code=stop_lit,
        observation_receipt=receipt,
        review_projections=ReviewProjections(
            anomaly_markdown=_req_str(pm, "anomaly_markdown"),
            review_markdown=_req_str(pm, "review_markdown"),
        ),
    )


@icontract.ensure(
    lambda result: result["finding_count"] == result["high_count"] + result["medium_count"]
    and result["schema_version"] == COMPLIANCE_SCHEMA_VERSION
)
def build_state_summary(
    compliance_result: ComplianceResult,
    *,
    result_relpath: str = "compliance/result.json",
) -> ComplianceStateSummary:
    """Build compact summary dict persisted into ``state.data["compliance"]``."""
    high_n = sum(1 for f in compliance_result.findings if f.severity == FindingSeverity.HIGH)
    med_n = sum(1 for f in compliance_result.findings if f.severity == FindingSeverity.MEDIUM)
    codes = list(dict.fromkeys(f.reason_code.value for f in compliance_result.findings))
    summary: ComplianceStateSummary = {
        "schema_version": compliance_result.schema_version,
        "input_digest": compliance_result.input_digest,
        "decision": compliance_result.decision.value,
        "finding_count": len(compliance_result.findings),
        "high_count": high_n,
        "medium_count": med_n,
        "reason_codes": codes,
        "pipeline_stop_code": compliance_result.pipeline_stop_code,
        "result_relpath": result_relpath,
    }
    if compliance_result.decision == ComplianceDecision.INCOMPLETE_SUSPENDED:
        summary["incomplete_reason"] = "semantic_backend_incomplete"
    return summary


@icontract.ensure(
    lambda receipt_valid, saved_decision, digest_matches, pkg_parity_ok, result: (
        (result == PipelineStopCode.NONE)
        == (
            receipt_valid
            and saved_decision in (ComplianceDecision.PASS, ComplianceDecision.WARN_MEDIUM)
            and digest_matches
            and pkg_parity_ok
        )
    )
    and (
        (result == PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED)
        == (receipt_valid and saved_decision == ComplianceDecision.BLOCK_HIGH)
    )
)
def decide_upload_compliance_algebra(
    *,
    receipt_valid: bool,
    saved_decision: ComplianceDecision,
    digest_matches: bool,
    pkg_parity_ok: bool,
) -> PipelineStopCode:
    """P10 pure Step 10 upload-compliance decision algebra (matches Haskell spec)."""
    if not receipt_valid:
        return PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    if saved_decision == ComplianceDecision.BLOCK_HIGH:
        return PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED
    if saved_decision == ComplianceDecision.INCOMPLETE_SUSPENDED:
        return PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    if not digest_matches or not pkg_parity_ok:
        return PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    return PipelineStopCode.NONE
