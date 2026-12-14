"""The collaboration split screen (pack_layout "split", templates panels-top / panels-bottom / panels-diagonal): one panel
per person, left to right, all the same width, every face the SAME height and the same top, each in the middle of its
panel.  The host's panel is her live frame (or her official picture when the frame has no live model); a guest's panel
is her verified pack picture standing on this clip's own live frame, blurred.

Why it is back (U608 行政 2026-12-03): the owner's blind rating of 2026-11-30 gave every one of our split-screen
collaboration covers (1627860, 397290, 1493180, 1254550, 1696920) a good composition; what he rated bad were the
single-host colour side panels, a gradient ground behind a sticker and a chin cut off.  2026-11-30 (2dd6ed965) removed
the split screen with those; its replacement, small round portraits over the game screen, was a regression
(1627860 / 397290: 「人物不再是画面主体」).  REQUIREMENTS §6: 「人物占主体」，「联动带上嘉宾，同等地位同大」.  The gradient
grounds the old split screen painted behind a guest are not brought back: her ground is the clip's own frame, blurred
(the peers' 「直接拿一个截图当背景」, owner 2026-11-30).

A picture is only scaled, placed and cut by its panel's edges: nothing is drawn or edited.  Numbers (`plan`) and pixels
(`paint`) are apart; `cover` is what cover_pack_guests.cover calls for this layout."""
import math
import os

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

import cover_text_fit as text_fit
from cover_face_crop import CHEST, protect

FRAME_W, FRAME_H = 1920, 1080
FACE_MARGIN = 30     # px a face keeps from each side of its panel (the hair beside it may be cut by the panel, the face not)
FADE = 90            # px over which a frame fades into its own blurred rows above or below it (a hard edge reads as pasted)
GROUND_BLUR = 36     # px: a guest's ground is the clip's frame this blurred, so nothing in it reads as a second picture
GROUND_DIM = 0.78    # and this much darker, so the guest in front of it stands out


def shapes(n, slant):
    """The n panels' corners, left to right: equal widths at mid height, the dividers leaning `slant` px each way."""
    def edge(x, lean):
        return x + lean if 0 < x < FRAME_W else x
    cuts = [round(i * FRAME_W / n) for i in range(n + 1)]
    return [[(edge(a, slant), 0), (edge(b, slant), 0), (edge(b, -slant), FRAME_H), (edge(a, -slant), FRAME_H)]
            for a, b in zip(cuts, cuts[1:], strict=False)]


def span(shape, y):
    """The panel's left and right x at canvas row y."""
    t = y / FRAME_H
    return shape[0][0] + (shape[3][0] - shape[0][0]) * t, shape[1][0] + (shape[2][0] - shape[1][0]) * t


def plan(people, rules, top_min, bottom_room=None, face_frac=None):
    """Where everyone stands.  `people`, left to right: {name, kind: "frame" | "layer", face, and for a layer `fig`
    (the figure's box in its picture) and `cut_bottom` (the picture's bottom edge cuts the figure, so it has to leave
    through the canvas's bottom)}.  `top_min`: the face top the lines above need.  Returns {shapes, face_px, face_top,
    places: {name: {scale, dx, dy, face}}}: a picture pixel (x, y) lands on the canvas at (dx + x * scale, dy + y *
    scale).  The face height is the template's, or the host's own height in a live frame when that is larger, as far as
    every panel is wide enough for it and the canvas's bottom leaves room.  Raises ValueError when the height falls
    under the 25 % floor (everyone on the cover is a protagonist), a frame no longer covers its panel from side to side,
    or the frame's edge keeps the host's face out of her panel.  `bottom_room` (panels-bottom, panels-diagonal): the
    faces stand from `top_min` down and leave that many px under their chests for the words."""
    panels = shapes(len(people), rules["panel_slant_px"])
    fits = [(min(b - a for a, b in (span(shape, top_min), span(shape, FRAME_H))) - 2 * FACE_MARGIN)
            * (p["face"][3] - p["face"][1]) / (p["face"][2] - p["face"][0]) for p, shape in zip(people, panels, strict=True)]
    frames = [p for p in people if p["kind"] == "frame"]
    target = (face_frac or rules["face_target_frac"]) * FRAME_H
    if bottom_room is None:
        size = min(max([target, *[p["face"][3] - p["face"][1] for p in frames]]),
                   (FRAME_H - top_min) / (1 + rules["chin_margin_frac"]), *fits)
    else:
        # the words stay off everyone's face down to the chest (cover_face_crop.protect), so the band starts that far
        # under the faces
        size = min(target, (FRAME_H - bottom_room - top_min) / (1 + CHEST), *fits)
    if size < rules["face_floor_frac"] * FRAME_H:
        raise ValueError("PANEL_FACE_UNDER_FLOOR")
    top = min(top_min, math.floor(FRAME_H - size * (1 + rules["chin_margin_frac"])))
    for person in frames if bottom_room is None else ():   # her frame stands on the panel's bottom: its bottom edge
        clean = person.get("clean") or (0, 0, FRAME_W, FRAME_H)                  # bounds how high her face can be;
        scale = size / (person["face"][3] - person["face"][1])                   # everyone stands level with her
        top = max(top, math.ceil(FRAME_H - (clean[3] - person["face"][1]) * scale))
    places = {}
    for person, shape in zip(people, panels, strict=True):
        face = person["face"]
        scale = size / (face[3] - face[1])
        left, right = span(shape, top + size / 2)
        dx, dy = (left + right) / 2 - (face[0] + face[2]) / 2 * scale, top - face[1] * scale
        clean = person.get("clean")
        if person["kind"] == "frame":      # her frame (or clean crop) covers the panel from side to side
            cx0, cy0, cx1, cy1 = clean or (0, 0, person.get("w", FRAME_W), person.get("h", FRAME_H))
            low, high = min(x for x, _ in shape), max(x for x, _ in shape)
            if (cx1 - cx0) * scale < high - low:
                raise ValueError("PANEL_FRAME_TOO_SMALL_FOR_PANEL")
            dx = min(max(dx, high - cx1 * scale), low - cx0 * scale)
            if bottom_room is None:
                dy = max(dy, FRAME_H - cy1 * scale)
                if round(dy + face[3] * scale) > FRAME_H + 1:
                    raise ValueError("PANEL_HOST_FACE_OUTSIDE_FRAME_REACH")
        elif person.get("cut_bottom") and dy + person["fig"][3] * scale < FRAME_H:
            raise ValueError("PANEL_FIGURE_ENDS_ABOVE_FRAME_BOTTOM")      # her picture's own bottom cut would show
        placed = [round(dx + face[0] * scale), round(dy + face[1] * scale), round(dx + face[2] * scale), round(dy + face[3] * scale)]
        if placed[0] < left + FACE_MARGIN - 1 or placed[2] > right - FACE_MARGIN + 1 or placed[1] < 0 or placed[3] > FRAME_H + 1:
            raise ValueError("PANEL_HOST_FACE_OUTSIDE_FRAME_REACH")       # the frame's side edge keeps her out of the middle
        places[person["name"]] = {"scale": scale, "dx": round(dx), "dy": round(dy), "face": placed,
                                  **({"clean": list(clean)} if clean else {})}
    return {"shapes": panels, "face_px": round(size), "face_top": top, "places": places, "bottom_room": bottom_room}


def _blurred(picture, boxes, scale):
    """The renderer's own blur of a frame's boxes (chat column, overlays), in the frame's pixels."""
    for x0, y0, x1, y1 in boxes:
        mask = Image.new("L", picture.size, 0)
        ImageDraw.Draw(mask).rectangle((x0, y0, x1, y1), fill=255)
        picture = Image.composite(picture.filter(ImageFilter.GaussianBlur(22 / scale)), picture,
                                  mask.filter(ImageFilter.GaussianBlur(30 / scale)))
    return picture


def host_free_window(size, crop, host):
    """Largest 16:9 source window outside the live host, for a guest's blurred ground."""
    width, height = size
    x, y, w = crop or (0, 0, width)
    bounds = (x, y, min(width, x + w), min(height, y + round(w * FRAME_H / FRAME_W)))
    x0, y0, x1, y1 = bounds
    candidates = [(x0, y0, min(x1, host[0]), y1), (max(x0, host[2]), y0, x1, y1),
                  (x0, y0, x1, min(y1, host[1])), (x0, max(y0, host[3]), x1, y1)]
    windows = []
    for left, top, right, bottom in candidates:
        span = min(right - left, math.floor((bottom - top) * FRAME_W / FRAME_H))
        if span >= 2:
            h = round(span * FRAME_H / FRAME_W)
            windows.append([round((left + right - span) / 2), round((top + bottom - h) / 2), span])
    return max(windows, key=lambda window: window[2]) if windows else None


def ground(frame, blur, crop=None, *, blur_ground=True):
    """A guest's ground: the clip's own frame filling the canvas, its overlays blurred, then all of it blurred and dimmed."""
    with Image.open(frame) as im:
        picture = _blurred(im.convert("RGB"), blur or [], 1.0)
    if crop:
        x, y, width = crop
        picture = picture.crop((x, y, x + width, y + round(width * FRAME_H / FRAME_W)))
        picture = picture.resize((FRAME_W, FRAME_H), Image.LANCZOS)
    else:
        scale = max(FRAME_W / picture.width, FRAME_H / picture.height)
        picture = picture.resize((math.ceil(picture.width * scale), math.ceil(picture.height * scale)), Image.LANCZOS)
        left, top = (picture.width - FRAME_W) // 2, (picture.height - FRAME_H) // 2
        picture = picture.crop((left, top, left + FRAME_W, top + FRAME_H))
    if blur_ground:
        picture = picture.filter(ImageFilter.GaussianBlur(GROUND_BLUR))
    return ImageEnhance.Brightness(picture).enhance(GROUND_DIM)


def background_recrop(run, template):
    """Plan the same live-frame retry for the blurred guest panels without asking a model."""
    from cover_side import frame_window, others, plan, read_frame_spec

    if not template.get("_recrop") or not run.job.get("screenshot_spec"):
        return None
    source = read_frame_spec(run.job)
    head = getattr(run, "_frame_head", (None, None))
    face = getattr(run, "_background_face", None) or head[0] or next(iter(source.get("face_src") or []), None)
    if not face:
        return None
    top = head[1] if len(head) > 1 and head[1] is not None else 0
    keep = [*(source.get("keep") or []), *(run.job.get("guest_boxes") or [])]
    with Image.open(run.frame) as image:
        made, _ = plan(face, top, keep, run.rules, template, *image.size)
    if not made:
        return None
    source["frame"] = run.frame
    return frame_window(source, made["crop"], face, top, run.rules, keep, avoid_people=others(run.job, keep))


def _frame_panel(person, place, renderer, blur, host_region=None):
    """Her live frame placed as `place` says, its blurred top (or bottom) rows carried on where the frame ends."""
    scale, dx, dy = place["scale"], place["dx"], place["dy"]
    if host_region:
        from cover_side import exclude_blur
        blur = exclude_blur(blur or [], host_region, 30 / scale)
    with Image.open(person["src"]) as im:
        picture = im.convert("RGB")
    clean = place.get("clean") or person.get("clean")
    cx0, cy0, cx1, cy1 = clean or (0, 0, picture.width, picture.height)
    if clean:                      # crop BEFORE blur so pixels outside `clean` never bleed inward
        picture = picture.crop((cx0, cy0, cx1, cy1))
        boxes = [[b[0] - cx0, b[1] - cy0, b[2] - cx0, b[3] - cy0] for b in blur or []]
        boxes = [b for b in boxes if b[0] < picture.width and b[2] > 0 and b[1] < picture.height and b[3] > 0]
    else:
        boxes = blur or []
    picture = _blurred(picture, boxes, scale)
    x0, y0 = max(0, math.floor(-dx / scale - cx0)), max(0, math.floor(-dy / scale - cy0))
    x1 = min(picture.width, math.ceil((FRAME_W - dx) / scale - cx0))
    y1 = min(picture.height, math.ceil((FRAME_H - dy) / scale - cy0))
    part = picture.crop((x0, y0, x1, y1)).resize((max(1, round((x1 - x0) * scale)), max(1, round((y1 - y0) * scale))), Image.LANCZOS)
    part = ImageEnhance.Color(part).enhance(renderer.FRAME_SATURATION)
    fade = Image.new("L", part.size, 255)
    top_y, left_x = round(dy + (cy0 + y0) * scale), round(dx + (cx0 + x0) * scale)
    content = Image.new("RGB", (FRAME_W, FRAME_H))
    if top_y > 0:          # her face stands lower than her frame's top allows: above it, the frame's own top rows blurred
        reach = min(FADE, part.height)
        above = part.crop((0, 0, part.width, reach)).resize((part.width, top_y + reach)).filter(ImageFilter.GaussianBlur(40))
        content.paste(above, (left_x, 0))
        fade.paste(Image.linear_gradient("L").resize((part.width, reach)), (0, 0))
    if host_region:
        protected = [round((dx + host_region[i] * scale - left_x) if i % 2 == 0 else
                           (dy + host_region[i] * scale - top_y)) for i in range(4)]
        ImageDraw.Draw(fade).rectangle(protected, fill=255)
    content.paste(part, (left_x, top_y), fade)
    low = top_y + part.height
    if low < FRAME_H:      # the frame ends above the canvas's bottom: its own bottom rows, blurred, go on under the words
        reach = min(FADE, part.height)
        tail = part.crop((0, part.height - reach, part.width, part.height)).resize((part.width, FRAME_H - low + reach))
        mask = Image.new("L", tail.size, 255)
        mask.paste(Image.linear_gradient("L").resize((part.width, reach)), (0, 0))
        if host_region:
            protected = [round((dx + host_region[i] * scale - left_x) if i % 2 == 0 else
                               (dy + host_region[i] * scale - (low - reach))) for i in range(4)]
            ImageDraw.Draw(mask).rectangle(protected, fill=0)
        content.paste(tail.filter(ImageFilter.GaussianBlur(40)), (left_x, low - reach), mask)
    return content


def sticker(person, place, tight):
    """A layer person as the renderer's paste_sticker takes her: the figure from its top down to where it leaves the
    canvas, no outline (her panel's edges and the canvas's bottom cut her; a rim there would draw the cut)."""
    fig, scale = person["fig"], place["scale"]
    bottom = min(fig[3], math.ceil((FRAME_H - place["dy"]) / scale) + 1)
    crop = tight(person["src"], person["cutout"], [fig[0], fig[1], fig[2], bottom])
    return {"src": person["src"], "cutout": person["cutout"], "crop": crop, "outline": 0,
            "h": round((crop[3] - crop[1]) * scale), "x": round(place["dx"] + crop[0] * scale), "y": round(place["dy"] + crop[1] * scale)}


def paint(people, made, renderer, stickers, frame, blur, rules, out_path, background_crop=None, host_region=None,
          blur_ground=True):
    """Write the split screen to `out_path`.  `stickers`: {name: sticker} for the layer people; `frame`: the clip's live
    frame (every layer person's ground); `blur`: the boxes of the live frame to blur (frame pixels)."""
    canvas = Image.new("RGB", (FRAME_W, FRAME_H))
    backdrop = None
    for person, shape in zip(people, made["shapes"], strict=True):
        if person["kind"] == "frame":
            content = _frame_panel(person, made["places"][person["name"]], renderer, blur, host_region)
        else:
            backdrop = backdrop or ground(frame, blur, background_crop, blur_ground=blur_ground)
            layer = backdrop.convert("RGBA")
            renderer.paste_sticker(layer, stickers[person["name"]])
            content = layer.convert("RGB")
        mask = Image.new("L", (FRAME_W, FRAME_H), 0)
        ImageDraw.Draw(mask).polygon(shape, fill=255)
        canvas.paste(content, (0, 0), mask)
    draw = ImageDraw.Draw(canvas)
    for shape in made["shapes"][:-1]:
        draw.line([shape[1], shape[2]], fill=(255, 255, 255), width=rules["panel_rule_px"])
    canvas.save(out_path)


def visible_ground_faces(run, route, people, made, stickers, crop=None, *, boxes=None, suffix="ground-face"):
    """Keep only the portions of source faces actually visible through the guest panels and their foreground."""
    from cover_side import read_frame_spec

    source = read_frame_spec(run.job) if run.job.get("screenshot_spec") else {}
    if boxes is None:
        boxes = list(source.get("face_src") or [])
        located = getattr(run, "_background_face", None) or getattr(run, "_frame_head", (None,))[0]
        if located and located not in boxes:
            boxes.append(located)
    if not boxes:
        return []
    with Image.open(run.frame) as source:
        sw, sh = source.size
    if crop:
        scale = FRAME_W / crop[2]
        left, top = crop[0] * scale, crop[1] * scale
    else:
        scale = max(FRAME_W / sw, FRAME_H / sh)
        left = (math.ceil(sw * scale) - FRAME_W) // 2
        top = (math.ceil(sh * scale) - FRAME_H) // 2
    visible = Image.new("L", (FRAME_W, FRAME_H))
    for person, shape in zip(people, made["shapes"], strict=True):
        if person["kind"] == "frame":
            continue
        panel = Image.new("L", (FRAME_W, FRAME_H))
        ImageDraw.Draw(panel).polygon(shape, fill=255)
        foreground = Image.new("RGBA", (FRAME_W, FRAME_H))
        run.renderer.paste_sticker(foreground, stickers[person["name"]])
        visible = ImageChops.lighter(visible, ImageChops.multiply(panel, ImageChops.invert(foreground.getchannel("A"))))
    found = []
    for i, box in enumerate(boxes):
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        mapped = [round(v * scale - (top if n % 2 else left)) for n, v in enumerate(box)]
        x0, y0, x1, y1 = mapped
        if x0 >= x1 or y0 >= y1:
            continue
        region = Image.new("L", (FRAME_W, FRAME_H))
        ImageDraw.Draw(region).rectangle((x0 - 10, y0 - 10, x1 + 10, y1 + 10), fill=255)
        region = ImageChops.multiply(region, visible)
        if region.getbbox():
            path = os.path.join(run.out, f"{route}.{suffix}-{i}.png")
            region.save(path)
            found.append({"path": path, "face": mapped})
    return found


def text_top(run):
    """The face top the punchline needs at the largest size its width allows: the floor size, else the next sizes down
    to the renderer's minimum.  None when no size fits."""
    ink = run.text_ink({"lines": run.lines})[1]
    for goal in range(run.rules["punch_floor_px"], run.renderer.MIN_PUNCH - 1, -6):
        top = text_fit.need_face_top(ink, len(run.lines), run.rules, goal)
        if top is not None:
            return top
    return None


def room(run, template):
    """(top_min, bottom_room) for `plan`, or None when the words cannot stand there.  Words on top: the faces stand under
    them and the pack's own band.  Words in a band along the bottom: the faces stand from the template's face top and
    leave the strip the lines need (text_fit.need_face_top) plus the renderer's 10 px over and 20 px under it.  Words on
    both sides (diagonal: line 1 above the faces, the punchline under everyone's chest): both measured at the floor size
    on the renderer's diagonal grid; the zones are 30 px from the top and 10 px from the faces above, 10 px under the
    chests and 20 px from the bottom below, and 2 px for the rounding of the placed faces."""
    rules = run.rules
    if template["text"] == "diagonal":
        if len(run.lines) != 2:
            return None
        style, ink = run.text_ink({"lines": run.lines})
        start = rules["punch_start_px"] + 20
        goal = start - 6 * ((start - rules["punch_floor_px"]) // 6)
        (w0, h0), (w1, h1) = ink(0, max(80, int(goal * style["size_ratio"]))), ink(1, goal)
        if max(w0, w1) > rules["text_safe_width_px"]:
            return None
        return rules["text_zone_top_px"] + rules["text_zone_gap_px"] + h0, h1 + 32
    words = text_top(run)
    if template["text"] == "bottom":
        if words is None:
            return None
        return (round((template["framing"].get("face_top_frac") or 0) * FRAME_H),
                words - rules["text_zone_top_px"] - rules["text_zone_gap_px"] + 30)
    return max(run.pack_top_min, words or 0), None


def cover(run, route, host, note, main_emote, blur):
    """The split screen of this route: `host` ({kind: frame | layer, src, face, and for a layer cutout and fig}) and the
    pack's guests, left to right as line_up says; when a panel of that row is too narrow for its face, the host in
    another place.  Appends the candidate's spec to the run, or records why the row cannot be made."""
    import cover_pack_guests as pack      # it dispatches here; its row and line helpers are the ones every layout uses
    template = run.column.template
    guests = [g["name"] for g in run.pack]
    if any(g.get("portrait_only") or g.get("kind") in ("avatar", "face") for g in run.pack):
        return run.fail(route, "GUESTS_DO_NOT_FIT:PORTRAIT_ONLY")
    sides = room(run, template)
    if sides is None:
        return run.fail(route, "GUESTS_DO_NOT_FIT:LINE_TOO_WIDE")
    top_min, bottom_room = sides
    rows = [run.row] + [r for i in range(len(guests) + 1) if (r := [*guests[:i], run.host_name, *guests[i:]]) != run.row]
    if host["kind"] == "frame":
        with Image.open(host["src"]) as im:
            host = dict(host, w=im.width, h=im.height)
    made = why = chosen_clean = people = None
    for row in rows:
        for clean in host.get("clean_rects") or [None]:
            host_try = dict(host, clean=clean) if clean else host
            people = [dict(host_try, name=name) if name == run.host_name
                      else dict(next(g for g in run.pack if g["name"] == name), kind="layer", cut_bottom=True) for name in row]
            try:
                made = plan(people, run.rules, top_min, bottom_room, template["framing"].get("face_frac"))
                chosen_clean = clean
                break
            except ValueError as exc:
                why = why or str(exc)
        if made is not None:
            break
    if made is None:
        return run.fail(route, f"GUESTS_DO_NOT_FIT:{why}")
    stickers = {p["name"]: sticker(p, made["places"][p["name"]], lambda *a: pack.painted_box(*a, run.renderer))
                for p in people if p["kind"] == "layer"}
    picture = os.path.join(run.out, f"{route}.panels.png")
    from cover_side import checked_live_host, read_frame_spec
    with Image.open(run.frame) as source_image:
        state, _, host_region = checked_live_host(run, read_frame_spec(run.job) if run.job.get("screenshot_spec") else {}, *source_image.size)
        source_size = source_image.size
    background_crop = background_recrop(run, template)
    if host_region:
        background_crop = host_free_window(source_size, background_crop, host_region)
        if background_crop is None:
            from cover_side import exclude_blur
            blur = exclude_blur(blur or [], host_region, 30)
    elif state == "unknown" and blur:
        return run.fail(route, "PIXEL_AUDIT_FAILED: LIVE_HOST_BLUR_COVERAGE_UNVERIFIED")
    paint(people, made, run.renderer, stickers, run.frame, blur, run.rules, picture, background_crop, host_region,
          blur_ground=state == "absent" or bool(state == "present" and host_region and background_crop))
    faces = {name: place["face"] for name, place in made["places"].items()}
    measured = [faces[name] for name in guests]
    run.people_faces[route], run.people_used[route] = faces, list(run.pack)
    run.sides[route] = "left" if row[0] == run.host_name else "right" if row[-1] == run.host_name else "middle"
    run.plans[route] = {"layout": "split", "face_px": made["face_px"], "face_top": made["face_top"], "row": row,
                        "row_why": run.row_why if row == run.row else f"{run.row_why}排不下（{why}），改排",
                        **({"clean_crop": list(chosen_clean)} if chosen_clean else {}),
                        **({"background_recrop": background_crop} if background_crop else {})}
    spec = {"id": route, "frame": picture, "crop": [0, 0, FRAME_W], "saturation": 1.0, "composition": "split_panels",
            **run.column.text(route, run.lines), "face": protect(list(faces.values())), "keep": measured,
            "background_face_coverage": "panel-source-masks-and-layers"}
    spec["live_face_masks"] = visible_ground_faces(run, route, people, made, stickers, background_crop)
    source = read_frame_spec(run.job) if run.job.get("screenshot_spec") else {}
    if not source.get("guest_face_coverage"):
        boxes = run.job.get("source_guest_boxes") or []
        spec["unverified_face_masks"] = visible_ground_faces(run, route, people, made, stickers, background_crop,
                                                            boxes=boxes, suffix="unverified-guest")
    spec["lines"] = pack.anchor(spec["lines"], run.speakers, faces, run.host_name)
    note += ("；嘉宾用素材包的官方图（只缩放、摆放、按格子裁边，没有改画）：" + "、".join(guests)
             + f"；分屏每人一格，从左到右 {'、'.join(row)}，各人脸同样大小；嘉宾格的底是本片直播截图的虚化，格子的斜边和白线是排版")
    run.specs.append((route, spec, note, main_emote, {"kind": "picture", "src": picture, "face": faces[run.host_name]}, measured))
    return None
