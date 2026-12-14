#!/usr/bin/env python3
"""read_screen_subtitles.py CUT.mp4 FRAME_DIR FRAMES.json OUT.json

The screen pass locates the watched video using vision. The cue pass reads its
burned-in subtitles with a batch of offline OCR, sending uncertain frames to
the same vision route. frame_batch keeps the existing ordered, resumable rows.
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error

from pathlib import Path

from PIL import Image

import frame_batch
import ocr_frames
import pick_frame
import screen_ocr
import spatial_reading

WORKERS = 4
QUESTION = ("这是直播切片的一帧。正在播放别人做的视频、动画或影片，或画面固定区域正在显示当前播放歌曲/录音的同步歌词时，"
            "video_playing 填 true。直播间播放器的屏幕角落滚动歌词、点歌歌词条也算，无需外部视频窗口。"
            "只有实际显示当前同步歌词的画面 synced_lyrics 才填 true，同时 has_burned_subtitles 填 true。"
            "排除主播形象、摄像头、游戏、观众弹幕聊天栏、SC／礼物区、主播名牌、时钟、房间公告等非字幕文字。"
            "video_subtitle 只逐字抄当前可见的对白字幕或同步歌词，多行用空格连接；没有或看不清填空串。"
            "subtitle_language 写中文、日文、其他或无。video_box 标出外部视频的完整画面，或直播间播放器的同步歌词字幕区域。"
            "边界按 [左,上,右,下] 写全帧归一化坐标 0..1，未播放或边界不明写 null。"
            "ocr_language 用 zh、en、ja、mixed 或 unknown。has_burned_subtitles 表示片中播放内容自带字幕或同步歌词；"
            "当前看不到文字但无法确定整段无字幕时写 null。"
            "subtitle_layout 只有确认是所在画面下方横向居中的单列连续字幕、没有旁置对白或紧邻的节目字时才填 single_centered。"
            "并排、人物各自出字、混合、字幕有遮挡或无法判断时填 null。"
            "subtitle_regions 只圈当前可见的对白字幕或同步歌词，逐行/逐列返回 {text, box}，box 是全帧归一化坐标；"
            "逐字抄出该行（含行内空格），左右两列分开，遮住或不确定的部分不猜。"
            '只输出 JSON 对象，字段为 video_playing（布尔值）、video_subtitle、subtitle_language、video_box、ocr_language、'
            'has_burned_subtitles、subtitle_layout、subtitle_regions、synced_lyrics（布尔值）。')
# A dispatch that left no answer (the run stopped mid-request) may have been paid for; it is asked again at most this
# many times in all, counted in the frame's journal across runs and directories, then the frame is reported failed.
UNCONFIRMED_RESENDS = 2


def read_answer(text):
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("video_playing"), bool):
        return None
    answer = {"video_playing": raw["video_playing"], "video_subtitle": str(raw.get("video_subtitle") or "").strip(),
              "subtitle_language": str(raw.get("subtitle_language") or "").strip(),
              "video_box": ocr_frames.rect(raw.get("video_box")) if raw["video_playing"] else None}
    if raw.get("ocr_language") in ("zh", "en", "ja", "mixed", "unknown"):
        answer["ocr_language"] = raw["ocr_language"]
    if isinstance(raw.get("has_burned_subtitles"), bool):
        answer["has_burned_subtitles"] = raw["has_burned_subtitles"]
    if raw.get("subtitle_layout") == "single_centered" and answer["video_box"] and answer["video_subtitle"]:
        answer["subtitle_layout"] = "single_centered"
    regions = raw.get("subtitle_regions")
    if answer["video_playing"] and answer["video_subtitle"] and isinstance(regions, list) and 0 < len(regions) <= 4:
        parsed = []
        for part in regions:
            if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                continue
            box = ocr_frames.rect(part.get("box"))
            if box and ocr_frames.normalized(part["text"]) and ocr_frames.normalized(part["text"]) in ocr_frames.normalized(answer["video_subtitle"]):
                parsed.append({"text": part["text"], "box": box})
        if parsed:
            answer["subtitle_regions"] = parsed
            if raw.get("synced_lyrics") is True and answer["video_box"] and answer.get("has_burned_subtitles") is True:
                answer["synced_lyrics"] = True
    return answer


def read_frame(cut, frame_dir, item, prepared=False, screen=False):
    row = {"id": item["id"], "t": item["t"], "ok": False}
    try:
        image = frame_batch.picture(cut, frame_dir, item, prepared)
        row["source"] = "vision"
        text = pick_frame.ask(*frame_batch.vision_route(), image, QUESTION, max_tokens=600, kind="subtitle", t=item["t"])
        answer = read_answer(text)
        if answer is None:
            row["error"] = "unparseable"
        else:
            row.update(answer, ok=True)
            if screen:
                with Image.open(os.path.join(frame_dir, f"{item['id']}.jpg")) as picture:
                    row.update(screen_ocr.descriptors(picture))
    except (subprocess.CalledProcessError, urllib.error.URLError, OSError, ValueError) as exc:
        row.update(ok=False, error=type(exc).__name__)
    return row


def _write_journal(path, record):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


def _remembered_frame(directory, doc, item, read):
    """Reuse a successful answer.  A dispatch a stopped run left unconfirmed is asked again (every frame must end with
    a reading: spatial_reading.settle), at most UNCONFIRMED_RESENDS times in all; the row counts the unconfirmed
    dispatches, since each may have been paid for."""
    if not doc.get("stamp") or not doc.get("run"):
        return read(item)
    key = hashlib.sha256(json.dumps([doc["stamp"], item["id"]]).encode()).hexdigest()
    path = directory / (key + ".json")
    with path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        unconfirmed, lost = False, 0
        if path.is_file():
            try:
                saved = json.loads(path.read_bytes())
            except ValueError:
                return dict(item, ok=False, source="vision", error="representative_journal_invalid")
            if not isinstance(saved, dict) or saved.get("state") not in {"pending", "complete", "failed"}:
                return dict(item, ok=False, source="vision", error="representative_journal_invalid")
            unconfirmed = saved["state"] == "pending"
            lost = int(saved.get("unconfirmed") or 0) + unconfirmed
            if not unconfirmed and not isinstance(saved.get("row"), dict):
                return dict(item, ok=False, source="vision", error="representative_journal_invalid")
            if not unconfirmed and ((saved["state"] == "complete" and not saved.get("fallback"))
                                    or saved.get("run") == doc["run"] or lost > UNCONFIRMED_RESENDS):
                return saved["row"]
            if lost > UNCONFIRMED_RESENDS:
                row = dict(item, ok=False, source="vision", error="unconfirmed_dispatch_limit", unconfirmed_dispatches=lost)
                _write_journal(path, {"state": "failed", "run": doc["run"], "row": row, "unconfirmed": lost})
                return row
        _write_journal(path, {"state": "pending", "run": doc["run"], "unconfirmed": lost})
        try:
            row = read(item)
        except RuntimeError as exc:
            if str(exc).startswith(("CPA_QUOTA_REFUSED:", "CPA_FALLBACK_FAILED:")):
                error = str(exc).split(":", 1)[0]
                _write_journal(path, {"state": "failed", "run": doc["run"], "unconfirmed": lost,
                                      "row": dict(item, ok=False, source="vision", error=error)})
            raise
        fallback = next((c["fallback_from"] for c in list(pick_frame.CALLS)
                         if c.get("t") == item["t"] and c.get("fallback_from")), None)
        if fallback:
            row["fallback_from"] = fallback
        if lost:
            row["asked_again_after_unconfirmed_dispatch"] = True
            row["unconfirmed_dispatches"] = lost
        _write_journal(path, {"state": "complete" if row["ok"] else "failed", "run": doc["run"],
                              "row": row, "fallback": fallback, "unconfirmed": lost})
    return row


def _excluded_zones(doc):
    layout = doc.get("screen_layout")
    if not isinstance(layout, dict):
        return []
    rois = []
    for k in ("chat_roi", "sc_roi"):
        if r := ocr_frames.rect(layout.get(k)):
            rois.append(r)
    for item in layout.get("ignore_rois") or []:
        if r := ocr_frames.rect(item):
            rois.append(r)
    return rois


def _filter_frame_boxes(frames, excluded):
    if not excluded:
        return frames
    cleaned = []
    for row in frames:
        kept = []
        for b in row.get("boxes", []):
            cx, cy = (b["box"][0] + b["box"][2]) / 2.0, (b["box"][1] + b["box"][3]) / 2.0
            if any(r[0] - 0.01 <= cx <= r[2] + 0.01 and r[1] - 0.01 <= cy <= r[3] + 0.01 for r in excluded):
                continue
            kept.append(b)
        cleaned.append({**row, "boxes": kept})
    return cleaned


def _cue_pass(cut, frame_dir, doc, out_json):
    refs = [r for r in doc.get("screen_frames", []) if r.get("ok") and isinstance(r.get("video_playing"), bool)]
    screen_dir = Path(frame_dir).with_name("screen-frames")
    pictures = {r["id"]: str(path) for r in refs if (path := screen_dir / (r["id"] + ".jpg")).is_file()}
    lines = doc.get("danmaku", [])
    excluded = _excluded_zones(doc)
    def analyze(frames):
        plan = spatial_reading.plan(_filter_frame_boxes(frames, excluded), refs, lines, doc.get("cue_texts", {}), pictures)
        if any(ref.get("synced_lyrics") for ref in refs):
            for window in plan["windows"]:
                window["lyric_anchors"] = [region["box"] for ref in refs if ref.get("synced_lyrics")
                                           for region in ref["subtitle_regions"] if region["box"] in window["seed"]]
        return plan

    plan = frame_batch.prepare_ocr(doc, cut, frame_dir, analyze)
    journal = Path(frame_dir) / ".representatives"
    journal.mkdir(exist_ok=True)
    lookup, locks, scenes = {}, [], {}
    for index, window in enumerate(plan["windows"]):
        locks.append(threading.Lock())
        lookup.update((row["id"], index) for row in window["rows"])
    items = {item["id"]: item for item in doc["frames"]}

    def representative(item):
        return read_frame(cut, frame_dir, item, prepared=True)

    def confirm(key):
        return _remembered_frame(journal, doc, items[key], representative)

    def read(item):
        # The window's scene (its OCR and probes) is worked out once; each frame then settles on its own, so a long
        # window keeps its rows as they come and a round's budget stops between frames (926880_r2, 2026-12-06).
        fid = item["id"]
        if fid in plan["failures"]:
            return plan["failures"][fid]
        index = lookup[fid]
        with locks[index]:
            if index not in scenes:
                window = plan["windows"][index]
                initial = {row["id"]: plan["local"][row["id"]] for row in window["rows"] if row["id"] in plan["local"]}
                rows = spatial_reading.scene(window, initial, lines, confirm, jpeg_dir=Path(frame_dir), model=plan["model"])
                anchors = window.get("lyric_anchors", []) + [region["box"] for row in rows.values() if row.get("synced_lyrics")
                                                            for region in row["subtitle_regions"]]
                for row in rows.values():
                    if row.get("source") == "local_ocr" and (regions := row.get("subtitle_regions")) and all(
                            any(spatial_reading._in_lane(region, anchor) for anchor in anchors) for region in regions):
                        row["synced_lyrics"] = True
                scenes[index] = rows
        return spatial_reading.settle({fid: scenes[index][fid]}, confirm)[fid]

    frame_batch.run(doc, out_json, read, WORKERS, {"question": QUESTION, "ocr_model": plan["model"],
                                                  "windows": len(plan["windows"])})


def _screen_pass(cut, frame_dir, doc, out_json):
    plan = frame_batch.prepare_ocr(doc, cut, frame_dir, screen_ocr.survey_plan)
    items = {item["id"]: item for item in doc["frames"]}
    journal = Path(frame_dir) / ".representatives"
    journal.mkdir(exist_ok=True)
    locks = {fid: threading.Lock() for fid in items}
    answers = {}

    def ask(item):
        return read_frame(cut, frame_dir, item, prepared=True, screen=True)

    def reference(fid):
        with locks[fid]:
            if fid not in answers:
                answers[fid] = _remembered_frame(journal, doc, items[fid], ask)
            return answers[fid]

    def read(item):
        fid = item["id"]
        if fid in plan["failures"]:
            return plan["failures"][fid]
        if fid in plan["parents"]:
            ref = reference(plan["parents"][fid])
            local = screen_ocr.survey_subtitle(plan["rows"][fid], ref, doc["screen_cues"].get(fid, []),
                                               doc.get("danmaku", []))
            if local:
                return dict(local, synced_lyrics=True) if ref.get("synced_lyrics") else local
        return reference(fid)

    frame_batch.run(doc, out_json, read, WORKERS, {"question": QUESTION, "ocr_model": "tiny" if plan["rows"] else None})


def main(argv):
    cut, frame_dir, doc, out_json = frame_batch.inputs(argv)
    if doc.get("mode") == "cue" or doc.get("screen_frames"):
        _cue_pass(cut, frame_dir, doc, out_json)
    elif doc.get("mode") == "screen" and doc.get("screen_cues") and len(doc["frames"]) > 1:
        _screen_pass(cut, frame_dir, doc, out_json)
    else:
        frame_batch.run(doc, out_json, lambda item: read_frame(cut, frame_dir, item, screen=doc.get("mode") == "screen"),
                        WORKERS, {"question": QUESTION, "ocr_model": None})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
