#!/usr/bin/env python3
"""survey_screen_ocr.py CUT.mp4 FRAME_DIR OUT_LAYOUT.json OUT_LINES.json DURATION_S

Phase 1 (Screen Zone Survey): sample frames across CUT.mp4 with local RapidOCR ("tiny")
and geometrically locate `chat_roi`, `sc_roi`, and `lyrics_roi`.
Phase 2 (Screen Danmaku Extraction): crop to `chat_roi` / `sc_roi` at ~1.5 s intervals with
local RapidOCR ("small"), deduplicate scrolling lines across frames, and write `danmaku/lines.json`
tagged with `clock="screen", source="screen_ocr"` (streamer-screen visibility time `t_s..end_t_s`).
Zero LLM calls.
"""
from __future__ import annotations

import json
import os
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ocr_frames
import pick_frame

SC_HEADER_RE = re.compile(r"(?:CN¥|RMB|￥|¥)\s*\d+(?:\.\d+)?", re.I)
COLON_RE = re.compile(r"^([^:：]{1,16})[:：]\s*(.+)$")
BADGE_ONLY_RE = re.compile(r"^[\[\]【】()（）0-9Lv.+\-\s]+$", re.I)


def _clamp_roi(x0: float, y0: float, x1: float, y1: float, pad_x: float = 0.02, pad_y: float = 0.02) -> list[float]:
    a, b = max(0.0, round(x0 - pad_x, 3)), max(0.0, round(y0 - pad_y, 3))
    c, d = min(1.0, round(x1 + pad_x, 3)), min(1.0, round(y1 + pad_y, 3))
    return [a, b, max(a + 0.05, c), max(b + 0.05, d)]


def _union_roi(rois: list[list[float]]) -> list[float]:
    return [min(r[0] for r in rois), min(r[1] for r in rois), max(r[2] for r in rois), max(r[3] for r in rois)]


def _inside(box: list[float], roi: list[float] | None) -> bool:
    if roi is None:
        return False
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    return roi[0] - 0.02 <= cx <= roi[2] + 0.02 and roi[1] - 0.02 <= cy <= roi[3] + 0.02


def survey_zones(frames_out: list[dict]) -> dict:
    left_col, right_col, sc_boxes, bottom_band = [], [], [], []
    for row in frames_out:
        t = float(row["t"])
        frame_boxes = [
            b for b in row.get("boxes", [])
            if b.get("score", 0.0) >= 0.45 and b.get("text", "").strip() and not ocr_frames.player_chrome(b["text"])
        ]
        for b in frame_boxes:
            x0, y0, x1, y1 = b["box"]
            w, h, cx = x1 - x0, y1 - y0, (x0 + x1) / 2.0
            txt = b["text"].strip()
            if SC_HEADER_RE.search(txt) and y0 < 0.72:
                sc_boxes.append([max(0.0, x0 - 0.02), max(0.0, y0 - 0.04), min(1.0, x1 + 0.22), min(1.0, y1 + 0.22)])
            if w <= 0.48 and h <= 0.09:
                if cx < 0.46:
                    left_col.append((t, b))
                elif cx > 0.54:
                    right_col.append((t, b))
            if y0 >= 0.62 and h <= 0.09 and ":" not in txt and "：" not in txt:
                bottom_band.append((t, b))

    def pick_chat_col(items: list[tuple[float, dict]]) -> list[float] | None:
        if len(items) < 4:
            return None
        ys = [b["box"][1] for _, b in items] + [b["box"][3] for _, b in items]
        texts = {ocr_frames.normalized(b["text"]) for _, b in items if ocr_frames.normalized(b["text"])}
        colons = sum(1 for _, b in items if COLON_RE.match(b["text"].strip()))
        if (max(ys) - min(ys) >= 0.10 and len(texts) >= 3) or (colons >= 2 and len(texts) >= 2):
            return _clamp_roi(
                min(b["box"][0] for _, b in items), min(b["box"][1] for _, b in items),
                max(b["box"][2] for _, b in items), max(b["box"][3] for _, b in items),
                pad_x=0.03, pad_y=0.04,
            )
        return None

    left_roi, right_roi = pick_chat_col(left_col), pick_chat_col(right_col)
    chat_roi = (left_roi if len(left_col) >= len(right_col) else right_roi) if (left_roi and right_roi) else (left_roi or right_roi)
    sc_roi = _union_roi(sc_boxes) if sc_boxes else None
    lyrics_items = [(t, b) for t, b in bottom_band if not _inside(b["box"], chat_roi)]
    lyrics_texts = {ocr_frames.normalized(b["text"]) for _, b in lyrics_items if len(ocr_frames.normalized(b["text"])) >= 3}
    lyrics_roi = (
        _clamp_roi(min(b["box"][0] for _, b in lyrics_items), min(b["box"][1] for _, b in lyrics_items),
                   max(b["box"][2] for _, b in lyrics_items), max(b["box"][3] for _, b in lyrics_items))
        if len(lyrics_items) >= 2 and len(lyrics_texts) >= 2 else None
    )
    return {"chat_roi": chat_roi, "sc_roi": sc_roi, "lyrics_roi": lyrics_roi}


def _parse_chat_line(raw: str) -> tuple[str, str]:
    text = " ".join(raw.strip().split())
    if not text or BADGE_ONLY_RE.fullmatch(text):
        return "", ""
    m = COLON_RE.match(text)
    if m:
        sender, body = m.group(1).strip(), m.group(2).strip()
        if sender.lower() not in {"sc", "弹幕", "系统", "提示"} and len(ocr_frames.normalized(body)) >= 1:
            return sender, body
    return "", text


def deduplicate_observations(observations: list[dict], *, window_s: float = 45.0) -> list[dict]:
    merged: list[dict] = []
    for obs in observations:
        norm = ocr_frames.normalized(obs["text"])
        if len(norm) < 2:
            continue
        t = round(float(obs["t_s"]), 2)
        kind = obs.get("type")
        matched = None
        for prev in reversed(merged):
            if t - float(prev["end_t_s"]) > window_s:
                break
            if prev.get("type") != kind:
                continue
            p_norm = prev["_norm"]
            if norm == p_norm or (
                min(len(norm), len(p_norm)) >= 5
                and (norm in p_norm or p_norm in norm or SequenceMatcher(None, norm, p_norm).ratio() >= 0.86)
            ):
                matched = prev
                break
        if matched is not None:
            matched["end_t_s"] = max(float(matched["end_t_s"]), t)
            if len(norm) > len(matched["_norm"]) or (len(norm) == len(matched["_norm"]) and obs.get("score", 0) > matched["_score"]):
                matched["text"], matched["_norm"], matched["_score"] = obs["text"], norm, obs.get("score", 0)
            if obs.get("sender") and not matched.get("sender"):
                matched["sender"] = obs["sender"]
        else:
            entry = {"t_s": t, "end_t_s": t, "text": obs["text"], "clock": "screen", "source": "screen_ocr", "_norm": norm, "_score": obs.get("score", 0.0)}
            if obs.get("sender"):
                entry["sender"] = obs["sender"]
            if kind:
                entry["type"] = kind
            merged.append(entry)
    for row in merged:
        row.pop("_norm", None)
        row.pop("_score", None)
    return merged


def extract_lines_from_frames(frames_out: list[dict], zones: dict) -> list[dict]:
    chat_roi, sc_roi = zones.get("chat_roi"), zones.get("sc_roi")
    observations: list[dict] = []
    for row in sorted(frames_out, key=lambda r: float(r["t"])):
        t = float(row["t"])
        boxes = sorted(
            (b for b in row.get("boxes", []) if b.get("score", 0.0) >= 0.55 and b.get("text", "").strip() and not ocr_frames.player_chrome(b["text"])),
            key=lambda b: (round(b["box"][1], 2), round(b["box"][0], 2)),
        )
        i = 0
        while i < len(boxes):
            b = boxes[i]
            txt = b["text"].strip()
            if sc_roi and _inside(b["box"], sc_roi) and SC_HEADER_RE.search(txt):
                header_clean = SC_HEADER_RE.sub("", txt).strip(" :：-·|")
                body_parts, j = [], i + 1
                while j < len(boxes) and _inside(boxes[j]["box"], sc_roi) and not SC_HEADER_RE.search(boxes[j]["text"]):
                    if boxes[j]["box"][1] - b["box"][3] > 0.16:
                        break
                    body_parts.append(boxes[j]["text"].strip())
                    j += 1
                if body_parts:
                    observations.append({"t_s": t, "type": "sc", "sender": header_clean[:24] if header_clean else "", "text": " ".join(body_parts), "score": b["score"]})
                    i = j
                    continue
            if (chat_roi and _inside(b["box"], chat_roi)) or (sc_roi and _inside(b["box"], sc_roi)):
                if not SC_HEADER_RE.fullmatch(txt):
                    sender, body = _parse_chat_line(txt)
                    if body:
                        observations.append({"t_s": t, "sender": sender, "text": body, "score": b["score"]})
            i += 1
    return deduplicate_observations(observations)


def _sample_times(duration_s: float, count: int) -> list[float]:
    if duration_s <= 1.0:
        return [round(max(0.0, duration_s / 2.0), 2)]
    span = max(0.2, duration_s - 0.8)
    return [round(0.4 + span * k / max(1, count - 1), 2) for k in range(count)]


def main(argv: list[str]) -> int:
    if len(argv) != 6:
        raise SystemExit("usage: survey_screen_ocr.py CUT.mp4 FRAME_DIR OUT_LAYOUT.json OUT_LINES.json DURATION_S")
    cut, frame_dir, out_layout, out_lines, dur_raw = argv[1], Path(argv[2]), Path(argv[3]), Path(argv[4]), float(argv[5])
    out_layout.parent.mkdir(parents=True, exist_ok=True)
    out_lines.parent.mkdir(parents=True, exist_ok=True)
    if not ocr_frames.ocr_available():
        out_layout.write_text(json.dumps({"available": False, "zones": {}}, ensure_ascii=False, indent=1), encoding="utf-8")
        out_lines.write_text("[]\n", encoding="utf-8")
        return 0
    frame_dir.mkdir(parents=True, exist_ok=True)
    extracted: dict[float, str] = {}

    def ensure_frames(times: list[float], prefix: str) -> list[dict]:
        reqs = []
        for idx, t in enumerate(times):
            if t not in extracted:
                img = frame_dir / f"{prefix}_{idx:04d}_{int(round(t * 100)):06d}.jpg"
                if not img.is_file():
                    pick_frame.extract(cut, t, str(img))
                extracted[t] = str(img)
            reqs.append({"id": f"{prefix}_{idx}", "t": t, "path": extracted[t]})
        return reqs

    survey_n = min(12, max(4, round(dur_raw / 15.0)))
    survey_reqs = ensure_frames(_sample_times(dur_raw, survey_n), "s")
    survey_doc = ocr_frames.read_batch("tiny", survey_reqs)
    if survey_doc is None:
        out_layout.write_text(json.dumps({"available": False, "zones": {}}, ensure_ascii=False, indent=1), encoding="utf-8")
        out_lines.write_text("[]\n", encoding="utf-8")
        return 0
    zones = survey_zones(survey_doc["frames"])
    active_rois = [r for r in (zones.get("chat_roi"), zones.get("sc_roi")) if r is not None]
    lines: list[dict] = []
    step_s = max(1.5, round(dur_raw / 160.0, 2))
    if active_rois:
        roi = _union_roi(active_rois)
        dense_times, t = [], 0.2
        while t < max(0.3, dur_raw - 0.1):
            dense_times.append(round(t, 2))
            t += step_s
        dense_doc = ocr_frames.read_batch("small", ensure_frames(dense_times, "d"), roi=roi)
        if dense_doc is not None:
            lines = extract_lines_from_frames(dense_doc["frames"], zones)
    layout_payload = {"available": True, "survey_frames": len(survey_reqs), "sample_step_s": step_s if active_rois else None, "extracted_lines": len(lines), "zones": zones}
    out_layout.write_text(json.dumps(layout_payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    out_lines.write_text(json.dumps(lines, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
