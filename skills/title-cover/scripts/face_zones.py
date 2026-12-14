"""The one definition of what a cover's text may cover of a face (title-cover skill; 70-cover of vtuber-slice reads the same).

A face box is the measured one: eyebrows to chin, cheek to cheek.  Its top EYES_NOSE_FRACTION holds the eyes and the nose;
the rest is mouth and chin.

  * The host's eyes and nose are never covered, by any layout.
  * A layout is first made so that the host's whole face stays clear.  Only when that makes its words smaller than they
    would be (a punchline under the size the cover can reach otherwise) may the words cover the host's mouth and chin
    (`lower_ok`); the eyes and the nose stay clear then too.
  * A guest's or a background person's eyes and nose are never covered; their mouth and chin may be when the layout
    is made with `lower_ok` on (a block of text lands beside their face), never in a layout of lines.
  * A box with no measured face (a keep region, an unverified face) is protected whole.

Line layouts (top, left, right, bottom, diagonal) keep clear of the whole face box by construction; their check tolerates
what a measured box is off by (`SLACK_SHARE` of its area, over a `MARGIN` px frame), and text blocks tolerate nothing
(`SLACK_SHARE` 0): they are laid out against these boxes themselves.  Every check reads this module.
"""
EYES_NOSE_FRACTION = 0.62   # top share of the face box that holds the eyes and the nose
PAD = 8                     # clear space a block of text keeps from a protected box
MARGIN = 10                 # frame (px) a line layout's check adds around a face box
SLACK_SHARE = 0.05          # share of a face box's area a line layout's ink may touch (measurement slack)
BOX_SHARE = 0.04            # share of a box a line layout's ink *box* may overlap before the renderer refuses it


def eyes_nose(face):
    """The part of the face box that holds the eyes and the nose."""
    x0, y0, x1, y1 = face
    return (x0, y0, x1, y0 + round(EYES_NOSE_FRACTION * (y1 - y0)))


def mouth_chin(face):
    x0, y0, x1, y1 = face
    return (x0, eyes_nose(face)[3], x1, y1)


def protected(face, *, whole):
    """The box text may not touch: the whole face box, or only its eyes-and-nose part."""
    return tuple(face) if whole else eyes_nose(face)


def pad(box, n):
    return (box[0] - n, box[1] - n, box[2] + n, box[3] + n)


def hits(a, b):
    """Whether two boxes (x0, y0, x1, y1) overlap."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def overlap_share(ink, box):
    """The share of `box` an ink box covers (0 when they do not meet)."""
    ox = min(ink[2], box[2]) - max(ink[0], box[0])
    oy = min(ink[3], box[3]) - max(ink[1], box[1])
    return ox * oy / max(1, (box[2] - box[0]) * (box[3] - box[1])) if ox > 0 and oy > 0 else 0.0


def ink_pixels(mask, box, margin=0):
    """Ink pixels (non-zero) of the "L" mask inside `box`, grown by `margin`, clipped to the canvas."""
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    x0, y0, x1, y1 = max(0, x0 - margin), max(0, y0 - margin), min(mask.width, x1 + margin), min(mask.height, y1 + margin)
    if x0 >= x1 or y0 >= y1:
        return 0
    crop = mask.crop((x0, y0, x1, y1))
    return crop.width * crop.height - crop.histogram()[0]


def audit(mask, host, others=(), *, lower_ok=False):
    """The ink the glyph mask puts on each protected part, counted on the pixels: the host's eyes-and-nose box, its whole
    face box and mouth-and-chin box, and every other person's eyes-and-nose box.  `ok` is this module's rule for a text
    block layout (`lower_ok`: the host's mouth and chin may be covered)."""
    out = {"lower_ok": bool(lower_ok), "host_face": list(host),
           "ink_px_host_eyes_nose": ink_pixels(mask, eyes_nose(host)),
           "ink_px_host_face": ink_pixels(mask, host),
           "ink_px_host_mouth_chin": ink_pixels(mask, mouth_chin(host)),
           "ink_px_other_eyes_nose": [ink_pixels(mask, eyes_nose(o)) for o in others]}
    out["ok"] = (out["ink_px_host_eyes_nose"] == 0 and not any(out["ink_px_other_eyes_nose"])
                 and (lower_ok or out["ink_px_host_face"] == 0))
    return out


def line_layout_covers(mask, face):
    """Whether a line layout's ink covers more of this face box than a measured box's slack allows."""
    x0, y0, x1, y1 = (int(round(v)) for v in face)
    return ink_pixels(mask, (x0, y0, x1, y1), MARGIN) > max(0, x1 - x0) * max(0, y1 - y0) * SLACK_SHARE


def grid(picture, out, frame):
    """Save `picture` with a 100 px red grid and the feed-safe zone (green) to `out`, to read a face box off it: returns `out`."""
    from PIL import ImageDraw, ImageFont
    width, height, safe0, safe1 = frame
    d = ImageDraw.Draw(picture)
    f = ImageFont.load_default(size=28) if hasattr(ImageFont, 'load_default') else None
    for x in range(0, width, 100):
        d.line([(x, 0), (x, height)], fill=(255, 0, 0) if x % 500 == 0 else (255, 170, 170), width=2)
        d.text((x + 4, 4), str(x), fill='red', font=f)
    for y in range(0, height, 100):
        d.line([(0, y), (width, y)], fill=(255, 0, 0) if y % 500 == 0 else (255, 170, 170), width=2)
        d.text((4, y + 4), str(y), fill='red', font=f)
    d.rectangle((safe0, 0, safe1, height - 1), outline=(0, 200, 0), width=4)
    picture.save(out)
    return out
