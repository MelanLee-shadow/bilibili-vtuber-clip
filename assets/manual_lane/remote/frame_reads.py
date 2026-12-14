"""What one candidate frame is asked, for pick_frame.py and its host-face search (cover_host_frame_search.py).

`ops` is pick_frame's own namespace (its `look_at_clean`, `look_at_face`, `extract` are what a test or a tool replaces).  A
frame read ahead of the decision (prefetch.py) and not used is kept in `ahead` by its time: the host-face search that follows
takes it from there, so no frame is asked twice."""
import os


def near(ops, env, ahead, item):
    """(row, image, on_action, seen) of near frame `item` = (index, t): the clean question and, on a clean frame that is not
    the signature move's, her face (the move's frame may hide it: owner 2026-11-14)."""
    index, t = item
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
    path = os.path.join(env["frame_dir"], f"far-{index}.jpg")
    row, image = ops["look_at_clean"](env["cut"], path, t, env["base_url"], env["key"])
    row.update(far=True, face_covered=None)
    seen = ops["look_at_face"](row, path, image, t, env["base_url"], env["key"], env["avoid"]) if row["verdict"] == "CLEAN" else None
    return row, image, seen
