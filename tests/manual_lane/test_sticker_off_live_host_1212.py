"""A picture laid over the live frame does not sit on the frame host's head while her body shows below it (h1212-cover-glyph-sticker
item 2; assets/manual_lane/remote/cover_over_host.py, called from cover_side.prepare_background, refused in background_face_error).

, 213850: the AI sticker (x 698, y 2, h 473) was pasted over the live host's face [835, 325, 1085, 525]; her neck and dress showed
below it, and the cover went out.  The geometry here is that witness, pasted by the pinned skill's own paste_sticker."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from src.autoslice.manual_lane import stage_impl as si

LIVE_FACE = [835, 325, 1085, 525]
STICKER_FACE = [869, 173, 1052, 314]


def _load(path, name):
    sys.path.insert(0, str(si.REMOTE_TOOLS))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def world(tmp_path):
    if not si.COVER_RENDERER.is_file():
        pytest.skip("pinned skill not available")
    renderer = _load(si.COVER_RENDERER, "over_host_renderer")
    side = _load(Path(si.REMOTE_TOOLS) / "cover_side.py", "over_host_side")
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (200, 180, 220)).save(frame)
    sticker = tmp_path / "gen-sticker.png"                    # a half-body chibi: a round head on a body cut flat at the bottom
    img = Image.new("RGBA", (1312, 1199), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((256, 60, 1056, 760), fill=(240, 240, 250, 255))
    draw.rectangle((356, 640, 956, 1199), fill=(250, 220, 120, 255))
    img.save(sticker)
    return renderer, side, str(frame), str(sticker)


def _run(renderer, frame, *, plans=None):
    return SimpleNamespace(frame=frame, job={"frame": frame}, renderer=renderer, plans=plans or {}, frame_guest=[],
                           column=SimpleNamespace(template={"template_id": "bottom"}), _frame_head=(list(LIVE_FACE), 300),
                           _background_face=list(LIVE_FACE))


def _spec(frame, sticker, x=698, h=473):
    return {"id": "ai_sticker", "frame": frame, "crop": [0, 0, 1920], "face": list(STICKER_FACE), "keep": [],
            "stickers": [{"src": sticker, "cutout": "auto", "crop": [0, 0, 1312, 1199], "x": x, "y": 2, "h": h, "measure_outline": True}]}


def _on_head(renderer, spec):
    canvas = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    renderer.paste_sticker(canvas, spec["stickers"][0])
    mask = canvas.getchannel("A").point(lambda a: 255 if a > 160 else 0)
    x0, y0, x1, y1 = LIVE_FACE
    return mask.crop((x0, y0, x1, y1)).histogram()[255] / ((x1 - x0) * (y1 - y0))


def test_a_sticker_on_the_live_hosts_head_with_her_body_below_is_moved_beside_her_or_refused(world):
    """The lock: the 213850 placement does not reach the renderer as it was.  (On the base the sticker stayed on her head and
    background_face_error said nothing.)"""
    renderer, side, frame, sticker = world
    spec = _spec(frame, sticker)
    assert _on_head(renderer, spec) > 0.5                                     # the witness: most of her face under the sticker
    plans = {"ai_sticker": {"layer_xy": [698, 2], "face": list(STICKER_FACE)}}
    side.prepare_background(_run(renderer, frame, plans=plans), "ai_sticker", spec, None)
    refused = side.background_face_error(frame, spec, "ai_sticker")
    assert refused.startswith("STICKER_OVER_LIVE_HOST") or _on_head(renderer, spec) <= 0.2
    assert not refused                                                        # here there is room beside her: it is moved, same picture
    moved = spec["over_live_head"]["moved_px"]
    assert spec["stickers"][0]["x"] == 698 + moved and spec["face"][0] == STICKER_FACE[0] + moved
    assert plans["ai_sticker"]["layer_xy"][0] == 698 + moved and plans["ai_sticker"]["over_live_head"]["moved_px"] == moved


def test_no_room_on_either_side_refuses_the_placement_for_this_composition(world):
    renderer, side, frame, sticker = world
    wide = Path(sticker).with_name("wide-sticker.png")                        # a picture as wide as two thirds of the cover
    img = Image.new("RGBA", (1312, 600), (0, 0, 0, 0))
    ImageDraw.Draw(img).rectangle((0, 0, 1311, 599), fill=(250, 220, 120, 255))
    img.save(wide)
    spec = _spec(frame, str(wide), x=300, h=500)                              # over her face, ending at her chin: too wide to stand beside her
    spec["stickers"][0].update(crop=[0, 0, 1312, 600], y=40)
    side.prepare_background(_run(renderer, frame), "ai_sticker", spec, None)
    assert side.background_face_error(frame, spec, "ai_sticker").startswith("STICKER_OVER_LIVE_HOST")


def test_a_layer_away_from_her_head_or_standing_in_for_her_whole_is_left_alone(world):
    renderer, side, frame, sticker = world
    beside = _spec(frame, sticker, x=1300)                                    # beside her: nothing to do
    side.prepare_background(_run(renderer, frame), "ai_sticker", beside, None)
    assert "over_live_head" not in beside and side.background_face_error(frame, beside, "ai_sticker") == ""
    whole = _spec(frame, sticker, x=560, h=1080)                              # over her face and down over her body: it stands in for her
    whole["stickers"][0]["y"] = 0
    side.prepare_background(_run(renderer, frame), "ai_sticker", whole, None)
    assert "over_live_head" not in whole
