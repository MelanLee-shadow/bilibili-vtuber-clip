"""A portrait (phone-stream) frame gives a cover that shows her whole face and has room for the words (12-11 handover, h1211-cover-portrait).

1587650 (12-10): a 720x1280 frame, her face 299x268 at the top middle.  Every layout works on a 16:9 window of the frame; the widest one a portrait frame
has is its own width, 405 rows, so her face is two thirds of the window and the renderer finds no text area beside or under it.  The frame is now
staged as 16:9 before any tool sees it: fitted by height into the middle, the sides her own blurred enlargement; boxes measured on the frame follow."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest
from PIL import Image

from assets.manual_lane.remote import cover_capacity, cover_fast_text, cover_stage as tool
from src.autoslice.cover_layout_rotation import load_table, window
from src.autoslice.manual_lane import cover_layout_feedback, cover_stage
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step6_cover import COVER_RENDERER, COVER_STYLES, cover_layout_table

PHONE = (720, 1280)
PHONE_FACE = [207, 340, 506, 608]          # 1587650: 268 px of 1280, 21 % of the frame, 66 % of its widest 16:9 window
PHONE_HEAD_TOP = 290


def _frame(path: Path, size, color=(200, 120, 90)) -> Path:
    image = Image.new("RGB", size, color)
    for x in range(0, size[0], 40):                          # something to tell the parts of the frame apart
        image.paste((30, 60, 200), (x, 0, x + 20, size[1]))
    image.save(path)
    return path


def test_a_portrait_frame_is_fitted_by_height_in_the_middle_and_its_sides_are_its_own_blur(tmp_path):
    path = _frame(tmp_path / "frame.png", PHONE)
    assert tool.stage_file(str(path)) == (PHONE, True)
    with Image.open(path) as staged:
        assert staged.size == (1920, 1080)
        stripes = [x for x in range(656, 1264) if staged.getpixel((x, 500)) == (30, 60, 200)]      # the picture's own stripes, 40 px apart in the source
        starts = [x for x in stripes if x - 1 not in stripes]
        assert starts[0] == 656 and 688 <= starts[1] <= 694 and tool.geometry(*PHONE) == (1080 / 1280, 656)     # stripes 40 source px apart, now 34
        assert staged.getpixel((655, 500)) != staged.getpixel((656, 500))            # the seam: the sides are not the picture
        assert len({staged.getpixel((x, 500)) for x in range(0, 600)}) > 1           # and not one plain colour: her enlarged colours
    assert tool.stage_file(str(path)) == ((1920, 1080), False)                       # staged once


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (2560, 1080)])
def test_a_16_9_or_wider_frame_is_left_as_it_is(tmp_path, size):
    path = _frame(tmp_path / "frame.png", size)
    before = path.read_bytes()
    assert tool.stage_file(str(path)) == (size, False)
    assert path.read_bytes() == before                                               # not re-encoded, not a pixel moved


def test_a_square_frame_is_narrower_than_16_9_and_is_staged(tmp_path):
    path = _frame(tmp_path / "frame.png", (1080, 1080))
    assert tool.stage_file(str(path)) == ((1080, 1080), True) and Image.open(path).size == (1920, 1080)


def test_boxes_measured_on_the_portrait_frame_land_where_the_frame_step_sees_them_on_its_1920_view():
    """pick_frame reads the frame in a 1920x1080 view (fit by height, centred) and 1587650's face was [831, 287, 1083, 513] there."""
    assert tool.map_box(PHONE_FACE, PHONE) == [831, 287, 1083, 513]
    assert tool.map_box([10, 20, 30, 40], (1920, 1080)) == [10, 20, 30, 40]          # 16:9: nothing moves
    boxes = {"danmaku": [], "face": [PHONE_FACE], "person": [[0, 58, 720, 1280]], "guest": None, "guest_faces": []}
    staged = cover_stage.stage_boxes(boxes, PHONE)
    assert staged == {"danmaku": [], "face": [[831, 287, 1083, 513]], "person": [[656, 49, 1264, 1080]], "guest": None, "guest_faces": []}
    assert cover_stage.stage_boxes(boxes, (1920, 1080)) == boxes


def test_the_frame_cut_is_staged_in_the_same_script_for_the_first_frame_and_a_redo_frame():
    script = cover_stage.cut_frame("/w/task", 98.18, "/w/task/cover/frame-r1.png")
    assert script.index("ffmpeg ") < script.index("cover_stage.py /w/task/cover/frame-r1.png") and script.count("exit 22") == 2
    assert "-ss 98.180 -i /w/task/cut/cut.mp4 -frames:v 1 /w/task/cover/frame-r1.png" in script


# ----- room for the words, by the renderer's own text areas -----------------------------------------------------------------
def _renderer():
    font = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
    if not font.is_file() or not COVER_RENDERER.is_file():
        pytest.skip("local cover font or renderer unavailable")
    loader = importlib.util.spec_from_file_location("portrait_1211_renderer", COVER_RENDERER)
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer = cover_fast_text.fast_renderer(renderer)
    renderer.install_table(renderer.load_styles(COVER_STYLES))
    return renderer


def _verdicts(face, head_top, size, templates):
    """template -> (the window's face on the canvas, why the composition holds no punch line there or "") for a frame of `size`."""
    renderer, table, rule = _renderer(), load_table(cover_layout_table()), rules("cover")
    out = {}
    for template in (t for t in table["templates"] if t["template_id"] in templates):
        made, why = window(face, head_top, [], template["framing"], src_w=size[0], src_h=size[1],
                           chin_margin_frac=rule["frame_chin_margin_frac"], floor_frac=rule["face_floor_frac"])
        if made is None:
            out[template["template_id"]] = (None, why)
            continue
        cap = cover_capacity.capacity(renderer, table, template, rule, {"face": made["face"], "layout": template["text"], "lines": [{"text": "字"}]})
        out[template["template_id"]] = (made["face"], cover_layout_feedback.unusable(cap))
    return out


SIDES = ("side-left", "side-right", "bottom")


def test_the_staged_portrait_frame_has_a_text_area_beside_her_whole_face_where_the_frame_as_it_was_had_none():
    # as it was: the widest window is 720 wide, the face two thirds of it, the renderer's side areas empty
    before = _verdicts(PHONE_FACE, PHONE_HEAD_TOP, PHONE, SIDES)
    assert before["side-left"][1] and before["side-right"][1]
    staged = {t: v for t, v in _verdicts(tool.map_box(PHONE_FACE, PHONE), round(PHONE_HEAD_TOP * 1080 / 1280), (1920, 1080), SIDES).items()}
    for template in ("side-left", "side-right"):
        face, why = staged[template]
        assert why == "" and 0 <= face[0] and face[2] <= 1920 and 0 <= face[1] and face[3] <= 1080      # room for words, her whole face in the canvas
        assert face[3] - face[1] < 0.5 * 1080                                                               # ...and she is not the whole picture either


def test_a_face_two_thirds_of_the_portrait_frames_height_still_gets_a_window_that_holds_it():
    face, head_top = [80, 200, 640, 1053], 120                       # the extreme: 853 of 1280 rows
    assert _verdicts(face, head_top, PHONE, ("side-left",))["side-left"] == (None, "KEEPS_OUTSIDE")     # as it was: no window at all
    staged, why = _verdicts(tool.map_box(face, PHONE), round(head_top * 1080 / 1280), (1920, 1080), ("side-left",))["side-left"]
    assert staged is not None and staged[1] >= 0 and staged[3] <= 1080 and staged[0] >= 0 and staged[2] <= 1920   # the face is in the canvas; free layouts may
    # still be refused for words (a face that big leaves no side area) and then the step takes the one generated picture
