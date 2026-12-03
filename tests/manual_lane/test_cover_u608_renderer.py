"""A local real-renderer witness for the long-line sidebar refusal."""

import importlib.util
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from assets.manual_lane.remote import cover_capacity, cover_fast_text
from src.autoslice.cover_layout_rotation import load_table
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step6_cover import COVER_RENDERER, COVER_STYLES, cover_layout_table


def test_sidebar_refuses_58px_but_shorter_line_reaches_preferred_size():
    font = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
    if not font.is_file() or not COVER_RENDERER.is_file():
        pytest.skip("local cover font or renderer unavailable")
    loader = importlib.util.spec_from_file_location("u608_real_renderer", COVER_RENDERER)
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer = cover_fast_text.fast_renderer(renderer)
    renderer.install_table(renderer.load_styles(COVER_STYLES))
    table = load_table(cover_layout_table())
    template = next(t for t in table["templates"] if t["template_id"] == "side-left")
    background = Image.new("RGBA", (1920, 1080), "white")
    spec = {"face": [800, 300, 1200, 700], "layout": "left", "lines": [{"text": "小李当小不可以吗"}]}
    capacity = cover_capacity.capacity(renderer, table, template, rules("cover"), spec)
    assert capacity["font_min_px"] == 120 and capacity["zones"] == [[308, 770, 70, 1060]]
    before_frame = cover_capacity.capacity(renderer, table, template, rules("cover"))
    assert "fx0 - 30" in before_frame["zone_formulas"][0]
    assert before_frame["zone_constants"]["SAFE_X0"] == renderer.SAFE_X0
    assert "选帧前的文字区公式" in cover_capacity.describe(before_frame)
    with pytest.raises(SystemExit, match="58px.*120px"):
        renderer._attempt(spec, spec["lines"], str(font), background, background.convert("RGB"), renderer.STYLES[0])
    spec["lines"] = [{"text": "不行吗"}]
    made = renderer._attempt(spec, spec["lines"], str(font), background, background.convert("RGB"), renderer.STYLES[0])
    assert made["layout"] == "left" and made["punch"] >= table["punch_floor_px"]


def test_diagonal_areas_come_from_the_renderer():
    loader = importlib.util.spec_from_file_location("u608_diagonal_renderer", COVER_RENDERER)
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer.install_table(renderer.load_styles(COVER_STYLES))     # as the media host does before rendering
    table = load_table(cover_layout_table())
    template = next(t for t in table["templates"] if t["template_id"] == "diagonal")
    capacity = cover_capacity.capacity(renderer, table, template, rules("cover"), {"face": [700, 300, 1200, 700]})
    assert capacity["punch_max"] == 7 and capacity["semantic_lines"] == 2
    assert capacity["zones"] == [[308, 1612, 30, 290], [308, 1612, 710, 1032]]


def test_an_unmeasured_guest_region_stays_protected():
    host, face = [1300, 300, 1600, 650], [300, 400, 500, 650]
    known_body, unknown_body = [100, 250, 800, 1000], [810, 250, 1200, 1000]
    _, keep, split = cover_capacity.face_text_zones(host, [face, face], [known_body, known_body, unknown_body])
    assert split and keep == [face, unknown_body]


def test_diagonal_precheck_refuses_over_seven_then_real_renderer_accepts_short_text(monkeypatch):
    from types import SimpleNamespace

    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    font = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
    if not font.is_file() or not COVER_RENDERER.is_file():
        pytest.skip("local cover font or renderer unavailable")
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("u608_diagonal_compose", REMOTE_TOOLS / "cover_compose.py")
    compose = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(compose)
    loader = importlib.util.spec_from_file_location("u608_diagonal_actual", COVER_RENDERER)
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer = cover_fast_text.fast_renderer(renderer)
    renderer.install_table(renderer.load_styles(COVER_STYLES))
    run = SimpleNamespace(pack=[], guest_boxes=[], job={"layout_target": "diagonal"}, lines=[
        {"text": "情境"}, {"text": "超过七个字笑点哦"}], column=SimpleNamespace(rows=[], template=None),
        table=load_table(cover_layout_table()), rules=rules("cover"), renderer=renderer, failed=[], layouts={})
    run.fail = lambda route, failure: run.failed.append({"id": route, "failure": failure})
    compose.compose(run, "screenshot", lambda: pytest.fail("overlong diagonal must be refused before drawing"))
    assert "LAYOUT_TEXT_REFUSED" in run.failed[0]["failure"] and "笑点行 8 字，超过 7" in run.failed[0]["failure"]
    spec = {"face": [700, 300, 1200, 700], "layout": "diagonal",
            "lines": [{"text": "情境"}, {"text": "这是笑点"}]}
    background = Image.new("RGBA", (1920, 1080), "white")
    made = renderer._attempt(spec, spec["lines"], str(font), background, background.convert("RGB"), renderer.STYLES[0])
    assert made["layout"] == "diagonal" and made["punch"] >= 120


def test_review_face_collision_is_a_render_refusal_for_the_shared_rewrite(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("u608_review_renderer", REMOTE_TOOLS / "review_cover_render.py")
    wrapper = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(wrapper)

    class FakeRenderer:
        def install_table(self, _table):
            pass

        def load_styles(self, _path):
            return {}

        def render(self, *_args, **_kwargs):
            raise SystemExit("文字压到脸或要保留的画面上了：换版式、换裁切或缩短文字")

    monkeypatch.setattr(wrapper, "load", lambda _path: object())
    monkeypatch.setattr(wrapper.cover_fast_text, "fast_renderer", lambda _renderer: FakeRenderer())
    job = {"renderer": "fake", "styles": "fake", "font": "fake", "content_sha256": "0" * 64,
           "spec": {"layout": "left", "lines": [{"text": "原句"}]}, "lines": ["新句"]}
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="^COVER_TITLE_TOO_SMALL: RENDER_REFUSED: .*压到脸"):
        wrapper.main(str(path))
