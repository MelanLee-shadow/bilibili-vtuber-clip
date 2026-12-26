"""Template text capacity from the table and the actual cover renderer.

The renderer owns the line limits and its text zones.  Query its existing format
check and nested zone functions so the writer does not keep a second set of
pixel constants.  A zone is known only after the face has been measured.
"""

import ast
import inspect
import math
import textwrap
from types import CodeType, FunctionType


def face_text_zones(host, faces, keep):
    """Replace a measured guest's enclosing body box with that face; retain unknown regions conservatively."""
    remaining = [list(box) for box in dict.fromkeys(tuple(box) for box in keep)]
    measured = [list(face) for face in dict.fromkeys(tuple(face) for face in faces if face is not None)]
    for face in measured:
        enclosing = [i for i, box in enumerate(remaining)
                     if box[0] <= face[0] and box[1] <= face[1] and box[2] >= face[2] and box[3] >= face[3]]
        if enclosing:
            smallest = min(enclosing, key=lambda i: (remaining[i][2] - remaining[i][0]) * (remaining[i][3] - remaining[i][1]))
            remaining.pop(smallest)
    return list(host), [list(box) for box in dict.fromkeys(tuple(box) for box in [*measured, *remaining])], bool(measured)


def _limit(renderer, *, rows=False):
    for size in range(1, 101):
        lines = ([{"text": "字"}] * size if rows else [{"text": "字" * size}])
        try:
            renderer._check_lines({"face": [0, 0, 1, 1], "lines": lines})
        except SystemExit:
            return size - 1
    raise ValueError("COVER_RENDERER_LIMIT_UNAVAILABLE")


def _nested(renderer, name, values):
    code = next((item for item in renderer._attempt.__code__.co_consts
                 if isinstance(item, CodeType) and item.co_name == name), None)
    if code is None:
        raise ValueError(f"COVER_RENDERER_ZONE_UNAVAILABLE:{name}")
    try:
        closure = tuple((lambda value: lambda: value)(values[key]).__closure__[0] for key in code.co_freevars)
    except KeyError as exc:
        raise ValueError(f"COVER_RENDERER_ZONE_UNAVAILABLE:{name}:{exc}") from exc
    return FunctionType(code, renderer._attempt.__globals__, name, None, closure)


def zone_formula(renderer, text):
    """Read the renderer's own face-dependent text-zone expressions before a frame is known."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(renderer._attempt)))
    name = "plan_diagonal" if text == "diagonal" else "zone"
    method = next((node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name), None)
    if method is None:
        raise ValueError(f"COVER_RENDERER_ZONE_UNAVAILABLE:{name}")
    if text == "diagonal":
        expressions = [node.value for node in method.body if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id in ("za", "zb") for target in node.targets)]
    else:
        expressions = []
        for node in method.body:
            if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                    and any(isinstance(item, ast.Constant) and item.value == text for item in node.test.comparators)):
                expressions = [item.value for item in node.body if isinstance(item, ast.Return)]
                break
        if not expressions and text == "top":
            expressions = [node.value for node in method.body if isinstance(node, ast.Return)]
    if len(expressions) != (2 if text == "diagonal" else 1):
        raise ValueError(f"COVER_RENDERER_ZONE_UNAVAILABLE:{text}")
    names = {node.id for expression in expressions for node in ast.walk(expression) if isinstance(node, ast.Name)}
    constants = {name: renderer._attempt.__globals__[name] for name in sorted(names)
                 if isinstance(renderer._attempt.__globals__.get(name), (int, float))}
    return [ast.unparse(expression) for expression in expressions], constants


def zones(renderer, spec, text):
    """Renderer zones as [x0,x1,y0,y1], accounting for its keep-box splitting."""
    if text == "diagonal":
        tree = ast.parse(textwrap.dedent(inspect.getsource(renderer._attempt)))
        method = next((node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                       and node.name == "plan_diagonal"), None)
        assignments = [node for node in (method.body if method else []) if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id in ("za", "zb") for target in node.targets)]
        if len(assignments) != 2:
            raise ValueError("COVER_RENDERER_ZONE_UNAVAILABLE:diagonal")
        values = dict(zip(("fx0", "fy0", "fx1", "fy1"), spec["face"], strict=True))
        code = compile(ast.fix_missing_locations(ast.Module(body=assignments, type_ignores=[])),
                       "<renderer-diagonal-zones>", "exec")
        exec(code, renderer._attempt.__globals__, values)
        return [list(values["za"]), list(values["zb"])]
    fx0, fy0, fx1, fy1 = spec["face"]
    zone = _nested(renderer, "zone", locals())
    return [list(area) for area in _nested(renderer, "zones", {"zone": zone, "spec": spec})(text)]


# A CJK glyph's painted ink is about one em wide; the stroke and the shadow pad add a little.  The context line is drawn
# at least this size before the renderer shrinks it further (render_cover._attempt: max(80, punch * size_ratio)).
INK_PER_EM = 1.08
CONTEXT_PX = 80
ROW_PER_EM = 1.15
# The double stroke's outer ring adds about this many outer-extra widths to a row's painted height (measured on OCI3
# 12-03 with the production font: tilts 2-4, bands 160-420px; the bound is equal to or one below the real renderer).
ROW_PER_OUTER_EXTRA = 2.5


def _rotated_chars(width, height, size, tilt, extra):
    """Characters of one line at `size` the diagonal plan fits: it rotates the line by the style's tilt (expand=True),
    so a longer line is also taller and the band under the face, not its width, usually decides."""
    row = ROW_PER_EM * size + ROW_PER_OUTER_EXTRA * extra
    if height < row:
        return 0
    t = math.radians(abs(tilt))
    tall = int((height - row * math.cos(t)) / (INK_PER_EM * size * math.sin(t))) if t else width
    return max(0, min(tall, int((width - 2 * extra) / (INK_PER_EM * size))))


def zone_limits(areas, text, min_punch, styles=()):
    """How many characters this frame's actual text area holds at the hard size floor ({punch_chars, context_chars,
    rows}); the renderer refuses an area narrower than 300px or shorter than 150px outright.  `styles`: (tilt,
    outer-extra at the punch size, outer-extra at the context size) of each style the renderer may still pick; the
    diagonal plan draws its lines rotated, and the renderer moves on to the next style when one does not fit."""
    usable = [area for area in areas if area[1] - area[0] >= 300 and area[3] - area[2] >= 150]
    if text == "diagonal" and len(areas) == 2:
        if not styles:
            raise ValueError("COVER_CAPACITY_STYLES_MISSING: the diagonal capacity needs the renderer's styles")
        (a0, a1, a2, a3), (b0, b1, b2, b3) = areas
        punch = max(_rotated_chars(b1 - b0, b3 - b2, min_punch, tilt, extra) for tilt, extra, _ in styles)
        context = max(_rotated_chars(a1 - a0, a3 - a2, CONTEXT_PX, tilt, extra) for tilt, _, extra in styles)
        return {"punch_chars": punch, "context_chars": context, "rows": 2 if punch else 0}
    if not usable:
        return {"punch_chars": 0, "context_chars": 0, "rows": 0}
    x0, x1, y0, y1 = max(usable, key=lambda area: area[1] - area[0])
    return {"punch_chars": int((x1 - x0) / (INK_PER_EM * min_punch)),
            "context_chars": int((x1 - x0) / (INK_PER_EM * CONTEXT_PX)),
            "rows": int((y1 - y0) / (ROW_PER_EM * min_punch))}


def styles_left(renderer, recent_style_ids=()):
    """(tilt, outer extra at the punch floor, at the context size) of the styles the renderer may still try, as its
    style selection skips them (cover_style_rotation.select_style); all of them when the history excludes every one."""
    if not renderer.STYLES:
        raise ValueError("COVER_CAPACITY_STYLES_MISSING: the renderer's style table is not installed")
    excluded = renderer.ROTATION.recent_exclusions(renderer.TABLE, recent_style_ids)
    left = [style for style in renderer.STYLES if style["style_id"] not in excluded] or renderer.STYLES
    extra = renderer._outer_extra
    return [(style["tilt"], extra(renderer.STROKES[style["stroke"]], renderer.MIN_PUNCH),
             extra(renderer.STROKES[style["stroke"]], CONTEXT_PX)) for style in left]


def capacity(renderer, table, template, rules, spec=None, recent_style_ids=()):
    applies = template["applies"]
    maximum = _limit(renderer)
    rows = template["rows"]
    exact_lines = applies.get("lines")
    max_lines = exact_lines or applies.get("max_lines") or 3
    min_lines = exact_lines or 1
    result = {"template_id": template["template_id"], "text": template["text"], "rows": rows,
              "semantic_lines": exact_lines if exact_lines else f"1–{max_lines}",
              "min_lines": min_lines, "max_lines": max_lines,
              "first_max": min(maximum, applies.get("max_first_chars", maximum)),
              "punch_max": min(maximum, applies.get("max_punch_chars", maximum)),
              "display_rows_max": _limit(renderer, rows=True), "font_min_px": renderer.MIN_PUNCH,
              "font_preferred_px": table["punch_floor_px"]}
    if rows == "column":
        result.update(display_rows_max=min(result["display_rows_max"], rules["column_rows_max"]),
                      column_punch_row_max=rules["column_punch_row_max_chars"],
                      column_context_row_max=rules["column_context_row_max_chars"])
    if spec and spec.get("face"):
        result["zones"] = zones(renderer, spec, template["text"])
        styles = styles_left(renderer, recent_style_ids) if template["text"] == "diagonal" else ()
        limits = zone_limits(result["zones"], template["text"], renderer.MIN_PUNCH, styles)
        result["zone_limits"] = limits
        result["first_max"] = min(result["first_max"], limits["context_chars"])
        result["punch_max"] = min(result["punch_max"], limits["punch_chars"])
        result["fits"] = limits["punch_chars"] >= rules.get("layout_min_punch_chars", 3) and limits["rows"] >= 1
    else:
        result["zone_formulas"], result["zone_constants"] = zone_formula(renderer, template["text"])
    return result


# The window codes of cover_layout_rotation.window: the picture cannot be framed (no face box, no measured head top, or the
# protected pixels fill more than one window), whatever the words are.
FRAME_CAUSES = ("FACE_EMPTY", "HEAD_TOP_UNMEASURED", "KEEPS_OUTSIDE", "HOST_PRESENCE_UNVERIFIED")


def frame_cause(why):
    """The window code a refusal names, else None: producers record it beside the refusal's text (`cause`)."""
    return next((code for code in FRAME_CAUSES if code in str(why)), None)


def refused_by_frame(cap, cause=None):
    """Whether a composition's refusal is about the frame, not the words: the picture cannot be framed (`cause`), or its
    measured text area holds no legal punch line (`fits` False), so no shorter words would fit either.  The one definition
    both ends read: the renderer's refusals (cover_compose) record `cause` and the capacity, step 6 decides from them."""
    return cause in FRAME_CAUSES or bool(cap) and cap.get("fits") is False


def stack_capacity(renderer, rules, refusal):
    """The renderer measures the actual panned zone; the original template's single-line limit does not apply."""
    room = refusal["room"]
    floor = renderer.MIN_PUNCH
    limits = {"punch_chars": room[f"chars_{floor}px"], "rows": room[f"rows_{floor}px"]}
    return {"stack_refusal": refusal, "zone_limits": limits, "zones": [room["zone"]],
            "fits": limits["punch_chars"] >= rules["layout_min_punch_chars"] and limits["rows"] >= 1}


def describe(item):
    if refusal := item.get("stack_refusal"):
        room, limits = refusal["room"], item["zone_limits"]
        return (f"人物侧面字区宽 {room['width_px']}px、高 {room['height_px']}px，"
                f"约能放 {limits['rows']} 行，笑点行约 {limits['punch_chars']} 字。")
    message = (f"构图 {item['template_id']}（文字位置 {item['text']}，{item['rows']}）；"
               f"封面语义行数 {item['semantic_lines']}，第一行最多 {item['first_max']} 字，"
               f"笑点行最多 {item['punch_max']} 字；字形硬下限 {item['font_min_px']}px，"
               f"优选 {item['font_preferred_px']}px。")
    if item["rows"] == "column":
        message += (f"竖列拆成 2–{item['display_rows_max']} 个显示短行，情境短行最多 "
                    f"{item['column_context_row_max']} 字，笑点短行最多 {item['column_punch_row_max']} 字。")
    if "zones" in item:
        message += f"渲染器根据脸和保留区域算出的文字区 [x0,x1,y0,y1]：{item['zones']}。"
        limits = item.get("zone_limits")
        if limits:
            message += (f"按这帧的实际文字区：笑点行在 {item['font_min_px']}px 时最多约 {limits['punch_chars']} 字，"
                        f"第一行（约 {CONTEXT_PX}px）最多约 {limits['context_chars']} 字，最多放 {limits['rows']} 行；"
                        "上面的每行上限已按它收紧。")
            if not item.get("fits", True):
                message += "这块地方放不下一句有意义的笑点：要换裁切或换构图，不靠改短。"
    else:
        message += (f"选帧前的文字区公式 [x0,x1,y0,y1]：{item['zone_formulas']}；"
                    f"常量 {item['zone_constants']}。fx0、fy0、fx1、fy1 是脸框的左、上、右、下；"
                    "选帧量脸后代入，需保留的画面还可能缩小文字区。")
    return message
