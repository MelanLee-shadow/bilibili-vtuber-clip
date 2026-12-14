"""V3 Module 2 & Module 5 lock tests:
1. High-tension reading cue constraints in `title_understand.md` and `title_understand_merge.md`.
2. Candidate-level inline cover pairing (`cover_mode`, `cover_lines`, `cover_script`), polish inheritance,
   subset checking on `cover_script`, top-level `candidates.json` sync, skipping `_other_landing` when inline
   cover exists, and clearing `cover_script` on downstream `cover_lines` rewrites.
3. Step 6 `lean` chain `1 -> 2/3` parallel writing judge (`QUALITY_RUNS=1`, `QUALITY_REVIEW_RUNS=3`,
   `title_judge` default `writing=True`).
4. Step 9 review anti-overreach hard gates (`review.md` item 4 restriction, `apply_fixes` pure-style rewrite block,
   and `_title_fix` `writing=True` + `pairing` + `cover_is_subset` hard rejection).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import JUDGE_PASS, QUALITY_PASS, FakeCpa, FakeRemote, accept_title, cover_fail, make_ctx, quality_fail, srt
from test_review_once import BOUNDARY, SUBS_REWIND, TITLE, TITLE_REWIND, _package, _review, _run as _run_e2e, _srt
from test_pipeline_fake_e2e import ScriptedCpa

from src.autoslice.manual_lane import lane_rules, stage_impl as si, stage_package as sp
from src.autoslice.manual_lane import step6_title, title_acceptance, title_authority, title_lean, title_pair
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "assets/manual_lane/prompts"
LAYERED_READING = json.dumps({
    "main_line": "李豆沙嘴硬后半分钟当场急眼",
    "landings": [
        {"quote": "我才不买呢，顶多买一点", "who": "李豆沙", "cues": [2], "why": "嘴硬后秒拆台", "picked": True, "layer": 1},
        {"quote": "那你知道我在直播还给我打电话", "who": "李豆沙", "cues": [3], "why": "反问急眼", "picked": True, "layer": 1},
    ],
    "who_is_who": [],
    "side_topics": [],
    "host_role": "主角",
    "host_role_why": "第2、3句是她的主线",
    "pairing": "互相解释",
    "topic_cues": [2],
    "answer_cues": [3],
}, ensure_ascii=False)


# ----- 1. Reading-layer high-tension cue constraints ----------------------------------------------------------------
def test_reading_prompts_preserve_pairing_schema_and_ban_low_tension_setup_cues():
    for name in ("title_understand.md", "title_understand_merge.md"):
        text = (PROMPTS_DIR / name).read_text(encoding="utf-8")
        for key in ('"pairing":', '"topic_cues": []', '"answer_cues": []'):
            assert key in text, f"{name} must keep {key}"
        assert "高潮/次高潮字幕句" in text
        assert "开场寒暄" in text and "同一组" in text


def test_writer_and_review_prompts_encode_v3_inline_cover_and_review_limits():
    title_md = (PROMPTS_DIR / "title.md").read_text(encoding="utf-8")
    for token in ("cover_mode", "cover_lines", '"cover_mode":'):
        assert token in title_md
    assert "cover_script" not in title_md
    lean_md = (PROMPTS_DIR / "title_lean_writer.md").read_text(encoding="utf-8")
    assert "cover_lines_tiers" not in lean_md and "cover_script" not in lean_md
    assert "cover_mode" in lean_md and "cover_lines" in lean_md
    review_md = (PROMPTS_DIR / "review.md").read_text(encoding="utf-8")
    assert "{pair_fault_kinds}" in review_md and "发布硬门由代码检查，不是退回理由" in review_md   # h1212-v3-finish-2
    assert "措辞偏好只记 notes" in review_md


# ----- 2. Candidate-level inline cover pairing & dual-track sync ----------------------------------------------------
def test_inline_cover_helpers_and_cover_subset_gate():
    names = ["李豆沙", "礼墨Sumi"]
    fallback = ["默认第一行", "默认第二行"]
    c_blocks = {
        "title": "【李豆沙】嘴硬说绝不氪金结果半分钟就真香了",
        "cover_mode": "blocks",
        "cover_lines": ["旗子立太早", "半分钟后", "当场打脸"],
        "checks": {"ok": True, "failed": [], "reasons": [], "score": 14},
    }
    assert title_pair.cand_cover_lines(c_blocks, fallback) == ["旗子立太早", "半分钟后", "当场打脸"]
    title_pair.apply(c_blocks, fallback, names)
    assert c_blocks["checks"]["ok"] is True

    bad_sub = {
        "title": "【李豆沙】嘴硬说绝不氪金结果半分钟就真香了",
        "cover_mode": "blocks",
        "cover_lines": ["嘴硬说绝不氪金", "结果半分钟真香"],
        "checks": {"ok": True, "failed": [], "reasons": [], "score": 14},
    }
    title_pair.apply(bad_sub, fallback, names)
    assert bad_sub["checks"]["ok"] is False
    assert title_pair.RULE in bad_sub["checks"]["failed"]

    c_giant = {"title": "【李豆沙】测试", "cover_mode": "giant"}
    assert title_pair.cand_cover_lines(c_giant, fallback) == fallback


def test_non_recommended_polish_inherits_inline_cover_syncs_to_candidates_and_skips_other_landing(tmp_path, monkeypatch):
    monkeypatch.setattr(lane_rules, "title_chain", lambda: "lean")
    writer_ans = json.dumps({
        "candidates": [
            {
                "landing": 1,
                "archetype": "②荒诞现场铺垫+当场破防",
                "title_body": "嘴硬说顶多买一点",
                "polished_title_body": "嘴硬说顶多买一点！",
                "on_stage": ["李豆沙"],
                "cover_mode": "giant",
                "cover_lines": ["死鸭子嘴硬", "钱包保不住"],
                
            },
            {
                "landing": 2,
                "archetype": "①关系霸道/吃醋/禁令直出",
                "title_body": "但是呢明知我在直播还打电话过来",
                "polished_title_body": "明知我在直播还打电话过来！",
                "on_stage": ["李豆沙"],
                "cover_mode": "blocks",
                "cover_lines": ["直播突然响铃", "谁敢这时候打"],
                
            },
        ],
        "recommended": 0,  # recommended points to landing 1, while p1 (landing 2) wins pick_order!
        "pair": {"title_carries": "接电话质问", "cover_carries": "直播突发来电", "loudest_on": "标题"},
        "cover_lines": ["死鸭子嘴硬", "钱包保不住"],
        "pick_order": ["p1", "o1", "p0", "o0"],
        "picks": {
            "p1": {"grade": "很不错", "why": "冲击强"},
            "o1": {"grade": "还可以", "why": "原稿"},
            "p0": {"grade": "一般", "why": "次选"},
            "o0": {"grade": "一般", "why": "次选"},
        },
    }, ensure_ascii=False)
    cpa = FakeCpa([writer_ans], readings=LAYERED_READING)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】明知我在直播还打电话过来！"
    assert picked[1] == ["直播突然响铃", "谁敢这时候打"]
    # Skipped _other_landing blind rewrite despite recommended=0 (landing 1) != chosen (landing 2)!
    assert not any(c.startswith("cover-text-fix") for c in cpa.calls)
    # Judge received candidate 1's own inline cover_lines, not top-level candidate 0's cover_lines
    q_prompt = cpa.prompts[cpa.calls.index("title-judge-r0-q1")]        # full writing+pair judge runs on the candidate's own cover lines
    assert "直播突然响铃 / 谁敢这时候打" in q_prompt and "死鸭子嘴硬" not in q_prompt

    cands_doc = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert cands_doc["cover_mode"] == "blocks"
    assert cands_doc["cover_lines"] == ["直播突然响铃", "谁敢这时候打"]
    assert "cover_script" not in cands_doc
    assert cands_doc["chosen"]["polish_of"] == 1
    assert "cover_script" not in cands_doc["chosen"]


# ----- 3. Lean chain 1 -> 2/3 parallel writing judge ----------------------------------------------------------------
# ----- 4. Step 9 review anti-overreach hard gates -------------------------------------------------------------------


def test_pair_only_failure_skips_same_family_cover_twin_without_wasting_judge_slot(tmp_path, monkeypatch):
    monkeypatch.setattr(lane_rules, "title_chain", lambda: "lean")
    writer_ans = json.dumps({
        "candidates": [
            {
                "landing": 1, "archetype": "⑥暴论/奇妙比喻锐评",
                "title_body": "三人穿婚纱站一起，旁边那位根本就是纯花童好吧",
                "polished_title_body": "三人穿婚纱站一起，旁边那位连伴娘都不像，就是纯花童好吧！",
                "on_stage": ["李豆沙"], "cover_mode": "giant",
                "cover_lines": ["发来婚纱款立牌", "硬说是结婚照"], 
            },
            {
                "landing": 1, "archetype": "⑥暴论/奇妙比喻锐评",
                "title_body": "三人穿婚纱也算结婚照？站边上分明就是纯花童！",
                "polished_title_body": "三人穿婚纱也算结婚照？站边上连伴娘都不像，纯花童好吧！",
                "on_stage": ["李豆沙"], "cover_mode": "blocks",
                "cover_lines": ["三人穿婚纱立牌", "这也能叫结婚照？"],
                
            },
            {
                "landing": 2, "archetype": "①关系霸道/吃醋/禁令直出",
                "title_body": "明知我在直播还打电话过来",
                "polished_title_body": "明知我在直播还打电话过来！",
                "on_stage": ["李豆沙"], "cover_mode": "giant",
                "cover_lines": ["直播突然响铃", "谁敢这时候打"], 
            },
        ],
        "recommended": 0,
        "pair": {"title_carries": "纯花童比喻吐槽", "cover_carries": "三人结婚照说法立靶", "loudest_on": "标题"},
        "cover_lines": ["发来婚纱款立牌", "硬说是结婚照"],
        "pick_order": ["p0", "o0", "p1", "o1", "p2", "o2"],
        "picks": {
            "p0": {"grade": "很不错", "why": "比喻鲜活"},
            "o0": {"grade": "很不错", "why": "原稿"},
            "p1": {"grade": "很不错", "why": "微剧场对白"},
            "o1": {"grade": "还可以", "why": "备选"},
            "p2": {"grade": "一般", "why": "第二落点"},
            "o2": {"grade": "一般", "why": "第二落点"},
        },
    }, ensure_ascii=False)
    pair_fail_q = json.dumps({
        **json.loads(QUALITY_PASS),
        "pair": {"division_holds": False, "order_ok": True, "why": "平淡物件陈述"},
        "overall": "FAIL", "fail_reasons": ["封面字偏平淡前情说明"],
    }, ensure_ascii=False)

    class _PairFailFirst(FakeCpa):
        def _judge_answer(self, call_id):
            if "-q" in call_id:
                return pair_fail_q if call_id.startswith("title-judge-r0-q") else QUALITY_PASS
            return super()._judge_answer(call_id)

    cpa = _PairFailFirst([writer_ans], readings=LAYERED_READING)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】三人穿婚纱也算结婚照？站边上连伴娘都不像，纯花童好吧！"
    judge_calls = [c for c in cpa.calls if c.startswith("title-judge")]
    assert judge_calls == [
        "title-judge-r0-1", "title-judge-r0-q1", "title-judge-r0-q2",
        "title-judge-r0c2-1", "title-judge-r0c2-q1", "title-judge-r0c2-q2",
    ]
