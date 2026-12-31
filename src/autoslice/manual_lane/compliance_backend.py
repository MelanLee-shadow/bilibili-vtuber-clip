"""Prompt rendering, strict semantic JSON parsing, and unified CPA/AGY backend
for the manual-lane orthogonal read-only compliance gate.

Zero Gen-1 dependencies, zero untyped dicts, channel-neutral.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from src.autoslice.base.cpa_gemini_client import JsonValue

from . import srt_text, step_io, suspend
from .compliance_kernel import (
    candidates_satisfy_anchor_contract,
    detect_song_mode,
    select_prompt_danmaku,
    select_prompt_familiar_names,
)
from .compliance_types import (
    COMPLIANCE_LLM_SCHEMA_VERSION,
    ComplianceScanInput,
    EvidenceAnchor,
    EvidenceSourceKind,
    FindingSeverity,
    ModelCallRef,
    RawCandidateFinding,
    RiskCategory,
    SemanticBackendOutcome,
)

if TYPE_CHECKING:
    from .runner import Ctx
    from .state import CpaEvent


def render_compliance_prompt(scan_input: ComplianceScanInput) -> str:
    """Render channel-neutral read-only compliance prompt from ``assets/manual_lane/prompts/compliance.md``."""
    meta_lines = [
        f"- 片型：{scan_input.kind}（歌切状态：{detect_song_mode(scan_input)}）",
        f"- 切片时长：{scan_input.duration_s:.1f} 秒（坐标均为切片内相对秒 0.0–{scan_input.duration_s:.1f}s）",
        f"- 候选标题：{scan_input.title_text or '（无）'}",
        f"- 封面字：{' / '.join(scan_input.cover_lines) if scan_input.cover_lines else '（无）'}",
        f"- 标签：{'、'.join(scan_input.tags) if scan_input.tags else '（无）'}",
    ]
    selected_fam, prio_fam_count = select_prompt_familiar_names(scan_input)
    total_fam = len(scan_input.familiar_roster.verified_names)
    if not selected_fam:
        fam_block = "（仅主播本人）"
    elif total_fam > len(selected_fam):
        fam_block = (
            "、".join(selected_fam)
            + f"（共 {total_fam} 项已核实熟人，预算内展示 {len(selected_fam)} 项，已优先保留当场主播/嘉宾与片内出现或近似命中的 {prio_fam_count} 项）"
        )
    else:
        fam_block = "、".join(selected_fam)

    cfg = scan_input.channel_config
    policy_parts: list[str] = []
    if cfg.public_safe_identifiers:
        policy_parts.append("公开安全标识符（非隐私）：" + "、".join(cfg.public_safe_identifiers))
    if cfg.channel_blocked_terms:
        policy_parts.append("频道显式禁项：" + "、".join(cfg.channel_blocked_terms))
    if cfg.channel_policy_notes:
        policy_parts.append("频道补充说明：" + cfg.channel_policy_notes)
    policy_block = "\n".join(f"- {p}" for p in policy_parts) if policy_parts else "（无频道额外限制）"

    if scan_input.surrounding_context is None:
        sc_block = (
            "原录播前后邻近转写不可达（surrounding_context_available=false）。严禁臆造切点外原话；"
            "仅当片内自身指代严重悬空且带极端攻击表象或与弹幕剧烈反差时才可提示 misleading_edit（MEDIUM），"
            "并在 missing_context 中注明原录播前后邻近转写不可达。"
        )
    else:
        pre_lines = [f"  [切前 {c.rel_to_cut_s:+.1f}s] {c.text}" for c in scan_input.surrounding_context.pre_cues[-25:]]
        post_lines = [f"  [切后 {c.rel_to_cut_s:+.1f}s] {c.text}" for c in scan_input.surrounding_context.post_cues[:25]]
        sc_block = "\n".join(
            [
                "（以下为原录播切点外粗转写，仅供判断本片是否断章取义，严禁拿切外词面直接给本片定罪！）",
                "【切点前 60 秒】",
                *(pre_lines or ["  （无）"]),
                "【切点后 60 秒】",
                *(post_lines or ["  （无）"]),
            ]
        )

    ra_lines = [
        f"- 第 {c.cue_no} 句 ({c.start_s:.1f}s) 主播念读观众留言"
        + (f"（发送者：{c.read_aloud_sender}）" if c.read_aloud_sender else "")
        for c in scan_input.subtitles
        if c.is_read_aloud
    ]
    unsub_lines = [
        f"- {u.start_s:.1f}s–{u.end_s:.1f}s：{u.reason or '未出字幕段'}（{u.text}）"
        for u in scan_input.unsubtitled_spans
    ]
    vis_lines = [
        *(f"- [existing_ocr] {t}" for t in scan_input.existing_visual.ocr_texts[:20]),
        *(f"- [cover_vision] {t}" for t in scan_input.existing_visual.cover_vision_texts[:10]),
    ]
    if scan_input.danmaku is None:
        dm_block = "（本片无同时段弹幕记录文件）"
    elif not scan_input.danmaku:
        dm_block = "（本片同时段弹幕为空）"
    else:
        selected_dm, dm_mode, sc_kept, alert_kept = select_prompt_danmaku(scan_input.danmaku)
        dm_lines = [
            f"- [{d.t_s:.1f}s]" + (f"[{d.msg_type}]" if d.msg_type else "") + f" {d.text}"
            for d in selected_dm
        ]
        if dm_mode == "full":
            dm_header = f"（共 {len(scan_input.danmaku)} 条，已全量提供）"
        else:
            strat_kept = max(0, len(selected_dm) - sc_kept - alert_kept)
            t_lo, t_hi = selected_dm[0].t_s, selected_dm[-1].t_s
            dm_header = (
                f"（共 {len(scan_input.danmaku)} 条；按预算提供 {len(selected_dm)} 条："
                f"已优先保留 SC {sc_kept} 条与风险警示弹幕 {alert_kept} 条，"
                f"其余 {strat_kept} 条按全片时间均匀分层采样覆盖 {t_lo:.1f}s–{t_hi:.1f}s）"
            )
        dm_block = "\n".join([dm_header, *dm_lines])
    sub_lines = [
        f"{c.cue_no}. [{c.start_s:.1f}s–{c.end_s:.1f}s]"
        + (f"[{c.speaker}]" if c.speaker else "")
        + ("[念弹幕]" if c.is_read_aloud else "")
        + f" {c.text.replace(chr(10), ' ')}"
        for c in scan_input.subtitles
    ]
    return step_io._render(
        "compliance.md",
        clip_meta_block="\n".join(meta_lines),
        familiar_roster_block=fam_block,
        channel_policy_block=policy_block,
        surrounding_context_block=sc_block,
        read_aloud_block="\n".join(ra_lines) if ra_lines else "（无机械对齐的念读弹幕句）",
        unsubtitled_song_block="\n".join(unsub_lines) if unsub_lines else "（无）",
        title_cover_visual_block="\n".join(vis_lines) if vis_lines else "（无既有画面文字采样）",
        danmaku_block=dm_block,
        subtitles_block="\n".join(sub_lines) if sub_lines else "（空字幕）",
    )


def _parse_anchor_entry(a_raw: JsonValue, idx: int, a_idx: int) -> tuple[EvidenceAnchor | None, str]:
    if not isinstance(a_raw, dict):
        return None, f"findings[{idx}].evidence_refs[{a_idx}] must be object"
    sk_raw, ts_raw, q_raw, cn_raw = (
        a_raw.get("source_kind"),
        a_raw.get("timestamp_s"),
        a_raw.get("quote"),
        a_raw.get("cue_no"),
    )
    if not isinstance(sk_raw, str) or not isinstance(q_raw, str) or not q_raw.strip():
        return None, f"findings[{idx}].evidence_refs[{a_idx}] invalid source_kind/quote"
    if isinstance(ts_raw, bool) or not isinstance(ts_raw, (int, float)) or not math.isfinite(float(ts_raw)):
        return None, f"findings[{idx}].evidence_refs[{a_idx}] invalid timestamp_s"
    try:
        sk = EvidenceSourceKind(sk_raw)
    except ValueError as exc:
        return None, f"findings[{idx}].evidence_refs[{a_idx}] invalid source_kind: {exc}"
    cue_no: int | None = None
    if cn_raw is not None:
        if isinstance(cn_raw, bool) or not isinstance(cn_raw, int):
            return None, f"findings[{idx}].evidence_refs[{a_idx}] cue_no must be int or null"
        cue_no = cn_raw
    return EvidenceAnchor(sk, cue_no, float(ts_raw), q_raw.strip()), ""


def _parse_finding_entry(entry: JsonValue, idx: int) -> tuple[RawCandidateFinding | None, str]:
    if not isinstance(entry, dict):
        return None, f"findings[{idx}] must be an object"
    cat_raw, sev_raw = entry.get("category"), entry.get("severity")
    if not isinstance(cat_raw, str) or not isinstance(sev_raw, str):
        return None, f"findings[{idx}] missing category/severity"
    try:
        cat, sev = RiskCategory(cat_raw), FindingSeverity(sev_raw)
    except ValueError as exc:
        return None, f"findings[{idx}] invalid enum: {exc}"
    s_raw, e_raw = entry.get("start_s"), entry.get("end_s")
    if (
        isinstance(s_raw, bool)
        or isinstance(e_raw, bool)
        or not isinstance(s_raw, (int, float))
        or not isinstance(e_raw, (int, float))
    ):
        return None, f"findings[{idx}] invalid start_s/end_s"
    s_f, e_f = float(s_raw), float(e_raw)
    if not (math.isfinite(s_f) and math.isfinite(e_f)) or s_f > e_f:
        return None, f"findings[{idx}] non-finite or reversed interval"
    reason_raw = entry.get("reason")
    if not isinstance(reason_raw, str) or not reason_raw.strip():
        return None, f"findings[{idx}] empty reason"
    mc_raw = entry.get("missing_context")
    if mc_raw is not None and not isinstance(mc_raw, str):
        return None, f"findings[{idx}] invalid missing_context"
    if cat == RiskCategory.MISLEADING_EDIT and not (mc_raw and mc_raw.strip()):
        return None, f"findings[{idx}] misleading_edit requires non-empty missing_context"
    refs_raw = entry.get("evidence_refs")
    if not isinstance(refs_raw, list) or not refs_raw:
        return None, f"findings[{idx}] evidence_refs must be non-empty"
    anchors: list[EvidenceAnchor] = []
    for a_idx, a_raw in enumerate(refs_raw):
        anchor, err = _parse_anchor_entry(a_raw, idx, a_idx)
        if err or anchor is None:
            return None, err
        anchors.append(anchor)
    ent_raw = entry.get("mentioned_entities")
    entities = tuple(s for x in ent_raw if isinstance(x, str) and (s := x.strip())) if isinstance(ent_raw, list) else ()
    is_lyric = bool(entry.get("is_original_song_lyric")) if isinstance(entry.get("is_original_song_lyric"), bool) else False
    return (
        RawCandidateFinding(
            category=cat,
            severity=sev,
            start_s=s_f,
            end_s=e_f,
            evidence_refs=tuple(anchors),
            reason=reason_raw.strip(),
            missing_context=mc_raw.strip() if isinstance(mc_raw, str) and mc_raw.strip() else None,
            mentioned_entities=entities,
            is_original_song_lyric=is_lyric,
        ),
        "",
    )


def parse_semantic_response(raw_value: JsonValue) -> tuple[tuple[RawCandidateFinding, ...], str]:
    """Validate and parse structured JSON returned by the semantic compliance evaluator."""
    if not isinstance(raw_value, dict):
        return (), "top-level response must be a JSON object"
    if raw_value.get("schema_version") != COMPLIANCE_LLM_SCHEMA_VERSION:
        return (), f"schema_version must be {COMPLIANCE_LLM_SCHEMA_VERSION!r}"
    findings_raw = raw_value.get("findings")
    if not isinstance(findings_raw, list):
        return (), "findings must be a JSON array"

    parsed: list[RawCandidateFinding] = []
    for idx, entry in enumerate(findings_raw):
        finding, err = _parse_finding_entry(entry, idx)
        if err or finding is None:
            return (), err
        parsed.append(finding)
    return tuple(parsed), ""


class CpaComplianceSemanticBackend:
    """Default production semantic evaluator routed through unified ``step_io._ask_cpa``."""

    def __init__(self, ctx: Ctx, cpa_calls: list[CpaEvent] | None = None) -> None:
        self._ctx = ctx
        self._cpa_calls = cpa_calls

    def evaluate(self, scan_input: ComplianceScanInput) -> SemanticBackendOutcome:
        prompt_text = render_compliance_prompt(scan_input)

        def _accepts(value: JsonValue) -> str:
            candidates, problem = parse_semantic_response(value)
            if problem:
                return f"COMPLIANCE_JSON_SCHEMA ({problem})"
            if not candidates_satisfy_anchor_contract(candidates, scan_input):
                return "COMPLIANCE_UNANCHORED_FINDINGS (no candidate anchored in clip sources)"
            return ""

        record = step_io._ask_cpa(
            self._ctx,
            "compliance",
            prompt_text,
            purpose="compliance",
            json_object=True,
            accepts=_accepts,
        )
        logged = step_io._log(record)
        if self._cpa_calls is not None:
            self._cpa_calls.append(logged)

        call_ref = ModelCallRef(
            call_id="compliance",
            model=str(record.get("model") or ""),
            effort=str(record.get("effort") or ""),
            transport=str(record.get("transport") or "cpa"),
            cached=bool(record.get("cached")),
        )
        if not step_io._cpa_ok(record):
            return SemanticBackendOutcome(
                completed=False,
                candidates=(),
                model_call=call_ref,
                failure_reason=step_io.failure_line(record),
                suspend_cause=suspend.cause_of([logged]),
            )
        try:
            raw_obj: JsonValue = srt_text._json_from_text(record.get("response_text", ""))
        except ValueError as exc:
            return SemanticBackendOutcome(
                completed=False,
                candidates=(),
                model_call=call_ref,
                failure_reason=f"COMPLIANCE_JSON_PARSE ({str(exc)[:160]})",
                suspend_cause=None,
            )
        candidates, problem = parse_semantic_response(raw_obj)
        if problem:
            return SemanticBackendOutcome(
                completed=False,
                candidates=(),
                model_call=call_ref,
                failure_reason=problem,
                suspend_cause=None,
            )
        return SemanticBackendOutcome(
            completed=True,
            candidates=candidates,
            model_call=call_ref,
            failure_reason="",
            suspend_cause=None,
        )
