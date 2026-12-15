"""Which composition a cover takes: the channel's template table and the one selector (no PIL dependency).

The authority is the channel asset ``cover_layout_templates.json`` (``assets/<channel>/``).  The production lane (step 6,
the media-host tool ``cover_candidates.py``) and the title-cover skill's ``render_cover.py`` both load this module and the
table; neither keeps its own list of layouts.  A template fixes where the words go (``text``: top, left, right, diagonal,
bottom), how they are broken (two lines, or a column of 3-4 short rows) and how the person is framed (face height, where
the face centre stands, how high the face sits).  Its ``applies`` says for which covers it can be made.

Selection (``select``): try applicable templates not used by recent covers first, then the remaining applicable
templates. Within each group use the template's ``rank`` and least-recently-used family (ties by content hash).
The caller's ``attempt`` renders each; rotation changes the order, not whether a drawable template may be used.
The frame geometry a template asks for (``window``) is here too, so the skill and the lane crop a live frame the same way.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

SCHEMA = "cover-layout-templates.v3"
TEXTS = ("top", "left", "right", "diagonal", "bottom")
ROWS = ("lines", "column")
PEOPLE = ("solo", "together", "panels")
NEEDS = ("column_rows", "fans_emote", "watching", "small_game_host")
FRAME_W, FRAME_H = 1920, 1080
PACK_COMPOSITIONS = {"split_panels": "split", "collab_bodies": "bodies",
                     "collab_portraits": "portraits", "collab_stacked": "stacked"}


class CoverLayoutTableError(ValueError):
    pass


class TemplateRefused(ValueError):
    """Raised by an ``attempt`` when this template cannot be made for this cover (its reason is the message)."""


def _num(value: object, lo: float, hi: float) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and lo <= value <= hi


def validate_table(table: object) -> dict:
    if not isinstance(table, dict) or table.get("schema_version") != SCHEMA:
        raise CoverLayoutTableError("COVER_LAYOUT_TABLE_SCHEMA_INVALID")
    for key in ("recent_covers", "session_recent_covers", "route_run_max"):
        if isinstance(table.get(key), bool) or not isinstance(table.get(key), int) or table[key] < 0:
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_{key.upper()}_INVALID")
    if isinstance(table.get("punch_floor_px"), bool) or not isinstance(table.get("punch_floor_px"), int) or table["punch_floor_px"] < 120:
        raise CoverLayoutTableError("COVER_LAYOUT_TABLE_PUNCH_FLOOR_INVALID")
    for key in ("short_punch_chars", "short_punch_chars_people_min"):
        if isinstance(table.get(key), bool) or not isinstance(table.get(key), int) or table[key] < 1:
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_{key.upper()}_INVALID")
    templates = table.get("templates")
    if not isinstance(templates, list) or not templates:
        raise CoverLayoutTableError("COVER_LAYOUT_TABLE_TEMPLATES_INVALID")
    seen: set[str] = set()
    for t in templates:
        if not isinstance(t, dict):
            raise CoverLayoutTableError("COVER_LAYOUT_TABLE_TEMPLATES_INVALID")
        tid = t.get("template_id")
        if not isinstance(tid, str) or not tid or tid in seen:
            raise CoverLayoutTableError("COVER_LAYOUT_TABLE_TEMPLATE_ID_INVALID")
        seen.add(tid)
        if "family" in t and (not isinstance(t["family"], str) or not t["family"]):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_FAMILY_INVALID:{tid}")
        if "pack_layout" in t and t["pack_layout"] not in ("split", "portraits", "stacked", "bodies"):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_PACK_LAYOUT_INVALID:{tid}")
        if "rank" in t and (isinstance(t["rank"], bool) or not isinstance(t["rank"], int) or not 0 <= t["rank"] <= 9):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_RANK_INVALID:{tid}")
        if t.get("text") not in TEXTS or t.get("rows") not in ROWS:
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_TEMPLATE_INVALID:{tid}")
        if t["rows"] == "column" and t["text"] not in ("left", "right"):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_TEMPLATE_INVALID:{tid}")
        framing = t.get("framing")
        if not isinstance(framing, dict):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_FRAMING_INVALID:{tid}")
        if framing.get("face_frac") is not None and not _num(framing["face_frac"], 0.25, 0.8):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_FRAMING_INVALID:{tid}")
        for key in ("face_x_frac", "face_top_frac"):
            if framing.get(key) is not None and not _num(framing[key], 0.0, 1.0):
                raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_FRAMING_INVALID:{tid}")
        applies = t.get("applies")
        if not isinstance(applies, dict):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_APPLIES_INVALID:{tid}")
        people = applies.get("people")
        if not isinstance(people, list) or not people or any(p not in PEOPLE for p in people):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_APPLIES_INVALID:{tid}")
        if any(n not in NEEDS for n in applies.get("needs") or []):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_APPLIES_INVALID:{tid}")
        for key in ("max_punch_chars", "max_first_chars", "lines", "max_lines"):
            if key in applies and (isinstance(applies[key], bool) or not isinstance(applies[key], int) or applies[key] < 1):
                raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_APPLIES_INVALID:{tid}")
        if "routes" in applies and (not isinstance(applies["routes"], list) or not applies["routes"]):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_APPLIES_INVALID:{tid}")
        if "no_guest_lines" in applies and not isinstance(applies["no_guest_lines"], bool):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_APPLIES_INVALID:{tid}")
        if "wordy_punch_floor_px" in t and not (
                _num(t["wordy_punch_floor_px"], 120, table["punch_floor_px"]) and isinstance(t["wordy_punch_floor_px"], int)
                and isinstance(t.get("wordy_punch_floor_people_min"), int) and t["wordy_punch_floor_people_min"] >= 2):
            raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_WORDY_FLOOR_INVALID:{tid}")
    return table


def punch_floor(table: Mapping, template: Mapping, facts: Mapping) -> int:
    """The punchline size this template must reach: the table's ``punch_floor_px``, or the template's
    ``wordy_punch_floor_px`` for a cover of at least ``wordy_punch_floor_people_min`` people whose punchline is longer
    than the table's ``short_punch_chars`` (``facts["wordy"]``; step 6 does not shorten the words for the layout)."""
    if (facts.get("wordy") and "wordy_punch_floor_px" in template
            and int(facts.get("people_count") or 1) >= int(template["wordy_punch_floor_people_min"])):
        return int(template["wordy_punch_floor_px"])
    return int(table["punch_floor_px"])


def load_table(path: Path | str) -> dict:
    """Read and validate the table. Missing or malformed input raises; there is no built-in fallback."""

    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CoverLayoutTableError(f"COVER_LAYOUT_TABLE_UNREADABLE: {path}") from exc
    try:
        table = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CoverLayoutTableError("COVER_LAYOUT_TABLE_JSON_INVALID") from exc
    return {**validate_table(table), "table_sha256": hashlib.sha256(raw).hexdigest()}


def not_applicable(template: Mapping, facts: Mapping) -> str | None:
    """Why this template cannot be made for a cover with these facts, or None when it can.

    ``facts``: ``people`` (solo | together | panels: she alone; others in the same picture; official guests over the
    live frame), ``lines`` (the cover lines, the last is the punchline), ``column_rows`` (the lines broken
    into a column's rows exist), ``route`` (optional: the candidate's route), ``fans_emote``, ``watching`` (bools);
    ``people_count`` and ``wordy`` only move a template's punch floor (``punch_floor``)."""
    applies = template["applies"]
    if facts["people"] not in applies["people"]:
        return f"人物：{facts['people']} 不在 {'/'.join(applies['people'])} 里"
    route = facts.get("route")
    if route and "routes" in applies and route not in applies["routes"]:
        return f"做法：{route} 做不了这个构图"
    if applies.get("no_guest_lines") and facts.get("guest_line"):
        return "嘉宾头像离文字区太远，嘉宾原话或说话人不明时无法确认文字贴着本人"
    if facts.get("fans_emote") and "fans_emote" not in (applies.get("needs") or []):
        return "粉丝贴纸占着主表情包的另一侧，只有表情包拼贴放得下"
    for need in applies.get("needs") or []:
        if need == "column_rows" and facts.get("before_cover_text"):
            continue
        if not facts.get(need):
            return {"column_rows": "封面字没有拆成竖列的短行", "fans_emote": "没有粉丝贴纸", "watching": "不是看别人内容的片", "small_game_host": "底图未确认为主播小窗或缺席的游戏画面"}[need]
    lines = list(facts["lines"])
    if not facts.get("before_cover_text") and "lines" in applies and len(lines) != applies["lines"]:
        return f"字数：要 {applies['lines']} 行，这张 {len(lines)} 行"
    if not facts.get("before_cover_text") and "max_lines" in applies and len(lines) > applies["max_lines"]:
        return f"字数：最多 {applies['max_lines']} 行，这张 {len(lines)} 行"
    if not facts.get("before_cover_text") and "max_punch_chars" in applies and lines and len(lines[-1]) > applies["max_punch_chars"]:
        return f"字数：笑点行 {len(lines[-1])} 字，超过 {applies['max_punch_chars']}"
    if not facts.get("before_cover_text") and "max_first_chars" in applies and len(lines) > 1 and len(lines[0]) > applies["max_first_chars"]:
        return f"字数：第一行 {len(lines[0])} 字，超过 {applies['max_first_chars']}"
    return None


def text_layout_key(layout: Mapping) -> str | None:
    """The visible text arrangement used for adjacent covers, independent of the portraits or panels."""
    text, rows = layout.get("text"), layout.get("rows")
    return f"{text}-{rows}" if text in TEXTS and rows in ROWS else None


def measured_layout(actual: Mapping, composition: str | None) -> dict:
    """Keep the text geometry and the arrangement actually drawn by the collaboration compositor."""
    pack_layout = PACK_COMPOSITIONS.get(composition)
    return {**actual, "pack_layout": pack_layout} if pack_layout else dict(actual)


def layout_family(layout: Mapping) -> str | None:
    text = text_layout_key(layout)
    pack = layout.get("pack_layout")
    return f"{pack}-{text}" if text and pack in PACK_COMPOSITIONS.values() else text


def adjacent_text_layouts(table: Mapping, history: Sequence[str | None],
                          session_history: Sequence[str | None]) -> dict[str, str]:
    """The previous channel and session covers each reserve their actual text arrangement."""
    templates = {t["template_id"]: t for t in table["templates"]}
    blocked = {}
    for previous, reason in ((history, "adjacent_channel_layout"), (session_history, "adjacent_session_layout")):
        if previous and previous[-1] in templates and (key := text_layout_key(templates[previous[-1]])):
            blocked.setdefault(key, reason)
    return blocked


def order(table: Mapping, facts: Mapping, history: Sequence[str | None] = (), session_history: Sequence[str | None] = (),
          content_sha256: str = "0" * 16) -> tuple[list[dict], list[dict], list[dict]]:
    """(fresh, recent, skipped): the applicable templates in the order they are tried, the applicable ones the recent
    covers used (tried last, least recently used first), and the others with why.  ``history`` is every earlier cover's
    template id, oldest first (None or an unknown id for a cover without one); ``session_history`` the same for this
    stream's covers."""
    templates = list(table["templates"])
    known = {t["template_id"] for t in templates}
    family = {t["template_id"]: t.get("family", t["template_id"]) for t in templates}
    hist = [h for h in history if h in known]
    sess = [h for h in session_history if h in known]
    n, m = int(table["recent_covers"]), int(table["session_recent_covers"])
    window = {family[h]: "recent_used" for h in (hist[-n:] if n else [])}
    for h in sess[-m:] if m else []:
        window.setdefault(family[h], "session_used")
    adjacent = adjacent_text_layouts(table, history, session_history)
    last = {family[h]: i for i, h in enumerate(hist)}
    seeded = len(content_sha256) >= 16 and any(c != "0" for c in content_sha256)
    rank = {t["template_id"]: (hashlib.sha256(f"{content_sha256}:{t['template_id']}".encode()).hexdigest() if seeded else f"{i:04d}")
            for i, t in enumerate(templates)}
    fresh, recent, skipped = [], [], []
    excluded = {}
    for t in templates:
        why = not_applicable(t, facts)
        if why:
            skipped.append({"template_id": t["template_id"], "reason": "not_applicable: " + why})
        elif reason := window.get(family[t["template_id"]]) or adjacent.get(text_layout_key(t)):
            recent.append(t)
            excluded[t["template_id"]] = reason
        else:
            fresh.append(t)
    fresh.sort(key=lambda t: (t.get("rank", 0), last.get(family[t["template_id"]], -1), rank[t["template_id"]]))
    recent.sort(key=lambda t: (t.get("rank", 0), last.get(family[t["template_id"]], -1), rank[t["template_id"]]))
    skipped += [{"template_id": t["template_id"], "reason": excluded[t["template_id"]]} for t in recent]
    return fresh, recent, skipped


def select(table: Mapping, facts: Mapping, *, attempt: Callable[[Mapping], Mapping], history: Sequence[str | None] = (),
           session_history: Sequence[str | None] = (), content_sha256: str = "0" * 16) -> tuple[dict, dict]:
    """Return ``(attempt_result, selection)`` for the first template that fits.

    ``attempt(template)`` lays out and renders a template. Below the table's preferred size it is ranked behind
    fresh templates reaching it; the renderer separately enforces its actual hard minimum. Recent templates are tried
    only when no fresh template can be rendered. Raises ``TemplateRefused`` if no applicable composition can be made."""
    fresh, recent, skipped = order(table, facts, history, session_history, content_sha256)
    skipped = list(skipped)

    def finish(template: Mapping, result: Mapping, fallback: str | None, *, punch: int, floor: int,
               tier: int) -> tuple[dict, dict]:
        tid = template["template_id"]
        selection = {"template_id": tid, "text": template["text"], "rows": template["rows"],
                     "framing": dict(template["framing"]), "table_sha256": table.get("table_sha256"),
                     "facts": {k: facts[k] for k in sorted(facts) if k != "lines"},
                     "history": [h for h in history][-max(int(table["recent_covers"]), 1):],
                     "session_history": [h for h in session_history][-max(int(table["session_recent_covers"]), 1):],
                     "punch_px": punch, "punch_floor_px": floor,
                     "skipped": [s for s in skipped if s["template_id"] != tid], "fallback": fallback}
        if tier == 2:
            selection["rotation_tier"] = tier
        return {**dict(result), "template": dict(template)}, selection

    for tier, templates in enumerate((fresh, recent), 1):
        below: list[tuple[int, int, dict, Mapping]] = []
        for template in templates:
            try:
                result = attempt(template)
            except (TemplateRefused, ValueError, SystemExit) as exc:
                skipped.append({"template_id": template["template_id"], "reason": "does_not_fit: " + str(exc)[:160]})
                continue
            punch, floor = int(result["punch"]), punch_floor(table, template, facts)
            if punch < floor:
                skipped.append({"template_id": template["template_id"], "reason": f"punch_below_floor: {punch}px < {floor}px"})
                below.append((punch, floor, dict(template), result))
                continue
            return finish(template, result, None, punch=punch, floor=floor, tier=tier)
        if below:
            punch, floor, template, result = max(below, key=lambda b: b[0])
            return finish(template, result, "punch_below_floor", punch=punch, floor=floor, tier=tier)
    raise TemplateRefused("NO_TEMPLATE_FITS: " + "; ".join(f"{s['template_id']} {s['reason']}" for s in skipped))


def window(face: Sequence[int], head_top: int | None, keep: Sequence[Sequence[int]], framing: Mapping, *,
           src_w: int = FRAME_W, src_h: int = FRAME_H, chin_margin_frac: float = 0.30, floor_frac: float = 0.25) -> tuple[dict | None, str | None]:
    """({crop, face, face_px, target_px, limited_by}, None) for the window [x0, y0, width] of a live frame (16:9
    output) that frames her face as the template says, or (None, why).

    The face gets ``face_frac`` of the cover's height unless her head and chin (and the ``keep`` boxes) need a wider window
    (never one that cuts the chin). The face centre goes to ``face_x_frac`` of the width
    and the face top to ``face_top_frac`` of the height, as far as the frame allows (``limited_by`` FRAME_EDGE).
    ``face_x_frac`` / ``face_top_frac`` None: centred / the head at the window's top.

    All protected source pixels must fit inside the window."""
    fx0, fy0, fx1, fy1 = face
    fh = fy1 - fy0
    if not (0 <= fx0 < fx1 <= src_w and 0 <= fy0 < fy1 <= src_h):
        return None, "FACE_EMPTY"
    if head_top is None:
        return None, "HEAD_TOP_UNMEASURED"
    if any(not (0 <= x0 < x1 <= src_w and 0 <= y0 < y1 <= src_h) for x0, y0, x1, y1 in keep):
        return None, "KEEPS_OUTSIDE"
    left = min([fx0, *[b[0] for b in keep]])
    right = max([fx1, *[b[2] for b in keep]])
    top = max(0, min([fy0, head_top, *[b[1] for b in keep]]))
    bottom = min(src_h, max([fy1 + round(chin_margin_frac * fh), *[b[3] for b in keep]]))
    target = round(framing["face_frac"] * FRAME_H)
    w_tall = math.ceil((bottom - top) * FRAME_W / FRAME_H)
    w = min(src_w, round(src_h * FRAME_W / FRAME_H), max(math.floor(FRAME_W * fh / target), w_tall, right - left))
    h = round(w * FRAME_H / FRAME_W)
    if w < right - left or h < bottom - top:
        return None, "KEEPS_OUTSIDE"
    fx = framing.get("face_x_frac")
    wish_x = round((face[0] + face[2]) / 2 - (0.5 if fx is None else fx) * w)
    x0 = max(0, right - w, min(wish_x, left, src_w - w))
    ft = framing.get("face_top_frac")
    wish_y = top if ft is None else round(face[1] - ft * h)
    y0 = min(max(wish_y, 0), src_h - h)
    y0 = min(y0, top)                       # the head (or forehead) stays in
    y0 = max(y0, bottom - h)                # the chin stays in
    if y0 < 0 or y0 + h > src_h or y0 + h < bottom or y0 > top:
        return None, "WINDOW_CUTS_HEAD_OR_CHIN"
    if any(b[0] < x0 or b[2] > x0 + w for b in keep):
        return None, "KEEPS_OUTSIDE"
    scale = FRAME_W / w
    out = [round((face[0] - x0) * scale), round((face[1] - y0) * scale), round((face[2] - x0) * scale), round((face[3] - y0) * scale)]
    limited = ("FACE_BELOW_PREFERRED" if out[3] - out[1] < floor_frac * FRAME_H else
               "FRAME_EDGE" if x0 != wish_x or y0 != wish_y else
               None if out[3] - out[1] >= target - 1 else "HEAD_AND_CHIN")
    return {"crop": [x0, y0, w], "face": out, "face_px": out[3] - out[1], "target_px": target, "limited_by": limited}, None


def corner_emote(width, height, text, protected, *, side=None):
    """Fit a whole emote into a lower corner clear of the visible source faces."""
    prefer_right = text == "left" or (text not in ("left", "right") and protected
                                     and sum(protected[0][::2]) < FRAME_W)
    if text in ("left", "right"):
        if side is not None and side != prefer_right:
            raise TemplateRefused("EMOTE_CUT_EDGE_ON_TEXT_SIDE")
        sides = [prefer_right]
    else:
        sides = [side] if side is not None else [prefer_right, not prefer_right]
    for right in sides:
        for h in range(int(FRAME_H * .55), 0, -1):
            w = max(1, round(width * h / height))
            x, y = FRAME_W - w if right else 0, FRAME_H - h
            if w <= FRAME_W and all(x + w <= a or x >= c or y >= d for a, _, c, d in protected):
                return x, y, w, h
    raise TemplateRefused("NO_FREE_EMOTE_CORNER")


def avoid_ui(crop, required, boxes, sw=FRAME_W, sh=FRAME_H, *, bars=(), face_anchor=None):
    """Nearest face-safe window showing the least UI: fewest room bars, then the smallest share of the window covered
    by UI blocks (a big chat column shown and blurred is worse than a small corner panel: the channel's request (admin 12-02,
)), then the template's face side, then the widest window. Preserve scale when a shift suffices."""
    if not boxes:
        return list(crop)
    x0, y0, w0 = crop
    left, top, right, bottom = required
    # A maximal unobstructed window meets a frame or UI edge on either side.
    xs = {0, sw, *(x for b in boxes for x in b[::2])}
    ys = {0, sh, *(y for b in boxes for y in b[1::2])}
    widths = {w0, max(right-left, math.ceil((bottom-top)*FRAME_W/FRAME_H)),     # the tightest window that keeps her
              *(b-a for a in xs for b in xs if a < b),
              *(int((b-a)*FRAME_W/FRAME_H) for a in ys for b in ys if a < b)}
    if face_anchor and (face_anchor[1] is None or not 0 < face_anchor[1] < 1):
        face_anchor = None
    if face_anchor:
        center, fraction = face_anchor
        # A side column needs real space beside the face. Try widths putting the
        # desired centre exactly at an edge of a clear source-frame interval.
        widths.update(round((center-edge)/fraction) for edge in xs if edge<center)
        widths.update(round((edge-center)/(1-fraction)) for edge in xs if edge>center)
    best, chosen = None, list(crop)
    for w in sorted(widths, reverse=True):
        h = round(w * FRAME_H / FRAME_W)
        if w > w0 or w < right-left or h < bottom-top or h > sh:
            continue
        xl, xr = max(0, right-w), min(sw-w, left)
        yt, yb = max(0, bottom-h), min(sh-h, top)
        if xr < xl or yb < yt:
            continue
        # Preserve the position of the protected subject in the original composition.
        tx = round(center-fraction*w) if face_anchor else round(left - (left-x0)*w/w0)
        ty = round(top - (top-y0)*w/w0)
        xx = {max(xl, min(xr, v)) for v in [tx, *xs, *(v-w for v in xs)]}
        yy = {max(yt, min(yb, v)) for v in [ty, *ys, *(v-h for v in ys)]}
        for x in sorted(xx):
            for y in sorted(yy):
                visible = round(sum(max(0, min(x+w, c)-max(x, a)) * max(0, min(y+h, d)-max(y, b))
                                    for a, b, c, d in boxes) / (w*h), 2)
                visible_bars = sum(x<c and x+w>a and y<d and y+h>b for a,b,c,d in bars)
                drift = max(0, abs((center-x)/w-fraction)-.04) if face_anchor else 0
                score = (visible_bars, visible, drift, -w, abs(x-tx)+abs(y-ty), x, y)
                if best is None or score < best:
                    best, chosen = score, [x, y, w]
        if best and best[1] == 0 and best[2] == 0:
            break
    return chosen


def describe(selection: Mapping) -> str:
    """One PROCESS / report line: the template taken and why the ones before it were passed over."""
    tid = selection["template_id"]
    skipped = "；".join(
        f"{s['template_id']}（{s['reason']}）"
        for s in selection.get("skipped") or []
        if s.get("template_id") != tid
    )
    tail = f"；顺延：{skipped}" if skipped else ""
    fallback_text = str(selection.get("fallback") or "")
    punch, floor = selection.get("punch_px"), selection.get("punch_floor_px")
    if fallback_text and punch is not None and floor is not None and punch < floor:
        fallback_text = f"{fallback_text}: {punch}px < {floor}px"
    fallback = f"（{fallback_text}）" if fallback_text else ""
    return f"构图样板 {tid}{fallback}{tail}"
