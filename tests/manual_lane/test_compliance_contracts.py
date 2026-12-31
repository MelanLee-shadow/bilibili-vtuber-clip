"""Pure contract-gate Hypothesis property tests for ``compliance_kernel`` and ``compliance_codec``.

Zero disk I/O, zero subprocesses, zero network calls — dedicated to fast, exhaustive
``@icontract`` + ``@given`` verification under ``contract-gate verify``.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

try:
    import hypothesis.strategies as st
    from hypothesis import given, settings

    _HAS_HYPOTHESIS = True
except ImportError:  # pragma: no cover
    _HAS_HYPOTHESIS = False

    class _StStub:
        def __getattr__(self, _name: str) -> _StStub:
            return self

        def __call__(self, *_a: object, **_k: object) -> _StStub:
            return self

        def __or__(self, _other: object) -> _StStub:
            return self

    st = _StStub()  # type: ignore[assignment]

    def given(*_a: object, **_k: object):  # type: ignore[misc]
        return pytest.mark.skip(reason="hypothesis not installed")

    def settings(*_a: object, **_k: object):  # type: ignore[misc]
        return lambda fn: fn


from src.autoslice.manual_lane import compliance_codec as cc
from src.autoslice.manual_lane import compliance_detectors as cd
from src.autoslice.manual_lane import compliance_kernel as ck
from src.autoslice.manual_lane import compliance_types as ct


def _valid_cn_id(prefix17: str = "11010519950615231") -> str:
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    chars = "10X98765432"
    return prefix17 + chars[sum(int(c) * w for c, w in zip(prefix17, weights, strict=True)) % 11]


def _valid_luhn_card(prefix15: str = "622202123456789") -> str:
    for d in range(10):
        cand = prefix15 + str(d)
        total = 0
        for idx, ch in enumerate(reversed(cand)):
            val = int(ch)
            if idx % 2 == 1:
                val *= 2
                if val > 9:
                    val -= 9
            total += val
        if total % 10 == 0:
            return cand
    raise AssertionError("unreachable")


class _StubBackend:
    def __init__(self, outcome: ct.SemanticBackendOutcome) -> None:
        self.outcome = outcome

    def evaluate(self, scan_input: ct.ComplianceScanInput) -> ct.SemanticBackendOutcome:
        return self.outcome


def _sample_input(**overrides: object) -> ct.ComplianceScanInput:
    defaults: dict[str, object] = {
        "cid": "clip_contract_01",
        "kind": "talk",
        "duration_s": 60.0,
        "start_ms": 120_000,
        "end_ms": 180_000,
        "bcut_source_zero_ms": 0,
        "title_text": "【主播甲】日常联机水友赛切片",
        "cover_lines": ("水友赛下饭名场面", "队友还在泉水"),
        "description_text": "",
        "tags": ("游戏", "日常"),
        "subtitles": (
            ct.SubtitleCueInput(1, 0.0, 4.0, "欢迎大家来到今天的水友赛", speaker="主播甲"),
            ct.SubtitleCueInput(2, 5.0, 9.5, "队友在泉水买装备买太慢了哈哈", speaker="联动乙"),
            ct.SubtitleCueInput(3, 12.0, 16.0, "房间密码是 88481234 快来进房", speaker="主播甲"),
        ),
        "danmaku": (
            ct.DanmakuLineInput(2.0, "前排围观哈哈", None, None),
            ct.DanmakuLineInput(6.0, "队友笑死我了", None, None),
        ),
        "unsubtitled_spans": (),
        "surrounding_context": ct.SurroundingContextWindow(
            pre_cues=(ct.SurroundingCueInput(110_000, 115_000, -5.0, "准备开下一把水友赛"),),
            post_cues=(ct.SurroundingCueInput(182_000, 188_000, 2.0, "这把打完我们看结算"),),
        ),
        "existing_visual": ct.ExistingVisualTextInput(
            ocr_texts=("自定义房间大厅",),
            cover_vision_texts=("主播大笑",),
            ocr_artifact_present=True,
            cover_artifact_present=True,
        ),
        "familiar_roster": ct.FamiliarRoster(
            verified_names=frozenset({"主播甲", "联动乙", "collab_b"}),
            sources_loaded=("channel_host_fans", "streamer_registry"),
        ),
        "channel_config": ct.ChannelComplianceConfig(
            extra_familiar_names=(),
            public_safe_identifiers=("88481234", "21456789"),
            channel_blocked_terms=(),
            channel_policy_notes="",
        ),
    }
    defaults.update(overrides)
    return ct.ComplianceScanInput(**defaults)  # type: ignore[arg-type]


@settings(max_examples=40, deadline=None)
@given(text=st.text(max_size=40))
def test_contract_normalize_entity_key_idempotent(text: str) -> None:
    once = ck.normalize_entity_key(text)
    assert ck.normalize_entity_key(once) == once
    assert once == once.casefold()


@settings(max_examples=30, deadline=None)
@given(
    names=st.lists(st.text(max_size=12), max_size=6),
    safe_ids=st.lists(st.text(max_size=12), max_size=6),
    blocked=st.lists(st.text(max_size=12), max_size=6),
    notes=st.text(max_size=30),
)
def test_contract_parse_channel_compliance_config(
    names: list[str],
    safe_ids: list[str],
    blocked: list[str],
    notes: str,
) -> None:
    cfg = ck.parse_channel_compliance_config(
        {
            "extra_familiar_names": names,
            "public_safe_identifiers": safe_ids,
            "channel_blocked_terms": blocked,
            "channel_policy_notes": notes,
        }
    )
    assert all(x.strip() == x and x for x in cfg.extra_familiar_names)
    assert all(x.strip() == x and x for x in cfg.public_safe_identifiers)
    assert all(x.strip() == x and x for x in cfg.channel_blocked_terms)
    assert cfg.channel_policy_notes == notes.strip()
    assert ck.parse_channel_compliance_config(None) == ct.ChannelComplianceConfig()


@settings(max_examples=30, deadline=None)
@given(
    desc=st.text(max_size=40),
    title_suffix=st.text(min_size=1, max_size=10).filter(lambda s: bool(s.strip())),
)
def test_contract_compute_input_digest(desc: str, title_suffix: str) -> None:
    base = _sample_input(description_text="")
    d0 = ck.compute_input_digest(base)
    assert re.fullmatch(r"[0-9a-f]{64}", d0) is not None
    assert ck.compute_input_digest(replace(base, description_text=desc, cid="other_cid")) == d0
    assert ck.compute_input_digest(replace(base, title_text=base.title_text + title_suffix)) != d0


@settings(max_examples=40, deadline=None)
@given(
    start_ms=st.integers(min_value=0, max_value=7_200_000),
    dur_ms=st.integers(min_value=1_000, max_value=300_000),
    k1=st.integers(min_value=0, max_value=300_000),
    k2=st.integers(min_value=0, max_value=300_000),
)
def test_contract_map_rel_s_to_source_ms(start_ms: int, dur_ms: int, k1: int, k2: int) -> None:
    assert ck.map_rel_s_to_source_ms(5.0, None) is None
    t1_ms, t2_ms = sorted((min(k1, dur_ms), min(k2, dur_ms)))
    m1 = ck.map_rel_s_to_source_ms(t1_ms / 1000.0, start_ms)
    m2 = ck.map_rel_s_to_source_ms(t2_ms / 1000.0, start_ms)
    assert m1 is not None and m2 is not None
    assert start_ms <= m1 <= m2 <= start_ms + dur_ms


@settings(max_examples=30, deadline=None)
@given(
    zero_ms=st.integers(min_value=-50_000, max_value=7_200_000),
    offset_ms=st.integers(min_value=100_000, max_value=300_000),
    dur_ms=st.integers(min_value=10_000, max_value=120_000),
)
def test_contract_extract_surrounding_window(zero_ms: int, offset_ms: int, dur_ms: int) -> None:
    start_ms = max(100_000, zero_ms + offset_ms)
    end_ms = start_ms + dur_ms
    local_start_s = (start_ms - zero_ms) / 1000.0
    local_end_s = (end_ms - zero_ms) / 1000.0
    raw_cues = [
        (local_start_s - 15.0, local_start_s - 10.0, "切前铺垫台词"),
        (local_start_s + 2.0, local_start_s + 8.0, "片内台词不应入窗"),
        (local_end_s + 5.0, local_end_s + 12.0, "切后收尾台词"),
    ]
    win = ck.extract_surrounding_window(raw_cues, start_ms=start_ms, end_ms=end_ms, bcut_source_zero_ms=zero_ms)
    assert len(win.pre_cues) == 1 and win.pre_cues[0].rel_to_cut_s <= 0.0
    assert len(win.post_cues) == 1 and win.post_cues[0].rel_to_cut_s >= 0.0


@settings(max_examples=30, deadline=None)
@given(
    cat=st.sampled_from(list(ct.RiskCategory)),
    sev=st.sampled_from(list(ct.FindingSeverity)),
    kind=st.sampled_from(["talk", "collab", "watching", "song"]),
)
def test_contract_reason_code_floor_and_song_mode(
    cat: ct.RiskCategory,
    sev: ct.FindingSeverity,
    kind: ct.ClipKind,
) -> None:
    code = ck.reason_code_for_category(cat)
    assert code.value.startswith("COMPLIANCE_")
    floored = ck.enforce_severity_floor(cat, sev)
    if cat in (ct.RiskCategory.PRIVACY_LEAK, ct.RiskCategory.POLITICAL_ILLEGAL):
        assert floored == ct.FindingSeverity.HIGH
    else:
        assert floored == sev
    sm = ck.detect_song_mode(_sample_input(kind=kind))
    assert (kind == "song" and sm == "dedicated_song") or (kind != "song" and sm in ("none", "in_talk_singing"))


@settings(max_examples=30, deadline=None)
@given(
    cat=st.sampled_from(list(ct.RiskCategory)),
    sev=st.sampled_from(list(ct.FindingSeverity)),
    e1=st.frozensets(st.sampled_from(["collab_b", "联动乙", "搭档丁"]), max_size=2),
    e2_extra=st.frozensets(st.sampled_from(["collab_b", "联动乙", "外人丙"]), max_size=2),
    mentioned=st.lists(st.sampled_from(["collab_b", "联动乙", "外人丙"]), min_size=1, max_size=2),
)
def test_contract_familiar_exemption_and_anchor_filter(
    cat: ct.RiskCategory,
    sev: ct.FindingSeverity,
    e1: frozenset[str],
    e2_extra: frozenset[str],
    mentioned: list[str],
) -> None:
    roster1 = ct.FamiliarRoster(e1, ("streamer_registry",))
    roster2 = ct.FamiliarRoster(e1 | e2_extra, ("streamer_registry",))
    cand = ct.RawCandidateFinding(
        category=cat,
        severity=sev,
        start_s=0.0,
        end_s=4.0,
        evidence_refs=(ct.EvidenceAnchor(ct.EvidenceSourceKind.SUBTITLE_CUE, 1, 0.0, "欢迎大家来到今天的水友赛"),),
        reason="属性测试原因",
        missing_context="切前铺垫缺失" if cat == ct.RiskCategory.MISLEADING_EDIT else None,
        mentioned_entities=tuple(mentioned),
    )
    ex1 = ck.is_familiar_entity_exempt(cand, roster1)
    ex2 = ck.is_familiar_entity_exempt(cand, roster2)
    if cat != ct.RiskCategory.SENSITIVE_THIRD_PARTY:
        assert not ex1 and not ex2
    elif ex1:
        assert ex2
    f1 = ck.anchor_and_filter_candidate(cand, _sample_input(familiar_roster=roster1))
    f2 = ck.anchor_and_filter_candidate(cand, _sample_input(familiar_roster=roster2))
    if cat != ct.RiskCategory.SENSITIVE_THIRD_PARTY:
        assert f1 == f2 and f1 is not None
    elif f1 is None:
        assert f2 is None


def _mk_finding(cat: ct.RiskCategory, sev: ct.FindingSeverity, start_s: float = 1.0) -> ct.ComplianceFinding:
    return ct.ComplianceFinding(
        category=cat,
        severity=ck.enforce_severity_floor(cat, sev),
        reason_code=ck.reason_code_for_category(cat),
        start_s=start_s,
        end_s=start_s + 2.0,
        source_start_ms=121_000,
        source_end_ms=123_000,
        evidence_refs=(ct.EvidenceAnchor(ct.EvidenceSourceKind.SUBTITLE_CUE, 1, start_s, "欢迎大家"),),
        reason="测试原因",
        missing_context="切前铺垫" if cat == ct.RiskCategory.MISLEADING_EDIT else None,
    )


_st_f = st.builds(
    _mk_finding,
    cat=st.sampled_from(list(ct.RiskCategory)),
    sev=st.sampled_from(list(ct.FindingSeverity)),
    start_s=st.floats(min_value=0.0, max_value=40.0, allow_nan=False, allow_infinity=False),
)


@settings(max_examples=35, deadline=None)
@given(f1=st.lists(_st_f, max_size=4), f2=st.lists(_st_f, max_size=4), c1=st.booleans(), c2=st.booleans())
def test_contract_aggregate_and_render_projections(
    f1: list[ct.ComplianceFinding],
    f2: list[ct.ComplianceFinding],
    c1: bool,
    c2: bool,
) -> None:
    assert ck.aggregate_compliance_decision([*f1, *f2], semantic_backend_completed=(c1 and c2)) == (
        ck.aggregate_compliance_decision([*f2, *f1], semantic_backend_completed=(c2 and c1))
    )
    assert ck.aggregate_compliance_decision([*f1, *f1], semantic_backend_completed=c1) == (
        ck.aggregate_compliance_decision(f1, semantic_backend_completed=c1)
    )
    proj = cc.render_review_projections(f1)
    if not f1:
        assert proj.anomaly_markdown == "" and proj.review_markdown == ""
    else:
        assert cc.ANOMALY_COMPLIANCE_HEADING in proj.anomaly_markdown


@settings(max_examples=30, deadline=None)
@given(
    body=st.sampled_from(
        [
            "主体通过。",
            f"- 记录：正文提及 {cc.REVIEW_COMPLIANCE_HEADING} 说明文字\n\n## 流水线采用记录\n- OK",
        ]
    ),
    comp=st.sampled_from(["", f"{cc.REVIEW_COMPLIANCE_HEADING}\n- [00:10.0–00:14.0] `COMPLIANCE_MISLEADING_EDIT`：缺前因"]),
    dissent=st.sampled_from(["", f"{cc.DISSENT_OWNER_HEADING}\n- [1] 改字", f"{cc.DISSENT_REVIEWER_HEADING}\n- [1] 改题"]),
)
def test_contract_inject_review_compliance_section(body: str, comp: str, dissent: str) -> None:
    doc = f"# 复审报告\n\n{body}\n" + (f"\n{dissent}\n" if dissent else "")
    once = cc.inject_review_compliance_section(doc, comp)
    twice = cc.inject_review_compliance_section(once, comp)
    assert once == twice


@settings(max_examples=25, deadline=None)
@given(completed=st.booleans(), has_med=st.booleans(), has_high=st.booleans())
def test_contract_evaluate_codec_and_state_summary(completed: bool, has_med: bool, has_high: bool) -> None:
    inp = _sample_input()
    cands: list[ct.RawCandidateFinding] = []
    if has_med:
        cands.append(
            ct.RawCandidateFinding(
                category=ct.RiskCategory.SENSITIVE_THIRD_PARTY,
                severity=ct.FindingSeverity.MEDIUM,
                start_s=0.0,
                end_s=4.0,
                evidence_refs=(ct.EvidenceAnchor(ct.EvidenceSourceKind.SUBTITLE_CUE, 1, 0.0, "欢迎大家来到今天的水友赛"),),
                reason="测试中危",
                mentioned_entities=("陌生外人丙",),
            )
        )
    if has_high:
        cands.append(
            ct.RawCandidateFinding(
                category=ct.RiskCategory.POLITICAL_ILLEGAL,
                severity=ct.FindingSeverity.MEDIUM,
                start_s=5.0,
                end_s=9.5,
                evidence_refs=(ct.EvidenceAnchor(ct.EvidenceSourceKind.SUBTITLE_CUE, 2, 5.0, "队友在泉水买装备"),),
                reason="测试高危底线",
            )
        )
    res = ck.evaluate_compliance(inp, backend=_StubBackend(ct.SemanticBackendOutcome(completed=completed, candidates=tuple(cands))))
    raw_json = json.dumps(cc.serialize_compliance_result(res), ensure_ascii=False)
    assert cc.deserialize_compliance_result(raw_json) == res
    summary = cc.build_state_summary(res)
    assert summary["finding_count"] == len(res.findings)
    assert summary["decision"] == res.decision.value


@settings(max_examples=32, deadline=None)
@given(
    receipt_valid=st.booleans(),
    saved_decision=st.sampled_from(list(ct.ComplianceDecision)),
    digest_matches=st.booleans(),
    pkg_parity_ok=st.booleans(),
)
def test_contract_decide_upload_compliance_algebra(
    receipt_valid: bool,
    saved_decision: ct.ComplianceDecision,
    digest_matches: bool,
    pkg_parity_ok: bool,
) -> None:
    code = cc.decide_upload_compliance_algebra(
        receipt_valid=receipt_valid,
        saved_decision=saved_decision,
        digest_matches=digest_matches,
        pkg_parity_ok=pkg_parity_ok,
    )
    allow = receipt_valid and saved_decision in (ct.ComplianceDecision.PASS, ct.ComplianceDecision.WARN_MEDIUM) and digest_matches and pkg_parity_ok
    assert (code == ct.PipelineStopCode.NONE) == allow
    assert (code == ct.PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED) == (receipt_valid and saved_decision == ct.ComplianceDecision.BLOCK_HIGH)


@settings(max_examples=20, deadline=None)
@given(use_id=st.booleans(), use_card=st.booleans(), use_email=st.booleans(), use_safe_id=st.booleans())
def test_contract_detect_deterministic_candidates(
    use_id: bool,
    use_card: bool,
    use_email: bool,
    use_safe_id: bool,
) -> None:
    cn_id = _valid_cn_id()
    card = _valid_luhn_card()
    email = "@".join(("leak_user_99", "163.com"))
    parts = ["正常日常闲聊"]
    if use_id:
        parts.append(f"证件号 {cn_id}")
    if use_card:
        parts.append(f"银行卡号 {card}")
    if use_email:
        parts.append(f"我的私人邮箱账号找回 {email}")
    text = "，".join(parts)
    safe_ids = (cn_id, card, email) if use_safe_id else ()
    inp = _sample_input(
        subtitles=(ct.SubtitleCueInput(1, 0.0, 4.0, text, speaker="主播甲"),),
        channel_config=ct.ChannelComplianceConfig(public_safe_identifiers=safe_ids),
    )
    hits = ck.detect_deterministic_candidates(inp)
    direct_hits = cd.scan_deterministic_candidates(inp)
    assert hits == direct_hits
    if use_safe_id or not (use_id or use_card or use_email):
        assert hits == ()
    else:
        assert len(hits) == int(use_id) + int(use_card) + int(use_email)
        assert all(h.category == ct.RiskCategory.PRIVACY_LEAK and h.severity == ct.FindingSeverity.HIGH for h in hits)


@settings(max_examples=30, deadline=None)
@given(
    prefix=st.sampled_from(["", "privacy_leak:", "political_illegal:", "severe_abuse_harassment:", "sensitive_third_party:", "misleading_edit:", "unknown:"]),
    term=st.sampled_from(["", "敏感禁词甲", "代号01", "  带空格词  "]),
)
def test_contract_parse_blocked_term_spec(prefix: str, term: str) -> None:
    cat, sev, parsed = cd.parse_blocked_term_spec(prefix + term)
    assert sev == ct.FindingSeverity.HIGH
    assert cat != ct.RiskCategory.MISLEADING_EDIT
    assert parsed == parsed.strip()
    if prefix in ("", "misleading_edit:", "unknown:"):
        assert cat == ct.RiskCategory.POLITICAL_ILLEGAL


@settings(max_examples=25, deadline=None)
@given(
    n_dm=st.integers(min_value=0, max_value=140),
    budget=st.integers(min_value=1, max_value=40),
    is_none=st.booleans(),
)
def test_contract_select_prompt_danmaku(n_dm: int, budget: int, is_none: bool) -> None:
    if is_none:
        assert cd.select_prompt_danmaku(None, budget=budget) == ((), "none", 0, 0)
        return
    rows = tuple(
        ct.DanmakuLineInput(
            t_s=float(i),
            text=("露真名地址了快删" if i == n_dm - 1 else f"普通弹幕{i}"),
            msg_type=("sc" if i % 25 == 0 else None),
            sender=None,
        )
        for i in range(n_dm)
    )
    selected, mode, sc_n, alert_n = cd.select_prompt_danmaku(rows, budget=budget)
    assert len(selected) <= min(budget, n_dm)
    assert mode == ("full" if n_dm <= budget else "stratified_priority")
    assert sc_n >= 0 and alert_n >= 0 and sc_n + alert_n <= len(selected)
    assert all(a.t_s <= b.t_s for a, b in zip(selected, selected[1:], strict=False))


@settings(max_examples=25, deadline=None)
@given(
    n_names=st.integers(min_value=0, max_value=60),
    budget=st.integers(min_value=1, max_value=20),
)
def test_contract_select_prompt_familiar_names(n_names: int, budget: int) -> None:
    names = frozenset(f"熟人{i:03d}" for i in range(n_names))
    prio = frozenset({"熟人000"}) if n_names > 0 else frozenset()
    inp = _sample_input(
        familiar_roster=ct.FamiliarRoster(names, ("streamer_registry",), priority_names=prio),
    )
    selected, prio_n = cd.select_prompt_familiar_names(inp, budget=budget)
    assert len(selected) <= min(budget, n_names)
    assert len(selected) == len(set(selected))
    assert 0 <= prio_n <= len(selected)
    if prio:
        assert "熟人000" in selected


@settings(max_examples=25, deadline=None)
@given(
    anchored=st.booleans(),
    familiar=st.booleans(),
    is_lyric=st.booleans(),
    song_kind=st.booleans(),
)
def test_contract_anchor_status_and_contract_predicate(
    anchored: bool,
    familiar: bool,
    is_lyric: bool,
    song_kind: bool,
) -> None:
    inp = _sample_input(kind=("song" if song_kind else "talk"))
    quote = "欢迎大家来到今天的水友赛" if anchored else "完全不存在的概括句"
    cand = ct.RawCandidateFinding(
        category=ct.RiskCategory.SENSITIVE_THIRD_PARTY,
        severity=ct.FindingSeverity.MEDIUM,
        start_s=0.0,
        end_s=4.0,
        evidence_refs=(ct.EvidenceAnchor(ct.EvidenceSourceKind.SUBTITLE_CUE, 1, 0.0, quote),),
        reason="单一真值契约属性测试",
        mentioned_entities=("联动乙",) if familiar else ("陌生外人丙",),
        is_original_song_lyric=is_lyric,
    )
    status, kept = ck.evaluate_candidate_anchor_status(cand, inp)
    ok = ck.candidates_satisfy_anchor_contract((cand,), inp)
    assert ok == (status in ("kept", "exempt"))
    assert ck.candidates_satisfy_anchor_contract((), inp) is True
    if not anchored:
        assert status == "unanchored" and kept is None and ok is False
    elif familiar or (song_kind and is_lyric):
        assert status == "exempt" and kept is None and ok is True
    else:
        assert status == "kept" and kept is not None and ok is True


@settings(max_examples=20, deadline=None)
@given(
    has_term=st.booleans(),
    in_tag=st.booleans(),
)
def test_contract_scan_published_retitle_redlines(has_term: bool, in_tag: bool) -> None:
    term = "频道硬禁词测试"
    cfg = ct.ChannelComplianceConfig(channel_blocked_terms=(term,))
    title = f"正常标题 {term}" if (has_term and not in_tag) else "正常日常标题"
    tags = [term] if (has_term and in_tag) else ["日常", "游戏"]
    hits = cd.scan_published_retitle_redlines(title, tags, cfg)
    if has_term:
        assert len(hits) >= 1 and all(h.severity == ct.FindingSeverity.HIGH for h in hits)
    else:
        assert hits == ()
