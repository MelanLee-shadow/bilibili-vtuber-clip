"""Choose one stable on-stage card rectangle for the entire clip, in survey coordinates."""

from __future__ import annotations

from math import isfinite


_PAD = 0.01
_CARVE_PAD = _PAD + 1e-6
_MIN_W, _MIN_H = 0.20, 0.255
_MAX_W, _MAX_H = 0.35, 0.41


def _rect(value):
    if (
        isinstance(value, list)
        and len(value) == 4
        and all(type(x) in (int, float) and isfinite(x) for x in value)
        and 0 <= value[0] < value[2] <= 1
        and 0 <= value[1] < value[3] <= 1
    ):
        return value
    return None


def _overlap(a, b):
    return a[0] < b[2] + _PAD and b[0] < a[2] + _PAD and a[1] < b[3] + _PAD and b[1] < a[3] + _PAD


def _carve(region, busy_boxes):
    """Decompose a clamped popup region into maximal clear sub-rectangles outside every busy box."""
    free = [region]
    for box in busy_boxes:
        ox0, oy0, ox1, oy1 = box[0] - _CARVE_PAD, box[1] - _CARVE_PAD, box[2] + _CARVE_PAD, box[3] + _CARVE_PAD
        cut = []
        for x0, y0, x1, y1 in free:
            if x1 <= ox0 or ox1 <= x0 or y1 <= oy0 or oy1 <= y0:
                cut.append([x0, y0, x1, y1])
                continue
            if ox0 - x0 >= _MIN_W:
                cut.append([x0, y0, ox0, y1])
            if x1 - ox1 >= _MIN_W:
                cut.append([ox1, y0, x1, y1])
            if oy0 - y0 >= _MIN_H:
                cut.append([x0, y0, x1, oy0])
            if y1 - oy1 >= _MIN_H:
                cut.append([x0, oy1, x1, y1])
        free = [
            u
            for i, u in enumerate(cut)
            if u[2] - u[0] >= _MIN_W
            and u[3] - u[1] >= _MIN_H
            and not any(
                i != j
                and v[0] <= u[0]
                and v[1] <= u[1]
                and u[2] <= v[2]
                and u[3] <= v[3]
                and (v != u or j < i)
                for j, v in enumerate(cut)
            )
        ]
        if not free:
            return []
    return free


def position(zones, *, ceiling: float = 0.61):
    """Use only explicitly clear regions shared by all four frames; reserve the subtitle tracks."""
    if not isinstance(zones, dict) or not isinstance(zones.get("popup_rois"), list):
        return None
    people = zones.get("person_rois")
    if not isinstance(people, list) or not all(_rect(rect) for rect in people):
        return None
    video = zones.get("video_player") or {}
    if not isinstance(video, dict) or not isinstance(zones.get("ignore_rois", []), list):
        return None
    music = zones.get("bgm_widget") or {}
    if not isinstance(music, dict):
        return None
    busy = [
        *people,
        *(zones.get("ignore_rois") or []),
        zones.get("sc_roi"),
        zones.get("lyrics_roi"),
        music.get("title_roi"),
        music.get("lyrics_roi"),
        video.get("video_box"),
        video.get("subtitle_roi"),
    ]
    busy_boxes = [box for box in busy if _rect(box)]
    anchor = _rect(zones.get("chat_roi")) or _rect(zones.get("sc_roi"))
    top_limit = min(0.61, float(ceiling))
    candidates = []
    for region in zones["popup_rois"]:
        if not _rect(region):
            continue
        left, top, right, bottom = region
        clamped = [max(0.02, left), max(0.035, top), min(0.98, right), min(top_limit, bottom)]
        if clamped[2] - clamped[0] < _MIN_W or clamped[3] - clamped[1] < _MIN_H:
            continue
        for c_left, c_top, c_right, c_bottom in _carve(clamped, busy_boxes):
            if anchor:
                cx, cy = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
            else:
                cx, cy = (c_left + c_right) / 2, (c_top + c_bottom) / 2
            w, h = min(_MAX_W, c_right - c_left), min(_MAX_H, c_bottom - c_top)
            for x in (min(c_right - w, max(c_left, cx - w / 2)), c_left, c_right - w):
                for y in (min(c_bottom - h, max(c_top, cy - h / 2)), c_top, c_bottom - h):
                    rect = [x, y, min(c_right, x + w), min(c_bottom, y + h)]
                    if any(_overlap(rect, box) for box in busy_boxes):
                        continue
                    distance = (x + w / 2 - cx) ** 2 + (y + h / 2 - cy) ** 2
                    candidates.append((distance - w * h, rect))
    if not candidates:
        return None
    _, box = min(candidates, key=lambda pair: pair[0])
    return {"side": "left" if box[0] + box[2] <= 1 else "right", "box": box}
