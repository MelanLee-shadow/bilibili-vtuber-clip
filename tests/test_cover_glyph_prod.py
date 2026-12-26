"""Characters a cover reader must tell apart are drawn so they can be told apart: the pinned skill's ordinary entry with the committed
OFL fonts, and the lane's use of it (70-cover-layout; skill glyph_twins.py, render_cover.py, cover_blocks.py).

SmileySans (the main font here) draws I and l, O and 0, a and o nearly alike: the measure (glyph_twins.py) finds it from the files, no list
of letters is written anywhere.  A Latin word follows the main font whenever it has the glyphs, and two look-alike characters on one cover
are COVER_GLYPH_AMBIGUOUS for the writer; ZCOOL KuaiLe beside it draws only what the main font lacks (vtuber-slice admin ruling
1587650's 「SC」 went to the second font because the main font draws S like 5, and was read there as 「5C」)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import title_skill_pin
from PIL import Image

from src.autoslice.cover_style_rotation import REPO_TABLE as STYLES
from src.autoslice.manual_lane import cover_blocks as lane

REPO = Path(__file__).resolve().parents[1]
MAIN = REPO / "assets/lidousha/fonts/SmileySans-Oblique.ttf"
SECOND = REPO / "assets/lidousha/fonts/ZCOOLKuaiLe-Regular.ttf"
LACKS = REPO / "assets/manual_lane/fonts/NotoEmoji-wght.ttf"     # has the digits and no letter: the case the second font is for
RENDERER = title_skill_pin.scripts_dir() / "render_cover.py"
needs_skill = pytest.mark.skipif(not RENDERER.is_file(), reason="the pinned title-cover skill (config/title_skill_source.json) is not available")
FACE = [760, 330, 1160, 800]


def frame(tmp_path):
    path = tmp_path / "frame.png"
    image = Image.new("RGB", (1920, 1080), (60, 70, 110))
    image.paste((235, 205, 185), tuple(FACE))
    image.save(path)
    return str(path)


def spec_of(tmp_path, *lines):
    return {"id": "g", "frame": frame(tmp_path), "crop": [0, 0, 1920], "face": FACE, "saturation": 1.0, "layout": "top",
            "lines": [{"text": text} for text in lines]}


def cli(tmp_path, spec, second=None):
    path = tmp_path / "g.spec.json"
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, **({"LIDOUSHA_COVER_LATIN_FONT": str(second)} if second else {})}
    done = subprocess.run([sys.executable, "-B", str(RENDERER), str(path), "--font", str(MAIN), "--styles", str(STYLES), "--out-dir", str(tmp_path / "out")],
                          capture_output=True, text=True, env=env)
    record = tmp_path / "out" / "g.render.json"
    return done, (json.loads(record.read_text(encoding="utf-8")) if record.is_file() else None)


def remote(name):
    spec = importlib.util.spec_from_file_location(f"glyph_tested_{name[:-3]}", REPO / "assets/manual_lane/remote" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def renderer():
    if not RENDERER.is_file():
        pytest.skip("pinned skill not available")
    spec = importlib.util.spec_from_file_location("glyph_tested_renderer", RENDERER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.install_table(module.load_styles(STYLES))
    return module


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@needs_skill
def test_a_latin_word_follows_the_main_font_and_the_second_font_draws_only_what_the_main_font_lacks(renderer):
    assert "o" in renderer.GLYPHS.twins(str(MAIN), "a")                       # measured: this font draws a like o ...
    assert renderer.runs(str(MAIN), "awawa") == [("awawa", None)]             # ... and has the glyphs, so the word stays in it
    assert renderer.runs(str(MAIN), "SC求饶松口") == [("SC求饶松口", None)]
    assert renderer.runs(str(MAIN), "kmx我恨你") == [("kmx我恨你", None)]
    fonts = [str(LACKS), str(SECOND)]
    assert renderer.GLYPHS.split("把Il看成", fonts) == [("把", None), ("Il", str(SECOND)), ("看成", None)]   # no letter in the main font
    assert renderer.GLYPHS.split("拿了100分", fonts) == [("拿了100分", None)]                                 # its digits stay


@needs_skill
def test_look_alike_letters_stay_in_the_main_font_and_the_writer_is_told_through_the_ordinary_entry(tmp_path, renderer):
    done, record = cli(tmp_path, spec_of(tmp_path, "把Il看成", "笑点字"))     # I and l: alike in the main font, which has both
    assert done.returncode == 0, done.stderr                                    # never a stop
    glyph = record["cover_style"]["glyph"]
    assert [w["font_sha256"] for w in glyph["words"]] == [sha(MAIN)] and "latin_font" not in record
    assert glyph["status"] == "COVER_GLYPH_AMBIGUOUS" and glyph["pairs"] == [["I", "l"]] and "「I」和「l」" in glyph["reason"]
    assert "WARN COVER_GLYPH_AMBIGUOUS" in done.stderr
    (tmp_path / "plain").mkdir()                                                  # no Latin letter or digit: nothing is said, nothing is drawn elsewhere
    done, record = cli(tmp_path / "plain", spec_of(tmp_path / "plain", "把你看成", "笑点字"))
    assert done.returncode == 0 and "glyph" not in record["cover_style"] and "latin_font" not in record


@needs_skill
def test_the_0_is_slashed_beside_an_o_instead_of_going_to_another_font_and_with_no_font_apart_the_cover_is_made_with_a_status(tmp_path):
    done, record = cli(tmp_path, spec_of(tmp_path, "把O看成0", "笑点字"))     # O and 0 (U722): told apart by the slash, not by a font
    assert done.returncode == 0, done.stderr
    glyph = record["cover_style"]["glyph"]
    assert glyph["status"] == "OK" and glyph["zero_slash"] is True
    (zero,) = glyph["zeros"]                                                   # the slashed 0 is measured as drawn, no pair is settled by rule
    assert zero["ok"] and zero["measure"]["twins"] == [] and zero["counter_ok"], zero
    kept = sha(MAIN) if zero["font"] == "cover" else sha(SECOND)               # it stays in the cover font only if that measure finds no twin; else the second font
    assert {w["word"]: w["font_sha256"] for w in glyph["words"]}["0"] == kept
    assert zero["font"] == "cover" or ("measure" in zero["first"] and zero["status"] in ("OK", "MOVED_TO_SECOND"))   # the cover font's own result is kept beside it
    (tmp_path / "none").mkdir()
    done, record = cli(tmp_path / "none", spec_of(tmp_path / "none", "把Il看成", "笑点字"), second=MAIN)     # I and l, no other font to go to
    assert done.returncode == 0, done.stderr                                    # never a stop
    glyph = record["cover_style"]["glyph"]
    assert glyph["status"] == "COVER_GLYPH_AMBIGUOUS" and glyph["pairs"] == [["I", "l"]] and "「I」和「l」" in glyph["reason"]
    assert "WARN COVER_GLYPH_AMBIGUOUS" in done.stderr


@needs_skill
def test_a_lone_0_is_slashed_with_or_without_an_o_a_0_inside_a_number_is_not(tmp_path):
    """维护者 (his only words: O 和 0 简单区分，就是加斜线); Fable's interpretation , not 维护者's wording: a number of two or more
    digits has no O to confuse, so its 0s are not slashed (the number goes to the second font, as before).  One definition: the skill's
    glyph_twins.lone_zeros.  A cover without a 0 has nothing to slash."""
    for name, text, expect in (("lone", "看成0键", True), ("both", "把O看成0", True), ("number", "一共100个", False), ("none", "一共18个", False)):
        (tmp_path / name).mkdir()
        done, record = cli(tmp_path / name, spec_of(tmp_path / name, text, "笑点字"))
        assert done.returncode == 0, done.stderr
        glyph = record["cover_style"].get("glyph") or {}
        assert bool(glyph.get("zero_slash")) is expect, name
        assert bool(glyph.get("zeros")) is expect, name                       # the counter check of every lone 0 is in render.json


@needs_skill
def test_blocks_report_the_same_status_and_are_measured_as_drawn(tmp_path, renderer):
    blocks = [{"rows": ["Il"], "zone": "head", "punch": True}, {"rows": ["笑点字"], "zone": "right"}]
    done, record = cli(tmp_path, dict(spec_of(tmp_path), blocks=blocks, lines=None) | {"layout": None})
    assert done.returncode == 0, done.stderr
    assert record["cover_style"]["glyph"]["status"] == "COVER_GLYPH_AMBIGUOUS"     # as for lines: the same report
    row = next(r for r in record["lines"] if r["text"] == "Il")
    layer, ink = renderer.BLOCKS.block_layer(renderer, str(MAIN), ["Il"], row["size"], "blue", row["stroke"], row["tilt"])
    assert [ink[2] - ink[0], ink[3] - ink[1]] == [row["w"], row["h"]]            # the width the block was placed by is the drawn one


@needs_skill
def test_the_media_hosts_fast_renderer_and_pixel_audit_draw_through_the_same_function(tmp_path, renderer, monkeypatch):
    renderer.set_cover({"glyph_fonts": ["狗"]})                                     # a Chinese character a reader doubted (426670): drawn in the second font
    painted = renderer.line_layer(str(MAIN), "狗拘", 160, "blue", "white")
    fast = remote("cover_fast_text.py").fast_renderer(renderer)
    layer = fast.line_layer(str(MAIN), "狗拘", 160, "blue", "white")
    assert layer.tobytes() == painted.tobytes()                                     # the memo hands out what the one function painted
    monkeypatch.setattr(renderer, "latin_font", lambda path: path)                  # no other font: the 狗 stays in the main font
    assert fast.line_layer(str(MAIN), "狗拘", 160, "blue", "white").tobytes() != layer.tobytes()    # the memo knows which fonts
    monkeypatch.undo()
    renderer.set_cover({})
    spec = spec_of(tmp_path, "把Il看成", "笑点字")
    image, rows, _ = fast.render(spec, str(MAIN))
    receipt = remote("cover_pixel_audit.py").audit(fast, spec, rows, str(MAIN), image)[2]       # replays line_layer: the same pixels
    assert receipt["status"] == "PASS"


def test_the_lane_ships_glyph_twins_with_the_renderer():
    assert "glyph_twins.py" in lane.SKILL_MODULES
    if RENDERER.is_file():
        assert "glyph_twins.py" in lane.skill_modules(RENDERER)


@needs_skill
def test_the_media_hosts_glyph_op_asks_the_same_one_definition_which_zero_is_slashed(tmp_path):
    """cover_blocks_run.py's `glyph` op reports `zero_slash` and settles a 0/O doubt by the skill's one rule (glyph_twins.lone_zeros): a lone 0 is slashed,
    so 「0 读成 O」 is measured with the slash (no pair is settled by rule); a 0 inside a number is not slashed, so the pair is measured like any other (Fable's interpretation,)."""
    results = {}
    for name, lines in (("lone", ["看成0键"]), ("number", ["拿了100分"])):
        job = {"op": "glyph", "renderer": str(RENDERER), "styles": str(STYLES), "font": str(MAIN), "out": str(tmp_path / name), "id": "g",
               "pairs": [["0", "O"]], "lines": lines}
        path = tmp_path / f"{name}.job.json"
        path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        done = subprocess.run([sys.executable, "-I", "-B", str(REPO / "assets/manual_lane/remote/cover_blocks_run.py"), str(path)], capture_output=True, text=True,
                              env={**os.environ, "LIDOUSHA_COVER_LATIN_FONT": str(SECOND)})
        assert done.returncode == 0, done.stderr
        results[name] = json.loads((tmp_path / name / "g.result.json").read_text(encoding="utf-8"))
    assert results["lone"]["zero_slash"] is True and "settled" not in results["lone"]["doubts"][0]
    assert results["lone"]["doubts"][0]["gap"] is not None            # measured with the slash, not exempt (1f0f6e5 answered DISTINCT without a number)
    assert results["number"]["zero_slash"] is False and "settled" not in results["number"]["doubts"][0]


def test_stack_uses_verified_emoji_only_for_missing_pictures(tmp_path, renderer):
    font = tmp_path / MAIN.name
    font.write_bytes(MAIN.read_bytes())
    emoji = tmp_path / LACKS.name
    assert renderer.missing_glyphs(str(font), "😮") == ["😮"]
    emoji.write_bytes(SECOND.read_bytes())
    assert renderer.missing_glyphs(str(font), "😮") == ["😮"]
    emoji.write_bytes(LACKS.read_bytes())
    line = "😮哦，结束了"
    assert renderer.missing_glyphs(str(font), line) == []
    assert renderer.runs(str(font), line) == [("😮", str(emoji)), (line[1:], None)]
    spec = dict(spec_of(tmp_path), stack={"owner_words": True},
                blocks=[{"rows": [line], "punch": True}])
    image, rows, selection, laid = renderer.render_templated(spec, str(font))
    assert selection["emoji_font_sha256"] == sha(emoji)
    assert rows[0]["rows"] == [line] and selection["stack"]["punch_px"] >= 120
    replay, _ = renderer.BLOCKS.replay(renderer, str(font), laid, rows)
    assert replay.convert("RGB").tobytes() == image.tobytes()
