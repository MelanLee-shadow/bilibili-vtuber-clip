"""Choose one stable on-stage card rectangle for the entire clip, in survey coordinates."""

from __future__ import annotations

from math import isfinite


_PAD = 0.01
_CARVE_PAD = _PAD + 1e-6
_MIN_W, _MIN_H = 0.20, 0.215
_SIDEBAR_MIN_W = 0.23
_MAX_W, _MAX_H = 0.35, 0.41
_HEAD_SIDE_TRIM = 0.18
_SKIRT_SIDE_TRIM = 0.24
_SKIRT_BOTTOM_TRIM = 0.16
_SOFT_PENALTY = 0.04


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


def _score_regions(regions, busy_boxes, anchor, top_limit, *, penalty: float = 0.0):
    candidates = []
    for region in regions:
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
                    candidates.append((distance - w * h + penalty, rect))
    return candidates


_CHAT_VERTICAL_OVERLAP_MIN = 0.04


def _person_in_chat(person, chat) -> bool:
    px0, py0, px1, py1 = person
    cx0, cy0, cx1, cy1 = chat
    pcx = (px0 + px1) / 2
    return cx0 <= pcx <= cx1 and min(py1, cy1) - max(py0, cy0) > _CHAT_VERTICAL_OVERLAP_MIN


def _core_person_boxes(people, chat):
    """Protect each main character's head/face and central torso while allowing minor overlap on outer sleeves,
    skirt flares, bottom hems, and ignoring small corner mascots embedded inside a scrolling chat column."""
    outside_chat = [p for p in people if not _person_in_chat(p, chat)] if chat else list(people)
    cores = []
    for px0, py0, px1, py1 in people:
        pw, ph = px1 - px0, py1 - py0
        if chat and outside_chat:
            cw = chat[2] - chat[0]
            ov_w = max(0.0, min(px1, chat[2]) - max(px0, chat[0]))
            if _person_in_chat([px0, py0, px1, py1], chat) and py0 >= 0.20 and ov_w >= 0.70 * cw:
                continue
        if pw < 0.28 or ph < 0.30:
            cores.append([px0, py0, px1, py1])
            continue
        ht = min(0.11, _HEAD_SIDE_TRIM * pw)
        st = min(0.14, _SKIRT_SIDE_TRIM * pw)
        bt = min(0.10, _SKIRT_BOTTOM_TRIM * ph)
        waist_y = py0 + 0.48 * ph
        hx0, hx1 = px0 + ht, px1 - ht
        if hx1 - hx0 > 0.05 and waist_y > py0 + 0.05:
            cores.append([hx0, py0, hx1, min(py1, waist_y)])
        sx0, sx1, sy1 = px0 + st, px1 - st, max(waist_y, py1 - bt)
        if sx1 - sx0 > 0.05 and sy1 > waist_y + 0.02:
            cores.append([sx0, waist_y, sx1, sy1])
    return cores


def _chat_sidebar_regions(zones, people, top_limit):
    """Canonical scrolling-chat column regions when `chat_roi` sits on the left or right stage side
    and at least one main avatar stands outside it. Returned in preference order: aligned column first,
    then full stage-edge column plus any overlapping `popup_rois`."""
    chat = _rect(zones.get("chat_roi"))
    if not chat:
        return [], []
    cx0, cy0, cx1, cy1 = chat
    if cy0 >= top_limit:
        return [], []
    ccx, cw = (cx0 + cx1) / 2, cx1 - cx0
    if ccx <= 0.36 and cx1 <= 0.48:
        lo, hi, is_left = 0.02, 0.48, True
    elif ccx >= 0.64 and cx0 >= 0.52:
        lo, hi, is_left = 0.52, 0.98, False
    else:
        return [], []
    outside_people = [p for p in people if not _person_in_chat(p, chat)]
    if not outside_people:
        return [], []
    for px0, py0, px1, py1 in people:
        pw, ph = px1 - px0, py1 - py0
        if _person_in_chat([px0, py0, px1, py1], chat) and py0 < 0.20 and pw >= 0.28 and ph >= 0.30:
            return [], []
    sx0, sx1 = cx0, cx1
    if cw < _SIDEBAR_MIN_W:
        pad = (_SIDEBAR_MIN_W - cw) / 2
        sx0, sx1 = max(lo, cx0 - pad), min(hi, cx1 + pad)
        if sx1 - sx0 < _SIDEBAR_MIN_W:
            if is_left:
                sx1 = min(hi, sx0 + _SIDEBAR_MIN_W)
            else:
                sx0 = max(lo, sx1 - _SIDEBAR_MIN_W)
    overlapping = [
        r
        for r in zones.get("popup_rois", [])
        if _rect(r) and min(r[2], sx1) - max(r[0], sx0) >= 0.40 * (sx1 - sx0)
    ]
    sy0 = min([cy0, 0.14, *(r[1] for r in overlapping)])
    sy1 = min(top_limit, max([cy1, top_limit, *(r[3] for r in overlapping)]))
    col_x0, col_x1 = min(cx0, sx0), max(cx1, sx1)
    for px0, py0, px1, py1 in people:
        pcx = (px0 + px1) / 2
        if col_x0 <= pcx <= col_x1 and not _person_in_chat([px0, py0, px1, py1], chat):
            if py0 >= cy1 - _CHAT_VERTICAL_OVERLAP_MIN:
                sy1 = min(sy1, py0 - _CARVE_PAD)
            elif py1 <= cy0 + _CHAT_VERTICAL_OVERLAP_MIN:
                sy0 = max(sy0, py1 + _CARVE_PAD)
    if sy1 <= sy0:
        return [], []
    primary = [[sx0, sy0, sx1, sy1]]
    wide = [lo, sy0, sx1, sy1] if is_left else [sx0, sy0, hi, sy1]
    fallback = [wide, *overlapping]
    return primary, fallback


def position(zones, *, ceiling: float = 0.61):
    """Prioritize an unobstructed scrolling-chat sidebar column when present, then fall back to general
    `popup_rois`; allow minor peripheral skirt/sleeve overlap when needed while keeping head/face cores,
    SCs, clocks, video players, and subtitle tracks strictly off-limits."""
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
    non_person = [
        box
        for box in [
            *(zones.get("ignore_rois") or []),
            zones.get("sc_roi"),
            zones.get("lyrics_roi"),
            music.get("title_roi"),
            music.get("lyrics_roi"),
            video.get("video_box"),
            video.get("subtitle_roi"),
        ]
        if _rect(box)
    ]
    chat = _rect(zones.get("chat_roi"))
    anchor = chat or _rect(zones.get("sc_roi"))
    top_limit = min(0.61, float(ceiling))
    strict_busy = [*people, *non_person]
    soft_busy = [*_core_person_boxes(people, chat), *non_person]

    primary_chat, wide_chat = _chat_sidebar_regions(zones, people, top_limit)
    for chat_regs in (primary_chat, wide_chat):
        if not chat_regs:
            continue
        chat_candidates = _score_regions(chat_regs, strict_busy, anchor, top_limit, penalty=0.0) + _score_regions(
            chat_regs, soft_busy, anchor, top_limit, penalty=_SOFT_PENALTY
        )
        if chat_candidates:
            _, box = min(chat_candidates, key=lambda pair: pair[0])
            return {"side": "left" if box[0] + box[2] <= 1 else "right", "box": box}

    candidates = _score_regions(zones["popup_rois"], strict_busy, anchor, top_limit, penalty=0.0) + _score_regions(
        zones["popup_rois"], soft_busy, anchor, top_limit, penalty=_SOFT_PENALTY
    )
    if not candidates:
        return None
    _, box = min(candidates, key=lambda pair: pair[0])
    return {"side": "left" if box[0] + box[2] <= 1 else "right", "box": box}
