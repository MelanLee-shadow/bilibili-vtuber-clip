"""Which characters a font draws so that a reader cannot tell them apart (title-cover skill; 70-cover of vtuber-slice).

REQUIREMENTS section 3 (a cover text misread or unreadable is a big miss) and section 12 hard line 4 (the text is readable):
two different characters of a cover text that a reader has to tell apart (Latin letters, digits and the full-width forms of
them) must not come out looking the same.  This is the one place that says what "looking the same" means, measured from the
font file itself, not listed by hand; render_cover.py asks it where it chooses the font a word is drawn in.

The measure.  Two characters of the class are drawn alike when their glyphs, baseline shared and ink centred, differ only by
parts thinner than TOLERANCE of the em: the symmetric difference of the two bitmaps holds no square of that side.  A narrower
or wider cut of one design (WIDTH_RATIO at most) counts as the same design: the glyphs are also compared stretched to one
width.  Thin differences are what a type designer keeps apart with a slit a little wider, a bar a little shorter or a foot a
little longer; at the size of a cover and its phone preview they do not tell the letters apart.  A different height, a
missing stem or a bar as thick as the strokes does.  (A letter and its capital, a full-width form and its half-width one,
are one letter: not a pair to tell apart.)

The measure is geometric: a font whose glyphs are heavy blocks draws more pairs alike than one with open forms, and the
result depends on the font file only, so it is cached per file content.  It is made on the glyph AS THE RENDERER DRAWS IT (the
W2 cover: an O and a 0 measured apart in the bare second font were drawn as one rounded square, because the renderer
scales that font to the cover font's height and thickens it): a font that is not the cover font is measured scaled to it and
thickened exactly as render_cover.line_layer draws it (`match`, LATIN_BOLD, THRESHOLD are shared), and a lone 0 is measured with the slash the renderer draws on it (`slash_segment`, its width following the 0's counter: `zero_check` tests at
thumbnail size that the slash neither fills the counter nor goes unseen).  No pair is settled by a rule: a slashed 0 is measured
as drawn, with its slash and at the size it is drawn at (`zero_measure`), against every character of the class, the letter O first of all, and
it is accepted in a font only when the measure finds no twin (the 676820 lone 0 that read as an 8 at thumbnail size: a device
added to tell two characters apart must not make the character read as a third one); a 0 inside a number is not slashed and is measured like any
glyph.  `twins(font, c)` is the set of characters c is drawn like; `choose(word, fonts)` is the font a word is drawn in (the cover font whenever it has
every glyph of the word, a later font only for a word it lacks a glyph of);
`report(fonts, texts)` the record of that choice for the render record, with COVER_GLYPH_AMBIGUOUS when two characters of the text
look the same in the font they are drawn in.
"""
import hashlib
import os
import re
import unicodedata

from PIL import Image, ImageChops, ImageDraw, ImageFont

EM = 192                    # the size the glyphs are drawn at to be compared
TOLERANCE = 0.06            # of the em: differences no thicker than this (no square of this side) do not tell two glyphs apart; calibrated by MISREADS below, not by feel
SIDE = int(TOLERANCE * EM)  # in pixels at EM: the widest square a difference may hold
WIDTH_RATIO = 1.25          # glyphs whose ink widths differ more than this are different designs, not a cut of one
LATIN_BOLD = 0.03           # faux-bold stroke of a word drawn in a font other than the cover font, of the text size
THRESHOLD = 110             # the ink of a drawn glyph in the painted mask: coverage above this (render_cover.line_layer)
MEASURE_THRESHOLD = 127     # the ink of a measured glyph: the cut the TOLERANCE was calibrated at (110 would shift pairs on the edge, see gap())
SLASH_COUNTER_RATIO = 0.30  # the slash of a slashed zero is this thick, of the width of the 0's counter (the open space inside its ring) as drawn ...
SLASH_RATIOS = (0.30, 0.38, 0.46, 0.55)   # ... or the first of these that passes the counter check below (a narrow counter needs a relatively thicker slash to be seen)
SLASH_FALLBACK_RATIO = 0.08 # ... or of the digit's ink height when the drawn 0 has no counter at all (the check then fails it)
SLASH_INSET = (0.26, 0.10)  # its ends lie this far inside the digit's ink box (of its width, of its height); negative: past the box
SLASH_RULES = ("always", "never")   # whether a lone 0 is drawn with a slash: always (the rule; `lone_zeros` says which 0s), or never (an experiment)
SLASH_DEFAULT = "always"
COVER_W, THUMB_W = 1920, 320        # the cover and the thumbnail a reader sees it at (the check below measures at both)
THUMB_SCALE = THUMB_W / COVER_W
COUNTER_KEEP = 0.5                  # a slash may take at most this share of the counter: the open area left is at least this much of the area without it
SLASH_VISIBLE_PX = 6                # and at thumbnail size it must take at least this many pixels of it ...
SLASH_VISIBLE_SHARE = 0.2           # ... and at least this share of it, or it is not seen
FRAME = 3 * EM              # the canvas a glyph is drawn on (baseline at 2 EM, the origin at 1 EM)
STATUS_AMBIGUOUS = "COVER_GLYPH_AMBIGUOUS"
SCHEMA = "cover-glyph-twins.v1"

_DIGITS = [chr(c) for c in range(0x30, 0x3A)]
_UPPER = [chr(c) for c in range(0x41, 0x5B)]
_LOWER = [chr(c) for c in range(0x61, 0x7B)]
_WIDE = [chr(c) for c in (*range(0xFF10, 0xFF1A), *range(0xFF21, 0xFF3B), *range(0xFF41, 0xFF5B))]
CLASS = tuple(_DIGITS + _UPPER + _LOWER + _WIDE)
WORD = re.compile("[" + re.escape("".join(CLASS)) + "]+")      # a run of the class: the unit a font is chosen for
# Characters outside the class that a slashed 0 is also measured against (`zero_measure`): a Chinese reader takes a narrow rectangle with a bar
# across the middle for 日 first (Fable,, on the 676820 witness: 「看成日键」), so 日 is a character the 0 must not be drawn like.  They
# are measured as the cover font draws them (the text around the 0 is in it), never chosen a font for, so they are not in CLASS and WORD.
CJK_LOOKALIKES = ("日",)


def same_letter(a, b):
    """Case and width are not a pair to tell apart: A and a, A and the full-width A, are one letter."""
    return unicodedata.normalize("NFKC", a).casefold() == unicodedata.normalize("NFKC", b).casefold()


ZERO = ("0", "０")
LETTER_O = ("O", "o", "Ｏ", "ｏ")
_FILE_SHA = {}
_FONTS = {}
_BOXES = {}
















MISREADS = (
    {"shown": "狗", "read_as": "拘", "font": "cover", "gap": 11, "clip": "426670", "at": "2026-12-07", "size": 250,
     "what": "the thumbnail judge read 狗 as 拘 three times of three (the 犭 radical drawn like 扌)"},
    {"shown": "O", "read_as": "0", "font": "cover", "gap": 6, "clip": "676820", "at": "2026-12-07", "size": 172,
     "what": "an O and a 0 came out as one rounded square on the cover (the unslashed 0; the slash is measured as drawn, see the next row)"},
    {"shown": "0", "read_as": "8", "font": "cover", "gap": 7, "slash": True, "clip": "676820", "at": "2026-12-07", "size": 140,
     "also_read_as": "日",
     "what": "the witness was read as 8 or 日: the admin read the slashed lone 0 at 320x180 as 8 (「看成8键」), Fable as 日 (「看成日键」); the thin slash in the narrow counter shows as a waist"},
)






DIGITS = "0123456789０１２３４５６７８９"
JOINERS = ".．:："        # a decimal point or a colon between two digits keeps them in one number


def in_number(text, i):
    """Whether the character at `i` of `text` belongs to a number of two or more digits: a digit stands next to it, or a decimal point or
    colon stands next to it with a digit beyond."""
    def at(j):
        return text[j] if 0 <= j < len(text) else ""
    for step in (-1, 1):
        near = at(i + step)
        if near and near in DIGITS:
            return True
        if near and near in JOINERS and at(i + 2 * step) and at(i + 2 * step) in DIGITS:
            return True
    return False


def lone_zeros(text):
    """The indices of the 0s of `text` that stand alone (no digit beside them, a decimal point or colon between digits counting as beside):
    the 0s that are drawn with a slash."""
    return tuple(i for i, c in enumerate(text) if c in ZERO and not in_number(text, i))


def zero_marks(text, rule=SLASH_DEFAULT):
    """One flag per character of `text`: True when that character is a 0 drawn with a slash (rule "always": every lone 0; "never": none)."""
    if rule not in SLASH_RULES:
        raise ValueError(f"zero_slash rule {rule!r} is not one of {SLASH_RULES}")
    lone = set(lone_zeros(text)) if rule == "always" else set()
    return tuple(i in lone for i in range(len(text)))


def wants_slash(texts, rule=SLASH_DEFAULT):
    """Whether any 0 of the cover's `texts` is drawn with a slash (a lone one under rule "always").  The whole-cover answer; the 0 itself is
    asked of `zero_marks`."""
    return any(any(zero_marks(t, rule)) for t in texts)


def file_sha256(path):
    """The content hash of a font file, read again only when the file's size or time changed."""
    stat = os.stat(path)
    key = (os.path.abspath(path), stat.st_size, stat.st_mtime_ns)
    if key not in _FILE_SHA:
        with open(path, "rb") as handle:
            _FILE_SHA[key] = hashlib.sha256(handle.read()).hexdigest()
    return _FILE_SHA[key]


def reference(piece):
    """The character whose height a second font is scaled to for `piece`: 国 for a word with Chinese, H for one with a capital or a digit,
    x for lowercase."""
    return "国" if any(ord(c) >= 0x2E80 for c in piece) else "H" if any(c.isupper() or c.isdigit() for c in piece) else "x"


def match(main, other, piece, size, bold):
    """(font object, faux-bold px, baseline shift) that draws `piece` in the font `other` at the height of the cover font `main` at
    `size`, on its baseline: the height of x for a word of lowercase, of H for one with capitals or digits, of 国 for one with
    Chinese (a capital takes the cover font's capital height); `bold` of the size is added as a stroke to come near the cover
    font's weight."""
    ref = reference(piece)
    x = ImageFont.truetype(main, size).getbbox(ref, anchor="ls")
    probe = ImageFont.truetype(other, size).getbbox(ref, anchor="ls")
    font = ImageFont.truetype(other, max(1, round(size * (x[3] - x[1]) / (probe[3] - probe[1]))))
    return font, max(1, round(size * bold)), x[3] - font.getbbox(ref, anchor="ls")[3]


def ink_box(font, ch, anchor, bold=0):
    """(left, top, right, bottom) of the ink of `ch` drawn in `font` at `anchor` with a `bold` stroke, relative to the anchor point."""
    key = (font.path, font.size, ch, anchor, bold)
    if key not in _BOXES:
        side = 4 * font.size
        im = Image.new("L", (side, side), 0)
        ImageDraw.Draw(im).text((2 * font.size, 2 * font.size), ch, font=font, fill=255, anchor=anchor, stroke_width=bold, stroke_fill=255)
        box = im.point(lambda v: 255 if v > THRESHOLD else 0).getbbox() or (0, 0, 0, 0)
        _BOXES[key] = (box[0] - 2 * font.size, box[1] - 2 * font.size, box[2] - 2 * font.size, box[3] - 2 * font.size)
    return _BOXES[key]


def holes(mask):
    """(pixels, width) of the enclosed background of a 0/255 ink mask: what lies inside the ink and cannot be reached from outside it (the
    counter of a 0)."""
    pad = Image.new("L", (mask.width + 2, mask.height + 2), 0)
    pad.paste(mask, (1, 1))
    ImageDraw.floodfill(pad, (0, 0), 128)
    inside = pad.point(lambda v: 255 if v == 0 else 0)
    box = inside.getbbox()
    return (inside.histogram()[255], box[2] - box[0]) if box else (0, 0)


_WIDTHS = {}


def counter_width(font, ch, anchor, bold=0):
    """The width of the counter of the 0 `ch` drawn in `font` (with a faux-bold stroke of `bold`), measured on the glyph as drawn, not on the
    font's metrics; 0 when it has none."""
    key = (font.path, font.size, ch, anchor, bold)
    if key not in _WIDTHS:
        side = 4 * font.size
        im = Image.new("L", (side, side), 0)
        ImageDraw.Draw(im).text((2 * font.size, 2 * font.size), ch, font=font, fill=255, anchor=anchor, stroke_width=bold, stroke_fill=255)
        ink = im.point(lambda v: 255 if v > THRESHOLD else 0)
        box = ink.getbbox()
        _, wide = holes(ink.crop(box)) if box else (0, 0)
        _WIDTHS[key] = (wide, box[3] - box[1] if box else 0)
    return _WIDTHS[key][0]


def slash_width(font, ch, anchor, bold=0, ratio=None):
    """The thickness of the slash of the 0 `ch` drawn in `font`: it follows the width of the counter (`counter_width`), `ratio` of it; by default
    the ratio the counter check chose for this font at this size (`zero_check`), SLASH_COUNTER_RATIO for any other character."""
    wide = counter_width(font, ch, anchor, bold)
    if ratio is None:
        ratio = zero_check(font, bold)["ratio"] if ch == "0" else SLASH_COUNTER_RATIO
    return max(2, round(ratio * wide if wide else SLASH_FALLBACK_RATIO * _WIDTHS[(font.path, font.size, ch, anchor, bold)][1]))


def slash_segment(box, width):
    """(x0, y0, x1, y1, width) of the slash of a 0 whose ink box is `box`: a stroke from the lower left to the upper right of the digit, `width`
    thick (`slash_width`: it follows the counter), ending inside the ring (the renderer and the measure draw the same one)."""
    left, top, right, bottom = box
    wide, high = right - left, bottom - top
    ix, iy = SLASH_INSET
    return left + ix * wide, bottom - iy * high, right - ix * wide, top + iy * high, width


def _flags(text, slash):
    return tuple(slash) if isinstance(slash, (tuple, list)) else (bool(slash),) * len(text)


def paint(draw, xy, text, font, *, anchor, bold=0, stroke_width=0, slash=False, fill=255, ratio=None):
    """THE place a cover word is drawn (render_cover.line_layer paints through it, glyph_twins measures what it paints): `text` at
    `xy` in `font` with a stroke of `stroke_width` + `bold` (the faux bold of a second font); `slash`: one flag per character (or one for
    all) saying which 0 carries its slash (`ratio`: the slash's share of the counter's width, to try one; by default `slash_width`'s own).
    Returns the advance in pixels."""
    stroke = stroke_width + bold
    flags = _flags(text, slash)
    if not any(f and c in ZERO for c, f in zip(text, flags)):
        draw.text(xy, text, font=font, fill=fill, anchor=anchor, stroke_width=stroke, stroke_fill=fill)
        return font.getlength(text)
    x = xy[0]
    for ch, flag in zip(text, flags):
        draw.text((x, xy[1]), ch, font=font, fill=fill, anchor=anchor, stroke_width=stroke, stroke_fill=fill)
        if flag and ch in ZERO:
            left, top, right, bottom = ink_box(font, ch, anchor, bold)
            x0, y0, x1, y1, width = slash_segment((x + left, xy[1] + top, x + right, xy[1] + bottom), slash_width(font, ch, anchor, bold, ratio))
            thick = width + 2 * stroke_width
            draw.line([(x0, y0), (x1, y1)], fill=fill, width=thick)
            for cx, cy in ((x0, y0), (x1, y1)):
                draw.ellipse((cx - thick / 2, cy - thick / 2, cx + thick / 2, cy + thick / 2), fill=fill)
        x += font.getlength(ch)
    return x - xy[0]


def advance(text, font, slash=False):
    """The width `paint` takes for `text` (character by character when a 0 is slashed, as it is painted)."""
    flags = _flags(text, slash)
    return sum(font.getlength(c) for c in text) if any(f and c in ZERO for c, f in zip(text, flags)) else font.getlength(text)


_CHECKS = {}


def _counter_check(font, bold, ratio):
    """The numbers of the counter check of a 0 drawn in `font` with a slash `ratio` of its counter wide (see `zero_check`)."""
    side = 4 * font.size
    masks = []
    for flag in (False, True):
        im = Image.new("L", (side, side), 0)
        paint(ImageDraw.Draw(im), (2 * font.size, 2 * font.size), "0", font, anchor="ls", bold=bold, slash=(flag,), ratio=ratio)
        masks.append(im.point(lambda v: 255 if v > THRESHOLD else 0))
    box = masks[0].getbbox() or (0, 0, 1, 1)
    step = round(1 / THUMB_SCALE)
    crop = ((box[0] // step - 1) * step, (box[1] // step - 1) * step, (box[2] // step + 2) * step, (box[3] // step + 2) * step)
    full = [holes(m.crop(crop))[0] for m in masks]
    small = [m.crop(crop).resize(((crop[2] - crop[0]) // step, (crop[3] - crop[1]) // step), Image.BOX).point(lambda v: 255 if v > 127 else 0)
             for m in masks]
    thumb = [holes(m)[0] for m in small]
    taken = thumb[0] - thumb[1]
    why = []
    if not full[0] or not thumb[0]:
        why.append("the 0 has no open counter at this size")
    else:
        if full[1] < COUNTER_KEEP * full[0]:
            why.append(f"the slash fills the counter at full size ({full[1] / full[0]:.2f} of it left)")
        if thumb[1] < COUNTER_KEEP * thumb[0]:
            why.append(f"the slash fills the counter at thumbnail size ({thumb[1] / thumb[0]:.2f} of it left)")
        if taken < max(SLASH_VISIBLE_PX, SLASH_VISIBLE_SHARE * thumb[0]):
            why.append(f"the slash cannot be seen at thumbnail size ({taken} px of a {thumb[0]} px counter)")
    return {"ok": not why, "ratio": ratio, "counter_px": full[0], "counter_slashed_px": full[1], "thumb_counter_px": thumb[0],
            "thumb_counter_slashed_px": thumb[1], "thumb_slash_px": taken, "why": "; ".join(why)}


def zero_check(font, bold=0):
    """The counter check of a lone 0 drawn in `font` (with a faux-bold stroke of `bold`), on the glyph as drawn, at the size the cover draws it
    and downscaled to the thumbnail a reader sees (THUMB_W of COVER_W).  The slash must not fill the counter: the open area left inside it is
    at least COUNTER_KEEP of the area without the slash, at both scales, and at thumbnail size the slash takes at least SLASH_VISIBLE_PX and
    SLASH_VISIBLE_SHARE of it (a slash that cannot be seen tells nothing).  The slash follows the counter's width: the first of SLASH_RATIOS that passes is the one
    drawn (none: the first, "ok" False).  {"ok", "ratio", "slash_width", "counter_px", "counter_slashed_px", "thumb_counter_px",
    "thumb_counter_slashed_px", "thumb_slash_px", "why"}: the areas in pixels, without and with the slash."""
    key = (font.path, font.size, bold)
    if key not in _CHECKS:
        tried = [_counter_check(font, bold, r) for r in SLASH_RATIOS]
        best = next((t for t in tried if t["ok"]), tried[0])
        _CHECKS[key] = {**best, "slash_width": slash_width(font, "0", "ls", bold, best["ratio"])}
    return dict(_CHECKS[key])


class _Font:
    """One font file's glyph bitmaps, as the renderer draws them, and the pairs measured so far.  Kept per content hash, the cover
    font it is drawn beside (a second font is scaled and thickened to it) and whether 0 is slashed: the same bytes, the same answer."""

    def __init__(self, path, main=None, slash=False, ref="H", em=EM):
        self.path, self.main, self.slash = path, None if main is None or os.path.abspath(main) == os.path.abspath(path) else main, slash
        self.em, self.side, self.frame = em, int(TOLERANCE * em), 3 * em       # the size the glyphs are drawn at to be compared, and what it makes of the tolerance
        self.font = ImageFont.truetype(path, em)
        self.scaled = match(self.main, path, ref, em, LATIN_BOLD) if self.main is not None else None
        self.notdef = {self._ink("")[1], self._ink("\U0010fffd")[1]}
        self.glyphs, self.alike, self.twin_of = {}, {}, {}

    def _ink(self, ch):
        im = Image.new("L", (self.frame, self.frame), 0)
        draw = ImageDraw.Draw(im)
        if self.main is None:
            paint(draw, (self.em, 2 * self.em), ch, self.font, anchor="ls", slash=self.slash)
        else:
            font, bold, dy = self.scaled
            paint(draw, (self.em + bold, 2 * self.em + dy), ch, font, anchor="ls", bold=bold, slash=self.slash)
        return im.point(lambda v: 255 if v > MEASURE_THRESHOLD else 0), im.tobytes()

    def glyph(self, ch):
        """(ink mask cropped to its box, left, top relative to the baseline) or None when the font has no glyph for ch."""
        if ch not in self.glyphs:
            im, raw = self._ink(ch)
            box = im.getbbox()
            self.glyphs[ch] = None if raw in self.notdef or box is None else (im.crop(box), box[0], box[1] - 2 * self.em)
        return self.glyphs[ch]

    def twins(self, ch):
        if ch not in self.twin_of:
            self.twin_of[ch] = () if self.glyph(ch) is None else tuple(
                c for c in CLASS if c != ch and not same_letter(c, ch) and self.same(ch, c))
        return self.twin_of[ch]

    def same(self, a, b):
        ga, gb = self.glyph(a), self.glyph(b)
        if ga is None or gb is None:
            return False
        key = (a, b) if a < b else (b, a)
        if key not in self.alike:
            self.alike[key] = _alike(ga, gb, self.side)
        return self.alike[key]


def _font(path, main=None, slash=False, ref="H", em=EM):
    sha = file_sha256(path)
    other = None if main is None or os.path.abspath(main) == os.path.abspath(path) else file_sha256(main)
    key = (sha, other, slash, ref if other else None, em)
    if key not in _FONTS:
        _FONTS[key] = _Font(path, main, slash, ref, em)
    return _FONTS[key]


def _framed(ga, gb, stretch=False):
    """The two glyph masks on one canvas each: the baseline shared, the ink boxes centred on one another, or (stretch) the narrower
    stretched to the width of the wider."""
    (ia, _, ta), (ib, _, tb) = ga, gb
    width = max(ia.width, ib.width)
    top = min(ta, tb)
    height = max(ta + ia.height, tb + ib.height) - top
    out = []
    for im, t in ((ia, ta), (ib, tb)):
        if stretch and im.width != width:
            im = im.resize((width, im.height), Image.BILINEAR).point(lambda v: 255 if v > 127 else 0)
        canvas = Image.new("L", (width, height), 0)
        canvas.paste(im, ((width - im.width) // 2, t - top))
        out.append(canvas)
    return out


def widest_square(mask):
    """The side of the largest square of ink in a 0/255 mask (the dynamic programme over its rows)."""
    box = mask.getbbox()
    if box is None:
        return 0
    mask = mask.crop(box)
    width, height = mask.size
    data = mask.tobytes()
    best, prev = 0, [0] * (width + 1)
    for y in range(height):
        row = data[y * width:(y + 1) * width]
        cur = [0] * (width + 1)
        for x in range(width):
            if row[x]:
                side = 1 + min(prev[x], prev[x + 1], cur[x])
                cur[x + 1] = side
                if side > best:
                    best = side
        prev = cur
    return best


def _thin(ga, gb, stretch, side=SIDE):
    a, b = _framed(ga, gb, stretch)
    diff = ImageChops.difference(a, b)
    return diff.histogram()[255] < (side + 1) ** 2 or widest_square(diff) <= side


def _alike(ga, gb, side=SIDE):
    """True when the two glyph masks differ only by parts no thicker than `side` (SIDE at EM; module docstring)."""
    if _thin(ga, gb, False, side):
        return True
    wa, wb = ga[0].width, gb[0].width
    return max(wa, wb) <= WIDTH_RATIO * min(wa, wb) and _thin(ga, gb, True, side)


def gap(ga, gb):
    """The side of the widest square the two glyphs differ by (the number `_alike` compares with SIDE): the evidence of a verdict."""
    best = widest_square(ImageChops.difference(*_framed(ga, gb)))
    if max(ga[0].width, gb[0].width) <= WIDTH_RATIO * min(ga[0].width, gb[0].width):
        best = min(best, widest_square(ImageChops.difference(*_framed(ga, gb, True))))
    return best


def twins(path, ch, main=None, slash=False, ref=None, em=EM):
    """The characters of the class that the font at `path` draws like `ch` (other than the same letter): a tuple, empty when it
    draws `ch` unlike every other.  A character the font has no glyph for is drawn like none.  `main`: the cover font, when `path`
    is a second font drawn beside it (scaled and thickened to it, to the height `ref` names: H or x as `reference` says for the word it
    draws, `ch`'s own by default); `slash`: the 0 is drawn with its slash; `em`: the size the glyphs are drawn at to be compared."""
    return _font(path, main, slash, ref or reference(ch), em).twins(ch)


def zero_measure(path, size, main=None, held="", ref="H"):
    """The glyph measure of a lone 0 AS DRAWN: with its slash (`paint` draws it), at `size`, in the font at `path` (a second font beside the
    cover font `main`: scaled to it and thickened as `match` draws it), against every character of the class, the letter O first of all, and
    the CJK_LOOKALIKES (as the cover font draws them).  A full-width character is a candidate only when `held` (the text) holds it.
    {"ok", "twins", "gap", "against", "side", "why", "cjk"}: `gap` is the widest differing square against the nearest character `against`,
    `side` what the tolerance makes of it at `size`, `cjk` the gap against each CJK look-alike; ok when the 0 is drawn like none of them.
    The slash settles no pair by rule: it tells a 0 from an O only when this says the two drawn glyphs differ."""
    f = _font(path, main, True, ref, size)
    zero = f.glyph("0")
    if zero is None:
        return {"ok": False, "twins": [], "gap": None, "against": None, "side": f.side, "why": "the font has no 0", "cjk": {}}
    cover = _font(main or path, None, False, "H", size)
    cjk = {c: gap(zero, cover.glyph(c)) for c in CJK_LOOKALIKES if cover.glyph(c) is not None}
    near = sorted([(gap(zero, f.glyph(c)), c) for c in CLASS if not same_letter(c, "0") and (c not in _WIDE or c in held) and f.glyph(c) is not None]
                  + [(g, c) for c, g in cjk.items()])
    found = [c for _, c in near if (_alike(zero, cover.glyph(c), f.side) if c in cjk else f.same("0", c))]
    why = f"the slashed 0 is drawn like {'、'.join(found)} at this size (widest differing square {near[0][0]} of {f.side} px against {near[0][1]})" if found else ""
    return {"ok": not found, "twins": found, "gap": near[0][0], "against": near[0][1], "side": f.side, "why": why, "cjk": cjk}


def drawable(path, text):
    """Whether the font has a glyph for every character of the text."""
    font = _font(path)
    return all(font.glyph(c) is not None for c in text if not c.isspace())


def confusable(path, text, main=None, slash=False, ref=None):
    """The characters of `text` (once each, in order) that the font draws like another character of the class.  No pair is settled
    by rule (a slashed 0 is measured as drawn, against an O too), and a full-width character or a 0 counts as a twin of another kind of character only when the
    text holds it (an O does not move its word because some other word has a 0).
    `slash`: the word holds a 0 drawn with a slash (a word with both kinds of 0 is measured with it slashed)."""
    return [c for c in dict.fromkeys(text) if c in CLASS and any(
        t in text or not (t in _WIDE or t in ZERO and c not in ZERO)
        for t in twins(path, c, main, slash, ref or reference(text)))]


def choose(word, fonts, slash=False):
    """(path of the font the word is drawn in, its characters that font still draws like another).  The cover font `fonts[0]`
    whenever it has every glyph of the word; a later font of `fonts` only when the cover font lacks one, the first that has them
    all (vtuber-slice admin ruling a Latin word follows the cover's main font; the 1587650 "SC" moved to the second
    font because the main font draws S like 5, and was read as "5C" there).  Two characters of a cover's text that look the same
    in the font they are drawn in are `report`'s COVER_GLYPH_AMBIGUOUS (the writer is told), not a reason to change the font.
    With no font that has the glyphs the first font and no characters: a missing glyph is the renderer's own refusal."""
    for path in fonts:
        if path and os.path.exists(path) and drawable(path, word):
            return path, confusable(path, word, fonts[0], slash, reference(word))
    return fonts[0], []


def split(text, fonts, slash=None, forced=()):
    """text as (piece, font path) runs: each word of the class in the font `choose` gives it (None for the first of `fonts`, the
    cover font), the rest of the text in the cover font (None).  A word stays in the cover font whenever that font has its glyphs.
    `slash`: the text's `zero_marks` (which 0s are drawn with a slash; none by default).
    `forced`: characters a reader doubted (`doubt`) that the second font draws apart: each is its own run in that font.  A Latin
    letter or a digit is never forced (vtuber-slice admin ruling `doubt` reports it COVER_GLYPH_AMBIGUOUS instead)."""
    slash = tuple(slash) if slash else (False,) * len(text)
    marks = [None] * len(text)
    for m in WORD.finditer(text):
        path, _left = choose(m.group(), fonts, any(slash[m.start():m.end()]))
        if path != fonts[0]:
            marks[m.start():m.end()] = [path] * len(m.group())
    for i, ch in enumerate(text):
        if ch in forced and ch not in CLASS and len(fonts) > 1 and drawable(fonts[1], ch):
            marks[i] = fonts[1]
    out = []
    for ch, path in zip(text, marks):
        if out and out[-1][1] == path:
            out[-1] = (out[-1][0] + ch, path)
        else:
            out.append((ch, path))
    return out


def doubt(fonts, shown, read_as, slash=False):
    """The one answer to a reader saying that `shown` (a character of the cover text) reads as `read_as`: measured on the glyphs as
    the renderer draws them, in the cover font `fonts[0]` (`gap` and `side`: the widest differing square and the tolerance; `measured`:
    ALIKE or DISTINCT).  "UNMEASURED" when a font lacks a glyph.
    A Latin letter or a digit (CLASS): "DISTINCT" when the two differ by more than a thin part (the doubt is not borne out: the cover
    stays); measured alike, STATUS_AMBIGUOUS with `reason`, never moved to another font (vtuber-slice admin ruling a Latin word
    stays in the cover font; it is noted for the step-9 review, which looks at that character).  A 0 is measured with its slash when
    `slash` (the cover has a lone 0): the slash settles nothing by rule.
    A Chinese character: the reading stands, whatever the measure says, because the measure does not separate Chinese look-alikes
    (213850: 「纱」 in 锐字真言体 read as 「约」 by two readers, measured apart by a square of 17 px against 11; at thumbnail
    scale 约 is only the 12th nearest glyph to 纱 and a threshold that caught it would catch 93 % of all characters).  "COLLISION_SWITCH"
    with `font`, the first later font of `fonts` that has both glyphs and does not draw them alike (the character is drawn there and the
    redraw is read again by the caller); "COLLISION_NO_FONT" when none does ."""
    main = _font(fonts[0], None, slash)
    ga, gb = main.glyph(shown), main.glyph(read_as)
    if ga is None or gb is None:
        return {"status": "UNMEASURED", "shown": shown, "read_as": read_as}
    alike = _alike(ga, gb)
    out = {"shown": shown, "read_as": read_as, "gap": gap(ga, gb), "side": SIDE, "measured": "ALIKE" if alike else "DISTINCT"}
    if shown in CLASS:
        return {**out, "status": STATUS_AMBIGUOUS, "reason": doubt_reason(shown, read_as)} if alike else {**out, "status": "DISTINCT"}
    for path in fonts[1:]:
        if path and os.path.exists(path):
            other = _font(path, fonts[0], slash, reference(shown + read_as))
            if other.glyph(shown) is not None and other.glyph(read_as) is not None and not other.same(shown, read_as):
                return {**out, "status": "COLLISION_SWITCH", "font": path}
    return {**out, "status": "COLLISION_NO_FONT"}


def report(fonts, texts, rule=SLASH_DEFAULT):
    """The record of the choice for a cover's texts: {"schema", "status", "zero_slash", "words": [{"word", "font_sha256", "left"}...]}.
    `rule`: the zero-slash rule (`zero_marks`); "zero_slash" in the record is whether any 0 is slashed.
    `left` is the characters of the word that its font still draws like another character of the class.  status is STATUS_AMBIGUOUS
    when two different characters of the texts are drawn in one font and look the same there (an I and an l on one cover), else
    "OK"; `pairs` and `reason` then say which and why, in words the cover-text writer can act on; `fonts_missing` lists a configured
    font that is not there.  {} when the texts hold no word of the class."""
    words, drawn, slashed = [], {}, False
    for text in texts:
        marks = zero_marks(text, rule)
        for m in WORD.finditer(text):
            slash = any(marks[m.start():m.end()])
            slashed = slashed or slash
            path, left = choose(m.group(), fonts, slash)
            words.append({"word": m.group(), "font_sha256": file_sha256(path) if os.path.exists(path) else None, "left": left})
            for c in m.group():
                drawn.setdefault((path, reference(m.group()) if path != fonts[0] else None), set()).add((c, slash and c in ZERO))
    if not words:
        return {}
    # a slashed 0 is settled by its own measure as drawn, at its size (`zero_measure`; render_cover.zero_records keeps it in the cover
    # font or moves it, and says COVER_GLYPH_AMBIGUOUS itself): it makes no pair here, where glyphs are compared at EM
    pairs = sorted({(a, b) for (path, ref), chars in drawn.items() if os.path.exists(path) for a, sa in chars for b, sb in chars
                    if a < b and not same_letter(a, b) and not sa and not sb and b in twins(path, a, fonts[0], False, ref or "H")})
    out = {"schema": SCHEMA, "status": STATUS_AMBIGUOUS if pairs else "OK", "zero_slash": slashed, "words": words}
    if missing := [p for p in fonts if not os.path.exists(p)]:
        out["fonts_missing"] = missing
    if pairs:
        out["pairs"] = [list(p) for p in pairs]
        out["reason"] = reason_of(pairs)
    return out


def doubt_reason(shown, read_as):
    """What the step-9 review is told when the thumbnail reader took a Latin letter or a digit of the cover for another character and the
    cover font draws the two alike."""
    return (f"缩略图判官把封面字里的「{shown}」读成了「{read_as}」，这两个字符在封面字体里画成同一个样子；"
            "英文字母和数字不换字体、字不改，请在成图上单独看这个字符能否读成它本来的字符")


def reason_of(pairs):
    """The sentence the writer is told when the cover's font draws two characters of the cover text alike."""
    return ("封面字里的" + "；".join(f"「{a}」和「{b}」" for a, b in pairs) + "，在封面字体里画成同一个样子，读的人分不出；"
            "请改写成不靠这几个字符区分的说法（例如把字母或数字写成汉字，或说明是字母还是数字）")
