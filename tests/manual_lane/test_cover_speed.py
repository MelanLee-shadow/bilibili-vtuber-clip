"""The cover renderer draws the same covers in less time: what the lane's side of it must keep true (cover-speed-20261207).

The renderer (the title-cover skill's render_cover.py) owns the one separable max filter (`max_filter`, the same bytes as PIL's
MaxFilter, proved in agent-toolkit tests/test_cover_speed.py).  The media host's `face_safe_order` outlines a figure the way the
renderer does by calling that function through the renderer it was handed, not by a second copy of the filter line; and because
the function lives in render_cover.py itself, no new module has to travel to the media host (`cover_blocks.skill_modules`)."""

from __future__ import annotations

import ast
import importlib.util
import random
import re
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFilter

from src.autoslice.manual_lane import cover_blocks
from src.autoslice.manual_lane import stage_impl as si

CANDIDATES = Path(si.COVER_CANDIDATES_TOOL)
needs_renderer = pytest.mark.skipif(not si.COVER_RENDERER.is_file(), reason="skill renderer not present")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _figure(path: Path, seed: int, size: tuple[int, int]) -> None:
    """A soft-edged figure with a hair strand and a speck: the kind of alpha a cut-out has."""
    rng = random.Random(seed)
    w, h = size
    alpha = Image.new("L", size, 0)
    draw = ImageDraw.Draw(alpha)
    draw.ellipse((w * 0.15, h * 0.05, w * 0.85, h * 0.6), fill=255)
    draw.rectangle((w * 0.05, h * 0.55, w * 0.95, h - 1), fill=230)
    draw.line((0, rng.randint(0, h // 3), w * 0.3, h * 0.2), fill=100, width=1)
    draw.point((rng.randint(0, w - 1), rng.randint(0, h - 1)), fill=255)
    figure = Image.new("RGBA", size, (120, 90, 200, 255))
    figure.putalpha(alpha.filter(ImageFilter.GaussianBlur(1.4)))
    figure.save(path)


def _before(layers, faces, order, renderer):
    """face_safe_order as it was before this change: the same body with PIL's own MaxFilter (the control)."""
    source = ast.parse(CANDIDATES.read_text(encoding="utf-8"))
    func = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == "face_safe_order")
    for node in ast.walk(func):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "max_filter":
            node.func = ast.Attribute(value=ast.Name(id="mask", ctx=ast.Load()), attr="filter", ctx=ast.Load())
            node.args = [ast.parse("ImageFilter.MaxFilter(2 * (outline // 2) + 1)", mode="eval").body]
    namespace = {"Image": Image, "ImageFilter": ImageFilter}
    code = compile(ast.fix_missing_locations(ast.Module(body=[func], type_ignores=[])), "<before>", "exec")
    exec(code, namespace)  # noqa: S102 - the control is the function's own text with one call swapped back
    return namespace["face_safe_order"](layers, faces, order, renderer)


@needs_renderer
def test_face_safe_order_returns_the_order_it_returned_with_pils_filter(tmp_path):
    cc = _load(CANDIDATES, "speed_candidates")
    renderer = cc.load(str(si.COVER_RENDERER), "speed_renderer")
    orders = set()
    for case in range(24):
        rng = random.Random(case)
        layers, faces = {}, {}
        roles = ["host", "guest", "third"][: 2 + case % 2]
        for index, role in enumerate(roles):
            src = tmp_path / f"{case}-{role}.png"
            _figure(src, case * 10 + index, (rng.randint(80, 220), rng.randint(120, 260)))
            height = rng.randint(180, 520)
            layers[role] = {"src": str(src), "cutout": "alpha", "crop": [0, 0, *Image.open(src).size], "h": height,
                            "x": 120 + index * rng.randint(150, 330), "y": rng.randint(300, 560), "outline": rng.choice([12, 12, 7, 0, 1])}
            x, y = layers[role]["x"], layers[role]["y"]
            faces[role] = [x + 40, y + 20, x + 40 + rng.randint(80, 200), y + 20 + rng.randint(80, 200)]
        for order in (roles, roles[::-1]):
            try:
                expected = _before(layers, faces, order, renderer)
            except ValueError as exc:
                with pytest.raises(ValueError, match=str(exc)):
                    cc.face_safe_order(layers, faces, order, renderer)
                orders.add("refused")
                continue
            assert cc.face_safe_order(layers, faces, order, renderer) == expected
            orders.add(tuple(expected))
    assert len(orders) > 2                      # the cases reach different orders (and refusals), not one trivial answer


def test_the_media_host_outlines_a_figure_with_the_renderers_one_function():
    """No second copy of the square max filter in the media host's candidate maker: it calls the renderer it loaded."""
    tree = ast.parse(CANDIDATES.read_text(encoding="utf-8"))
    attributes = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "MaxFilter" not in attributes
    func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "face_safe_order")
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "max_filter"]
    assert len(calls) == 1 and isinstance(calls[0].func.value, ast.Name) and calls[0].func.value.id == "renderer"


@needs_renderer
def test_the_one_function_travels_with_the_renderer_so_no_module_needs_adding():
    """The media host gets the renderer and the siblings `skill_modules` lists.  The renderer defines `max_filter` itself, and every
    sibling it loads from beside itself is one of those listed: a module added to the skill without being listed would not reach the
    media host, and this fails before it does."""
    renderer = Path(si.COVER_RENDERER)
    text = renderer.read_text(encoding="utf-8")
    assert re.search(r"^def max_filter\(mask, size\):", text, re.M)
    loaded = set(re.findall(r"sibling\('([a-z_]+)'\)", text))
    travelling = {path.stem for path in cover_blocks.skill_modules(renderer).values()}
    assert loaded and loaded <= travelling, (loaded - travelling)
    assert set(cover_blocks.skill_modules(renderer)) == {name for name in cover_blocks.SKILL_MODULES if (renderer.parent / name).is_file()}
