"""Frame a live screenshot and place the words around its measured face."""
import hashlib
import json
import math
import os
import re
from glob import glob

from PIL import Image, ImageDraw, ImageFilter

import cover_face_crop as crop_mod
import cover_over_host as over_host
from cover_compose import layouts
import cover_text_fit as text_fit

FRAME_W, FRAME_H = 1920, 1080


def plan(face, head_top, keep, rules, template, src_w=FRAME_W, src_h=FRAME_H):
    """Choose a window entirely inside the live frame."""
    return layouts.window(face, head_top, keep, template["framing"], src_w=src_w, src_h=src_h,
                          chin_margin_frac=rules["frame_chin_margin_frac"], floor_frac=rules["face_floor_frac"])


def read_frame_spec(job):
    """Read same-frame measurements; identify registered room graphics for framing avoidance (never local blurring)."""
    with open(job["screenshot_spec"], encoding="utf-8") as fh:
        spec = json.load(fh)
    spec.pop("blur", None)
    spec["blur_src"] = []
    cached = cached_guest_faces(job)
    if cached is not None:
        spec["face_src"] = list(dict.fromkeys(tuple(box) for box in [*(spec.get("face_src") or []), *cached]))
        spec["face_src"] = [list(box) for box in spec["face_src"]]
        spec["guest_face_coverage"] = True
    room = spec.pop("room_layout", None)
    if room:
        with Image.open(job["frame"]) as im:
            if list(im.size) != room["size"]:
                return spec
            gray = im.convert("L")
            marks = room["header_strokes"]
            matches = sum(gray.getpixel((x,y))-gray.getpixel((a,b)) > 50 for x,y,a,b in marks)
        if matches >= .8*len(marks):
            spec["room_bars_src"] = room["bars"]
            spec["avoid_src"] = [*spec.get("avoid_src", []), *room["bars"]]
    return spec


def cached_guest_faces(job):
    """Return a checked, frame-bound retry reading; None means no reading for this source frame."""
    if not job.get("frame") or not job.get("screenshot_spec"):
        return None
    path = os.path.join(os.path.dirname(job["screenshot_spec"]), "guest-faces.auto.json")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        record = json.load(fh)
    with open(job["frame"], "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    if record.get("frame_sha256") != digest or record.get("guest_boxes") != (job.get("source_guest_boxes") or []):
        return None
    faces = record.get("guest_faces")
    with Image.open(job["frame"]) as image:
        width, height = image.size
    if not valid_guest_faces(faces, job.get("source_guest_boxes") or [], width, height):
        raise ValueError("GUEST_FACE_LOOKUP_FAILED: invalid saved guest faces")
    return faces


def valid_guest_faces(faces, guests, width, height):
    return isinstance(faces, list) and all(
        isinstance(box, list) and len(box) == 4 and all(type(x) is int for x in box)
        and 0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height
        and any(g[0] <= (box[0] + box[2]) / 2 <= g[2] and g[1] <= (box[1] + box[3]) / 2 <= g[3] for g in guests)
        for box in faces)


def cached_source_host(job, *, consistent=False):
    """Recover already-paid host readings for this exact frame, without invoking vision."""
    frame = job["frame"]
    with open(frame, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    with Image.open(frame) as image:
        width, height = image.size
    pattern = os.path.join(os.path.dirname(job["screenshot_spec"]), "cand", "work-*", "locate-screenshot*.response.json")
    faces = []
    for path in glob(pattern):
        try:
            with open(path + ".key.json", encoding="utf-8") as fh:
                key = json.load(fh)
            if key.get("images") != [digest]:
                continue
            with open(path, encoding="utf-8") as fh:
                payload = json.load(fh)
            answer = payload.get("output_text") or "".join(
                item.get("text", "") for msg in payload.get("output") or []
                if msg.get("type") == "message" for item in msg.get("content") or [])
            match = re.search(r"\{.*\}", answer, re.DOTALL)
            face = json.loads(match.group(0)).get("host_face") if match else None
            if (isinstance(face, list) and len(face) == 4
                    and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in face)):
                face = [round(x) for x in face]
                if 0 <= face[0] < face[2] <= width and 0 <= face[1] < face[3] <= height:
                    faces.append(face)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    if consistent and faces and any(not _meets(faces[0], face) for face in faces[1:]):
        return None
    return ([min(face[0] for face in faces), min(face[1] for face in faces),
             max(face[2] for face in faces), max(face[3] for face in faces)] if faces else None)


def collect_guest_faces(run, vision):
    """After a face-evidence refusal, spend the caller's existing retry on one source-frame reading."""
    job = run.job
    if not job.get("locate_missing_guest_faces") or not job.get("screenshot_spec"):
        return
    source = read_frame_spec(job)
    guests = job.get("source_guest_boxes") or []
    if source.get("guest_face_coverage") or not guests:
        return
    with Image.open(run.frame) as image:
        width, height = image.size
    question = (f"直播源帧尺寸 {width}x{height}。只看这些其他人物的区域 {json.dumps(guests, ensure_ascii=False)}，"
                "给出每张可见人脸从眉毛到下巴、两颊之间的源帧像素框，虚化背景中仍可认出的脸也算；"
                '没有可见脸写空数组，不要编造。只输出 {"guest_faces": [[x0,y0,x1,y1]]}。')
    try:
        answer, _ = vision(job, "locate-source-guest-faces", question, [(run.frame, width)], run.out)
        match = re.search(r"\{.*\}", answer, re.DOTALL)
        faces = json.loads(match.group(0))["guest_faces"] if match else None
        if isinstance(faces, list) and all(isinstance(box, list) and all(
                isinstance(x, (int, float)) and not isinstance(x, bool) for x in box) for box in faces):
            faces = [[round(x) for x in box] for box in faces]
        if not valid_guest_faces(faces, guests, width, height):
            raise ValueError("missing or invalid guest_faces")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise ValueError(f"GUEST_FACE_LOOKUP_FAILED: {exc}") from exc
    with open(run.frame, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    path = os.path.join(os.path.dirname(job["screenshot_spec"]), "guest-faces.auto.json")
    temporary = path + f".{os.getpid()}.tmp"
    with open(temporary, "w", encoding="utf-8") as fh:
        json.dump({"frame_sha256": digest, "guest_boxes": guests, "guest_faces": faces}, fh, ensure_ascii=False)
    os.replace(temporary, path)


def lookup_then_screenshot(run, vision):
    collect_guest_faces(run, vision)
    return run.screenshot()


def _meets(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _bounds(boxes):
    return [min(b[i] for b in boxes) for i in (0, 1)] + [max(b[i] for b in boxes) for i in (2, 3)]


def both_readings(job, face):
    """The host face as both vision readings of this frame see it: the head locate's box joined with the frame pick's
    face box (spec `face_src`) where they overlap.  2026-12-02 (926880, U608 admin): the two readings of one frame put
    her chin 67 px apart, and the window cut at the higher one cut her chin off; keeping both keeps the chin."""
    if not face or not job.get("screenshot_spec"):
        return face
    source = read_frame_spec(job)
    found = [b for b in source.get("host_faces_src", source.get("face_src")) or () if len(b) == 4 and _meets(b, face)]
    return _bounds([face, *found])


def source_host_face(job):
    """Use the picker as a fallback only when it supplied one unambiguous live-host face."""
    if not job.get("screenshot_spec"):
        return None
    faces = read_frame_spec(job).get("host_faces_src") or []
    return faces[0] if len(faces) == 1 else None


def checked_live_host(run, source, width, height):
    """Return presence, face, and protected host region in source pixels from existing frame readings."""
    head, top = getattr(run, "_frame_head", (None, None))
    carried = run.job.get("source_host_face") if run.job.get("source_host_face_frame") == run.frame else None
    located = getattr(run, "_background_face", None) or carried
    picked = crop_mod._checked_boxes(source.get("host_faces_src"), width, height)
    persons = crop_mod._checked_boxes(run.job.get("source_person_boxes"), width, height)
    guests = crop_mod._checked_boxes(run.job.get("source_guest_boxes"), width, height)
    anchor = head or located or (picked[0] if picked else None)
    if not anchor and run.job.get("screenshot_spec") and run.job.get("frame"):
        anchor = cached_source_host(run.job, consistent=True)
    if not anchor:
        if source.get("host_presence") == "absent" and persons == [] and picked == []:
            return "absent", None, None
        if (persons and len(persons) == 1 and guests is not None and not run.job.get("source_guest_boxes_unknown")
                and not any(_meets(persons[0], guest) for guest in guests)):
            return "present", None, persons[0]
        return "unknown", None, None
    if head and located and not _meets(head, located):
        return "unknown", None, None
    if not (head or located) and any(not _meets(anchor, b) for b in picked):
        return "unknown", None, None
    face = _bounds([anchor, *(b for b in [located, *(picked or [])] if b and _meets(b, anchor))])
    cx, cy = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
    bodies = [b for b in (persons or []) if b not in (guests or []) and b[0] <= cx < b[2] and b[1] <= cy < b[3]]
    head_and_face = [face[0], min(top, face[1]) if top is not None else face[1], face[2], face[3]]
    return "present", face, _bounds([head_and_face, *bodies]) if len(bodies) == 1 else head_and_face


def exclude_blur(boxes, region, feather):
    """Cut the protected region and the Gaussian mask's falloff out of inclusive Pillow rectangles."""
    pad = math.ceil(3 * feather) + 2
    left, top, right, bottom = [v + d for v, d in zip(region, (-pad, -pad, pad, pad), strict=True)]
    pieces = []
    for x0, y0, x1, y1 in boxes:
        if x1 < left or x0 > right or y1 < top or y0 > bottom:
            pieces.append([x0, y0, x1, y1])
            continue
        band_top, band_bottom = max(y0, top), min(y1, bottom)
        pieces.extend([a, b, c, d] for a, b, c, d in (
            (x0, y0, x1, top - 1), (x0, bottom + 1, x1, y1),
            (x0, band_top, left - 1, band_bottom), (right + 1, band_top, x1, band_bottom),
        ) if a <= c and b <= d)
    return pieces


def _canvas_blur(spec, crop):
    boxes = [*spec.get("blur", []), *(crop_mod.frame_face(b, crop) for b in spec.get("blur_src", []))]
    return [[max(0, x0), max(0, y0), min(FRAME_W - 1, x1), min(FRAME_H - 1, y1)] for x0, y0, x1, y1 in boxes
            if x0 < FRAME_W and x1 >= 0 and y0 < FRAME_H and y1 >= 0]


def _canvas_region(box, crop):
    """Round out so even a host feature smaller than an output pixel stays in the protected region."""
    x, y, width = crop
    scale = FRAME_W / width
    return [math.floor((box[0] - x) * scale), math.floor((box[1] - y) * scale),
            math.ceil((box[2] - x) * scale), math.ceil((box[3] - y) * scale)]


def emote_window(run, source, width, height):
    """Widest 16:9 patch of the same live frame with no person, face or room graphic. No cross-clip background."""
    job = run.job
    state, face, region = checked_live_host(run, source, width, height)
    if (state != "present" or not face or not source.get("host_faces_src") or not job.get("source_person_boxes")
            or job.get("source_guest_boxes") != [] or job.get("source_guest_boxes_unknown")
            or not any(_meets(face, person) for person in job["source_person_boxes"])):
        return None
    exclude = [region, *job["source_person_boxes"], *(source.get("face_src") or []),
               *(source.get("avoid_src") or []), *(source.get("room_bars_src") or [])]
    windows = []
    for left, top, right, bottom in crop_mod.clean_rects(None, exclude, width, height):
        w = min(right - left, (bottom - top) * FRAME_W // FRAME_H)
        if w >= run.rules["thumb_width_px"]:
            h = round(w * FRAME_H / FRAME_W)
            windows.append([(left + right - w) // 2, (top + bottom - h) // 2, w])
    return max(windows, key=lambda crop: crop[2], default=None)


def protect_live_background(run, spec, *, source=None):
    """Apply the no-blur contract to the actual crop of a live frame before it is painted."""
    if spec.get("frame") != run.frame:
        return
    if source is None:
        source = read_frame_spec(run.job) if run.job.get("screenshot_spec") else {}
    with Image.open(run.frame) as image:
        width, height = image.size
    state, face, region = checked_live_host(run, source, width, height)
    crop = spec.get("crop") or [0, 0, width]
    protection = spec["live_host_blur"] = {"state": state, "crop": crop}
    if state == "absent":
        return
    spec["subdue_frame"] = False
    if spec.get("emote_subject") and crop == emote_window(run, source, width, height):
        # The live host is still present in the source. Only this exact, verified crop omits her.
        protection.update(state="outside", source_face=face)
        return
    masks = _canvas_blur(spec, crop)
    if face:
        protection["source_face"], protection["face"] = face, crop_mod.frame_face(face, crop)
    if region:
        protection["region"] = _canvas_region(region, crop)
    if not masks:
        return
    if state == "unknown":
        protection["unverified_masks"] = len(masks)
        return
    feather = protection["feather"] = run.renderer.BLUR_FEATHER
    spec["blur"], spec["blur_src"] = exclude_blur(masks, protection["region"], feather), []


def seat_face(window, required, src_h):
    """The window moved up or down (never off the frame) until the whole `required` box is inside it; the window as it was when it
    already shows it, or when no position can (the box is taller than the window: `background_face_error` refuses that picture).
    A frame that is not 16:9 (a phone stream, 720x1280) shows only a slice of itself at full width, and the slice from the top
    is her forehead and hair, not her face (1587650: the head top blown up to 1920 px, the face below the canvas)."""
    x, y, w = window
    h = round(w * FRAME_H / FRAME_W)
    top, bottom = required[1], required[3]
    low, high = max(0, bottom - h), min(src_h - h, top)
    if h >= src_h or low > high or low <= y <= high:
        return list(window)
    return [x, min(max(round((top + bottom) / 2 - h / 2), low), high), w]


def background_window(job, frame):
    """The window of the live frame behind drawn layers (cut-out, AI sticker): the same least-UI window as the
    screenshot's, keeping the measured faces in view.  2026-12-03 (895910, the channel's request): the sticker cover showed the whole frame, its blurred chat column a big grey block.  The measured faces are in the
    window whatever the frame's shape (`seat_face`).  None (whole frame) when the frame has no measured face, or when the whole
    frame is that window: no UI to avoid and a 16:9 frame."""
    spec = read_frame_spec(job)
    faces = [b for b in spec.get("face_src") or () if len(b) == 4]
    if not faces:
        return None
    with Image.open(frame) as im:
        w, h = im.size
    required = [min(b[0] for b in faces), min(b[1] for b in faces), max(b[2] for b in faces), max(b[3] for b in faces)]
    window = layouts.avoid_ui([0, 0, w], required, spec.get("avoid_src") or [], w, h, bars=spec.get("room_bars_src", ()))
    window = seat_face(window, required, h)
    return None if window == [0, 0, w] and not spec.get("avoid_src") else window


def register_background_faces(job, frame, spec, located=None, guests=None, *, source_guests=(), source=None):
    """Carry already measured live-frame faces through the actual background crop onto the output canvas."""
    faces = list(spec.get("live_faces") or [])
    if spec.get("frame") == frame:
        if source is None:
            source = read_frame_spec(job) if job.get("screenshot_spec") else {}
        with Image.open(frame) as image:
            crop = spec.get("crop") or [0, 0, image.width]
        source_faces = [*(source.get("face_src") or []), *([located] if located else [])]
        for box in source_faces:
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            mapped = crop_mod.frame_face(box, crop)
            mapped = [max(0, mapped[0]), max(0, mapped[1]), min(FRAME_W, mapped[2]), min(FRAME_H, mapped[3])]
            if mapped[0] < mapped[2] and mapped[1] < mapped[3] and mapped not in faces:
                faces.append(mapped)
        if not source.get("guest_face_coverage"):
            measured = list(source_guests)
            regions = list(spec.get("unverified_face_regions") or [])
            for box in job.get("source_guest_boxes") or []:
                mapped = crop_mod.frame_face(box, crop)
                mapped = [max(0, mapped[0]), max(0, mapped[1]), min(FRAME_W, mapped[2]), min(FRAME_H, mapped[3])]
                if mapped[0] >= mapped[2] or mapped[1] >= mapped[3]:
                    continue
                match = next((i for i, f in enumerate(measured)
                              if mapped[0] <= (f[0] + f[2]) / 2 <= mapped[2]
                              and mapped[1] <= (f[1] + f[3]) / 2 <= mapped[3]), None)
                if match is not None:
                    measured.pop(match)
                elif mapped not in regions:
                    regions.append(mapped)
            if regions:
                spec["unverified_face_regions"] = regions
    guest_faces = guests if guests and isinstance(guests[0], list) else [guests] if guests else []
    for face in guest_faces:
        if face not in faces:
            faces.append(face)
    spec["live_faces"] = faces
    spec["keep"] = list(spec.get("keep") or [])
    for face in faces:
        if face != spec.get("face") and face not in spec["keep"]:
            spec["keep"].append(face)
    if faces:
        spec["free_text_zones"] = True


def prepare_background(run, route, spec, guests, *, vision=None):
    """Reframe layered live backgrounds on a layout retry, then register their actual canvas faces."""
    frame, job = run.frame, run.job
    if route == "screenshot" and vision is not None:
        collect_guest_faces(run, vision)
    head = getattr(run, "_frame_head", (None, None))
    located = getattr(run, "_background_face", None) or head[0]
    template = run.column.template or {}
    live = spec.get("frame") == frame
    source = read_frame_spec(job) if live and job.get("screenshot_spec") else {}
    if route != "screenshot" and template.get("_recrop") and live and job.get("screenshot_spec"):
        faces = [*(source.get("face_src") or []), *([located] if located else [])]
        face = located or (faces[0] if faces else None)
        if face and (route != "emote" or head[1] is not None):
            with Image.open(frame) as image:
                width, height = image.size
            head_top = head[1] if len(head) > 1 and head[1] is not None else 0
            keep = [*(source.get("keep") or []), *(job.get("guest_boxes") or [])]
            made, _ = plan(face, head_top, keep, run.rules, template, width, height)
            if made:
                source["frame"] = frame
                crop = frame_window(source, made["crop"], face, head_top, run.rules, keep,
                                    avoid_people=others(job, keep))
                old_crop = spec.get("crop") or [0, 0, width]
                if route == "emote":
                    def mapped(box, window):
                        out = crop_mod.frame_face(box, window)
                        return [max(0, out[0]), max(0, out[1]), min(FRAME_W, out[2]), min(FRAME_H, out[3])]
                    source_boxes = [*faces, *keep]
                    old_boxes = {tuple(mapped(box, old_crop)): box for box in source_boxes}
                    spec["keep"] = [mapped(old_boxes[tuple(box)], crop) if tuple(box) in old_boxes else box
                                    for box in spec.get("keep") or []]
                    if guests:
                        single = not isinstance(guests[0], list)
                        boxes = [guests] if single else guests
                        scale = old_crop[2] / FRAME_W
                        boxes = [mapped([old_crop[0] + box[0] * scale, old_crop[1] + box[1] * scale,
                                         old_crop[0] + box[2] * scale, old_crop[1] + box[3] * scale], crop)
                                 for box in boxes]
                        if single:
                            guests[:] = boxes[0]
                        else:
                            for original, moved in zip(guests, boxes, strict=True):
                                original[:] = moved
                    spec.pop("blur", None)
                    spec["blur_src"] = []
                spec["crop"] = crop
                run.plans.setdefault(route, {})["background_recrop"] = crop
    source_guests = []
    if route in ("screenshot", "emote") and guests:
        source_guests = guests if isinstance(guests[0], list) else [guests]
    elif getattr(run, "frame_guest", None) and run.frame_guest[0] and spec.get("frame") == frame:
        with Image.open(frame) as image:
            crop = spec.get("crop") or [0, 0, image.width]
        source_guests = [crop_mod.frame_face(run.frame_guest[0], crop)]
    register_background_faces(job, frame, spec, located, guests, source_guests=source_guests, source=source)
    if route == "emote" and spec.get("face") and spec["face"] not in spec["live_faces"]:
        spec["live_faces"].append(spec["face"])
    protect_live_background(run, spec, source=source)
    over_host.place(run, route, spec)        # a drawn layer on the live host's head with her body below: moved beside her, or refused
    return guests


def use_live_cutout_reference(frame, spec, host_ref):
    """Mark the displayed cutout as the subject only after the same-frame host is located."""
    face = (spec.get("live_host_blur") or {}).get("source_face")
    if host_ref and face:
        host_ref["origin"] = "live_cutout"


def use_live_emote_face(spec):
    """Keep the sticker protected without letting it replace the live host's text anchor."""
    actual, sticker = spec["main_face"], spec["face"]
    spec["keep"] = [box for box in spec.get("keep", []) if box != actual] + [sticker]
    spec["face"] = actual


FACE_SHOWN_MIN = 0.85        # of the host's measured face box the canvas must show: a cover whose crop is not of her face is not a candidate


def _face_shown(protection):
    """The share of the measured host face the canvas shows (None when no face was measured).  `protection["face"]` is the face box in
    canvas pixels, unclipped: a crop that leaves it below or beside the canvas shows hair and ears, not her."""
    face = protection.get("face")
    area = (face[2] - face[0]) * (face[3] - face[1]) if face else 0
    if area <= 0:
        return None
    return max(0, min(face[2], FRAME_W) - max(face[0], 0)) * max(0, min(face[3], FRAME_H) - max(face[1], 0)) / area


def background_face_error(frame, spec, route=None):
    """Refuse an unaudited precomposition or a live background with blur on protected host pixels."""
    if spec.get("frame") != frame and not spec.get("background_face_coverage"):
        return "PIXEL_AUDIT_FAILED: BACKGROUND_FACE_COVERAGE_MISSING"
    protection = spec.get("live_host_blur")
    if route == "cutout" and spec.get("frame") == frame and not (protection or {}).get("source_face"):
        return "HOST_SOURCE_FACE_UNVERIFIED"
    if spec.get("emote_subject") and (protection or {}).get("state") != "outside":
        return "EMOTE_BACKGROUND_UNVERIFIED"
    if not protection or protection["state"] == "absent":
        return ""
    shown = _face_shown(protection)
    if shown is not None and shown < FACE_SHOWN_MIN:
        return f"BACKGROUND_HOST_FACE_CUT: the crop {protection['crop']} shows {shown:.0%} of her face"
    if refused := over_host.refusal(spec):
        return refused
    if spec.get("stickers") and spec.get("subdue_frame", True):
        return "PIXEL_AUDIT_FAILED: LIVE_HOST_BACKGROUND_SUBDUED"
    masks = _canvas_blur(spec, protection["crop"])
    if masks:
        region = protection.get("region")
        if region is None or "feather" not in protection:
            return "PIXEL_AUDIT_FAILED: LIVE_HOST_BLUR_COVERAGE_UNVERIFIED"
        mask = Image.new("L", (FRAME_W, FRAME_H), 0)
        draw = ImageDraw.Draw(mask)
        for box in masks:
            draw.rectangle(box, fill=255)
        left, top, right, bottom = region
        clipped = [max(0, left), max(0, top), min(FRAME_W, right), min(FRAME_H, bottom)]
        if (clipped[0] < clipped[2] and clipped[1] < clipped[3]
                and mask.filter(ImageFilter.GaussianBlur(protection["feather"])).crop(clipped).getbbox()):
            return "PIXEL_AUDIT_FAILED: LIVE_HOST_BLUR_OVERLAP"
    return ""


def others(job, keep):
    """The other people of the source frame this cover leaves out: the window keeps clear of them like room UI (never
    blurred), so nobody is shown cut in half at its edge."""
    return [list(b) for b in job.get("source_guest_boxes") or () if not any(_meets(b, k) for k in keep)]


def frame_window(spec, crop, face, head_top, rules, keep=(), *, side_fraction=None, avoid_people=()):
    """Keep the head, jaw and other people, then move the real window away from room UI (and from the people the cover
    leaves out, `avoid_people`)."""
    with Image.open(spec["frame"]) as im:
        w, h = im.size
    margin = round((face[3]-face[1]) * rules["frame_chin_margin_frac"])
    regions = [*keep, [face[0], head_top if head_top is not None else 0, face[2], min(h, face[3]+margin)]]
    protected = [min(r[0] for r in regions), min(r[1] for r in regions),
                 max(r[2] for r in regions), max(r[3] for r in regions)]
    anchor = ((face[0]+face[2])/2, side_fraction) if side_fraction else None
    return layouts.avoid_ui(crop, protected, [*spec.get("avoid_src", ()), *avoid_people], w, h,
                            bars=spec.get("room_bars_src", ()), face_anchor=anchor)


def solo(run, spec, face, head_top, clock):
    """Crop a solo frame for the screenshot route in the run's composition template and record the plan: the template's
    window when it frames her itself, else (the top template) as
    tight as the head allows with the two lines on top.  A frame without the template's window refuses the template."""
    comp = run.column
    template = comp.template
    if comp.free():
        with Image.open(spec["frame"]) as im:
            src_w, src_h = im.size
        made, why = plan(face, head_top, spec.get("keep") or [], run.rules, template, src_w, src_h)
        if made is None:
            raise layouts.TemplateRefused(why)
        run.plans["screenshot"] = dict(made, head_top=head_top, template_id=template["template_id"])
        apply_window(run, spec, face, head_top)
        spec.update(comp.text("screenshot", spec["lines"]))
        return
    ink = run.text_ink(spec)[1]
    need = text_fit.need_face_top(ink, len(spec["lines"]), run.rules, run.rules["punch_floor_px"])
    with clock.phase("layout"):
        run.plans["screenshot"] = dict(crop_mod.plan_crop(face, head_top, spec.get("keep") or [], run.rules, need),
                                       head_top=head_top, text_top_wanted=need)
    apply_window(run, spec, face, head_top)
    spec.update(comp.text("screenshot", spec["lines"]))


def group(run, spec, face, head_top, guest_face):
    """Keep the ordinary group crop, or use the requested template's window on a recrop."""
    from cover_compose import cover_capacity

    kept = cover_capacity.face_text_zones(face, [guest_face], [*run.guest_boxes, *(spec.get("keep") or [])])[1]
    crop = spec["crop"]
    template = getattr(run.column, "template", None) or {}
    if template.get("_recrop"):
        with Image.open(spec["frame"]) as image:
            made, why = plan(face, head_top, kept, run.rules, template, *image.size)
        if made is None:
            raise layouts.TemplateRefused(why)
        crop = made["crop"]
    crop = frame_window(spec, crop, face, head_top, run.rules, kept, avoid_people=others(run.job, kept))
    crop_mod.apply_crop(spec, crop)
    spec.update(run.column.text("screenshot", run.lines))


def apply_window(run, spec, face, head_top):
    made = run.plans["screenshot"]
    template = run.column.template or {}
    fraction = template["framing"]["face_x_frac"] if template.get("text") in ("left", "right") else None
    keep = spec.get("keep") or []
    crop = frame_window(spec, made["crop"], face, head_top, run.rules, keep, side_fraction=fraction,
                        avoid_people=others(run.job, keep))
    placed = crop_mod.frame_face(face, crop)
    made.update(crop=crop, face=placed, face_px=placed[3]-placed[1])
    crop_mod.apply_crop(spec, crop)
