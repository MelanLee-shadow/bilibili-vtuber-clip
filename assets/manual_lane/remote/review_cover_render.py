#!/usr/bin/env python3
"""Replay the selected step-6 cover spec with review text using the existing renderer and pixel audit."""
import hashlib
import importlib.util
import json
import os
import sys

import cover_fast_text
import cover_pixel_audit


def load(path):
    spec = importlib.util.spec_from_file_location("review_render_cover", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(path):
    with open(path, encoding="utf-8") as handle:
        job = json.load(handle)
    renderer = cover_fast_text.fast_renderer(load(job["renderer"]))
    renderer.install_table(renderer.load_styles(job["styles"]))
    spec = job["spec"]
    if source := job.get("source_frame_job"):
        from cover_side import cached_source_host, read_frame_spec, register_background_faces
        if spec.get("frame") == source["frame"]:
            located = cached_source_host(source) if "live_faces" not in spec else None
            if ("live_faces" not in spec and source.get("source_person_boxes")
                    and not read_frame_spec(source).get("face_src") and not located):
                raise ValueError("COVER_FACE_EVIDENCE_MISSING: 旧底图没有主播脸框，需重做封面")
            register_background_faces(source, source["frame"], spec, located, source_guests=job.get("source_guest_faces") or [])
        elif not spec.get("background_face_coverage"):
            raise ValueError("COVER_FACE_EVIDENCE_MISSING: 旧拼接底图缺少人脸坐标，需重做封面")
    if job.get("target_layout"):
        spec["layout"] = job["target_layout"]
    if spec.get("layout") == "auto" and job.get("selected_layout"):
        spec["layout"] = job["selected_layout"]
    old = spec["lines"]
    if job.get("column_rows"):
        spec["lines"] = [{**old[min(i, len(old) - 1)], "text": row["text"], "punch": row["punch"]}
                         for i, row in enumerate(job["column_rows"])]
    else:
        spec["lines"] = [{**old[-1 if i == len(job["lines"]) - 1 else 0], "text": text}
                         for i, text in enumerate(job["lines"])]
    if len(old) == 1 and len(spec["lines"]) > 1:
        spec["lines"][0].pop("punch", None)
    if job.get("style_id"):
        spec["style_id"] = job["style_id"]
    try:
        image, rows, selection = renderer.render(spec, job["font"], content_sha256=job["content_sha256"])
    except SystemExit as exc:
        message = str(exc)
        if any(part in message for part in ("最多只能放到", "脸周围放不下文字", "压到脸或要保留的画面", "超过 9 字")):
            raise ValueError(f"COVER_TITLE_TOO_SMALL: RENDER_REFUSED: {message}") from exc
        raise
    try:
        base, mask, audit = cover_pixel_audit.audit(renderer, spec, rows, job["font"], image)
    except ValueError as exc:
        if "GUEST_FACE_UNVERIFIED" in str(exc):
            raise ValueError("COVER_FACE_EVIDENCE_MISSING: GUEST_FACE_UNVERIFIED") from exc
        if "PIXEL_AUDIT_TEXT_ON_FACE" in str(exc):
            raise ValueError("COVER_TITLE_TOO_SMALL: RENDER_REFUSED: 文字像素压到实测人脸") from exc
        raise
    if audit["background_rgb_sha256"] != job["background_rgb_sha256"]:
        raise ValueError("selected cover background changed")
    if job.get("font_sha256") and audit["font_sha256"] != job["font_sha256"]:
        raise ValueError("selected cover font changed")
    if audit.get("status") != "PASS":
        raise ValueError(f"selected cover pixel audit failed: {audit}")
    for face in job.get("protected_faces") or []:
        if not (isinstance(face, list) and len(face) == 4 and all(type(value) is int for value in face)
                and 0 <= face[0] < face[2] <= renderer.W and 0 <= face[1] < face[3] <= renderer.H):
            raise ValueError("selected cover protected face is invalid")
        area = (face[2] - face[0]) * (face[3] - face[1])
        if area - mask.crop(tuple(face)).histogram()[0] > area * job["max_face_cover_share"]:
            raise ValueError("COVER_TITLE_TOO_SMALL: RENDER_REFUSED: 文字压到实测人脸，需缩短或换构图")
    size = max(int(row["size"]) for row in rows)
    if size < int(job["punch_floor_px"]):
        raise ValueError(f"COVER_TITLE_TOO_SMALL: font_px={size} floor_px={job['punch_floor_px']} "
                         f"line_chars={[len(line) for line in job['lines']]}")
    out = job["out"]
    os.makedirs(out, exist_ok=True)
    image.save(f"{out}/cover.png")
    image.save(f"{out}/cover.jpg", quality=90)
    base.save(f"{out}/pre-overlay.png")
    mask.save(f"{out}/title-mask.png")
    with open(f"{out}/cover.png", "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    with open(f"{out}/result.json", "w", encoding="utf-8") as handle:
        json.dump({"spec": spec, "lines": job["lines"], "image_sha256": digest,
                   "pixel_audit": audit, "rendered": rows, "selection": selection}, handle, ensure_ascii=False)


if __name__ == "__main__":
    main(sys.argv[1])
