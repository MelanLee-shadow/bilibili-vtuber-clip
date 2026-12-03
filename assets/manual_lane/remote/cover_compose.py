"""Which composition template each cover candidate is made in (step 6, 70-cover; cover_candidates.py on the media host).

Owner 2026-10-31, 2026-11-13, 2026-11-25: the covers all looked the same (one line top left, one line lower right, the
same picture).  The channel's table (job "layouts": cover_layout_templates.json) lists the compositions; the shared
selector cover_layout_rotation (uploaded beside this tool; the skill renderer uses the same module) orders applicable
templates while excluding recent and same-session families. In the normal lane `layout_target` pins the composition
chosen before writing; this module reports its refusal and capacity to the caller before any next composition is tried.
The taken candidate is measured and judged; its row carries the selection
("cover_layout") and the PROCESS line ("cover_layout_note").
"""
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


def recrops(route, template, rules):
    """The template's own framing, then (a screenshot beside the face only) tighter windows that let the face move to
    its side of the cover: a recrop costs no model call, so it comes before rewriting the words (U608)."""
    yield template
    if route != "screenshot" or template["text"] not in ("left", "right"):
        return
    for frac in rules.get("side_recrop_face_frac") or ():
        if frac > template["framing"]["face_frac"]:
            yield {**template, "framing": {**template["framing"], "face_frac": frac}}


def compose(run, route, make):
    """Make `route`'s candidate in the first template that fits; append its judged row to run.rows, or record why
    none could be made (a renderer refusal in every template keeps status RENDER_FAILED: the caller shortens the words)."""
    tried = []
    attempts = []
    draw_failed = [False]
    last_row = [{}]

    def attempt(template):
        run.column.template = template
        if route == "cutout":                          # the cut-out's layers are made again (the sticker reads them)
            run.group_failed, run.group_failure = False, None
        tried.append(template["template_id"])
        n_specs, n_failed = len(run.specs), len(run.failed)
        make()
        if len(run.specs) > n_specs:
            item = run.specs.pop()
            row = run.draw(*item)
            last_row[0] = row
            if row.get("status") != "RENDERED":
                draw_failed[0] = True
                reason = row.get("failure") or "RENDER_FAILED"
                attempts.append(reason)
                raise layouts.TemplateRefused(reason)
            return {"punch": row["punch_font_size"], "row": row, "item": item}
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
        why = layouts.not_applicable(template, known)
        if why:
            text_related = why.startswith(("字数：", "封面字没有拆成竖列"))
            cap = cover_capacity.describe(cover_capacity.capacity(run.renderer, run.table, template, run.rules))
            run.fail(route, f"{'LAYOUT_TEXT_REFUSED' if text_related else 'LAYOUT_INAPPLICABLE'}: {target}: {why}；{cap}")
            if text_related:
                run.failed[-1]["status"] = "RENDER_FAILED"
            run.layouts[route] = {"failure": run.failed[-1]["failure"], "tried": [target]}
            return
        floor = layouts.punch_floor(run.table, template, known)
        refusals, result = [], None
        for framed in recrops(route, template, run.rules):
            try:
                made = attempt(framed)
                if int(made["punch"]) < run.renderer.MIN_PUNCH:
                    raise layouts.TemplateRefused(f"RENDER_REFUSED: {made['punch']}px < {run.renderer.MIN_PUNCH}px")
                if int(made["punch"]) < floor and not run.job.get("layout_accept_soft"):
                    raise layouts.TemplateRefused(f"punch_below_floor: {made['punch']}px < {floor}px")
                result, template = made, framed
                break
            except layouts.TemplateRefused as exc:
                spec = last_row[0].get("spec")
                capacity = cover_capacity.capacity(run.renderer, run.table, framed, run.rules, spec,
                                                     run.job.get("recent_style_ids") or ())
                refusals.append((exc, capacity, framed))
                if not ("RENDER_REFUSED" in str(exc) or "punch_below_floor" in str(exc)):
                    break                       # not the words: another crop would not change it
            except RouteFailed as exc:
                refusals = [(exc, None, framed)]
                break
        if result is None:
            run.column.template = None
            exc, capacity, framed = max(refusals, key=lambda item: (item[1] or {}).get("zone_limits", {}).get("punch_chars", -1))
            if capacity is None:
                capacity = cover_capacity.capacity(run.renderer, run.table, framed, run.rules)
            text_related = "RENDER_REFUSED" in str(exc) or "punch_below_floor" in str(exc)
            code = "LAYOUT_TEXT_REFUSED" if text_related else "LAYOUT_INAPPLICABLE"
            crops = f"（试过裁切：脸高 {'、'.join(str(f['framing']['face_frac']) for _, _, f in refusals)}）" if len(refusals) > 1 else ""
            failure = (f"{code}: {target}: {exc}{crops}；{cover_capacity.describe(capacity)}"
                       if not isinstance(exc, RouteFailed) else str(exc))
            run.fail(route, failure)
            run.failed[-1]["capacity"] = capacity
            if text_related:
                run.failed[-1]["status"] = "RENDER_FAILED"
            run.layouts[route] = {"failure": failure, "tried": tried}
            return
        recropped = template["framing"] != next(item for item in run.table["templates"] if item["template_id"] == target)["framing"]
        selection = {"template_id": target, "text": template["text"], "rows": template["rows"], "recropped": recropped,
                     "framing": dict(template["framing"]), "table_sha256": run.table.get("table_sha256"),
                     "facts": {key: value for key, value in known.items() if key != "lines"},
                     "history": run.job.get("template_history") or [],
                     "session_history": run.job.get("template_session_history") or [],
                     "punch_px": int(result["punch"]), "punch_floor_px": floor, "skipped": [],
                     "fallback": "punch_below_floor" if int(result["punch"]) < floor else None}
        run.column.template = None
        selection["tried"] = tried
        run.layouts[route] = selection
        row = result["row"]
        row.update(punch_floor_px=floor, punch_below_floor=int(result["punch"]) < floor, cover_layout=selection,
                   cover_layout_note=layouts.describe(selection))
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
    run.layouts[route] = selection
    row = result["row"]
    row["punch_floor_px"] = layouts.punch_floor(run.table, template, known)   # this template's floor
    row["punch_below_floor"] = row["punch_font_size"] < row["punch_floor_px"]
    row["cover_layout"] = selection
    row["cover_layout_note"] = layouts.describe(selection)
    run.rows.append(run.judge_row(row, *result["item"]))
