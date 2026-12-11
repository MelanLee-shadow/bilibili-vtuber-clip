#!/usr/bin/env python3
"""Render a 李豆沙 talk-clip cover in the house style: live frame + RuiZi ZhenYan gradient text
with a stroke (white, dark or double), drop shadow and a tilt. The stroke, colours, tilt and size ratio come from a
style rotation table shared with vtuber-slice (assets/lidousha/cover_style_rotation.json). Produces the cover, a
phone-size preview and a render record.

usage: render_cover.py SPEC.json --styles PATH --layouts PATH [--recent-templates a,b,c] [--session-templates a,b]
                       [--font PATH] [--out-dir DIR]                            (render)
       render_cover.py SPEC.json --grid [--out-dir DIR]                         (crop + 100px grid, to read the face box)
font: --font, else env LIDOUSHA_COVER_FONT (锐字真言体 ZhenyanGB file). The font file is never committed.
second font: env LIDOUSHA_COVER_LATIN_FONT, else ZCOOLKuaiLe-Regular.ttf beside the font (vtuber-slice assets/<channel>/fonts, OFL).
        A word of Latin letters or digits that the cover font draws like another character of them (glyph_twins.py measures it
        from the font file, the glyphs as this renderer draws them: 锐字真言体's a and o, I and l) is drawn in the first font that
        does not; when none does, the cover is still made and render.json says COVER_GLYPH_AMBIGUOUS with the reason (the writer is told once).
        O and 0 are not told apart by a font: a lone 0 (no digit beside it) is drawn with a slash, sized to its counter and checked at
        thumbnail size AND measured as drawn against every character (glyph_twins.zero_measure: the slash settles no pair by rule; a 0
        that reads as an O or an 8 goes to the second font) (spec "zero_slash": always (default) | never, or env LIDOUSHA_COVER_ZERO_SLASH); a 0 inside a number is not slashed
        (its word goes to the second font, where the 0 is an oval): glyph_twins.lone_zeros is the one definition. Only the drawing
        changes, never the text.
        spec "glyph_fonts": ["狗"]: characters a reader doubted that are drawn in the second font (glyph_twins.doubt says which).
styles: --styles, else env LIDOUSHA_COVER_STYLES. Required for render. A missing or invalid table exits with an error;
        there is no built-in default.
layouts: --layouts, else env LIDOUSHA_COVER_LAYOUTS: the channel's composition templates (vtuber-slice
        assets/<channel>/cover_layout_templates.json). Required unless the spec writes "layout". The selector is the
        repo's src/autoslice/cover_layout_rotation.py (or cover_layout_rotation.py beside this script), the one the
        production lane uses. --recent-templates: the template ids of the last covers, oldest first; --session-templates:
        those of this stream's covers. The template taken and why the others were passed over go to <id>.render.json.

SPEC (pixel values are in the 1920x1080 output unless noted):
{
  "id": "jzq",
  "frame": "frames/f_0091.00.png",        # source image (the selected live frame);
  "stickers": [{"src": "emote/13_得意.png", "cutout": "dark", "x": 980, "y": 330, "h": 760, "rotate": -4}],
                                          # optional cut-out layers (emotes, AI chibi, other streamers, objects):
                                          # cutout auto (AI output)|mask:<small transparent original>|dark|white|green|alpha|none,
                                          # outline px (default 12), flip, crop, fade {"L"|"R"|"T": px}: alpha ramp over px at a
                                          # side where the crop box (not the picture's own edge) cuts the figure inside the canvas
                                          # "face_src": [x0, y0, x1, y1] on ONE sticker (her face in that picture's pixels,
                                          # after "crop"): the template places and sizes that sticker (x, y, h are not needed)
  "crop": [96, 130, 1150],                # x0, y0, width in SOURCE pixels; height = width * 9 / 16
  "face_src": [900, 300, 1200, 640],      # instead of "crop" and "face": her face in the SOURCE frame; the template crops
  "head_top_src": 120,                    # the frame (window) and the face box follows; head_top_src = the top of her head
                                          # (hair, ears) in the source; "keep_src" / "blur_src": boxes in source pixels
  "template": "column-left",              # optional: force one template of the table
  "layout": "top",                        # optional: force a text layout (top | left | right | diagonal | bottom | auto) and
                                          # skip the templates; auto tries left/right/top/diagonal and keeps the biggest
                                          # punchline (it lands on top for almost every frame: do not use it to vary covers)
  "people": "solo",                       # solo | together (others in the same picture) | panels (verified pack guests in front
                                          # of the live scene): which templates apply
  "column_rows": [{"text": "李豆沙"}, {"text": "是猪"}, {"text": "不对！", "punch": true}, {"text": "是熊猫", "punch": true}],
                                          # the cover lines broken at word boundaries into 3-4 short rows, for the column
                                          # templates (without them those templates do not apply)
  "lines": [{"text": "溜进舰长群偷窥"},     # 1-2 lines, <= 9 chars each; line 2 is the punchline.
            {"text": "kmx：快滚！"}],       # colour is chosen by the style unless "color" is written (blue pink orange purple green red yellow)
                                          # "at": 480 (optional, layouts top, bottom and diagonal): the x of the face of the person who says
                                          # this line; the line is centred on it, as far as the feed-safe zone allows
                                          # a column (layout left | right) may stack 3-4 short rows: the same words broken at
                                          # word boundaries; the rows of the punchline carry "punch": true (default: the last row)
  "style_id": "s3-blue-pink-t2-r85-double",  # optional: force one style from the table instead of rotating
  "saturation": 1.0,                      # optional: the colour boost of the frame (default 1.12); 1.0 for a picture already composed
                                          # of several people's pictures, so that nobody's official art is recoloured
  "blur": [[0, 0, 420, 1080]],            # optional boxes to blur (chat boxes, burned subtitles, UI)
  "inset": {"src": [1040, 440, 240, 240], "dst": [1440, 600, 420]},   # optional: her face from the SOURCE, placed at dst x,y,width
  "face": [1100, 300, 1600, 760],         # REQUIRED: face box in OUTPUT pixels, eyebrows to chin, cheek to cheek
                                          # (hair and ears may be covered by text, the face may not)
  "main_face": [1100, 300, 1600, 760],    # optional: the host's face when "face" is a different text-avoidance box;
                                          # the actual layout (where the ink landed relative to it) is measured on it
  "keep": [[400, 500, 900, 1000]],        # optional: other boxes the text may not cover (the other person, the event)
  "tilt": 4,                               # optional, degrees (-4 -3 -2 2 3 4). Written tilt overrides the style.
  "blocks": [{"rows": ["不要！"], "zone": "head", "punch": true, "who": "李豆沙"}]   # optional: 2-3 blocks of text on the picture
                                          # (instead of "lines"), each in its own colour and tilt, by the person who says it; see cover_blocks.py
}
Hand-written line "color", line "size" and top-level "tilt" always win over the style. Rotation never overrides them.
The text's actual place relative to the host's face is measured after layout (cover-actual-layout.v1) and recorded as
cover_layout.actual_layout / family; a written "layout" the ink did not land on exits COVER_LAYOUT_MISMATCH.
"""
import argparse
import contextvars
import hashlib
import importlib.util
import json
import os
import re
import sys
import types
from collections import deque
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont

W, H = 1920, 1080
SIZE = [170, 250]          # default line sizes (px at 1080p): context line, punchline
MIN_PUNCH = 120            # production thumbnail rule: emphasis text >= 120px
SAFE_X0, SAFE_X1 = 260, 1660   # 16:9 feed-safe zone for line layouts: shadow+ink inside [260, 1660]
TEXT_PIXEL_PAD = 48            # room for the 9px offset and Gaussian-blurred text shadow, beyond the ink bbox
FRAME_SATURATION = 1.12        # a live frame is shown a little more saturated (spec "saturation" overrides it)
BLUR_RADIUS = 22               # how far the blurred UI regions are blurred
BLUR_FEATHER = 7               # sigma of the blur mask's falloff: 96% blurred 12 px inside a box edge (the pad of a measured UI box)
SCHEMA = 'lidousha-cover-style-rotation.v1'
# Filled by install_table(); no built-in palette or default style exists in this script.
PAL, STROKES, ALLOWED_TILTS, MIN_CONTRAST, STYLES, TABLE = {}, {}, (), 110, [], None
ROTATION = None
LAYOUTS, LAYOUT = None, None    # the composition template table and its selector module (load_layouts)
# The template table this renderer lays out (full-frame compositions).
# vtuber-slice step 6 checks it before it sends this renderer to the media host (an older renderer has no bottom layout).
LAYOUT_SCHEMA = 'cover-layout-templates.v3'
ACTUAL_LAYOUT_SCHEMA = 'cover-actual-layout.v1'
FIGURE_CUT = 'FIGURE_CUT_ENDS_ABOVE_FRAME_BOTTOM'   # a ranked taste penalty, never a hard refusal

def _fail(code):
    raise SystemExit(code)

def sibling(name):
    """A module shipped beside this script (face_zones.py, cover_blocks.py), loaded by path like the style selector."""
    module_spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(name + '.py'))
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module

FACE, BLOCKS = sibling('face_zones'), sibling('cover_blocks')   # what text may cover of a face (one definition); text blocks
GLYPHS = sibling('glyph_twins')    # which characters a font draws alike (one definition); the font each word is drawn in
BLOCKS_SCHEMA = BLOCKS.SCHEMA

def _rgb(value):
    if not isinstance(value, list) or len(value) != 3 or any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 255 for v in value):
        _fail('COVER_STYLE_TABLE_COLOR_INVALID')
    return tuple(value)

def load_styles(path):
    """Read and validate the shared rotation table. Any problem exits with an error; there is no fallback."""
    global ROTATION
    try:
        raw = Path(path).read_bytes()
    except OSError:
        _fail(f'COVER_STYLE_TABLE_UNREADABLE: {path}')
    try:
        table = json.loads(raw.decode('utf-8'))
    except ValueError:
        _fail('COVER_STYLE_TABLE_JSON_INVALID')
    if not isinstance(table, dict) or table.get('schema_version') != SCHEMA:
        _fail('COVER_STYLE_TABLE_SCHEMA_INVALID')
    palette = table.get('palette')
    if not isinstance(palette, dict) or not palette:
        _fail('COVER_STYLE_TABLE_PALETTE_INVALID')
    for pair in palette.values():
        if not isinstance(pair, dict):
            _fail('COVER_STYLE_TABLE_PALETTE_INVALID')
        _rgb(pair.get('top'))
        _rgb(pair.get('bottom'))
    strokes = table.get('strokes')
    if not isinstance(strokes, dict) or not strokes:
        _fail('COVER_STYLE_TABLE_STROKES_INVALID')
    for recipe in strokes.values():
        if not isinstance(recipe, dict) or (recipe.get('inner') is None and recipe.get('outer') is None):
            _fail('COVER_STYLE_TABLE_STROKES_INVALID')
        for key in ('inner', 'outer'):
            if recipe.get(key) is not None:
                _rgb(recipe[key])
        ratio = recipe.get('outer_extra_ratio')
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or ratio < 0:
            _fail('COVER_STYLE_TABLE_STROKES_INVALID')
    tilts = table.get('allowed_tilts')
    if not isinstance(tilts, list) or not tilts or any(isinstance(t, bool) or not isinstance(t, int) or t == 0 or abs(t) > 6 for t in tilts):
        _fail('COVER_STYLE_TABLE_TILT_INVALID')
    contrast = table.get('contrast') or {}
    if isinstance(contrast.get('min_distance'), bool) or not isinstance(contrast.get('min_distance'), int) or contrast['min_distance'] <= 0:
        _fail('COVER_STYLE_TABLE_CONTRAST_INVALID')
    styles = table.get('styles')
    if not isinstance(styles, list) or not styles:
        _fail('COVER_STYLE_TABLE_STYLES_INVALID')
    seen = set()
    for style in styles:
        if not isinstance(style, dict):
            _fail('COVER_STYLE_TABLE_STYLES_INVALID')
        sid = style.get('style_id')
        if not isinstance(sid, str) or not sid or sid in seen:
            _fail('COVER_STYLE_TABLE_STYLES_INVALID')
        seen.add(sid)
        colors = style.get('colors')
        if not isinstance(colors, list) or len(colors) != 2 or any(c not in palette for c in colors):
            _fail('COVER_STYLE_TABLE_STYLES_INVALID')
        if isinstance(style.get('tilt'), bool) or style.get('tilt') not in tilts:
            _fail('COVER_STYLE_TABLE_STYLES_INVALID')
        ratio = style.get('size_ratio')
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0.3 <= ratio <= 1:
            _fail('COVER_STYLE_TABLE_STYLES_INVALID')
        if style.get('stroke') not in strokes:
            _fail('COVER_STYLE_TABLE_STYLES_INVALID')
    table = dict(table)
    table['table_sha256'] = hashlib.sha256(raw).hexdigest()
    # A repo table locates its own authority; the portable renderer receives the same source beside the script.
    styles_path = Path(path).resolve()
    sources = [Path(__file__).resolve().with_name('cover_style_rotation.py')]
    if styles_path.parent.name == 'lidousha' and styles_path.parent.parent.name == 'assets':
        sources.insert(0, styles_path.parent.parent.parent / 'src/autoslice/cover_style_rotation.py')
    source = next((p for p in sources if p.is_file()), None)
    if source is None:
        raise SystemExit('COVER_STYLE_SELECTOR_UNREADABLE: use the vtuber-slice repo table or provide cover_style_rotation.py beside the renderer')
    module_spec = importlib.util.spec_from_file_location('cover_style_rotation', source)
    rotation = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(rotation)
    ROTATION = rotation
    return table

def install_table(table):
    global PAL, STROKES, ALLOWED_TILTS, MIN_CONTRAST, STYLES, TABLE
    TABLE = table
    PAL = {n: (tuple(p['top']), tuple(p['bottom'])) for n, p in table['palette'].items()}
    STROKES = table['strokes']
    ALLOWED_TILTS = tuple(table['allowed_tilts'])
    MIN_CONTRAST = table['contrast']['min_distance']
    STYLES = table['styles']

def load_layouts(path):
    """Read the composition template table with the repo's selector (src/autoslice/cover_layout_rotation.py beside a table
    in <repo>/assets/<channel>/, else cover_layout_rotation.py beside this script) and install both. A missing or invalid
    table or selector exits with an error; there is no fallback."""
    global LAYOUTS, LAYOUT
    table_path = Path(path).resolve()
    sources = [Path(__file__).resolve().with_name('cover_layout_rotation.py')]
    if table_path.parent.parent.name == 'assets':
        sources.insert(0, table_path.parent.parent.parent / 'src/autoslice/cover_layout_rotation.py')
    source = next((p for p in sources if p.is_file()), None)
    if source is None:
        raise SystemExit('COVER_LAYOUT_SELECTOR_UNREADABLE: use the vtuber-slice repo table or provide cover_layout_rotation.py beside the renderer')
    module_spec = importlib.util.spec_from_file_location('cover_layout_rotation', source)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    try:
        LAYOUTS = module.load_table(table_path)
    except module.CoverLayoutTableError as exc:
        raise SystemExit(str(exc))
    LAYOUT = module
    return LAYOUTS

def default_content_sha256(spec):
    return ROTATION.default_content_sha256(spec)

def font_at(path, size): return ImageFont.truetype(path, size)

LATIN_FONT = 'ZCOOLKuaiLe-Regular.ttf'   # the second font; drawn at the cover font's height, on its baseline, faux-bold to its weight
LATIN_BOLD = GLYPHS.LATIN_BOLD           # faux-bold stroke, of the text size (glyph_twins measures a second font's glyphs the same way)
# What the cover being drawn asks of its drawing, set once by render_templated from the spec (every layout, the pixel audit's
# replays and the blocks' rows read it): rule = the zero-slash rule (glyph_twins.zero_marks says which 0s carry a slash), slash = whether
# any does, forced = the characters a reader doubted that are drawn in the second font (spec "glyph_fonts").
COVER = {'rule': GLYPHS.SLASH_DEFAULT, 'slash': None, 'forced': ()}

def cover_texts(spec):
    """Every text of a spec the way it is drawn: lines, column rows, the rows of the blocks."""
    return [ln['text'] for ln in spec.get('lines') or []] + [r['text'] for r in spec.get('column_rows') or []] + \
           [row for b in spec.get('blocks') or [] for row in b['rows']]

def set_cover(spec):
    """Make the cover's whole text the context of every line drawn from now on: the zero-slash rule (spec "zero_slash" or env
    LIDOUSHA_COVER_ZERO_SLASH: always | never; default always: every lone 0, glyph_twins.lone_zeros) and which characters go to
    the second font (spec "glyph_fonts")."""
    rule = spec.get('zero_slash') or os.environ.get('LIDOUSHA_COVER_ZERO_SLASH') or GLYPHS.SLASH_DEFAULT
    COVER.update(rule=rule, slash=GLYPHS.wants_slash(cover_texts(spec), rule), forced=tuple(spec.get('glyph_fonts') or ()))

def slash_marks(text):
    """One flag per character of `text`: that 0 is drawn with a slash (the one definition, glyph_twins.zero_marks, under the cover's rule)."""
    return GLYPHS.zero_marks(text, COVER['rule'])

def latin_font(path):
    """The second font a word may be drawn in (module docstring)."""
    return os.environ.get('LIDOUSHA_COVER_LATIN_FONT') or os.path.join(os.path.dirname(os.path.abspath(path)), LATIN_FONT)

def font_chain(path):
    """The fonts a word of Latin letters or digits may be drawn in, by preference: the cover font, then the second font (left out
    when it is the cover font itself; kept when missing, glyph_twins.report names it)."""
    second = latin_font(path)
    return [path] if os.path.abspath(second) == os.path.abspath(path) else [path, second]

_RUNS = {}

def runs(path, text):
    """text as (piece, font) runs: each word of Latin letters or digits in the font glyph_twins.choose gives it, the rest in the
    cover font (font None); the characters a reader doubted (spec "glyph_fonts") in the second font."""
    chain, slash, forced = tuple(font_chain(path)), slash_marks(text), COVER['forced']
    if (chain, text, slash, forced) not in _RUNS:
        _RUNS[chain, text, slash, forced] = GLYPHS.split(text, list(chain), slash, forced)
    return _RUNS[chain, text, slash, forced]

def second_font_used(path, texts):
    """Whether a word of the texts is drawn in a font other than the cover font."""
    return any(font for text in texts for _t, font in runs(path, text))

def glyph_report(path, texts):
    """GLYPHS.report for the texts under the fonts of `path`: {} when there is no word of Latin letters or digits."""
    return GLYPHS.report(font_chain(path), texts, COVER['rule'])

_SETTLED = {}

def zero_result(path, text, size, second=None):
    """One lone 0 drawn at `size` in the cover font (`second` None) or in the second font `second`: the counter check (glyph_twins.zero_check:
    the slash neither fills the counter nor goes unseen at thumbnail size) AND the glyph measure (glyph_twins.zero_measure: the 0 as drawn,
    with its slash, is like no character of the class, an O or an 8 included).  A 0 is accepted in a font only when both hold; the numbers
    of both are kept ("counter_ok", "measure")."""
    if second is None:
        check, measure = GLYPHS.zero_check(font_at(path, size)), GLYPHS.zero_measure(path, size, held=text)
    else:
        lf, bold, _dy = GLYPHS.match(path, second, '0', size, LATIN_BOLD)
        check, measure = GLYPHS.zero_check(lf, bold), GLYPHS.zero_measure(second, size, main=path, held=text)
    return {**check, 'ok': check['ok'] and measure['ok'], 'counter_ok': check['ok'], 'measure': measure,
            'why': '; '.join(w for w in (check['why'], measure['why']) if w)}

def zero_pieces(path, text, size):
    """(pieces, records) of one line drawn at `size`: the pieces (text, second font or None, the slash flag of each character, the second
    font as `match` sets it or None) the line is painted in, and the check of every lone 0 (`zero_result`, measured on the drawn glyph at
    this size).  A lone 0 that fails in the cover font (its slash fills the counter or cannot be seen at thumbnail size, or the measure calls it a twin of
    another character) is drawn in the second font (with its slash); when it fails there too it stays there and the record says
    COVER_GLYPH_AMBIGUOUS (the cover is still made).  The record holds both results ("first" = the cover font's, flattened = the font it
    is drawn in)."""
    chain = tuple(font_chain(path))
    key = (os.path.abspath(path), chain, text, size, COVER['rule'], COVER['forced'])
    if key in _SETTLED:
        return _SETTLED[key]
    marks, second = slash_marks(text), chain[1] if len(chain) > 1 and os.path.exists(chain[1]) else None
    items, off = [], 0
    for t, alt in runs(path, text):
        items += [[c, alt, marks[off + i]] for i, c in enumerate(t)]
        off += len(t)
    records = []
    for i, item in enumerate(items):
        if not (item[2] and item[0] in GLYPHS.ZERO):
            continue
        rec = {'text': text, 'index': i, 'size': size}
        first = zero_result(path, text, size)
        if item[1] is None:
            if first['ok']:
                records.append({**rec, 'font': 'cover', 'status': 'OK', **first})
                continue
            if second is None or not GLYPHS.drawable(second, item[0]):
                records.append({**rec, 'font': 'cover', 'status': GLYPHS.STATUS_AMBIGUOUS, **first, 'reason': first['why'] + '; no second font draws it'})
                continue
            item[1] = second
        moved = {'first': first}       # the cover font's own result is always kept (the word may have been sent to the second font by the reference-size pass, `runs`)
        again = zero_result(path, text, size, item[1])
        records.append({**rec, 'font': 'second', 'status': ('OK' if first['ok'] else 'MOVED_TO_SECOND') if again['ok'] else GLYPHS.STATUS_AMBIGUOUS,
                        **again, **moved, **({} if again['ok'] else {'reason': again['why'] + '; the second font is no better'})})
    pieces = []
    for ch, alt, mark in items:
        if pieces and pieces[-1][1] == alt:
            pieces[-1][0] += ch
            pieces[-1][2].append(mark)
        else:
            pieces.append([ch, alt, [mark]])
    out = [(t, alt, tuple(mk), GLYPHS.match(path, alt, t, size, LATIN_BOLD) if alt else None) for t, alt, mk in pieces]
    _SETTLED[key] = out, records
    return _SETTLED[key]

def zero_records(path, drawn):
    """The counter-check records of the lone 0s of the lines a render finally drew: `drawn` = [(text, size)]."""
    return [r for text, size in dict.fromkeys(drawn) if GLYPHS.lone_zeros(text) for r in zero_pieces(path, text, size)[1]]

def missing_glyphs(path, text):
    f = font_at(path, 64)
    def m(c):
        im = Image.new('L', (80, 80), 0)
        ImageDraw.Draw(im).text((4, 0), c, font=f, fill=255)
        return im.tobytes()
    notdef = {m(''), m('\U0010fffd')}
    return [c for c in dict.fromkeys(text) if not c.isspace() and m(c) in notdef]

def _outer_extra(recipe, size):
    if recipe['outer'] is None or not recipe['outer_extra_ratio']:
        return 0
    return max(recipe['outer_extra_min'], int(size * recipe['outer_extra_ratio']))

def line_layer(path, text, size, colorway, stroke='white'):
    f = font_at(path, size)
    recipe = STROKES[stroke]
    w1 = max(6, size // 9)
    extra = _outer_extra(recipe, size)
    pad = w1 + extra + 12
    pieces = zero_pieces(path, text, size)[0]
    width = sum(GLYPHS.advance(t, sec[0], mk) + 2 * sec[1] if sec else GLYPHS.advance(t, f, mk) for t, _alt, mk, sec in pieces)
    tw = int(width) + 2 * pad
    th = int(size * 1.35) + 2 * pad
    org = (pad, pad - int(size * 0.12))
    base = org[1] + f.getmetrics()[0]
    def mask(stroke_width):
        m = Image.new('L', (tw, th), 0)
        d = ImageDraw.Draw(m)
        x = org[0]
        for t, _alt, mk, sec in pieces:
            if sec:
                lf, bold, dy = sec
                x += GLYPHS.paint(d, (x + bold, base + dy), t, lf, anchor='ls', bold=bold, stroke_width=stroke_width, slash=mk) + 2 * bold
            else:
                x += GLYPHS.paint(d, (x, org[1]), t, f, anchor='la', stroke_width=stroke_width, slash=mk)
        return m.point(lambda v: 255 if v > GLYPHS.THRESHOLD else 0)
    def ring(stroke_width):
        m = mask(stroke_width)
        ext = m.copy()
        ImageDraw.floodfill(ext, (0, 0), 128)
        return ext.point(lambda v: 0 if v == 128 else 255)     # fill enclosed holes of the stroke, not of the glyphs
    lay = Image.new('RGBA', (tw, th), (0, 0, 0, 0))
    if recipe['outer'] is not None:
        lay.paste(Image.new('RGBA', lay.size, tuple(recipe['outer']) + (255,)), (0, 0), ring(w1 + extra))
    if recipe['inner'] is not None:
        lay.paste(Image.new('RGBA', lay.size, tuple(recipe['inner']) + (255,)), (0, 0), ring(w1))
    top, bot = PAL[colorway]
    grad = Image.new('RGBA', lay.size)
    gd = ImageDraw.Draw(grad)
    y0, y1 = org[1] + int(size * 0.15), org[1] + int(size * 1.25)
    for y in range(th):
        t = min(1, max(0, (y - y0) / max(1, y1 - y0)))
        gd.line([(0, y), (tw, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)) + (255,))
    lay.paste(grad, (0, 0), mask(0))
    return lay

def cutout(img, mode):
    """Return an RGBA cut-out. dark: sticker on a dark/flat backdrop (official emotes), white: on white,
    green: AI output on a flat green backdrop, alpha: keep existing alpha, none: keep the rectangle."""
    im = img.convert('RGBA')
    if mode == 'auto':                               # AI output: real alpha if present, else a flat green backdrop
        mode = 'alpha' if im.getchannel('A').getextrema()[0] < 128 else 'green'
    if mode == 'none':
        return im
    if mode == 'alpha':
        return im
    if mode.startswith('mask:'):                     # alpha taken from a smaller transparent original (official emotes)
        a = Image.open(mode[5:]).convert('RGBA').getchannel('A').resize(im.size, Image.LANCZOS)
        im.putalpha(a.filter(ImageFilter.GaussianBlur(1.2)).point(lambda v: 0 if v < 70 else 255 if v > 190 else v))
        return im
    rgb = im.convert('RGB')
    w, h = rgb.size
    if mode == 'green':
        px = rgb.load()
        a = Image.new('L', (w, h), 255)
        pa = a.load()
        for y in range(h):
            for x in range(w):
                r, g, b = px[x, y]
                if g > 120 and g > r * 1.35 and g > b * 1.35:
                    pa[x, y] = 0
        im.putalpha(a.filter(ImageFilter.MinFilter(3)))
        return im
    # flood from the border through pixels that are NOT part of the sticker's white outline
    key = (lambda c: sum(c) < 600) if mode == 'dark' else (lambda c: sum(c) > 720)
    m = Image.new('L', (w, h), 0)
    pm = m.load()
    px = rgb.load()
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
    alpha = m.point(lambda v: 255 - v).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.8))
    im.putalpha(alpha)
    return im

def faded(img, sides):
    """`img` with its alpha ramped from 0 at each side named in `sides` ({"L"|"R"|"T": px}) to full `px` in. A picture cut by
    a crop box inside the canvas (a figure's hair run through the box, a sticker narrowed to keep off a face) would end in
    a straight edge there; the ramp ends it softly. A side that leaves through the canvas edge needs none."""
    w, h = img.size
    ramp = Image.new('L', (w, h), 255)
    for side, px in sides.items():
        px = max(1, min(int(px), w if side in ('L', 'R') else h))
        grad = Image.linear_gradient('L')                              # black at the top to white at the bottom
        if side in ('L', 'R'):
            strip = grad.rotate(90, expand=True).resize((px, h), Image.BILINEAR)        # black at the left
            ramp = ImageChops.darker(ramp, _placed(strip.transpose(Image.FLIP_LEFT_RIGHT) if side == 'R' else strip, (w, h), side))
        else:
            strip = grad.resize((w, px), Image.BILINEAR)
            ramp = ImageChops.darker(ramp, _placed(strip, (w, h), side))
    out = img.copy()
    out.putalpha(ImageChops.multiply(img.getchannel('A'), ramp))
    return out

def _placed(strip, size, side):
    layer = Image.new('L', size, 255)
    layer.paste(strip, (size[0] - strip.width, 0) if side == 'R' else (0, 0))
    return layer

def _max_run(img, n, axis):
    """out[i] = max(img[i - n//2 .. i + n//2]) along one axis, 0 beyond the edge (n odd, >= 3).  The picture sits in n//2 of zeros on
    both sides; run[j] = the maximum of 2**k pixels from j on, doubled k times; two overlapping runs cover the window."""
    w, h = img.size
    r = n // 2
    padded = Image.new('L', (w + 2 * r, h) if axis == 0 else (w, h + 2 * r), 0)
    padded.paste(img, (r, 0) if axis == 0 else (0, r))
    pw, ph = padded.size
    def ahead(im, d, extent):        # pixels d on, `extent` of them along the axis; crop() fills what lies outside with 0
        return im.crop((d, 0, d + extent, ph) if axis == 0 else (0, d, pw, d + extent))
    run, size = 1, w if axis == 0 else h
    while run * 2 <= n:
        padded = ImageChops.lighter(padded, ahead(padded, run, pw if axis == 0 else ph))
        run *= 2
    return ImageChops.lighter(ahead(padded, 0, size), ahead(padded, n - run, size))

def max_filter(mask, size):
    """`mask.filter(ImageFilter.MaxFilter(size))` for a mode L mask, as one 1-D maximum along x then one along y: the same bytes,
    without PIL's size**2 compares a pixel (169 for the 13 px sticker outline).  A square window's maximum is the maximum of its
    row maxima.  At an edge PIL's window repeats the edge pixel, mine counts 0 beyond it: the same maximum, since no value is
    below 0 and the edge pixel is in the window either way.  Any other mode or size (even sizes PIL refuses) is PIL's own."""
    if mask.mode != 'L' or size < 3 or size % 2 == 0:
        return mask.filter(ImageFilter.MaxFilter(size))
    return _max_run(_max_run(mask, size, 0), size, 1)

def paste_sticker(can, st):
    img = cutout(Image.open(st['src']), st.get('cutout', 'dark'))
    if st.get('crop'):
        img = img.crop(tuple(st['crop']))
    bbox = img.getchannel('A').getbbox()
    if bbox:
        img = img.crop(bbox)
    hgt = int(st['h'])
    img = img.resize((max(1, round(img.width * hgt / img.height)), hgt), Image.LANCZOS)
    if st.get('flip'):
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    if st.get('fade'):
        img = faded(img, st['fade'])
    ol = int(st.get('outline', 12))
    if ol:
        pad = ol + 4
        big = Image.new('RGBA', (img.width + 2 * pad, img.height + 2 * pad), (0, 0, 0, 0))
        big.alpha_composite(img, (pad, pad))
        ring = max_filter(big.getchannel('A'), 2 * (ol // 2) + 1)
        base = Image.new('RGBA', big.size, (255, 255, 255, 0))
        base.putalpha(ring)
        base.alpha_composite(big)
        img = base
    if st.get('rotate'):
        img = img.rotate(st['rotate'], resample=Image.BICUBIC, expand=True)
    sh = Image.new('RGBA', img.size, (0, 0, 0, 0))
    sh.putalpha(img.getchannel('A').point(lambda a: int(a * 0.35)))
    x, y = int(st['x']), int(st['y'])
    def put(layer, lx, ly):                          # a layer may leave the canvas through any edge (a tall head, wide hair)
        cx, cy = max(0, -lx), max(0, -ly)
        if cx < layer.width and cy < layer.height:
            can.alpha_composite(layer.crop((cx, cy, layer.width, layer.height)), (max(0, lx), max(0, ly)))
    put(sh.filter(ImageFilter.GaussianBlur(9)), x + 8, y + 12)
    put(img, x, y)

def subdued_frame(picture):
    return ImageEnhance.Brightness(picture).enhance(0.77).filter(ImageFilter.GaussianBlur(2))


def background(spec):
    with Image.open(spec['frame']) as source:
        im = source.convert('RGB')
    x0, y0, w = spec.get('crop') or [0, 0, im.width]
    h = round(w * H / W)
    if x0 < 0 or y0 < 0 or x0 + w > im.width or y0 + h > im.height:
        raise SystemExit(f'crop {spec["crop"]} (height {h}) falls outside the {im.width}x{im.height} source')
    can = ImageEnhance.Color(im.crop((x0, y0, x0 + w, y0 + h)).resize((W, H), Image.LANCZOS)).enhance(spec.get('saturation', FRAME_SATURATION))
    masks = [*spec.get('blur', []), *[_to_cover(b, (x0, y0, w)) for b in spec.get('blur_src', [])]]
    if masks:
        m = Image.new('L', (W, H), 0)
        for box in masks:
            ImageDraw.Draw(m).rectangle(tuple(box), fill=255)
        # The mask is the box blurred by BLUR_FEATHER: half blurred at the box's edge, nearly full a pad inside it, nearly
        # none a pad outside it.  A mask that is full inside and nothing outside shows the box's straight border on a
        # screenshot (the vision judge vetoed such covers for clean_layers); measured UI boxes carry a pad
        # (12 px) so that the UI itself is inside the full part.
        can = Image.composite(can.filter(ImageFilter.GaussianBlur(BLUR_RADIUS)), can, m.filter(ImageFilter.GaussianBlur(BLUR_FEATHER)))
    if spec.get('stickers') and spec.get('subdue_frame', True):
        can = subdued_frame(can)
    can = can.convert('RGBA')
    if spec.get('inset'):
        sx, sy, sw, sh = spec['inset']['src']
        dx, dy, dw = spec['inset']['dst']
        face = im.crop((sx, sy, sx + sw, sy + sh)).resize((dw, round(dw * sh / sw)), Image.LANCZOS).convert('RGBA')
        r = max(20, dw // 10)
        b = max(10, dw // 28)
        frame = Image.new('RGBA', (face.width + 2 * b, face.height + 2 * b), (0, 0, 0, 0))
        ImageDraw.Draw(frame).rounded_rectangle((0, 0, frame.width - 1, frame.height - 1), r + b, fill=(255, 255, 255, 255))
        m = Image.new('L', face.size, 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, face.width - 1, face.height - 1), r, fill=255)
        face.putalpha(m)
        can.alpha_composite(frame, (dx - b, dy - b))
        can.alpha_composite(face, (dx, dy))
    for st in spec.get('stickers', []):
        paste_sticker(can, st)
    return can

def stroke_for_box(img, box, stroke):
    """Upgrade pure-white single stroke to 'double' when any 4x2 sub-cell under `box` has bright white hair/UI (L_p85 > 185)."""
    if stroke != 'white' or 'double' not in STROKES:
        return stroke
    x0, y0, x1, y1 = max(0, int(box[0])), max(0, int(box[1])), min(img.width, int(box[2])), min(img.height, int(box[3]))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return stroke
    gray = img.crop((x0, y0, x1, y1)).convert('L')
    gw, gh = gray.size
    for gx in range(4):
        for gy in range(2):
            sub = gray.crop((gx * gw // 4, gy * gh // 2, (gx + 1) * gw // 4, (gy + 1) * gh // 2))
            hist = sub.histogram()
            tot = sum(hist)
            if tot <= 0:
                continue
            acc = 0
            p85 = 0
            target = tot * 0.85
            for val, cnt in enumerate(hist):
                acc += cnt
                if acc >= target:
                    p85 = val
                    break
            if p85 > 185:
                return 'double'
    return stroke


def background_mean(img, box):
    x0, y0, x1, y1 = [int(v) for v in box]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(W, x1), min(H, y1)
    small = img.crop((x0, y0, x1, y1)).resize((1, 1), Image.BOX)
    return small.getpixel((0, 0))

def _line_color(line, index, style):
    return line['color'] if 'color' in line else style['colors'][index]

_LAYERS = contextvars.ContextVar('tilted_layers', default=None)      # the lines drawn in the render running in this thread; None outside one

def tilted(font, text, size, colorway, stroke, tilt):
    """One line painted at `size` and tilted.  Inside render_templated the layer is remembered for that render: fit tries the same
    (line, size) again for every layout, region, template and style attempt.  Shared, never drawn on: callers read its bbox and
    composite it.  Outside a render (a caller using _attempt or _styled on its own) every call draws, as before."""
    layers = _LAYERS.get()
    if layers is None:
        return line_layer(font, text, size, colorway, stroke).rotate(tilt, resample=Image.BICUBIC, expand=True)
    key = (font, text, size, colorway, stroke, tilt)
    if key not in layers:
        layers[key] = line_layer(font, text, size, colorway, stroke).rotate(tilt, resample=Image.BICUBIC, expand=True)
    return layers[key]

def _attempt(spec, lines, font, base_rgba, spec_bg, style):
    """Lay out and paint the cover with one style. Exits with SystemExit when that style does not fit."""
    tilt = spec['tilt'] if 'tilt' in spec else style['tilt']
    ratio = style['size_ratio']
    stroke = style['stroke']
    punch = [i for i, ln in enumerate(lines) if ln.get('punch')] or [len(lines) - 1]     # the rows of the punchline
    # two lines take the style's two colours in turn; stacked rows take them by part (rows before the punchline, punchline)
    colors = [_line_color(ln, i if len(lines) <= 2 else (len(style['colors']) - 1 if i in punch else 0), style) for i, ln in enumerate(lines)]
    overridden = (['tilt'] if 'tilt' in spec else []) + [f'line{i}.{k}' for i, ln in enumerate(lines) for k in ('color', 'size') if k in ln]
    fx0, fy0, fx1, fy1 = spec['face']
    can = base_rgba.copy()
    def zone(layout):   # text area that keeps clear of the face and inside the feed-safe zone
        if layout == 'left':
            return (SAFE_X0 + TEXT_PIXEL_PAD, min(SAFE_X1 - TEXT_PIXEL_PAD, fx0 - 30), 70, H - 20)
        if layout == 'right':
            return (max(SAFE_X0 + TEXT_PIXEL_PAD, fx1 + 30), SAFE_X1 - TEXT_PIXEL_PAD, 70, H - 20)
        if layout == 'bottom':
            return (SAFE_X0 + TEXT_PIXEL_PAD, SAFE_X1 - TEXT_PIXEL_PAD, fy1 + 10, H - 48)
        return (SAFE_X0 + TEXT_PIXEL_PAD, SAFE_X1 - TEXT_PIXEL_PAD, 30, fy0 - 10)
    def paint(i, size):
        return tilted(font, lines[i]['text'], size, colors[i], stroke, tilt)
    def plan(layout, bounds):
        x0, x1, y0, y1 = bounds
        if x1 - x0 < 300 or y1 - y0 < 150:
            return None
        n = len(lines)
        budget = y1 - y0
        def fit(i, size, max_h):
            while True:
                lay = paint(i, size)
                ink = lay.getbbox()                                  # actual painted pixels (stroke included)
                if (ink[2] - ink[0] <= x1 - x0 - (int(W * 0.03) if (n == 2 and i == 0) else 0) and ink[3] - ink[1] <= max_h) or size <= 60:
                    return size, lay, ink
                size -= 6
        if n > 2:   # Multiple display rows share the space above or beside the face.
            k = len(punch)
            share = [(0.58 if k < n else 1.0) / k if i in punch else 0.42 / (n - k) for i in range(n)]
        else:
            share = [0.42, 0.58] if n == 2 else [1.0]
        if layout == 'top' and n > 2 and any('：' in line['text'] for line in lines):
            # Each short setup shares a row with the next phrase. A speaker label stays beside its quote.
            rows = [list(range(2)), list(range(2, n))]
            fitted, positions = [], []
            y = y0
            for indices, fraction in zip(rows, (0.43, 0.57)):
                widths = [1.0 if lines[i]['text'].endswith('：') else max(2, len(lines[i]['text'])) for i in indices]
                available = x1 - x0 - 28 * (len(indices) - 1)
                slots = [available * weight / sum(widths) for weight in widths]
                if len(indices) == 2 and indices[-1] in punch:
                    floor_ink = paint(indices[-1], MIN_PUNCH).getbbox()
                    slots[-1] = max(slots[-1], floor_ink[2] - floor_ink[0])
                    slots[0] = available - slots[-1]
                row = []
                for i, slot in zip(indices, slots):
                    size = lines[i].get('size') or (SIZE[1] if i in punch else SIZE[0])
                    while size >= 60:
                        layer = paint(i, size)
                        ink = layer.getbbox()
                        if ink[2] - ink[0] <= slot and ink[3] - ink[1] <= fraction * (budget - 14):
                            break
                        size = MIN_PUNCH if size > MIN_PUNCH > size - 6 else size - 6
                    else:
                        return None
                    row.append((size, layer, ink))
                row_width = sum(ink[2] - ink[0] for _, _, ink in row) + 28 * (len(row) - 1)
                x = (x0 + x1 - row_width) // 2
                for _, _, ink in row:
                    positions.append((x, y))
                    x += ink[2] - ink[0] + 28
                y += max(ink[3] - ink[1] for _, _, ink in row) + 14
                fitted.extend(row)
            return {'layout': layout, 'zone': (x0, x1, y0, y1), 'fitted': fitted, 'positions': positions,
                        'punch': min(fitted[i][0] for i in punch)}
        fitted = [fit(i, ln.get('size') or (SIZE[1] if i in punch else SIZE[0]), budget * share[i]) for i, ln in enumerate(lines)]
        if layout in ('top', 'bottom') and len(punch) == 1 and n > 1:
            # Reserve measured ink for the punchline before fitting the contextual rows.
            idx = punch[0]
            if fitted[idx][0] < MIN_PUNCH:
                main = fit(idx, MIN_PUNCH, budget)
                room = (budget - (main[2][3] - main[2][1]) - 3 * n) / (n - 1)
                fitted = [main if i == idx else fit(i, ln.get('size') or SIZE[0], room) for i, ln in enumerate(lines)]
        if n == 2 and not lines[0].get('size'):          # the context line stays at most size_ratio of the punchline
            want = max(80, int(fitted[1][0] * ratio))
            if fitted[0][0] > want:
                fitted[0] = fit(0, want, budget * share[0])
        if n > 2 and layout not in ('top', 'bottom'):
            big = min(fitted[i][0] for i in punch)
            small = min([fitted[i][0] for i in range(n) if i not in punch] + [max(80, int(big * ratio))])
            fitted = [fit(i, big if i in punch else small, budget * share[i]) for i in range(n)]
        if sum(ink[3] - ink[1] for _, _, ink in fitted) > budget:
            return None
        return {'layout': layout, 'zone': (x0, x1, y0, y1), 'fitted': fitted, 'punch': min(fitted[i][0] for i in punch)}
    def plan_diagonal():   # line 1 above the face (left-aligned), line 2 below the face (right-aligned)
        if len(lines) != 2:
            return None
        za = (SAFE_X0 + TEXT_PIXEL_PAD, SAFE_X1 - TEXT_PIXEL_PAD, 30, fy0 - 10)
        zb = (SAFE_X0 + TEXT_PIXEL_PAD, SAFE_X1 - TEXT_PIXEL_PAD, fy1 + 10, H - 48)
        if za[3] - za[2] < 110 or zb[3] - zb[2] < 140:
            return None
        out = []
        for i, (x0_, x1_, y0_, y1_) in enumerate((za, zb)):
            ln = lines[i]
            size = ln.get('size') or (SIZE[0] if i == 0 else SIZE[1] + 20)
            while True:
                lay = tilted(font, ln['text'], size, colors[i], stroke, tilt)
                ink = lay.getbbox()
                if (ink[2] - ink[0] <= x1_ - x0_ and ink[3] - ink[1] <= y1_ - y0_) or size <= 60:
                    break
                size -= 6
            out.append((size, lay, ink))
        if not lines[0].get('size') and out[0][0] > out[1][0] * ratio:
            ln = lines[0]
            size = int(out[1][0] * ratio)
            lay = tilted(font, ln['text'], size, colors[0], stroke, tilt)
            out[0] = (size, lay, lay.getbbox())
        return {'layout': 'diagonal', 'zone': (za, zb), 'fitted': out, 'punch': out[1][0]}
    wanted = spec.get('layout', 'auto')
    names = ['left', 'right', 'top', 'diagonal'] if wanted == 'auto' else [wanted]
    def zones(layout):
        regions = [zone(layout)]
        if not spec.get('free_text_zones'):
            return regions
        for a, b, c, d in spec.get('keep', []):
            free = []
            for left, right, top, bottom in regions:
                if a >= right or c <= left or b >= bottom or d <= top:
                    free.append((left, right, top, bottom))
                else:
                    free.extend([(left, min(right,a-16), top, bottom), (max(left,c+16), right, top, bottom),
                                 (left, right, top, min(bottom,b-16)), (left, right, max(top,d+16), bottom)])
            regions = [rect for rect in free if rect[1]-rect[0]>=300 and rect[3]-rect[2]>=150]
        return regions
    plans = []
    for name in names:
        candidates = [plan_diagonal()] if name == 'diagonal' else [plan(name, area) for area in zones(name)]
        plans.extend(p for p in candidates if p)
    if not plans:
        raise SystemExit(f'脸周围放不下文字（版式 {wanted}）：重新裁切让脸偏到一侧，或缩短文字')
    best = max(plans, key=lambda p: p['punch'])
    layout = best['layout']
    if layout == 'diagonal':
        (x0, x1, y0, y1), zb = best['zone']
    else:
        x0, x1, y0, y1 = best['zone']
    record = []
    warnings = []
    low_contrast = False
    y = y0
    if layout == 'bottom':      # the words stand on the bottom edge of their zone, directly on the picture
        y = y1 - sum(ink[3] - ink[1] + int(size * 0.02) for size, _, ink in best['fitted'])
    for i, (size, lay, ink) in enumerate(best['fitted']):
        ln = lines[i]
        iw, ih = ink[2] - ink[0], ink[3] - ink[1]
        if i in punch and size < MIN_PUNCH:
            raise SystemExit(f'「{ln["text"]}」最多只能放到 {size}px（下限 {MIN_PUNCH}px）：缩短文字，或重新裁切给文字留出地方')
        stagger = int(W * 0.03) if (len(lines) == 2 and i == 0) else 0
        if layout == 'diagonal' and i == 1:
            y = zb[3] - ih
            x = zb[1] - iw
        elif layout == 'diagonal':
            x = x0
        else:
            across = (x0 if i == 0 else x1 - iw) if len(lines) == 2 else (x0 + x1 - iw) // 2
            x = {'left': x0 + stagger, 'right': x1 - iw - stagger, 'top': across, 'bottom': across}[layout]
        if 'positions' in best:
            x, y = best['positions'][i]
        elif 'at' in ln and layout in ('top', 'diagonal', 'bottom'):
            x = int(ln['at']) - iw // 2     # the line stands by the person who says it
        if spec.get('free_text_zones') and layout != 'diagonal':
            x = max(x0, min(x, x1-iw))
        x = max(SAFE_X0 + TEXT_PIXEL_PAD, min(x, SAFE_X1 - TEXT_PIXEL_PAD - iw))
        px, py = x - ink[0], y - ink[1]                     # paste so the ink box starts at (x, y)
        sh = Image.new('RGBA', lay.size, (0, 0, 0, 0))
        sh.putalpha(lay.split()[3].point(lambda a: int(a * 0.4)))
        can.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)), (px + 9, py + 13))
        can.alpha_composite(lay, (px, py))
        bg_mean = background_mean(spec_bg, (x, y, x + iw, y + ih))
        col = PAL[colors[i]][1]
        if sum((a - b) ** 2 for a, b in zip(bg_mean, col)) ** 0.5 < MIN_CONTRAST:
            low_contrast = True
            warnings.append(f'WARN 「{ln["text"]}」的颜色和背景太接近（背景平均 {bg_mean}）：换一套配色')
        record.append(dict(text=ln['text'], size=size, x=x, y=y, w=iw, h=ih, color=colors[i], layout=layout, tilt=tilt, stroke=stroke, **({'at': ln['at']} if 'at' in ln else {})))
        y += ih + int(size * 0.02)
    for rr in record:
        if any(FACE.overlap_share((rr['x'], rr['y'], rr['x'] + rr['w'], rr['y'] + rr['h']), box) > FACE.BOX_SHARE for box in [spec['face']] + spec.get('keep', [])):
            raise SystemExit(f'「{rr["text"]}」压到脸或要保留的画面上了：换版式、换裁切或缩短文字')
    if len(record) == 2 and record[1]['size'] < record[0]['size']:
        warnings.append(f'WARN 笑点行「{record[1]["text"]}」({record[1]["size"]}px) 比第一行小：缩短笑点行，或把第一行写短')
    return {'style': style, 'layout': layout, 'canvas': can, 'record': record, 'low_contrast': low_contrast, 'warnings': warnings, 'overridden': overridden,
                'punch': best['punch']}

def select_style(table, content_sha256, attempt, recent_style_ids=()):
    res, selection = ROTATION.select_style(table, content_sha256, attempt=attempt, recent_style_ids=recent_style_ids)
    selection['overridden'] = res['overridden']
    return res, selection

def _check_lines(spec):
    lines = spec['lines']
    if 'face' not in spec:
        raise SystemExit('spec 缺 face（脸在成品里的位置 [x0,y0,x1,y1]）')
    if not 1 <= len(lines) <= 4:
        raise SystemExit('cover text must fit in one to four display rows')
    for ln in lines:
        if len(ln['text']) > 9:
            raise SystemExit(f'「{ln["text"]}」超过 9 字：缩短文字，不要缩小字号')
    bad = [ln['color'] for ln in lines if 'color' in ln and ln['color'] not in PAL]
    if bad:
        raise SystemExit(f'未知配色 {bad}：可用 {" ".join(PAL)}')
    if 'tilt' in spec and (isinstance(spec['tilt'], bool) or spec['tilt'] not in ALLOWED_TILTS):
        raise SystemExit(f'tilt {spec["tilt"]} 不在 {list(ALLOWED_TILTS)} 之内')

def actual_layout(spec, record):
    """Classify the final stroke-inclusive ink boxes relative to the host's face on the canvas."""
    fx0, fy0, fx1, fy1 = spec.get('main_face') or spec['face']
    x0 = min(row['x'] for row in record)
    y0 = min(row['y'] for row in record)
    x1 = max(row['x'] + row['w'] for row in record)
    y1 = max(row['y'] + row['h'] for row in record)
    # A clean vertical band wins even if the text starts off to one side (including speaker-anchored lines).
    if len(record) == 2 and record[0]['y'] + record[0]['h'] <= fy0 and record[1]['y'] >= fy1:
        if record[1]['y'] - record[0]['y'] - record[0]['h'] > int(record[0]['size'] * 0.02):
            return {'text': 'diagonal', 'rows': 'lines'}
    gaps = {'top': fy0 - y1, 'bottom': y0 - fy1, 'left': fx0 - x1, 'right': x0 - fx1}
    # If the measured edges touch or overlap a little, use the pair of edges closest to separating the boxes.
    direction = next((side for side, gap in gaps.items() if gap >= 0), max(gaps, key=gaps.get))
    rows = spec.get('rows') or ('column' if len(record) > 2 else 'lines')
    return {'text': direction, 'rows': rows if direction in ('left', 'right') else 'lines'}

def _styled(spec, font, recent_style_ids, sha):
    """Lay the spec out in the rotated text style: (attempt result, style selection). Exits when no style fits."""
    _check_lines(spec)
    lines = spec['lines']
    miss = missing_glyphs(font, ''.join(ln['text'] for ln in lines))
    if miss:
        raise SystemExit(f'字体缺字 {"".join(miss)}：改写措辞，不要混用其他字体')
    base = background(spec)
    spec_bg = base.convert('RGB')
    forced = spec.get('style_id')
    if forced is not None:
        matches = [s for s in STYLES if s['style_id'] == forced]
        if not matches:
            raise SystemExit(f'style_id {forced!r} 不在风格表里')
        table = {**TABLE, 'styles': matches}
        recent_style_ids = ()
    else:
        table = TABLE
    res, selection = select_style(table, sha, lambda style: _attempt(spec, lines, font, base, spec_bg, style), recent_style_ids)
    actual = actual_layout(spec, res['record'])
    requested = spec.get('layout', 'auto')
    if requested not in ('auto', actual['text']):
        raise SystemExit(f'COVER_LAYOUT_MISMATCH: requested={requested} actual={actual["text"]}')
    selection['actual_layout'] = actual
    if forced is not None:
        selection['selection'] = 'spec_style_id'
    return res, selection

def _to_cover(box, crop):
    x0, y0, w = crop
    k = W / w
    return [round((box[0] - x0) * k), round((box[1] - y0) * k), round((box[2] - x0) * k), round((box[3] - y0) * k)]

def _place_sticker(st, framing):
    """Size and place the sticker whose face is `face_src` (in its picture, after its crop) as the template frames her:
    the face `face_frac` of the height, its centre at `face_x_frac`, its top at `face_top_frac` (None: the face in the
    middle of the height). Returns (her face box on the cover, cut): `cut` is True when the picture cuts her flat at its
    bottom (an emote cut at the waist) and that edge stops inside the canvas, so she seems to hang in mid-air.  That is a
    taste question, not one of the hard floors (face uncovered, words >= 120px): render_templated ranks such a template
    after every one that shows her whole, and records why (admin 12-02, requirements section 12)."""
    with Image.open(st['src']) as raw:
        img = cutout(raw, st.get('cutout', 'dark'))
    if st.get('crop'):
        img = img.crop(tuple(st['crop']))
    bx0, by0, bx1, by1 = img.getchannel('A').getbbox() or (0, 0, img.width, img.height)
    fx0, fy0, fx1, fy1 = st['face_src']
    fx0, fx1, fy0, fy1 = fx0 - bx0, fx1 - bx0, fy0 - by0, fy1 - by0
    if st.get('flip'):
        fx0, fx1 = (bx1 - bx0) - fx1, (bx1 - bx0) - fx0
    target = framing['face_frac'] * H
    k = target / (fy1 - fy0)
    pad = int(st.get('outline', 12)) + 4 if int(st.get('outline', 12)) else 0
    cx = (framing.get('face_x_frac') if framing.get('face_x_frac') is not None else 0.5) * W
    top = framing['face_top_frac'] * H if framing.get('face_top_frac') is not None else (H - target) / 2
    st['h'] = round((by1 - by0) * k)
    st['x'] = round(cx - (fx0 + fx1) / 2 * k - pad)
    st['y'] = round(top - fy0 * k - pad)
    cut = by1 >= img.height - 1 and st['y'] + pad + st['h'] < H
    st.pop('face_src')
    face = [round(st['x'] + pad + fx0 * k), round(st['y'] + pad + fy0 * k), round(st['x'] + pad + fx1 * k), round(st['y'] + pad + fy1 * k)]
    return face, cut

def template_spec(spec, template):
    """The spec laid out as `template`: its text layout and rows, and, when the spec gives
    her face in the source (`face_src` on the frame or on one sticker), the window of the frame or the place of the
    sticker that frames her as the template says. Raises the selector's TemplateRefused when the frame has no such window."""
    out = json.loads(json.dumps(spec))
    out.update(layout=template['text'], rows=template['rows'])
    if template['rows'] == 'column':
        out['lines'] = [dict(r) for r in spec['column_rows']]
    framing = template['framing']
    if 'frame' in out and out.get('face_src') and 'crop' not in spec:
        with Image.open(out['frame']) as im:
            sw, sh = im.size
        made, why = LAYOUT.window(out['face_src'], out.get('head_top_src'), out.get('keep_src') or [],
                                  framing, src_w=sw, src_h=sh)
        if made is None:
            raise LAYOUT.TemplateRefused(why)
        face = out['face_src']
        head = [face[0], out['head_top_src'], face[2], min(sh, face[3]+round(.30*(face[3]-face[1])))]
        keep = [head, *(out.get('keep_src') or [])]
        required = [min(b[0] for b in keep), min(b[1] for b in keep), max(b[2] for b in keep), max(b[3] for b in keep)]
        anchor = ((face[0]+face[2])/2, framing['face_x_frac']) if out['layout'] in ('left', 'right') else None
        made['crop'] = LAYOUT.avoid_ui(made['crop'], required, out.get('avoid_src', []), sw, sh,
                                       bars=out.get('room_bars_src', []), face_anchor=anchor)
        out['crop'], out['face'] = made['crop'], _to_cover(face, made['crop'])
        out['keep'] = [*out.get('keep', []), *[_to_cover(b, made['crop']) for b in out.get('keep_src') or []]]

    for i, st in enumerate(out.get('stickers', [])):
        if i == 0 and out.get('route') == 'emote':
            with Image.open(st['src']) as raw:
                layer = cutout(raw, st.get('cutout', 'dark'))
            if st.get('crop'):
                layer = layer.crop(tuple(st['crop']))
            bounds = layer.getchannel('A').getbbox()
            if not bounds:
                raise LAYOUT.TemplateRefused('COVER_EMOTE_EMPTY')
            protected = [*out.get('keep', []), *out.get('live_faces', [])]
            if out.get('face_src'):
                protected.append(out['face'])
            x, y, width, h = LAYOUT.corner_emote(bounds[2]-bounds[0], bounds[3]-bounds[1], out['layout'], protected)
            st.update(x=x, y=y, h=h, outline=0)
            # Without a measured emote face keep the text off the entire sticker.
            if st.get('face_src'):
                scale = h/(bounds[3]-bounds[1])
                box = [round((y if n%2 else x)+(v-bounds[n%2])*scale) for n,v in enumerate(st.pop('face_src'))]
                out['emote_face'] = box
            else:
                box = [x,y,x+width,y+h]
            out.update(face=box, keep=protected, free_text_zones=True)
        elif 'face_src' in st:
            out['face'], cut = _place_sticker(st, framing)
            if cut:
                out['figure_cut'] = FIGURE_CUT
    return out

def render_templated(spec, font, recent_style_ids=(), content_sha256=None, template_history=(), session_history=()):
    """_render_templated, with selection['glyph']: which font each word of Latin letters or digits was drawn in, and, when no font
    draws one of them unlike another, COVER_GLYPH_AMBIGUOUS and the reason (the cover is still made; the caller tells the writer)."""
    set_cover(spec)
    token = _LAYERS.set({})          # the tilted lines this render paints, shared by every attempt of it and gone with it
    try:
        cover, record, selection, final = _render_templated(spec, font, recent_style_ids, content_sha256, template_history, session_history)
    finally:
        _LAYERS.reset(token)
    if glyph := glyph_report(font, [ln['text'] for ln in final['lines']]):
        selection['glyph'] = glyph
        drawn = [(row, r['size']) for r in record for row in (r.get('rows') or [r['text']])]
        if zeros := zero_records(font, drawn):         # every lone 0 the render drew, with the counter check at the size it was drawn
            glyph['zeros'] = zeros
            if bad := [z for z in zeros if z['status'] == GLYPHS.STATUS_AMBIGUOUS]:
                glyph['status'] = GLYPHS.STATUS_AMBIGUOUS
                glyph['reason'] = '；'.join(['封面字里单独的「0」画不清：' + z['reason'] for z in bad] + ([glyph['reason']] if glyph.get('reason') else []))
        if glyph['status'] != 'OK':
            print(f'WARN {glyph["status"]}: {glyph["reason"]}', file=sys.stderr)
    return cover, record, selection, final

def _render_templated(spec, font, recent_style_ids=(), content_sha256=None, template_history=(), session_history=()):
    """Return (cover RGB, record, selection, the spec as laid out). Without a written "layout" the composition comes
    from the channel's template table (load_layouts) through the repo's selector: the templates that apply, the recent
    ones last, each tried until one fits with its punchline at the table's floor; selection['cover_layout'] says which
    and why the others were passed over, and the actual layout the ink landed on (actual_layout, family)."""
    if spec.get('blocks'):      # blocks of text on the picture: cover_blocks.py lays them out (no template table, no strip)
        return BLOCKS.render(types.SimpleNamespace(**globals()), spec, font, recent_style_ids, content_sha256)
    sha = content_sha256 or default_content_sha256(spec)
    if spec.get('layout'):
        res, selection = _styled(spec, font, recent_style_ids, sha)
        layout_selection = {'selection': 'spec_layout', 'layout': selection['actual_layout']['text']}
        final = spec
    else:
        if LAYOUTS is None:
            raise SystemExit('need --layouts or LIDOUSHA_COVER_LAYOUTS pointing at <channel>/cover_layout_templates.json (no built-in default), or write "layout" in the spec')
        table = LAYOUTS
        if spec.get('template'):
            table = {**LAYOUTS, 'templates': [t for t in LAYOUTS['templates'] if t['template_id'] == spec['template']]}
            if not table['templates']:
                raise SystemExit(f'template {spec["template"]!r} 不在样板表里')
        facts = {'people': spec.get('people', 'solo'), 'lines': [ln['text'] for ln in spec['lines']],
                 'column_rows': bool(spec.get('column_rows')), 'fans_emote': bool(spec.get('fans_emote')),
                 'watching': bool(spec.get('watching')),
                 'small_game_host': bool(spec.get('game_screen') and 'face_src' in spec and
                                         (not spec['face_src'] or spec['face_src'][3]-spec['face_src'][1] < H*.25)), **({'route': spec['route']} if spec.get('route') else {})}
        allow_cut = [False]
        def attempt(template):
            laid = template_spec(spec, template)
            if laid.get('figure_cut') and not allow_cut[0]:
                raise LAYOUT.TemplateRefused(FIGURE_CUT)       # first pass: templates that show her whole
            _check_lines(laid)
            probe = STYLES[int(sha[:16], 16) % len(STYLES)]     # one style first: a layout that does not fit is refused at once
            base = background(laid)
            _attempt(laid, laid['lines'], font, base, base.convert('RGB'), probe)
            res, selection = _styled(laid, font, recent_style_ids, sha)
            return {'punch': res['punch'], 'res': res, 'selection': selection, 'spec': laid}
        def select():
            return LAYOUT.select(table, facts, attempt=attempt, history=list(template_history),
                                 session_history=list(session_history), content_sha256=sha)
        try:
            try:
                made, layout_selection = select()
            except LAYOUT.TemplateRefused as exc:
                if FIGURE_CUT not in str(exc):
                    raise
                allow_cut[0] = True                            # ranked last, not refused: only cut layouts remain
                made, layout_selection = select()
        except LAYOUT.TemplateRefused as exc:
            raise SystemExit(f'没有一个构图样板放得下：{exc}')
        if made['spec'].get('figure_cut'):
            layout_selection['advice'] = [FIGURE_CUT]
            print(f'WARN {FIGURE_CUT}：只有人物下缘停在画面里的构图放得下（排在完整人物之后，不作硬拒）', file=sys.stderr)
        res, selection, final = made['res'], made['selection'], made['spec']
        if spec.get('template'):
            layout_selection['selection'] = 'spec_template'
        print(LAYOUT.describe(layout_selection), file=sys.stderr)
    if actual := selection.get('actual_layout'):
        actual = LAYOUT.measured_layout(actual, final.get('composition')) if LAYOUT is not None else actual
        family = LAYOUT.layout_family(actual) if LAYOUT is not None else f'{actual["text"]}-{actual["rows"]}'
        layout_selection.update(actual_layout=actual, family=family)
    selection['cover_layout'] = layout_selection
    for message in res['warnings']:
        print(message, file=sys.stderr)
    print(f'layout={res["layout"]} punch={res.get("punch")}px style={selection["style_id"]}', file=sys.stderr)
    return res['canvas'].convert('RGB'), res['record'], selection, final

def render(spec, font, recent_style_ids=(), content_sha256=None, template_history=(), session_history=()):
    """Return (cover RGB, record, selection); see render_templated."""
    return render_templated(spec, font, recent_style_ids, content_sha256, template_history, session_history)[:3]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('spec')
    ap.add_argument('--font', default=os.environ.get('LIDOUSHA_COVER_FONT'))
    ap.add_argument('--styles', default=None, help='path to lidousha/cover_style_rotation.json (or env LIDOUSHA_COVER_STYLES)')
    ap.add_argument('--out-dir', default='.')
    ap.add_argument('--grid', action='store_true', help='only write <id>.grid.png to read the face box')
    ap.add_argument('--recent', default='', help='comma-separated style_ids of recent covers, oldest first')
    ap.add_argument('--layouts', default=None, help='path to <channel>/cover_layout_templates.json (or env LIDOUSHA_COVER_LAYOUTS)')
    ap.add_argument('--recent-templates', default='', help='comma-separated template ids of recent covers, oldest first')
    ap.add_argument('--session-templates', default='', help='comma-separated template ids of this stream\'s covers, oldest first')
    a = ap.parse_args()
    if a.grid:
        spec = json.loads(Path(a.spec).read_text(encoding='utf-8'))
        os.makedirs(a.out_dir, exist_ok=True)
        print(FACE.grid(background(spec).convert('RGB'), os.path.join(a.out_dir, spec.get('id', 'cover') + '.grid.png'), (W, H, SAFE_X0, SAFE_X1)))
        return
    styles_path = a.styles or os.environ.get('LIDOUSHA_COVER_STYLES')
    if not styles_path:
        raise SystemExit('need --styles or LIDOUSHA_COVER_STYLES pointing at lidousha/cover_style_rotation.json (no built-in default)')
    install_table(load_styles(styles_path))
    layouts_path = a.layouts or os.environ.get('LIDOUSHA_COVER_LAYOUTS')
    if layouts_path:
        load_layouts(layouts_path)
    if not a.font or not os.path.exists(a.font):
        raise SystemExit('need --font or LIDOUSHA_COVER_FONT pointing at 锐字真言体')
    spec = json.loads(Path(a.spec).read_text(encoding='utf-8'))
    os.makedirs(a.out_dir, exist_ok=True)
    recent = [s for s in a.recent.split(',') if s.strip()]
    def ids(text):
        return [s for s in text.split(',') if s.strip()]
    cover, rec, selection, laid = render_templated(spec, a.font, recent_style_ids=recent, template_history=ids(a.recent_templates),
                                                   session_history=ids(a.session_templates))
    base = os.path.join(a.out_dir, spec.get('id', 'cover'))
    cover.save(base + '.png')
    phone = cover.resize((180, 101), Image.LANCZOS)
    phone.save(base + '.phone.png')
    phone.resize((540, 303), Image.NEAREST).save(base + '.phone-x3.png')
    layout_selection = selection.pop('cover_layout')
    selection.pop('actual_layout')
    latin = {'latin_font': latin_font(a.font), 'latin_font_sha256': hashlib.sha256(Path(latin_font(a.font)).read_bytes()).hexdigest()} \
        if second_font_used(a.font, [ln['text'] for ln in laid['lines']]) or any(z['font'] == 'second' for z in selection.get('glyph', {}).get('zeros', [])) else {}
    record = dict(spec=laid, font=a.font, font_sha256=hashlib.sha256(Path(a.font).read_bytes()).hexdigest(), **latin, lines=rec, size=[W, H],
                   cover_style=selection, cover_layout=layout_selection)
    Path(base + '.render.json').write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')
    print(base + '.png')
    print(base + '.phone-x3.png')

if __name__ == '__main__':
    main()
