"""Free collaboration compositions using only the already bound host and guest pictures.

The existing renderer still places and checks the words.  This module prepares its picture and the actual face boxes;
it never draws or invents a person.  Pack pictures have already passed the hash/readability gate.
"""
import math
import os

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps

W, H = 1920, 1080


def portrait_crop_box(face, clean_rects, diameter, face_floor_px=270):
    """Square crop `(x0, y0, x1, y1, used_clean)` for `portrait`, constrained inside `clean_rects` when given."""
    fx0, fy0, fx1, fy1 = face
    fw, fh = fx1 - fx0, fy1 - fy0
    side_target = max(fh / 0.58, math.hypot(fw, fh) * 1.04)
    cx, cy = (fx0 + fx1) / 2, (fy0 + fy1) / 2
    if not clean_rects:
        x0, y0 = cx - side_target / 2, cy - side_target * 0.51
        return math.floor(x0), math.floor(y0), math.ceil(x0 + side_target), math.ceil(y0 + side_target), None
    best = None
    best_side = 0
    for clean in clean_rects:
        rx0, ry0, rx1, ry1 = clean
        if not (rx0 <= fx0 and fx1 <= rx1 and ry0 <= fy0 and fy1 <= ry1):
            continue
        max_side = min(rx1 - rx0, ry1 - ry0)
        hi_side = min(max_side, math.floor(diameter * fh / max(1, face_floor_px)))
        lo_side = max(1, math.ceil(math.hypot(fw, fh)))
        stop_side = max(lo_side, best_side + 1)
        if hi_side < stop_side:
            continue
        for iside in range(hi_side, stop_side - 1, -1):
            if diameter * fh / iside < face_floor_px - 1e-9:
                continue
            x_lo = max(rx0, math.ceil(fx1 - iside))
            x_hi = min(rx1 - iside, math.floor(fx0))
            y_lo = max(ry0, math.ceil(fy1 - iside))
            y_hi = min(ry1 - iside, math.floor(fy0))
            if x_lo > x_hi or y_lo > y_hi:
                continue
            r = iside / 2
            xs = [min(max(round(cx - r), x_lo), x_hi),
                  min(max(math.floor(cx - r), x_lo), x_hi),
                  min(max(math.ceil(cx - r), x_lo), x_hi)]
            ys = [min(max(round(cy - iside * 0.51), y_lo), y_hi),
                  min(max(round(cy - r), y_lo), y_hi),
                  min(max(math.floor(cy - r), y_lo), y_hi),
                  min(max(math.ceil(cy - r), y_lo), y_hi)]
            for ix0 in dict.fromkeys(xs):
                for iy0 in dict.fromkeys(ys):
                    ccx, ccy = ix0 + r, iy0 + r
                    if all((px - ccx) ** 2 + (py - ccy) ** 2 <= r * r + 1e-9 for px in (fx0, fx1) for py in (fy0, fy1)):
                        best = (ix0, iy0, ix0 + iside, iy0 + iside, list(clean))
                        best_side = iside
                        break
                if best_side == iside:
                    break
            if best_side == iside:
                break
    if best is not None:
        return best
    if face_floor_px > 1:
        return portrait_crop_box(face, clean_rects, diameter, 1)
    raise ValueError("COLLAB_CLEAN_CROP_TOO_SMALL")


def portrait(canvas, person, center, diameter, face_floor_px=270, renderer=None):
    """Paste a round portrait, retaining the measured face and returning its box on the canvas."""
    fx0, fy0, fx1, fy1 = person["face"]
    clean = person.get("clean_rects")
    try:
        cx0, cy0, cx1, cy1, used = portrait_crop_box(person["face"], clean, diameter, face_floor_px)
    except ValueError:
        # A neighbouring guest can leave enough room for the face, but not a square.
        # Make only the part outside the clean strip transparent over the real scene.
        if not clean:
            raise
        used = person["clean_used"]
        cx0, cy0, cx1, cy1, _ = portrait_crop_box(person["face"], None, diameter, face_floor_px)
    if used:
        person["clean_used"] = used
    with Image.open(person["src"]) as original:
        image = renderer.cutout(original, person["cutout"]) if renderer else original.convert("RGBA")
        if used:
            left, top, _, _ = used
            crop = image.crop(tuple(used)).crop((cx0 - left, cy0 - top, cx1 - left, cy1 - top))
        else:
            crop = image.crop((cx0, cy0, cx1, cy1))
    side_x, side_y = crop.size
    crop = crop.resize((diameter, diameter), Image.Resampling.LANCZOS)
    x, y = round(center[0] - diameter / 2), round(center[1] - diameter / 2)
    mask = Image.new("L", (diameter, diameter), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    crop.putalpha(ImageChops.multiply(mask, crop.getchannel("A")))
    canvas.alpha_composite(crop, (x, y))
    return [round(x + (fx0 - cx0) * diameter / side_x),
            round(y + (fy0 - cy0) * diameter / side_y),
            round(x + (fx1 - cx0) * diameter / side_x),
            round(y + (fy1 - cy0) * diameter / side_y)]


def frame_background(host, face_x, face_top, face_height, blur):
    """Fill the canvas with a real window of the clip and retain the measured host in her slot."""
    with Image.open(host["src"]) as image:
        source = image.convert("RGB")
    face = host["face"]
    bounds = (host.get("clean_rects") or [[0, 0, source.width, source.height]])[0]
    left, top, right, bottom = bounds
    fh = face[3] - face[1]
    if host.get("clean_rects"):
        host["clean_used"] = bounds
    for box in blur or []:
        mask = Image.new("L", source.size, 0)
        ImageDraw.Draw(mask).rectangle(tuple(box), fill=255)
        source = Image.composite(source.filter(ImageFilter.GaussianBlur(22)), source,
                                 mask.filter(ImageFilter.GaussianBlur(30)))
    source = ImageEnhance.Color(source).enhance(1.10)
    mid = (face[0] + face[2]) / 2
    scale = max(face_height / fh, face_x / max(1, mid - left), (W - face_x) / max(1, right - mid),
                face_top / max(1, face[1] - top), (H - face_top) / max(1, bottom - face[1]))
    target_height = scale * fh
    # A natural window preserves the source perspective. Reserve the text area and the whole jaw.
    max_height = (H - face_top - 70) if face_top > H / 2 else face_height * 1.12
    if target_height <= max_height:
        x, y = mid - face_x / scale, face[1] - face_top / scale
        window = (max(left, x), max(top, y), min(right, x + W / scale), min(bottom, y + H / scale))
        canvas = source.resize((W, H), Image.Resampling.LANCZOS, window)
        placed = [round((v - (y if i % 2 else x)) * scale) for i, v in enumerate(face)]
        return canvas.convert("RGBA"), placed

    # A displaced portrait uses only pixels of this stream. Pick the largest real patch of
    # scenery clear of the host's head, so the foreground portrait does not duplicate her face.
    regions = [(left, top, face[0], bottom), (face[2], top, right, bottom),
               (left, top, right, face[1]), (left, face[3], right, bottom)]
    region = max(regions, key=lambda r: min((r[2]-r[0])/W, (r[3]-r[1])/H))
    if region[2] <= region[0] or region[3] <= region[1]:
        raise ValueError("COLLAB_CLEAN_CROP_TOO_SMALL")
    scene = source.crop(region)
    canvas = ImageOps.fit(scene, (W, H), method=Image.Resampling.LANCZOS).convert("RGBA")
    diameter = _equal_diameter(host, face_height)
    placed = portrait(canvas, host, (face_x, face_top + face_height/2), diameter)
    return canvas, placed


def _equal_diameter(person, face_height):
    face = person["face"]
    _, top, _, bottom, _ = portrait_crop_box(face, None, 1)
    return round(face_height * (bottom - top) / (face[3] - face[1]))


def build(run, route, host, family, blur):
    """Place the measured people on the same live scene, with each anchored line clear of the faces."""
    from cover_side import checked_live_host, exclude_blur, read_frame_spec

    with Image.open(run.frame) as source_image:
        source = read_frame_spec(run.job) if run.job.get("screenshot_spec") else {}
        state, _, region = checked_live_host(run, source, *source_image.size)
    region = region or (host.get("face") if host["kind"] == "frame" else None)
    if region:
        blur = exclude_blur(blur or [], region, 30)
    elif state != "absent" and blur:
        raise ValueError("PIXEL_AUDIT_FAILED: LIVE_HOST_BLUR_COVERAGE_UNVERIFIED")
    guests = run.pack
    if family not in ("portraits", "stacked"):
        raise ValueError("UNKNOWN_GAME_PORTRAIT_LAYOUT")
    if len(guests) != 2:
        raise ValueError("COLLAB_LAYOUT_REQUIRES_TWO_GUESTS")
    if host["kind"] == "frame":
        template = run.column.template
        framing = template["framing"]
        top = round(framing["face_top_frac"] * H) if template.get("_recrop") else 570
        height = round(framing["face_frac"] * H) if template.get("_recrop") else 310
        canvas, hf = frame_background(host, 720, top, height, blur)
    else:
        canvas = run.renderer.background({"frame":run.frame, "blur_src":blur or []})
        hf = portrait(canvas, host, (720, 725), _equal_diameter(host, 310), renderer=run.renderer)
    faces = {run.host_name: hf}
    for i, guest in enumerate(guests):
        center, diameter = ((1570, 636 + 278*i), 278) if family=="stacked" else ((220 + i*1480, 845), 340)
        faces[guest["name"]] = portrait(canvas, guest, center, diameter)
    out = os.path.join(run.out, f"{route}.{family}.png")
    canvas.convert("RGB").save(out)
    return out, faces, sorted(faces, key=lambda name: faces[name][0])
