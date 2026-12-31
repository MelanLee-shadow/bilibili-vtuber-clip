"""Read-only orthogonal compliance gate public facade and Step 8/9/10 pipeline wiring.

Re-exports every frozen public symbol from ``compliance_types``, ``compliance_codec``,
``compliance_kernel``, and ``compliance_backend`` while providing:
  * 6-source verified familiar roster construction (strictly excluding KG ``candidate`` nodes);
  * read-only ``load_compliance_scan_input`` (zero mutations, zero ``selection_score``/``hook``);
  * Step 8 idempotent scan/block hook, Step 9 dual-surface projections, and Step 10 tamper parity gate.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, cast

from src.autoslice import provider_failure_class as pfc
from src.autoslice.base.cpa_gemini_client import JsonValue
from src.autoslice.profile.streamer_registry_crawler import load_source_config, reviewed_account_records

from . import (
    anomaly_sheet,
    channel,
    chat_window,
    config,
    cover_blocks,
    graph_context,
    srt_text,
    state,
    step10_check,
    step_io,
    subtitle_track,
    suspend,
)
from .compliance_backend import (
    CpaComplianceSemanticBackend as CpaComplianceSemanticBackend,
    parse_semantic_response as parse_semantic_response,
    render_compliance_prompt as render_compliance_prompt,
)
from .compliance_codec import (
    ANOMALY_COMPLIANCE_HEADING as ANOMALY_COMPLIANCE_HEADING,
    DISSENT_OWNER_HEADING as DISSENT_OWNER_HEADING,
    DISSENT_REVIEWER_HEADING as DISSENT_REVIEWER_HEADING,
    REVIEW_COMPLIANCE_HEADING as REVIEW_COMPLIANCE_HEADING,
    build_state_summary as _kernel_build_state_summary,
    decide_upload_compliance_algebra as decide_upload_compliance_algebra,
    deserialize_compliance_result as deserialize_compliance_result,
    inject_review_compliance_section as inject_review_compliance_section,
    render_review_projections as render_review_projections,
    serialize_compliance_result as _kernel_serialize_compliance_result,
)
from .compliance_kernel import (
    aggregate_compliance_decision as aggregate_compliance_decision,
    anchor_and_filter_candidate as anchor_and_filter_candidate,
    candidates_satisfy_anchor_contract as candidates_satisfy_anchor_contract,
    compute_input_digest as compute_input_digest,
    detect_deterministic_candidates as detect_deterministic_candidates,
    detect_song_mode as detect_song_mode,
    enforce_severity_floor as enforce_severity_floor,
    evaluate_candidate_anchor_status as evaluate_candidate_anchor_status,
    evaluate_compliance as evaluate_compliance,
    extract_surrounding_window as extract_surrounding_window,
    is_familiar_entity_exempt as is_familiar_entity_exempt,
    map_rel_s_to_source_ms as map_rel_s_to_source_ms,
    normalize_entity_key as normalize_entity_key,
    parse_blocked_term_spec as parse_blocked_term_spec,
    parse_channel_compliance_config as parse_channel_compliance_config,
    reason_code_for_category as reason_code_for_category,
    scan_published_retitle_redlines as scan_published_retitle_redlines,
    select_prompt_danmaku as select_prompt_danmaku,
    select_prompt_familiar_names as select_prompt_familiar_names,
)
from .compliance_types import (
    COMPLIANCE_LLM_SCHEMA_VERSION as COMPLIANCE_LLM_SCHEMA_VERSION,
    COMPLIANCE_SCHEMA_VERSION as COMPLIANCE_SCHEMA_VERSION,
    CandidateAnchorStatus as CandidateAnchorStatus,
    ChannelComplianceConfig as ChannelComplianceConfig,
    ChannelComplianceRaw as ChannelComplianceRaw,
    ClipKind as ClipKind,
    ComplianceDecision as ComplianceDecision,
    ComplianceFinding as ComplianceFinding,
    ComplianceFindingDict as ComplianceFindingDict,
    ComplianceReasonCode as ComplianceReasonCode,
    ComplianceResult as ComplianceResult,
    ComplianceResultJson as ComplianceResultJson,
    ComplianceScanInput as ComplianceScanInput,
    ComplianceSchemaVersion as ComplianceSchemaVersion,
    ComplianceSemanticBackend as ComplianceSemanticBackend,
    ComplianceStateSummary as ComplianceStateSummary,
    DanmakuLineInput as DanmakuLineInput,
    DanmakuSamplingMode as DanmakuSamplingMode,
    EvaluationTier as EvaluationTier,
    EvidenceAnchor as EvidenceAnchor,
    EvidenceAnchorDict as EvidenceAnchorDict,
    EvidenceSourceKind as EvidenceSourceKind,
    ExistingVisualTextInput as ExistingVisualTextInput,
    FamiliarRoster as FamiliarRoster,
    FamiliarSourceTag as FamiliarSourceTag,
    FindingSeverity as FindingSeverity,
    ModelCallRef as ModelCallRef,
    ModelCallRefDict as ModelCallRefDict,
    ObservationReceipt as ObservationReceipt,
    ObservationReceiptDict as ObservationReceiptDict,
    PipelineStopCode as PipelineStopCode,
    RawCandidateFinding as RawCandidateFinding,
    ReviewProjections as ReviewProjections,
    ReviewProjectionsDict as ReviewProjectionsDict,
    RiskCategory as RiskCategory,
    SemanticBackendOutcome as SemanticBackendOutcome,
    SongMode as SongMode,
    Step8StopLiteral as Step8StopLiteral,
    SubtitleCueInput as SubtitleCueInput,
    SurroundingContextWindow as SurroundingContextWindow,
    SurroundingCueInput as SurroundingCueInput,
    UnsubtitledSpanInput as UnsubtitledSpanInput,
)

if TYPE_CHECKING:
    from .runner import Ctx, StepOutcome
    from .state import CpaEvent

RESULT_RELPATH = "compliance/result.json"
_KG_FAMILIAR_KINDS = frozenset({"person", "group", "character", "project", "community"})
_LATIN_COMMON_SKIP = frozenset({"ok", "no", "hi", "he", "me", "my", "to", "in", "on", "of", "at", "by", "or", "up", "go", "do"})
_VALID_CLIP_KINDS: frozenset[str] = frozenset({"talk", "collab", "watching", "song"})

__all__ = [
    "ANOMALY_COMPLIANCE_HEADING",
    "COMPLIANCE_LLM_SCHEMA_VERSION",
    "COMPLIANCE_SCHEMA_VERSION",
    "CandidateAnchorStatus",
    "ChannelComplianceConfig",
    "ChannelComplianceRaw",
    "ClipKind",
    "ComplianceDecision",
    "ComplianceFinding",
    "ComplianceFindingDict",
    "ComplianceReasonCode",
    "ComplianceResult",
    "ComplianceResultJson",
    "ComplianceScanInput",
    "ComplianceSchemaVersion",
    "ComplianceSemanticBackend",
    "ComplianceStateSummary",
    "CpaComplianceSemanticBackend",
    "DISSENT_OWNER_HEADING",
    "DISSENT_REVIEWER_HEADING",
    "DanmakuLineInput",
    "DanmakuSamplingMode",
    "EvaluationTier",
    "EvidenceAnchor",
    "EvidenceAnchorDict",
    "EvidenceSourceKind",
    "ExistingVisualTextInput",
    "FamiliarRoster",
    "FamiliarSourceTag",
    "FindingSeverity",
    "ModelCallRef",
    "ModelCallRefDict",
    "ObservationReceipt",
    "ObservationReceiptDict",
    "PipelineStopCode",
    "RESULT_RELPATH",
    "REVIEW_COMPLIANCE_HEADING",
    "RawCandidateFinding",
    "ReviewProjections",
    "ReviewProjectionsDict",
    "RiskCategory",
    "SemanticBackendOutcome",
    "SongMode",
    "Step8StopLiteral",
    "SubtitleCueInput",
    "SurroundingContextWindow",
    "SurroundingCueInput",
    "UnsubtitledSpanInput",
    "aggregate_compliance_decision",
    "anchor_and_filter_candidate",
    "anomaly_compliance_section",
    "build_familiar_roster",
    "build_state_summary",
    "candidates_satisfy_anchor_contract",
    "check_step10_compliance",
    "compute_input_digest",
    "decide_upload_compliance_algebra",
    "deserialize_compliance_result",
    "detect_deterministic_candidates",
    "detect_song_mode",
    "enforce_severity_floor",
    "evaluate_candidate_anchor_status",
    "evaluate_compliance",
    "extract_surrounding_window",
    "inject_review_compliance_section",
    "is_familiar_entity_exempt",
    "load_compliance_scan_input",
    "map_rel_s_to_source_ms",
    "normalize_entity_key",
    "parse_blocked_term_spec",
    "parse_channel_compliance_config",
    "parse_semantic_response",
    "reason_code_for_category",
    "render_compliance_prompt",
    "render_review_projections",
    "run_step8_compliance_guard",
    "scan_published_retitle_redlines",
    "select_prompt_danmaku",
    "select_prompt_familiar_names",
    "serialize_compliance_result",
    "verify_upload_compliance",
    "write_review_compliance_section",
]


def serialize_compliance_result(result: ComplianceResult) -> ComplianceResultJson:
    """Serialize ``ComplianceResult`` into JSON-ready dict (preserves frozen ``result`` keyword)."""
    return _kernel_serialize_compliance_result(result)


def build_state_summary(
    result: ComplianceResult,
    *,
    result_relpath: str = RESULT_RELPATH,
) -> ComplianceStateSummary:
    """Build compact summary dict for ``state.data["compliance"]`` (preserves frozen ``result`` keyword)."""
    return _kernel_build_state_summary(result, result_relpath=result_relpath)


def _add_verified_surface(target: set[str], raw_name: str) -> bool:
    cleaned = raw_name.strip()
    key = normalize_entity_key(cleaned) if cleaned else ""
    if not key or len(key) < 2 or (key.isascii() and key in _LATIN_COMMON_SKIP):
        return False
    before = len(target)
    target.add(cleaned)
    return len(target) > before


def _read_json_value(path: Path) -> JsonValue | None:
    if not path.is_file():
        return None
    try:
        loaded: JsonValue = json.loads(path.read_text(encoding="utf-8"))
        return loaded
    except (OSError, ValueError):
        return None


def _collect_strings(val: JsonValue, out: list[str], *, limit: int = 80) -> None:
    if len(out) >= limit:
        return
    if isinstance(val, str):
        s = " ".join(val.strip().split())
        if s and s not in out:
            out.append(s)
    elif isinstance(val, list):
        for item in val:
            _collect_strings(item, out, limit=limit)
    elif isinstance(val, dict):
        for k, v in val.items():
            if k in ("text", "lines", "image_review", "ocr_text", "screen_text", "summary", "reason", "rows"):
                _collect_strings(v, out, limit=limit)


def _add_many_surfaces(target: set[str], values: object) -> bool:
    if not isinstance(values, list):
        return False
    added = False
    for val in values:
        added = _add_verified_surface(target, str(val or "")) or added
    return added


def _load_registry_sources_file(verified: set[str], src_path: Path) -> bool:
    if not src_path.is_file():
        return False
    added = False
    cfg_doc = load_source_config(src_path)
    for rec in reviewed_account_records(cfg_doc):
        for fld in ("canonical", "account_name"):
            val = rec.get(fld)
            if isinstance(val, str):
                added = _add_verified_surface(verified, val) or added
    overrides = cfg_doc.get("member_overrides")
    if isinstance(overrides, dict):
        for k_name, ov in overrides.items():
            added = _add_verified_surface(verified, str(k_name)) or added
            if isinstance(ov, dict):
                added = _add_verified_surface(verified, str(ov.get("canonical") or "")) or added
                added = _add_many_surfaces(verified, ov.get("aliases")) or added
    return added


def _load_registry_members_file(verified: set[str], reg_path: Path) -> bool:
    reg_doc = _read_json_value(reg_path)
    if not isinstance(reg_doc, dict) or reg_doc.get("status") == "unconfigured":
        return False
    members = reg_doc.get("members")
    if not isinstance(members, list):
        return False
    added = False
    for m_item in members:
        if isinstance(m_item, dict):
            added = _add_verified_surface(verified, str(m_item.get("canonical") or "")) or added
            added = _add_many_surfaces(verified, m_item.get("official_surfaces")) or added
            added = _add_many_surfaces(verified, m_item.get("aliases")) or added
    return added


def _load_registry_names(verified: set[str]) -> bool:
    try:
        prof = channel.profile()
        a = _load_registry_sources_file(verified, prof.asset_file("streamer_registry_sources"))
        b = _load_registry_members_file(verified, prof.asset_file("streamer_registry"))
        return a or b
    except Exception:  # noqa: BLE001 - private assets may be absent in OSS export
        return False


def _load_host_and_fans_names(verified: set[str]) -> bool:
    added = False
    try:
        prof = channel.profile()
        for nm in (prof.display_name, prof.host_speaker_label, prof.short_name, *prof.self_reference_aliases):
            added = _add_verified_surface(verified, str(nm or "")) or added
    except Exception:  # noqa: BLE001
        pass
    try:
        ch_text = channel.text()
        added = _add_verified_surface(verified, str(ch_text.get("fans_name") or "")) or added
        added = _add_many_surfaces(verified, ch_text.get("editor_nicknames")) or added
    except Exception:  # noqa: BLE001
        pass
    return added


def _load_session_and_collab_names(
    ctx: Ctx,
    verified: set[str],
    priority: set[str],
    sources: list[FamiliarSourceTag],
) -> None:
    sess_names: set[str] = set()
    try:
        for p_name in config.participant_names(ctx.session):
            if not config.unknown_participant(p_name):
                _add_verified_surface(sess_names, p_name)
    except Exception:  # noqa: BLE001
        pass
    if sess_names:
        verified.update(sess_names)
        priority.update(sess_names)
        sources.append("session_participants")

    rec_date = str(ctx.session.get("recording_date") or ctx.state.data.get("clip", {}).get("recording_date") or "")
    if not rec_date:
        return
    cg_raw = _read_json_value(ctx.clip_dir.parent.parent / "knowledge" / f"collab-guests-{rec_date}.json")
    if not isinstance(cg_raw, dict):
        return
    cg_names: set[str] = set()
    raw_guests = cg_raw.get("guests")
    _add_many_surfaces(cg_names, [g for g in raw_guests if isinstance(g, str)] if isinstance(raw_guests, list) else None)
    confirmed = cg_raw.get("confirmed")
    if isinstance(confirmed, dict):
        for g_name in confirmed:
            _add_verified_surface(cg_names, str(g_name))
    if cg_names:
        verified.update(cg_names)
        priority.update(cg_names)
        sources.append("collab_guests")


def _load_accepted_kg_names(verified: set[str]) -> bool:
    kg_added = False
    try:
        gc = graph_context.load_repo()
        if gc.graph is not None:
            for node in gc.graph.nodes.values():
                if node.status == "accepted" and node.kind in _KG_FAMILIAR_KINDS:
                    for surf in (*node.surfaces(), *gc.graph.names_of(node.id)):
                        kg_added = _add_verified_surface(verified, surf) or kg_added
    except Exception:  # noqa: BLE001
        pass
    return kg_added


def build_familiar_roster(
    ctx: Ctx | None,
    channel_config: ChannelComplianceConfig,
) -> FamiliarRoster:
    """Build 6-source verified familiar roster while strictly excluding KG ``candidate`` nodes."""
    verified: set[str] = set()
    priority: set[str] = set()
    sources: list[FamiliarSourceTag] = []

    host_names: set[str] = set()
    if _load_host_and_fans_names(host_names):
        verified.update(host_names)
        priority.update(host_names)
        sources.append("channel_host_fans")
    if ctx is not None:
        _load_session_and_collab_names(ctx, verified, priority, sources)
    if _load_registry_names(verified):
        sources.append("streamer_registry")
    if _load_accepted_kg_names(verified):
        sources.append("accepted_knowledge_graph")
    extra_names: set[str] = set()
    for extra in channel_config.extra_familiar_names:
        _add_verified_surface(extra_names, extra)
    if extra_names:
        verified.update(extra_names)
        priority.update(extra_names)
        sources.append("channel_compliance_extra")

    return FamiliarRoster(
        verified_names=frozenset(verified),
        sources_loaded=tuple(sources),
        priority_names=frozenset(priority),
    )


def _load_danmaku(clip_dir: Path) -> tuple[DanmakuLineInput, ...] | None:
    path = clip_dir / chat_window.LINES_FILE
    if not path.is_file():
        return None
    raw = _read_json_value(path)
    if not isinstance(raw, list):
        return None
    rows: list[DanmakuLineInput] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        t_raw, txt_raw = item.get("t_s"), item.get("text")
        if isinstance(t_raw, bool) or not isinstance(t_raw, (int, float)) or not math.isfinite(float(t_raw)):
            continue
        if not isinstance(txt_raw, str) or not txt_raw.strip():
            continue
        m_type, sender = item.get("type"), item.get("sender")
        rows.append(
            DanmakuLineInput(
                t_s=float(t_raw),
                text=txt_raw.strip(),
                msg_type=str(m_type) if isinstance(m_type, str) else None,
                sender=str(sender).strip() if isinstance(sender, str) and sender.strip() else None,
            )
        )
    return tuple(rows)


def _load_unsubtitled(clip_dir: Path) -> tuple[UnsubtitledSpanInput, ...]:
    raw = _read_json_value(clip_dir / "subs" / "unsubtitled.json")
    if not isinstance(raw, list):
        return ()
    spans: list[UnsubtitledSpanInput] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        s_raw, e_raw = item.get("start_s"), item.get("end_s")
        if isinstance(s_raw, bool) or isinstance(e_raw, bool) or not isinstance(s_raw, (int, float)) or not isinstance(e_raw, (int, float)):
            continue
        s_f, e_f = float(s_raw), float(e_raw)
        if math.isfinite(s_f) and math.isfinite(e_f) and 0.0 <= s_f <= e_f:
            spans.append(UnsubtitledSpanInput(s_f, e_f, str(item.get("text") or "").strip(), str(item.get("reason") or "").strip()))
    return tuple(spans)


def _load_existing_visual(clip_dir: Path) -> ExistingVisualTextInput:
    ocr_path, choose_path = clip_dir / "subs" / "_ocr_run.json", clip_dir / "cover" / "cand" / "choose.json"
    ocr_texts: list[str] = []
    cover_texts: list[str] = []
    if (ocr_doc := _read_json_value(ocr_path)) is not None:
        _collect_strings(ocr_doc, ocr_texts)
    if (choose_doc := _read_json_value(choose_path)) is not None:
        _collect_strings(choose_doc, cover_texts)
    return ExistingVisualTextInput(tuple(ocr_texts), tuple(cover_texts), ocr_path.is_file(), choose_path.is_file())


def load_compliance_scan_input(ctx: Ctx) -> ComplianceScanInput:
    """Pure read-only loader constructing ``ComplianceScanInput`` from persisted clip artifacts."""
    clip = ctx.state.data["clip"]
    clip_dir = ctx.clip_dir
    cid = str(clip.get("cid") or clip_dir.name)
    raw_kind = str(clip.get("kind") or "").strip()
    kind = cast(
        ClipKind,
        raw_kind if raw_kind in _VALID_CLIP_KINDS else (anomaly_sheet.kind_of(clip_dir, linked=step_io.linked_session(ctx.session)) or "talk"),
    )
    raw_start, raw_end = clip.get("start_ms"), clip.get("end_ms")
    start_ms = int(raw_start) if isinstance(raw_start, int) and not isinstance(raw_start, bool) else None
    end_ms = int(raw_end) if isinstance(raw_end, int) and not isinstance(raw_end, bool) else None
    zero_ms = state.bcut_source_zero_ms(clip)

    track = subtitle_track.read_track(clip_dir)
    read_aloud = chat_window.read_aloud_records(clip_dir, track)
    subtitles = tuple(
        SubtitleCueInput(
            cue_no=idx,
            start_s=float(cue["start_s"]),
            end_s=float(cue["end_s"]),
            text=str(cue["text"]),
            speaker=cue.get("speaker"),
            is_read_aloud=(idx in read_aloud),
            read_aloud_sender=(str(read_aloud[idx].get("sender") or "").strip() or None) if idx in read_aloud else None,
        )
        for idx, cue in enumerate(track, start=1)
    )
    clip_span_s = (end_ms - start_ms) / 1000.0 if (start_ms is not None and end_ms is not None and end_ms > start_ms) else 0.0
    duration_s = round(max(clip_span_s, max((c.end_s for c in subtitles), default=0.0)), 3)

    title_path = clip_dir / "title" / "title.txt"
    title_text = title_path.read_text(encoding="utf-8").strip() if title_path.is_file() else ""

    cover_lines: tuple[str, ...] = ()
    cands_raw = _read_json_value(clip_dir / "title" / "candidates.json")
    if isinstance(cands_raw, dict):
        raw_cl = cands_raw.get("cover_lines")
        shown = cover_blocks.shown_cover_lines(clip_dir, [str(x) for x in raw_cl] if isinstance(raw_cl, list) else [])
        cover_lines = tuple(s for x in shown if (s := x.strip()))

    desc_path = clip_dir / "pkg" / "description.txt"
    description_text = desc_path.read_text(encoding="utf-8").strip() if desc_path.is_file() else ""

    tags: tuple[str, ...] = ()
    tags_raw = _read_json_value(clip_dir / "tags" / "tags.json")
    if isinstance(tags_raw, dict) and isinstance(tags_raw.get("final_tags"), list):
        tags = tuple(s for x in cast(list[JsonValue], tags_raw["final_tags"]) if isinstance(x, str) and (s := x.strip()))

    surrounding: SurroundingContextWindow | None = None
    bcut_raw = str(clip.get("mac_bcut_srt") or "").strip()
    if bcut_raw and start_ms is not None and end_ms is not None and end_ms > start_ms and Path(bcut_raw).is_file():
        try:
            parsed = srt_text.parse_srt(Path(bcut_raw).read_text(encoding="utf-8"))
            surrounding = extract_surrounding_window(
                [(float(c["start_s"]), float(c["end_s"]), str(c["text"])) for c in parsed],
                start_ms=start_ms,
                end_ms=end_ms,
                bcut_source_zero_ms=zero_ms,
            )
        except (OSError, ValueError):
            surrounding = None

    ch_cfg = channel.compliance_config()
    return ComplianceScanInput(
        cid=cid,
        kind=kind,
        duration_s=duration_s,
        start_ms=start_ms,
        end_ms=end_ms,
        bcut_source_zero_ms=zero_ms,
        title_text=title_text,
        cover_lines=cover_lines,
        description_text=description_text,
        tags=tags,
        subtitles=subtitles,
        danmaku=_load_danmaku(clip_dir),
        unsubtitled_spans=_load_unsubtitled(clip_dir),
        surrounding_context=surrounding,
        existing_visual=_load_existing_visual(clip_dir),
        familiar_roster=build_familiar_roster(ctx, ch_cfg),
        channel_config=ch_cfg,
    )


def _persist_result(ctx: Ctx, result: ComplianceResult) -> None:
    step_io._write_atomic(
        ctx.clip_dir / RESULT_RELPATH,
        json.dumps(serialize_compliance_result(result), ensure_ascii=False, indent=2) + "\n",
    )
    with ctx.state.lock:
        ctx.state.data["compliance"] = build_state_summary(result, result_relpath=RESULT_RELPATH)
        ctx.state.save()


def _try_load_cached_result(clip_dir: Path, expected_digest: str) -> ComplianceResult | None:
    path = clip_dir / RESULT_RELPATH
    if not path.is_file():
        return None
    try:
        saved = deserialize_compliance_result(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return saved if saved.input_digest == expected_digest and saved.decision != ComplianceDecision.INCOMPLETE_SUSPENDED else None


def _findings_brief(findings: Sequence[ComplianceFinding]) -> str:
    return "；".join(f"[{f.start_s:.1f}s–{f.end_s:.1f}s] {f.reason_code.value}：{f.reason[:80]}" for f in findings)


def run_step8_compliance_guard(
    ctx: Ctx,
    *,
    backend: ComplianceSemanticBackend | None = None,
) -> tuple[StepOutcome | None, list[str]]:
    """Step 8 authoritative read-only compliance guard with digest-keyed idempotent reuse."""
    scan_input = load_compliance_scan_input(ctx)
    digest = compute_input_digest(scan_input)
    cached = _try_load_cached_result(ctx.clip_dir, digest)
    if cached is not None:
        with ctx.state.lock:
            ctx.state.data["compliance"] = build_state_summary(cached, result_relpath=RESULT_RELPATH)
            ctx.state.save()
        if cached.decision == ComplianceDecision.BLOCK_HIGH:
            return step_io._fail(PipelineStopCode.COMPLIANCE_HIGH_RISK.value, f"合规风险扫描命中高危红线（缓存摘要 {digest[:12]}）：{_findings_brief(cached.findings)}"), []
        return None, [f"合规风险扫描：复用同摘要回执 {digest[:12]}（{cached.decision.value}，{len(cached.findings)} 条）"]

    cpa_calls: list[CpaEvent] = []
    eff_backend: ComplianceSemanticBackend = backend if backend is not None else CpaComplianceSemanticBackend(ctx, cpa_calls)
    last_suspend_cause: str | None = None
    last_failure_reason = ""

    class _CapturingBackend:
        def evaluate(self, inp: ComplianceScanInput) -> SemanticBackendOutcome:
            nonlocal last_suspend_cause, last_failure_reason
            out = eff_backend.evaluate(inp)
            last_suspend_cause, last_failure_reason = out.suspend_cause, out.failure_reason
            return out

    result = evaluate_compliance(scan_input, backend=_CapturingBackend())
    _persist_result(ctx, result)

    if result.decision == ComplianceDecision.BLOCK_HIGH:
        return step_io._fail(PipelineStopCode.COMPLIANCE_HIGH_RISK.value, f"合规风险扫描命中高危红线：{_findings_brief(result.findings)}", cpa=cpa_calls), []
    if result.decision == ComplianceDecision.INCOMPLETE_SUSPENDED:
        detail = last_failure_reason or "合规语义评估未完成"
        if last_suspend_cause and last_suspend_cause in pfc.WAITING_KINDS:
            return suspend.outcome(ctx, "package", last_suspend_cause, detail, cpa=cpa_calls), []
        return step_io._fail(PipelineStopCode.COMPLIANCE_SCAN_INCOMPLETE.value, f"合规风险扫描未完成：{detail}", cpa=cpa_calls), []
    note = (
        f"合规风险扫描：{result.decision.value}（{len(result.findings)} 条中危告警，已写入 {RESULT_RELPATH}）"
        if result.findings
        else f"合规风险扫描：PASS（摘要 {digest[:12]}）"
    )
    return None, [note]


def anomaly_compliance_section(clip_dir: Path) -> str:
    """Step 9A projection: Markdown compliance section for ``pkg/ANOMALY.md``."""
    path = clip_dir / RESULT_RELPATH
    if not path.is_file():
        return ""
    try:
        return deserialize_compliance_result(path.read_text(encoding="utf-8")).review_projections.anomaly_markdown
    except (OSError, ValueError):
        return ""


def write_review_compliance_section(clip_dir: Path, review_md_path: Path) -> None:
    """Step 9B projection: idempotently inject WARN_MEDIUM section (or clean stale one on PASS)."""
    path = clip_dir / RESULT_RELPATH
    if not path.is_file() or not review_md_path.is_file():
        return
    try:
        section_md = deserialize_compliance_result(path.read_text(encoding="utf-8")).review_projections.review_markdown
    except (OSError, ValueError):
        return
    before = review_md_path.read_text(encoding="utf-8")
    if not section_md.strip() and not any(ln.strip() == REVIEW_COMPLIANCE_HEADING for ln in before.splitlines()):
        return
    updated = inject_review_compliance_section(before, section_md)
    if updated != before:
        step_io._write_atomic(review_md_path, updated)


def _member_cover_lines(member_path: Path) -> tuple[str, ...] | None:
    doc = _read_json_value(member_path)
    if not isinstance(doc, dict) or not isinstance(doc.get("cover_claims"), dict):
        return None
    raw_lines = cast(dict[str, JsonValue], doc["cover_claims"]).get("lines")
    if not isinstance(raw_lines, list):
        return None
    return tuple(s for x in raw_lines if isinstance(x, str) and (s := x.strip()))


def _tags_set(path: Path) -> tuple[str, ...] | None:
    doc = _read_json_value(path)
    if not isinstance(doc, dict) or not isinstance(doc.get("final_tags"), list):
        return None
    return tuple(sorted({s for x in cast(list[JsonValue], doc["final_tags"]) if isinstance(x, str) and (s := x.strip())}))


def _record_tags_parity(record_path: Path, expected_tags: tuple[str, ...]) -> bool:
    doc = _read_json_value(record_path)
    if not isinstance(doc, dict):
        return False
    upload_tags = doc.get("upload_tags")
    if upload_tags is None:
        return True
    if not isinstance(upload_tags, dict):
        return False
    raw_tags = upload_tags.get("final_tags")
    if not isinstance(raw_tags, list):
        return False
    actual = tuple(sorted({s for x in raw_tags if isinstance(x, str) and (s := x.strip())}))
    return actual == expected_tags


def _check_fmr_bundle_parity(
    package_dir: Path,
    src_srt: Path,
    src_spk: Path,
    expected_title: str,
    expected_cover: tuple[str, ...],
    expected_tags: tuple[str, ...],
) -> bool:
    if not package_dir.is_dir():
        return False
    slug = package_dir.name
    fmr_srt = package_dir / f"{slug}.srt"
    if not fmr_srt.is_file() or fmr_srt.read_bytes() != src_srt.read_bytes():
        return False
    fmr_title = package_dir / f"{slug}.title.txt"
    if not fmr_title.is_file() or fmr_title.read_text(encoding="utf-8").strip() != expected_title:
        return False
    fmr_spk = package_dir / f"{slug}.speaker.srt"
    if fmr_spk.is_file() and src_spk.is_file() and fmr_spk.read_bytes() != src_spk.read_bytes():
        return False
    fmr_member = package_dir / f"{slug}.member.json"
    if fmr_member.is_file() and _member_cover_lines(fmr_member) != expected_cover:
        return False
    fmr_record = package_dir / f"{slug}.record.json"
    return not fmr_record.is_file() or _record_tags_parity(fmr_record, expected_tags)


def _check_pkg_parity(clip_dir: Path, package_dir: Path, current: ComplianceScanInput) -> bool:
    pkg = clip_dir / "pkg"
    src_srt, pkg_srt = clip_dir / "subs" / "final.srt", pkg / "final.srt"
    if not src_srt.is_file() or not pkg_srt.is_file() or src_srt.read_bytes() != pkg_srt.read_bytes():
        return False
    src_title, pkg_title = clip_dir / "title" / "title.txt", pkg / "title.txt"
    if not src_title.is_file() or not pkg_title.is_file():
        return False
    expected_title = src_title.read_text(encoding="utf-8").strip()
    if pkg_title.read_text(encoding="utf-8").strip() != expected_title:
        return False
    src_spk, pkg_spk = clip_dir / "speaker" / "speaker.srt", pkg / "speaker.srt"
    if src_spk.is_file() and (not pkg_spk.is_file() or src_spk.read_bytes() != pkg_spk.read_bytes()):
        return False
    expected_tags = tuple(sorted({t.strip() for t in current.tags if t.strip()}))
    src_tags, pkg_tags = clip_dir / "tags" / "tags.json", pkg / "tags.json"
    if src_tags.is_file() and (not pkg_tags.is_file() or _tags_set(pkg_tags) != expected_tags):
        return False
    expected_cover = tuple(s for x in current.cover_lines if (s := x.strip()))
    member_path = pkg / f"{current.cid}.member.json"
    if member_path.is_file() and _member_cover_lines(member_path) != expected_cover:
        return False
    return _check_fmr_bundle_parity(package_dir, src_srt, src_spk, expected_title, expected_cover, expected_tags)


def verify_upload_compliance(
    clip_dir: Path,
    package_dir: Path,
    *,
    current_scan_input: ComplianceScanInput,
) -> PipelineStopCode:
    """P10 Step 10 defense-in-depth upload verification (receipt + digest + source/pkg parity)."""
    res_path = clip_dir / RESULT_RELPATH
    if not res_path.is_file():
        return PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    try:
        saved = deserialize_compliance_result(res_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED

    if saved.decision == ComplianceDecision.BLOCK_HIGH or any(f.severity == FindingSeverity.HIGH for f in saved.findings):
        return PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED
    if saved.observation_receipt.evaluation_tier == "deterministic_only":
        return PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    return decide_upload_compliance_algebra(
        receipt_valid=True,
        saved_decision=saved.decision,
        digest_matches=(saved.input_digest == compute_input_digest(current_scan_input)),
        pkg_parity_ok=_check_pkg_parity(clip_dir, package_dir, current_scan_input),
    )


def check_step10_compliance(ctx: Ctx, package_dir: Path) -> None:
    """Step 10 upload gate raising ``step10_check.Stop`` on blocked or unverified compliance state."""
    current = load_compliance_scan_input(ctx)
    code = verify_upload_compliance(ctx.clip_dir, package_dir, current_scan_input=current)
    if code == PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED:
        step10_check.stop(code.value, "上传前合规纵深复核：本片合规回执为高危阻断（BLOCK_HIGH），严禁上传")
    if code == PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED:
        step10_check.stop(
            code.value,
            "上传前合规纵深复核：缺少有效合规回执，或打包/复审后字幕、标题、封面字、标签或封存包内容与已扫摘要不一致，重跑第 8 步核验前不发",
        )
