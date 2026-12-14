#!/usr/bin/env python3
"""look_at_frames.py CUT.mp4 FRAME_DIR FRAMES.json OUT.json

Answer one subtitle-agent question on up to three frames. Transcription can
use one offline OCR batch. Visual questions and ambiguous OCR use the existing
vision client. OUT.json keeps seen, answer, per-frame source and call receipts.
"""
import json
import re
import unicodedata
import subprocess
import sys
import urllib.error

import frame_batch
import ocr_frames
import pick_frame

WORKERS = 3
WRAP = ("这是直播切片的一帧（1920x1080）。请只根据这张画面回答下面的问题。看得见什么就如实写什么，"
        "画面上的文字逐字照抄；画面里看不出、看不清的就说看不出，不要按常理或问题的暗示去猜。\n"
        "问题：{question}\n"
        "只输出一个 JSON 对象：{{\"seen\": true或false（画面上能否看出问题问的东西）, \"answer\": \"一两句话的回答\"}}。")


def read_answer(text):
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("seen"), bool):
        return None
    return {"seen": raw["seen"], "answer": str(raw.get("answer") or "").strip()}


# Full-match a transcription request. Additional clauses (even a trailing yes/no
# question about a person or scene) require visual reasoning.
TEXT = r"(?:字幕|文字|字|标题|片名|姓名|名字|名称|配字|用户名|昵称|题干)"
REGIONS = {"左上角": (0,0,.5,.5), "右上角": (.5,0,1,.5), "左下角": (0,.5,.5,1), "右下角": (.5,.5,1,1),
           "中央": (.25,.25,.75,.75), "下方": (0,.65,1,1), "底部": (0,.65,1,1)}
POSITION = "(?:" + "|".join(REGIONS) + ")"
WHERE = rf"(?:(?:画面|屏幕){POSITION}?|视频|播放器|牌子|名牌|{POSITION})"
ZH_TEXT = re.compile(rf"(?:请)?(?:只)?(?:分别)?(?:逐帧|逐字)?(?:读出|读一下|抄写|抄下|抄录|照抄|转录)?(?:这(?:一)?帧|此刻)?"
                     rf"(?:{WHERE}(?:中|里|上|内)?(?:显示|写)?的?)?(?:全部|所有)?{TEXT}"
                     r"(?:上|里)?(?:写的|写着|显示的|显示|写)?(?:是什么|什么|了什么|哪些字|怎么写)?[？?。！!]?")
ZH_WHAT = re.compile(rf"(?:请问)?(?:{WHERE})(?:中|里|上)?(?:都)?(?:写着|写了|显示)(?:什么|哪些)(?:字|文字|字幕|标题|名字)?[？?]?")
EN_WHAT = re.compile(r"what (?:text|words|subtitles?) (?:is|are) (?:visible|shown|on (?:the )?screen)[?.]?", re.I)
EN_TEXT = re.compile(r"(?:please )?(?:(?:read|transcribe|copy) (?:all |the )*(?:(?:on[- ]screen|visible) )?"
                     r"(?:text|subtitles?|title|name)|what (?:does|do) the (?:subtitles?|title|sign) say)[.?!]?", re.I)


def text_question(question):
    # Ignore a trailing transcription instruction, never an arbitrary second question.
    question = re.sub(r"[，。；](?:看不清(?:就|则)(?:说明|留空)|不要猜测?|请逐字抄录)[。！]?$", "", question.strip())
    return any(pattern.fullmatch(question) for pattern in (ZH_TEXT, ZH_WHAT, EN_TEXT, EN_WHAT))


def _literal(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def anchored_readings(frames, spec, lines):
    """A positive finding of a literal line in a caller-specified crop is all this route proves."""
    area = spec["roi"]
    anchors = tuple(_literal(x) for x in spec["anchors"])
    result = ocr_frames.read_batch("small", frames, roi=area)
    local = {}
    for row in result["frames"] if result else ():
        hits = [b for b in row["boxes"] if any(a in _literal(b["text"]) for a in anchors)]
        if len(hits) != 1:
            continue
        hit, = hits
        left, top, right, bottom = hit["box"]
        # Clipped lines, chat, UI and more than one hit mean the crop cannot settle the question.
        if (hit["score"] < .9 or min(left - area[0], top - area[1], area[2] - right, area[3] - bottom) < .003
                or ocr_frames.player_chrome(hit["text"]) or ocr_frames.matches_chat(hit["text"], lines, row["t"])):
            continue
        local[row["id"]] = {"id": row["id"], "t": row["t"], "ok": True, "seen": True,
                            "answer": hit["text"].strip(), "source": "local_ocr"}
    return {"local": local, "model": "small" if result is not None else None}


def text_readings(frames, question, lines):
    result = ocr_frames.read_batch("small", frames)
    local = {}
    if result is not None:
        area = next((rect for word, rect in REGIONS.items() if word in question), (0, 0, 1, 1))
        all_text = bool(re.search(r"(?:全部|所有)(?:文字|字)|(?:all |on[- ]screen |visible )text", question, re.I))
        for row in result["frames"]:
            boxes = [b for b in row["boxes"] if area[0] <= b["box"][0] < b["box"][2] <= area[2]
                     and area[1] <= b["box"][1] < b["box"][3] <= area[3] and b["text"].strip() and
                     not ocr_frames.player_chrome(b["text"]) and not ocr_frames.matches_chat(b["text"], lines, row["t"])]
            if boxes and (all_text or len(boxes) == 1) and min(b["score"] for b in boxes) >= .80:
                local[row["id"]] = {"id": row["id"], "t": row["t"], "ok": True, "seen": True,
                                    "answer": " ".join(b["text"] for b in boxes), "source": "local_ocr"}
    return {"local": local, "model": "small" if result is not None else None}


def look(cut, frame_dir, question, item, prepared=False):
    row = {"id": item["id"], "t": item["t"], "ok": False}
    try:
        image = frame_batch.picture(cut, frame_dir, item, prepared)
        row["source"] = "vision"
        text = pick_frame.ask(*frame_batch.vision_route(), image, WRAP.format(question=question), max_tokens=400, kind="look", t=item["t"])
    except (subprocess.CalledProcessError, urllib.error.URLError, OSError, ValueError) as exc:
        row["error"] = type(exc).__name__
        return row
    answer = read_answer(text)
    if answer is None:
        row["error"] = "unparseable"
        return row
    row.update(answer, ok=True)
    return row


def main(argv):
    cut, frame_dir, doc, out_json = frame_batch.inputs(argv)
    question = doc["question"]
    plan = None
    frames = doc["frames"]
    spec = frames[0].get("read_text") if frames else None
    if spec is not None:
        question = (f"只在全画面归一化坐标 [左,上,右,下] {spec['roi']} 内找含任一字串 {spec['anchors']} 的完整一行字。"
                    "找到唯一一行才逐字抄出，多个或看不清则说无法确定。排除直播弹幕，不猜文字从哪里来。")
        if ocr_frames.ocr_available():
            plan = frame_batch.prepare_ocr(doc, cut, frame_dir, lambda frames:
                                           anchored_readings(frames, spec, doc.get("danmaku", [])))
    elif text_question(question) and ocr_frames.ocr_available():
        plan = frame_batch.prepare_ocr(doc, cut, frame_dir, lambda frames:
                                       text_readings(frames, question, doc.get("danmaku", [])))

    def read(item):
        if plan is not None:
            for kind in ("failures", "local"):
                if item["id"] in plan[kind]:
                    return plan[kind][item["id"]]
        return look(cut, frame_dir, question, item, prepared=plan is not None)

    frame_batch.run(doc, out_json, read, WORKERS, {"question": question, "ocr_model": plan["model"] if plan else None})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
