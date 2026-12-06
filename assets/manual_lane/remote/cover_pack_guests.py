"""Compose verified official guest pictures over the clip’s live frame."""
import os

from PIL import Image

import cover_collab_layouts as collab_layouts
import cover_split
from cover_face_crop import HOST, _checked_boxes, clean_rects, other_person_boxes, source_guest_preflight

FRAME_W, FRAME_H = 1920, 1080
UNREADABLE = "GUEST_ASSET_UNREADABLE"   # step6 cover_guests.UNREADABLE, the same word
FACE_UNREAD = "GUEST_FACE_UNREAD"       # step6 cover_guests.FACE_UNREAD, the same word
FACE_READ_FAILED = "GUEST_FACE_READ_FAILED"   # step6 cover_guests.FACE_READ_FAILED, the same word

# Minimum geometry for a box to count as another co-present streamer rather than a cat, plushie,
# desk ornament, hanging charm, or small UI icon misdetected in a solo-room live frame.
MIN_OTHER_W_FRAC = 0.12       # ~230 px at 1080p, ~154 px at 720p
MIN_OTHER_H_FRAC = 0.28       # ~302 px at 1080p, ~202 px at 720p
MIN_OTHER_AREA_FRAC = 0.045   # ~93k px² at 1080p, ~41k px² at 720p
HOST_CONTAINED_SHARE = 0.85   # pet/prop sitting wholly inside the host's own body silhouette
HOST_PROP_MAX_AREA_SHARE = 0.35


def _inter_area(a, b):
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    return max(0, ix1 - ix0) * max(0, iy1 - iy0)


def _is_real_other_person(box, host_bodies, src_w, src_h):
    """True when `box` is large and distinct enough to be another co-present streamer, ignoring small
    cats, plushies, ornaments, hanging charms, and icons misdetected on a solo-room frame."""
    bw, bh = box[2] - box[0], box[3] - box[1]
    area = bw * bh
    if bw < MIN_OTHER_W_FRAC * src_w or bh < MIN_OTHER_H_FRAC * src_h or area < MIN_OTHER_AREA_FRAC * src_w * src_h:
        return False
    for hb in host_bodies:
        hb_area = (hb[2] - hb[0]) * (hb[3] - hb[1])
        if hb_area > 0 and _inter_area(box, hb) >= HOST_CONTAINED_SHARE * area and area < HOST_PROP_MAX_AREA_SHARE * hb_area:
            return False
    return True


def _is_solo_host_torso(box, host_face, job, persons):
    """In an explicitly guest-free solo frame (`source_guest_boxes == []`), a sole `source_person_boxes` box
    aligned under/around `host_face` is the host's own torso box whose top missed `host_face`'s centre."""
    if job.get("source_guest_boxes") or len(persons) != 1 or box != persons[0]:
        return False
    fcx = (host_face[0] + host_face[2]) / 2
    fh = host_face[3] - host_face[1]
    return box[0] <= fcx <= box[2] and box[1] <= host_face[3] + 0.5 * fh and box[3] >= host_face[1]


def _source_other_people(job, host_face, src_w, src_h):
    """Checked other-person boxes for pack mode, filtering non-person prop/cat/icon false positives."""
    others, err = other_person_boxes(job, host_face, src_w, src_h)
    if err:
        return None, err
    if not others:
        return [], None
    persons = _checked_boxes(job["source_person_boxes"], src_w, src_h) or []
    fcx = (host_face[0] + host_face[2]) / 2
    fcy = (host_face[1] + host_face[3]) / 2
    host_bodies = [b for b in persons if b[0] <= fcx <= b[2] and b[1] <= fcy <= b[3]]
    kept = [
        box for box in others
        if not _is_solo_host_torso(box, host_face, job, persons)
        and _is_real_other_person(box, host_bodies, src_w, src_h)
    ]
    return kept, None


def usable(assets, sha):
    """(layers whose picture is on this host with the manifest's bytes, [{name, why, code, src}] for the others)."""
    kept, dropped = [], []
    for asset in assets or []:
        try:
            same = sha(asset["src"]) == asset["sha256"]
        except OSError as exc:
            dropped.append({"name": asset["name"], "code": UNREADABLE, "src": asset["src"],
                            "why": f"素材包的图在这台主机上读不到（{exc.strerror or type(exc).__name__}：{asset['src']}）"})
            continue
        if same:
            kept.append(dict(asset, cutout="alpha"))
        else:
            dropped.append({"name": asset["name"], "code": UNREADABLE, "src": asset["src"],
                            "why": f"素材包的图和清单的 sha256 对不上（{asset['src']}）"})
    return kept, dropped


def faces(kept, out_dir, read):
    """(the layers, each with her face, [{name, why}] for those whose face was not found).  A layer without the
    manifest's face is laid on a light ground (its transparent pixels carry no colour a reader can rely on) and `read`
    (cover_candidates.guest_face: one person's face inside a box, confirmed, reused while the bytes are unchanged) finds
    her face inside her figure; `read` raises (ValueError, OSError: cover_confirm.confirm_found strict) when a call gave
    no answer, and she is then named with FACE_READ_FAILED, not as if her picture had no face."""
    out, dropped = [], []
    for layer in kept:
        if layer.get("face"):
            out.append(dict(layer, face_from="manifest"))
            continue
        flat = os.path.join(out_dir, f"pack-{layer['sha256'][:16]}.png")
        if not os.path.exists(flat):
            with Image.open(layer["src"]) as im:
                ground = Image.new("RGBA", im.size, (245, 245, 245, 255))
                ground.alpha_composite(im.convert("RGBA"))
                ground.convert("RGB").save(flat)
        try:
            face = read(flat, f"locate-pack-{layer['sha256'][:16]}", layer["fig"])
        except (ValueError, OSError) as exc:
            dropped.append({"name": layer["name"], "code": FACE_READ_FAILED, "src": layer["src"],
                            "why": f"清单没量过脸，看图量她的脸时调用失败（{type(exc).__name__}: {str(exc)[:160]}），不当作没有素材"})
            continue
        if face is None:
            dropped.append({"name": layer["name"], "code": FACE_UNREAD, "src": layer["src"],
                            "why": f"清单没量过脸，看图也没在素材包的图里找到她的脸（{layer['src']}）"})
        else:
            out.append(dict(layer, face=face, face_from="看图"))
    return out, dropped


GUESTS = "<嘉宾之一>"    # a line said by one of the guests who are not told apart (step6 cover_guests.GUESTS, the same word)


def line_up(host, guests, speakers, host_side):
    """(names left to right, why)."""
    order = [*guests, host] if host_side == "right" else [host, *guests]
    side = f"主播在{'右' if host_side == 'right' else '左'}"
    speakers = list(speakers or [])
    first, last = (speakers[0], speakers[-1]) if len(speakers) >= 2 else (None, speakers[-1] if speakers else None)
    if len(order) == 2:
        if first and last and first != last and first in order and last in order:
            return [first, last], "第一行的说话人站左、笑点行的说话人站右"
        return order, side
    if last == GUESTS:          # the punchline is one of the guests', who are not told apart: it stands over both
        return [*guests, host], "笑点行是分不清哪位嘉宾说的，嘉宾并排站左边、主播站右"
    if last in order:           # the widest line stays near the middle (safe zone): its speaker stands there
        rest = [p for p in order if p != last]
        if first in rest:
            rest = [first, *[p for p in rest if p != first]]
        middle = len(order) // 2
        why = "笑点行的说话人站中间" + ("、第一行的说话人站左" if first in rest else "")
        return [*rest[:middle], last, *rest[middle:]], why
    if first in order:
        return [first, *[p for p in order if p != first]], "第一行的说话人站左"
    return order, side


def anchor(lines, speakers, faces, host):
    """The spec's lines, each with `at` (its speaker's face centre x) when the speaker is on the cover.  `faces`: {name:
    face}, left to right.  A line of one of the guests not told apart stands over all of them when they stand side by
    side (the host at an end); otherwise it gets no `at`."""
    names = list(faces)
    guests = [faces[name] for name in names if name != host]
    together = guests and host in names and names.index(host) in (0, len(names) - 1)
    out = []
    for line, speaker in zip(lines, list(speakers or []) + [None] * len(lines), strict=False):
        box = faces.get(speaker)
        if speaker == GUESTS and together:
            box = [min(b[0] for b in guests), 0, max(b[2] for b in guests), 0]
        out.append(dict(line, at=round((box[0] + box[2]) / 2)) if box else dict(line))
    return out


def painted_box(src, cutout_mode, box, renderer):
    """The box of the painted pixels inside `box` of a picture (None: the whole picture); the renderer pastes that box."""
    with Image.open(src) as im:
        box = list(box or (0, 0, *im.size))
        inner = renderer.cutout(im, cutout_mode).crop(tuple(box)).getchannel("A").getbbox()
    return [box[0] + inner[0], box[1] + inner[1], box[0] + inner[2], box[1] + inner[3]] if inner else box


def setup(run, sha, top_min, read_face):
    """The run's pack guests (none beside guests the frame itself shows), who says each line, and the row.
    `read_face(src, name, box)`: the reading `faces` uses."""
    job = run.job
    run.pack, run.pack_dropped = usable(None if run.guest_boxes else job.get("guest_assets"), sha)
    run.pack, unread = faces(run.pack, run.out, read_face)
    run.pack_dropped = [*run.pack_dropped, *unread]
    run.pack_sha, run.pack_read_face, run.people_used, run.portrait_skipped = sha, read_face, {}, {}
    run.speakers, run.pack_top_min = job.get("line_speakers") or [], top_min
    run.people_faces, run.sides = {}, {}
    if run.pack:
        run.host_name = job["host_name"]
        run.row, run.row_why = line_up(run.host_name, [g["name"] for g in run.pack], run.speakers, run.host_side)


def layer_host(run, src, cutout_mode, face):
    """The host as a layer person: her emote, cut-out or sticker with its measured face."""
    return {"kind": "layer", "src": src, "cutout": cutout_mode, "face": face, "fig": painted_box(src, cutout_mode, None, run.renderer)}


def collage(run, route, host, note, main_emote, blur, family):
    """Prepare a round-portrait composition and hand the real face boxes to the usual text renderer and judge."""
    chosen = []
    skipped = []
    for guest in run.pack:
        recent = {asset_id: i for i, asset_id in enumerate(guest.get("recent_asset_ids") or [])}
        options = [guest, *(option for option in (guest.get("portrait_options") or [])
                            if option["asset_id"] != guest["asset_id"])]
        options.sort(key=lambda asset: (recent.get(asset["asset_id"], -1), asset.get("kind") != "face"))
        for candidate in options:
            if candidate is guest:
                chosen.append(guest)
                break
            verified, dropped = usable([candidate], run.pack_sha)
            measured, unread = faces(verified, run.out, run.pack_read_face)
            fatal = [d for d in [*dropped, *unread] if d["code"] in (UNREADABLE, FACE_READ_FAILED)]
            if fatal:
                run.pack_dropped.extend(fatal)
                return run.fail(route, "GUESTS_DO_NOT_FIT:PORTRAIT_UNUSABLE")
            if unread:     # this picture has no face; the guest's already verified body is still available
                skipped.extend(unread)
                continue
            chosen.extend(measured)
            break
    original = run.pack
    run.pack = chosen
    try:
        picture, face_map, row = collab_layouts.build(run, route, host, family, blur)
    except ValueError as exc:
        return run.fail(route, f"GUESTS_DO_NOT_FIT:{exc}")
    finally:
        run.pack = original
    run.people_used[route] = chosen
    run.portrait_skipped[route] = skipped
    guests = [g["name"] for g in run.pack]
    measured = [face_map[name] for name in guests]
    run.people_faces[route] = face_map
    run.sides[route] = "left" if row[0] == run.host_name else "right" if row[-1] == run.host_name else "middle"
    run.plans[route] = {"row": row, "layout": family,
                        **({"clean_crop": host["clean_used"]} if host.get("clean_used") else {})}
    spec = {"id": route, "frame": picture, "crop": [0, 0, FRAME_W], "saturation": 1.0,
            "composition": f"collab_{family}", **run.column.text(route, run.lines),
            "face": face_map[run.host_name], "keep": measured, "free_text_zones": True,
            "background_face_coverage": "collage-source-and-layers"}
    if host["kind"] != "frame":
        from cover_side import register_background_faces
        source = {"frame": run.frame}
        register_background_faces(run.job, run.frame, source, getattr(run, "_background_face", None))
        spec["live_faces"] = source.get("live_faces", [])
        spec["keep"].extend(spec["live_faces"])
        spec["unverified_face_regions"] = source.get("unverified_face_regions", [])
    spec["lines"] = anchor(spec["lines"], run.speakers, face_map, run.host_name)
    note += "；嘉宾用素材包的官方图：" + "、".join(guests)
    note += "；从左到右 " + "、".join(sorted(face_map, key=lambda name: sum(face_map[name][::2])))
    run.specs.append((route, spec, note, main_emote, {"kind": "picture", "src": picture, "face": face_map[run.host_name]}, measured))
    return None


def body_layer(run, person, center, face_height, layer_height=840, *, side_bounds=None):
    """Place the official upper body at the edge. Use the renderer's actual alpha bounds."""
    fx, fy, fr, fb = person["face"]
    scale = face_height / (fb-fy)
    left, top, right, bottom = person["fig"]
    top = max(top, round(fb - layer_height/scale + .35*(fb-fy)))
    bottom = min(bottom, round(top + layer_height/scale))
    if side_bounds:
        # The inner edge stays outside the live face. Let the outer shoulder bleed.
        lower, upper = side_bounds
        mid = (fx+fr)/2
        if lower:
            left = max(left, round(mid+(lower-center)/scale))
        if upper < FRAME_W:
            right = min(right, round(mid+(upper-center)/scale))
    box = painted_box(person["src"], person["cutout"], [left,top,right,bottom], run.renderer)
    h = round((box[3]-box[1])*scale)
    scale = h/(box[3]-box[1])
    x = round(center - ((fx+fr)/2-box[0])*scale)
    y = FRAME_H-h
    sticker = {"src": person["src"], "crop": box, "cutout": person["cutout"], "h": h, "x": x, "y": y, "outline": 0}
    face = [round(x+(fx-box[0])*scale), round(y+(fy-box[1])*scale),
            round(x+(fr-box[0])*scale), round(y+(fb-box[1])*scale)]
    return sticker, face


def body_cover(run, route, host, note, main_emote):
    from cover_compose import layouts
    from cover_face_crop import frame_face
    from cover_side import frame_window, protect_live_background
    if any(g.get("portrait_only") or g.get("kind") in ("avatar", "face") for g in run.pack):
        return run.fail(route, "GUESTS_DO_NOT_FIT:BODY_REQUIRED")
    if len(run.pack) > 2:
        return run.fail(route, "GUESTS_DO_NOT_FIT:BODY_SLOTS")
    template = run.column.template
    figures = []
    source = dict(host.get("spec") or {}, frame=run.frame)
    if "blur" in source:
        source["blur_src"] = [*source.get("blur_src", []), *source.pop("blur")]
    if host["kind"] == "frame":
        face = host["face"]
        top = host.get("head_top")
        if top is None:
            return run.fail(route, "HEAD_TOP_UNMEASURED")
        guest_punch = bool(run.speakers and run.speakers[-1] in [g["name"] for g in run.pack])
        framing = dict(template["framing"], face_frac=.43 if template["text"]=="top" else .28, face_x_frac=.36 if guest_punch else .5, face_top_frac=.58 if template["text"]=="top" else .1)
        if template.get("_recrop"):
            framing.update(face_frac=template["framing"]["face_frac"], face_top_frac=template["framing"]["face_top_frac"])
        made, why = layouts.window(face, top, [], framing, chin_margin_frac=run.rules["frame_chin_margin_frac"])
        if not made:
            return run.fail(route, why)
        crop = frame_window(source, made["crop"], face, top, run.rules)
        source["crop"] = crop
        protect_live_background(run, source)
        hf = frame_face(face, crop)
        if host.get("clean_rects"):
            # Keep the original host pixels inside the verified strip; extend only its outer edges
            # behind the side figures when a 16:9 crop would bring the excluded people back.
            clean = host["clean_rects"][0]
            with Image.open(run.frame) as raw:
                raw = raw.convert("RGB")
                strip = raw.crop(tuple(clean))
                padded = strip.resize(raw.size)
                padded.paste(strip, tuple(clean[:2]))
                for side, region in [(0, (0,clean[1],clean[0],clean[3])),
                                     (strip.width-1, (clean[2],clean[1],raw.width,clean[3]))]:
                    if region[2]>region[0]:
                        padded.paste(strip.crop((side,0,side+1,strip.height)).resize((region[2]-region[0],strip.height)),region[:2])
                path = os.path.join(run.out, "clean-frame.png")
                padded.save(path)
            source["frame"] = path
        host_ref = {"kind":"picture", "src":source["frame"], "face":face}
    else:
        source["crop"] = [0,0,FRAME_W]
        protect_live_background(run, source)
        sticker, hf = body_layer(run, host, FRAME_W//2, 300, 840)
        figures.append(sticker)
        host_ref = {"kind":"layer", "src":host["src"], "crop":sticker["crop"], "face":host["face"]}
    centers = [round(hf[0]/2), round((hf[2]+FRAME_W)/2)]
    if len(run.pack)==1:
        centers = [centers[0] if sum(hf[::2])>=FRAME_W else centers[1]]
    guests = sorted(run.pack, key=lambda g: run.row.index(g["name"]))
    # Keep the final speaker on the right where the feed-safe text area leaves room for the punch.
    if len(guests)==2 and run.speakers and run.speakers[-1] == guests[0]["name"]:
        guests.reverse()
    faces = {run.host_name:hf}
    for guest, cx in zip(guests, centers, strict=True):
        if template["text"] == "bottom" and guest["name"] not in run.speakers:
            cx = min(cx, 240) if cx < hf[0] else max(cx, FRAME_W-240)
        if run.speakers and guest["name"] == run.speakers[-1] and cx > hf[2]:
            cx = min(cx, max(hf[2]+140, 1180))
        face_height = min(hf[3]-hf[1], 156) if len(guests)==2 else hf[3]-hf[1]
        slot = (0, hf[0]) if cx < hf[0] else (hf[2], FRAME_W)
        figure, face = body_layer(run, guest, cx, face_height,
                                  layer_height=900 if template["text"]=="bottom" else 800, side_bounds=slot)
        if not (slot[0] <= face[0] < face[2] <= slot[1]):
            raise ValueError("GUEST_FACE_OUTSIDE_SIDE")
        figures.append(figure)
        faces[guest["name"]] = face
    ordered = sorted(faces, key=lambda n: faces[n][0])
    measured = [faces[g["name"]] for g in run.pack]
    run.people_faces[route], run.people_used[route] = faces, list(run.pack)
    run.sides[route] = ("middle" if len(guests)==2 else "left" if ordered[0]==run.host_name else "right")
    run.plans[route] = {"row":ordered, "crop":source["crop"], "layout":"bodies",
                        **({"clean_crop":host["clean_rects"][0]} if host.get("clean_rects") else {})}
    spec = {**source, "id":route, "stickers":figures, "subdue_frame":False, "composition":"collab_bodies",
            **run.column.text(route,run.lines), "face":hf, "keep":measured, "free_text_zones":True,
            "background_face_coverage":"clean-source-and-layers"}
    spec["lines"] = anchor(spec["lines"],run.speakers,{n:faces[n] for n in ordered},run.host_name)
    run.specs.append((route,spec,note+"；嘉宾用素材包的官方图；从左到右 "+"、".join(ordered),main_emote,host_ref,measured))


def cover(run, route, host, note, main_emote=None, blur=None):
    template = run.column.template
    if template["pack_layout"] == "bodies":
        return body_cover(run, route, host, note, main_emote)
    if template["pack_layout"] == "split":
        return cover_split.cover(run, route, host, note, main_emote, blur)
    return collage(run, route, host, note, main_emote, blur, template["pack_layout"])


def frame_size(path):
    """(width, height) of an image file when present, else the 1920x1080 cover canvas."""
    if not os.path.exists(path):
        return FRAME_W, FRAME_H
    with Image.open(path) as im:
        return im.size


def screenshot(run, hf, blur, *, head_top=None, spec=None):
    """Prepare the host's source-frame panel for `pack`: exclude detected other people in source pixels."""
    run.pack_frame_excluded = False
    w, h = frame_size(run.frame)
    others, err = _source_other_people(run.job, hf, w, h)
    if err:
        return run.fail("screenshot", err)
    host = {"kind": "frame", "src": run.frame, "face": hf, "head_top": head_top, "spec": spec or {}}
    if others:
        rects = clean_rects(hf, others, w, h)
        if not rects:
            return run.fail("screenshot", "PACK_FRAME_CONTAINS_OTHER_PERSON")
        run.pack_frame_excluded = True
        return cover(run, "screenshot", dict(host, clean_rects=rects),
                     "直播截图，弹幕框模糊", blur=blur)
    return cover(run, "screenshot", host, "直播截图，弹幕框模糊", blur=blur)


def game_host(run, spec):
    """A confirmed game with no live model may use her verified official picture."""
    if err := source_guest_preflight(run.job):
        return run.fail("screenshot", err)
    w, h = frame_size(run.frame)
    persons = _checked_boxes(run.job["source_person_boxes"], w, h)
    guests = _checked_boxes(run.job["source_guest_boxes"], w, h)
    if persons is None or guests is None:
        return run.fail("screenshot", "PACK_FRAME_GUESTS_UNCHECKED")
    if any(_is_real_other_person(box, (), w, h) for box in (*persons, *guests)):
        return run.fail("screenshot", "PACK_FRAME_CONTAINS_OTHER_PERSON")
    layers, dropped = usable([run.job["host_asset"]] if run.job.get("host_asset") else [], run.pack_sha)
    measured, unread = faces(layers, run.out, run.pack_read_face)
    if not measured:
        run.pack_dropped.extend([*dropped, *unread])
        return run.fail("screenshot", "HOST_FACE_NOT_FOUND")
    return cover(run, "screenshot", dict(measured[0], kind="layer", cutout="alpha", cut_bottom=True), "游戏截图与官方头像",
                 None, [*spec.get("blur", []), *spec.get("blur_src", [])])


def cutout_ref(run):
    """Return `(ref_src_path, error_code)` for pack `cutout`: crop reference to clean source rect if others exist."""
    if err := source_guest_preflight(run.job):
        return None, err
    w, h = frame_size(run.frame)
    hf, _ = run.head()
    if hf is None:
        return None, "HOST_FACE_NOT_FOUND"
    others, err = _source_other_people(run.job, hf, w, h)
    if err:
        return None, err
    if not others:
        return run.frame, None
    rects = clean_rects(hf, others, w, h)
    if not rects:
        return None, "PACK_FRAME_CONTAINS_OTHER_PERSON"
    ref_src = os.path.join(run.out, "ref-cutout.png")
    with Image.open(run.frame) as im:
        im.crop(tuple(rects[0])).save(ref_src)
    return ref_src, None


def sticker_region(run, face, region):
    """Return `(crop_region, error_code)` for pack `ai_sticker`: clip reference inside a clean source rect."""
    w, h = frame_size(run.frame)
    others, err = _source_other_people(run.job, face, w, h)
    if err:
        return None, err
    if not others:
        return region, None
    rects = clean_rects(face, others, w, h)
    if not rects:
        return None, "PACK_FRAME_CONTAINS_OTHER_PERSON"
    rx0, ry0, rx1, ry1 = rects[0]
    clipped = [max(region[0], rx0), max(region[1], ry0), min(region[2], rx1), min(region[3], ry1)]
    contains = clipped[0] <= face[0] and face[2] <= clipped[2] and clipped[1] <= face[1] and face[3] <= clipped[3]
    return (clipped if contains else [rx0, ry0, rx1, ry1]), None


def cutout(run, host_face, figures):
    """The cut-out route with pack guests: the host's cut-out figure in her panel (source exclusion runs pre-gen)."""
    if err := source_guest_preflight(run.job):
        return run.fail("cutout", err)
    located = host_face(run.job, run.cut_png, run.out)
    fig = next((f for f in figures(run.cut_png, run.renderer, raw=True)
                if located and f[0] <= (located[0] + located[2]) / 2 <= f[2] and f[1] <= (located[1] + located[3]) / 2 <= f[3]), None)
    if fig is None:
        return run.fail("cutout", "HOST_FACE_NOT_FOUND" if located is None else "HOST_FACE_NOT_ON_HER_FIGURE")
    return cover(run, "cutout", {"kind": "layer", "src": run.cut_png, "cutout": "auto", "fig": fig, "face": located},
                 "CPA 生图只去掉截图背景（人物不改）")


def drawn(run, sticker_png, face):
    """The sticker route with pack guests: the drawn sticker of the host in her panel (`face`: her face in it, or None)."""
    if not face:
        return run.fail("ai_sticker", "STICKER_HOST_FACE_UNAVAILABLE")
    return cover(run, "ai_sticker", layer_host(run, sticker_png, "auto", face), f"CPA 生图画的这一刻 Q 版贴纸当{HOST}")


def row_facts(run, route, row):
    """What a candidate's row says about the pack: pictures the host did not have, and who stands on this candidate
    (who they are is the manifest's word, not a reading of the picture)."""
    if run.pack_dropped:
        row["guest_assets_dropped"] = run.pack_dropped
    if run.portrait_skipped.get(route):
        row["portrait_options_skipped"] = run.portrait_skipped[route]
    if route in run.people_faces:
        row["guests_on_cover"] = [{"name": g["name"], "asset_id": g["asset_id"], "sha256": g["sha256"], "source_url": g["source_url"],
                                   "face": run.people_faces[route][g["name"]], "face_from": g["face_from"]} for g in run.people_used.get(route, run.pack)]
        row["expected_guest_count"] = len(run.pack)
