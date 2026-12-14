"""Bounded conditional search for a larger face in already available cover frames."""
import subprocess
from prefetch import Prefetch, parallel_map


def search_host_face(times, checked, chosen, base, boxes, frame_size, base_url, key, avoid,
                     *, has_guests, read, ops):
    """Use already-read near frames and ask about untouched near times only after measuring a small source face."""
    original = ops["host_face"](boxes)
    start_height = ops["face_height_frac"](original, frame_size)
    receipt = {"searched": True, "start_t": chosen, "found": None, "status": "KEEP_SMALL",
               "reason": "NO_LARGER_CLEAN_HOST_FACE"}
    seen_times = {row["t"] for row in checked}
    better = []
    try:
        todo = []
        for index, t in enumerate(times):
            if t not in seen_times:
                seen_times.add(t)
                todo.append((index, t))
        # every frame not yet read is asked whatever the answers are: the first alone, then up to `frame_read_workers` at once
        for (index, t), (row, image, _on_action, seen) in zip(todo, parallel_map(read, todo, ops["frame_read_workers"]())):
            checked.append(row)
            if row["verdict"] != "CLEAN":
                continue
            if seen and not row["repeat"]:
                face = ops["to_source_box"](seen[0], *frame_size)
                height = ops["face_height_frac"](face, frame_size)
                if height is not None and height > start_height:
                    better.append((height, row, image, face, seen[1]))
        # A challenger cannot bypass the ordinary far search by replacing a covered face with an unknown one.
        for _, row, image, face, dhash in sorted(better, key=lambda item: item[0], reverse=True):
            t = row["t"]
            candidate_boxes, state = ops["look_at_boxes"](image, t, base_url, key, frame_size)
            if candidate_boxes is None or state in ("HOST_ABSENT", "FACE_HIDDEN"):
                row["host_search_skip"] = "BOXES_UNVERIFIED"
                continue
            # The dedicated current-host read is the geometry that was ranked.
            candidate_boxes["face"] = [face]
            if has_guests:
                row["face_covered"] = ops["face_covered"](candidate_boxes)
                if row["face_covered"] is not False:
                    row["host_search_skip"] = "FACE_COVERAGE_UNVERIFIED" if row["face_covered"] is None else "FACE_COVERED"
                    continue
            chosen, base, boxes = t, {"t": t, "face": row["face_box"], "dhash": dhash}, candidate_boxes
            receipt.update(found=t, status="SWITCHED", reason="LARGER_LIVE_HOST_FACE")
            break
    except RuntimeError as exc:
        if not str(exc).startswith(("CPA_QUOTA_REFUSED:", "CPA_FALLBACK_FAILED:")):
            raise
        receipt.update(searched=False, status="SEARCH_INCOMPLETE", reason="VISION_UNAVAILABLE")
    return chosen, base, boxes, receipt


def host_search_receipt(receipt, chosen, boxes, checked, frame_size, *, ops):
    """Bind the search to the selected frame and expose source-pixel evidence without changing legacy row geometry."""
    face = ops["host_face"](boxes)
    receipt.update(selected_t=chosen, face_box=face, face_height_frac=ops["face_height_frac"](face, frame_size))
    receipt["candidates"] = []
    for row in checked:
        t = row["t"]
        if t == chosen:
            candidate_face = face
        elif t == receipt["start_t"]:
            candidate_face = receipt.get("start_face_box")
        else:
            candidate_face = ops["to_source_box"](row.get("face_box"), *frame_size)
        receipt["candidates"].append({
            "t": t, "verdict": row["verdict"],
            "host_state": row.get("host_state") or ("HOST_VISIBLE" if candidate_face else None),
            "face_box": candidate_face, "face_height_frac": ops["face_height_frac"](candidate_face, frame_size),
            "repeat": row.get("repeat"), "face_covered": row.get("face_covered"), "skipped": row.get("host_search_skip"),
        })
    return receipt


FAR_PARTS = 6           # as the lane's far frames for a guest (step6_cover._pick_cover_frame): the middles of six equal parts of the clip
REASONS = {"HOST_ABSENT": "NO_LIVE_HOST_IN_SELECTED_FRAME", "FACE_HIDDEN": "LIVE_HOST_FACE_HIDDEN"}


def search_confirmed_face(cut, near, checked, chosen, base, boxes, state, frame_size, base_url, key, far_times,
                          *, read_far, workers, ops):
    """The box reading of the chosen frame confirms no face of the host (h1212-cover-glyph-sticker item 3; the finish-4 replays: 1501240
    at 11.90 s, no near frame showed her face; 1587650 at 110.85 s, the face question read one and the box reading none; every route then
    failed for want of her face and the first pass stopped with COVER_NO_ELIGIBLE_CANDIDATE).  As for a guest, far frames of the clip are looked at (the lane's far
    times when it gave them, else the middles of FAR_PARTS parts), at most FAR_FRAMES_MAX, read as the guest's far frames are (`read_far`, frame_reads.far,
    up to `workers` at once, taken in order): the first clean one where her face is read
    and the box reading confirms it is taken, one that repeats a cover of this stream only when no other is found.  The gate does not
    move: a frame without a confirmed face is never taken, and a frame that confirms she is absent or her face hidden keeps its own
    exception (the emote route), not searched, unless the face question read her face there (the two readings disagree: unconfirmed;
    1587650's record cannot tell which the box reading said).  Returns (chosen, base, boxes, receipt)."""
    receipt = {"searched": True, "start_t": chosen, "found": None, "status": state, "reason": REASONS.get(state, "NO_CONFIRMED_SOURCE_FACE")}
    if state != "HOST_UNVERIFIED" and not base.get("face"):      # absent or hidden by both readings: the emote exception
        return chosen, base, boxes, receipt
    if far_times is None:
        try:                  # the clip's length read from the cut (as video_size: a cut ffprobe cannot read has no far frames, recorded)
            length = ops["duration"](cut)
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            receipt["far_unavailable"] = type(exc).__name__
            return chosen, base, boxes, receipt
        far_times = sorted((t for t in (round(length * (i + 0.5) / FAR_PARTS, 3) for i in range(FAR_PARTS))
                            if all(abs(t - n) > 2 for n in near)), key=lambda t: abs(t - chosen))
    receipt["far_looked"], repeat = 0, None
    try:
        with Prefetch(enumerate(far_times[:ops["FAR_FRAMES_MAX"]]), read_far, workers) as frames:
            for (_index, t), (row, image, seen) in frames:
                receipt["far_looked"] += 1
                checked.append(row)
                if row["verdict"] != "CLEAN" or not seen or (row["repeat"] and repeat is not None):
                    continue
                found, found_state = ops["look_at_boxes"](image, t, base_url, key, frame_size)
                if found is None or found_state in ("HOST_ABSENT", "FACE_HIDDEN") or ops["host_face"](found) is None:
                    row["host_search_skip"] = "BOXES_UNVERIFIED"
                    continue
                if row["repeat"]:
                    repeat = (t, {"t": t, "face": seen[0], "dhash": seen[1], "repeat_forced": True}, found)
                    continue
                receipt.update(found=t, status="SWITCHED", reason="CONFIRMED_LIVE_HOST_FACE")
                return t, {"t": t, "face": seen[0], "dhash": seen[1]}, found, receipt
    except RuntimeError as exc:
        if not str(exc).startswith(("CPA_QUOTA_REFUSED:", "CPA_FALLBACK_FAILED:")):
            raise
        receipt.update(status="SEARCH_INCOMPLETE", reason="VISION_UNAVAILABLE")
        return chosen, base, boxes, receipt
    if repeat is not None:
        receipt.update(found=repeat[0], status="SWITCHED", reason="CONFIRMED_LIVE_HOST_FACE", repeat_forced=True)
        return (*repeat, receipt)
    return chosen, base, boxes, receipt
