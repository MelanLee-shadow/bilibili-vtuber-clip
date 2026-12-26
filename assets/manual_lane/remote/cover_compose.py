"""Which composition template each cover candidate is made in (step 6, 70-cover; cover_candidates.py on the media host).

Owner 2026-10-31, 2026-11-13, 2026-11-25: the covers all looked the same (one line top left, one line lower right, the
same picture).  The channel's table (job "layouts": cover_layout_templates.json) lists the compositions; the shared
selector cover_layout_rotation (uploaded beside this tool; the skill renderer uses the same module) orders applicable
templates while excluding recent and same-session families. In the normal lane `layout_target` pins the composition
chosen before writing; this module reports its refusal and capacity to the caller before any next composition is tried.
The taken candidate is measured and judged; its row carries the selection
("cover_layout") and the PROCESS line ("cover_layout_note").
"""
from contextlib import contextmanager
import importlib.util
import os

try:
    import cover_capacity
except ModuleNotFoundError:
    _capacity_spec = importlib.util.spec_from_file_location("cover_capacity", os.path.join(os.path.dirname(__file__), "cover_capacity.py"))
    cover_capacity = importlib.util.module_from_spec(_capacity_spec)
    _capacity_spec.loader.exec_module(cover_capacity)

try:
    import cover_layout_rotation as layouts           # uploaded beside this tool (step6_cover._render_cover)
except ModuleNotFoundError:                          # run from the repository: the shared module itself
    _path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "src", "autoslice",
                         "cover_layout_rotation.py")
    _spec = importlib.util.spec_from_file_location("cover_layout_rotation", _path)
    layouts = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(layouts)

# failures that do not depend on the template: trying the next one would only repeat them (and a generation is not asked
# again: cover_candidates.generate reuses an unchanged request)
ROUTE_FAILURES = ("IMAGE_EDIT_", "HOST_FACE_NOT_FOUND", "HOST_FACE_NOT_IN_FRAME", "HOST_FACE_NOT_ON_HER_FIGURE",
                  "STICKER_HOST_FACE_UNAVAILABLE", "PEOPLE_LAYERS_UNAVAILABLE", "PACK_FRAME_CONTAINS_OTHER_PERSON",
                  "PACK_FRAME_GUESTS_UNCHECKED", "GUESTS_DO_NOT_FIT:PORTRAIT_UNUSABLE")
# ... unless the failure under that prefix is the template's own (the cut-out reports its placement under
# PEOPLE_LAYERS_UNAVAILABLE: a template that leaves her picture's bottom cut inside the canvas, cover_layout.place_solo)
TEMPLATE_FAILURES = ("FIGURE_CUT_ENDS_ABOVE_FRAME_BOTTOM",)
CLEAN_CROP_FAILURES = (
    "COLLAB_CLEAN_CROP_TOO_SMALL",
    "PANEL_FRAME_TOO_SMALL_FOR_PANEL",
    "PANEL_HOST_FACE_OUTSIDE_FRAME_REACH",
)
TEMPLATE_SKIP_FAILURES = (
    "COLLAB_LAYOUT_REQUIRES_TWO_GUESTS",
    "COLLAB_LAYOUT_REQUIRES_SCREENSHOT",
    "PORTRAIT_ONLY",
    "GUESTS_DO_NOT_FIT:LINE_TOO_WIDE",
    "GUESTS_DO_NOT_FIT:PUNCHLINE_TOO_WIDE",
)


def _is_clean_crop_only(route, run, exc, attempts, draw_failed):
    """True only when every refused template failed due to the clean-crop constraint, never a render/text refusal."""
    failure = str(exc)
    if not (isinstance(exc, layouts.TemplateRefused) and route == "screenshot"
            and getattr(run, "pack_frame_excluded", False) and not draw_failed
            and "RENDER_REFUSED" not in failure and "PIXEL_AUDIT_FAILED" not in failure):
        return False
    if not attempts:
        return any(code in failure for code in CLEAN_CROP_FAILURES)
    saw_clean = any(any(code in f for code in CLEAN_CROP_FAILURES) for f in attempts)
    all_geom_or_skip = all(any(code in f for code in (*CLEAN_CROP_FAILURES, *TEMPLATE_SKIP_FAILURES)) for f in attempts)
    return saw_clean and all_geom_or_skip


class RouteFailed(Exception):
    """The route cannot be made in any template (not a ValueError: the selector does not pass it over)."""


def load(job):
    return layouts.load_table(job["layouts"])


def facts(run, route):
    """What the templates are matched against for this route's candidate (cover_layout_rotation.not_applicable)."""
    game_face = run.head()[0] if run.pack and route == "screenshot" and hasattr(run, "game_screen") else None
    small_game_host = bool(getattr(run, "game_screen", False) and (not game_face or game_face[3]-game_face[1] < run.floor_px))
    return {"small_game_host": small_game_host, "people": "panels" if run.pack else "together" if run.guest_boxes else "solo",
            "people_count": 1 + len(run.pack or run.guest_boxes or []), "wordy": bool(run.job.get("wordy")),
            "lines": [ln["text"] for ln in run.lines], "column_rows": len(run.column.rows) >= 2, "route": route,
            "fans_emote": route == "emote" and bool(run.job.get("fans_emote")), "watching": False,
            # A rewritten or otherwise unattributed line may belong to a guest.  Do not place it over a distant host
            # just because the subtitle reader could not identify its speaker.
            "guest_line": bool(run.pack and (len(run.speakers) != len(run.lines)
                                              or any(s != run.host_name for s in run.speakers)))}


def recrops(route, template, rules, *, enlarge=False):
    """Try bounded, template-directed windows with the same source pictures."""
    if not enlarge:
        yield template
    if route not in ("screenshot", "emote", "cutout", "ai_sticker"):
        return
    framing, text = template["framing"], template["text"]
    if enlarge:
        if text in ("top", "bottom", "diagonal"):
            top = framing.get("face_top_frac")
            if top is None:
                top = {"top": 0.55, "bottom": 0.02, "diagonal": 0.30}[text]
            for frac in rules.get("side_recrop_face_frac") or ():
                if frac > framing["face_frac"]:
                    yield {**template, "_recrop": True, "framing": {**framing, "face_frac": frac, "face_top_frac": top}}
    elif text in ("left", "right"):
        for frac in rules.get("side_recrop_face_frac") or ():
            if frac > framing["face_frac"]:
                yield {**template, "_recrop": True, "framing": {**framing, "face_frac": frac}}
    elif text in ("top", "bottom", "diagonal"):
        for factor, top in ((0.75, 0.55 if text == "top" else 0.02 if text == "bottom" else 0.30),
                            (0.55, 0.68 if text == "top" else 0.0 if text == "bottom" else 0.36)):
            yield {**template, "_recrop": True, "framing": {**framing, "face_frac": framing["face_frac"] * factor,
                                                             "face_top_frac": top}}


@contextmanager
def reuse_recrop(job, enabled):
    """A layered recrop may reuse prior pictures and readings, never buy another one."""
    keys = ("layout_reuse_only", "_recrop_cache_only")
    previous = {key: job[key] for key in keys if key in job}
    if enabled:
        job.update({key: True for key in keys})
    try:
        yield
    finally:
        if enabled:
            for key in keys:
                job.pop(key, None)
            job.update(previous)


def host_face_height(row):
    """The visible host face already mapped by draw, before the one candidate judgement."""
    box = row["spec"].get("main_face")
    if box and 0 <= box[0] < box[2] <= layouts.FRAME_W and 0 <= box[1] < box[3] <= layouts.FRAME_H:
        return box[3] - box[1]
    return None


def record_actual_layout(selection, row):
    render = row.get("render") or {}
    actual = render.get("actual_layout") or render.get("style_selection", {}).get("actual_layout")
    if actual is not None:
        actual = layouts.measured_layout(actual, render.get("composition"))
        render["actual_layout"] = actual
        selection.update(actual_layout=actual, family=layouts.layout_family(actual))


def stack_corner(run, item, row):
    """A solo subject that leaves too little room for the words can still sit below the live face."""
    if item[0] != "emote" or not run.job.get("stack") or not run.job.get("solo_host"):
        return None
    route, spec, _, main, ref, guest = item
    area = spec.get("emote_subject")
    if (guest or run.guest_boxes or run.job.get("peers") or run.job.get("needed_on_cover")
            or len(spec.get("stickers", [])) != 1 or (not area and (not ref or ref["kind"] != "picture"))):
        return None
    stack = row.get("render", {}).get("style_selection", {}).get("stack", {})
    if stack.get("status") != "AWAITING_OWNER" and not str(row.get("failure")).startswith("RENDER_REFUSED: STACK_NO_ROOM"):
        return None
    face, _ = run.head()
    if not face:
        return None
    from PIL import Image
    from cover_face_crop import frame_face
    with Image.open(run.frame) as image:
        crop = [0, 0, image.width]
    live = frame_face(face, crop)
    if live[3] - live[1] < run.floor_px or live[3] >= layouts.FRAME_H:
        return None
    # Keep a cut edge on its original side. Reserve the full width under the chin
    # so even a later horizontal pan of the frame cannot bring a face onto the sticker.
    layer, = spec["stickers"]
    right = layer["x"] > 0
    if area and area[0] > 0 and area[2] < layouts.FRAME_W:
        right = live[0] + live[2] >= layouts.FRAME_W
    a, b, c, d = layer["crop"]
    x, y, w, h = layouts.corner_emote(c-a, d-b, "left" if right else "right",
                                     [[0, 0, layouts.FRAME_W, live[3]]], side=right)
    sticker = dict(layer, x=x, y=y, h=h)
    corner = {"id": route, "frame": run.frame, "crop": crop, "stickers": [sticker],
              "layout": "left" if right else "right", "free_text_zones": True, "blur": [], "blur_src": [],
              "face": live, "keep": [], "fixed_corner": True, "emote_box": [x, y, x+w, y+h]}
    host = {"kind": "picture", "src": run.frame, "face": face}
    return route, corner, f"官方表情包 {main} 点缀直播主播，保留整段封面字", main, host, None


def compose(run, route, make, *, reframe_small_face=True):
    """Make `route`'s candidate in the first template that fits; append its judged row to run.rows, or record why
    none could be made (a renderer refusal in every template keeps status RENDER_FAILED: the caller shortens the words)."""
    tried = []
    attempts = []
    draw_failed = [False]
    last_row = [{}]

    def attempt(template, *, reuse_only=False):
        run.column.template = template
        if route == "cutout":                          # the cut-out's layers are made again (the sticker reads them)
            run.group_failed, run.group_failure = False, None
        tried.append(template["template_id"])
        n_specs, n_failed = len(run.specs), len(run.failed)
        cached = template.get("_recrop") and (reframe_small_face or route != "screenshot")
        with reuse_recrop(run.job, bool(cached or reuse_only)):
            try:
                make()
                if len(run.specs) > n_specs:
                    item = run.specs.pop()
                    row = run.draw(*item)
                    if route == "emote" and (corner := stack_corner(run, item, row)):
                        retry = run.draw(*corner)
                        if retry.get("status") == "RENDERED":
                            item, row = corner, retry
                            run.plans[route] = row["crop_plan"] = {"mode": "corner", "crop": item[1]["crop"],
                                                                   "emote_box": item[1]["emote_box"]}
                    last_row[0] = row
                    if row.get("status") != "RENDERED":
                        draw_failed[0] = True
                        reason = row.get("failure") or "RENDER_FAILED"
                        attempts.append(reason)
                        if reason.startswith("COVER_RENDERER_OUTDATED"):
                            raise RouteFailed(reason)
                        raise layouts.TemplateRefused(reason)
                    return {"punch": row["punch_font_size"], "row": row, "item": item}
            except ValueError as exc:
                if str(exc).startswith("GUEST_FACE_LOOKUP_FAILED"):
                    raise RouteFailed(str(exc)) from exc
                if str(exc) != "COVER_RECROP_LOCATE_CACHE_MISS":
                    raise
                reason = f"RENDER_REFUSED: {exc}"
                attempts.append(reason)
                raise layouts.TemplateRefused(reason) from exc
        failure = run.failed.pop()["failure"] if len(run.failed) > n_failed else "NO_CANDIDATE"
        if failure.startswith(ROUTE_FAILURES) and not any(t in failure for t in TEMPLATE_FAILURES):
            raise RouteFailed(failure)
        attempts.append(failure)
        raise layouts.TemplateRefused(failure)

    known = facts(run, route)
    target = run.job.get("layout_target")
    if target:
        template = next((item for item in run.table["templates"] if item["template_id"] == target), None)
        if template is None:
            raise ValueError(f"COVER_LAYOUT_TARGET_UNKNOWN:{target}")
        stack = run.job.get("stack")
        why = layouts.not_applicable(template, {**known, "before_cover_text": True} if stack else known)
        if why:
            text_related = why.startswith(("字数：", "封面字没有拆成竖列"))
            cap_obj = cover_capacity.capacity(run.renderer, run.table, template, run.rules)
            cap = cover_capacity.describe(cap_obj)
            run.fail(route, f"{'LAYOUT_TEXT_REFUSED' if text_related else 'LAYOUT_INAPPLICABLE'}: {target}: {why}；{cap}")
            run.failed[-1]["capacity"] = cap_obj
            if text_related:
                run.failed[-1]["status"] = "RENDER_FAILED"
            run.layouts[route] = {"failure": run.failed[-1]["failure"], "tried": [target]}
            return
        floor = layouts.punch_floor(run.table, template, known)
        short_cap = int(run.table.get("short_punch_chars") or 6)
        row_texts = ([str(r.get("text") or "") for r in (run.column.rows or [])] if template.get("rows") == "column"
                     else [str(x.get("text") if isinstance(x, dict) else x) for x in (known.get("lines") or [])])
        if (known.get("people") == "solo" and template.get("text") in ("left", "right")
                and row_texts and max(map(len, row_texts)) <= short_cap):
            floor = max(floor, 176)
        if stack:
            floor = run.renderer.MIN_PUNCH
        refusals, crop_attempts, result = [], [], None
        best_small = None
        initial = template

        def variants():
            yield from recrops(route, initial, run.rules)
            if best_small is not None:
                yield from recrops(route, initial, run.rules, enlarge=True)

        for framed in variants():
            last_row[0] = {}
            try:
                made = attempt(framed)
                if not stack and int(made["punch"]) < run.renderer.MIN_PUNCH:
                    raise layouts.TemplateRefused(f"RENDER_REFUSED: {made['punch']}px < {run.renderer.MIN_PUNCH}px")
                if not stack and int(made["punch"]) < floor and not run.job.get("layout_accept_soft"):
                    raise layouts.TemplateRefused(f"punch_below_floor: {made['punch']}px < {floor}px")
                face = host_face_height(made["row"]) if reframe_small_face else None
                if face is not None and face < (face_floor := round(run.rules["face_floor_frac"] * layouts.FRAME_H)):
                    crop_attempts.append({"framing": dict(framed["framing"]), "face_px": face,
                                          "result": f"face_below_floor: {face}px < {face_floor}px，保留作软候选"})
                    if best_small is None or face > best_small[0]:
                        best_small = face, made, framed
                    continue
                if face is None and best_small is not None:
                    crop_attempts.append({"framing": dict(framed["framing"]), "result": "通过，主播脸未测，无法比较大小"})
                    continue
                passed = {"framing": dict(framed["framing"]), "result": "通过"}
                if face is not None:
                    passed["face_px"] = face
                crop_attempts.append(passed)
                result, template = made, framed
                break
            except layouts.TemplateRefused as exc:
                spec = last_row[0].get("spec")
                capacity = last_row[0].get("capacity") or cover_capacity.capacity(
                    run.renderer, run.table, framed, run.rules, spec, run.job.get("recent_style_ids") or ())
                refusals.append((exc, capacity, framed))
                crop_attempts.append({"framing": dict(framed["framing"]), "result": str(exc)})
                if "COVER_LAYOUT_MISMATCH" in str(exc) and best_small is None:
                    break  # A different actual layout is not a request to rewrite the text.
                if best_small is None and not any(code in str(exc) for code in ("RENDER_REFUSED", "punch_below_floor", "PIXEL_AUDIT_TEXT_ON_FACE")):
                    break                       # not the words: another crop would not change it
            except RouteFailed as exc:
                refusals = [(exc, None, framed)]
                crop_attempts.append({"framing": dict(framed["framing"]), "result": str(exc)})
                break
        if result is None and best_small is not None:
            face, result, template = best_small
            if framed is not template:
                # Each draw writes the route's PNG, JPEG and audit layers at the same paths.
                result = attempt(template, reuse_only=True)
                crop_attempts.append({"framing": dict(template["framing"]), "face_px": face,
                                      "result": f"保留同一构图最大主播脸 {face}px，重渲复用图和看图结果"})
            if len(crop_attempts) == 1:
                crop_attempts[0]["result"] += "，没有适用的重裁窗口"
        if result is None:
            run.column.template = None
            exc, capacity, framed = max(refusals, key=lambda item: (
                bool((item[1] or {}).get("stack_refusal")), (item[1] or {}).get("zone_limits", {}).get("punch_chars", -1)))
            if capacity is None:
                capacity = cover_capacity.capacity(run.renderer, run.table, framed, run.rules)
            text_related = "COVER_LAYOUT_MISMATCH" not in str(exc) and any(code in str(exc) for code in ("RENDER_REFUSED", "punch_below_floor", "PIXEL_AUDIT_TEXT_ON_FACE"))
            code = "LAYOUT_TEXT_REFUSED" if text_related else "LAYOUT_INAPPLICABLE"
            crops = (f"（试过裁切：脸高 {'、'.join(str(f['framing']['face_frac']) for _, _, f in refusals)}；"
                     f"脸顶位置 {'、'.join(str(f['framing'].get('face_top_frac')) for _, _, f in refusals)}；"
                     f"脸横向位置 {'、'.join(str(f['framing'].get('face_x_frac')) for _, _, f in refusals)}）"
                     if len(refusals) > 1 else "")
            failure = (f"{code}: {target}: {exc}{crops}；{cover_capacity.describe(capacity)}"
                       if not isinstance(exc, RouteFailed) else str(exc))
            run.fail(route, failure)
            run.failed[-1]["capacity"] = capacity
            run.failed[-1]["cause"] = cover_capacity.frame_cause(exc)      # the machine-readable half of the text above
            if text_related:
                run.failed[-1]["status"] = "RENDER_FAILED"
            run.layouts[route] = {"failure": failure, "tried": tried}
            if reframe_small_face and len(crop_attempts) > 1:
                run.layouts[route]["recrop_attempts"] = crop_attempts
                run.failed[-1]["cover_layout_note"] = "重裁参数：" + "；".join(
                    f"{item['framing']}：{item['result']}" for item in crop_attempts)
            return
        recropped = template["framing"] != initial["framing"]
        selection = {"template_id": target, "text": template["text"], "rows": template["rows"], "recropped": recropped,
                     "framing": dict(template["framing"]), "table_sha256": run.table.get("table_sha256"),
                     "facts": {key: value for key, value in known.items() if key != "lines"},
                     "history": run.job.get("template_history") or [],
                     "session_history": run.job.get("template_session_history") or [],
                     "punch_px": int(result["punch"]), "punch_floor_px": floor, "skipped": [],
                     "fallback": "punch_below_floor" if int(result["punch"]) < floor else None}
        run.column.template = None
        selection["tried"] = tried
        if recropped or best_small is not None:
            selection["recrop_attempts"] = crop_attempts
        row = result["row"]
        if reframe_small_face:
            record_actual_layout(selection, row)
        if stack:
            selection.update(row["render"]["style_selection"]["cover_layout"])
        run.layouts[route] = selection
        crop_note = (f"；实际版式 {selection['family']}" if selection.get("family") else "") + ("；重裁参数：" + "；".join(f"{item['framing']}：{item['result']}" for item in selection["recrop_attempts"])
                     if "recrop_attempts" in selection else "")
        row.update(punch_floor_px=floor, punch_below_floor=int(result["punch"]) < floor, cover_layout=selection,
                   cover_layout_note=layouts.describe(selection) + crop_note)
        run.rows.append(run.judge_row(row, *result["item"]))
        return
    try:
        result, selection = layouts.select(
            run.table, known, attempt=attempt, history=run.job.get("template_history") or (),
            session_history=run.job.get("template_session_history") or (),
            content_sha256=run.job.get("content_sha256") or "0" * 16)
    except (RouteFailed, layouts.TemplateRefused) as exc:
        run.column.template = None
        failure = str(exc)
        if _is_clean_crop_only(route, run, exc, attempts, draw_failed[0]):
            run.layouts[route] = {"failure": "PACK_FRAME_CONTAINS_OTHER_PERSON", "detail": failure, "tried": tried}
            failure = "PACK_FRAME_CONTAINS_OTHER_PERSON"
        else:
            run.layouts[route] = {"failure": failure, "tried": tried}
        run.fail(route, failure)
        if isinstance(exc, layouts.TemplateRefused) and "RENDER_REFUSED" in str(exc):
            run.failed[-1]["status"] = "RENDER_FAILED"
        return
    template = result["template"]
    if tried[-1] != template["template_id"]:    # an earlier try was taken: made again (its files are current)
        result = attempt(template)
    run.column.template = None
    selection["tried"] = tried
    row = result["row"]
    if reframe_small_face:
        record_actual_layout(selection, row)
    run.layouts[route] = selection
    row["punch_floor_px"] = layouts.punch_floor(run.table, template, known)   # this template's floor
    row["punch_below_floor"] = row["punch_font_size"] < row["punch_floor_px"]
    row["cover_layout"] = selection
    row["cover_layout_note"] = layouts.describe(selection) + (f"；实际版式 {selection['family']}" if selection.get("family") else "")
    run.rows.append(run.judge_row(row, *result["item"]))
