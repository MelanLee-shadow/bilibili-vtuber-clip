"""Property, contract, and end-to-end tests for Title-First selection packaging (`discover_title_pitch`, U442 / U445):
1. `@hypothesis.given` property tests exercising all `@require`/`@ensure` guarded functions in `discover_title_pitch`
   (including `seat_rank_tuple`, tightening idempotence, and `min_seconds` boundary invariants) for `contract-gate verify`.
2. `seat_day` integration: filters `MIDDLE/SKIP` stretches (`TITLE_NOT_COMPELLING`) before Step 1-5 media cutting,
   exempts `must_cut` (`collab`) and `owner_mark`, rescues `draws=[]` hooks endorsed by both `STRONG` and `CLICK`,
   seats by blind-feed clickability rank ahead of static draw tags, and lifts artificial 30-min segment soft-cap displacement.
3. Cross-step handoff: `discover_title_pitch.assign` -> `clip_init.clip_from_entry` -> `step1_boundary` prompt anchor ->
   `title_understanding.selection_block` reader/writer anchor.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import tempfile
from typing import Any

from fakes import FakeCpa, FakeRemote, make_ctx, srt

from src.autoslice.manual_lane import (
    clip_init,
    core_draws as _cd,
    discover_media as _dm,
    discover_select as ds,
    discover_title_pitch as dtp,
    stage_impl as si,
    title_understanding,
)

DATE = "2026-11-09"
_ARCHIVE = _dm.archive_dir(DATE)
_CARD = json.loads(
    '{"schema_version": "lidousha-selection-scorecard.v1", "status": "VALID", "tier": 1, "requested_tier": 1, '
    '"tier_basis": "generic_event", "tier_reason": "窗内完整交代起因、误会和她的辩解。", '
    '"tier_evidence_cues": [176, 183, 186, 190, 242, 246, 248], "dimensions": {"lidousha_centrality": 3, '
    '"stance_intensity": 2, "audience_salience": 2, "relationship_interaction": 3, "persona_reversal": 3, '
    '"comedic_payoff": 3, "self_contained": 4}, "weights": {"lidousha_centrality": 25, "stance_intensity": 20, '
    '"audience_salience": 15, "relationship_interaction": 15, "persona_reversal": 10, "comedic_payoff": 10, '
    '"self_contained": 5}, "raw_score": 67.5, "uncertainty_penalty": 0.0, "fatigue_penalty": 0.0, '
    '"effective_score": 67.5, "reason_codes": [], "candidate_quality": {"schema_version": '
    '"candidate-selection-quality.v1", "watchability": "STRONG", "differentiation": "DISTINCTIVE", '
    '"production_disposition": "PRODUCTION", "reason": "面向路人也能理解的故事，主事件成立。", '
    '"evidence_cues": [176, 179, 181, 183]}, "admission_policy": "selection-scorecard-admission.v4", '
    '"start_cue": 2, "end_cue": 4}'
)


def _drawn(
    cid: str,
    segment: str,
    start: int,
    end: int,
    draws: list[str],
    *,
    story: str = "self",
    role: str = "party",
    understood: bool = True,
    peaks: bool = True,
    confidence: float = 0.9,
    kind: str = "talk",
    level: int = 3,
    floor: bool = True,
) -> dict[str, Any]:
    sc = json.loads(json.dumps(_CARD))
    if floor:
        sc["dimensions"].update(lidousha_centrality=4, stance_intensity=4, audience_salience=3)
    sc["dimensions"]["persona_reversal"] = level
    sc["raw_score"] = sc["effective_score"] = sum(sc["dimensions"][k] * w for k, w in sc["weights"].items()) / 4
    clip: dict[str, Any] = {
        "cid": cid, "candidate_id": cid, "kind": kind, "start_ms": start, "end_ms": end,
        "confidence": confidence, "hook": cid, "selection_scorecard": sc,
        "source": {"name": segment, "path": f"{_ARCHIVE}/{segment}.flv"},
        "core_draws": {"version": _cd.load()["version"], "draws": draws, "why": "主线", "story": story, "role": role,
                       "her_line": "", "understood": understood, "missing": "" if understood else "前因在片外", "dropped": []},
        "peaks": [{"quote": "那你晕吧", "who": "李豆沙", "at_ms": start, "why": "反转"}] if peaks else [],
    }
    return clip

try:
    from hypothesis import given, settings, strategies as st
except ImportError:

    class _DummySt:
        @staticmethod
        def integers(**_kw: object) -> int:
            return 8

        @staticmethod
        def floats(**_kw: object) -> float:
            return 0.85

        @staticmethod
        def sampled_from(seq: list[Any] | tuple[Any, ...]) -> Any:
            return seq[0]

        @staticmethod
        def booleans() -> bool:
            return False

    st = _DummySt()  # type: ignore[assignment]

    def settings(**_kw: object) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return lambda fn: fn

    def given(**kw: object) -> Callable[[Callable[..., Any]], Callable[[], None]]:
        defaults = {
            "conf": 0.9,
            "grade": "STRONG",
            "bverdict": "CLICK",
            "brank": 1,
            "a_off": 2,
            "b_off": 22,
            "owner_mark": False,
        }

        def deco(fn: Callable[..., Any]) -> Callable[[], None]:
            call_kw = {k: defaults.get(k, v) for k, v in kw.items()}

            def run_once() -> None:
                fn(**call_kw)

            run_once.__name__ = fn.__name__
            return run_once

        return deco


def _make_cues_map(n: int = 35, step_s: float = 4.0) -> dict[str, dict[str, Any]]:
    return {
        str(i): {"id": i, "start_s": (i - 1) * step_s, "end_s": i * step_s - 0.2, "text": f"台词第{i}句内容"}
        for i in range(1, n + 1)
    }


def _set_salience(entry: dict[str, Any], level: int) -> None:
    sc = entry["selection_scorecard"]
    sc["dimensions"]["audience_salience"] = level
    sc["raw_score"] = sc["effective_score"] = sum(sc["dimensions"][k] * w for k, w in sc["weights"].items()) / 4


def test_seat_day_filters_middle_ranks_by_blind_tournament_and_lifts_segment_soft_cap() -> None:
    middle_mishap = _drawn("middle_daguo", "seg2130", 0, 120_000, ["mishap"], story="gag", level=3)
    middle_mishap["title_pitch"] = {
        "grade": "MIDDLE",
        "title_body": "刚喊完梗词转头装傻",
        "cover_lines": ["装傻现场"],
        "blind_verdict": "MIDDLE",
        "blind_rank": None,
        "why": "中间夹着查日历闲聊，缺乏非点不可的钩子",
    }

    rescued = _drawn("rescued_tidu", "seg2030", 0, 90_000, [], story="person", level=3)
    _set_salience(rescued, 2)
    rescued["title_pitch"] = {
        "grade": "STRONG",
        "title_body": "小安娜老师，虚空上提是何意味啊？给我打钱比看我本人还有意思吗？",
        "cover_lines": ["看我还需要督促？", "你给我说清楚！"],
        "blind_verdict": "CLICK",
        "blind_rank": 2,
        "why": "收到大额打赏不谢反吃醋逼问",
    }

    weak_tagged = _drawn("weak_cough_rank8", "seg2100", 0, 90_000, ["mishap"], story="self", level=4)
    weak_tagged["title_pitch"] = {
        "grade": "STRONG",
        "title_body": "嗓子已经好多了，咳咳咳，我们来唱歌吧",
        "cover_lines": ["才没有咳！", "咳咳咳……"],
        "blind_verdict": "CLICK",
        "blind_rank": 8,
        "why": "小口误但盲选排名靠后",
    }

    unrescued = _drawn("single_witness_low", "seg2200", 0, 90_000, [], story="other", level=2)
    _set_salience(unrescued, 2)
    unrescued["title_pitch"] = {
        "grade": "STRONG",
        "title_body": "普通单证人测试标题",
        "cover_lines": ["测试封面"],
        "blind_verdict": "MIDDLE",
        "blind_rank": None,
        "why": "单证人",
    }

    s1 = _drawn("seg2030_rel", "seg2030", 200_000, 300_000, ["relation"], story="person", level=4)
    s1["title_pitch"] = {
        "grade": "STRONG",
        "title_body": "我是awawa的年度挚爱？！那我反手给她上个舰！才不像渣男！",
        "cover_lines": ["年度挚爱是我？！", "这舰我当场上了！"],
        "blind_verdict": "CLICK",
        "blind_rank": 3,
        "why": "双向行动好嗑",
    }
    s2 = _drawn("seg2030_356", "seg2030", 400_000, 500_000, ["mishap"], story="person", level=4)
    s2["title_pitch"] = {
        "grade": "STRONG",
        "title_body": "凌晨三点五十六分偷看别的女人？我真的一点都不记得了！",
        "cover_lines": ["凌晨 03:56", "我一点都不记得！"],
        "blind_verdict": "CLICK",
        "blind_rank": 1,
        "why": "时间精确抓包",
    }

    seating = ds.seat_day(DATE, [middle_mishap, weak_tagged, rescued, unrescued, s1, s2], built=[])
    assert [e["cid"] for e in seating.seated] == ["seg2030_356", "rescued_tidu", "seg2030_rel"]
    rej_by_cid = {r["cid"]: r["reason"] for r in seating.rejected}
    assert rej_by_cid["weak_cough_rank8"] == ds.QUOTA_FULL
    assert rej_by_cid["middle_daguo"] == ds.TITLE_NOT_COMPELLING
    assert rej_by_cid["single_witness_low"] == ds.BELOW_MIN_CONTENT

    must_cut_collab = _drawn("must_collab", "seg2100", 0, 90_000, ["collab"], story="person", role="party", level=2)
    must_cut_collab["title_pitch"] = dict(middle_mishap["title_pitch"])
    middle_sajiao = _drawn("middle_sajiao", "seg2100", 200_000, 290_000, ["sajiao"], story="self", level=3)
    middle_sajiao["title_pitch"] = dict(middle_mishap["title_pitch"])
    seating2 = ds.seat_day(DATE, [must_cut_collab, middle_sajiao, middle_mishap], built=[])
    assert [e["cid"] for e in seating2.seated] == ["must_collab"]
    assert {r["cid"]: r["reason"] for r in seating2.rejected}["middle_sajiao"] == ds.TITLE_NOT_COMPELLING


def test_assign_tightens_window_caches_and_propagates_to_boundary_and_step6(tmp_path: Path) -> None:
    day_dir = tmp_path / "discover/2026-12-19"
    seg_name = "22966160_20261219-21-30-30"
    seg_dir = day_dir / seg_name
    seg_dir.mkdir(parents=True)
    (seg_dir / "bcut.srt").write_text(srt(30, step=4.0), encoding="utf-8")

    cand = _drawn("semantictalk_0_120000_12192130", seg_name, 0, 120_000, ["mishap"], story="self", level=4)
    cand["source"]["directory"] = str(seg_dir)
    cand["cue_ids"] = [str(i) for i in range(1, 31)]
    cand["peaks"] = [
        {"quote": "句子12", "who": "李豆沙", "at_ms": 44_000, "why": "主峰钩子"},
        {"quote": "句子29", "who": "李豆沙", "at_ms": 112_000, "why": "次要尾巴"},
    ]
    orig_cand = json.loads(json.dumps(cand, ensure_ascii=False))
    pool = [cand]

    calls: list[str] = []

    def ask_pitch(prompt: str, accepts: Any = None) -> str:
        calls.append("pitch")
        ans = {
            "pitches": [
                {
                    "id": "C01",
                    "grade": "STRONG",
                    "title_body": "我绝不充一分钱会员！什么？有免费版？我就是抠搜怎么了！",
                    "cover_lines": ["绝不充一分钱！", "我就是抠搜怎么了"],
                    "tight_start_cue": 3,
                    "tight_end_cue": 20,
                    "peak_cue": 12,
                    "why": "嘴硬不充钱秒变认领抠搜反差",
                }
            ]
        }
        assert accepts is None or accepts(ans) == ""
        return json.dumps(ans, ensure_ascii=False)

    def ask_blind(prompt: str, accepts: Any = None) -> str:
        calls.append("blind")
        assert "句子" not in prompt
        ans = {"top_ids": ["C01"], "cards": [{"id": "C01", "verdict": "CLICK", "why": "抠搜反差一眼想点"}]}
        assert accepts is None or accepts(ans) == ""
        return json.dumps(ans, ensure_ascii=False)

    rec = dtp.assign(pool, day_dir, ask_pitch=ask_pitch, ask_blind=ask_blind)
    assert calls == ["pitch", "blind"]
    assert rec["pitches"]["semantictalk_0_120000_12192130"]["blind_rank"] == 1
    first_snapshot = json.loads(json.dumps(pool[0], ensure_ascii=False))
    dtp.assign(pool, day_dir, ask_pitch=ask_pitch, ask_blind=ask_blind)
    assert calls == ["pitch", "blind"]
    assert json.loads(json.dumps(pool[0], ensure_ascii=False)) == first_snapshot

    updated = pool[0]
    assert (updated["cue_ids"][0], updated["cue_ids"][-1]) == ("3", "20")
    assert updated["start_ms"] == 8_000 and updated["end_ms"] == 80_000
    assert updated["original_window"]["end_cue"] == 30
    assert len(updated["peaks"]) == 1 and updated["peaks"][0]["at_ms"] == 44_000

    # P3.1a conservation: when the sole primary peak lies outside [3..20] (at 112_000ms), shrinking is refused.
    cues_30 = _make_cues_map(30, step_s=4.0)
    tail_only = dict(orig_cand)
    tail_only["peaks"] = [{"quote": "句子29", "who": "李豆沙", "at_ms": 112_000, "why": "唯一主峰"}]
    refused = dtp.tighten_candidate_window(tail_only, cues_30, tight_start=3, tight_end=20, peak_cue=12, min_seconds=60.0)
    assert (refused["cue_ids"][0], refused["cue_ids"][-1]) == ("1", "30")
    assert refused["peaks"] == tail_only["peaks"]

    sel_file = tmp_path / "entry.json"
    sel_file.write_text(json.dumps({"input_pool": [updated]}, ensure_ascii=False), encoding="utf-8")
    clip_info = clip_init.clip_from_entry(
        updated,  # type: ignore[arg-type]
        cid=updated["cid"],
        recording_date="2026-12-19",
        bcut_srt=seg_dir / "bcut.srt",
        bcut_source_zero_ms=0,
        remote_root=str(tmp_path / "remote"),
        source_dir=str(seg_dir),
        selection_file=sel_file,
    )
    assert (clip_info["start_cue"], clip_info["end_cue"]) == (3, 20)
    assert clip_info["title_pitch"]["title_body"].startswith("我绝不充一分钱会员")

    cpa = FakeCpa([json.dumps({"verdict": "ACCEPT", "start_cue": 3, "end_cue": 20, "reason": "包住抠搜包袱且不含尾巴"})])
    ctx = make_ctx(tmp_path / "lane", remote=FakeRemote(), cpa=cpa, bcut_text=srt(30, step=4.0))
    ctx.state.data["clip"].update(clip_info)
    ctx.state.save()
    b_out = si.step1_boundary(ctx)
    assert b_out.ok, b_out.note
    assert "预起题封锚点" in cpa.prompts[0] and "我绝不充一分钱会员" in cpa.prompts[0]

    s_block = title_understanding.selection_block(clip_init.selection_notes(ctx.state.data["clip"]))
    assert "选片阶段预起题封方向" in s_block and "我就是抠搜怎么了" in s_block


@settings(max_examples=25, deadline=None)
@given(
    conf=st.floats(min_value=0.5, max_value=1.0, allow_nan=False, allow_infinity=False),
    grade=st.sampled_from(["STRONG", "MIDDLE", "SKIP"]),
    bverdict=st.sampled_from(["CLICK", "MIDDLE", "SKIP"]),
    brank=st.sampled_from([None, 1, 2, 4]),
    a_off=st.integers(min_value=0, max_value=10),
    b_off=st.integers(min_value=12, max_value=29),
    owner_mark=st.booleans(),
)
def test_property_title_pitch_contracts_and_tightening_idempotence(
    conf: float,
    grade: str,
    bverdict: str,
    brank: int | None,
    a_off: int,
    b_off: int,
    owner_mark: bool,
) -> None:
    cand = _drawn("prop_cid", "segA", 0, 120_000, ["mishap"], confidence=conf)
    cand["cue_ids"] = [str(i) for i in range(1, 31)]
    if owner_mark:
        cand["owner_mark"] = {"at_ms": 4_000, "text": "标记"}

    assert dtp.seat_rank_tuple(cand) == (1, 0)
    elig = dtp.eligible_for_pitch(cand, min_confidence=0.8)
    assert elig == (not owner_mark and conf >= 0.8)

    item = {"anon_id": "C01", "start_cue": 1, "end_cue": 30, "dur_s": 120.0, "transcript": "#1 [00:00] 测试字幕"}
    p_prompt = dtp.pitch_prompt([item], reading_aids="")
    assert "C01" in p_prompt

    raw_pitch = json.dumps(
        {
            "pitches": [
                {
                    "id": "C01",
                    "grade": grade,
                    "title_body": "属性测试预起标题钩子",
                    "cover_lines": ["第一行", "第二行"],
                    "tight_start_cue": 1 + a_off,
                    "tight_end_cue": 1 + b_off,
                    "peak_cue": 1 + a_off,
                    "why": "测试理由",
                }
            ]
        },
        ensure_ascii=False,
    )
    parsed_p = dtp.parse_pitch_batch(raw_pitch, ["C01"])["C01"]
    b_prompt = dtp.blind_prompt([item], {"C01": parsed_p})
    assert "C01" in b_prompt and "测试字幕" not in b_prompt

    top_ids = ["C01"] if (bverdict == "CLICK" and brank is not None) else []
    raw_blind = json.dumps(
        {"top_ids": top_ids, "cards": [{"id": "C01", "verdict": bverdict, "why": "盲读理由"}]},
        ensure_ascii=False,
    )
    parsed_b = dtp.parse_blind_ranking(raw_blind, ["C01"])["C01"]
    merged_pitch = {**parsed_p, **parsed_b}
    if brank is not None and bverdict == "CLICK":
        merged_pitch["blind_rank"] = brank

    compelling = dtp.is_compelling_pitch(merged_pitch)
    cand["title_pitch"] = merged_pitch
    rescued = dtp.rescues_content_floor(cand)
    pts = dtp.pitch_points(cand)
    rk = dtp.seat_rank_tuple(cand)
    gated = dtp.gate(cand, [cand])

    assert (gated is None) == compelling
    assert rescued == (grade == "STRONG" and bverdict == "CLICK")
    assert (pts > 0.0) == rescued
    assert (rk[0] == 0) == rescued

    cues_map = _make_cues_map(30, step_s=4.0)
    cand["peaks"] = [{"quote": "台词", "who": "李豆沙", "at_ms": a_off * 4000, "why": "锚点"}]
    t1 = dtp.tighten_candidate_window(
        cand,
        cues_map,
        tight_start=1 + a_off,
        tight_end=1 + b_off,
        peak_cue=1 + a_off,
        min_seconds=60.0,
    )
    t2 = dtp.tighten_candidate_window(
        t1,
        cues_map,
        tight_start=1 + a_off,
        tight_end=1 + b_off,
        peak_cue=1 + a_off,
        min_seconds=60.0,
    )
    assert t1 == t2

    with tempfile.TemporaryDirectory() as tmp:
        rec = dtp.assign(
            [dict(cand)],
            Path(tmp),
            ask_pitch=lambda _p, accepts=None: raw_pitch,
            ask_blind=lambda _p, accepts=None: raw_blind,
            min_confidence=0.8,
        )
        assert rec["schema"] == dtp.SCHEMA
        summary = dtp.run_day_pitches(
            "2026-12-19",
            [dict(cand)],
            Path(tmp),
            ask_pitch=lambda _p, accepts=None: raw_pitch,
            ask_blind=lambda _p, accepts=None: raw_blind,
        )
        assert summary["status"] == "OK"
