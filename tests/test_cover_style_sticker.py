"""One definition of a pasted sticker (2010-06-11, TASK-5): `cover_style.paste_sticker` is the skill renderer's, not a second copy of its
outline formula.  Nothing in `src/` may carry a sticker outline of its own."""
import importlib.util
import re
from pathlib import Path

import pytest
import title_skill_pin
from PIL import Image

from src.autoslice import cover_style as style

ROOT = Path(__file__).resolve().parents[1]
SKILL_RENDER = title_skill_pin.scripts_dir() / "render_cover.py"
STICKER = ROOT / "assets" / "lidousha" / "cover_style" / "ordinary_talk_reference.png"      # a real picture of the repository, used as the sticker's source
needs_skill = pytest.mark.skipif(not SKILL_RENDER.is_file(), reason="the pinned title-cover skill is not available (tests/title_skill_pin.py)")


def renderer():
    spec = importlib.util.spec_from_file_location("sticker_test_skill_renderer", SKILL_RENDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pasted(function, sticker):
    canvas = Image.new("RGBA", (1920, 1080), (30, 40, 60, 255))
    function(canvas, sticker)
    return canvas


@needs_skill
@pytest.mark.parametrize("sticker", [
    {"src": str(STICKER), "h": 420, "x": 900, "y": 200, "outline": 12},
    {"src": str(STICKER), "h": 300, "x": 100, "y": 500, "outline": 12, "rotate": -4, "flip": True, "cutout": "dark", "crop": [0, 0, 600, 400]},
    {"src": str(STICKER), "h": 360, "x": 1500, "y": 300, "outline": 0},
])
def test_a_sticker_is_pasted_with_the_same_pixels_as_the_skill_renderer_draws_it(sticker):
    assert pasted(style.paste_sticker, sticker).tobytes() == pasted(renderer().paste_sticker, sticker).tobytes()


@needs_skill
def test_the_background_of_a_spec_with_a_sticker_is_built_with_the_renderers_sticker(tmp_path):
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (90, 100, 120)).save(frame)
    spec = {"frame": str(frame), "stickers": [{"src": str(STICKER), "h": 420, "x": 900, "y": 200, "outline": 12}]}
    expected = style.background({"frame": str(frame)})
    expected = expected.convert("RGBA")
    from PIL import ImageEnhance, ImageFilter
    expected = ImageEnhance.Brightness(expected).enhance(0.77).filter(ImageFilter.GaussianBlur(2))
    renderer().paste_sticker(expected, spec["stickers"][0])
    assert style.background(spec).tobytes() == expected.tobytes()


def test_no_module_of_src_carries_a_sticker_outline_of_its_own():
    """The outline is a maximum filter of the sticker's alpha; the one place that draws it is the skill renderer.  Another `MaxFilter` or
    a `def paste_sticker` in `src/` is a second definition."""
    found = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if re.search(r"\bMaxFilter\b", text):
            found.append(f"{path.relative_to(ROOT)}: MaxFilter")
        if re.search(r"^def paste_sticker\b", text, re.M) and path.name != "cover_style.py":
            found.append(f"{path.relative_to(ROOT)}: paste_sticker")
    assert not found, found
    source = (ROOT / "src/autoslice/cover_style.py").read_text(encoding="utf-8")
    body = source[source.index("def paste_sticker"):source.index("def background")]
    assert "_skill_renderer(" in body and "alpha_composite" not in body
