"""A picture laid over the live frame does not sit on the frame host's head while her body shows below it (70-cover-layout; the
h1212-cover-glyph-sticker item 2).

2026-12-12, 213850: the AI sticker stood where the template puts a face (top centre), which was where the live host's head was in the
frame behind it; her neck and dress showed under the sticker.  The candidate judge said so (clean_layers false), the fallback chooser said
so, and it went out as the only candidate.  The live frame's host is measured before any layer is placed (cover_side.protect_live_background:
`live_host_blur` face, in cover pixels), so the composition can see it: a layer drawn over the frame (a sticker, a cut-out, an emote; not a
layer cut from the frame itself) that covers more than HEAD_COVER_MAX of her face while it covers the strip below her face less than
BODY_SHARE as much is the defect (a layer beside her that overlaps half her face and half her body down to the edge is not on her head).  The host's own layer is then moved sideways until it clears her face (the picture is the same one:
no new picture is drawn); when no side has room, or the layer is not the host's, the placement is refused (`refusal`), so the template is
not applicable to this picture and the next composition is tried with the same picture.  A layer that covers her face and her body
(it stands in for her) is no defect."""
from PIL import Image

W, H = 1920, 1080
HEAD_COVER_MAX = 0.2        # of the live host's face box a layer may cover: an edge over her cheek or hair is not on her head
BODY_SHARE = 0.5            # a layer that covers the strip under her face (as wide as the face, BODY_FACES faces tall) at least this share
BODY_FACES = 1.5            # of what it covers of her face stands in front of her, head and body, or beside her: not on her head
GAP = 30                    # the room left between a moved layer and her face
CODE = "STICKER_OVER_LIVE_HOST"


def alpha(renderer, sticker):
    """The pixels the renderer pastes for `sticker` (its own paste_sticker, outline included, the soft shadow left out)."""
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    renderer.paste_sticker(canvas, sticker)
    return canvas.getchannel("A").point(lambda a: 255 if a > 160 else 0)


def covered(mask, box):
    """The share of `box` the mask covers (0 for an empty box)."""
    x0, y0, x1, y1 = max(0, box[0]), max(0, box[1]), min(W, box[2]), min(H, box[3])
    if x0 >= x1 or y0 >= y1:
        return 0.0
    return mask.crop((x0, y0, x1, y1)).histogram()[255] / ((x1 - x0) * (y1 - y0))


def on_head(mask, face):
    """Whether a layer with these pixels sits on the head of the host whose face box is `face` while her body shows."""
    body = [face[0], face[3], face[2], round(face[3] + BODY_FACES * (face[3] - face[1]))]
    head = covered(mask, face)
    return head > HEAD_COVER_MAX and covered(mask, body) < BODY_SHARE * head


def place(run, route, spec):
    """Move the host's layer off the live host's head, or record why the placement is refused (spec["over_live_head"]); nothing when
    no layer sits on her head.  `run.renderer` pastes the layers; the move is recorded in the route's plan."""
    protection = spec.get("live_host_blur") or {}
    face = protection.get("face")
    if protection.get("state") != "present" or not face:
        return
    own = spec.get("face")
    for index, sticker in enumerate(spec.get("stickers") or []):
        if sticker.get("src") == spec.get("frame"):
            continue                                         # a piece of the frame itself (a guest kept from the same frame)
        mask = alpha(run.renderer, sticker)
        if not on_head(mask, face):
            continue
        box = mask.getbbox()
        is_host = bool(own) and box and box[0] <= (own[0] + own[2]) / 2 <= box[2] and box[1] <= (own[1] + own[3]) / 2 <= box[3]
        moved = _move(run, spec, index, mask, face) if is_host else None
        if moved is None:
            spec["over_live_head"] = {"refused": f"{CODE}: 第 {index + 1} 层盖住画面里主播的头（{covered(mask, face):.0%}），"
                                                 f"她的身子仍露在下面，两侧都放不开"}
            return
        spec["over_live_head"] = moved
        run.plans.setdefault(route, {})["over_live_head"] = moved


def _move(run, spec, index, mask, face):
    """Shift layer `index` sideways (the nearer side first) until it clears `face` by GAP and covers no other kept face; the move, or
    None when neither side has room."""
    box = mask.getbbox()
    width = box[2] - box[0]
    others = [k for k in spec.get("keep") or [] if k != face]
    for dx in sorted((face[0] - GAP - width - box[0], face[2] + GAP - box[0]), key=abs):
        if box[0] + dx < 0 or box[2] + dx > W:
            continue
        shifted = Image.new("L", (W, H), 0)
        shifted.paste(mask, (dx, 0))
        if any(covered(shifted, k) > HEAD_COVER_MAX for k in others):
            continue
        sticker = spec["stickers"][index]
        sticker["x"] = int(sticker["x"]) + dx
        spec["face"] = [spec["face"][0] + dx, spec["face"][1], spec["face"][2] + dx, spec["face"][3]]
        plan = run.plans.get(spec.get("id")) or {}
        if plan.get("layer_xy"):
            plan["layer_xy"] = [plan["layer_xy"][0] + dx, plan["layer_xy"][1]]
        if plan.get("face"):
            plan["face"] = [plan["face"][0] + dx, plan["face"][1], plan["face"][2] + dx, plan["face"][3]]
        return {"moved_px": dx, "live_face": list(face), "head_covered_before": round(covered(mask, face), 3)}
    return None


def refusal(spec):
    """The refusal `place` recorded for this spec ("" when none): the picture is not a candidate in this composition."""
    return (spec.get("over_live_head") or {}).get("refused", "")
