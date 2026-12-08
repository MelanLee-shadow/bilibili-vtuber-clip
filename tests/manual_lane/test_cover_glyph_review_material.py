"""A lone 0 that no font draws apart from its look-alikes (COVER_GLYPH_AMBIGUOUS) reaches the step 9 review material by name (2010-06-11, TASK-5).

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


def test_both_steps_write_the_record_of_the_picture_through_the_one_definition():
    """Step 6's `place_cover` and step 9's `_apply` build `choose.json["cover"]` with `cover_record`, and give it the renderer's glyph record."""
    for name, fn_name, source_of_glyph in (("step6_cover_round.py", "place_cover", "glyph"), ("review_cover.py", "_apply", "glyph")):
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == fn_name)
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "cover_record"]
        assert calls and any(source_of_glyph in ast.unparse(arg) for call in calls for arg in call.args), (name, fn_name)
        assert not any(isinstance(n, ast.Dict) and {"image_sha256", "source", "file", "verdict"} <= {getattr(k, "value", None) for k in n.keys}
                       for n in ast.walk(fn)), f"{name} builds its own cover record"
    record_cover = next(n for n in ast.walk(ast.parse((SRC / "step6_cover_round.py").read_text(encoding="utf-8")))
                        if isinstance(n, ast.FunctionDef) and n.name == "record_cover")
    assert any(getattr(c.func, "id", "") == "place_cover" and len(c.args) >= 6 for c in ast.walk(record_cover) if isinstance(c, ast.Call))


def test_cover_record_is_what_step_9_writes_for_a_review_render(tmp_path):
    image = PNG + b"-review"
    cover_record = wcr.cover_record
    record = cover_record(image, "review", "screenshot.png", {"overall": "PASS"}, AMBIGUOUS)
    assert record["image_sha256"] == hashlib.sha256(image).hexdigest() and record["source"] == "review" and record["glyph"] == AMBIGUOUS
    clip = tmp_path / "clip"
    (clip / "cover/cand").mkdir(parents=True)
    (clip / "cover/cover.png").write_bytes(image)
    (clip / "cover/cand/choose.json").write_text(json.dumps({"cover": record}), encoding="utf-8")
    assert REASON in written_cover_review(clip)
    assert review_cover.cover_record is cover_record
