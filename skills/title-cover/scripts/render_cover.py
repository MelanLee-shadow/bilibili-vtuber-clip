#!/usr/bin/env python3
"""Render a 李豆沙 talk-clip cover in the house style: live frame + heavy cover gradient text
with a stroke (white, dark or double), drop shadow and a tilt. The stroke, colours, tilt, size ratio and optional
multi-font routing come from a style rotation table shared with vtuber-slice (assets/lidousha/cover_style_rotation.json).
Produces the cover, a phone-size preview and a render record.

usage: render_cover.py SPEC.json --styles PATH --layouts PATH [--recent-templates a,b,c] [--session-templates a,b]
                       [--recent-fonts a,b] [--font PATH] [--out-dir DIR]         (render)
       render_cover.py SPEC.json --grid [--out-dir DIR]                           (crop + 100px grid, to read the face box)
font: --font, else env LIDOUSHA_COVER_FONT (default primary font: 锐字真言体 ZhenyanGB file). The font file is never committed.
      Optional verified multi-font pool beside primary font (`select_cover_font`):
      - zhenyan: RuiZiZhenYan.ttf (sha256 ec8523db8f8373eb49e0fa87da5fd12c4d0d0896f2072a220c578c0e778d10da)
      - rounded_heavy: ResourceHanRoundedCN-Heavy.ttf (SIL OFL, sha256 dfc757d9c5ae597cac15b12a51a1cee07af500cc8cf7439b243e1bb94b2b1f83)
      - sans_heavy: SourceHanSansSC-Heavy.otf (SIL OFL, sha256 6374b11bc4c2cd4bd7be1a1d64cf5047906c8a6a025c64e023c6792e50ba985e)
      When `table` enables `font_routing` (or `spec` specifies `font_path` / `font_id` / `font_routing`) and `spec` does not
      lock a single font (`lock_font`), `select_cover_font` routes by modality (`blocks` vs line, total substantive chars >= 16,
      soft/cute tone markers, `missing_glyphs` fallback, and `sha` rotation skipping `recent_font_ids`).  When a caller passes a
      fixed `--font` and `table` does NOT enable `font_routing`, the passed `font` is kept 100% unchanged except for lossless
      automatic fallback when `primary_font` lacks glyphs (`missing_glyphs`) and a verified sibling CJK font covers them.
second font: env LIDOUSHA_COVER_LATIN_FONT, else ZCOOLKuaiLe-Regular.ttf beside the font (vtuber-slice assets/<channel>/fonts, OFL).
        A word of Latin letters or digits is drawn in the cover font whenever that font has its glyphs (vtuber-slice admin ruling
        "SC" drawn in the second font read as "5C"); the second font only draws a word the cover font lacks a glyph of
        (glyph_twins.choose).  Two characters of the text the cover font draws alike (glyph_twins.py measures it from the font file,
        the glyphs as this renderer draws them: 锐字真言体's a and o, I and l, S and 5) still make the cover, and render.json says
        COVER_GLYPH_AMBIGUOUS with the reason (the writer is told once).
        O and 0 are not told apart by a font: a lone 0 (no digit beside it) is drawn with a slash, sized to its counter and checked at
        thumbnail size AND measured as drawn against every character (glyph_twins.zero_measure: the slash settles no pair by rule; a 0
        that reads as an O or an 8 goes to the second font) (spec "zero_slash": always (default) | never, or env LIDOUSHA_COVER_ZERO_SLASH); a 0 inside a number is not slashed
        (its word stays in the cover font): glyph_twins.lone_zeros is the one definition. Only the drawing
        changes, never the text.
        spec "glyph_fonts": ["狗"]: characters a reader doubted that are drawn in the second font (glyph_twins.doubt says which; never a
        Latin letter or a digit: those stay in the cover font and the doubt is COVER_GLYPH_AMBIGUOUS for the review, admin 12-12).
styles: --styles, else env LIDOUSHA_COVER_STYLES. Required for render. A missing or invalid table exits with an error;
        there is no built-in default.
layouts: --layouts, else env LIDOUSHA_COVER_LAYOUTS: the channel's composition templates (vtuber-slice
        assets/<channel>/cover_layout_templates.json). Required unless the spec writes "layout". The selector is the
        repo's src/autoslice/cover_layout_rotation.py (or cover_layout_rotation.py beside this script), the one the
        production lane uses. --recent-templates: the template ids of the last covers, oldest first; --session-templates:
        those of this stream's covers. The template taken and why the others were passed over go to <id>.render.json.
"""
import argparse
import bisect
import contextvars
import hashlib
import importlib.util
import json
import os
import re
import sys
import types
import unicodedata
from collections import OrderedDict, deque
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

KNOWN_COVER_FONTS = {
    'zhenyan': {
        'file': 'RuiZiZhenYan.ttf',
        'sha256': 'ec8523db8f8373eb49e0fa87da5fd12c4d0d0896f2072a220c578c0e778d10da',
    },
    'rounded_heavy': {
        'file': 'ResourceHanRoundedCN-Heavy.ttf',
        'sha256': 'dfc757d9c5ae597cac15b12a51a1cee07af500cc8cf7439b243e1bb94b2b1f83',
    },
    'sans_heavy': {
        'file': 'SourceHanSansSC-Heavy.otf',
        'sha256': '6374b11bc4c2cd4bd7be1a1d64cf5047906c8a6a025c64e023c6792e50ba985e',
    },
}
DEFAULT_SOFT_MARKERS = ('～', '~', '♡', '♥', '♪', '☆', '✨', '🥰', '😘', '🥺', '😭', '😋', '😊', '💕', '❤️',
                        '呀', '嘛', '哟', '捏', '呐', '呜', '喵', '啾', '啵', '宝贝', '摸摸', '卖萌', '撒娇', 'gachi')
DENSE_CHAR_THRESHOLD = 16
_NON_SUBSTANTIVE_EXTRA = frozenset('~～+<>=|\\/＾^`´¨¯°±×÷→←↑↓↗↘↖↙')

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
    if spec.get('blocks'):
        return BLOCKS.content_sha256(spec)
    return ROTATION.default_content_sha256(spec)

_FONT_OBJECTS = {}

def font_at(path, size):
    if not isinstance(path, (str, os.PathLike)) or not os.path.isfile(path):
        return ImageFont.truetype(path, size)
    st = os.stat(path)
    key = (os.path.abspath(path), int(size), st.st_size, st.st_mtime_ns)
    font = _FONT_OBJECTS.get(key)
    if font is None:
        if len(_FONT_OBJECTS) > 256:
            _FONT_OBJECTS.clear()
        font = ImageFont.truetype(path, size)
        _FONT_OBJECTS[key] = font
    return font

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

def _mode_texts(spec):
    if spec.get('blocks'):
        return [row for b in spec['blocks'] for row in b['rows']]
    return [ln['text'] for ln in (spec.get('lines') or spec.get('column_rows') or [])]

def _substantive_count(texts):
    joined = ''.join(texts)
    return sum(1 for c in joined if unicodedata.category(c)[0] in ('L', 'N'))

def _pool_definitions(table):
    defs = {fid: dict(meta) for fid, meta in KNOWN_COVER_FONTS.items()}
    raw_pool = table.get('font_pool') if isinstance(table, dict) else None
    if isinstance(raw_pool, dict):
        for fid, entry in raw_pool.items():
            if isinstance(entry, dict):
                fname = entry.get('file') or entry.get('filename') or defs.get(fid, {}).get('file')
                sha = entry.get('sha256', defs.get(fid, {}).get('sha256'))
                if fname:
                    defs[str(fid)] = {'file': str(fname), 'sha256': sha}
    elif isinstance(raw_pool, list):
        for entry in raw_pool:
            if isinstance(entry, dict):
                fid = entry.get('font_id') or entry.get('id')
                fname = entry.get('file') or entry.get('filename')
                if fid and fname:
                    sha = entry.get('sha256', defs.get(str(fid), {}).get('sha256'))
                    defs[str(fid)] = {'file': str(fname), 'sha256': sha}
    return defs

def _verified_pool_in_dir(primary_font, table):
    if not isinstance(primary_font, (str, os.PathLike)) or not os.path.isfile(primary_font):
        return {}, _pool_definitions(table)
    font_dir = os.path.dirname(os.path.abspath(primary_font))
    defs = _pool_definitions(table)
    available = {}
    for fid, meta in defs.items():
        cand = os.path.join(font_dir, meta['file'])
        if not os.path.isfile(cand):
            continue
        actual_sha = GLYPHS.file_sha256(cand)
        expected_sha = meta.get('sha256')
        if expected_sha and actual_sha != expected_sha:
            continue
        try:
            font_at(cand, 32)
        except OSError:
            continue
        available[fid] = {'font_id': fid, 'font': cand, 'font_sha256': actual_sha}
    return available, defs

def _identify_font(font_path, available, defs):
    if not isinstance(font_path, (str, os.PathLike)) or not os.path.isfile(font_path):
        return Path(str(font_path)).stem, None
    abs_path = os.path.abspath(font_path)
    actual_sha = GLYPHS.file_sha256(abs_path)
    base_name = os.path.basename(abs_path)
    for fid, info in available.items():
        if os.path.abspath(info['font']) == abs_path or info['font_sha256'] == actual_sha:
            return fid, actual_sha
    for fid, meta in defs.items():
        if meta.get('sha256') == actual_sha or meta.get('file') == base_name:
            return fid, actual_sha
    return Path(abs_path).stem, actual_sha

def _table_routing_enabled(table):
    if not isinstance(table, dict) or 'font_routing' not in table:
        return False
    cfg = table.get('font_routing')
    if isinstance(cfg, bool):
        return cfg
    if isinstance(cfg, dict):
        return cfg.get('enabled', True) is not False
    return bool(cfg)

def select_cover_font(spec, primary_font, table=None, sha=None, recent_font_ids=()):
    """Select the primary cover font for `spec` from the verified font pool beside `primary_font`.

    Backward-compatible contract:
    - When `spec` does not request `font_path`/`font_id`/`font_routing` and `table` does NOT enable `font_routing`
      (e.g. legacy callers or offline tests passing `--font`), `primary_font` is kept 100% unchanged unless `primary_font`
      has `missing_glyphs` on `spec`'s text and a verified sibling CJK font in the same directory covers strictly more glyphs.
    - When `spec.get('font_path')` / `spec.get('font_id')` / `spec.get('font_routing')` is specified or `table` enables
      `font_routing` (and `spec` does not set `lock_font` or `font_routing: false`), routes by cover modality (`blocks` vs
      line, total substantive chars >= 16, soft/cute tone markers, `missing_glyphs` fallback, and `sha` rotation skipping
      `recent_font_ids`).
    Returns `{'font': path, 'font_id': id, 'font_sha256': sha256, 'selection': reason, 'mode': mode, ...}`."""
    table = TABLE if table is None else table
    primary_exists = isinstance(primary_font, (str, os.PathLike)) and os.path.isfile(primary_font)
    primary_keep = str(primary_font)
    all_text = ''.join(cover_texts(spec))
    mode_texts = _mode_texts(spec)
    char_count = _substantive_count(mode_texts)
    is_blocks = bool(spec.get('blocks'))
    block_count = len(spec.get('blocks') or [])

    routing_cfg = table.get('font_routing') if isinstance(table, dict) and isinstance(table.get('font_routing'), dict) else {}
    dense_threshold = int(routing_cfg.get('dense_char_threshold', DENSE_CHAR_THRESHOLD))
    soft_markers = tuple(routing_cfg.get('soft_markers') or DEFAULT_SOFT_MARKERS)
    joined_mode_text = ''.join(mode_texts)
    is_soft = (spec.get('tone') in ('soft', 'cute', 'yang')) or any(m in joined_mode_text for m in soft_markers)

    if is_blocks:
        mode = 'blocks_dense' if (block_count >= 3 or char_count >= dense_threshold) else 'blocks_short'
    else:
        mode = 'giant_soft' if is_soft else 'giant'

    if not primary_exists and not spec.get('font_path'):
        return {'font': primary_keep, 'font_id': Path(primary_keep).stem, 'font_sha256': None,
                'selection': 'standin_font', 'mode': mode, 'missing_in_primary': [], 'skipped': []}

    available, defs = _verified_pool_in_dir(primary_keep, table)
    primary_id, primary_sha = _identify_font(primary_keep, available, defs)

    def _fallback_for_missing(base_path, base_id, base_sha, reason_if_ok):
        miss = missing_glyphs(base_path, all_text) if (all_text and os.path.isfile(base_path)) else []
        if not miss or spec.get('lock_font'):
            return {'font': base_path, 'font_id': base_id, 'font_sha256': base_sha,
                    'selection': reason_if_ok, 'mode': mode, 'missing_in_primary': miss, 'skipped': []}
        best_alt = None
        best_alt_miss = miss
        for alt_id in ('rounded_heavy', 'sans_heavy', 'zhenyan', *available.keys()):
            info = available.get(alt_id)
            if not info or os.path.abspath(info['font']) == os.path.abspath(base_path):
                continue
            alt_miss = missing_glyphs(info['font'], all_text)
            if len(alt_miss) < len(best_alt_miss):
                best_alt = info
                best_alt_miss = alt_miss
                if not alt_miss:
                    break
        if best_alt is not None:
            return {'font': best_alt['font'], 'font_id': best_alt['font_id'], 'font_sha256': best_alt['font_sha256'],
                    'selection': 'missing_glyphs_fallback', 'mode': mode, 'missing_in_primary': miss,
                    'skipped': [{'font_id': base_id, 'reason': 'missing_glyphs:' + ''.join(miss)}]}
        return {'font': base_path, 'font_id': base_id, 'font_sha256': base_sha,
                'selection': reason_if_ok, 'mode': mode, 'missing_in_primary': miss, 'skipped': []}

    if spec.get('lock_font') or spec.get('font_routing') is False:
        return _fallback_for_missing(primary_keep, primary_id, primary_sha, 'locked_font')

    if spec.get('font_path'):
        explicit_path = os.path.abspath(str(spec['font_path']))
        if not os.path.isfile(explicit_path):
            raise SystemExit(f"spec font_path not found: {spec['font_path']}")
        exp_id, exp_sha = _identify_font(explicit_path, available, defs)
        return _fallback_for_missing(explicit_path, exp_id, exp_sha, 'spec_font_path')

    if spec.get('font_id'):
        want_id = str(spec['font_id'])
        if want_id in available:
            info = available[want_id]
            return _fallback_for_missing(info['font'], info['font_id'], info['font_sha256'], 'spec_font_id')
        return _fallback_for_missing(primary_keep, primary_id, primary_sha, 'spec_font_id_unavailable')

    routing_active = bool(spec.get('font_routing')) or _table_routing_enabled(table)
    if not routing_active:
        return _fallback_for_missing(primary_keep, primary_id, primary_sha, 'fixed_font')

    pool = dict(available)
    if primary_id in defs and primary_id not in pool and primary_exists:
        pool[primary_id] = {'font_id': primary_id, 'font': primary_keep, 'font_sha256': primary_sha}

    default_orders = {
        'giant_soft': ['rounded_heavy', 'zhenyan'],
        'giant': ['zhenyan', 'rounded_heavy'],
        'blocks_short': ['rounded_heavy', 'sans_heavy', 'zhenyan'],
        'blocks_dense': ['sans_heavy', 'rounded_heavy'],
    }
    configured_order = routing_cfg.get(mode) if isinstance(routing_cfg.get(mode), list) else None
    wanted_order = [str(x) for x in (configured_order or default_orders[mode])]
    candidates = [fid for fid in wanted_order if fid in pool]
    if not candidates:
        return _fallback_for_missing(primary_keep, primary_id, primary_sha, 'pool_absent')

    all_pool_ids = list(dict.fromkeys([*candidates, *pool.keys()]))
    miss_map = {fid: (missing_glyphs(pool[fid]['font'], all_text) if all_text else []) for fid in all_pool_ids}
    min_miss = min(len(miss_map[fid]) for fid in all_pool_ids)
    skipped = []
    glyph_ok = []
    for fid in candidates:
        if len(miss_map[fid]) > min_miss:
            skipped.append({'font_id': fid, 'reason': 'missing_glyphs:' + ''.join(miss_map[fid])})
        else:
            glyph_ok.append(fid)
    if not glyph_ok:
        glyph_ok = [fid for fid in all_pool_ids if len(miss_map[fid]) == min_miss]

    recent_set = {str(x) for x in (recent_font_ids or ()) if str(x)}
    if mode == 'giant_soft' and glyph_ok[0] == 'rounded_heavy':
        chosen_id = 'rounded_heavy'
        sel_reason = 'soft_tone'
    else:
        digest = sha if (isinstance(sha, str) and len(sha) >= 16) else (
            BLOCKS.content_sha256(spec) if is_blocks else hashlib.sha256(
                json.dumps({'texts': mode_texts, 'frame': spec.get('frame') or spec.get('bg')},
                           ensure_ascii=False, sort_keys=True).encode()).hexdigest())
        has_sc_prefix = any(re.match(r'^\s*[sＳ][cＣ]\s*[：:]', str(t), re.I) for t in mode_texts)
        pick_candidates = ([fid for fid in glyph_ok if fid != 'zhenyan'] or glyph_ok) if has_sc_prefix else glyph_ok
        base = int(digest[:16], 16) % len(pick_candidates)
        ordered = [pick_candidates[(base + k) % len(pick_candidates)] for k in range(len(pick_candidates))]
        chosen_id = None
        for fid in ordered:
            if fid in recent_set:
                skipped.append({'font_id': fid, 'reason': 'recent_font_used'})
                continue
            chosen_id = fid
            break
        if chosen_id is None:
            chosen_id = ordered[0]
            sel_reason = 'recent_font_repeat_forced'
        else:
            sel_reason = 'hash' if chosen_id == ordered[0] and not skipped else 'rotated'

    chosen = pool[chosen_id]
    miss_primary = miss_map.get(primary_id) if primary_id in miss_map else (
        missing_glyphs(primary_keep, all_text) if (all_text and primary_exists) else [])
    if len(miss_primary) > len(miss_map[chosen_id]) and chosen_id != primary_id and sel_reason in ('hash', 'rotated'):
        sel_reason = 'missing_glyphs_fallback'
    chosen_path = primary_keep if (primary_exists and os.path.abspath(chosen['font']) == os.path.abspath(primary_keep)) else chosen['font']
    return {
        'font': chosen_path,
        'font_id': chosen['font_id'],
        'font_sha256': chosen['font_sha256'],
        'selection': sel_reason,
        'mode': mode,
        'missing_in_primary': miss_primary,
        'skipped': skipped,
    }

def set_cover(spec):
    """Make the cover's whole text the context of every line drawn from now on: the zero-slash rule (spec "zero_slash" or env
    LIDOUSHA_COVER_ZERO_SLASH: always | never; default always: every lone 0, glyph_twins.lone_zeros) and which characters go to
    the second font (spec "glyph_fonts")."""
    rule = spec.get('zero_slash') or os.environ.get('LIDOUSHA_COVER_ZERO_SLASH') or GLYPHS.SLASH_DEFAULT
    COVER.update(rule=rule, slash=GLYPHS.wants_slash(cover_texts(spec), rule), forced=tuple(spec.get('glyph_fonts') or ()))

def slash_marks(text):
    """One flag per character of `text`: that 0 is drawn with a slash (the one definition, glyph_twins.zero_marks, under the cover's rule)."""
    return GLYPHS.zero_marks(text, COVER['rule'])

SECOND_POOL_ORDER = ('sans_heavy', 'rounded_heavy')

def latin_font(path):
    """The second font a word, lone 0 or doubted CJK character is drawn in: explicit LIDOUSHA_COVER_LATIN_FONT when set,
    else a SHA-256-verified sibling Heavy font from the cover font pool (`_verified_pool_in_dir`), falling back to LATIN_FONT."""
    if os.environ.get('LIDOUSHA_COVER_LATIN_FONT'):
        return os.environ['LIDOUSHA_COVER_LATIN_FONT']
    abs_primary = os.path.abspath(path)
    avail, _defs = _verified_pool_in_dir(path, TABLE)
    for fid in SECOND_POOL_ORDER:
        info = avail.get(fid)
        if info and os.path.abspath(info['font']) != abs_primary:
            return info['font']
    return os.path.join(os.path.dirname(abs_primary), LATIN_FONT)

def _second_bold(path, alt):
    if not alt:
        return LATIN_BOLD
    avail, _defs = _verified_pool_in_dir(path, TABLE)
    pool_paths = {os.path.abspath(info['font']) for info in avail.values()}
    return 0.0 if os.path.abspath(str(alt)) in pool_paths else LATIN_BOLD

def font_chain(path):
    """The fonts a word of Latin letters or digits may be drawn in, by preference: the cover font, then the second font (left out
    when it is the cover font itself; kept when missing, glyph_twins.report names it)."""
    second = latin_font(path)
    return [path] if os.path.abspath(second) == os.path.abspath(path) else [path, second]

EMOJI_FONT = 'NotoEmoji-wght.ttf'
EMOJI_SHA = 'de6c18832938afc99caf132b39d6a30a19bac7f2e812e28db2535b4608d27551'

def emoji_fallback(path, ch):
    """Only replace a missing pictograph, never a CJK character, digit or letter."""
    if not 0x1F000 <= ord(ch) <= 0x1FAFF:
        return None
    other = os.path.join(os.path.dirname(os.path.abspath(path)), EMOJI_FONT)
    if (os.path.isfile(other) and GLYPHS.file_sha256(other) == EMOJI_SHA
            and not GLYPHS.drawable(path, ch) and GLYPHS.drawable(other, ch)):
        return other
    return None

def match_piece(path, alt, text, size):
    if os.path.basename(alt) != EMOJI_FONT:
        return GLYPHS.match(path, alt, text, size, _second_bold(path, alt))
    # The emoji font has no 国. Match the actual picture to one CJK character.
    ch = text[0]
    box = font_at(path, size).getbbox('国', anchor='ls')
    probe = font_at(alt, size).getbbox(ch, anchor='ls')
    font = font_at(alt, max(1, round(size * (box[3]-box[1]) / (probe[3]-probe[1]))))
    return font, max(1, size // 60), box[3] - font.getbbox(ch, anchor='ls')[3]

_RUNS = {}

def runs(path, text):
    """text as (piece, font) runs: each word of Latin letters or digits in the font glyph_twins.choose gives it, the rest in the
    cover font (font None); the characters a reader doubted (spec "glyph_fonts") in the second font."""
    chain, slash, forced = tuple(font_chain(path)), slash_marks(text), COVER['forced']
    if (chain, text, slash, forced) not in _RUNS:
        pieces = []
        for part, alt in GLYPHS.split(text, list(chain), slash, forced):
            start = 0
            for i, ch in enumerate(part):
                if not alt and (other := emoji_fallback(path, ch)):
                    if i > start:
                        pieces.append((part[start:i], None))
                    pieces.append((ch, other))
                    start = i + 1
            if start < len(part):
                pieces.append((part[start:], alt))
        _RUNS[chain, text, slash, forced] = pieces
    return _RUNS[chain, text, slash, forced]

def second_font_used(path, texts):
    """Whether a word of the texts is drawn in a font other than the cover font."""
    return any(font == latin_font(path) for text in texts for _t, font in runs(path, text) if font)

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
        lf, bold, _dy = GLYPHS.match(path, second, '0', size, _second_bold(path, second))
        check, measure = GLYPHS.zero_check(lf, bold), GLYPHS.zero_measure(second, size, main=path, held=text)
    return {**check, 'ok': check['ok'] and measure['ok'], 'counter_ok': check['ok'], 'measure': measure,
            'why': '; '.join(w for w in (check['why'], measure['why']) if w)}

def zero_pieces(path, text, size):
    """(pieces, records) of one line drawn at `size`: the pieces (text, second font or None, the slash flag of each character, the second
    font as `match` sets it or None) the line is painted in, and the check of every lone 0 (`zero_result`, measured on the drawn glyph at
    this size)."""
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
        moved = {'first': first}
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
    out = [(t, alt, tuple(mk), match_piece(path, alt, t, size) if alt else None) for t, alt, mk in pieces]
    _SETTLED[key] = out, records
    return _SETTLED[key]

def zero_records(path, drawn):
    """The counter-check records of the lone 0s of the lines a render finally drew: `drawn` = [(text, size)]."""
    return [r for text, size in dict.fromkeys(drawn) if GLYPHS.lone_zeros(text) for r in zero_pieces(path, text, size)[1]]

_NOTDEF_BYTES = {}
_GLYPH_MISSING = {}

def missing_glyphs(path, text):
    chars = [c for c in dict.fromkeys(text) if not c.isspace()]
    if not chars:
        return []
    cacheable = isinstance(path, (str, os.PathLike)) and os.path.isfile(path)
    st = os.stat(path) if cacheable else None
    f_key = (os.path.abspath(path), st.st_size, st.st_mtime_ns) if st is not None else None
    f = None
    def m(c):
        nonlocal f
        if f is None:
            f = font_at(path, 64)
        im = Image.new('L', (80, 80), 0)
        ImageDraw.Draw(im).text((4, 0), c, font=f, fill=255)
        return im.tobytes()
    if f_key is not None:
        notdef = _NOTDEF_BYTES.get(f_key)
        if notdef is None:
            notdef = {m(''), m('\U0010fffd')}
            _NOTDEF_BYTES[f_key] = notdef
        out = []
        for c in chars:
            ck = (f_key, c)
            miss = _GLYPH_MISSING.get(ck)
            if miss is None:
                miss = m(c) in notdef
                if len(_GLYPH_MISSING) > 8192:
                    _GLYPH_MISSING.clear()
                _GLYPH_MISSING[ck] = miss
            if miss and not emoji_fallback(path, c):
                out.append(c)
        return out
    notdef = {m(''), m('\U0010fffd')}
    return [c for c in chars if m(c) in notdef]

def _outer_extra(recipe, size):
    if recipe['outer'] is None or not recipe['outer_extra_ratio']:
        return 0
    return max(recipe['outer_extra_min'], int(size * recipe['outer_extra_ratio']))

def _flood_runs(data, w, h, seed):
    pattern = re.compile(re.escape(bytes([seed])) + b'+')
    return [[(m.start() - y * w, m.end() - y * w) for m in pattern.finditer(data, y * w, (y + 1) * w)] for y in range(h)]

def _fast_floodfill(image, xy, value):
    """Exact 4-connected floodfill on mode 'L' (byte-for-byte identical to PIL ImageDraw.floodfill, ~50x faster)."""
    if image.mode != 'L':
        return ImageDraw.floodfill(image, xy, value)
    w, h = image.size
    data = bytearray(image.tobytes())
    seed = data[xy[1] * w + xy[0]]
    if seed == value:
        return None
    rows = _flood_runs(bytes(data), w, h, seed)
    starts = [[r[0] for r in row] for row in rows]
    x, y = xy
    first = bisect.bisect_right(starts[y], x) - 1
    seen, stack = {(y, first)}, [(y, first)]
    fill = bytes([value])
    while stack:
        y, i = stack.pop()
        s, e = rows[y][i]
        data[y * w + s:y * w + e] = fill * (e - s)
        for ny in (y - 1, y + 1):
            if not 0 <= ny < h:
                continue
            j = max(0, bisect.bisect_right(starts[ny], s) - 1)
            while j < len(rows[ny]) and rows[ny][j][0] < e:
                if rows[ny][j][1] > s and (ny, j) not in seen:
                    seen.add((ny, j))
                    stack.append((ny, j))
                j += 1
    image.paste(Image.frombytes('L', (w, h), bytes(data)))
    return None

# Every render has one budget for both the straight and tilted RGBA images.
# Count pixels, not entries: one trial of a long row can occupy tens of MiB.
class LayerCache(OrderedDict):
    def __init__(self, budget=64 * 1024**2):
        super().__init__()
        self.budget = budget
        self.used = 0

    def __setitem__(self, key, image):
        size = 4 * image.width * image.height
        if key in self:
            old = self.pop(key)
            self.used -= 4 * old.width * old.height
        if size > self.budget:
            return
        while self.used + size > self.budget:
            _, old = self.popitem(last=False)
            self.used -= 4 * old.width * old.height
        super().__setitem__(key, image)
        self.used += size

    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.move_to_end(key)
        return value


def line_layer(path, text, size, colorway, stroke='white'):
    cache = _LAYERS.get()
    if cache is not None:
        ckey = (path, tuple(font_chain(path)), tuple(sorted(COVER.items(), key=str)), text, size, colorway, stroke)
        if ckey in cache:
            return cache[ckey].copy()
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
        _fast_floodfill(ext, (0, 0), 128)
        return ext.point(lambda v: 0 if v == 128 else 255)     # fill enclosed holes of the stroke, not of the glyphs
    lay = Image.new('RGBA', (tw, th), (0, 0, 0, 0))
    if recipe['outer'] is not None:
        lay.paste(Image.new('RGBA', lay.size, tuple(recipe['outer']) + (255,)), (0, 0), ring(w1 + extra))
    if recipe['inner'] is not None:
        lay.paste(Image.new('RGBA', lay.size, tuple(recipe['inner']) + (255,)), (0, 0), ring(w1))
    top, bot = PAL[colorway]
    y0, y1 = org[1] + int(size * 0.15), org[1] + int(size * 1.25)
    span = max(1, y1 - y0)
    col = Image.new('RGBA', (1, th))
    col.putdata([tuple(int(top[i] + (bot[i] - top[i]) * min(1, max(0, (y - y0) / span))) for i in range(3)) + (255,)
                 for y in range(th)])
    lay.paste(col.resize((tw, th), Image.NEAREST), (0, 0), mask(0))
    if cache is not None:
        cache[ckey] = lay
        return lay.copy()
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
    """`img` with its alpha ramped from 0 at each side named in `sides` ({"L"|"R"|"T": px}) to full `px` in."""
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
    """out[i] = max(img[i - n//2 .. i + n//2]) along one axis, 0 beyond the edge (n odd, >= 3)."""
    w, h = img.size
    r = n // 2
    padded = Image.new('L', (w + 2 * r, h) if axis == 0 else (w, h + 2 * r), 0)
    padded.paste(img, (r, 0) if axis == 0 else (0, r))
    pw, ph = padded.size
    def ahead(im, d, extent):
        return im.crop((d, 0, d + extent, ph) if axis == 0 else (0, d, pw, d + extent))
    run, size = 1, w if axis == 0 else h
    while run * 2 <= n:
        padded = ImageChops.lighter(padded, ahead(padded, run, pw if axis == 0 else ph))
        run *= 2
    return ImageChops.lighter(ahead(padded, 0, size), ahead(padded, n - run, size))

def max_filter(mask, size):
    """`mask.filter(ImageFilter.MaxFilter(size))` for a mode L mask, as one 1-D maximum along x then one along y."""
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
    def put(layer, lx, ly):
        cx, cy = max(0, -lx), max(0, -ly)
        if cx < layer.width and cy < layer.height:
            can.alpha_composite(layer.crop((cx, cy, layer.width, layer.height)), (max(0, lx), max(0, ly)))
    put(sh.filter(ImageFilter.GaussianBlur(9)), x + 8, y + 12)
    put(img, x, y)

def subdued_frame(picture):
    return ImageEnhance.Brightness(picture).enhance(0.77).filter(ImageFilter.GaussianBlur(2))


PAN_BLUR = 18                  # how far the strip a panned picture fills past its source edge is blurred (cover_blocks.pan_spec)
PAN_FEATHER = 0.35             # the blur ramps in over this share of the filled strip from the seam, so no edge shows


def filled_source(im, x0, w):
    """The source widened by what a crop window past its left or right edge needs (spec "crop_fill": "mirror", cover_blocks
    pan_spec): the strip is the picture mirrored at its edge (continuous at the seam), blurred more the further it is from
    the seam.  (image, x0 in it)."""
    left, right = max(0, -x0), max(0, x0 + w - im.width)
    if not (left or right):
        return im, x0
    if left > im.width or right > im.width:
        raise SystemExit(f'crop x {x0} (width {w}) is further past the source edge than its own width')
    ext = Image.new('RGB', (im.width + left + right, im.height))
    ext.paste(im, (left, 0))
    ramp = Image.new('L', ext.size, 0)
    draw = ImageDraw.Draw(ramp)
    for width, at, seam in ((left, 0, left), (right, left + im.width, left + im.width)):
        if not width:
            continue
        strip = im.crop((0, 0, width, im.height) if at == 0 else (im.width - width, 0, im.width, im.height))
        ext.paste(strip.transpose(Image.FLIP_LEFT_RIGHT), (at, 0))
        feather = max(1, round(width * PAN_FEATHER))
        for x in range(at, at + width):
            draw.line((x, 0, x, im.height), fill=min(255, round(255 * abs(x - seam) / feather)))
    return Image.composite(ext.filter(ImageFilter.GaussianBlur(PAN_BLUR)), ext, ramp), x0 + left


def background(spec):
    with Image.open(spec['frame']) as source:
        im = source.convert('RGB')
    x0, y0, w = spec.get('crop') or [0, 0, im.width]
    h = round(w * H / W)
    src, crop = im, (x0, y0, w)
    if spec.get('crop_fill') == 'mirror':
        im, x0 = filled_source(im, x0, w)
    if x0 < 0 or y0 < 0 or x0 + w > im.width or y0 + h > im.height:
        raise SystemExit(f'crop {spec["crop"]} (height {h}) falls outside the {im.width}x{im.height} source')
    can = ImageEnhance.Color(im.crop((x0, y0, x0 + w, y0 + h)).resize((W, H), Image.LANCZOS)).enhance(spec.get('saturation', FRAME_SATURATION))
    masks = [*spec.get('blur', []), *[_to_cover(b, crop) for b in spec.get('blur_src', [])]]
    if masks:
        m = Image.new('L', (W, H), 0)
        for box in masks:
            ImageDraw.Draw(m).rectangle(tuple(box), fill=255)
        can = Image.composite(can.filter(ImageFilter.GaussianBlur(BLUR_RADIUS)), can, m.filter(ImageFilter.GaussianBlur(BLUR_FEATHER)))
    if spec.get('stickers') and spec.get('subdue_frame', True):
        can = subdued_frame(can)
    can = can.convert('RGBA')
    if spec.get('inset'):
        sx, sy, sw, sh = spec['inset']['src']
        dx, dy, dw = spec['inset']['dst']
        face = src.crop((sx, sy, sx + sw, sy + sh)).resize((dw, round(dw * sh / sw)), Image.LANCZOS).convert('RGBA')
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
    """One line painted at `size` and tilted.  Inside render_templated the layer is remembered for that render."""
    layers = _LAYERS.get()
    if layers is None:
        return line_layer(font, text, size, colorway, stroke).rotate(tilt, resample=Image.BICUBIC, expand=True)
    key = (font, text, size, colorway, stroke, tilt)
    if key in layers:
        return layers[key]
    image = line_layer(font, text, size, colorway, stroke).rotate(tilt, resample=Image.BICUBIC, expand=True)
    layers[key] = image
    return image

def _attempt(spec, lines, font, base_rgba, spec_bg, style):
    """Lay out and paint the cover with one style. Exits with SystemExit when that style does not fit."""
    tilt = spec['tilt'] if 'tilt' in spec else style['tilt']
    ratio = style['size_ratio']
    stroke = style['stroke']
    punch = [i for i, ln in enumerate(lines) if ln.get('punch')] or [len(lines) - 1]     # the rows of the punchline
    colors = [_line_color(ln, i if len(lines) <= 2 else (len(style['colors']) - 1 if i in punch else 0), style) for i, ln in enumerate(lines)]
    overridden = (['tilt'] if 'tilt' in spec else []) + [f'line{i}.{k}' for i, ln in enumerate(lines) for k in ('color', 'size') if k in ln and not (k == 'size' and ln.get('auto_size'))]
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
    def fit_box(i, size, width, height):
        # Search the existing 6px ladder using actual ink, including tilt, outline and mixed fonts.
        # Probe the smallest size first: a too-long row needs no larger trial images.
        last = max(0, (size - 60 + 5) // 6)
        def measure(j):
            px = size - 6 * j
            layer = paint(i, px)
            return px, layer, layer.getbbox()
        def fits(row):
            a, b, c, d = row[2]
            return c - a <= width and d - b <= height
        best = measure(last)
        if not fits(best):
            return best
        lo, hi = 0, last
        while lo < hi:
            mid = (lo + hi) // 2
            trial = measure(mid)
            if fits(trial):
                hi, best = mid, trial
            else:
                lo = mid + 1
        return best
    def plan(layout, bounds):
        x0, x1, y0, y1 = bounds
        if x1 - x0 < 300 or y1 - y0 < 150:
            return None
        n = len(lines)
        budget = y1 - y0
        def fit(i, size, max_h):
            inset = int(W * 0.03) if n == 2 and i == 0 else 0
            return fit_box(i, size, x1 - x0 - inset, max_h)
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
            idx = punch[0]
            if fitted[idx][0] < MIN_PUNCH:
                main = fit(idx, MIN_PUNCH, budget)
                room = (budget - (main[2][3] - main[2][1]) - 3 * n) / (n - 1)
                fitted = [main if i == idx else fit(i, ln.get('size') or SIZE[0], room) for i, ln in enumerate(lines)]
        if n == 2 and (not lines[0].get('size') or lines[0].get('auto_size')):  # the context line stays subordinate yet legible at 180px feed size
            want = max(108, int(fitted[1][0] * max(ratio, 0.68)))
            if fitted[0][0] > want:
                fitted[0] = fit(0, want, budget * share[0])
        if n > 2 and layout not in ('top', 'bottom'):
            big = min(fitted[i][0] for i in punch)
            small = min([fitted[i][0] for i in range(n) if i not in punch] + [max(80, int(big * ratio))])
            fitted = [fit(i, big if i in punch else small, budget * share[i]) for i in range(n)]
        if (layout in ('top', 'bottom') and n == 2 and punch == [1]
                and not any((ln.get('size') and not ln.get('auto_size')) or 'at' in ln for ln in lines)):
            cur_p = fitted[1][0]
            faces = [fc for fc in [spec.get('main_face') or spec.get('face'), *(spec.get('live_faces') or [])]
                     if isinstance(fc, (list, tuple)) and len(fc) == 4]
            emote_guard = spec.get('emote_box') if spec.get('fixed_corner') else spec.get('emote_subject')
            hard_boxes = [b for b in [emote_guard, *(spec.get('unverified_face_regions') or [])]
                          if isinstance(b, (list, tuple)) and len(b) == 4]
            keep_boxes = [b for b in [spec.get('face'), *(spec.get('keep') or [])] if isinstance(b, (list, tuple)) and len(b) == 4]
            s1 = SIZE[1]
            while s1 > cur_p:
                l1 = paint(1, s1)
                b1 = l1.getbbox()
                iw1, ih1 = b1[2] - b1[0], b1[3] - b1[1]
                rem_w = (x1 - x0) - iw1 - 36
                if ih1 <= int(budget * 0.88) and rem_w >= 240:
                    px0, px1 = x0, x1 - iw1
                    if layout == 'top':
                        y1_lim = min(
                            [y1, H - 38]
                            + [int(fc[1]) - FACE.MARGIN - 38 for fc in faces
                               if px1 - 16 < fc[2] + FACE.MARGIN and fc[0] - FACE.MARGIN < px1 + iw1 + 34]
                        )
                        p1_ok = y1_lim - ih1 >= y0
                    else:
                        y1_btm = min(y1, H - 38)
                        p1_ok = y1_btm - ih1 >= max(y0, 12)
                    if p1_ok:
                        s0_cap = min(SIZE[0], max(120, int(s1 * max(ratio, 0.68))))
                        f0 = fit_box(0, s0_cap, rem_w, int(budget * 0.78))
                        iw0, ih0 = f0[2][2] - f0[2][0], f0[2][3] - f0[2][1]
                        if f0[0] >= 120 and iw0 <= rem_w and ih0 <= int(budget * 0.78):
                            stagger_y = min(36, max(14, ih0 // 4))
                            if layout == 'top':
                                py0 = y0
                                py1 = min(y0 + stagger_y, y1_lim - ih1)
                                valid_y = py1 >= y0 and py0 + ih0 + 38 <= H
                            else:
                                py1 = y1_btm - ih1
                                y0_lim = max(
                                    [y0, 12]
                                    + [int(fc[3]) + FACE.MARGIN + 12 for fc in faces
                                       if px0 - 16 < fc[2] + FACE.MARGIN and fc[0] - FACE.MARGIN < px0 + iw0 + 34]
                                )
                                py0 = max(y0_lim, min(py1, y1_btm - ih0) - stagger_y)
                                valid_y = py1 >= y0 and py0 >= y0_lim and py0 + ih0 <= y1_btm
                            envs = [(px0 - 16, py0 - 12, px0 + iw0 + 34, py0 + ih0 + 38),
                                    (px1 - 16, py1 - 12, px1 + iw1 + 34, py1 + ih1 + 38)]
                            inks = [(px0, py0, px0 + iw0, py0 + ih0), (px1, py1, px1 + iw1, py1 + ih1)]
                            if (valid_y
                                    and all(e[0] >= SAFE_X0 and e[2] <= SAFE_X1 and e[1] >= 0 and e[3] <= H for e in envs)
                                    and not any(FACE.hits(e, FACE.pad(fc, FACE.MARGIN)) for e in envs for fc in faces)
                                    and not any(FACE.hits(e, hb) for e in envs for hb in hard_boxes)
                                    and not any(FACE.overlap_share(ib, kb) > FACE.BOX_SHARE for ib in inks for kb in keep_boxes)):
                                pos = [(px0, py0), (px1, py1)]
                                return {'layout': layout, 'zone': (x0, x1, y0, y1), 'fitted': [f0, (s1, l1, b1)],
                                        'positions': pos, 'punch': s1}
                s1 -= 6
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
            out.append(fit_box(i, size, x1_ - x0_, y1_ - y0_))
        if (not lines[0].get('size') or lines[0].get('auto_size')) and out[0][0] > max(108, int(out[1][0] * max(ratio, 0.68))):
            ln = lines[0]
            size = max(108, int(out[1][0] * max(ratio, 0.68)))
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
        if i not in punch and len(lines) > 2 and size < 80:
            raise SystemExit(f'「{ln["text"]}」在 {len(lines)} 行版式下只有 {size}px（非笑点行下限 80px）：改用 1–2 行或 blocks 多块排版')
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
        record.append(dict(text=ln['text'], size=size, x=x, y=y, w=iw, h=ih, color=colors[i], layout=layout, tilt=tilt, stroke=stroke,
                           font=font, **({'at': ln['at']} if 'at' in ln else {})))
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
    if len(record) == 2 and record[0]['y'] + record[0]['h'] <= fy0 and record[1]['y'] >= fy1:
        if record[1]['y'] - record[0]['y'] - record[0]['h'] > int(record[0]['size'] * 0.02):
            return {'text': 'diagonal', 'rows': 'lines'}
    gaps = {'top': fy0 - y1, 'bottom': y0 - fy1, 'left': fx0 - x1, 'right': x0 - fx1}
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
    token = _LAYERS.set({}) if _LAYERS.get() is None else None
    try:
        res, selection = select_style(table, sha, lambda style: _attempt(spec, lines, font, base, spec_bg, style), recent_style_ids)
    finally:
        if token is not None:
            _LAYERS.reset(token)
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
    """Size and place the sticker whose face is `face_src` (in its picture, after its crop) as the template frames her."""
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
    """The spec laid out as `template`: its text layout and rows, and window/sticker placement."""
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

def render_templated(spec, font, recent_style_ids=(), content_sha256=None, template_history=(), session_history=(), recent_font_ids=()):
    """_render_templated, with multi-font selection (`select_cover_font`), `font` / `font_id` / `font_sha256` recorded in
    both `record` and `selection`, and `selection['glyph']` reporting Latin/digit font resolution and lone-0 checks."""
    if 'stack' in spec:
        BLOCKS.check_stack(spec.get('blocks'))
        spec = {**spec, 'lines': [], 'column_rows': []}
    set_cover(spec)
    sha = content_sha256 or (BLOCKS.content_sha256(spec) if spec.get('blocks') else (default_content_sha256(spec) if ROTATION else None))
    recent_fonts = tuple(recent_font_ids or spec.get('recent_font_ids') or ())
    font_meta = select_cover_font(spec, font, TABLE, sha, recent_fonts)
    chosen_font = font_meta['font']
    token = _LAYERS.set(LayerCache())
    try:
        cover, record, selection, final = _render_templated(spec, chosen_font, recent_style_ids, content_sha256, template_history, session_history)
    finally:
        _LAYERS.reset(token)
    for r in record:
        r['font'] = chosen_font
        r['font_id'] = font_meta['font_id']
        r['font_sha256'] = font_meta['font_sha256']
    selection['font'] = chosen_font
    selection['font_id'] = font_meta['font_id']
    selection['font_sha256'] = font_meta['font_sha256']
    selection['font_routing'] = font_meta
    if glyph := glyph_report(chosen_font, [ln['text'] for ln in final['lines']]):
        selection['glyph'] = glyph
        drawn = [(row, r['size']) for r in record for row in (r.get('rows') or [r['text']])]
        if zeros := zero_records(chosen_font, drawn):
            glyph['zeros'] = zeros
            if bad := [z for z in zeros if z['status'] == GLYPHS.STATUS_AMBIGUOUS]:
                glyph['status'] = GLYPHS.STATUS_AMBIGUOUS
                glyph['reason'] = '；'.join(['封面字里单独的「0」画不清：' + z['reason'] for z in bad] + ([glyph['reason']] if glyph.get('reason') else []))
        if glyph['status'] != 'OK':
            print(f'WARN {glyph["status"]}: {glyph["reason"]}', file=sys.stderr)
    # Placement records need not repeat the text. Inspect the final display rows.
    texts = ([line for block in final['blocks'] for line in block['rows']] if final.get('blocks')
             else [ln['text'] for ln in final['lines']])
    for line in texts:
        for _, alt in runs(chosen_font, line):
            if alt and os.path.basename(alt) == EMOJI_FONT:
                selection['emoji_font_sha256'] = GLYPHS.file_sha256(alt)
    sec_font = latin_font(chosen_font)
    if os.path.isfile(sec_font) and (
        second_font_used(chosen_font, texts)
        or any(z.get('font') == 'second' for z in selection.get('glyph', {}).get('zeros', []))
    ):
        selection['latin_font'] = sec_font
        selection['latin_font_sha256'] = GLYPHS.file_sha256(sec_font)
    return cover, record, selection, final

def _render_templated(spec, font, recent_style_ids=(), content_sha256=None, template_history=(), session_history=()):
    """Return (cover RGB, record, selection, the spec as laid out)."""
    if spec.get('blocks'):      # blocks of text on the picture: cover_blocks.py lays them out (no template table, no strip)
        draw = BLOCKS.render_stack if 'stack' in spec else BLOCKS.render
        return draw(types.SimpleNamespace(**globals()), spec, font, recent_style_ids, content_sha256)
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

def render(spec, font, recent_style_ids=(), content_sha256=None, template_history=(), session_history=(), recent_font_ids=()):
    """Return (cover RGB, record, selection); see render_templated."""
    return render_templated(spec, font, recent_style_ids, content_sha256, template_history, session_history, recent_font_ids)[:3]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('spec')
    ap.add_argument('--font', default=os.environ.get('LIDOUSHA_COVER_FONT'))
    ap.add_argument('--styles', default=None, help='path to lidousha/cover_style_rotation.json (or env LIDOUSHA_COVER_STYLES)')
    ap.add_argument('--out-dir', default='.')
    ap.add_argument('--grid', action='store_true', help='only write <id>.grid.png to read the face box')
    ap.add_argument('--recent', default='', help='comma-separated style_ids of recent covers, oldest first')
    ap.add_argument('--recent-fonts', default='', help='comma-separated font_ids of recent covers, oldest first')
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
    def ids(text):
        return [s for s in text.split(',') if s.strip()]
    recent = ids(a.recent)
    cover, rec, selection, laid = render_templated(spec, a.font, recent_style_ids=recent, template_history=ids(a.recent_templates),
                                                   session_history=ids(a.session_templates), recent_font_ids=ids(a.recent_fonts))
    used_font = selection['font']
    used_font_id = selection['font_id']
    used_font_sha = selection['font_sha256']
    base = os.path.join(a.out_dir, spec.get('id', 'cover'))
    cover.save(base + '.png')
    phone = cover.resize((180, 101), Image.LANCZOS)
    phone.save(base + '.phone.png')
    phone.resize((540, 303), Image.NEAREST).save(base + '.phone-x3.png')
    layout_selection = selection.pop('cover_layout')
    selection.pop('actual_layout')
    latin = ({'latin_font': selection.pop('latin_font'), 'latin_font_sha256': selection.pop('latin_font_sha256')}
             if 'latin_font' in selection else {})
    record = dict(spec=laid, font=used_font, font_id=used_font_id, font_sha256=used_font_sha, **latin, lines=rec, size=[W, H],
                  cover_style=selection, cover_layout=layout_selection)
    Path(base + '.render.json').write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')
    print(base + '.png')
    print(base + '.phone-x3.png')

if __name__ == '__main__':
    main()
