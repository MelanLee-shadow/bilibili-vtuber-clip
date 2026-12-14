"""Several blocks of text on one cover picture (title-cover skill; 70-cover of vtuber-slice).

A cover of lines puts every word into one strip beside the face.  Covers that read well at feed size often carry two or
three blocks instead, each in its own colour and tilt, next to the person who says it: over the head, beside the face, on
the chest, by a guest.  render_cover.py hands a spec that has "blocks" to render(); the words go straight on the picture
(the stroke and the shadow of every other cover): no strip, no plate, no panel, no recoloured background.

spec["blocks"]: 1-4 dicts, listed in the order they are SAID {"rows": [".."] (1-3 rows, each <= 12 characters, >= 2
substantive characters), "zone": "head" | "left" | "right" | "chest" | "guest:<k>", "fallbacks": [zones], "punch": bool
(the punchline block), "who": speaker, "color", "tilt", "size" optional}.
The faces: spec["face"] (the host's), spec["block_guests"] [{"name", "face"}] or spec["live_faces"] (the other people's),
spec["keep"] (boxes kept whole).

How a layout is chosen (the one definition; vtuber's step 6 passes the words and reads the outcome).  A layout is QUALIFIED
when every block is at or above its floor (OTHER_FLOOR for a block that is not the punchline, the renderer's MIN_PUNCH for
the punchline) and the punchline block is the largest block.  Among the qualified layouts those that read in the order said
(top to bottom; the same height: left before right) come first; among them layouts that keep clear of the host's head crown
come first, then the bigger punchline, then the least empty room (the largest rectangle with no face and no word), then the
bigger total; afterwards each block is enlarged into the room left, up to its start size (PUNCH_START_PX for the punchline)
and never past the subordinate ratio cap for non-punchline blocks.  When no ordered layout qualifies the same choice is made
among the layouts not in order; when none qualifies either the tool refuses (BLOCKS_NONE_QUALIFIED): the writer is asked
once for shorter words, and only if that fails too the line layout stays.

What may be covered is face_zones.py's: the host's eyes and nose never; the host's whole face is kept clear first, and
only a layout whose blocks come out bigger with the mouth and chin free (`lower_ok`) takes them; other people's eyes and
nose never.  A block assigned to `guest:<k>` never falls back onto the host's four zones (`head`/`left`/`right`/`chest`).
"""
import hashlib
import json
import unicodedata

from PIL import Image, ImageFilter

SCHEMA = "cover-blocks.v1"
GAP = 28                    # clear space between two blocks
TEXT_TOP, TEXT_BOTTOM = 30, 48      # the renderer's top margin; the shadow needs 48 px below the ink
GRID = 16                   # position search step
BLOCKS_SAFE_X0, BLOCKS_SAFE_X1 = 96, 1824   # multi-block horizontal safe zone (corners protected by FEED_UI_MASKS)
MAX_BLOCKS, MAX_ROWS, MAX_ROW_CHARS = 4, 3, 12    # 1-3 rows/block, up to 12 chars/row, total <=5 rows across cover
MAX_TOTAL_ROWS = 5
OTHER_FLOOR = 120
PUNCH_START_PX = 210        # blocks punchline starting ceiling (210px; floor remains renderer.MIN_PUNCH = 120px)
SIZE_OTHER = (OTHER_FLOOR, 170)     # (floor, start) of a block that is not the punchline
OTHER_RATIO_CAP = 0.84      # non-punchline blocks stay visibly subordinate to the punchline
FEED_UI_MASKS = ((1480, 885, 1920, 1080), (0, 920, 760, 1080), (1660, 0, 1920, 175), (0, 0, 96, 96))
ZONES = ("head", "left", "right", "chest")
SIDE_HEAD_GRAZE_MAX = 0.35  # max share of a left/right block above the face that may graze the host's hair/head
HEAVY_HEAD_SHARE = 0.35     # a block covering more than this share of its own or the head's area is "on the head"


def refuse(code, why):
    raise SystemExit(f"{code}: {why}")


def _center(box):
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _clamp_box(box, w, h):
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    x0, y0, x1, y1 = (max(0, min(w, int(round(box[0])))), max(0, min(h, int(round(box[1])))),
                      max(0, min(w, int(round(box[2])))), max(0, min(h, int(round(box[3])))))
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _overlap_area(a, b):
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    return ox * oy if ox > 0 and oy > 0 else 0


def _substantive_chars(text):
    return [c for c in text if unicodedata.category(c)[0] in ("L", "N")]


class Scene:
    """The faces of one picture and what the layout protects."""

    def __init__(self, renderer, spec, lower_ok):
        face = renderer.FACE
        self.renderer, self.lower_ok = renderer, lower_ok
        self.host = tuple(spec["face"])
        guests = spec.get("block_guests") or [{"name": None, "face": f} for f in spec.get("live_faces") or []]
        self.guests = [(g.get("name"), tuple(g["face"])) for g in guests]
        self.keep = [tuple(k) for k in spec.get("keep") or []]
        raw_person = spec.get("host_person") or ((spec.get("live_host_blur") or {}).get("region") if isinstance(spec.get("live_host_blur"), dict) else None)
        self.person = _clamp_box(raw_person, renderer.W, renderer.H)
        raw_head = spec.get("host_head")
        self.head = _clamp_box(raw_head, renderer.W, renderer.H)
        self.head_inferred = False
        if self.head is None and self.person is not None and self.person[1] < self.host[1]:
            self.head = (self.person[0], self.person[1], self.person[2], int(self.host[1]))
        elif self.head is None and isinstance(spec.get("host_head_top"), (int, float)):
            top = max(0, min(int(self.host[1]), int(round(spec["host_head_top"]))))
            if top < self.host[1]:
                self.head = (int(self.host[0]), top, int(self.host[2]), int(self.host[1]))
        if self.head is None and (spec.get("stickers") or spec.get("infer_head")):
            fx0, fy0, fx1, fy1 = self.host
            fw, fh = fx1 - fx0, fy1 - fy0
            self.head = _clamp_box([fx0 - 0.08 * fw, max(0, round(fy0 - 0.32 * fh)), fx1 + 0.08 * fw, fy0], renderer.W, renderer.H)
            self.head_inferred = self.head is not None
        self.bodies = [self.person] if self.person is not None else ([self.head] if self.head is not None else [])
        self.protected = [face.pad(face.protected(self.host, whole=not lower_ok), face.PAD),
                          *[face.pad(face.eyes_nose(g), face.PAD) for _, g in self.guests],
                          *[face.pad(k, face.PAD) for k in self.keep],
                          *FEED_UI_MASKS]
        self.x0, self.x1 = BLOCKS_SAFE_X0 + renderer.TEXT_PIXEL_PAD, BLOCKS_SAFE_X1 - renderer.TEXT_PIXEL_PAD
        self.y0, self.y1 = TEXT_TOP, renderer.H - TEXT_BOTTOM
        self._solo_search = {}

    def head_overlap_area(self, ink):
        return _overlap_area(ink, self.head) if self.head is not None else 0

    def head_overlap_share(self, ink):
        if self.head is None:
            return 0.0
        ov = _overlap_area(ink, self.head)
        if ov <= 0:
            return 0.0
        ink_area = max(1, (ink[2] - ink[0]) * (ink[3] - ink[1]))
        head_area = max(1, (self.head[2] - self.head[0]) * (self.head[3] - self.head[1]))
        return max(ov / ink_area, ov / head_area)

    def zones(self):
        return [*ZONES, *[f"guest:{k}" for k in range(len(self.guests))]]

    def zone_ok(self, zone, ink):
        host = self.protected[0]
        if zone == "head":
            return ink[3] <= host[1] and ink[2] > self.host[0] and ink[0] < self.host[2]
        if zone == "chest":
            return ink[1] >= host[3]
        if zone == "left":
            if ink[2] <= host[0]:
                return True
            return (self.head is not None and ink[3] <= host[1] and (ink[0] + ink[2]) / 2 <= host[0]
                    and self.head_overlap_share(ink) <= SIDE_HEAD_GRAZE_MAX)
        if zone == "right":
            if ink[0] >= host[2]:
                return True
            return (self.head is not None and ink[3] <= host[1] and (ink[0] + ink[2]) / 2 >= host[2]
                    and self.head_overlap_share(ink) <= SIDE_HEAD_GRAZE_MAX)
        k = int(zone.split(":")[1])         # beside guest k: that face is the nearest one
        faces = [self.host, *[g for _, g in self.guests]]
        cx, cy = _center(ink)
        dist = [(cx - _center(f)[0]) ** 2 + (cy - _center(f)[1]) ** 2 for f in faces]
        return dist.index(min(dist)) == k + 1

    def span(self, zone, w, h):
        """The x and y ranges the ink box's corner may take in `zone` (zone_ok's own limits, so the search skips the rest)."""
        host = self.protected[0]
        x, y = [self.x0, self.x1 - w], [self.y0, self.y1 - h]
        if zone == "head":
            x = [max(x[0], int(self.host[0]) - w + 1), min(x[1], int(self.host[2]) - 1)]
            y[1] = min(y[1], host[1] - h)
        elif zone == "chest":
            y[0] = max(y[0], host[3])
        elif zone == "left":
            x[1] = min(x[1], int(host[0] - w / 2) if self.head is not None else host[0] - w)
        elif zone == "right":
            x[0] = max(x[0], int(host[2] - w / 2) if self.head is not None else host[2])
        return x, y

    def anchor(self, zone, w, h):
        """Where the block's centre would like to be: hugging the face it belongs to."""
        host, gap = self.protected[0], 24
        fx0, fy0, fx1, fy1 = self.host
        cx, eye_y = (fx0 + fx1) / 2, fy0 + 0.35 * (fy1 - fy0)
        if zone == "head":
            return cx, host[1] - gap - h / 2
        if zone == "chest":
            return cx, host[3] + gap + h / 2
        if zone == "left":
            return host[0] - gap - w / 2, eye_y
        if zone == "right":
            return host[2] + gap + w / 2, eye_y
        gx0, gy0, gx1, gy1 = self.guests[int(zone.split(":")[1])][1]
        return (gx0 + gx1) / 2, gy0 - gap - h / 2

    def free(self, ink, placed):
        face = self.renderer.FACE
        return (not any(face.hits(ink, p) for p in self.protected)
                and not any(face.hits(ink, face.pad(q, GAP // 2)) for q in placed))


def block_layer(renderer, font, rows, size, colorway, stroke, tilt):
    """The block's rows stacked (centred, one colour, one size), rotated as one piece: (layer, ink bbox)."""
    layers = []
    for text in rows:
        lay = renderer.line_layer(font, text, size, colorway, stroke)
        layers.append(lay.crop(lay.getbbox()))
    gap = max(2, int(size * 0.02))
    width = max(lay.width for lay in layers)
    stack = Image.new("RGBA", (width + 2, sum(lay.height for lay in layers) + gap * (len(layers) - 1) + 2), (0, 0, 0, 0))
    y = 1
    for lay in layers:
        stack.alpha_composite(lay, (1 + (width - lay.width) // 2, y))
        y += lay.height + gap
    if tilt:
        stack = stack.rotate(tilt, resample=Image.BICUBIC, expand=True)
    return stack, stack.getbbox()


_INKS = {}
_LAYERS = {}


def cached_block_layer(renderer, font, rows, size, colorway, stroke, tilt):
    chain = getattr(renderer, "font_chain", lambda f: [f])(font)
    cover_ctx = tuple(sorted(getattr(renderer, "COVER", {}).items(), key=str))
    key = (id(getattr(renderer, "line_layer", renderer)), tuple(chain), cover_ctx, tuple(rows), size, colorway, stroke, tilt)
    if key not in _LAYERS:
        if len(_LAYERS) > 512:
            _LAYERS.clear()
        _LAYERS[key] = block_layer(renderer, font, rows, size, colorway, stroke, tilt)
    return _LAYERS[key]


def ink_of(renderer, font, rows, size, stroke, tilt):
    """The ink box of a block at a size: what the search needs.  Drawn once per (rows, size, tilt); the search tries the same
    sizes again for every zone and every order of placement."""
    chain = getattr(renderer, "font_chain", lambda f: [f])(font)
    cover_ctx = tuple(sorted(getattr(renderer, "COVER", {}).items(), key=str))
    key = (id(getattr(renderer, "line_layer", renderer)), tuple(chain), cover_ctx, tuple(rows), size, stroke, tilt)
    if key not in _INKS:
        if len(_INKS) > 2048:
            _INKS.clear()
        _INKS[key] = block_layer(renderer, font, rows, size, next(iter(renderer.PAL)), stroke, tilt)[1]
    return _INKS[key]


def check_blocks(blocks):
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= MAX_BLOCKS:
        refuse("BLOCKS_INVALID", f"{MAX_BLOCKS} blocks at most, at least one")
    total_rows = 0
    for block in blocks:
        rows = block.get("rows") if isinstance(block, dict) else None
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
            refuse("BLOCKS_INVALID", f"a block has 1-{MAX_ROWS} rows")
        total_rows += len(rows)
        for text in rows:
            if not isinstance(text, str) or not text.strip() or len(text) > MAX_ROW_CHARS:
                refuse("BLOCKS_INVALID", f"「{text}」 must be 1-{MAX_ROW_CHARS} characters; shorten it, do not shrink it")
            stripped = text.strip()
            if stripped.endswith(("：", ":")):
                refuse("BLOCKS_INVALID", f"「{text}」 cannot be a standalone speaker/colon row; keep speaker and quote on one row")
            if len(_substantive_chars(stripped)) < 2:
                refuse("BLOCKS_INVALID", f"「{text}」 must contain at least 2 substantive characters after stripping whitespace and punctuation")
            if text.count("（") != text.count("）") or text.count("(") != text.count(")"):
                refuse("BLOCKS_INVALID", f"「{text}」 has unbalanced parentheses")
    if total_rows > MAX_TOTAL_ROWS:
        refuse("BLOCKS_INVALID", f"cover has {total_rows} rows across blocks (at most {MAX_TOTAL_ROWS})")


def reads_before(a, b):
    """True when ink box a reads before ink box b: higher up, or at the same height (centres within a third of the shorter
    box) and further left."""
    ay, by = (a[1] + a[3]) / 2, (b[1] + b[3]) / 2
    tol = min(a[3] - a[1], b[3] - b[1]) / 3
    return ay < by - tol or (abs(ay - by) <= tol and (a[0] + a[2]) / 2 < (b[0] + b[2]) / 2)


def _search(scene, w, h, zone, placed, ok=None):
    """The free position of a w x h ink box in `zone` with the least overlap on the host's head, then nearest the zone's anchor: (x, y) or None."""
    solo = not placed and ok is None
    if solo:
        cache_key = (w, h, zone)
        if cache_key in scene._solo_search:
            return scene._solo_search[cache_key]
    (rx0, rx1), (ry0, ry1) = scene.span(zone, w, h)
    xlo, xhi, ylo, yhi = int(rx0), int(rx1), int(ry0), int(ry1)
    if xlo > xhi or ylo > yhi:
        if solo:
            scene._solo_search[cache_key] = None
        return None
    grid_xs = range(scene.x0 + -(-(xlo - scene.x0) // GRID) * GRID, xhi + 1, GRID)
    grid_ys = range(scene.y0 + -(-(ylo - scene.y0) // GRID) * GRID, yhi + 1, GRID)
    xs = sorted(x for x in {xlo, *grid_xs} if xlo <= x <= xhi)
    ys = sorted(y for y in {ylo, *grid_ys} if ylo <= y <= yhi)
    half_gap = GAP // 2
    obstacles = (*scene.protected, *((q[0] - half_gap, q[1] - half_gap, q[2] + half_gap, q[3] + half_gap) for q in placed))
    ax, ay = scene.anchor(zone, w, h)
    best = None
    head = scene.head
    for x in xs:
        x1 = x + w
        obs_x = [ob for ob in obstacles if x < ob[2] and ob[0] < x1]
        for y in ys:
            y1 = y + h
            if any(y < ob[3] and ob[1] < y1 for ob in obs_x):
                continue
            ink = (x, y, x1, y1)
            if not scene.zone_ok(zone, ink) or (ok and not ok(ink)):
                continue
            ov = _overlap_area(ink, head) if head is not None else 0
            key = (ov, (x + w / 2 - ax) ** 2 + (y + h / 2 - ay) ** 2)
            if best is None or key < best[0]:
                best = (key, x, y)
    ans = best and best[1:]
    if solo:
        scene._solo_search[cache_key] = ans
    return ans


def sizes_of(renderer, block, scale=1.0, cap=None):
    """(floor, start) of the block's size: the punchline's floor is the renderer's MIN_PUNCH and its start ceiling is
    PUNCH_START_PX (210).  `scale` < 1 lowers the start (never the floor): the words of a layout that must read in order
    are given less than the biggest size so that all fit.  `cap`: a block that is not the punchline never starts above it."""
    punch = block.get("punch")
    floor, start = (renderer.MIN_PUNCH, PUNCH_START_PX) if punch else SIZE_OTHER
    if block.get("size"):
        return (int(block["size"]),) * 2
    start = max(floor, int(start * scale))
    return floor, (start if punch or cap is None else max(floor, min(start, cap)))


def _fit(scene, font, block, zone, stroke, tilt, placed, sizes, ok=None):
    """The largest of `sizes` (descending) at which the block fits `zone` (the smallest is tried first: a zone with no room costs
    one search), found by binary search over `sizes`."""
    def at(size):
        ink = ink_of(scene.renderer, font, block["rows"], size, stroke, tilt)
        w, h = ink[2] - ink[0], ink[3] - ink[1]
        if w > scene.x1 - scene.x0 or h > scene.y1 - scene.y0:
            return None
        found = _search(scene, w, h, zone, placed, ok)
        return found and {"size": size, "x": found[0], "y": found[1], "w": w, "h": h}

    best = at(sizes[-1])
    if not best:
        return None
    lo, hi = 0, len(sizes) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if found := at(sizes[mid]):
            best, hi = found, mid
        else:
            lo = mid + 1
    return best


def contrast_ok(renderer, background, ink, color):
    """The renderer's own rule: the colour's bottom tone against the picture mean under the block."""
    mean = renderer.background_mean(background, ink)
    return sum((a - b) ** 2 for a, b in zip(mean, renderer.PAL[color][1])) ** 0.5 >= renderer.MIN_CONTRAST


def _palette(renderer, style):
    return [*style["colors"], *[c for c in renderer.PAL if c not in style["colors"]]]


def _tilt(renderer, style, block, i):
    tilts = [style["tilt"], -style["tilt"], style["tilt"] + (1 if style["tilt"] > 0 else -1)]
    return block.get("tilt", [t if t in renderer.ALLOWED_TILTS else style["tilt"] for t in tilts][i % 3])


def _in_order(i, at):
    """The test of a position for block i: it reads after every block said before it and before every block said after it."""
    return lambda ink: all(reads_before(ink, b) if i < j else reads_before(b, ink) for j, b in at)


def _entry(scene, font, background, style, block, i, tilt, zone, found, other_boxes=(), order_ok=None):
    """The placement of block i at `found` (size and corner) in `zone`: its colour (the picture decides when the colour is ours to
    choose), its stroke upgrade over bright regions, and its record."""
    renderer = scene.renderer
    palette = _palette(renderer, style)
    ink = (found["x"], found["y"], found["x"] + found["w"], found["y"] + found["h"])
    first = block.get("color") or palette[i % len(palette)]
    color, flags = first, []
    if not block.get("color") and not contrast_ok(renderer, background, ink, first):
        alt = next((c for c in palette if contrast_ok(renderer, background, ink, c)), None)
        flags.append(f"colour {first} too close to the picture" + (f", took {alt}" if alt else ", none better"))
        color = alt or first
    eff_stroke = getattr(renderer, "stroke_for_box", lambda _b, _i, s: s)(background, ink, style["stroke"])
    if eff_stroke != style["stroke"]:
        ink2 = ink_of(renderer, font, block["rows"], found["size"], eff_stroke, tilt)
        w2, h2 = ink2[2] - ink2[0], ink2[3] - ink2[1]
        ink_cand = (found["x"], found["y"], found["x"] + w2, found["y"] + h2)
        if (ink_cand[2] <= scene.x1 and ink_cand[3] <= scene.y1 and scene.zone_ok(zone, ink_cand)
                and scene.free(ink_cand, other_boxes) and (order_ok is None or order_ok(ink_cand))):
            found = {**found, "w": w2, "h": h2}
            lay_ink = ink2
            flags.append(f"stroke white->{eff_stroke} over bright background")
        else:
            eff_stroke = style["stroke"]
            lay_ink = ink_of(renderer, font, block["rows"], found["size"], eff_stroke, tilt)
    else:
        lay_ink = ink_of(renderer, font, block["rows"], found["size"], eff_stroke, tilt)
    return {**found, "zone": zone, "layer": None, "font": font, "ink": lay_ink, "color": color, "tilt": tilt,
            "stroke": eff_stroke, "requested": block.get("zone"), "rows": list(block["rows"]),
            "index": i, "who": block.get("who"), "punch": bool(block.get("punch")),
            "moved": zone != block.get("zone"), "flags": flags,
            "contrast_ok": contrast_ok(renderer, background, ink, color)}


def layout(scene, font, blocks, style, background, seq=None, ordered=False, share=False, scale=1.0, force=None, cap=None):
    """Place every block, in the order `seq` (default: the punchline first, it takes the best room); the placements in the
    blocks' order.  `ordered`: every block must read after the blocks said before it (reads_before); `share`: two blocks may
    take the same zone (they stack); `force`: {block index: its only zone}; `cap`: the largest start of a block that is not the
    punchline.  A block whose `zone` starts with `guest:` stays strictly in that guest zone and never falls back to the host's
    four zones.  Refuses with BLOCKS_NO_ROOM when a block fits no allowed zone at its floor size."""
    renderer = scene.renderer
    boxes, at, used, result = [], [], set(), {}
    seq = seq or sorted(range(len(blocks)), key=lambda i: (not blocks[i].get("punch"), i))
    scene_zones = scene.zones()
    for i in seq:
        block = blocks[i]
        tilt = _tilt(renderer, style, block, i)
        floor, start = sizes_of(renderer, block, scale, cap)
        sizes = [*range(start, floor, -6), floor]
        req_zone = block.get("zone") or ""
        is_guest_zone = isinstance(req_zone, str) and req_zone.startswith("guest:")
        if is_guest_zone:
            cand_zones = [req_zone] if req_zone in scene_zones else []
        else:
            cand_zones = [req_zone, *(block.get("fallbacks") or []), *scene_zones]
        zones = [z for z in dict.fromkeys(cand_zones) if z in scene_zones and (share or z not in used)]
        if force and i in force:
            zones = [force[i]] if force[i] in zones else []
        tried = [] if zones or not is_guest_zone else [f"{req_zone}: no room"]
        ok_fn = _in_order(i, at) if (ordered and at) else None
        for zone in zones:
            found = _fit(scene, font, block, zone, style["stroke"], tilt, boxes, sizes, ok_fn)
            if not found:
                tried.append(f"{zone}: no room")
                continue
            result[i] = {**found, "zone": zone, "layer": None, "font": font, "tilt": tilt,
                         "stroke": style["stroke"], "requested": block.get("zone"), "rows": list(block["rows"]),
                         "index": i, "who": block.get("who"), "punch": bool(block.get("punch")),
                         "moved": zone != block.get("zone")}
            ink = (found["x"], found["y"], found["x"] + found["w"], found["y"] + found["h"])
            boxes.append(ink)
            at.append((i, ink))
            used.add(zone)
            break
        else:
            refuse("BLOCKS_NO_ROOM", f"「{'/'.join(block['rows'])}」 at its floor size; {'; '.join(tried)}")
    return [result[i] for i in range(len(blocks))]


def _punch_size(ps):
    return max((p["size"] for p in ps if p["punch"]), default=None)


def qualified(renderer, blocks, ps):
    """Every block at or above its floor and the punchline block the largest."""
    top = _punch_size(ps)
    return (all(p["size"] >= sizes_of(renderer, blocks[p["index"]])[0] for p in ps)
            and (top is None or all(p["size"] <= top for p in ps)))


def _place(scene, font, blocks, style, background, **how):
    """One layout of the kind `how` says, a block that is not the punchline held to the punchline's subordinate cap: when the
    first try leaves one past it, the layout is made again with that size as the cap."""
    cap = None
    for _ in range(3):
        ps = layout(scene, font, blocks, style, background, cap=cap, **how)
        top = _punch_size(ps)
        sub_cap = None if top is None else max(OTHER_FLOOR, int(top * OTHER_RATIO_CAP))
        if top is None or all(p["punch"] or p["size"] <= sub_cap for p in ps):
            break
        cap = sub_cap
    return ps


def _heavy_head_count(scene, ps):
    if scene.head is None:
        return 0
    return sum(1 for p in ps if scene.head_overlap_share((p["x"], p["y"], p["x"] + p["w"], p["y"] + p["h"])) > HEAVY_HEAD_SHARE)


def _head_overlap_ratio(scene, ps):
    if scene.head is None:
        return 0.0
    ov = sum(scene.head_overlap_area((p["x"], p["y"], p["x"] + p["w"], p["y"] + p["h"])) for p in ps)
    area = max(1, sum(p["w"] * p["h"] for p in ps))
    return round(ov / area, 2)


def enlarge(scene, font, blocks, style, background, placements, ordered):
    """Each block grows into the room left, up to its start size: the punchline first, then the others, which never pass the
    punchline's subordinate cap.  The blocks keep their zones without moving a clear block onto the head."""
    out = list(placements)
    for k in sorted(range(len(out)), key=lambda k: not out[k]["punch"]):
        p, block = out[k], blocks[out[k]["index"]]
        if block.get("size"):
            continue
        top_now = _punch_size(out)
        cap = None if p["punch"] else (None if top_now is None else max(OTHER_FLOOR, int(top_now * OTHER_RATIO_CAP)))
        sizes = [*range(sizes_of(scene.renderer, block, cap=cap)[1], p["size"], -6)]
        others = [(q["index"], (q["x"], q["y"], q["x"] + q["w"], q["y"] + q["h"])) for j, q in enumerate(out) if j != k]
        was_clear = scene.head is not None and scene.head_overlap_share((p["x"], p["y"], p["x"] + p["w"], p["y"] + p["h"])) <= HEAVY_HEAD_SHARE
        order_ok = _in_order(p["index"], others) if ordered else None
        ok = ((lambda ink, o=order_ok: (o is None or o(ink)) and scene.head_overlap_share(ink) <= HEAVY_HEAD_SHARE)
              if was_clear else order_ok)
        found = sizes and _fit(scene, font, block, p["zone"], style["stroke"], p["tilt"], [b for _, b in others], sizes, ok)
        if found:
            out[k] = {**p, **found}
    return out


CELL = 16
PUNCH_STEP = 20            # punchline sizes within this many px of each other count as the same size when two layouts are compared
SCALES = (1.0, 0.85, 0.7, 0.55, 0.4)       # the starting sizes tried for a layout that reads in order, as a share of the full ones


def void_share(scene, faces, inks):
    """The share of the text area (the picture inside the safe zone and the margins) taken by its largest empty rectangle:
    no face box, no word.  The room a layout leaves unused."""
    x0, x1, y0, y1 = scene.x0, scene.x1, scene.y0, scene.y1
    cols, rows = (x1 - x0) // CELL, (y1 - y0) // CELL
    taken = [[False] * cols for _ in range(rows)]
    for bx0, by0, bx1, by1 in [*faces, *inks]:
        for r in range(max(0, int((by0 - y0) // CELL)), min(rows, int((by1 - y0) // CELL) + 1)):
            for c in range(max(0, int((bx0 - x0) // CELL)), min(cols, int((bx1 - x0) // CELL) + 1)):
                taken[r][c] = True
    best, height = 0, [0] * cols
    for row in taken:
        height = [0 if row[c] else height[c] + 1 for c in range(cols)]
        stack = []
        for c in range(cols + 1):
            h = height[c] if c < cols else 0
            start = c
            while stack and stack[-1][1] >= h:
                start, top = stack.pop()
                best = max(best, top * (c - start))
            stack.append((start, h))
    return best / (cols * rows)


def paint(base, placements, renderer=None):
    """The picture with the blocks (shadow, then block, as the renderer paints a line) and the glyph mask alone."""
    canvas = base.convert("RGBA").copy()
    mask = Image.new("L", canvas.size, 0)
    for p in placements:
        if p.get("layer") is not None:
            layer, ink = p["layer"], p["ink"]
        else:
            layer, ink = cached_block_layer(renderer, p["font"], p["rows"], p["size"], p["color"], p["stroke"], p["tilt"])
        px, py = p["x"] - ink[0], p["y"] - ink[1]
        shadow = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        shadow.putalpha(layer.getchannel("A").point(lambda a: int(a * 0.4)))
        canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)), (px + 9, py + 13))
        canvas.alpha_composite(layer, (px, py))
        glyph = Image.new("L", canvas.size, 0)
        glyph.paste(layer.getchannel("A"), (px, py))
        mask.paste(255, (0, 0), glyph.point(lambda a: 255 if a > 0 else 0))
    return canvas, mask


def _record(p):
    return {"text": " / ".join(p["rows"]), **{k: p[k] for k in ("index", "rows", "who", "requested", "zone", "moved", "size",
            "x", "y", "w", "h", "color", "tilt", "stroke", "punch", "flags", "font")}, "layout": "blocks"}


def _faces(scene):
    return [scene.host, *[g for _, g in scene.guests], *scene.keep]


def _variants(scene, blocks, ordered=True):
    """The (seq, share, force) tries of a layout: for one that reads in the order said, place the blocks first-said first,
    last-said first (a stack grows away from the face) and punchline first; for one that need not, punchline first only; each with
    the zones kept apart and then shared, and with the punchline's zone left to the blocks' own preference and then forced to
    each zone in turn (unless the punchline is locked to a guest zone)."""
    n = len(blocks)
    seqs = []
    for seq in (list(range(n)), list(range(n))[::-1], sorted(range(n), key=lambda i: (not blocks[i].get("punch"), i))) if ordered \
            else (sorted(range(n), key=lambda i: (not blocks[i].get("punch"), i)),):
        if seq not in seqs:
            seqs.append(seq)
    punch = next((i for i in range(n) if blocks[i].get("punch")), None)
    punch_req = (blocks[punch].get("zone") or "") if punch is not None else ""
    if punch is not None and isinstance(punch_req, str) and punch_req.startswith("guest:"):
        forces = [None]
    else:
        forces = [None] + ([{punch: z} for z in scene.zones()] if punch is not None else [])
    return [(seq, share, force) for force in forces for share in (False, True) for seq in seqs]


def _qualified_layouts(scene, font, blocks, style, background):
    """(the qualified layouts, whether they read in order): the ordered ones at the biggest start sizes that give any, else the
    qualified ones that need not read in order.  Never steps down `scale` merely to avoid the head box: `_arrangement` prefers
    clear side/chest placements within the largest feasible `scale`."""
    renderer, tried, refusal = scene.renderer, [], None
    scene_zones = scene.zones()
    for i, block in enumerate(blocks):          # a block that fits no allowed zone alone at its floor ends the search at once
        floor, tilt = sizes_of(renderer, block)[0], _tilt(renderer, style, block, i)
        req_zone = block.get("zone") or ""
        allowed = [req_zone] if (isinstance(req_zone, str) and req_zone.startswith("guest:")) else scene_zones
        if not any(z in scene_zones and _fit(scene, font, block, z, style["stroke"], tilt, [], [floor]) for z in allowed):
            refuse("BLOCKS_NO_ROOM", f"「{'/'.join(block['rows'])}」 at its floor size; no zone has room for it alone")
    for ordered in (True, False):
        found = []
        for scale in (SCALES if ordered else SCALES[:1]):               # the biggest words at which a layout of the kind exists
            at_scale = []
            for seq, share, force in _variants(scene, blocks, ordered):
                try:
                    ps = _place(scene, font, blocks, style, background, seq=seq, ordered=ordered, share=share, scale=scale, force=force)
                except SystemExit as exc:
                    refusal = refusal or exc
                    continue
                tried.append(ps)
                if qualified(renderer, blocks, ps):
                    at_scale.append(ps)
            found.extend(at_scale)
            if found:
                return found, ordered
        if found:
            return found, ordered
    if not tried:
        raise refusal
    near = max(tried, key=lambda ps: sum(p["size"] for p in ps))
    refuse("BLOCKS_NONE_QUALIFIED", f"no layout has every block at {OTHER_FLOOR}px or more (the punchline {renderer.MIN_PUNCH}px) with the "
           "punchline the biggest block; the nearest: " + ", ".join(f"「{'/'.join(p['rows'])}」{p['size']}px{'(punchline)' if p['punch'] else ''}"
                                                                for p in sorted(near, key=lambda p: p["index"])) + "; shorten the words")


def _arrangement(renderer, spec, font, base, background, style, lower_ok):
    """The blocks laid out with the host's face as `lower_ok` says: among the qualified layouts (in order when any is),
    prefer layouts that keep blocks off her head (without crushing the punchline on a heuristic unmeasured hair box when the
    host is centred with no side room), then a bigger punchline, then the least genuine empty background."""
    scene = Scene(renderer, spec, lower_ok)
    blocks = spec["blocks"]
    found, ordered = _qualified_layouts(scene, font, blocks, style, background)
    occupied = [*_faces(scene), *scene.bodies]
    void_cache = {}
    def void_of(ps):
        vkey = tuple((p["x"], p["y"], p["w"], p["h"]) for p in ps)
        res = void_cache.get(vkey)
        if res is None:
            res = round(void_share(scene, occupied, [(x, y, x + w, y + h) for x, y, w, h in vkey]), 2)
            void_cache[vkey] = res
        return res
    if scene.head is not None:
        top_punch = max((_punch_size(ps) or 0) for ps in found)
        def rank_key(ps):
            p_sz = _punch_size(ps) or 0
            crushed = 1 if (scene.head_inferred and top_punch - p_sz > 2 * PUNCH_STEP) else 0
            return (crushed, _heavy_head_count(scene, ps), -(p_sz // PUNCH_STEP),
                    void_of(ps), _head_overlap_ratio(scene, ps), -p_sz,
                    -sum(p["size"] for p in ps))
        best = min(found, key=rank_key)
    else:
        best = min(found, key=lambda ps: (void_of(ps), -(_punch_size(ps) or 0), -sum(p["size"] for p in ps)))
    placements = enlarge(scene, font, blocks, style, background, best, ordered)
    finalized = []
    for k, p in enumerate(placements):
        others = ([(q["index"], (q["x"], q["y"], q["x"] + q["w"], q["y"] + q["h"])) for q in finalized]
                  + [(q["index"], (q["x"], q["y"], q["x"] + q["w"], q["y"] + q["h"])) for q in placements[k + 1:]])
        order_ok = _in_order(p["index"], others) if ordered else None
        finalized.append(_entry(scene, font, background, style, blocks[p["index"]], p["index"], p["tilt"], p["zone"], p,
                                [b for _, b in others], order_ok))
    placements = finalized
    canvas, mask = paint(base, placements, renderer)
    guests = [g for _, g in scene.guests]
    return {"lower_ok": lower_ok, "placements": placements, "canvas": canvas, "mask": mask, "ordered": ordered,
            "void": void_of(placements), "heavy_head": _heavy_head_count(scene, placements),
            "head_overlap": _head_overlap_ratio(scene, placements), "punch": _punch_size(placements) or 0,
            "total": sum(p["size"] for p in placements), "guests": guests}


CLEAR_PUNCH_ENOUGH = 160    # when whole-face-clear already reaches the 160px preferred punch floor, keep face 100% clear


def attempt(renderer, spec, font, base, background, style):
    """Lay the blocks out in one style: first with the host's whole face clear; only when no clear layout reaches
    CLEAR_PUNCH_ENOUGH is mouth-and-chin overlap (`lower_ok`) tried, and it is taken only when it makes the words bigger."""
    reasons = []
    clear = lower = None
    try:
        clear = _arrangement(renderer, spec, font, base, background, style, False)
    except SystemExit as exc:
        reasons.append(str(exc))
    if not (clear and clear["punch"] >= CLEAR_PUNCH_ENOUGH):
        try:
            lower = _arrangement(renderer, spec, font, base, background, style, True)
        except SystemExit as exc:
            reasons.append(str(exc))
    if clear and lower and (lower["punch"] // PUNCH_STEP, lower["total"]) <= (
            clear["punch"] // PUNCH_STEP, clear["total"]):
        lower = None                        # no size gain: the face stays whole
    taken = lower or clear
    if taken is None:
        raise SystemExit(reasons[-1])
    punch = taken["punch"]
    face = renderer.FACE
    audit = face.audit(taken["mask"], spec["face"], taken["guests"], lower_ok=taken["lower_ok"])
    if not audit["ok"]:
        refuse("BLOCKS_FACE_COVERED", json.dumps(audit))
    record = [{**_record(p), "lower_ok": taken["lower_ok"]} for p in taken["placements"]]
    warnings = [f"WARN 「{r['text']}」 {'；'.join(r['flags'])}" for r in record if r["flags"]]
    low = any(not p["contrast_ok"] for p in taken["placements"] if not spec["blocks"][p["index"]].get("color"))
    return {"style": style, "layout": "blocks", "canvas": taken["canvas"], "record": record, "low_contrast": low,
            "warnings": warnings, "overridden": [], "punch": punch, "face_audit": audit,
            "order": {"ordered": taken["ordered"], "void_share": taken["void"],
                      "level": "in_order" if taken["ordered"] else "qualified_not_in_order"},
            "arrangements": {"clear": clear and {k: clear[k] for k in ("punch", "total", "ordered", "void")},
                             "lower_ok": lower and {k: lower[k] for k in ("punch", "total", "ordered", "void")}, "failed": reasons}}


def content_sha256(spec):
    rows = [b["rows"] for b in spec["blocks"]]
    return hashlib.sha256(json.dumps({"blocks": rows, "frame": spec.get("frame")}, ensure_ascii=False).encode()).hexdigest()


def render(renderer, spec, font, recent_style_ids=(), sha=None):
    """(cover RGB, record, selection, the spec as laid out) for a spec with "blocks": render_templated's contract."""
    if "face" not in spec:
        refuse("BLOCKS_INVALID", "spec has no face (the host's face box)")
    check_blocks(spec["blocks"])
    rows = "".join(r for b in spec["blocks"] for r in b["rows"])
    if miss := renderer.missing_glyphs(font, rows):
        refuse("BLOCKS_INVALID", f"the font lacks {''.join(miss)}: reword")
    base = renderer.background(spec)
    background = base.convert("RGB")
    table = renderer.TABLE
    if (forced := spec.get("style_id")) is not None:
        table = {**table, "styles": [s for s in renderer.STYLES if s["style_id"] == forced]}
        recent_style_ids = ()
        if not table["styles"]:
            refuse("BLOCKS_INVALID", f"style_id {forced!r} is not in the style table")
    res, selection = renderer.select_style(table, sha or content_sha256(spec),
                                           lambda style: attempt(renderer, spec, font, base, background, style), recent_style_ids)
    selection.update(actual_layout={"text": "blocks", "rows": "blocks"}, face_audit=res["face_audit"],
                     order=res["order"], arrangements=res["arrangements"])
    selection["cover_layout"] = {"selection": "spec_blocks", "layout": "blocks", "family": "blocks",
                                 "actual_layout": selection["actual_layout"]}
    final = {**spec, "lines": [{"text": r} for b in spec["blocks"] for r in b["rows"]], "layout": "blocks"}
    return res["canvas"].convert("RGB"), res["record"], selection, final


def capacity(renderer, spec, font, style):
    """What each zone holds on its own, for the writer's prompt: the largest stack (rows x characters per row, chars >= 3)
    across rows in (1, 2, 3) that fits at the punchline floor (renderer.MIN_PUNCH) and at the other-block floor, plus
    `by_rows: {str(r): chars}` showing each row count's real character width."""
    big = renderer.MIN_PUNCH
    out = {}
    for lower_ok in (False, True):
        scene = Scene(renderer, spec, lower_ok)
        for zone in scene.zones():
            entry = out.setdefault(zone, {})
            for label, size in (("punch", big), ("other", SIZE_OTHER[0])):
                by_rows = {}
                best_pair = None
                for rows in (1, 2, 3):
                    for chars in range(MAX_ROW_CHARS, 2, -1):
                        ink = ink_of(renderer, font, ["国" * chars] * rows, size, style["stroke"], style["tilt"])
                        w, h = ink[2] - ink[0], ink[3] - ink[1]
                        if w <= scene.x1 - scene.x0 and h <= scene.y1 - scene.y0 and _search(scene, w, h, zone, []):
                            by_rows[str(rows)] = chars
                            if best_pair is None or (rows * chars, chars, rows) > (
                                    best_pair[0] * best_pair[1], best_pair[1], best_pair[0]):
                                best_pair = (rows, chars)
                            break
                best = {"rows": best_pair[0], "chars": best_pair[1], "by_rows": by_rows} if best_pair else None
                entry[f"{label}_{size}px_{'lower_ok' if lower_ok else 'clear'}"] = best
    return out


def replay(renderer, font, spec, record):
    """The blocks painted again from a render's record (the pixel audit of the media-host lane): (canvas RGBA, glyph mask)."""
    placements = []
    for r in record:
        used_font = r.get("font") or font
        layer, ink = block_layer(renderer, used_font, r["rows"], r["size"], r["color"], r["stroke"], r["tilt"])
        if [ink[2] - ink[0], ink[3] - ink[1]] != [r["w"], r["h"]]:
            raise ValueError("PIXEL_AUDIT_GLYPH_MISMATCH")
        placements.append({**r, "font": used_font, "layer": layer, "ink": ink})
    return paint(renderer.background(spec), placements)
