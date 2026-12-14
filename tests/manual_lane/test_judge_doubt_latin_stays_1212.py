"""A thumbnail reader's doubt about a Latin letter or a digit does not move it to the second font (h1212-v3-finish-4 item 3).

Admin ruling a Latin word follows the cover's main font (1587650: 「SC」 moved to ZCOOL KuaiLe read as 「5C」).  The judge-doubt
route was the one way left to send a letter there: the judge reads S as 5, the measure finds the two alike in the main font, and the S went to
the second font, where it is measured unlike a 5 and still read as one.  Now such a doubt is COVER_GLYPH_AMBIGUOUS, like any look-alike pair on
one cover: the cover stays as drawn and the step-9 review is told to look at that character.  Chinese characters keep the 12-07 route
(426670 「狗」 read as 「拘」: the second font).  The pinned skill's glyph_twins, and the lane's post-render check and review notice."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import title_skill_pin

from src.autoslice.manual_lane import cover_thumb, written_cover_review

REPO = Path(__file__).resolve().parents[2]
MAIN = REPO / "assets/lidousha/fonts/SmileySans-Oblique.ttf"
SECOND = REPO / "assets/lidousha/fonts/ZCOOLKuaiLe-Regular.ttf"
GLYPHS = title_skill_pin.scripts_dir() / "glyph_twins.py"


@pytest.fixture
def glyphs():
    if not GLYPHS.is_file():
        pytest.skip("pinned skill not available")
    spec = importlib.util.spec_from_file_location("judge_doubt_glyphs", GLYPHS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_latin_letter_the_judge_doubted_stays_in_the_main_font_and_is_ambiguous(glyphs):
    got = glyphs.doubt([str(MAIN), str(SECOND)], "I", "l")             # SmileySans draws I and l alike; ZCOOL KuaiLe draws them apart
    assert got["status"] == glyphs.STATUS_AMBIGUOUS and "font" not in got and got["gap"] <= got["side"]
    assert "「I」" in got["reason"] and "「l」" in got["reason"]
    assert glyphs.split("把Il看成", [str(MAIN), str(SECOND)], forced=("I",)) == [("把Il看成", None)]     # never forced


def test_the_post_render_check_keeps_the_cover_and_the_review_is_told(monkeypatch, tmp_path):
    image = tmp_path / "c.png"
    image.write_bytes(b"cover")
    failed = {"status": "FAIL", "punch_legible": False, "reason": "「I」被写成了「l」", "doubts": [["I", "l"]]}
    monkeypatch.setattr(cover_thumb, "check_thumb", lambda *_a, **_k: (dict(failed), []))
    ambiguous = {"status": "COVER_GLYPH_AMBIGUOUS", "shown": "I", "read_as": "l", "gap": 3, "side": 11,
                 "reason": "缩略图判官把封面字里的「I」读成了「l」，这两个字符在封面字体里画成同一个样子"}
    verdict, _ = cover_thumb.post_render(None, "c", image=image, lines=["把Il看成"], identity="", width=180, measure=lambda pairs: [ambiguous])
    assert verdict["status"] == "PASS" and verdict["glyph_doubts"] == [ambiguous]      # not a veto, not a redraw in another font
    notice = written_cover_review.glyph_notice(None, verdict)
    assert notice["状态"] == "COVER_GLYPH_AMBIGUOUS" and notice["易混字符对"] == [["I", "l"]] and "「I」" in notice["原因"]
    switch = {"status": "COLLISION_SWITCH", "shown": "狗", "read_as": "拘", "gap": 3, "side": 11, "font": str(SECOND)}
    verdict, _ = cover_thumb.post_render(None, "c", image=image, lines=["狗"], identity="", width=180, measure=lambda pairs: [switch])
    assert verdict["status"] == "FAIL" and verdict["glyph_doubts"] == [switch]         # a Chinese character: redrawn in the second font
