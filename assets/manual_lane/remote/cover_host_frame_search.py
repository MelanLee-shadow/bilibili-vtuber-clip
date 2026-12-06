"""Bounded conditional search for a larger face in already available cover frames."""
import os


def search_host_face(cut, frame_dir, times, checked, chosen, base, boxes, frame_size, base_url, key, avoid,
                     *, has_guests, ops):
    """Use already-read near frames and ask about untouched near times only after measuring a small source face."""
    original = ops["host_face"](boxes)
    start_height = ops["face_height_frac"](original, frame_size)
    receipt = {"searched": True, "start_t": chosen, "found": None, "status": "KEEP_SMALL",
               "reason": "NO_LARGER_CLEAN_HOST_FACE"}
    seen_times = {row["t"] for row in checked}
    better = []
    try:
        for index, t in enumerate(times):
            if t in seen_times:
                continue
            seen_times.add(t)
            path = os.path.join(frame_dir, f"frame-{index}.jpg")
            row, image = ops["look_at_clean"](cut, path, t, base_url, key)
            checked.append(row)
            if row["verdict"] != "CLEAN":
                continue
            seen = ops["look_at_face"](row, path, image, t, base_url, key, avoid)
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
