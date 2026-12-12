"""The cover text length is held where the cover text is written (step 6, 70-cover), not found out at the renderer.

The most characters a line may have come from lane_rules `cover` and are the skill renderer's own per-line cap (skill
section 5, render_cover.py's _check_lines): the writer's prompt states them, a line over them is mended in the title half
(only that line), and a text within them is never shortened for the layout."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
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
    scripts = os.environ.get("MANUAL_LANE_COVER_SKILL_SCRIPTS")
    if not scripts:
        pytest.skip("MANUAL_LANE_COVER_SKILL_SCRIPTS names no skill checkout")
    source = (Path(scripts) / "render_cover.py").read_text(encoding="utf-8")
    body = source[source.index("def _check_lines"):]
    assert re.search(r"len\(ln\['text'\]\) > (\d+)", body).group(1) == str(PUNCH)


def test_the_overflow_sentence_names_the_line_and_its_limit_and_is_empty_when_all_fit():
    assert si.cover_lines_overflow(["九个字的情境一行啊", "九个字的笑点行啊啊"]) == ""
    assert f"笑点行最多 {PUNCH} 字" in si.cover_lines_overflow(["情境", "这是十个字的笑点行啊"])
    assert "第一行最多" in si.cover_lines_overflow(["长" * (COVER["first_line_max_chars"] + 1), "笑点"])
    assert si.cover_lines_overflow(["只有一行但是太长了啊啊"]) != ""        # a single line is the punchline


def test_a_too_long_line_does_not_throw_out_the_rounds_titles_and_only_that_line_is_mended(tmp_path):
    """11-24 178410: a cover line one character over the limit failed all eight titles of the round, twice.  Now the
    line over the cap is mended in the title half (the other line kept), and nothing is shortened at the renderer."""
    mended = json.dumps({"cover_lines": ["情境", "九个字的笑点行啊啊"], "column_rows": [
        {"text": "情境", "punch": False}, {"text": "九个字的", "punch": True},
        {"text": "笑点行", "punch": True}, {"text": "啊啊", "punch": True}]}, ensure_ascii=False)
    ctx, cpa, _ = _ctx(tmp_path, [_answer(["情境", "这是十个字的笑点行啊"]), mended], frames={"chosen": None, "checked": []})
    out = si.step6_title_cover(ctx)
    assert out.ok, (out.reason, out.note)
    assert "title-regen-1" not in cpa.calls and "cover-text-fix-1" in cpa.calls
    assert not any(c.startswith("title-cover-retry") for c in cpa.calls)
    prompt = cpa.prompts[cpa.calls.index("cover-text-fix-1")]
    assert "笑点行最多 9 字" in prompt and "逐字保留" in prompt and "情境 / 这是十个字的笑点行啊" in prompt
    cands = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert cands["forced"] is False and cands["cover_lines"] == ["情境", "九个字的笑点行啊啊"]


def test_a_text_within_the_caps_is_not_rewritten(tmp_path):
    ctx, cpa, _ = _ctx(tmp_path, [_answer(["九个字的情境一行啊", "九个字的笑点行啊啊"])], frames={"chosen": None, "checked": []})
    assert si.step6_title_cover(ctx).ok
    assert "title-regen-1" not in cpa.calls and not any(c.startswith(("cover-text-fix", "title-cover-retry"))
                                                         for c in cpa.calls)


def test_the_title_prompt_states_the_caps_before_anything_is_written(tmp_path):
    ctx, cpa, _ = _ctx(tmp_path, [_answer(["情境", "七个字的笑点行"])], frames={"chosen": None, "checked": []})
    assert si.step6_title_cover(ctx).ok
    assert f"封面的大字行" in cpa.title_prompts[0] and f"），最多 {PUNCH} 个字" in cpa.title_prompts[0]
    assert f"第一行最多 {COVER['first_line_max_chars']} 个字" in cpa.title_prompts[0]
