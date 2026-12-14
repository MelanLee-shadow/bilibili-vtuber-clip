"""The rendered ink position, not the requested template, is the cover layout."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest
from PIL import Image

from assets.manual_lane.remote import cover_fast_text
from src.autoslice.manual_lane import stage_impl as si

ASSETS = Path(__file__).resolve().parents[2] / "assets/lidousha"
FONT = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
STYLE = "s6-blue-purple-tm2-r55-white"


@pytest.fixture
def renderer():
    if not (FONT.is_file() and si.COVER_RENDERER.is_file()):
        pytest.skip("private cover font or skill renderer not present")
    module_spec = importlib.util.spec_from_file_location("actual_layout_renderer", si.COVER_RENDERER)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    module.install_table(module.load_styles(ASSETS / "cover_style_rotation.json"))
    module.load_layouts(ASSETS / "cover_layout_templates.json")
    return cover_fast_text.fast_renderer(module)   # as the media host renders it: the same pixels, each line painted once


@pytest.fixture
def spec(tmp_path):
    path = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (38, 42, 49)).save(path)
    return {"frame": str(path), "style_id": STYLE, "lines": [{"text": "看这边"}, {"text": "真好笑"}]}


def test_926880_ink_above_the_host_refuses_side_left(renderer, spec):
    # The December 3 review receipt labeled this side-left. The text pixel box was [296, 70, 1636, 430].
    host = [1605, 700, 1805, 892]
    spec.update(route="emote", layout="left", face=[1763, 1002, 1865, 1067], main_face=host, keep=[host],
                lines=[{"text": "绿茶好友小剧场"}, {"text": "萱师傅只是一个幌子"}])
    with pytest.raises(SystemExit, match=r"COVER_LAYOUT_MISMATCH: requested=left actual=top"):
        renderer.render(spec, str(FONT))


def test_main_face_overrides_the_text_avoidance_face_for_layout(renderer, spec):
    spec.update(layout="left", face=[1400, 200, 1650, 660])
    _, _, selection = renderer.render(spec, str(FONT))
    assert selection["actual_layout"]["text"] == "left"
    spec.update(main_face=[1400, 700, 1650, 960])
    with pytest.raises(SystemExit, match=r"COVER_LAYOUT_MISMATCH: requested=left actual=top"):
        renderer.render(spec, str(FONT))


def test_template_rotation_moves_past_a_side_band_cut_down_to_the_top(renderer, spec, monkeypatch):
    templates = {t["template_id"]: t for t in renderer.LAYOUTS["templates"]}
    monkeypatch.setattr(renderer, "LAYOUTS", {**renderer.LAYOUTS, "templates": [templates["side-left"], templates["top-two"]]})
    # The protected rectangle cuts the y range of the left strip to above the face.
    spec.update(face=[1400, 400, 1660, 700], keep=[[260, 390, 1400, 1080]], free_text_zones=True)
    _, record, selection, _ = renderer.render_templated(spec, str(FONT), content_sha256="0" * 64)
    assert selection["cover_layout"]["template_id"] == "top-two"
    assert selection["cover_layout"]["skipped"] == [
        {"template_id": "side-left", "reason": "does_not_fit: COVER_LAYOUT_MISMATCH: requested=left actual=top"}
    ]
    assert selection["actual_layout"] == {"text": "top", "rows": "lines"}
    assert max(row["y"] + row["h"] for row in record) < spec["face"][1]


@pytest.mark.parametrize(("direction", "face", "anchors"), [
    ("left", [1400, 200, 1650, 660], ()),
    ("right", [300, 200, 550, 660], ()),
    ("top", [1470, 490, 1740, 785], (480, 480)),
    ("bottom", [1470, 210, 1740, 420], (480, 480)),
    ("diagonal", [1470, 300, 1740, 740], (480, 480)),
    ("top", [1750, 706, 1800, 745], ()),  # Small faces keep valid text geometry.
])
def test_real_ink_layout_controls(renderer, spec, direction, face, anchors):
    spec.update(layout=direction, face=face, free_text_zones=bool(anchors))
    for row, x in zip(spec["lines"], anchors):
        row["at"] = x
    _, record, selection = renderer.render(spec, str(FONT))
    assert selection["actual_layout"] == {"text": direction, "rows": "lines"}
    if anchors:
        assert all(row["at"] == 480 and row["x"] + row["w"] < face[0] for row in record)


def test_two_rows_still_carry_the_column_layout_type(renderer, spec):
    spec.update(template="column-left", face=[1400, 200, 1650, 660],
                column_rows=[{"text": "重排"}, {"text": "好了", "punch": True}])
    _, record, selection = renderer.render(spec, str(FONT))
    assert [row["text"] for row in record] == ["重排", "好了"]
    assert selection["actual_layout"] == {"text": "left", "rows": "column"}
