"""Production rendering port of lidousha-title-cover/scripts/render_cover.py.

Editorial authority remains the shared skill (2010-03-29). This port adds
strict numeric validation and replayable full-alpha layers for package audit.
Source SHA256: 207cace8728113166e3c7c0a4aca1215e330e8a325ae1d45c4d14c09ec0cce2b
"""

import importlib.util
from functools import lru_cache
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageEnhance, ImageFont

from .cover_style_rotation import REPO_TABLE, load_table


def _shared_fast_floodfill():
    """The one definition of the exact fast flood fill is assets/manual_lane/remote/cover_fast_text.py (the media host
    ships and runs that file by itself, so it cannot import from src); this module loads that same file instead of PIL's
    pure-Python ImageDraw.floodfill, which was 87 % of the time of a real cover render.  Missing file raises at import."""
    path = Path(__file__).resolve().parents[2] / "assets" / "manual_lane" / "remote" / "cover_fast_text.py"
    spec = importlib.util.spec_from_file_location("lidousha_cover_fast_text", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.fast_floodfill


_floodfill = _shared_fast_floodfill()   # same pixels as ImageDraw.floodfill (tests/test_cover_style_rotation.py proves it)

W, H = 1920, 1080
# Palette, stroke recipes, tilts, contrast floor and style rotation all come from the shared table.
# Missing or malformed table raises at import: there is no built-in fallback.
STYLE_TABLE = load_table(REPO_TABLE)
PAL = {  # colour name -> (top, bottom) of the vertical gradient
    name: (tuple(pair["top"]), tuple(pair["bottom"]))
    for name, pair in STYLE_TABLE["palette"].items()
}
STROKES = STYLE_TABLE["strokes"]
ALLOWED_TILTS = tuple(STYLE_TABLE["allowed_tilts"])
MIN_PUNCH = 120  # production thumbnail rule: emphasis text >= 120px
SAFE_X0, SAFE_X1 = (
    260,
    1660,
)  # production feed-safe zone (70 step): every text pixel must stay inside


def font_at(path, size):
    from .cover_title_rendering import _basic_layout_engine

    return ImageFont.truetype(path, size, layout_engine=_basic_layout_engine())


def missing_glyphs(path, text):
    f = font_at(path, 64)

    def m(c):
        im = Image.new("L", (80, 80), 0)
        ImageDraw.Draw(im).text((4, 0), c, font=f, fill=255)
        return im.tobytes()

    notdef = {m(""), m("\U0010fffd")}
    return [c for c in dict.fromkeys(text) if not c.isspace() and m(c) in notdef]


def _outer_extra(recipe, size):
    if recipe["outer"] is None or not recipe["outer_extra_ratio"]:
        return 0
    return max(recipe["outer_extra_min"], int(size * recipe["outer_extra_ratio"]))


def line_layer(path, text, size, colorway, stroke="white"):
    f = font_at(path, size)
    w1 = max(6, size // 9)
    recipe = STROKES[stroke]
    extra = _outer_extra(recipe, size)
    pad = w1 + extra + 12
    tw = int(f.getlength(text)) + 2 * pad
    th = int(size * 1.35) + 2 * pad
    org = (pad, pad - int(size * 0.12))

    def mask(stroke_width):
        m = Image.new("L", (tw, th), 0)
        ImageDraw.Draw(m).text(
            org, text, font=f, fill=255, stroke_width=stroke_width, stroke_fill=255
        )
        return m.point(lambda v: 255 if v > 110 else 0)

    def ring(stroke_width):
        m = mask(stroke_width)
        ext = m.copy()
        _floodfill(ext, (0, 0), 128)
        # fill enclosed holes of the stroke, not of the glyphs
        return ext.point(lambda v: 0 if v == 128 else 255)

    lay = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    if recipe["outer"] is not None:
        lay.paste(
            Image.new("RGBA", lay.size, tuple(recipe["outer"]) + (255,)),
            (0, 0),
            ring(w1 + extra),
        )
    if recipe["inner"] is not None:
        lay.paste(
            Image.new("RGBA", lay.size, tuple(recipe["inner"]) + (255,)), (0, 0), ring(w1)
        )
    top, bot = PAL[colorway]
    grad = Image.new("RGBA", lay.size)
    gd = ImageDraw.Draw(grad)
    y0, y1 = org[1] + int(size * 0.15), org[1] + int(size * 1.25)
    for y in range(th):
        t = min(1, max(0, (y - y0) / max(1, y1 - y0)))
        gd.line(
            [(0, y), (tw, y)],
            fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)) + (255,),
        )
    lay.paste(grad, (0, 0), mask(0))
    return lay


def cutout(img, mode):
    """Return an RGBA cut-out. dark: sticker on a dark/flat backdrop (official emotes), white: on white,
    green: AI output on a flat green backdrop, alpha: keep existing alpha, none: keep the rectangle."""
    im = img.convert("RGBA")
    if mode == "auto":  # AI output: real alpha if present, else a flat green backdrop
        mode = "alpha" if im.getchannel("A").getextrema()[0] < 128 else "green"
    if mode == "none":
        return im
    if mode == "alpha":
        return im
    if mode.startswith(
        "mask:"
    ):  # alpha taken from a smaller transparent original (official emotes)
        a = Image.open(mode[5:]).convert("RGBA").getchannel("A").resize(im.size, Image.LANCZOS)
        im.putalpha(
            a.filter(ImageFilter.GaussianBlur(1.2)).point(
                lambda v: 0 if v < 70 else 255 if v > 190 else v
            )
        )
        return im
    rgb = im.convert("RGB")
    w, h = rgb.size
    if mode == "green":
        px = rgb.load()
        a = Image.new("L", (w, h), 255)
        pa = a.load()
        for y in range(h):
            for x in range(w):
                r, g, b = px[x, y]
                if g > 120 and g > r * 1.35 and g > b * 1.35:
                    pa[x, y] = 0
        im.putalpha(a.filter(ImageFilter.MinFilter(3)))
        return im
    # flood from the border through pixels that are NOT part of the sticker's white outline
    key = (lambda c: sum(c) < 600) if mode == "dark" else (lambda c: sum(c) > 720)
    m = Image.new("L", (w, h), 0)
    pm = m.load()
    px = rgb.load()
    from collections import deque

    q = deque((x, y) for x in range(w) for y in (0, h - 1))
    q.extend((x, y) for y in range(h) for x in (0, w - 1))
    while q:
        x, y = q.popleft()
        if pm[x, y] or not key(px[x, y]):
            continue
        pm[x, y] = 255
        if x > 0:
            q.append((x - 1, y))
        if x < w - 1:
            q.append((x + 1, y))
        if y > 0:
            q.append((x, y - 1))
        if y < h - 1:
            q.append((x, y + 1))
    alpha = (
        m.point(lambda v: 255 - v)
        .filter(ImageFilter.MinFilter(3))
        .filter(ImageFilter.GaussianBlur(0.8))
    )
    im.putalpha(alpha)
    return im


@lru_cache(maxsize=2)
def _skill_renderer(path):
    spec = importlib.util.spec_from_file_location("cover_style_skill_renderer", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def paste_sticker(can, st):
    """A sticker pasted on `can`: the skill renderer's own `paste_sticker` (cutout, white outline, shadow, fade, edge clipping) is the one definition
    (2010-06-11, TASK-5: this module held a second copy of the outline formula that drifted from it).  It is the installed skill's, found as the lane
    finds it (the profile's cover_skill_scripts, MANUAL_LANE_COVER_SKILL_SCRIPTS over it), so a replay here draws the sticker the lane drew."""
    from .manual_lane.layout import layout

    _skill_renderer(str(layout().cover_skill_scripts / "render_cover.py")).paste_sticker(can, st)


def background(spec):
    im = Image.open(spec["frame"]).convert("RGB")
    x0, y0, w = spec.get("crop") or [0, 0, min(im.width, round(im.height * W / H))]
    h = round(w * H / W)
    if x0 < 0 or y0 < 0 or x0 + w > im.width or y0 + h > im.height:
        raise SystemExit(
            f"crop {spec['crop']} (height {h}) falls outside the {im.width}x{im.height} source"
        )
    can = ImageEnhance.Color(
        im.crop((x0, y0, x0 + w, y0 + h)).resize((W, H), Image.LANCZOS)
    ).enhance(1.12)
    for bx0, by0, bx1, by1 in spec.get("blur", []):
        m = Image.new("L", (W, H), 0)
        ImageDraw.Draw(m).rectangle((bx0, by0, bx1, by1), fill=255)
        can = Image.composite(
            can.filter(ImageFilter.GaussianBlur(22)), can, m.filter(ImageFilter.GaussianBlur(30))
        )
    if spec.get("stickers") or spec.get("foreground_image"):
        can = ImageEnhance.Brightness(can).enhance(0.77).filter(ImageFilter.GaussianBlur(2))
    can = can.convert("RGBA")
    if spec.get("inset"):
        sx, sy, sw, sh = spec["inset"]["src"]
        dx, dy, dw = spec["inset"]["dst"]
        face = (
            im.crop((sx, sy, sx + sw, sy + sh))
            .resize((dw, round(dw * sh / sw)), Image.LANCZOS)
            .convert("RGBA")
        )
        r = max(20, dw // 10)
        b = max(10, dw // 28)
        frame = Image.new("RGBA", (face.width + 2 * b, face.height + 2 * b), (0, 0, 0, 0))
        ImageDraw.Draw(frame).rounded_rectangle(
            (0, 0, frame.width - 1, frame.height - 1), r + b, fill=(255, 255, 255, 255)
        )
        m = Image.new("L", face.size, 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, face.width - 1, face.height - 1), r, fill=255)
        face.putalpha(m)
        can.alpha_composite(frame, (dx - b, dy - b))
        can.alpha_composite(face, (dx, dy))
    if spec.get("foreground_image"):
        with Image.open(spec["foreground_image"]) as source:
            layer = cutout(source, "auto")
        if layer.getchannel("A").getextrema() != (0, 255):
            raise ValueError("COVER_FOREGROUND_NOT_ISOLATED")
        can.alpha_composite(layer.resize((W, H), Image.Resampling.LANCZOS))
    for st in spec.get("stickers", []):
        paste_sticker(can, st)
    return can


def _paint_line(font, text, size, colorway, tilt, stroke="white"):
    """Measure stroke AND shadow, so both must fit the feed-safe area."""
    glyph = line_layer(font, text, size, colorway, stroke).rotate(
        tilt, resample=Image.Resampling.BICUBIC, expand=True
    )
    pad = 48
    painted = Image.new("RGBA", (glyph.width + 2 * pad, glyph.height + 2 * pad))
    shadow = Image.new("RGBA", painted.size)
    mask = Image.new("L", painted.size)
    mask.paste(glyph.getchannel("A").point(lambda a: int(a * 0.4)), (pad + 9, pad + 13))
    shadow.putalpha(mask.filter(ImageFilter.GaussianBlur(10)))
    painted.alpha_composite(shadow)
    painted.alpha_composite(glyph, (pad, pad))
    return painted.crop(painted.getbbox())


def _box(value):
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 4
        or any(isinstance(v, bool) or not isinstance(v, int) for v in value)
    ):
        raise ValueError("COVER_SKILL_BOX_INVALID")
    x0, y0, x1, y1 = value
    if not 0 <= x0 < x1 <= W or not 0 <= y0 < y1 <= H:
        raise ValueError("COVER_SKILL_BOX_INVALID")
    return list(value)


STYLE = "lidousha-zhenyan-gradient.v1"


def replay_title_layer(spec, font_path):
    """Replay the fixed recipe without re-running the layout chooser."""
    from .cover_title_rendering import _basic_layout_engine, sha256_file

    if (
        spec.get("style") != STYLE
        or spec.get("layer_size") != [W, H]
        or spec.get("rendered_layer_size") != [W, H]
        or spec.get("angle_degrees") != 0
        or spec.get("layout_engine") != "basic"
        or spec.get("font_face_index") != 0
        or spec.get("font_file_name") != font_path.name
        or spec.get("font_file_sha256") != sha256_file(font_path)
    ):
        raise ValueError("COVER_SKILL_RENDER_SPEC_INVALID")
    del _basic_layout_engine  # font_at selects this same engine for every glyph.
    face = _box(spec.get("face"))
    keep = [_box(box) for box in spec.get("keep", [])]
    lines = spec.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 2:
        raise ValueError("COVER_SKILL_LINES_INVALID")
    layer = Image.new("RGBA", (W, H))
    for row in lines:
        seg = row.get("segments")
        if not isinstance(seg, list) or len(seg) != 1:
            raise ValueError("COVER_SKILL_SEGMENTS_INVALID")
        text = seg[0].get("text")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > 9
            or any(ord(c) < 32 for c in text)
            or any(c in text for c in "，,")
        ):
            raise ValueError("COVER_SKILL_LINES_INVALID")
        size, tilt = row.get("font_size"), row.get("tilt")
        # Rows written before the rotation carry no stroke: they replay with the original white stroke.
        stroke = row.get("stroke", "white")
        if (
            isinstance(size, bool)
            or not isinstance(size, int)
            or not 60 <= size <= 300
            or isinstance(tilt, bool)
            or tilt not in ALLOWED_TILTS
            or row.get("colorway") not in PAL
            or not isinstance(stroke, str)
            or stroke not in STROKES
        ):
            raise ValueError("COVER_SKILL_RENDER_SPEC_INVALID")
        if missing_glyphs(str(font_path), text):
            raise ValueError("COVER_FONT_GLYPH_COVERAGE_MISSING")
        painted = _paint_line(str(font_path), text, size, row["colorway"], tilt, stroke)
        x, y = row.get("x"), row.get("y")
        if (
            isinstance(x, bool)
            or not isinstance(x, int)
            or isinstance(y, bool)
            or not isinstance(y, int)
            or x < SAFE_X0
            or x + painted.width > SAFE_X1
            or y < 0
            or y + painted.height > H
        ):
            raise ValueError("COVER_TITLE_EXCEEDS_FEED_SAFE_ZONE")
        if row.get("painted_size") != [painted.width, painted.height]:
            raise ValueError("COVER_SKILL_PAINTED_SIZE_MISMATCH")
        for x0, y0, x1, y1 in [face, *keep]:
            if min(x + painted.width, x1) > max(x, x0) and min(y + painted.height, y1) > max(y, y0):
                raise ValueError("COVER_SKILL_TEXT_OCCLUDES_FACE_OR_EVENT")
        layer.alpha_composite(painted, (x, y))
    if lines[-1]["font_size"] < MIN_PUNCH:
        raise ValueError("COVER_TITLE_TOO_SMALL")
    return layer
