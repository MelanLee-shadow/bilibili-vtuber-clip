"""Unit, Hypothesis property, state-machine, Haskell-oracle, and Step 8/9/10 integration
tests for the manual-lane orthogonal read-only compliance gate.

Channel-neutral and clip-ID-neutral (safe for both private repo and stripped OSS tree).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
try:
    import hypothesis.strategies as st
    from hypothesis import given, settings
    from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule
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

    class RuleBasedStateMachine:  # type: ignore[no-redef]
        TestCase = None

    def initialize(*_a: object, **_k: object):  # type: ignore[misc]
        return lambda fn: fn

    def invariant(*_a: object, **_k: object):  # type: ignore[misc]
        return lambda fn: fn

    def rule(*_a: object, **_k: object):  # type: ignore[misc]
        return lambda fn: fn

from src.autoslice.manual_lane import (
    anomaly_sheet,
    channel,
    compliance_gate as cg,
    compliance_kernel as ck,
    dissent_register,
    entity_settle,
    graph_context,
    package_guards,
    published_retitle,
    revision_authority,
    step10_check,
    step_io,
    title_acceptance,
)
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.state import ClipState
from src.autoslice.profile import channel_profile

REPO_ROOT = Path(__file__).resolve().parents[2]
HASKELL_SPEC = REPO_ROOT / "specs" / "ComplianceGateSpec.hs"


def _fmt_srt_ts(sec: float) -> str:
    ms = max(0, round(sec * 1000))
    return f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _srt(rows: list[tuple[float, float, str, str | None]], *, with_speaker: bool = False) -> str:
    blocks = []
    for idx, (a, b, txt, spk) in enumerate(rows, 1):
        line = f"[{spk}] {txt}" if (with_speaker and spk) else txt
        blocks.append(f"{idx}\n{_fmt_srt_ts(a)} --> {_fmt_srt_ts(b)}\n{line}\n")
    return "\n".join(blocks)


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
    def __init__(self, outcome: cg.SemanticBackendOutcome) -> None:
        self.outcome = outcome
        self.calls = 0

    def evaluate(self, scan_input: cg.ComplianceScanInput) -> cg.SemanticBackendOutcome:
        self.calls += 1
        return self.outcome


def _sample_input(**overrides: object) -> cg.ComplianceScanInput:
    defaults: dict[str, object] = {
        "cid": "clip_sample_01",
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
            cg.SubtitleCueInput(1, 0.0, 4.0, "欢迎大家来到今天的水友赛", speaker="主播甲"),
            cg.SubtitleCueInput(2, 5.0, 9.5, "队友在泉水买装备买太慢了哈哈", speaker="联动乙"),
            cg.SubtitleCueInput(3, 12.0, 16.0, "房间密码是 88481234 快来进房", speaker="主播甲"),
        ),
        "danmaku": (
            cg.DanmakuLineInput(2.0, "前排围观哈哈", None, None),
            cg.DanmakuLineInput(6.0, "队友笑死我了", None, None),
        ),
        "unsubtitled_spans": (),
        "surrounding_context": cg.SurroundingContextWindow(
            pre_cues=(cg.SurroundingCueInput(110_000, 115_000, -5.0, "准备开下一把水友赛"),),
            post_cues=(cg.SurroundingCueInput(182_000, 188_000, 2.0, "这把打完我们看结算"),),
        ),
        "existing_visual": cg.ExistingVisualTextInput(
            ocr_texts=("自定义房间大厅",),
            cover_vision_texts=("主播大笑",),
            ocr_artifact_present=True,
            cover_artifact_present=True,
        ),
        "familiar_roster": cg.FamiliarRoster(
            verified_names=frozenset({"主播甲", "联动乙", "collab_b"}),
            sources_loaded=("channel_host_fans", "streamer_registry"),
        ),
        "channel_config": cg.ChannelComplianceConfig(
            extra_familiar_names=(),
            public_safe_identifiers=("88481234", "21456789"),
            channel_blocked_terms=(),
            channel_policy_notes="",
        ),
    }
    defaults.update(overrides)
    return cg.ComplianceScanInput(**defaults)  # type: ignore[arg-type]


def _make_workspace(
    root: Path,
    *,
    cid: str = "clip_int_01",
    cues: list[tuple[float, float, str, str | None]] | None = None,
    danmaku: list[dict[str, object]] | None = None,
    start_ms: int = 100_000,
    end_ms: int = 160_000,
    bcut_zero_ms: int = 0,
    bcut_path: str = "",
    selection_score: float = 0.5,
) -> tuple[Ctx, Path, Path]:
    task = root / "task"
    clip_dir = task / "clips" / cid
    state_path = task / "state" / f"{cid}.json"
    for sub in ("subs", "speaker", "danmaku", "title", "cover/cand", "burn", "tags", "pkg"):
        (clip_dir / sub).mkdir(parents=True, exist_ok=True)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    eff_cues = cues or [
        (0.0, 4.0, "今天继续水友赛日常闲聊", "主播甲"),
        (5.0, 9.0, "这波操作有点下饭哈哈", "主播甲"),
    ]
    (clip_dir / "subs" / "final.srt").write_text(_srt(eff_cues, with_speaker=False), encoding="utf-8")
    (clip_dir / "speaker" / "speaker.srt").write_text(_srt(eff_cues, with_speaker=True), encoding="utf-8")
    if danmaku is not None:
        (clip_dir / "danmaku" / "lines.json").write_text(json.dumps(danmaku, ensure_ascii=False), encoding="utf-8")
    (clip_dir / "title" / "title.txt").write_text("【主播甲】日常联机切片\n", encoding="utf-8")
    (clip_dir / "title" / "candidates.json").write_text(
        json.dumps({"chosen": 0, "cover_lines": ["日常联机切片"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (clip_dir / "tags" / "tags.json").write_text(json.dumps({"final_tags": ["日常", "游戏"]}, ensure_ascii=False), encoding="utf-8")
    (clip_dir / "cover" / "cover.png").write_bytes(b"\x89PNGFAKE")
    (clip_dir / "burn" / "final.mp4").write_bytes(b"\x00\x00FAKEVIDEO")

    pkg_dir = clip_dir / "fmr" / "out" / "2026-11-01" / f"bundle_{cid}"
    _sync_pkg(clip_dir, pkg_dir, cid)

    state_doc = {
        "schema": "manual-lane-clip.v2",
        "clip": {
            "cid": cid,
            "kind": "talk",
            "recording_date": "2026-11-01",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "start_cue": 1,
            "end_cue": len(eff_cues),
            "bcut_source_zero_ms": bcut_zero_ms,
            "mac_bcut_srt": bcut_path,
            "hook": "测试看点",
            "selection_score": selection_score,
        },
        "session": {
            "recording_date": "2026-11-01",
            "participants": [["主播甲"], ["联动乙"]],
            "speaker_mode": "uniform_host",
            "enablement_evidence": None,
            "speaker_rule": "default",
            "own_uploader_mids": [],
        },
        "steps": {},
    }
    state_path.write_text(json.dumps(state_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    st_obj = ClipState.load(state_path)
    adapters = SimpleNamespace(
        remote=SimpleNamespace(
            get=lambda *_a, **_k: (_ for _ in ()).throw(FileNotFoundError("offline")),
            run_script=lambda *_a, **_k: None,
        )
    )
    ctx = Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=clip_dir, remote_dir="/tmp/unused", adapters=adapters)  # type: ignore[arg-type]
    return ctx, clip_dir, pkg_dir


def _sync_pkg(clip_dir: Path, pkg_dir: Path, cid: str) -> None:
    pkg = clip_dir / "pkg"
    pkg.mkdir(parents=True, exist_ok=True)
    pkg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(clip_dir / "subs" / "final.srt", pkg / "final.srt")
    shutil.copyfile(clip_dir / "speaker" / "speaker.srt", pkg / "speaker.srt")
    shutil.copyfile(clip_dir / "title" / "title.txt", pkg / "title.txt")
    shutil.copyfile(clip_dir / "tags" / "tags.json", pkg / "tags.json")
    cands = json.loads((clip_dir / "title" / "candidates.json").read_text(encoding="utf-8"))
    (pkg / f"{cid}.member.json").write_text(
        json.dumps({"cover_claims": {"lines": cands.get("cover_lines") or []}}, ensure_ascii=False),
        encoding="utf-8",
    )
    slug = pkg_dir.name
    shutil.copyfile(pkg / "final.srt", pkg_dir / f"{slug}.srt")
    shutil.copyfile(pkg / "speaker.srt", pkg_dir / f"{slug}.speaker.srt")
    shutil.copyfile(pkg / "title.txt", pkg_dir / f"{slug}.title.txt")
    shutil.copyfile(pkg / f"{cid}.member.json", pkg_dir / f"{slug}.member.json")


# ---- 1. Hypothesis Property Tests covering EVERY compliance_kernel public function ----


@settings(max_examples=25, deadline=None)
@given(text=st.text(max_size=40))
def test_normalize_entity_key_idempotent(text: str) -> None:
    once = ck.normalize_entity_key(text)
    twice = ck.normalize_entity_key(once)
    assert once == twice
    assert once == once.casefold()


@settings(max_examples=20, deadline=None)
@given(
    names=st.lists(st.text(max_size=12), max_size=6),
    safe_ids=st.lists(st.text(max_size=12), max_size=6),
    blocked=st.lists(st.text(max_size=12), max_size=6),
    notes=st.text(max_size=30),
)
def test_parse_channel_compliance_config_clean(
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
    assert ck.parse_channel_compliance_config(None) == cg.ChannelComplianceConfig()


@settings(max_examples=20, deadline=None)
@given(
    desc=st.text(max_size=40),
    title_suffix=st.text(min_size=1, max_size=10).filter(lambda s: bool(s.strip())),
)
def test_compute_input_digest_invariance_and_sensitivity(desc: str, title_suffix: str) -> None:
    base = _sample_input(description_text="")
    d0 = ck.compute_input_digest(base)
    assert re.fullmatch(r"[0-9a-f]{64}", d0) is not None
    assert ck.compute_input_digest(replace(base, description_text=desc, cid="other_cid")) == d0
    assert ck.compute_input_digest(replace(base, title_text=base.title_text + title_suffix)) != d0


@settings(max_examples=25, deadline=None)
@given(
    start_ms=st.integers(min_value=0, max_value=7_200_000),
    dur_ms=st.integers(min_value=1_000, max_value=300_000),
    k1=st.integers(min_value=0, max_value=300_000),
    k2=st.integers(min_value=0, max_value=300_000),
)
def test_map_rel_s_to_source_ms_affine_monotone(start_ms: int, dur_ms: int, k1: int, k2: int) -> None:
    assert ck.map_rel_s_to_source_ms(5.0, None) is None
    t1_ms, t2_ms = sorted((min(k1, dur_ms), min(k2, dur_ms)))
    m1 = ck.map_rel_s_to_source_ms(t1_ms / 1000.0, start_ms)
    m2 = ck.map_rel_s_to_source_ms(t2_ms / 1000.0, start_ms)
    assert m1 is not None and m2 is not None
    assert start_ms <= m1 <= m2 <= start_ms + dur_ms
    assert m1 - start_ms == t1_ms and m2 - start_ms == t2_ms


@settings(max_examples=20, deadline=None)
@given(
    zero_ms=st.integers(min_value=0, max_value=7_200_000),
    offset_ms=st.integers(min_value=100_000, max_value=300_000),
    dur_ms=st.integers(min_value=10_000, max_value=120_000),
)
def test_extract_surrounding_window_disjoint_and_shifted(zero_ms: int, offset_ms: int, dur_ms: int) -> None:
    start_ms = zero_ms + offset_ms
    end_ms = start_ms + dur_ms
    local_start_s = offset_ms / 1000.0
    local_end_s = (offset_ms + dur_ms) / 1000.0
    raw_cues = [
        (local_start_s - 15.0, local_start_s - 10.0, "切前铺垫台词"),
        (local_start_s + 2.0, local_start_s + 8.0, "片内台词不应入窗"),
        (local_end_s + 5.0, local_end_s + 12.0, "切后收尾台词"),
    ]
    win = ck.extract_surrounding_window(raw_cues, start_ms=start_ms, end_ms=end_ms, bcut_source_zero_ms=zero_ms)
    assert len(win.pre_cues) == 1 and win.pre_cues[0].rel_to_cut_s <= 0.0
    assert len(win.post_cues) == 1 and win.post_cues[0].rel_to_cut_s >= 0.0
    assert all(c.source_end_ms <= start_ms for c in win.pre_cues)
    assert all(c.source_start_ms >= end_ms for c in win.post_cues)


@settings(max_examples=20, deadline=None)
@given(
    cat=st.sampled_from(list(cg.RiskCategory)),
    sev=st.sampled_from(list(cg.FindingSeverity)),
    kind=st.sampled_from(["talk", "collab", "watching", "song"]),
)
def test_reason_code_floor_and_song_mode_properties(
    cat: cg.RiskCategory,
    sev: cg.FindingSeverity,
    kind: cg.ClipKind,
) -> None:
    code = ck.reason_code_for_category(cat)
    assert code.value.startswith("COMPLIANCE_")
    assert code.value not in {s.value for s in cg.PipelineStopCode}
    floored = ck.enforce_severity_floor(cat, sev)
    if cat in (cg.RiskCategory.PRIVACY_LEAK, cg.RiskCategory.POLITICAL_ILLEGAL):
        assert floored == cg.FindingSeverity.HIGH
    else:
        assert floored == sev
    inp = _sample_input(kind=kind)
    sm = ck.detect_song_mode(inp)
    assert (kind == "song" and sm == "dedicated_song") or (kind != "song" and sm in ("none", "in_talk_singing"))


@settings(max_examples=20, deadline=None)
@given(
    cat=st.sampled_from(list(cg.RiskCategory)),
    sev=st.sampled_from(list(cg.FindingSeverity)),
    e1=st.frozensets(st.sampled_from(["collab_b", "联动乙", "搭档丁"]), max_size=2),
    e2_extra=st.frozensets(st.sampled_from(["collab_b", "联动乙", "外人丙"]), max_size=2),
    mentioned=st.lists(st.sampled_from(["collab_b", "联动乙", "外人丙"]), min_size=1, max_size=2),
)
def test_familiar_exemption_and_anchor_filter_properties(
    cat: cg.RiskCategory,
    sev: cg.FindingSeverity,
    e1: frozenset[str],
    e2_extra: frozenset[str],
    mentioned: list[str],
) -> None:
    roster1 = cg.FamiliarRoster(e1, ("streamer_registry",))
    roster2 = cg.FamiliarRoster(e1 | e2_extra, ("streamer_registry",))
    cand = cg.RawCandidateFinding(
        category=cat,
        severity=sev,
        start_s=0.0,
        end_s=4.0,
        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 1, 0.0, "欢迎大家来到今天的水友赛"),),
        reason="属性测试原因",
        missing_context="切前铺垫缺失" if cat == cg.RiskCategory.MISLEADING_EDIT else None,
        mentioned_entities=tuple(mentioned),
    )
    ex1 = ck.is_familiar_entity_exempt(cand, roster1)
    ex2 = ck.is_familiar_entity_exempt(cand, roster2)
    if cat != cg.RiskCategory.SENSITIVE_THIRD_PARTY:
        assert not ex1 and not ex2
    elif ex1:
        assert ex2

    f1 = ck.anchor_and_filter_candidate(cand, _sample_input(familiar_roster=roster1))
    f2 = ck.anchor_and_filter_candidate(cand, _sample_input(familiar_roster=roster2))
    if cat != cg.RiskCategory.SENSITIVE_THIRD_PARTY:
        assert f1 == f2 and f1 is not None
    elif f1 is None:
        assert f2 is None


def _mk_finding(cat: cg.RiskCategory, sev: cg.FindingSeverity, start_s: float = 1.0) -> cg.ComplianceFinding:
    return cg.ComplianceFinding(
        category=cat,
        severity=ck.enforce_severity_floor(cat, sev),
        reason_code=ck.reason_code_for_category(cat),
        start_s=start_s,
        end_s=start_s + 2.0,
        source_start_ms=121_000,
        source_end_ms=123_000,
        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 1, start_s, "欢迎大家"),),
        reason="测试原因",
        missing_context="切前铺垫" if cat == cg.RiskCategory.MISLEADING_EDIT else None,
    )


_st_f = st.builds(
    _mk_finding,
    cat=st.sampled_from(list(cg.RiskCategory)),
    sev=st.sampled_from(list(cg.FindingSeverity)),
    start_s=st.floats(min_value=0.0, max_value=40.0, allow_nan=False, allow_infinity=False),
)


@settings(max_examples=25, deadline=None)
@given(
    f1=st.lists(_st_f, max_size=5),
    f2=st.lists(_st_f, max_size=5),
    c1=st.booleans(),
    c2=st.booleans(),
)
def test_aggregate_decision_semilattice_and_projections(
    f1: list[cg.ComplianceFinding],
    f2: list[cg.ComplianceFinding],
    c1: bool,
    c2: bool,
) -> None:
    assert ck.aggregate_compliance_decision([*f1, *f2], semantic_backend_completed=(c1 and c2)) == (
        ck.aggregate_compliance_decision([*f2, *f1], semantic_backend_completed=(c2 and c1))
    )
    assert ck.aggregate_compliance_decision([*f1, *f1], semantic_backend_completed=c1) == (
        ck.aggregate_compliance_decision(f1, semantic_backend_completed=c1)
    )
    proj = ck.render_review_projections(f1)
    if not f1:
        assert proj.anomaly_markdown == "" and proj.review_markdown == ""
    else:
        assert ck.ANOMALY_COMPLIANCE_HEADING in proj.anomaly_markdown


@settings(max_examples=20, deadline=None)
@given(
    body=st.sampled_from(["主体通过。", "第一段\n\n## 其他小节\n- OK"]),
    comp=st.sampled_from(["", f"{ck.REVIEW_COMPLIANCE_HEADING}\n- [00:10.0–00:14.0] `COMPLIANCE_MISLEADING_EDIT`：缺前因"]),
    dissent=st.sampled_from(["", f"{ck.DISSENT_OWNER_HEADING}\n- [1] 改字", f"{ck.DISSENT_REVIEWER_HEADING}\n- [1] 改题"]),
)
def test_inject_review_compliance_idempotent_and_before_dissent(body: str, comp: str, dissent: str) -> None:
    doc = f"# 复审报告\n\n{body}\n" + (f"\n{dissent}\n" if dissent else "")
    once = ck.inject_review_compliance_section(doc, comp)
    twice = ck.inject_review_compliance_section(once, comp)
    assert once == twice
    if comp and dissent:
        assert once.index(ck.REVIEW_COMPLIANCE_HEADING) < once.index("## 复审的异议（")


@settings(max_examples=20, deadline=None)
@given(
    completed=st.booleans(),
    has_med=st.booleans(),
    has_high=st.booleans(),
)
def test_evaluate_serialize_roundtrip_and_state_summary(completed: bool, has_med: bool, has_high: bool) -> None:
    inp = _sample_input()
    cands: list[cg.RawCandidateFinding] = []
    if has_med:
        cands.append(
            cg.RawCandidateFinding(
                category=cg.RiskCategory.SENSITIVE_THIRD_PARTY,
                severity=cg.FindingSeverity.MEDIUM,
                start_s=0.0,
                end_s=4.0,
                evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 1, 0.0, "欢迎大家来到今天的水友赛"),),
                reason="测试中危",
                mentioned_entities=("陌生外人丙",),
            )
        )
    if has_high:
        cands.append(
            cg.RawCandidateFinding(
                category=cg.RiskCategory.POLITICAL_ILLEGAL,
                severity=cg.FindingSeverity.MEDIUM,  # Must be floored to HIGH
                start_s=5.0,
                end_s=9.5,
                evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 2, 5.0, "队友在泉水买装备"),),
                reason="测试高危底线",
            )
        )
    backend = _StubBackend(cg.SemanticBackendOutcome(completed=completed, candidates=tuple(cands)))
    res = ck.evaluate_compliance(inp, backend=backend)
    raw_json = json.dumps(ck.serialize_compliance_result(res), ensure_ascii=False)
    assert ck.deserialize_compliance_result(raw_json) == res
    summary = ck.build_state_summary(res)
    assert summary["finding_count"] == len(res.findings)
    assert summary["decision"] == res.decision.value
    if not completed:
        assert res.decision == cg.ComplianceDecision.INCOMPLETE_SUSPENDED


@settings(max_examples=20, deadline=None)
@given(
    receipt_valid=st.booleans(),
    saved_decision=st.sampled_from(list(cg.ComplianceDecision)),
    digest_matches=st.booleans(),
    pkg_parity_ok=st.booleans(),
)
def test_decide_upload_compliance_algebra_exhaustive(
    receipt_valid: bool,
    saved_decision: cg.ComplianceDecision,
    digest_matches: bool,
    pkg_parity_ok: bool,
) -> None:
    code = ck.decide_upload_compliance_algebra(
        receipt_valid=receipt_valid,
        saved_decision=saved_decision,
        digest_matches=digest_matches,
        pkg_parity_ok=pkg_parity_ok,
    )
    allow = receipt_valid and saved_decision in (cg.ComplianceDecision.PASS, cg.ComplianceDecision.WARN_MEDIUM) and digest_matches and pkg_parity_ok
    assert (code == cg.PipelineStopCode.NONE) == allow
    assert (code == cg.PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED) == (receipt_valid and saved_decision == cg.ComplianceDecision.BLOCK_HIGH)


@settings(max_examples=15, deadline=None)
@given(
    use_id=st.booleans(),
    use_card=st.booleans(),
    use_safe_id=st.booleans(),
)
def test_detect_deterministic_candidates_precision(use_id: bool, use_card: bool, use_safe_id: bool) -> None:
    cn_id = _valid_cn_id()
    card = _valid_luhn_card()
    parts = ["正常日常闲聊"]
    if use_id:
        parts.append(f"证件号 {cn_id}")
    if use_card:
        parts.append(f"银行卡号 {card}")
    text = "，".join(parts)
    safe_ids = (cn_id, card) if use_safe_id else ()
    inp = _sample_input(
        subtitles=(cg.SubtitleCueInput(1, 0.0, 4.0, text, speaker="主播甲"),),
        channel_config=cg.ChannelComplianceConfig(public_safe_identifiers=safe_ids),
    )
    hits = ck.detect_deterministic_candidates(inp)
    if use_safe_id or (not use_id and not use_card):
        assert hits == ()
    else:
        assert len(hits) == int(use_id) + int(use_card)
        assert all(h.category == cg.RiskCategory.PRIVACY_LEAK and h.severity == cg.FindingSeverity.HIGH for h in hits)


# ---- 2. Haskell Differential Oracle Test ----


def test_python_kernel_matches_haskell_spec_oracle() -> None:
    if not HASKELL_SPEC.is_file():
        pytest.skip("specs/ComplianceGateSpec.hs omitted in stripped OSS export")
    ghc = shutil.which("ghc") or "/opt/homebrew/bin/ghc"
    if not Path(ghc).is_file():
        pytest.skip("ghc not installed")
    with tempfile.TemporaryDirectory(prefix="cg_hs_") as tmp:
        exe = Path(tmp) / "spec_oracle"
        built = subprocess.run(
            [ghc, "-Wall", "-Werror", "-O0", "-outputdir", tmp, str(HASKELL_SPEC), "-o", str(exe)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert built.returncode == 0, built.stderr
        queries: list[str] = []
        expected: list[str] = []
        for rv in (False, True):
            for dec in cg.ComplianceDecision:
                for dm in (False, True):
                    for pp in (False, True):
                        queries.append(f"STEP10\t{'1' if rv else '0'}\t{dec.value}\t1\t{'1' if dm else '2'}\t{'1' if pp else '0'}")
                        code = ck.decide_upload_compliance_algebra(
                            receipt_valid=rv,
                            saved_decision=dec,
                            digest_matches=dm,
                            pkg_parity_ok=pp,
                        )
                        expected.append("ALLOW" if code == cg.PipelineStopCode.NONE else code.value)
        for raw_cat in ("default", "privacy_leak", "political_illegal", "severe_abuse_harassment", "sensitive_third_party", "misleading_edit"):
            queries.append(f"BLOCKED_TERM\t{raw_cat}")
            sample_term = "频道禁词甲" if raw_cat == "default" else f"{raw_cat}:频道禁词甲"
            cat_out, sev_out, _ = cg.parse_blocked_term_spec(sample_term)
            expected.append(f"{cat_out.value}\t{sev_out.value}")
        for anc in (False, True):
            for fam in (False, True):
                for sng in (False, True):
                    for lyr in (False, True):
                        for indep in (False, True):
                            queries.append(
                                f"ANCHOR_CONTRACT\t{int(anc)}\t{int(fam)}\t{int(sng)}\t{int(lyr)}\t{int(indep)}"
                            )
                            inp_o = _sample_input(kind=("song" if sng else "talk"))
                            q_txt = "欢迎大家来到今天的水友赛" if (anc and not indep) else ("日常联机水友赛切片" if anc else "不存在的句子")
                            src_k = cg.EvidenceSourceKind.TITLE if (anc and indep) else cg.EvidenceSourceKind.SUBTITLE_CUE
                            cue_n = None if src_k == cg.EvidenceSourceKind.TITLE else 1
                            cand_o = cg.RawCandidateFinding(
                                category=cg.RiskCategory.SENSITIVE_THIRD_PARTY,
                                severity=cg.FindingSeverity.MEDIUM,
                                start_s=0.0,
                                end_s=4.0,
                                evidence_refs=(cg.EvidenceAnchor(src_k, cue_n, 0.0, q_txt),),
                                reason="oracle 对拍",
                                mentioned_entities=("联动乙",) if fam else ("陌生外人丙",),
                                is_original_song_lyric=lyr,
                            )
                            expected.append("ACCEPT" if ck.candidates_satisfy_anchor_contract((cand_o,), inp_o) else "REJECT")
        proc = subprocess.run([str(exe), "--oracle"], input="\n".join(queries) + "\n", capture_output=True, text=True, check=True)
        assert proc.stdout.splitlines() == expected


# ---- 3. End-to-End Scenarios: Read-Only, CPA Backend, Suspend, Step 8/9/10 & OSS Degradation ----


def test_deterministic_pii_short_circuits_and_leaves_files_readonly(tmp_path: Path) -> None:
    cn_id = _valid_cn_id()
    ctx, clip_dir, pkg_dir = _make_workspace(
        tmp_path,
        cues=[(0.0, 5.0, f"快递单私人手机 13812345678 以及身份证 {cn_id}", "主播甲")],
        selection_score=0.99,
    )
    before = hashlib.sha256((clip_dir / "subs" / "final.srt").read_bytes()).hexdigest()
    backend = _StubBackend(cg.SemanticBackendOutcome(completed=True, candidates=()))
    out, _ = cg.run_step8_compliance_guard(ctx, backend=backend)
    assert out is not None and not out.ok and out.reason == "COMPLIANCE_HIGH_RISK"
    assert backend.calls == 0  # Deterministic HIGH short-circuited without spending LLM call!
    assert hashlib.sha256((clip_dir / "subs" / "final.srt").read_bytes()).hexdigest() == before
    assert cg.verify_upload_compliance(clip_dir, pkg_dir, current_scan_input=cg.load_compliance_scan_input(ctx)) == cg.PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED


def test_cpa_backend_prompt_channel_neutral_and_suspend_routing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, clip_dir, _ = _make_workspace(tmp_path)
    scan_in = cg.load_compliance_scan_input(ctx)
    prompt_txt = cg.render_compliance_prompt(scan_in)
    assert "manual-lane-compliance-llm.v1" in prompt_txt
    assert "欢迎" in prompt_txt or "水友赛" in prompt_txt

    # Simulate WAITING_KINDS quota exhaustion from step_io._ask_cpa -> Step 8 suspends instead of faking PASS
    def _fake_quota_fail(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "call_id": "compliance",
            "model": "gpt-6.2-sol",
            "effort": "high",
            "rc": 1,
            "reason": "CPA_QUOTA_REFUSED",
            "stderr_tail": "429 quota exceeded",
            "response_text": "",
            "transport": "cpa",
            "cached": False,
        }

    monkeypatch.setattr(step_io, "_ask_cpa", _fake_quota_fail)
    out, _ = cg.run_step8_compliance_guard(ctx)
    assert out is not None and not out.ok
    assert out.reason.startswith("SUSPENDED:")
    saved = cg.deserialize_compliance_result((clip_dir / "compliance" / "result.json").read_text(encoding="utf-8"))
    assert saved.decision == cg.ComplianceDecision.INCOMPLETE_SUSPENDED


def test_step8_step9_step10_full_warn_medium_and_tamper_loop(tmp_path: Path) -> None:
    ctx, clip_dir, pkg_dir = _make_workspace(
        tmp_path,
        cues=[
            (0.0, 4.0, "开场铺垫", "主播甲"),
            (18.5, 24.0, "你这波操作真是太离谱了", "主播甲"),
        ],
    )
    med_backend = _StubBackend(
        cg.SemanticBackendOutcome(
            completed=True,
            candidates=(
                cg.RawCandidateFinding(
                    category=cg.RiskCategory.MISLEADING_EDIT,
                    severity=cg.FindingSeverity.MEDIUM,
                    start_s=18.5,
                    end_s=24.0,
                    evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 2, 18.5, "你这波操作真是太离谱了"),),
                    reason="剪去前文反讽玩笑，单独看易被当成黑切片",
                    missing_context="原录播前后邻近转写不可达，仅据片内悬空攻击表态提示人工复核",
                ),
            ),
        )
    )
    # Step 8 allows WARN_MEDIUM and caches on second run
    out1, _ = cg.run_step8_compliance_guard(ctx, backend=med_backend)
    assert out1 is None and med_backend.calls == 1
    out2, _ = cg.run_step8_compliance_guard(ctx, backend=med_backend)
    assert out2 is None and med_backend.calls == 1

    # Step 9A: anomaly_sheet writes pkg/ANOMALY.md
    anom = anomaly_sheet.review_section(clip_dir, linked=False, host="主播甲")
    assert "COMPLIANCE_MISLEADING_EDIT" in anom
    assert "COMPLIANCE_MISLEADING_EDIT" in (clip_dir / "pkg" / "ANOMALY.md").read_text(encoding="utf-8")

    # Step 9B: dissent_register.write_section injects compliance section before dissent tail even with zero dissents
    review_md = clip_dir / "pkg" / "REVIEW.md"
    review_md.write_text("# 成品复审\n\n通过。\n", encoding="utf-8")
    dissent_register.write_section(ctx.state, review_md)
    assert cg.REVIEW_COMPLIANCE_HEADING in review_md.read_text(encoding="utf-8")

    # Add dissent and re-run dissent_register.write_section -> compliance preserved strictly BEFORE dissent!
    dissent_register.add(
        ctx.state,
        [{"kind": "title", "cue": None, "text": "旧标题", "proposed": "新标题", "value": "新标题", "reason": "建议"}],
    )
    dissent_register.write_section(ctx.state, review_md)
    rv = review_md.read_text(encoding="utf-8")
    assert rv.index(cg.REVIEW_COMPLIANCE_HEADING) < rv.index("## 复审的异议")

    # Step 10 passes untampered, blocks on pkg tamper
    step10_check.compliance_verified(ctx, pkg_dir)
    (clip_dir / "pkg" / "title.txt").write_text("【主播甲】恶意篡改标题\n", encoding="utf-8")
    with pytest.raises(step10_check.Stop) as exc:
        step10_check.compliance_verified(ctx, pkg_dir)
    assert exc.value.reason == step10_check.COMPLIANCE_UNVERIFIED


def test_public_oss_missing_private_assets_degrades_smoothly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tpl = channel_profile.load_channel_profile(REPO_ROOT, manifest_path=REPO_ROOT / "profiles" / "_template" / "profile.json")
    missing = tmp_path / "no_private_assets"
    oss_prof = replace(
        tpl,
        profile_id="demo_oss",
        display_name="演示主播",
        short_name="演示",
        self_reference_aliases=("演示主播",),
        asset_root=missing,
        asset_files={k: missing / v.name for k, v in tpl.asset_files.items()},
    )
    tpl_text = json.loads((REPO_ROOT / "profiles" / "_template" / "manual_lane_channel.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(channel, "profile", lambda: oss_prof)
    monkeypatch.setattr(channel, "text", lambda: tpl_text)
    monkeypatch.setattr(channel, "HOST", "演示主播")
    monkeypatch.setattr(graph_context, "load_channel_profile", lambda *_a, **_k: oss_prof)

    ctx, _, _ = _make_workspace(tmp_path)
    loaded = cg.load_compliance_scan_input(ctx)
    assert "演示主播" in loaded.familiar_roster.verified_names
    assert loaded.surrounding_context is None


def test_package_guards_references_compliance_hook() -> None:
    assert "run_step8_compliance_guard" in Path(package_guards.__file__).read_text(encoding="utf-8")


def test_stage6b_regressions_inline_heading_stale_cleanup_private_email_and_ocr_song(tmp_path: Path) -> None:
    """Permanent regressions from Stage 6b adversarial audit (B2, B5, B7)."""
    # 1. Inline mention of REVIEW_COMPLIANCE_HEADING must not trip icontract postcondition
    comp_v1 = f"{cg.REVIEW_COMPLIANCE_HEADING}\n- [00:12.0–00:18.0] `COMPLIANCE_SENSITIVE_THIRD_PARTY`：旧告警"
    comp_v2 = f"{cg.REVIEW_COMPLIANCE_HEADING}\n- [00:25.0–00:31.0] `COMPLIANCE_MISLEADING_EDIT`：新告警"
    doc = (
        "# 成品复审报告\n\n"
        f"- 记录：正文提到了 {cg.REVIEW_COMPLIANCE_HEADING} 说明文字\n\n"
        f"{comp_v1}\n\n"
        "## 流水线采用记录\n- 已采用 1 处字幕修改\n\n"
        f"{cg.DISSENT_OWNER_HEADING}\n- [1] 改字：频道主保留\n"
    )
    updated = cg.inject_review_compliance_section(doc, comp_v2)
    assert "旧告警" not in updated and "新告警" in updated
    assert f"正文提到了 {cg.REVIEW_COMPLIANCE_HEADING} 说明文字" in updated
    assert "## 流水线采用记录" in updated
    assert len([ln for ln in updated.splitlines() if ln.strip() == cg.REVIEW_COMPLIANCE_HEADING]) == 1

    # 2. write_review_compliance_section cleans stale warning on WARN_MEDIUM -> PASS
    ctx, clip_dir, _ = _make_workspace(tmp_path)
    review_md = clip_dir / "pkg" / "REVIEW.md"
    review_md.write_text(updated, encoding="utf-8")
    pass_res = cg.evaluate_compliance(
        cg.load_compliance_scan_input(ctx),
        backend=_StubBackend(cg.SemanticBackendOutcome(completed=True, candidates=())),
    )
    (clip_dir / "compliance").mkdir(parents=True, exist_ok=True)
    (clip_dir / "compliance" / "result.json").write_text(
        json.dumps(cg.serialize_compliance_result(pass_res), ensure_ascii=False),
        encoding="utf-8",
    )
    cg.write_review_compliance_section(clip_dir, review_md)
    after_clean = review_md.read_text(encoding="utf-8")
    assert "新告警" not in after_clean
    assert [ln for ln in after_clean.splitlines() if ln.strip() == cg.REVIEW_COMPLIANCE_HEADING] == []
    assert "## 流水线采用记录" in after_clean and cg.DISSENT_OWNER_HEADING in after_clean

    # 3. Deterministic private email detection vs example domain & public_safe_identifiers
    private_email = "@".join(("leak_user_99", "163.com"))
    public_biz_email = "@".join(("contact", "public-demo.org"))
    inp_leak = _sample_input(
        subtitles=(cg.SubtitleCueInput(1, 4.0, 10.0, f"不小心把我的私人邮箱账号找回 {private_email} 露出来了", speaker="主播甲"),)
    )
    res_leak = cg.evaluate_compliance(inp_leak, backend=None)
    assert res_leak.decision == cg.ComplianceDecision.BLOCK_HIGH
    assert any(f.category == cg.RiskCategory.PRIVACY_LEAK for f in res_leak.findings)

    inp_safe = _sample_input(
        subtitles=(cg.SubtitleCueInput(1, 4.0, 10.0, f"演示测试邮箱 demo@example.com 和公开商务 {public_biz_email}", speaker="主播甲"),),
        channel_config=cg.ChannelComplianceConfig(public_safe_identifiers=(public_biz_email,)),
    )
    res_safe = cg.evaluate_compliance(inp_safe, backend=_StubBackend(cg.SemanticBackendOutcome(completed=True, candidates=())))
    assert res_safe.decision == cg.ComplianceDecision.PASS and res_safe.findings == ()

    # 4. EXISTING_OCR anchor in song mode is NOT exempted as original song lyric
    inp_song_ocr = _sample_input(
        kind="song",
        existing_visual=cg.ExistingVisualTextInput(
            ocr_texts=("屏幕弹窗涉政文字",),
            cover_vision_texts=(),
            ocr_artifact_present=True,
            cover_artifact_present=False,
        ),
    )
    cand_ocr = cg.RawCandidateFinding(
        category=cg.RiskCategory.POLITICAL_ILLEGAL,
        severity=cg.FindingSeverity.HIGH,
        start_s=1.0,
        end_s=3.0,
        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.EXISTING_OCR, None, 1.0, "屏幕弹窗涉政文字"),),
        reason="歌切画面 OCR 违规文字",
        is_original_song_lyric=True,
    )
    assert cg.anchor_and_filter_candidate(cand_ocr, inp_song_ocr) is not None


# ---- 3b. Rework Round 1 Regressions (P0-1, P1-1, P1-2, P1-3, P2-1, P2-2, P2-3) ----


def test_p0_1_real_cpa_disk_cache_rejects_unanchored_familiar_and_song_lyric_and_recovers(tmp_path: Path) -> None:
    """P0-1: CpaComplianceSemanticBackend._accepts shares single-source-of-truth anchor contract
    with kernel evaluate_compliance, preventing dirty responses from poisoning task/cache/cpa/."""
    # Scenario A: Collab clip where LLM returns unanchored summary with verified familiar entity
    ctx_a, clip_a, _ = _make_workspace(
        tmp_path / "p0_scen_a",
        cues=[
            (0.0, 4.0, "欢迎来到水友赛", "主播甲"),
            (5.0, 9.0, "在泉水买装备买太慢了哈哈", "主播甲"),
        ],
    )
    dirty_familiar = json.dumps(
        {
            "schema_version": "manual-lane-compliance-llm.v1",
            "findings": [
                {
                    "category": "sensitive_third_party",
                    "severity": "MEDIUM",
                    "start_s": 5.0,
                    "end_s": 8.0,
                    "evidence_refs": [
                        {
                            "source_kind": "subtitle_cue",
                            "cue_no": 2,
                            "timestamp_s": 5.5,
                            "quote": "联动乙在泉水买装备太慢了",  # Paraphrased non-substring!
                        }
                    ],
                    "reason": "提及熟人联动队友",
                    "missing_context": None,
                    "mentioned_entities": ["联动乙"],
                    "is_original_song_lyric": False,
                }
            ],
        },
        ensure_ascii=False,
    )
    clean_empty = json.dumps({"schema_version": "manual-lane-compliance-llm.v1", "findings": []}, ensure_ascii=False)
    replies_a = [dirty_familiar, clean_empty]
    calls_a: list[str] = []

    def _ask_a(*, call_id: str, prompt_text: str, model: str, effort: str, remote_dir: str, **_extra: object) -> dict[str, object]:
        calls_a.append(call_id)
        return {
            "call_id": call_id,
            "model": model,
            "effort": effort,
            "rc": 0,
            "complete": True,
            "attempts": 1,
            "elapsed_s": 0.1,
            "transport": "cpa",
            "response_text": replies_a[min(len(calls_a) - 1, len(replies_a) - 1)],
        }

    ctx_a.adapters = SimpleNamespace(remote=ctx_a.adapters.remote, cpa=SimpleNamespace(ask=_ask_a))  # type: ignore[assignment]
    out_a, _ = cg.run_step8_compliance_guard(ctx_a)
    assert out_a is None, f"Scenario A should reject dirty attempt 1 and recover on attempt 2, got: {out_a}"
    assert len(calls_a) == 2
    assert (clip_a / "cpa" / "compliance.rejected-1.completion.txt").is_file()
    cache_files_a = list((clip_a.parent.parent / "cache" / "cpa").glob("*.json"))
    assert len(cache_files_a) == 1
    assert json.loads(cache_files_a[0].read_text(encoding="utf-8"))["response_text"] == clean_empty
    res_a = cg.deserialize_compliance_result((clip_a / "compliance" / "result.json").read_text(encoding="utf-8"))
    assert res_a.decision == cg.ComplianceDecision.PASS

    # Scenario B: Song clip with is_original_song_lyric=True + non-substring/OOB end_s -> rejected, not cached, recovers
    ctx_b, clip_b, _ = _make_workspace(
        tmp_path / "p0_scen_b",
        cues=[(0.0, 8.0, "原曲戏剧冲突歌词王座燃烧", "主播甲")],
        start_ms=0,
        end_ms=60_000,
    )
    ctx_b.state.data["clip"]["kind"] = "song"
    ctx_b.state.save()
    dirty_song_oob = json.dumps(
        {
            "schema_version": "manual-lane-compliance-llm.v1",
            "findings": [
                {
                    "category": "political_illegal",
                    "severity": "HIGH",
                    "start_s": 0.0,
                    "end_s": 61.0,  # Out of bounds > 60.5!
                    "evidence_refs": [
                        {
                            "source_kind": "subtitle_cue",
                            "cue_no": 1,
                            "timestamp_s": 1.0,
                            "quote": "原曲戏剧冲突歌词王座燃烧！",  # Extra punctuation -> non-substring!
                        }
                    ],
                    "reason": "原曲歌词",
                    "missing_context": None,
                    "mentioned_entities": [],
                    "is_original_song_lyric": True,
                }
            ],
        },
        ensure_ascii=False,
    )
    anchored_exempt_song = json.dumps(
        {
            "schema_version": "manual-lane-compliance-llm.v1",
            "findings": [
                {
                    "category": "political_illegal",
                    "severity": "HIGH",
                    "start_s": 0.0,
                    "end_s": 8.0,
                    "evidence_refs": [
                        {
                            "source_kind": "subtitle_cue",
                            "cue_no": 1,
                            "timestamp_s": 1.0,
                            "quote": "原曲戏剧冲突歌词王座燃烧",
                        }
                    ],
                    "reason": "原曲歌词",
                    "missing_context": None,
                    "mentioned_entities": [],
                    "is_original_song_lyric": True,
                }
            ],
        },
        ensure_ascii=False,
    )
    replies_b = [dirty_song_oob, anchored_exempt_song]
    calls_b: list[str] = []

    def _ask_b(*, call_id: str, prompt_text: str, model: str, effort: str, remote_dir: str, **_extra: object) -> dict[str, object]:
        calls_b.append(call_id)
        return {
            "call_id": call_id,
            "model": model,
            "effort": effort,
            "rc": 0,
            "complete": True,
            "attempts": 1,
            "elapsed_s": 0.1,
            "transport": "cpa",
            "response_text": replies_b[min(len(calls_b) - 1, len(replies_b) - 1)],
        }

    ctx_b.adapters = SimpleNamespace(remote=ctx_b.adapters.remote, cpa=SimpleNamespace(ask=_ask_b))  # type: ignore[assignment]
    out_b, _ = cg.run_step8_compliance_guard(ctx_b)
    assert out_b is None and len(calls_b) == 2
    assert (clip_b / "cpa" / "compliance.rejected-1.completion.txt").is_file()
    res_b = cg.deserialize_compliance_result((clip_b / "compliance" / "result.json").read_text(encoding="utf-8"))
    assert res_b.decision == cg.ComplianceDecision.PASS and res_b.findings == ()

    # Scenario C: Pre-existing poisoned disk cache file is automatically unlinked & healed on rerun!
    cache_files_b = list((clip_b.parent.parent / "cache" / "cpa").glob("*.json"))
    assert len(cache_files_b) == 1
    poisoned_cache = json.loads(cache_files_b[0].read_text(encoding="utf-8"))
    poisoned_cache["response_text"] = dirty_song_oob
    cache_files_b[0].write_text(json.dumps(poisoned_cache, ensure_ascii=False), encoding="utf-8")
    (clip_b / "compliance" / "result.json").unlink()
    calls_c: list[str] = []

    def _ask_c(*, call_id: str, prompt_text: str, model: str, effort: str, remote_dir: str, **_extra: object) -> dict[str, object]:
        calls_c.append(call_id)
        return {
            "call_id": call_id,
            "model": model,
            "effort": effort,
            "rc": 0,
            "complete": True,
            "attempts": 1,
            "elapsed_s": 0.1,
            "transport": "cpa",
            "response_text": clean_empty,
        }

    ctx_b.adapters = SimpleNamespace(remote=ctx_b.adapters.remote, cpa=SimpleNamespace(ask=_ask_c))  # type: ignore[assignment]
    out_c, _ = cg.run_step8_compliance_guard(ctx_b)
    assert out_c is None and len(calls_c) == 1
    assert json.loads(cache_files_b[0].read_text(encoding="utf-8"))["response_text"] == clean_empty


def test_p1_1_deterministic_danmaku_and_tags_scanning_and_tag_anchor_validation() -> None:
    """P1-1: Deterministic redline scanner covers danmaku (DANMAKU + exact timestamp_s) and tags (strictly anchored)."""
    cn_id = _valid_cn_id()
    fake_secret = "sk-" + "DemoKey1234567890abcd"

    # 1. Danmaku deterministic CN ID18 & secret key & channel_blocked_terms
    inp_dm = _sample_input(
        duration_s=120.0,
        danmaku=(
            cg.DanmakuLineInput(10.0, "前排正常打卡", None, None),
            cg.DanmakuLineInput(95.4, f"开盒爆出证件 {cn_id}", None, None),
            cg.DanmakuLineInput(105.2, f"密钥泄露 {fake_secret}", "sc", "观众A"),
        ),
    )
    res_dm = cg.evaluate_compliance(inp_dm, backend=None)
    assert res_dm.decision == cg.ComplianceDecision.BLOCK_HIGH
    dm_anchors = [a for f in res_dm.findings for a in f.evidence_refs if a.source_kind == cg.EvidenceSourceKind.DANMAKU]
    assert any(abs(a.timestamp_s - 95.4) < 1e-3 and a.quote == cn_id and a.cue_no is None for a in dm_anchors)
    assert any(abs(a.timestamp_s - 105.2) < 1e-3 and a.quote == fake_secret and a.cue_no is None for a in dm_anchors)

    # 2. Tags deterministic scanning (CN ID + channel_blocked_terms) and strict anchor verification
    inp_tag = _sample_input(
        tags=("日常", f"某涉政违禁标签词"),
        channel_config=cg.ChannelComplianceConfig(channel_blocked_terms=("某涉政违禁标签词",)),
    )
    res_tag = cg.evaluate_compliance(inp_tag, backend=None)
    assert res_tag.decision == cg.ComplianceDecision.BLOCK_HIGH
    assert any(
        f.category == cg.RiskCategory.POLITICAL_ILLEGAL
        and any(a.source_kind == cg.EvidenceSourceKind.TITLE and a.quote == "某涉政违禁标签词" and a.cue_no is None for a in f.evidence_refs)
        for f in res_tag.findings
    )
    # Fake tag not present in title_text or tags MUST be rejected!
    fake_tag_cand = cg.RawCandidateFinding(
        category=cg.RiskCategory.POLITICAL_ILLEGAL,
        severity=cg.FindingSeverity.HIGH,
        start_s=0.0,
        end_s=0.0,
        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.TITLE, None, 0.0, "完全不存在的假标签"),),
        reason="捏造标签",
    )
    assert cg.anchor_and_filter_candidate(fake_tag_cand, inp_tag) is None


def test_p1_1_prompt_stratified_danmaku_coverage_and_priority_familiar_roster() -> None:
    """P1-1: Prompt cancels [:80] head truncation (retains SC + late privacy/doxxing alerts + full-clip stratification)
    and prioritizes session guests & in-clip mentioned familiar names when roster > 120."""
    # 240 danmaku over 180s: first 80 in 0..35s, critical privacy alert at 95s, doxxing alert at 150s, SC at 165s
    dm_rows: list[cg.DanmakuLineInput] = [
        cg.DanmakuLineInput(round(i * (35.0 / 80.0), 2), f"前段普通弹幕{i}", None, None)
        for i in range(80)
    ]
    dm_rows.extend(
        cg.DanmakuLineInput(round(36.0 + i * (140.0 / 157.0), 2), f"中后段普通弹幕{i}", None, None)
        for i in range(157)
    )
    dm_rows.append(cg.DanmakuLineInput(95.0, "刚才露真名地址了快删！", None, None))
    dm_rows.append(cg.DanmakuLineInput(150.0, "有人在刷开盒人肉信息别带节奏", None, None))
    dm_rows.append(cg.DanmakuLineInput(165.0, "醒目留言提醒刚才画面闪过隐私", "sc", "热心观众"))

    # 160 familiar names where late-sorted names ("龑后段嘉宾", "龑片内同事") would be truncated by sorted[:120]
    many_names = frozenset(
        [*(f"阿熟人{i:03d}" for i in range(158)), "龑后段嘉宾", "龑片内同事"]
    )
    inp = _sample_input(
        duration_s=180.0,
        subtitles=(
            cg.SubtitleCueInput(1, 0.0, 5.0, "今天跟龑片内同事一起打游戏", speaker="主播甲"),
        ),
        danmaku=tuple(dm_rows),
        familiar_roster=cg.FamiliarRoster(
            verified_names=many_names,
            sources_loaded=("channel_host_fans", "session_participants", "streamer_registry"),
            priority_names=frozenset({"龑后段嘉宾"}),
        ),
    )
    prompt = cg.render_compliance_prompt(inp)
    assert "刚才露真名地址了快删！" in prompt
    assert "有人在刷开盒人肉信息别带节奏" in prompt
    assert "醒目留言提醒刚才画面闪过隐私" in prompt
    assert "按全片时间均匀分层采样" in prompt
    assert "龑后段嘉宾" in prompt
    assert "龑片内同事" in prompt

    # ObservationReceipt honestly reflects stratified sampling!
    res = cg.evaluate_compliance(inp, backend=_StubBackend(cg.SemanticBackendOutcome(completed=True, candidates=())))
    assert res.observation_receipt.danmaku_available is True
    assert res.observation_receipt.danmaku_count == 240
    assert res.observation_receipt.danmaku_prompt_count == 100
    assert res.observation_receipt.danmaku_sampling_mode == "stratified_priority"
    reloaded = cg.deserialize_compliance_result(json.dumps(cg.serialize_compliance_result(res), ensure_ascii=False))
    assert reloaded == res


def test_p1_2_real_package_guards_check_host_path_blocks_high_and_allows_medium(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-2: Drive real ``package_guards.check()`` end-to-end into ``run_step8_compliance_guard()``."""
    monkeypatch.setattr(package_guards, "_finished_video", lambda _ctx: (None, []))
    monkeypatch.setattr(revision_authority, "prepare", lambda _ctx, _name: (None, []))
    monkeypatch.setattr(title_acceptance, "problem", lambda _clip_dir: "")
    monkeypatch.setattr(entity_settle, "unsettled", lambda _ctx: "")

    # Case 1: Deterministic HIGH redline via real package_guards.check() -> COMPLIANCE_HIGH_RISK
    cn_id = _valid_cn_id()
    ctx_h, clip_h, pkg_h = _make_workspace(
        tmp_path / "pg_high",
        cues=[(0.0, 5.0, f"口播误念身份证号 {cn_id}", "主播甲")],
    )
    (clip_h / "asr").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(clip_h / "subs" / "final.srt", clip_h / "asr" / "bcut.srt")
    refused_h, notes_h = package_guards.check(ctx_h, pkg_h)
    assert refused_h is not None and not refused_h.ok and refused_h.reason == "COMPLIANCE_HIGH_RISK"
    assert notes_h == []
    assert (clip_h / "compliance" / "result.json").is_file()
    assert ctx_h.state.data["compliance"]["decision"] == "BLOCK_HIGH"

    # Case 2: WARN_MEDIUM via real package_guards.check() -> (None, notes) & persisted result.json
    ctx_m, clip_m, pkg_m = _make_workspace(
        tmp_path / "pg_med",
        cues=[(0.0, 5.0, "提到一个陌生争议外人丙的瓜", "主播甲")],
    )
    (clip_m / "asr").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(clip_m / "subs" / "final.srt", clip_m / "asr" / "bcut.srt")
    med_reply = json.dumps(
        {
            "schema_version": "manual-lane-compliance-llm.v1",
            "findings": [
                {
                    "category": "sensitive_third_party",
                    "severity": "MEDIUM",
                    "start_s": 0.0,
                    "end_s": 5.0,
                    "evidence_refs": [
                        {"source_kind": "subtitle_cue", "cue_no": 1, "timestamp_s": 1.0, "quote": "陌生争议外人丙"}
                    ],
                    "reason": "提及无关敏感第三方",
                    "missing_context": None,
                    "mentioned_entities": ["陌生争议外人丙"],
                    "is_original_song_lyric": False,
                }
            ],
        },
        ensure_ascii=False,
    )
    ctx_m.adapters = SimpleNamespace(
        remote=ctx_m.adapters.remote,
        cpa=SimpleNamespace(
            ask=lambda *, call_id, prompt_text, model, effort, remote_dir, **_extra: {
                "call_id": call_id,
                "model": model,
                "effort": effort,
                "rc": 0,
                "complete": True,
                "attempts": 1,
                "elapsed_s": 0.1,
                "transport": "cpa",
                "response_text": med_reply,
            }
        ),
    )  # type: ignore[assignment]
    refused_m, notes_m = package_guards.check(ctx_m, pkg_m)
    assert refused_m is None
    assert any("WARN_MEDIUM" in line for line in notes_m)
    saved_m = cg.deserialize_compliance_result((clip_m / "compliance" / "result.json").read_text(encoding="utf-8"))
    assert saved_m.decision == cg.ComplianceDecision.WARN_MEDIUM
    assert ctx_m.state.data["compliance"]["decision"] == "WARN_MEDIUM"


def test_p1_3_channel_blocked_terms_default_high_block_and_category_mapping() -> None:
    """P1-3: Plain literal channel_blocked_terms default to deterministic BLOCK_HIGH (POLITICAL_ILLEGAL);
    explicit closed-enum prefixes set category while remaining deterministic HIGH."""
    # Plain literal (matches B04_political_channel_blocked_det) -> BLOCK_HIGH even with backend=None!
    inp_b04 = _sample_input(
        subtitles=(cg.SubtitleCueInput(1, 2.0, 6.0, "这里提到了某涉政违禁词测试", speaker="主播甲"),),
        channel_config=cg.ChannelComplianceConfig(channel_blocked_terms=("某涉政违禁词测试",)),
    )
    res_b04 = cg.evaluate_compliance(inp_b04, backend=None)
    assert res_b04.decision == cg.ComplianceDecision.BLOCK_HIGH
    assert res_b04.pipeline_stop_code == "COMPLIANCE_HIGH_RISK"
    assert len(res_b04.findings) == 1
    assert res_b04.findings[0].category == cg.RiskCategory.POLITICAL_ILLEGAL
    assert res_b04.findings[0].reason_code == cg.ComplianceReasonCode.COMPLIANCE_POLITICAL_ILLEGAL
    assert res_b04.findings[0].severity == cg.FindingSeverity.HIGH

    # Explicit documented category prefix + colon-containing literal
    inp_pref = _sample_input(
        subtitles=(
            cg.SubtitleCueInput(1, 1.0, 3.0, "命中黑称辱骂违禁词", speaker="主播甲"),
            cg.SubtitleCueInput(2, 6.0, 8.0, "命中带冒号字面量代号:01", speaker="主播甲"),
        ),
        channel_config=cg.ChannelComplianceConfig(
            channel_blocked_terms=("severe_abuse_harassment:黑称辱骂违禁词", "代号:01"),
        ),
    )
    res_pref = cg.evaluate_compliance(inp_pref, backend=None)
    assert res_pref.decision == cg.ComplianceDecision.BLOCK_HIGH
    by_quote = {f.evidence_refs[0].quote: f for f in res_pref.findings}
    assert by_quote["黑称辱骂违禁词"].category == cg.RiskCategory.SEVERE_ABUSE_HARASSMENT
    assert by_quote["黑称辱骂违禁词"].severity == cg.FindingSeverity.HIGH
    assert by_quote["代号:01"].category == cg.RiskCategory.POLITICAL_ILLEGAL
    assert by_quote["代号:01"].severity == cg.FindingSeverity.HIGH


def test_p2_1_cross_cue_adjacent_pii_window_positive_and_negative() -> None:
    """P2-1: Adjacent short cues (gap <= 2.0s) detect split context-gated PII with dual anchors;
    gap > 2.0s and public room/UID numbers do not false-positive."""
    # Forward split mobile phone (gap = 0.4s <= 2.0s)
    inp_fwd = _sample_input(
        subtitles=(
            cg.SubtitleCueInput(10, 20.0, 22.0, "快递单上我的私人手机号是", speaker="主播甲"),
            cg.SubtitleCueInput(11, 22.4, 24.0, "13812345678", speaker="主播甲"),
        )
    )
    res_fwd = cg.evaluate_compliance(inp_fwd, backend=None)
    assert res_fwd.decision == cg.ComplianceDecision.BLOCK_HIGH
    assert len(res_fwd.findings) == 1
    anchors_fwd = res_fwd.findings[0].evidence_refs
    assert {a.cue_no for a in anchors_fwd} == {10, 11}
    assert any(a.cue_no == 11 and a.quote == "13812345678" for a in anchors_fwd)

    # Backward split bank card & email (gap = 1.0s <= 2.0s)
    card = _valid_luhn_card()
    email = "@".join(("split_priv", "163.com"))
    inp_bwd = _sample_input(
        subtitles=(
            cg.SubtitleCueInput(1, 1.0, 3.0, f"{card}", speaker="主播甲"),
            cg.SubtitleCueInput(2, 4.0, 6.0, "哎呀刚才念的是我转账银行卡号", speaker="主播甲"),
            cg.SubtitleCueInput(3, 15.0, 17.0, "这是我的私人邮箱账号找回", speaker="主播甲"),
            cg.SubtitleCueInput(4, 18.0, 20.0, email, speaker="主播甲"),
        )
    )
    res_bwd = cg.evaluate_compliance(inp_bwd, backend=None)
    assert res_bwd.decision == cg.ComplianceDecision.BLOCK_HIGH
    assert len(res_bwd.findings) == 2

    # Negative 1: gap = 3.5s > 2.0s -> NOT flagged
    inp_far = _sample_input(
        subtitles=(
            cg.SubtitleCueInput(1, 0.0, 2.0, "快递单上我的私人手机号是", speaker="主播甲"),
            cg.SubtitleCueInput(2, 5.5, 8.0, "13812345678", speaker="主播甲"),
        )
    )
    assert cg.evaluate_compliance(inp_far, backend=None).decision == cg.ComplianceDecision.INCOMPLETE_SUSPENDED

    # Negative 2: Public room code on adjacent cue -> NOT flagged
    inp_pub = _sample_input(
        subtitles=(
            cg.SubtitleCueInput(1, 0.0, 2.0, "快递单刚拆完咱们打游戏", speaker="主播甲"),
            cg.SubtitleCueInput(2, 2.5, 5.0, "房间号 13812345678 快来进房", speaker="主播甲"),
        )
    )
    assert cg.evaluate_compliance(inp_pub, backend=None).decision == cg.ComplianceDecision.INCOMPLETE_SUSPENDED


def test_p2_2_anchor_quote_writeback_danmaku_cueno_rejection_subtitle_ts_and_fmr_pkg_parity(tmp_path: Path) -> None:
    """P2-2: Outer-quote strip write-back, DANMAKU non-null cue_no rejection, SUBTITLE_CUE timestamp
    calibration, and strict FMR package_dir file presence + record.json upload_tags parity."""
    inp = _sample_input(
        subtitles=(cg.SubtitleCueInput(1, 10.0, 14.0, "他说你好啊大家欢迎", speaker="主播甲"),),
        danmaku=(cg.DanmakuLineInput(12.0, "前排围观哈哈", None, None),),
    )
    # 1. Outer-quote stripped substring written back verbatim + drifted ts calibrated into [10.0, 14.0]
    cand_q = cg.RawCandidateFinding(
        category=cg.RiskCategory.SEVERE_ABUSE_HARASSMENT,
        severity=cg.FindingSeverity.MEDIUM,
        start_s=10.0,
        end_s=14.0,
        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 1, 35.0, "「你好啊」"),),
        reason="外层引号剥离回写与时间戳校准测试",
    )
    kept_q = cg.anchor_and_filter_candidate(cand_q, inp)
    assert kept_q is not None
    assert kept_q.evidence_refs[0].quote == "你好啊"
    assert kept_q.evidence_refs[0].quote in inp.subtitles[0].text
    assert 10.0 <= kept_q.evidence_refs[0].timestamp_s <= 14.0

    # 2. DANMAKU with non-null cue_no MUST be rejected uniformly
    cand_bad_dm = cg.RawCandidateFinding(
        category=cg.RiskCategory.SEVERE_ABUSE_HARASSMENT,
        severity=cg.FindingSeverity.MEDIUM,
        start_s=11.0,
        end_s=13.0,
        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.DANMAKU, 1, 12.0, "前排围观哈哈"),),
        reason="弹幕携带非法 cue_no",
    )
    assert cg.anchor_and_filter_candidate(cand_bad_dm, inp) is None

    # 3. _check_pkg_parity rejects empty FMR package_dir and tampered {slug}.record.json upload_tags
    ctx, clip_dir, pkg_dir = _make_workspace(tmp_path / "parity_p22")
    out, _ = cg.run_step8_compliance_guard(ctx, backend=_StubBackend(cg.SemanticBackendOutcome(completed=True, candidates=())))
    assert out is None
    cur_inp = cg.load_compliance_scan_input(ctx)
    assert cg.verify_upload_compliance(clip_dir, pkg_dir, current_scan_input=cur_inp) == cg.PipelineStopCode.NONE

    empty_dir = tmp_path / "empty_fmr_dir"
    empty_dir.mkdir()
    assert cg.verify_upload_compliance(clip_dir, empty_dir, current_scan_input=cur_inp) == cg.PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED

    rec_path = pkg_dir / f"{pkg_dir.name}.record.json"
    rec_path.write_text(json.dumps({"upload_tags": {"final_tags": ["日常", "游戏"]}}, ensure_ascii=False), encoding="utf-8")
    assert cg.verify_upload_compliance(clip_dir, pkg_dir, current_scan_input=cur_inp) == cg.PipelineStopCode.NONE
    rec_path.write_text(json.dumps({"upload_tags": {"final_tags": ["篡改标签"]}}, ensure_ascii=False), encoding="utf-8")
    assert cg.verify_upload_compliance(clip_dir, pkg_dir, current_scan_input=cur_inp) == cg.PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    rec_path.write_text("{broken json", encoding="utf-8")
    assert cg.verify_upload_compliance(clip_dir, pkg_dir, current_scan_input=cur_inp) == cg.PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    rec_path.write_text(json.dumps({"upload_tags": "malformed"}, ensure_ascii=False), encoding="utf-8")
    assert cg.verify_upload_compliance(clip_dir, pkg_dir, current_scan_input=cur_inp) == cg.PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED
    rec_path.write_text(json.dumps({"record_kind": "FINISHED_MEDIA_REVIEW"}, ensure_ascii=False), encoding="utf-8")
    assert cg.verify_upload_compliance(clip_dir, pkg_dir, current_scan_input=cur_inp) == cg.PipelineStopCode.NONE


def test_rw1_b2_blocked_term_ascii_case_insensitive_verbatim_anchor() -> None:
    """B2 Counterexample #1: ASCII case variation must not bypass channel_blocked_terms and must
    write back the verbatim source-text slice as EvidenceAnchor.quote across all scanned surfaces."""
    cfg = cg.ChannelComplianceConfig(channel_blocked_terms=("BannedSloganXYZ", "privacy_leak:SecretHandleABC"))
    inp = _sample_input(
        subtitles=(cg.SubtitleCueInput(1, 2.0, 6.0, "弹幕刷屏 bannedSloganxyz 违禁词", speaker="主播甲"),),
        tags=("日常", "secrethandleabc"),
        channel_config=cfg,
    )
    res = cg.evaluate_compliance(inp, backend=None)
    assert res.decision == cg.ComplianceDecision.BLOCK_HIGH
    sub_quotes = [a.quote for f in res.findings for a in f.evidence_refs if a.source_kind == cg.EvidenceSourceKind.SUBTITLE_CUE]
    tag_quotes = [a.quote for f in res.findings for a in f.evidence_refs if a.source_kind == cg.EvidenceSourceKind.TITLE]
    assert sub_quotes == ["bannedSloganxyz"]
    assert sub_quotes[0] in inp.subtitles[0].text
    assert tag_quotes == ["secrethandleabc"]
    assert tag_quotes[0] in inp.tags[1]
    assert any(f.category == cg.RiskCategory.PRIVACY_LEAK and f.severity == cg.FindingSeverity.HIGH for f in res.findings)


def test_p2_3_dynamic_channel_profile_no_stale_host_label_and_published_retitle_closure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-3: Dynamic channel.profile() avoids stale HOST_LABEL bleed; published_retitle blocks
    deterministic redlines pre-dispatch and clears stale compliance receipt on local writeback."""
    tpl = channel_profile.load_channel_profile(REPO_ROOT, manifest_path=REPO_ROOT / "profiles" / "_template" / "profile.json")
    missing = tmp_path / "no_assets"
    alt_prof = replace(
        tpl,
        profile_id="alt_channel_p23",
        display_name="动态新主播",
        short_name="新主播",
        host_speaker_label="动态新主播标签",
        self_reference_aliases=("动态新主播",),
        asset_root=missing,
        asset_files={k: missing / v.name for k, v in tpl.asset_files.items()},
    )
    tpl_text = json.loads((REPO_ROOT / "profiles" / "_template" / "manual_lane_channel.json").read_text(encoding="utf-8"))
    # Deliberately set stale import-time channel.HOST / HOST_LABEL to sentinel values and ONLY switch channel.profile()!
    monkeypatch.setattr(channel, "HOST", "旧频道过期主播名")
    monkeypatch.setattr(channel, "HOST_LABEL", "旧频道过期说话人标签")
    monkeypatch.setattr(channel, "profile", lambda: alt_prof)
    monkeypatch.setattr(channel, "text", lambda: tpl_text)
    monkeypatch.setattr(graph_context, "load_channel_profile", lambda *_a, **_k: alt_prof)

    roster = cg.build_familiar_roster(None, cg.ChannelComplianceConfig())
    assert "动态新主播" in roster.verified_names
    assert "动态新主播标签" in roster.verified_names
    assert "旧频道过期主播名" not in roster.verified_names
    assert "旧频道过期说话人标签" not in roster.verified_names

    # published_retitle pre-dispatch deterministic redline block + _finish stale compliance cleanup
    monkeypatch.setattr(channel, "compliance_config", lambda: cg.ChannelComplianceConfig(channel_blocked_terms=("线上禁词测试",)))
    with pytest.raises(published_retitle.StateError, match="合规高危红线"):
        published_retitle._assert_retitle_compliance("正常标题", ["正常标签", "线上禁词测试"])
    published_retitle._assert_retitle_compliance("正常安全标题", ["日常", "游戏"])

    ctx, clip_dir, _ = _make_workspace(tmp_path / "retitle_stale")
    comp_file = clip_dir / "compliance" / "result.json"
    comp_file.parent.mkdir(parents=True, exist_ok=True)
    comp_file.write_text('{"stale": true}', encoding="utf-8")
    stale_data: dict[str, object] = {"compliance": {"decision": "PASS"}}
    published_retitle._clear_stale_compliance(clip_dir, stale_data)
    assert not comp_file.exists()
    assert "compliance" not in stale_data


# ---- 4. Stateful Lifecycle Machine ----


class _ComplianceStateMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory(prefix="cg_unit_sm_")
        self.ctx, self.clip_dir, self.pkg_dir = _make_workspace(Path(self._tmp.name))
        self.ver = 0
        self.scanned_ver: int | None = None
        self.scanned_mode = "NONE"
        self.pkg_ver: int | None = 0

    def teardown(self) -> None:
        self._tmp.cleanup()

    @initialize()
    def init_doc(self) -> None:
        (self.clip_dir / "pkg" / "REVIEW.md").write_text("# 复审\n\n通过。\n", encoding="utf-8")

    @rule(mode=st.sampled_from(["PASS", "WARN_MEDIUM", "BLOCK_HIGH", "INCOMPLETE"]))
    def scan(self, mode: str) -> None:
        if mode == "PASS":
            out = cg.SemanticBackendOutcome(completed=True, candidates=())
        elif mode == "WARN_MEDIUM":
            out = cg.SemanticBackendOutcome(
                completed=True,
                candidates=(
                    cg.RawCandidateFinding(
                        category=cg.RiskCategory.SENSITIVE_THIRD_PARTY,
                        severity=cg.FindingSeverity.MEDIUM,
                        start_s=0.0,
                        end_s=4.0,
                        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 1, 0.0, "水友赛"),),
                        reason="状态机测试中危",
                        mentioned_entities=("陌生外人X",),
                    ),
                ),
            )
        elif mode == "BLOCK_HIGH":
            out = cg.SemanticBackendOutcome(
                completed=True,
                candidates=(
                    cg.RawCandidateFinding(
                        category=cg.RiskCategory.PRIVACY_LEAK,
                        severity=cg.FindingSeverity.HIGH,
                        start_s=0.0,
                        end_s=4.0,
                        evidence_refs=(cg.EvidenceAnchor(cg.EvidenceSourceKind.SUBTITLE_CUE, 1, 0.0, "水友赛"),),
                        reason="状态机测试高危",
                    ),
                ),
            )
        else:
            out = cg.SemanticBackendOutcome(completed=False, failure_reason="network_err")
        (self.clip_dir / "compliance" / "result.json").unlink(missing_ok=True)
        cg.run_step8_compliance_guard(self.ctx, backend=_StubBackend(out))
        self.scanned_ver = self.ver
        self.scanned_mode = mode
        if mode in ("PASS", "WARN_MEDIUM"):
            _sync_pkg(self.clip_dir, self.pkg_dir, "clip_int_01")
            self.pkg_ver = self.ver

    @rule()
    def edit_title(self) -> None:
        self.ver += 1
        (self.clip_dir / "title" / "title.txt").write_text(f"【主播甲】改题版本_{self.ver}\n", encoding="utf-8")

    @invariant()
    def upload_parity_holds(self) -> None:
        code = cg.verify_upload_compliance(
            self.clip_dir,
            self.pkg_dir,
            current_scan_input=cg.load_compliance_scan_input(self.ctx),
        )
        if self.scanned_mode == "BLOCK_HIGH":
            assert code == cg.PipelineStopCode.UPLOAD_COMPLIANCE_BLOCKED
        elif self.scanned_mode in ("PASS", "WARN_MEDIUM") and self.scanned_ver == self.ver and self.pkg_ver == self.ver:
            assert code == cg.PipelineStopCode.NONE
        else:
            assert code == cg.PipelineStopCode.UPLOAD_COMPLIANCE_UNVERIFIED


if _HAS_HYPOTHESIS:
    TestComplianceUnitStateMachine = _ComplianceStateMachine.TestCase
    TestComplianceUnitStateMachine.settings = settings(max_examples=8, stateful_step_count=6, deadline=None)
