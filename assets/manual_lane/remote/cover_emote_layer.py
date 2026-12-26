"""The official emote as a clean layer (step 6, 70-cover).

The library gives a small transparent original and a redrawn HD picture on a flat backdrop.  Taking the small one's alpha
as the HD picture's mask (the renderer's `mask:`) left two defects the judge kept vetoing (2026-11-21: 19 of 34 emote
candidates): the redraw does not sit exactly where the original did, so backdrop showed inside the mask or the figure was
cut by it; and most originals are cut by their own square frame (an ear, the hair), so pasted inside the canvas the cut
is a straight edge.

Here the HD picture's own edge is used: the backdrop is flooded from where the small original is transparent, in the
backdrop's own main colours, and stops at the sticker's (white) outline; whatever other colours lie outside the outline
(a gradient, a patch of another shade, a corner between the outline and the picture's edge) go with it, so no backdrop is
left beside the figure (2026-12-19: emote 20 kept a navy block and a dark-red area).  The flood only chooses which parts are backdrop (at 512 px); the edge is then decided at the picture's own size (`_edge`):
dark pixels that the flood reaches within a few pixels are backdrop, light ones stay (an outline the flood bit into is
given back), so the edge follows the outer side of the outline without the flood's square steps (2026-12-19: emote 20
had square notches and backdrop slivers).  Light ground the redraw painted into the backdrop (07's white patch behind
the lettering, 18's grey stripe) is backdrop too: white far from the figure and the original's mask by more than an
outline's width.  A flat patch of the backdrop's own colour that the flood could not reach is backdrop too (`_islands`) -- but only where the original is not that colour there:
a pure-black part of the figure itself (a skirt running into the frame, ringed by skin and outline) is black in the
original too, and stays.  A side where the figure runs into the
frame is put on the canvas edge by the layout when it is a real cut and the cover has no other layer beside it (flush_side), and
faded out otherwise, including a floating subject above bottom text.  The work is done once per (pictures, numbers, this code) and reused."""
import hashlib
import math
import json
import os
from collections import Counter, deque

from PIL import Image, ImageChops, ImageFilter

WORK = 512            # the flood runs on a copy this large; the alpha is scaled back to the picture


def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _colour_key(px):
    return (px[0] >> 4, px[1] >> 4, px[2] >> 4)       # 16 levels a channel: a flat backdrop is a handful of keys


def _spread(mask, seeds, passable):
    """Paints (255) into `mask` every pixel 4-connected to a seed through pixels `passable(x, y)` says yes to."""
    pm = mask.load()
    queue = deque(seeds)
    while queue:
        x, y = queue.popleft()
        if pm[x, y] or not passable(x, y):
            continue
        pm[x, y] = 255
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < WORK and 0 <= ny < WORK:
                queue.append((nx, ny))


def _patches(painted, free):
    """The 4-connected patches of `free` pixels that `painted` has not reached."""
    pp = painted.load()
    seen = set()
    for y in range(WORK):
        for x in range(WORK):
            if pp[x, y] or (x, y) in seen or not free(x, y):
                continue
            seen.add((x, y))
            patch, queue = [], deque([(x, y)])
            while queue:
                cx, cy = queue.popleft()
                patch.append((cx, cy))
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < WORK and 0 <= ny < WORK and (nx, ny) not in seen and not pp[nx, ny] and free(nx, ny):
                        seen.add((nx, ny))
                        queue.append((nx, ny))
            yield patch


def _margin(rgb, rules):
    """The flat margin some redraws come with (a white frame, a black strip along the bottom): from each edge inwards, up
    to `emote_margin_max_frac` of the picture, the rows or columns in which one colour fills `emote_margin_flat_frac`."""
    px = rgb.load()
    w, h = rgb.size
    margin = Image.new("L", (w, h), 0)
    pm = margin.load()
    for side in range(4):
        for d in range(round(w * rules["emote_margin_max_frac"])):
            line = ([(x, d) for x in range(w)], [(x, h - 1 - d) for x in range(w)],
                    [(d, y) for y in range(h)], [(w - 1 - d, y) for y in range(h)])[side]
            (flat, count), = Counter(_colour_key(px[p]) for p in line).most_common(1)
            if count < len(line) * rules["emote_margin_flat_frac"]:
                break
            for p in line:              # only the frame's own colour: a figure's outline running into it stays
                if all(abs(a - (b << 4)) < 32 for a, b in zip(px[p], flat)):
                    pm[p] = 255
    return margin


def _flood(px, po, pi, free, keep, light, rules, walled):
    """What is backdrop, as a painted picture (255): the flood from the backdrop's own colours where they lie surely
    outside the figure, through every pixel `free` allows."""
    seeds = [(x, y) for y in range(WORK) for x in range(WORK) if po[x, y] and _colour_key(px[x, y]) in keep]
    flooded = Image.new("L", (WORK, WORK), 0)
    _spread(flooded, [c for c in seeds if free(*c)], free)
    pd = flooded.load()
    # patches the flood could not reach (between the outline and the margin, inside a letter) are backdrop too when the
    # original does not cover them and they are made of the colours the flood has painted; a patch of a few pixels is
    # only where the dilated wall pinched the figure's own dark rim off from the rest of it
    painted = Counter(_colour_key(px[x, y]) for y in range(WORK) for x in range(WORK) if pd[x, y])
    floor = sum(painted.values()) * rules["emote_pocket_palette_min_frac"]
    palette = {(r + dr, g + dg, b + db) for (r, g, b), n in painted.items() if n >= floor
               for dr in (-2, -1, 0, 1, 2) for dg in (-2, -1, 0, 1, 2) for db in (-2, -1, 0, 1, 2)}
    for patch in _patches(flooded, free):
        covered = sum(pi[c] > 0 for c in patch) / len(patch)
        made_of = sum(_colour_key(px[c]) in palette for c in patch) / len(patch)
        if (len(patch) >= rules["emote_pocket_min_px"] and covered < rules["emote_pocket_max_cover"]
                and made_of >= rules["emote_pocket_made_of_frac"]):
            for c in patch:
                pd[c] = 255
    if walled:
        for _ in range(rules["emote_outline_seal_px"]):      # the closed gaps and the outline's soft rim were the backdrop's
            flooded = ImageChops.lighter(flooded, ImageChops.subtract(flooded.filter(ImageFilter.MaxFilter(3)), light))
    return flooded, palette


def _near(mask, radius):
    """`mask` grown by about `radius` pixels, round (a blurred copy, thresholded: no square steps)."""
    return mask.filter(ImageFilter.GaussianBlur(radius / 1.9)).point(lambda v: 255 if v > 8 else 0)


def _parts(mask, step=8):
    """(areas, labels): the 4-connected parts of `mask` (L, 0/255) judged on a copy `step` times smaller; `labels` is that
    copy's list of lists of part numbers (-1 where there is none)."""
    small = mask.resize((mask.size[0] // step, mask.size[1] // step), Image.BOX).point(lambda v: 255 if v >= 128 else 0)
    sw, sh = small.size
    ps = small.load()
    labels = [[-1] * sw for _ in range(sh)]
    areas = []
    for y in range(sh):
        for x in range(sw):
            if ps[x, y] and labels[y][x] < 0:
                labels[y][x] = len(areas)
                queue, n = deque([(x, y)]), 0
                while queue:
                    cx, cy = queue.popleft()
                    n += 1
                    for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                        if 0 <= nx < sw and 0 <= ny < sh and ps[nx, ny] and labels[ny][nx] < 0:
                            labels[ny][nx] = len(areas)
                            queue.append((nx, ny))
                areas.append(n)
    return areas, labels


def _chosen_parts(mask, touching, deep=None, thick=None, min_frac=0.0, step=8):
    """The parts of `mask` (L, 0/255) that touch `touching`, cover at least `min_frac` of the picture, hold some of `deep`
    when it is given and none of `thick` when that is.  (A white tuft inside the figure touches no backdrop; a crevice's
    white lies within an outline's width of the figure on both sides and holds nothing deep; a figure's own light hair is
    thick, a stripe in the redraw's backdrop is not.)"""
    areas, labels = _parts(mask, step)
    sw, sh = len(labels[0]), len(labels)
    touch = touching.resize((sw, sh), Image.BOX).load()
    inner = deep.resize((sw, sh), Image.BOX).load() if deep else None
    wide = thick.resize((sw, sh), Image.BOX).load() if thick else None
    reached = {labels[y][x] for y in range(sh) for x in range(sw) if labels[y][x] >= 0 and touch[x, y]}
    holding = {labels[y][x] for y in range(sh) for x in range(sw) if labels[y][x] >= 0 and (inner is None or inner[x, y])}
    thickset = {labels[y][x] for y in range(sh) for x in range(sw) if labels[y][x] >= 0 and wide is not None and wide[x, y]}
    keep = Image.new("L", (sw, sh), 0)
    pk = keep.load()
    for y in range(sh):
        for x in range(sw):
            part = labels[y][x]
            if part in reached and part in holding and part not in thickset and areas[part] >= min_frac * sw * sh:
                pk[x, y] = 255
    # the parts were chosen on cells; the edge stays the mask's own (a cell wider, so no sub-cell sliver is lost)
    return ImageChops.darker(mask, keep.filter(ImageFilter.MaxFilter(3)).resize(mask.size, Image.NEAREST))


def _islands(rgb, removed, original, rules):
    """Backdrop the flood left in (L, 255 = backdrop): the connected patches of the backdrop's own flat colour (every
    channel within `emote_island_tol` of the colour most of `removed` has) that touch the picture's frame, are at least
    `emote_island_min_frac` of it, and are walled in by light pixels only (the outline, the paper): at least
    `emote_island_light_frac` of the ring 5-6 pixels outside the patch (leaving out what is already backdrop) is light.  The flood cannot get into such a patch
    through the sticker's outline, and the original's mask covers it where the redraw does not sit as the original did,
    so neither the pocket rule nor the mask lets it go.  The figure's own ink is the same pure black but is never walled
    in by light: one side of every line is the fill it outlines (the dark navy of an ear).  When `removed` is not mostly
    one flat colour (a gradient backdrop) there is no backdrop colour to go by: nothing is taken.

    A patch the figure itself is made of (a pure-black skirt that runs into the frame, outlined in white and skin) passes
    all of that.  What tells it from backdrop is the original: the redraw painted the backdrop's colour where the original
    had picture, so a patch is backdrop only when the original (`original`, RGBA at its own size) is not that colour
    there: fewer than `emote_island_own_frac` of its pixels are opaque in the original and within `emote_island_orig_tol`
    of the patch's colour in every channel."""
    w, h = rgb.size
    px, pr = rgb.load(), removed.load()
    sample = [(x, y) for y in range(0, h, 4) for x in range(0, w, 4) if pr[x, y]]
    seen = Counter(tuple(c >> 3 for c in px[x, y]) for x, y in sample)
    result = Image.new("L", (w, h), 0)
    if not seen:
        return result
    (key, count), = seen.most_common(1)
    if count < len(sample) * rules["emote_island_flat_frac"]:
        return result
    members = [px[x, y] for x, y in sample if tuple(c >> 3 for c in px[x, y]) == key]
    colour = [sum(m[i] for m in members) // len(members) for i in range(3)]
    flat = Image.new("L", (w, h), 255)
    for channel, level in zip(rgb.split(), colour):
        near = ImageChops.difference(channel, Image.new("L", (w, h), level)).point(lambda v: 255 if v <= rules["emote_island_tol"] else 0)
        flat = ImageChops.darker(flat, near)
    left = bytearray(ImageChops.subtract(flat, removed).tobytes())
    red, green, blue = rgb.split()
    light = ImageChops.darker(red, ImageChops.darker(green, blue)).point(lambda v: 255 if v >= rules["emote_outline_min_level"] else 0)
    rim, floor = rules["emote_island_rim_px"], rules["emote_island_min_frac"] * w * h
    orig_tol = rules["emote_island_orig_tol"]
    was = original.resize((w, h), Image.BILINEAR).load()
    pres = result.load()
    for start in [i for i, v in enumerate(left) if v]:
        if not left[start]:
            continue
        patch, queue, left[start] = [], deque([start]), 0
        while queue:
            i = queue.popleft()
            patch.append(i)
            x, y = i % w, i // w
            for n, ok in ((i - 1, x > 0), (i + 1, x < w - 1), (i - w, y > 0), (i + w, y < h - 1)):
                if ok and left[n]:
                    left[n] = 0
                    queue.append(n)
        if len(patch) < floor or not any(i % w < rim or i % w >= w - rim or i // w < rim or i // w >= h - rim for i in patch):
            continue
        mark = Image.new("L", (w, h), 0)
        pm = mark.load()
        for i in patch:
            pm[i % w, i // w] = 255
        ring = ImageChops.subtract(ImageChops.subtract(mark.filter(ImageFilter.MaxFilter(13)), mark.filter(ImageFilter.MaxFilter(9))), removed)
        total = ring.histogram()[255]
        if not (total and ImageChops.darker(ring, light).histogram()[255] >= total * rules["emote_island_light_frac"]):
            continue
        own = sum(1 for i in patch if was[i % w, i // w][3] >= 128
                  and all(abs(a - b) <= orig_tol for a, b in zip(was[i % w, i // w], px[i % w, i // w])))
        if own < len(patch) * rules["emote_island_own_frac"]:
            for i in patch:
                pres[i % w, i // w] = 255
    # the patch's soft edge (the outline's anti-aliasing against the black) goes with it, the light outline itself does not
    dark = ImageChops.darker(ImageChops.darker(red, green), blue).point(lambda v: 255 if v < rules["emote_edge_min_level"] else 0)
    return ImageChops.darker(result.filter(ImageFilter.MaxFilter(7)), dark)


def _edge(hd, original, flooded, palette, rules):
    """The cut-out's alpha at the picture's own size.  The flood only decides which parts are backdrop, at WORK pixels
    and through square filters; this puts its edge where the picture has it: the sticker's outline is the figure's
    outer edge, so the backdrop is every non-light pixel that touches the flood within a few pixels, and every light
    pixel the flood took stays the figure's (an outline it had bitten into).  Light ground far from anything the
    figure is made of is backdrop too: farther than an outline is wide from the original's alpha and from every
    non-light pixel of the figure (the redraw's backdrop, white round a lettering that the original only outlined)."""
    w, h = hd.size
    rgb = hd.convert("RGB")
    red, green, blue = rgb.split()
    dark = ImageChops.darker(ImageChops.darker(red, green), blue).point(
        lambda v: 255 if v < rules["emote_edge_min_level"] else 0)
    light = ImageChops.invert(dark)
    margin = _margin(rgb, rules)
    frame = ImageChops.lighter(margin, ImageChops.darker(light, _near(margin, rules["emote_frame_rim_px"])))
    backdrop = ImageChops.lighter(flooded.resize((w, h), Image.BILINEAR).point(lambda v: 255 if v >= 128 else 0), frame)
    # backdrop colours pinned between the outline and the frame, where the flood's wall left no room to go
    small = rgb.resize((WORK, WORK), Image.LANCZOS)
    ps = small.load()
    coloured = Image.new("L", (WORK, WORK), 0)
    pc = coloured.load()
    for y in range(WORK):
        for x in range(WORK):
            if _colour_key(ps[x, y]) in palette:
                pc[x, y] = 255
    coloured = coloured.resize((w, h), Image.BILINEAR).point(lambda v: 255 if v >= 128 else 0)
    reach = round(w * rules["emote_edge_reach_frac"])
    free = ImageChops.darker(dark, _near(backdrop, reach))
    found = ImageChops.darker(ImageChops.lighter(backdrop, ImageChops.darker(coloured, _near(frame, reach))), free)
    for _ in range(reach):
        found = ImageChops.darker(found.filter(ImageFilter.MaxFilter(3)), free)
    figure_ink = ImageChops.subtract(dark, found)
    held = ImageChops.lighter(figure_ink, original.getchannel("A").resize((w, h), Image.LANCZOS).point(lambda v: 255 if v > 128 else 0))
    width = w * rules["emote_outline_width_frac"]
    white = ImageChops.darker(red, ImageChops.darker(green, blue)).point(
        lambda v: 255 if v >= rules["emote_outline_min_level"] else 0)
    spread = ImageChops.subtract(ImageChops.lighter(red, ImageChops.lighter(green, blue)),
                                 ImageChops.darker(red, ImageChops.darker(green, blue))).point(
        lambda v: 255 if v <= rules["emote_ground_neutral_max"] else 0)
    plain = ImageChops.darker(light, spread)                    # light and without colour: white, grey; not cream or pale blue
    touch = rules["emote_ground_touch_px"]

    def beyond(kind, factor=1):                                 # `kind` farther than `factor` outline widths from the figure
        return ImageChops.subtract(ImageChops.subtract(kind, _near(held, width * factor)), frame)
    against = _near(ImageChops.lighter(found, frame), touch)
    # white: a big patch against the backdrop; light grey and white: a stripe (thinner than `emote_ground_thin_frac` of
    # the picture's width) against it that reaches farther than two outline widths from the figure
    stripe = beyond(plain)
    solid = ImageChops.invert(_near(ImageChops.invert(stripe), w * rules["emote_ground_thin_frac"]))
    ground = ImageChops.lighter(
        _chosen_parts(beyond(white), against, min_frac=rules["emote_ground_min_frac"]),
        _chosen_parts(stripe, against, beyond(plain, rules["emote_ground_deep_factor"]), solid))
    removed = ImageChops.lighter(ImageChops.lighter(found, ground), frame)
    return ImageChops.invert(ImageChops.lighter(removed, _islands(rgb, removed, original, rules)))


def backdrop_alpha(hd, original, rules):
    """The HD picture's alpha (L, hd's size): everything the backdrop flood does not reach.  Returns (alpha, facts);
    alpha is None when the picture has no backdrop to read or every flood ate into the figure.

    The sticker's own outline is light (white).  Where the backdrop is not light, the outline is a wall: the flood runs
    from the backdrop's main colours through every other colour (a gradient, a patch of another shade) and stops at the
    outline, so no backdrop colour has to be listed.  A wall leaks when the outline is broken (a spill, a part drawn over
    it) and then eats the figure, so the same tries are made once more keeping to the backdrop's main colours, which is also
    all there is to go by where the backdrop itself is light."""
    w, h = hd.size
    rgb = hd.convert("RGB").resize((WORK, WORK), Image.LANCZOS)
    inside = original.getchannel("A").resize((WORK, WORK), Image.LANCZOS).point(lambda v: 255 if v > 128 else 0)
    grow = 2 * round(WORK * rules["emote_seed_margin_frac"]) + 1
    outside = inside.filter(ImageFilter.MaxFilter(grow)).point(lambda v: 255 - v)       # surely not the figure
    red, green, blue = rgb.split()
    light = ImageChops.darker(ImageChops.darker(red, green), blue).point(
        lambda v: 255 if v >= rules["emote_outline_min_level"] else 0)
    margin = _margin(rgb, rules)
    px, po, pi, pm, pl = rgb.load(), outside.load(), inside.load(), margin.load(), light.load()
    counts = Counter(_colour_key(px[x, y]) for y in range(WORK) for x in range(WORK) if po[x, y])
    total = sum(counts.values())
    if total < WORK * WORK * rules["emote_backdrop_min_frac"]:
        return None, {"backdrop": "too little of the picture is outside the original"}
    # the backdrop is itself white (nothing tells it from the outline) when most of what is left outside the margin is
    ground = [(x, y) for y in range(WORK) for x in range(WORK) if po[x, y] and not pm[x, y]]
    light_ground = sum(pl[c] > 0 for c in ground) * 2 > len(ground)
    seal = rules["emote_outline_seal_px"]
    # the outline, closed where it is broken a few pixels wide, and the margin
    wall = ImageChops.lighter(light.filter(ImageFilter.MaxFilter(2 * seal + 1)), margin).load()
    was = 1 - inside.histogram()[0] / (WORK * WORK)
    tried = []
    # the most thorough reading of "backdrop colour" first; one that eats into the figure (a redraw whose figure spills
    # past the original puts figure colours outside it) is dropped for the next, stricter one
    for walled in (False,) if light_ground else (True, False):
        for share, spread in rules["emote_backdrop_tries"]:
            main = [key for key, n in counts.items() if n >= total * share]
            near = range(-spread, spread + 1)
            keep = {(r + dr, g + dg, b + db) for r, g, b in main for dr in near for dg in near for db in near}

            def free(x, y):            # where the flood may go: anything but the wall; or only the backdrop's colours
                return not wall[x, y] if walled else _colour_key(px[x, y]) in keep

            flooded, palette = _flood(px, po, pi, free, keep, light, rules, walled)
            alpha = ImageChops.subtract(flooded.point(lambda v: 255 - v).filter(ImageFilter.MinFilter(3)), margin)
            edge = alpha.load()             # still a rectangle, or nothing painted: the backdrop was not this colour
            boxed = flooded.getbbox() is None or all(
                sum(edge[x, y] > 0 for x, y in line) >= WORK * rules["emote_boxed_side_frac"] for line in (
                    [(0, y) for y in range(WORK)], [(WORK - 1, y) for y in range(WORK)], [(x, 0) for x in range(WORK)]))
            kept = 1 - alpha.histogram()[0] / (WORK * WORK)
            tried.append({"walled": walled, "share": share, "spread": spread, "figure_frac": round(kept, 3), "boxed": boxed})
            if kept >= was * rules["emote_keep_min_ratio"] and not boxed:
                alpha = (alpha.resize((w, h), Image.LANCZOS) if light_ground else _edge(hd, original, flooded, palette, rules))
                alpha = alpha.filter(ImageFilter.GaussianBlur(1.2)).point(lambda v: 0 if v < 70 else 255 if v > 190 else v)
                return alpha, {"original_frac": round(was, 3), "tried": tried}
    return None, {"original_frac": round(was, 3), "tried": tried, "backdrop": "every flood ate into the figure or removed nothing"}


def cut_sides(alpha, rules):
    """The sides (L, R, T) where the figure runs into the picture's frame: the share of that border that is opaque."""
    w, h = alpha.size
    px = alpha.load()
    share = {"L": sum(px[0, y] > 128 for y in range(h)) / h, "R": sum(px[w - 1, y] > 128 for y in range(h)) / h,
             "T": sum(px[x, 0] > 128 for x in range(w)) / w}
    return {side: round(v, 3) for side, v in share.items() if v >= rules["emote_cut_side_min_frac"]}


def faded(alpha, sides, rules):
    """`alpha` with a ramp from 0 at each cut side to full at `emote_fade_frac` of the picture in."""
    w, h = alpha.size
    ramp = Image.new("L", (w, h), 255)
    pr = ramp.load()
    for side in sides:
        d = max(1, round((w if side in ("L", "R") else h) * rules["emote_fade_frac"]))
        for i in range(d):
            value = round(255 * i / d)
            if side in ("L", "R"):
                x = i if side == "L" else w - 1 - i
                for y in range(h):
                    pr[x, y] = min(pr[x, y], value)
            else:
                y = h - 1 - i if side == "B" else i
                for x in range(w):
                    pr[x, y] = min(pr[x, y], value)
    return ImageChops.multiply(alpha, ramp)


def read(hd_path, mask_path, out_dir, rules):
    """The emote's alpha at the HD picture's own edge, before any fade, as a file, with what was found: (path, facts).
    Worked out once per (pictures, numbers, this code); facts["cut_sides"] are the sides where the figure runs into the frame."""
    numbers = {k: rules[k] for k in sorted(rules) if k.startswith("emote_")}
    key = hashlib.sha256(json.dumps([_sha(hd_path), _sha(mask_path), numbers, _sha(__file__)], sort_keys=True).encode()).hexdigest()[:16]
    out = os.path.join(out_dir, f"emote-alpha-{key}.png")
    if os.path.exists(out) and os.path.exists(out + ".json"):
        with open(out + ".json", encoding="utf-8") as fh:
            return out, dict(json.load(fh), reused=True)
    hd = Image.open(hd_path).convert("RGB")
    original = Image.open(mask_path).convert("RGBA")
    alpha, facts = backdrop_alpha(hd, original, rules)
    if alpha is None:                    # no backdrop to read: the original's alpha, as before
        alpha = original.getchannel("A").resize(hd.size, Image.LANCZOS).filter(ImageFilter.GaussianBlur(1.2)).point(
            lambda v: 0 if v < 70 else 255 if v > 190 else v)
    facts["cut_sides"] = cut_sides(alpha, rules)
    alpha.save(out + ".tmp.png")
    os.replace(out + ".tmp.png", out)
    with open(out + ".json", "w", encoding="utf-8") as fh:
        json.dump(facts, fh, ensure_ascii=False)
    return out, facts


def flush_side(sides, rules):
    """The side (L or R) to put on the canvas edge: where the frame cuts the figure most, when that is a real cut (an ear,
    half the hair) and not a strand.  A cut that lies on the canvas edge is no cut at all; a fade inside the canvas
    still reads as one (2026-11-21: emote 05's cut ear, faded, was vetoed by three readings of three)."""
    lateral = {side: share for side, share in sides.items() if side in ("L", "R") and share >= rules["emote_flush_min_frac"]}
    return max(lateral, key=lambda side: lateral[side]) if lateral else None


def layer_for(hd_path, mask_path, out_dir, rules, may_flush=False, *, floating=False):
    """The emote as an RGBA picture of the HD picture's size, ready for the renderer's `alpha` cut-out: (path, side,
    facts).  `side` is the cut side the layout must put on the canvas edge (None: none, or `may_flush` is false because
    the cover has another layer beside it); every other cut side is faded."""
    alpha_path, facts = read(hd_path, mask_path, out_dir, rules)
    sides = facts["cut_sides"]
    side = flush_side(sides, rules) if may_flush else None
    fade = sorted(s for s in sides if s != side)
    if floating:
        fade.append("B")   # a bottom-text template exposes the cut edge that otherwise meets the canvas
    out = alpha_path.replace("emote-alpha-", "emote-layer-")[:-4] + f"-fade{''.join(fade) or '0'}.png"
    if not os.path.exists(out):
        alpha = Image.open(alpha_path).convert("L")
        layer = Image.open(hd_path).convert("RGBA")
        layer.putalpha(faded(alpha, fade, rules) if fade else alpha)
        layer.save(out + ".tmp.png")
        os.replace(out + ".tmp.png", out)
    return out, side, facts


def subject(run, source, emote, layer, painted, flush, face, text, place_face):
    """Make a single official emote the subject. Measure its own face and reserve the whole drawing, lettering included."""
    import cover_side
    import cover_pack_guests as pack

    layout = text["layout"]
    if (not run.job.get("solo_host") or not run.job["brief"].get("mood") or run.game_screen or run.guest_boxes
            or run.job.get("fans_emote") or run.job.get("peers") or run.job.get("needed_on_cover")
            or layout not in ("left", "right", "top", "bottom") or (run.column.template or {}).get("_recrop")):
        return None
    sidebar = layout in ("left", "right")
    if sidebar and flush and (flush == "R") != (layout == "left"):
        return None
    with Image.open(run.frame) as frame:
        crop = cover_side.emote_window(run, source, *frame.size)
    if not crop:
        return None
    if layout == "bottom":
        layer, flush, _ = layer_for(emote["hd"], emote["mask"], run.out, run.rules, True, floating=True)
        painted = pack.painted_box(layer, "alpha", None, run.renderer)
    width, height = painted[2] - painted[0], painted[3] - painted[1]
    if not (painted[0] <= face[0] < face[2] <= painted[2] and painted[1] <= face[1] < face[3] <= painted[3]):
        return None
    W, H = run.renderer.W, run.renderer.H
    # Keep all the baked text. Use the measured face floor to leave the rest of the canvas for the title.
    h = math.ceil(run.floor_px * height / (face[3] - face[1]))
    if h > H or round(width * h / height) > W:
        return None
    w = round(width * h / height)
    x = (W - w) // 2 if not sidebar and not flush else W - w if flush == "R" or layout == "left" else 0
    y = 0 if layout == "bottom" else H - h
    sticker = {"src": layer, "crop": painted, "cutout": "alpha", "x": x, "y": y, "h": h, "outline": 0}
    measured = place_face(sticker, painted, face, run.renderer)
    if measured[3] - measured[1] < run.floor_px:
        return None
    area = [x, y, x + w, y + h]
    pad = run.renderer.TEXT_PIXEL_PAD
    keep = [[max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad)]]
    if sidebar:
        # The renderer starts at the top of a free zone. Align short lines with the face so that
        # the actual ink is beside the face rather than entirely above it.
        start = measured[1] - (run.need_top() or H) // 2
        if start > 0:
            keep.append([0, 0, W, start])
    spec = {"id": "emote", "frame": run.frame, "crop": crop, "stickers": [sticker], "subdue_frame": False,
            "blur_src": [], "blur": [], "face": measured, "keep": keep, "emote_subject": area, "free_text_zones": True, **text}
    run.plans["emote"] = {"mode": "subject", "crop": crop, "layer_xy": area[:2], "width": w, "layer_h": h, "face": measured}
    ref = {"kind": "layer", "origin": "emote_subject", "src": layer, "crop": painted, "face": face}
    note = f"官方表情包 {emote['id']}（{emote['label']}）作主体，背景取本片截图里没有人物的区域"
    return "emote", spec, note, emote["id"], ref, None
