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


def _meets(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def both_readings(job, face):
    """The host face as both vision readings of this frame see it: the head locate's box joined with the frame pick's
    face box (spec `face_src`) where they overlap.  2026-12-02 (926880, U608 admin): the two readings of one frame put
    her chin 67 px apart, and the window cut at the higher one cut her chin off; keeping both keeps the chin."""
    if not face or not job.get("screenshot_spec"):
        return face
    found = [b for b in read_frame_spec(job).get("face_src") or () if len(b) == 4 and _meets(b, face)]
    return [min(b[i] for b in (face, *found)) for i in (0, 1)] + [max(b[i] for b in (face, *found)) for i in (2, 3)]


def background_window(job, frame):
    """The window of the live frame behind drawn layers (cut-out, AI sticker): the same least-UI window as the
    screenshot's, keeping the measured faces in view.  2026-12-03 (895910, 模糊块难看，画面能裁掉的部分就裁掉): the sticker cover showed the whole frame, its blurred chat column a big grey block.  None (whole frame) when
    the frame has no measured face or no UI to avoid."""
    spec = read_frame_spec(job)
    faces = [b for b in spec.get("face_src") or () if len(b) == 4]
    if not faces or not spec.get("avoid_src"):
        return None
    with Image.open(frame) as im:
        w, h = im.size
    required = [min(b[0] for b in faces), min(b[1] for b in faces), max(b[2] for b in faces), max(b[3] for b in faces)]
    return layouts.avoid_ui([0, 0, w], required, spec["avoid_src"], w, h, bars=spec.get("room_bars_src", ()))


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
