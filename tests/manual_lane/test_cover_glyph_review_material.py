"""A lone 0 that no font draws apart from its look-alikes (COVER_GLYPH_AMBIGUOUS) reaches the step 9 review material by name (TASK-5).

Render does not block on it.  The renderer's own record of the glyphs it drew (render.json glyph) is written with the picture that IS cover.png
(`written_cover_review.cover_record`, from step 6's `place_cover` and step 9's `_apply`), and the package review's cover material
(`written_cover_review`) names the character, the line it stands in and the reason, so the judge looks at that character."""
import ast
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from src.autoslice.manual_lane import review_cover, step6_cover_round
from src.autoslice.manual_lane import written_cover_review as wcr
from src.autoslice.manual_lane.written_cover_review import written_cover_review

REASON = "封面字里单独的「0」画不清：the slashed 0 is drawn like 8 at this size; the second font is no better"
AMBIGUOUS = {"schema": "cover-glyph-twins.v1", "status": "COVER_GLYPH_AMBIGUOUS", "reason": REASON, "zero_slash": True, "words": [],
             "zeros": [{"text": "看成0键", "index": 2, "size": 128, "font": "second", "status": "COVER_GLYPH_AMBIGUOUS", "ok": False,
                        "reason": "the slashed 0 is drawn like 8 at this size; the second font is no better"}]}
CLEAN = {"schema": "cover-glyph-twins.v1", "status": "OK", "zero_slash": True, "words": [],
         "zeros": [{"text": "看成0键", "index": 2, "size": 128, "font": "second", "status": "MOVED_TO_SECOND", "ok": True}]}
PNG = b"\x89PNG\r\n\x1a\ncover-bytes"
SRC = Path(__file__).resolve().parents[2] / "src" / "autoslice" / "manual_lane"


def written_clip(tmp_path, glyph, applied=False):
    """A clip directory as step 6's `place_cover` leaves it: cover.png, choose.json with the record of the picture written."""
    clip = tmp_path / "clip"
    cand = clip / "cover/cand"
    cand.mkdir(parents=True)
    (cand / "screenshot.png").write_bytes(PNG)
    verdict = {"image_sha256": hashlib.sha256(PNG).hexdigest(), "overall": "PASS", "cid": "screenshot"}
    written = step6_cover_round.place_cover(clip / "cover/cover.png", cand, "screenshot", SimpleNamespace(applied=False), {"screenshot": verdict}, glyph)
    (cand / "choose.json").write_text(json.dumps({"chosen": "screenshot", "rows": [], "cover": written}), encoding="utf-8")
    return clip, written


def test_the_review_material_names_the_lone_zero_that_ended_ambiguous_and_why(tmp_path):
    clip, written = written_clip(tmp_path, AMBIGUOUS)
    assert written["glyph"]["status"] == "COVER_GLYPH_AMBIGUOUS"            # recorded with the picture, not guessed afterwards
    material = written_cover_review(clip)
    assert "COVER_GLYPH_AMBIGUOUS" in material and "看成0键" in material and REASON in material
    notice = json.loads(material)["glyph_ambiguous"]
    assert notice["画不清的单独0"] == [{"字符": "0", "所在行": "看成0键", "位置": 2, "画在": "second", "原因": AMBIGUOUS["zeros"][0]["reason"]}]
    assert json.loads(material)["verdict"]["overall"] == "PASS"             # the verdict of the picture is still there, beside the notice


def test_a_cover_whose_glyphs_are_clean_or_unrecorded_has_the_material_it_had(tmp_path):
    for glyph in (CLEAN, None, {}):
        clip, written = written_clip(tmp_path / ("c" if glyph else "n") / str(id(glyph)), glyph)
        assert wcr.glyph_notice(glyph) is None and ("glyph" in written) == bool(glyph)
        assert set(json.loads(written_cover_review(clip))) == {"written", "file", "verdict"}
