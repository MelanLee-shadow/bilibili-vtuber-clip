"""The writer supplies semantic beats. The old short-text layouts retain their per-row display limits."""

from __future__ import annotations

import json
import re

from test_title_regen_and_blur import _cand, _ctx

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.lane_rules import rules

COVER = rules("cover")
PUNCH = COVER["punch_line_max_chars"]


def _answer(lines):
    return json.dumps({"candidates": [_cand("【李豆沙】她半分钟后真的破防了")], "recommended": 0, "cover_lines": lines},
                      ensure_ascii=False)


def test_the_caps_are_the_renderers_per_line_cap_and_carry_their_basis():
    """(994598800) set 16 and 7 from pixel floors; the renderer has refused a line over 9 since 10-18, so a
    16-character first line was always written, refused at the renderer and shortened."""
    assert si.cover_line_limits() == (COVER["first_line_max_chars"], PUNCH) == (9, 9)
    assert "渲染器" in COVER["punch_line_max_chars_source"] and "模板" in COVER["first_line_max_chars_source"]
    source = si.COVER_RENDERER.read_text(encoding="utf-8")
    body = source[source.index("def _check_lines"):]
    assert re.search(r"len\(ln\['text'\]\) > (\d+)", body).group(1) == str(PUNCH)


def test_the_overflow_sentence_names_the_line_and_its_limit_and_is_empty_when_all_fit():
    assert si.cover_lines_overflow(["九个字的情境一行啊", "九个字的笑点行啊啊"]) == ""
    assert f"笑点行最多 {PUNCH} 字" in si.cover_lines_overflow(["情境", "这是十个字的笑点行啊"])
    assert "第一行最多" in si.cover_lines_overflow(["长" * (COVER["first_line_max_chars"] + 1), "笑点"])
    assert si.cover_lines_overflow(["只有一行但是太长了啊啊"]) != ""        # a single line is the punchline


def test_a_text_within_the_caps_is_not_rewritten(tmp_path):
    ctx, cpa, _ = _ctx(tmp_path, [_answer(["九个字的情境一行啊", "九个字的笑点行啊啊"])], frames={"chosen": None, "checked": []})
    assert si.step6_title_cover(ctx).ok
    assert "title-regen-1" not in cpa.calls and not any(c.startswith(("cover-text-fix", "title-cover-retry"))
                                                         for c in cpa.calls)


def test_the_title_prompt_leaves_the_length_to_the_writer_prompt(tmp_path):
    ctx, cpa, _ = _ctx(tmp_path, [_answer(["情境", "七个字的笑点行"])], frames={"chosen": None, "checked": []})
    assert si.step6_title_cover(ctx).ok
    assert "封面的大字行" not in cpa.title_prompts[0] and f"第一行最多 {COVER['first_line_max_chars']} 个字" not in cpa.title_prompts[0]


def test_long_beats_reach_layout_without_a_character_budget(tmp_path):
    lines = ["我想把刚刚没说完的那句话说清楚" * 3, "然后我就忘了刚才想说什么了"]
    ctx, cpa, _ = _ctx(tmp_path, [_answer(lines)], frames={"chosen": None, "checked": []})
    result = si.pick_title(ctx)
    assert result[1] == lines
    assert len(cpa.title_prompts) == 1
