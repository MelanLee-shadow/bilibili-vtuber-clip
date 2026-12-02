"""Frame a live screenshot and place the words around its measured face."""
from PIL import Image

import cover_face_crop as crop_mod
from cover_compose import layouts
import cover_text_fit as text_fit

FRAME_W, FRAME_H = 1920, 1080


def plan(face, head_top, keep, rules, template, src_w=FRAME_W, src_h=FRAME_H):
    """Choose a window entirely inside the live frame."""
    return layouts.window(face, head_top, keep, template["framing"], src_w=src_w, src_h=src_h,
                          chin_margin_frac=rules["frame_chin_margin_frac"], floor_frac=rules["face_floor_frac"])


def read_frame_spec(job):
    """Read same-frame measurements; identify registered room graphics directly when localization missed them."""
    import json
    with open(job["screenshot_spec"], encoding="utf-8") as fh:
        spec = json.load(fh)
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
            for key in ("avoid_src", "blur_src"):
                spec[key] = [*spec.get(key, []), *room["bars"]]
    return spec


def frame_window(spec, crop, face, head_top, rules, keep=(), *, side_fraction=None):
    """Keep the head, jaw and other people, then move the real window away from room UI."""
    with Image.open(spec["frame"]) as im:
        w, h = im.size
    margin = round((face[3]-face[1]) * rules["frame_chin_margin_frac"])
    regions = [*keep, [face[0], head_top if head_top is not None else 0, face[2], min(h, face[3]+margin)]]
    protected = [min(r[0] for r in regions), min(r[1] for r in regions),
                 max(r[2] for r in regions), max(r[3] for r in regions)]
    anchor = ((face[0]+face[2])/2, side_fraction) if side_fraction else None
    return layouts.avoid_ui(crop, protected, spec.get("avoid_src", ()), w, h,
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

def apply_window(run, spec, face, head_top):
    made = run.plans["screenshot"]
    template = run.column.template or {}
    fraction = template["framing"]["face_x_frac"] if template.get("text") in ("left", "right") else None
    crop = frame_window(spec, made["crop"], face, head_top, run.rules, spec.get("keep") or [], side_fraction=fraction)
    placed = crop_mod.frame_face(face, crop)
    made.update(crop=crop, face=placed, face_px=placed[3]-placed[1])
    crop_mod.apply_crop(spec, crop)
