"""V3 Module 3, Module 4 & Multi-Font Routing lock tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from src.autoslice import cover_style_rotation as rot
from src.autoslice.manual_lane import cover_blocks as lane, cover_fonts, step6_cover_round

REPO = Path(__file__).resolve().parents[2]
PROMPTS = REPO / "assets/manual_lane/prompts"


def test_style_table_declares_available_font_pool_and_routing_config():
    table = rot.load_table(rot.REPO_TABLE)
    pool = table["font_pool"]
    expected = {"rounded_heavy", "sans_heavy"}
    if (REPO / "config/title_skill_source.json").is_file():
        expected.add("zhenyan")
    assert set(pool) == expected
    for mode in ("giant", "giant_soft", "blocks_short", "blocks_dense"):
        assert table["font_routing"][mode] and set(table["font_routing"][mode]) <= expected
    assert pool["rounded_heavy"]["file"] == "ResourceHanRoundedCN-Heavy.ttf"
    assert pool["sans_heavy"]["file"] == "SourceHanSansSC-Heavy.otf"
    script = cover_fonts.remote_stage_script("/w/assets/fonts/RuiZiZhenYan.ttf", "/r")
    assert script.startswith("mkdir -p /r/cover/fonts /r/cover/cand\n")
    assert "ResourceHanRoundedCN-Heavy.ttf" in script and "SourceHanSansSC-Heavy.otf" in script


def test_adopted_problem_allows_wrapping_long_cjk_line_without_space_mismatch():
    blocks = [{"rows": ["说是三人结婚照"]}, {"rows": ["美胡在旁边", "就是纯花童"]}]
    assert lane.adopted_problem(blocks, ["说是三人结婚照", "美胡在旁边就是纯花童"]) == ""
    assert lane.adopted_problem(blocks, ["说是三人结婚照", "就是纯花童"]) != ""


def test_capacity_text_adds_top_chest_banner_guidance_on_centered_face():
    cap = {"capacity": {
        "head": {"punch_120px_clear": {"rows": 1, "chars": 9, "by_rows": {"1": 9}}},
        "left": {"punch_120px_clear": None},
        "right": {"punch_120px_clear": {"rows": 3, "chars": 3}},
        "chest": {"punch_120px_clear": {"rows": 1, "chars": 5}, "punch_120px_lower_ok": {"rows": 1, "chars": 12}},
    }}
    assert "优先采用 head 单行顶空横幅 + chest 下胸横幅" in lane.capacity_text(cap)


def test_try_blocks_short_circuits_giant_mode_and_forwards_cover_script_and_punch_line(tmp_path, monkeypatch):
    import test_cover_blocks_prod as bp
    bp.lane_rules(monkeypatch)
    clip = tmp_path / "clip"
    (clip / "title").mkdir(parents=True)
    (clip / "title/candidates.json").write_text(json.dumps({"cover_mode": "giant", "cover_lines": ["理性讨论", "C真的很大吗"]}), encoding="utf-8")
    cv = SimpleNamespace(ctx=SimpleNamespace(clip_dir=clip, remote_dir="/r"), job=dict(bp.Cv.job), calls=[])
    ran, asked = [], []
    out_giant = lane.try_blocks(cv, bp.WINNER, ["理性讨论", "C真的很大吗"], run=bp.fake_run([], ran), ask=bp.fake_ask([], asked), **bp.KW)
    assert not out_giant.applied and "极简巨字模态" in out_giant.reason and ran == [] and asked == []

    (clip / "title/candidates.json").write_text(json.dumps({
        "cover_mode": "blocks",
        "cover_lines": ["李豆沙再温和", "两边都有仇", "（已拔耳机线）"],
    }, ensure_ascii=False), encoding="utf-8")
    three_blocks = {"blocks": [
        {"rows": ["李豆沙", "再温和"], "zone": "left", "punch": False, "who": "李豆沙"},
        {"rows": ["两边都有仇"], "zone": "chest", "punch": True, "who": "李豆沙"},
        {"rows": ["（已拔耳机线）"], "zone": "right", "punch": False, "who": ""},
    ]}
    thumb_seen = []
    out_blk = lane.try_blocks(
        cv, bp.WINNER, ["李豆沙再温和", "两边都有仇", "（已拔耳机线）"],
        run=bp.fake_run([bp.rendered()], ran),
        ask=bp.fake_ask([three_blocks], asked),
        fact_check=lambda lines: (True, ""),
        thumb=lambda cid, lines, punch_line=None: thumb_seen.append((cid, lines, punch_line)) or {"status": "PASS"},
        **bp.KW,
    )
    assert out_blk.applied
    assert "这一步只排版" in asked[0][1] and "（已拔耳机线）" in asked[0][1]
    assert thumb_seen == [("screenshot-blocks", ["李豆沙 再温和", "两边都有仇", "（已拔耳机线）"], "两边都有仇")]


def test_cover_thumb_prompt_explicitly_focuses_punch_line_and_pick_free_skips_unrecognizable_talk_face():
    tpl = (PROMPTS / "cover_thumb.md").read_text(encoding="utf-8")
    # 12-12 (213850): the reader copies the words blind; which block is the punchline is the job's punch_line, compared in code
    assert "{punch_line}" not in tpl and "{lines}" not in tpl and "拆成" in tpl and "最后一行" not in tpl

    from test_cover_u608_round2 import _Cover, _row
    cv = _Cover([_row("screenshot", 15, 360), _row("emote", 12, 360)])
    cv.spec = {}
    verdicts = {
        "screenshot": {"status": "PASS", "face_recognizable": False, "punch_legible": True},
        "emote": {"status": "PASS", "face_recognizable": True, "punch_legible": True},
    }
    cv.thumb = lambda cid, lines, identity, punch_line=None: cv.thumbs.setdefault(cid, verdicts[cid])
    picked = step6_cover_round.pick_free(cv, ["松口松口", "不要吃我呀"], "id")
    assert picked is not None and picked.chosen == "emote"
