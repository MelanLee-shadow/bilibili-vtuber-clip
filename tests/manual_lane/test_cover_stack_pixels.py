"""The media copy replays the candidate's crop and keeps only a bounded line memo."""
import importlib.util
from types import SimpleNamespace

import pytest
from PIL import Image
from test_cover_rotation_peers import FONT

from assets.manual_lane.remote import cover_fast_text, cover_pixel_audit
from src.autoslice.manual_lane.step6_cover import COVER_RENDERER, COVER_STYLES


def test_media_cache_drops_prior_lines_and_never_keeps_oversized_trials():
    calls = []

    def paint(font, text, size):
        calls.append(text)
        return Image.new("RGBA", (size, 1024))

    renderer = cover_fast_text.fast_renderer(SimpleNamespace(line_layer=paint))
    for text in "aabacc":
        renderer.line_layer("font", text, 2049 if text == "c" else 20)
    assert calls == list("abacc")


def test_audit_uses_moved_faces_and_replays_the_same_pixels(tmp_path):
    font = FONT
    if not font.is_file() or not COVER_RENDERER.is_file():
        pytest.skip("local skill and cover font required")
    loader = importlib.util.spec_from_file_location("stack_skill", COVER_RENDERER)
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer.install_table(renderer.load_styles(COVER_STYLES))
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (40, 40, 60)).save(frame)
    spec = {"face": [780, 260, 1180, 800], "frame": str(frame), "stack": {"owner_words": False},
            "blocks": [{"rows": ["大家都说好了", "下一次再见"]}, {"rows": ["怎么就走了"], "punch": True}]}
    image, rows, _, final = renderer.render_templated(spec, str(font))
    assert rows[0]["pan"] and final["face"] != spec["face"]
    for source in spec, final:
        bg, _, receipt = cover_pixel_audit.audit(renderer, source, rows, str(font), image)
        assert receipt["status"] == "PASS"
        assert bg.tobytes() == renderer.background(final).convert("RGBA").tobytes()
