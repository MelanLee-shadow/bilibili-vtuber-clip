"""What one candidate frame is asked, for pick_frame.py and its host-face search (cover_host_frame_search.py).

`ops` is pick_frame's own namespace (its `look_at_clean`, `look_at_face`, `extract` are what a test or a tool replaces).  A
frame read ahead of the decision (prefetch.py) and not used is kept in `ahead` by its time: the host-face search that follows
takes it from there, so no frame is asked twice.

Every candidate frame of pick_frame.py (near, the host-face search, far, the fallback) is read through `near` or `far`, so
this is the one place that keeps a frame an earlier pass stopped on from being taken (`avoid["refused"]`, written by
cover_kept.avoid_refused): such a frame and any within `within_s` of it come back as a REFUSED row, asked nothing, and no
later step takes a frame whose verdict is not CLEAN."""
import os

REFUSED = "REFUSED"


def refused_row(avoid, t):
    """The row of frame `t` when an earlier pass stopped on it or on one within `avoid["refused"]["within_s"]`, else None."""
    refused = avoid.get("refused") or {}
    hit = next((r for r in refused.get("times") or [] if abs(t - r) < refused["within_s"]), None)
    return None if hit is None else {"t": t, "verdict": REFUSED, "text": f"上一遍因 {hit:.1f}s 的帧停下，不再取"}


def near(ops, env, ahead, item):
    """(row, image, on_action, seen) of near frame `item` = (index, t): the clean question and, on a clean frame that is not
    the signature move's, her face (the move's frame may hide it: owner 2026-11-14)."""
    index, t = item
    if row := refused_row(env["avoid"], t):
        return row, None, False, None
    if t in ahead:
        return ahead[t]
    path = os.path.join(env["frame_dir"], f"frame-{index}.jpg")
    row, image = ops["look_at_clean"](env["cut"], path, t, env["base_url"], env["key"])
    on_action = env["action_t"] is not None and abs(t - env["action_t"]) < 0.01
    seen = (ops["look_at_face"](row, path, image, t, env["base_url"], env["key"], env["avoid"])
            if row["verdict"] == "CLEAN" and not on_action else None)
    ahead[t] = (row, image, on_action, seen)
    return ahead[t]


def far(ops, env, item):
    """(row, image, seen) of far frame `item` = (index, t); the boxes are asked in order, by the caller."""
    index, t = item
    if row := refused_row(env["avoid"], t):
        return dict(row, far=True, face_covered=None), None, None
    path = os.path.join(env["frame_dir"], f"far-{index}.jpg")
    row, image = ops["look_at_clean"](env["cut"], path, t, env["base_url"], env["key"])
    row.update(far=True, face_covered=None)
    seen = ops["look_at_face"](row, path, image, t, env["base_url"], env["key"], env["avoid"]) if row["verdict"] == "CLEAN" else None
    return row, image, seen
