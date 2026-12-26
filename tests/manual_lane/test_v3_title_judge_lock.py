"""V3 lock tests, ported to the writer:
1. High-tension reading cue constraints in `title_understand.md`.
2. Candidate-level inline cover pairing (`cover_lines`) and the `cover_repeats_title` gate.
3. Each candidate is judged with its own inline cover lines; a pair the pair judge fails makes way for the next one.
"""

from __future__ import annotations

import json
from pathlib import Path

from fakes import FakeCpa, FakeRemote, make_ctx, pair_fail, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import title_pair
from src.autoslice.manual_lane.runner import StepOutcome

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


def _pair(landing: int, body: str, cover: list[str]) -> dict:
    return {"sells": "事", "landing": landing, "pairing": "封面演、标题给第二样东西", "title_body": body,
            "cover_lines": cover, "on_stage": ["李豆沙"], "involved": [], "support": "", "why": "fake"}


# ----- 1. Reading-layer high-tension cue constraints ----------------------------------------------------------------
def test_reading_prompts_preserve_pairing_schema_and_ban_low_tension_setup_cues():
    for name in ("title_understand.md",):
        text = (PROMPTS_DIR / name).read_text(encoding="utf-8")
        for key in ('"pairing":', '"topic_cues": []', '"answer_cues": []'):
            assert key in text, f"{name} must keep {key}"
        assert "高潮/次高潮字幕句" in text
        assert "开场寒暄" in text and "同一组" in text


def test_review_prompt_keeps_its_limits():
    review_md = (PROMPTS_DIR / "review.md").read_text(encoding="utf-8")
    assert "{pair_fault_kinds}" in review_md and "发布硬门由代码检查，不是退回理由" in review_md   # h1212-v3-finish-2
    assert "措辞偏好只记 notes" in review_md


# ----- 2. Candidate-level inline cover pairing & dual-track sync ----------------------------------------------------
def test_inline_cover_helpers_and_cover_repeats_title_gate():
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

    overlap = {
        "title": "【李豆沙】嘴硬说绝不氪金结果半分钟就真香了",
        "cover_mode": "blocks",
        "cover_lines": ["嘴硬说绝不氪金", "结果半分钟真香"],
        "checks": {"ok": True, "failed": [], "reasons": [], "score": 14},
    }
    title_pair.apply(overlap, fallback, names)
    assert overlap["checks"]["ok"] is True        # taken from the title with characters deleted: overlap, not a repeat

    bad_sub = {
        "title": "【李豆沙】嘴硬说绝不氪金结果半分钟就真香了",
        "cover_mode": "blocks",
        "cover_lines": ["嘴硬说绝不氪金", "结果半分钟就真香了"],
        "checks": {"ok": True, "failed": [], "reasons": [], "score": 14},
    }
    title_pair.apply(bad_sub, fallback, names)
    assert bad_sub["checks"]["ok"] is False
    assert title_pair.RULE in bad_sub["checks"]["failed"]

    c_giant = {"title": "【李豆沙】测试", "cover_mode": "giant"}
    assert title_pair.cand_cover_lines(c_giant, fallback) == fallback


def test_pair_only_failure_skips_same_family_cover_twin_without_wasting_judge_slot(tmp_path):
    writer_ans = json.dumps({"candidates": [
        _pair(1, "嘴硬说顶多买一点", ["死鸭子嘴硬", "钱包保不住"]),
        _pair(1, "结果她还是忍不住买了", ["死鸭子嘴硬", "钱包保不住"]),
        _pair(2, "明知我在直播还打电话过来", ["直播突然响铃", "谁敢这时候打"]),
    ], "order": [0, 1, 2]}, ensure_ascii=False)
    cpa = FakeCpa([writer_ans], readings=LAYERED_READING, pair=[pair_fail(why="封面字偏平淡前情说明")])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】明知我在直播还打电话过来"
    assert picked[1] == ["直播突然响铃", "谁敢这时候打"]
    judge_calls = [c for c in cpa.calls if c.startswith("title-judge")]
    assert judge_calls[:3] == ["title-judge-r0-1", "title-judge-r0-pair1", "title-judge-r0-pair2"]
    assert judge_calls[3:6] == ["title-judge-r0c2-1", "title-judge-r0c2-pair1", "title-judge-r0c2-pair2"]
    first = cpa.prompts[cpa.calls.index("title-judge-r0-pair1")]
    second = cpa.prompts[cpa.calls.index("title-judge-r0c2-pair1")]
    assert "死鸭子嘴硬" in first and "直播突然响铃" in second and "直播突然响铃" not in first
    assert "互相解释" not in first                        # the reading's pairing never reaches the pair judge
    cands_doc = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert cands_doc["cover_lines"] == ["直播突然响铃", "谁敢这时候打"]
    assert cands_doc["cover_mode"] == "giant"                 # two lines: one band (title_pair.mode_of)
