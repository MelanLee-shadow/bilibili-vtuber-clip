"""Choose one stable on-stage card rectangle for the entire clip, in survey coordinates."""

from __future__ import annotations

from math import isfinite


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
    return a[0] < b[2] + 0.01 and b[0] < a[2] + 0.01 and a[1] < b[3] + 0.01 and b[1] < a[3] + 0.01


def position(zones):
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
        zones.get("lyrics_roi"),
        music.get("title_roi"),
        music.get("lyrics_roi"),
        video.get("video_box"),
        video.get("subtitle_roi"),
    ]
    anchor = _rect(zones.get("chat_roi")) or _rect(zones.get("sc_roi"))
    candidates = []
    for region in zones["popup_rois"]:
        if not _rect(region):
            continue
        left, top, right, bottom = region
        left, top, right, bottom = max(0.02, left), max(0.035, top), min(0.98, right), min(0.61, bottom)
        if right - left < 0.27 or bottom - top < 0.255:
            continue
        if anchor:
            cx, cy = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
        else:
            cx, cy = (left + right) / 2, (top + bottom) / 2
        w, h = min(0.35, right - left), min(0.41, bottom - top)
        # Allow an obstacle at one end of a wide clear strip.
        for x in (min(right - w, max(left, cx - w / 2)), left, right - w):
            for y in (min(bottom - h, max(top, cy - h / 2)), top, bottom - h):
                rect = [x, y, x + w, y + h]
                if any(_overlap(rect, box) for box in busy if _rect(box)):
                    continue
                distance = (x + w / 2 - cx) ** 2 + (y + h / 2 - cy) ** 2
                candidates.append((distance - w * h, rect))
    if not candidates:
        return None
    _, box = min(candidates, key=lambda pair: pair[0])
    return {"side": "left" if box[0] + box[2] <= 1 else "right", "box": box}
