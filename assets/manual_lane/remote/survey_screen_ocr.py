#!/usr/bin/env python3
"""survey_screen_ocr.py CUT.mp4 FRAME_DIR OUT_LAYOUT.json OUT_LINES.json DURATION_S [--layout-only] [--known-chat KNOWN.json]

Upfront screen layout survey & per-zone local RapidOCR extraction:
1. Layout Survey (runs for BOTH clips with native `.xml` and clips without `.xml`):
   - Extracts 4 representative frames across `CUT.mp4` into a 2x2 contact sheet (`layout_sheet_2x2.jpg`)
     and makes AT MOST ONE vision call (`pick_frame.ask`) to identify exact screen regions & chat format:
     `chat_roi`, `chat_style` (`inline_colon` | `stacked_bubble` | `header_time_body` | `plain_lines` | `none`),
     `chat_has_timestamp`, `sc_roi`, `bgm_widget` (`present`, `lyrics_roi`, `title_roi`, `song_title`, `artist`),
     `video_player` (`playing`, `video_box`, `subtitle_roi`, `has_burned_subtitles`, `subtitle_language`),
     and `ignore_rois` (clocks, dates, static room announcements, host nameplate, corner counters).
   - Also runs local RapidOCR (`tiny`) on survey frames: cross-verifies `chat_roi` & `ignore_rois` against
     `--known-chat` (`.xml` danmaku) when available, and provides a zero-LLM geometric fallback when offline.
2. Per-Zone Local RapidOCR Extraction (missing chat or replay with no native SC feed):
   - Crops `CUT.mp4` at ~1.5 s intervals strictly to `chat_roi` / `sc_roi` with RapidOCR (`small`),
     excluding `ignore_rois`, stripping `HH:MM` timestamps, pairing `stacked_bubble` / `header_time_body`
     sender headers with message bodies, dropping cross-frame static overlays, and writing deduplicated
     `clock="screen", source="screen_ocr"` rows to `OUT_LINES.json`.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ocr_frames
import pick_frame

SC_HEADER_RE = re.compile(r"(?:CN¥|RMB|￥|¥)\s*\d+(?:\.\d+)?", re.I)
CLOCK_BOX_RE = re.compile(r"^\d{1,2}[:：.]\d{2}(?:[:：.]\d{2})?$")
HEADER_TIME_RE = re.compile(
    r"^(.{1,20}?)(?:\s+\d{1,2}[:：.]\d{2}(?:[:：.]\d{2})?|\s*(?<!\d)[0-2]?\d[:：][0-5]\d(?::[0-5]\d)?)$"
    r"|^(.{2,20}?[^\d\s])\s*(?:[01]\d|2[0-3])[1478][0-5]\d$"
)
TRAILING_TIME_RE = re.compile(r"\s+\d{1,2}[:：]\d{2}(?:[:：]\d{2})?$")
COLON_RE = re.compile(r"^([^:：]{1,16})[:：]\s*(.+)$")
BADGE_ONLY_RE = re.compile(r"^[\[\]【】()（）0-9Lv.+\-\s]+$", re.I)
DATE_CLOCK_RE = re.compile(
    r"^(?:mon|tue|wed|thu|fri|sat|sun|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|星期[一二三四五六日天]|周[一二三四五六日天]"
    r"|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d{4}[/-]\d{1,2}[/-]\d{1,2}"
    r"|\d{1,2}[:：]\d{2}(?:[:：]\d{2})?)$",
    re.I,
)
STATIC_BANNER_PREFIX_RE = re.compile(r"^(?:本月舰礼|上舰福利|直播通知|房间公告|粉丝群|歌单|点歌规则|置顶)[:：\s]")
PLUS_HANDLE_RE = re.compile(r"^\+[^+]{1,20}\+?$|^[+·•✦★☆♡♥]\s*\S.{1,18}$")

LAYOUT_SURVEY_PROMPT = (
    "这张 2x2 拼图按时间顺序展示了同一条直播切片的 4 个时刻（左上1、右上2、左下3、右下4）。"
    "请识别这套直播画面的固定版面分区。所有矩形坐标均按**单张画面内部**的归一化比例 [左x0, 上y0, 右x1, 下y1]（0.0~1.0）填写；"
    "不存在的区域填 null。只输出一个 JSON 对象，格式如下：\n"
    "{\n"
    '  "chat_roi": [x0,y0,x1,y1] 或 null（观众实时滚动弹幕聊天栏，不含顶栏日期或静态舰礼公告）,\n'
    '  "person_rois": [[x0,y0,x1,y1], ...]（主播、嘉宾主立绘在四帧中占据的范围；不含聊天栏内的小挂件或弹幕气泡头像）,\n'
    '  "popup_rois": [[x0,y0,x1,y1], ...]（四帧均可放大留言的安全区域；若画面存在独立滚动弹幕侧栏 `chat_roi`，必须优先将该弹幕侧栏'
    '（含外框与旁侧留白）作为第一候选区列入，不要因其中有普通滚动弹幕或装饰黑板就跳过它去选边缘窄缝；没有独立弹幕栏时可选空白背景。'
    '避开人物头脸与主躯干、固定SC付费卡片、时钟日期与静态公告角标、视频/游戏主画面及底部字幕'
    '（允许压到一点裙摆、袖边、发梢或桌角边缘）。每块宽至少约五分之一（≥0.20）、高至少约五分之一（≥0.22），'
    '坐标与其他分区相同。没有安全空位或布局变化无法判定时给空数组）,\n'
    '  "chat_style": "inline_colon"（同行 昵称：正文）| "stacked_bubble"（上一行小字昵称、下一行气泡正文，无冒号）'
    ' | "header_time_body"（上一行 昵称 HH:MM 时间、下一行正文）| "plain_lines"（纯弹幕无昵称）| "none",\n'
    '  "chat_has_timestamp": true 或 false（弹幕行是否带 HH:MM 时间戳）,\n'
    '  "sc_roi": [x0,y0,x1,y1] 或 null（固定醒目留言/SC付费卡片区）,\n'
    '  "bgm_widget": {"present": true或false, "lyrics_roi": [x0,y0,x1,y1]或null, "title_roi": [x0,y0,x1,y1]或null, '
    '"song_title": "画面可见歌名或空串", "artist": "歌手或空串"}（仅当画面确有音乐播放器或实时滚动歌词条时 present=true；角落人数/计数角标/时钟绝不算歌词）,\n'
    '  "video_player": {"playing": true或false, "video_box": [x0,y0,x1,y1]或null, "subtitle_roi": [x0,y0,x1,y1]或null, '
    '"has_burned_subtitles": true或false, "subtitle_language": "中文|日文|英文|其他|无"}（正在播放的外部视频/动画小窗及其内嵌字幕带）,\n'
    '  "ignore_rois": [[x0,y0,x1,y1], ...]（必须排除的静态干扰区：时钟、星期日期如 Wed 12/09、静态舰礼公告横幅、主播名牌、角落跳动数字角标）\n'
    "}"
)


def _rect(val: object) -> list[float] | None:
    r = ocr_frames.rect(val)
    return [round(float(v), 3) for v in r] if r else None


def _clamp_roi(x0: float, y0: float, x1: float, y1: float, pad_x: float = 0.02, pad_y: float = 0.02) -> list[float]:
    a, b = max(0.0, round(x0 - pad_x, 3)), max(0.0, round(y0 - pad_y, 3))
    c, d = min(1.0, round(x1 + pad_x, 3)), min(1.0, round(y1 + pad_y, 3))
    return [a, b, max(a + 0.05, c), max(b + 0.05, d)]


def _union_roi(rois: list[list[float]]) -> list[float]:
    return [min(r[0] for r in rois), min(r[1] for r in rois), max(r[2] for r in rois), max(r[3] for r in rois)]


def _inside(box: list[float], roi: list[float] | None, tol: float = 0.02) -> bool:
    if roi is None:
        return False
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    return roi[0] - tol <= cx <= roi[2] + tol and roi[1] - tol <= cy <= roi[3] + tol


def _in_any(box: list[float], rois: list[list[float]] | None) -> bool:
    return any(_inside(box, r, tol=0.01) for r in (rois or []) if r)


def _is_noise_token(text: str) -> bool:
    s = " ".join(text.strip().split())
    if not s or ocr_frames.player_chrome(s) or BADGE_ONLY_RE.fullmatch(s):
        return True
    if DATE_CLOCK_RE.fullmatch(s) or STATIC_BANNER_PREFIX_RE.match(s):
        return True
    return False


def _merge_row_timestamps(raw_boxes: list[dict], *, min_score: float = 0.45) -> list[dict]:
    """Join a sender box and a detached `HH:MM` clock box sitting on the same horizontal row before noise filtering."""
    items = [dict(b) for b in raw_boxes if b.get("score", 0.0) >= min_score and (b.get("text") or "").strip()]
    items.sort(key=lambda b: (round(b["box"][1], 3), round(b["box"][0], 3)))
    used: set[int] = set()
    merged: list[dict] = []
    for i, a in enumerate(items):
        if i in used:
            continue
        atxt = a["text"].strip()
        if not CLOCK_BOX_RE.fullmatch(atxt):
            ax0, ay0, ax1, ay1 = a["box"]
            ah = max(1e-4, ay1 - ay0)
            for j in range(i + 1, len(items)):
                if j in used:
                    continue
                b = items[j]
                bx0, by0, bx1, by1 = b["box"]
                if by0 - ay1 > 0.02:
                    break
                btxt = b["text"].strip()
                if not CLOCK_BOX_RE.fullmatch(btxt):
                    continue
                bh = max(1e-4, by1 - by0)
                v_ov = min(ay1, by1) - max(ay0, by0)
                if v_ov >= 0.45 * min(ah, bh) and -0.015 <= bx0 - ax1 <= 0.085:
                    a = {"box": [ax0, min(ay0, by0), bx1, max(ay1, by1)],
                         "text": f"{atxt} {btxt}", "score": min(a["score"], b["score"])}
                    used.add(j)
                    break
        merged.append(a)
    return merged


def build_contact_sheet(frame_paths: list[str], out_path: Path) -> str:
    """Stitch up to 4 frames into a 1920x1080 2x2 grid JPEG and return base64."""
    from PIL import Image, ImageDraw

    cell_w, cell_h = 960, 540
    canvas = Image.new("RGB", (cell_w * 2, cell_h * 2), (0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    for idx, fp in enumerate(frame_paths[:4]):
        with Image.open(fp) as im:
            resized = im.convert("RGB").resize((cell_w, cell_h), Image.Resampling.BILINEAR)
        ox, oy = (idx % 2) * cell_w, (idx // 2) * cell_h
        canvas.paste(resized, (ox, oy))
        draw.rectangle([ox, oy, ox + 36, oy + 26], fill="black")
        draw.text((ox + 8, oy + 5), f"#{idx + 1}", fill="yellow")
    canvas.save(out_path, format="JPEG", quality=85)
    return base64.b64encode(out_path.read_bytes()).decode("ascii")


def parse_vision_layout(raw_text: str) -> dict | None:
    m = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if not m:
        return None
    try:
        doc = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    style = str(doc.get("chat_style") or "")
    if style not in {"inline_colon", "stacked_bubble", "header_time_body", "plain_lines", "none"}:
        style = "none" if not _rect(doc.get("chat_roi")) else "inline_colon"
    bgm_raw = doc.get("bgm_widget") if isinstance(doc.get("bgm_widget"), dict) else {}
    vp_raw = doc.get("video_player") if isinstance(doc.get("video_player"), dict) else {}
    ignores = [r for r in (_rect(x) for x in (doc.get("ignore_rois") or [])) if r is not None]
    lyrics_roi = _rect(bgm_raw.get("lyrics_roi")) if bgm_raw.get("present") is True else None
    return {
        "chat_roi": _rect(doc.get("chat_roi")),
        "person_rois": doc.get("person_rois"),
        "popup_rois": doc.get("popup_rois"),
        "chat_style": style,
        "chat_has_timestamp": bool(doc.get("chat_has_timestamp")),
        "sc_roi": _rect(doc.get("sc_roi")),
        "lyrics_roi": lyrics_roi,
        "bgm_widget": {
            "present": bool(bgm_raw.get("present") and (lyrics_roi or _rect(bgm_raw.get("title_roi")))),
            "lyrics_roi": lyrics_roi,
            "title_roi": _rect(bgm_raw.get("title_roi")),
            "song_title": str(bgm_raw.get("song_title") or "").strip(),
            "artist": str(bgm_raw.get("artist") or "").strip(),
        },
        "video_player": {
            "playing": bool(vp_raw.get("playing")),
            "video_box": _rect(vp_raw.get("video_box")),
            "subtitle_roi": _rect(vp_raw.get("subtitle_roi")),
            "has_burned_subtitles": bool(vp_raw.get("has_burned_subtitles")),
            "subtitle_language": str(vp_raw.get("subtitle_language") or "无").strip(),
        },
        "ignore_rois": ignores,
        "layout_source": "vision",
    }


def _vision_configured() -> tuple[str, str, bool]:
    base, key, _cred_src = pick_frame.pfc.resolve_api_credentials()
    agy_ok = False
    try:
        agy = pick_frame._load_agy_cli()
        agy_ok = bool(pick_frame.pfc.agy_usable(agy, pick_frame.MODEL, "low"))
    except Exception:
        agy_ok = False
    return base, key, bool((base and key) or agy_ok)


def _infer_chat_style_from_boxes(items: list[tuple[float, dict]]) -> tuple[str, bool]:
    texts = [b["text"].strip() for _, b in items if not _is_noise_token(b["text"])]
    if not texts:
        return "inline_colon", False
    header_times = sum(1 for s in texts if HEADER_TIME_RE.match(s))
    if header_times >= 2:
        return "header_time_body", True
    colons = sum(
        1 for s in texts
        if (m := COLON_RE.match(s)) and not m.group(2).strip()[:2].isdigit() and not STATIC_BANNER_PREFIX_RE.match(s)
    )
    if colons >= max(2, len(texts) // 4):
        return "inline_colon", False
    plus_handles = sum(1 for s in texts if PLUS_HANDLE_RE.match(s))
    if plus_handles >= 2:
        return "stacked_bubble", False
    by_frame: dict[float, list[dict]] = {}
    for t, b in items:
        if not _is_noise_token(b["text"]):
            by_frame.setdefault(t, []).append(b)
    tight_pairs, total_gaps = 0, 0
    for fboxes in by_frame.values():
        ordered = sorted(fboxes, key=lambda x: x["box"][1])
        for up, dn in zip(ordered, ordered[1:], strict=False):
            gap = dn["box"][1] - up["box"][3]
            total_gaps += 1
            up_txt = up["text"].strip()
            if -0.008 <= gap <= 0.022 and len(up_txt) <= 14 and ":" not in up_txt and "：" not in up_txt:
                tight_pairs += 1
    if total_gaps >= 4 and tight_pairs >= max(2, total_gaps // 3):
        return "stacked_bubble", False
    return "inline_colon", False


def survey_zones(frames_out: list[dict], *, known_chat: list[dict] | None = None, vision_zones: dict | None = None) -> dict:
    """Combine optional 1-call vision layout with local-OCR geometry & known `.xml` cross-matching."""
    n_frames = len(frames_out)
    pos_text_counts: Counter[tuple[int, int, str]] = Counter()
    pos_boxes: dict[tuple[int, int, str], list[float]] = {}
    for row in frames_out:
        seen_in_frame: set[tuple[int, int, str]] = set()
        for b in row.get("boxes", []):
            if b.get("score", 0.0) < 0.45 or not b.get("text", "").strip():
                continue
            norm = ocr_frames.normalized(b["text"])
            if not norm:
                continue
            key = (round(b["box"][0] * 25), round(b["box"][1] * 25), norm)
            seen_in_frame.add(key)
            pos_boxes[key] = b["box"]
        for key in seen_in_frame:
            pos_text_counts[key] += 1

    static_ignores: list[list[float]] = []
    known_norms = {ocr_frames.normalized(r.get("text", "")) for r in (known_chat or []) if len(ocr_frames.normalized(r.get("text", ""))) >= 3}
    for key, cnt in pos_text_counts.items():
        bx = pos_boxes[key]
        # Only auto-ignore isolated top-edge room title / nameplate banners (y1 <= 0.075) without SC markers;
        # pinned SCs and slow-scrolling chat messages can legitimately stay at the same coordinates across 4 survey frames!
        if n_frames >= 3 and cnt >= n_frames and bx[3] <= 0.075 and key[2] not in known_norms and "cn" not in key[2]:
            static_ignores.append(_clamp_roi(*bx, pad_x=0.008, pad_y=0.008))

    left_col, right_col, sc_boxes, bottom_band = [], [], [], []
    xml_matched_boxes: list[list[float]] = []
    for row in frames_out:
        t = float(row["t"])
        for b in _merge_row_timestamps(row.get("boxes", []), min_score=0.45):
            txt = b["text"].strip()
            if _is_noise_token(txt):
                static_ignores.append(_clamp_roi(*b["box"], pad_x=0.006, pad_y=0.006))
                continue
            if _in_any(b["box"], static_ignores):
                continue
            x0, y0, x1, y1 = b["box"]
            w, h, cx = x1 - x0, y1 - y0, (x0 + x1) / 2.0
            norm = ocr_frames.normalized(txt)
            if known_norms and len(norm) >= 3 and any(norm == kn or (len(kn) >= 4 and kn in norm) for kn in known_norms):
                xml_matched_boxes.append(b["box"])
            if SC_HEADER_RE.search(txt) and y0 < 0.72:
                sc_boxes.append([max(0.0, x0 - 0.02), max(0.0, y0 - 0.04), min(1.0, x1 + 0.22), min(1.0, y1 + 0.22)])
            if w <= 0.48 and h <= 0.09:
                if cx < 0.46:
                    left_col.append((t, b))
                elif cx > 0.54:
                    right_col.append((t, b))
            non_digit = [c for c in norm if not c.isdigit()]
            if y0 >= 0.62 and h <= 0.09 and w >= 0.14 and len(non_digit) >= 4 and ":" not in txt and "：" not in txt:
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
    ocr_chat_roi = (left_roi if len(left_col) >= len(right_col) else right_roi) if (left_roi and right_roi) else (left_roi or right_roi)
    if len(xml_matched_boxes) >= 2:
        xml_roi = _clamp_roi(
            min(b[0] for b in xml_matched_boxes), min(b[1] for b in xml_matched_boxes),
            max(b[2] for b in xml_matched_boxes), max(b[3] for b in xml_matched_boxes),
            pad_x=0.04, pad_y=0.06,
        )
        ocr_chat_roi = _union_roi([ocr_chat_roi, xml_roi]) if ocr_chat_roi and abs(ocr_chat_roi[0] - xml_roi[0]) < 0.25 else xml_roi

    active_col = left_col if (ocr_chat_roi and ocr_chat_roi[0] < 0.45) else right_col
    inferred_style, inferred_ts = _infer_chat_style_from_boxes(active_col)

    if vision_zones is not None:
        merged = dict(vision_zones)
        if merged.get("chat_roi") is None and ocr_chat_roi is not None and len(xml_matched_boxes) >= 2:
            merged["chat_roi"] = ocr_chat_roi
            merged["chat_style"] = inferred_style
            merged["chat_has_timestamp"] = inferred_ts
        merged["ignore_rois"] = [*(merged.get("ignore_rois") or []), *static_ignores]
        return merged

    sc_roi = _union_roi(sc_boxes) if sc_boxes else None
    lyrics_items = [(t, b) for t, b in bottom_band if not _inside(b["box"], ocr_chat_roi)]
    lyrics_texts = {ocr_frames.normalized(b["text"]) for _, b in lyrics_items if len(ocr_frames.normalized(b["text"])) >= 4}
    lyrics_roi = (
        _clamp_roi(min(b["box"][0] for _, b in lyrics_items), min(b["box"][1] for _, b in lyrics_items),
                   max(b["box"][2] for _, b in lyrics_items), max(b["box"][3] for _, b in lyrics_items))
        if len(lyrics_items) >= 2 and len(lyrics_texts) >= 2 else None
    )
    return {
        "chat_roi": ocr_chat_roi,
        "chat_style": inferred_style if ocr_chat_roi else "none",
        "chat_has_timestamp": inferred_ts,
        "sc_roi": sc_roi,
        "lyrics_roi": lyrics_roi,
        "bgm_widget": {"present": lyrics_roi is not None, "lyrics_roi": lyrics_roi, "title_roi": None, "song_title": "", "artist": ""},
        "video_player": {"playing": False, "video_box": None, "subtitle_roi": None, "has_burned_subtitles": False, "subtitle_language": "无"},
        "ignore_rois": static_ignores,
        "layout_source": "local_ocr",
    }


def _looks_like_stacked_header(up: dict, dn: dict, gap_above: float) -> bool:
    up_txt, dn_txt = up["text"].strip(), dn["text"].strip()
    if not up_txt or not dn_txt or ":" in up_txt or "：" in up_txt:
        return False
    dy = dn["box"][1] - up["box"][3]
    if not (-0.012 <= dy <= 0.032) or abs(dn["box"][0] - up["box"][0]) > 0.09:
        return False
    if PLUS_HANDLE_RE.match(up_txt):
        return True
    up_h, dn_h = up["box"][3] - up["box"][1], dn["box"][3] - dn["box"][1]
    if len(up_txt) <= 14 and dy < gap_above * 0.78 and (up_h <= dn_h * 1.15 or any(c.isascii() and c.isalnum() for c in up_txt)):
        return True
    return False


def _parse_inline_chat_line(raw: str) -> tuple[str, str]:
    text = TRAILING_TIME_RE.sub("", " ".join(raw.strip().split())).strip()
    if not text or _is_noise_token(text):
        return "", ""
    if HEADER_TIME_RE.match(text):
        return "", ""
    m = COLON_RE.match(text)
    if m:
        sender, body = TRAILING_TIME_RE.sub("", m.group(1)).strip(), m.group(2).strip()
        if re.fullmatch(r"\d{2}(?:[:：]\d{2})?", body) and sender[-1:].isdigit():
            return "", ""
        if sender.lower() not in {"sc", "弹幕", "系统", "提示"} and len(ocr_frames.normalized(body)) >= 1:
            return sender, body
    return "", text


def _join_wrapped_lines(parts: list[str]) -> str:
    # A wrap is not a word boundary. Keep spaces recognised within or between boxes verbatim.
    return "".join(parts).strip()


def _weighted_score(boxes: list[dict]) -> float:
    return sum(len(b["text"]) * b["score"] for b in boxes) / sum(len(b["text"]) for b in boxes)


def _sender_key(text: str) -> str:
    # Fan-medal levels after a nickname change between messages and are often misread digits.
    norm = ocr_frames.normalized(text)
    key = norm.rstrip("0123456789")
    return key if len(key) >= 2 else norm


def _is_chat_header_line(txt: str, known_senders: set[str]) -> bool:
    clean = " ".join(txt.strip().split())
    if not clean:
        return False
    if SC_HEADER_RE.search(clean) or HEADER_TIME_RE.match(clean) or PLUS_HANDLE_RE.match(clean):
        return True
    if (m := COLON_RE.match(clean)) and not m.group(2).strip()[:2].isdigit() and not STATIC_BANNER_PREFIX_RE.match(clean):
        return True
    return len(clean) <= 16 and (
        ocr_frames.normalized(clean) in known_senders
        or _sender_key(clean) in {_sender_key(s) for s in known_senders}
    )


def _chat_wrap_edge(frames_out: list[dict], chat_roi: list[float] | None) -> float | None:
    """Right edge where chat lines wrap, measured from the clip itself.

    A line wrapped only because it hit this edge, so the edge (not a character count) says whether the
    next left-aligned line continues the same message; character counts fail in narrow columns.
    """
    if not chat_roi:
        return None
    rights = sorted(
        b["box"][2] for row in frames_out for b in row.get("boxes", [])
        if b.get("score", 0) >= 0.55 and len(ocr_frames.normalized(b.get("text", ""))) >= 4
        and _inside(b["box"], chat_roi, tol=0.008)
    )
    if len(rights) < 8:
        return None
    return rights[int(0.98 * (len(rights) - 1))]


def _reaches_wrap_edge(box: dict, wrap_edge: float | None) -> bool:
    if wrap_edge is None:
        return False
    n = len(ocr_frames.normalized(box["text"]))
    if n < 4:
        return False
    char_w = (box["box"][2] - box["box"][0]) / n
    return box["box"][2] >= wrap_edge - 2.0 * char_w


def _collect_wrapped_body(
    boxes: list[dict],
    start: int,
    roi: list[float],
    known_senders: set[str],
    *,
    chat_style: str = "inline_colon",
    wrap_edge: float | None = None,
) -> tuple[list[dict], int]:
    first = boxes[start]
    body = [first]
    j = start + 1
    roi_w = roi[2] - roi[0]
    first_w = first["box"][2] - first["box"][0]
    bubble = chat_style in {"stacked_bubble", "header_time_body"} and wrap_edge is not None
    while j < len(boxes):
        prev = body[-1]
        prev_txt = prev["text"].strip()
        prev_w = prev["box"][2] - prev["box"][0]
        cand = boxes[j]
        ctxt = cand["text"].strip()
        dy = cand["box"][1] - prev["box"][3]
        prev_h = prev["box"][3] - prev["box"][1]
        if bubble:
            # Lines of one bubble sit at line leading (boxes touch or overlap by up to a third of a line); the
            # next message is separated by bubble padding.  With the wrap edge this replaces character counts.
            if not _reaches_wrap_edge(prev, wrap_edge) or not (-0.5 * prev_h <= dy <= 0.1 * prev_h):
                break
        else:
            min_wrap_w = max(0.08, min(0.50 * roi_w, 0.14)) if len(body) == 1 else 0.65 * first_w
            if len(ocr_frames.normalized(prev_txt)) < 9 or prev_w < min_wrap_w:
                break
            if not (-0.012 <= dy <= 0.016):
                break
        if not (roi and _inside(cand["box"], roi, tol=0.008)):
            break
        if _is_noise_token(ctxt) or _is_chat_header_line(ctxt, known_senders):
            break
        if abs(cand["box"][0] - first["box"][0]) > 0.035:
            break
        if (
            not bubble
            and chat_style in {"stacked_bubble", "header_time_body"}
            and j + 1 < len(boxes)
            and (cand["box"][2] - cand["box"][0]) < 0.60 * first_w
            and _looks_like_stacked_header(cand, boxes[j + 1], max(dy, 0.025))
        ):
            break
        body.append(cand)
        j += 1
    return body, j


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
            gap = t - float(prev["end_t_s"])
            if gap > window_s:
                continue
            p_kind = prev.get("type")
            if obs.get("sender") and prev.get("sender") and obs["sender"] != prev["sender"]:
                continue
            # Only a clipped, unlabelled continuation at the top may extend an earlier paid card.
            if p_kind != kind and not (p_kind == "sc" and obs.get("scroll_tail")):
                continue
            if p_kind == "sc" and (gap <= 0 or gap > 5):
                continue
            p_norm = prev["_norm"]
            short, long_ = min(len(norm), len(p_norm)), max(len(norm), len(p_norm))
            # Repeated phrases can shift a whole period in SequenceMatcher after one OCR error.
            aligned = p_kind == "sc" and short == long_ and sum(a == b for a, b in zip(norm, p_norm)) >= 0.86 * short
            if norm == p_norm or (
                short >= 5
                and (
                    aligned
                    or (short >= 0.45 * long_ and (norm in p_norm or p_norm in norm))
                    or SequenceMatcher(None, norm, p_norm).ratio() >= 0.86
                )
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
            entry = {"t_s": t, "end_t_s": t, "text": obs["text"], "clock": "screen", "source": "screen_ocr",
                     "_norm": norm, "_score": obs.get("score", 0.0)}
            if kind == "sc" or obs.get("sender"):
                entry["sender"] = obs.get("sender", "")
            if kind:
                entry["type"] = kind
            merged.append(entry)
    for row in merged:
        row.pop("_norm", None)
        row.pop("_score", None)
    return merged


def extract_lines_from_frames(frames_out: list[dict], zones: dict) -> list[dict]:
    chat_roi, sc_roi = zones.get("chat_roi"), zones.get("sc_roi")
    ignore_rois = zones.get("ignore_rois") or []
    chat_style = str(zones.get("chat_style") or "inline_colon")

    n_dense = len(frames_out)
    cell_counts: Counter[tuple[int, int, str]] = Counter()
    if n_dense >= 6:
        for row in frames_out:
            seen_cells = {
                (round(b["box"][0] * 20), round(b["box"][1] * 20), ocr_frames.normalized(b.get("text", "")))
                for b in row.get("boxes", []) if b.get("score", 0) >= 0.50 and ocr_frames.normalized(b.get("text", ""))
            }
            for c in seen_cells:
                cell_counts[c] += 1
    frozen_cells = {c for c, cnt in cell_counts.items() if cnt >= max(6, int(0.90 * n_dense)) and c[1] <= 1}

    known_senders: set[str] = set()
    observations: list[dict] = []
    wrap_edge = _chat_wrap_edge(frames_out, chat_roi)

    for row in sorted(frames_out, key=lambda r: float(r["t"])):
        t = float(row["t"])
        boxes = []
        for b in _merge_row_timestamps(row.get("boxes", []), min_score=0.55):
            txt = (b.get("text") or "").strip()
            if not txt or _is_noise_token(txt) or _in_any(b["box"], ignore_rois):
                continue
            cell = (round(b["box"][0] * 20), round(b["box"][1] * 20), ocr_frames.normalized(txt))
            if cell in frozen_cells:
                continue
            boxes.append(b)
        boxes.sort(key=lambda b: (round(b["box"][1], 3), round(b["box"][0], 3)))

        i = 0
        prev_bottom = -1.0
        pending_sc_sender = ""

        def _take_stacked_body(start: int, sender: str) -> tuple[int, float]:
            # The bubble body may wrap; its continuation lines must not be re-read as the next header.
            parts, nxt = _collect_wrapped_body(boxes, start, chat_roi, known_senders,
                                               chat_style=chat_style, wrap_edge=wrap_edge)
            body = _join_wrapped_lines([p["text"].strip() for p in parts])
            if not _is_noise_token(body):
                observations.append({"t_s": t, "sender": sender, "text": body, "score": _weighted_score(parts)})
            return nxt, parts[-1]["box"][3]

        while i < len(boxes):
            b = boxes[i]
            txt = b["text"].strip()
            gap_above = (b["box"][1] - prev_bottom) if prev_bottom >= 0 else 1.0
            in_sc = bool(sc_roi and _inside(b["box"], sc_roi))
            in_chat = bool(chat_roi and _inside(b["box"], chat_roi))

            if (
                (in_sc or in_chat)
                and not SC_HEADER_RE.search(txt)
                and i + 1 < len(boxes)
                and SC_HEADER_RE.fullmatch(boxes[i + 1]["text"].strip())
                and _inside(boxes[i + 1]["box"], chat_roi if in_chat else sc_roi)
                and -0.012 <= boxes[i + 1]["box"][1] - b["box"][3] <= 0.035
                and abs(boxes[i + 1]["box"][0] - b["box"][0]) <= 0.09
                and ":" not in txt
                and "：" not in txt
                and len(txt) <= 24
            ):
                pending_sc_sender = TRAILING_TIME_RE.sub("", txt).strip(" :：-·|+•✦★☆")
                prev_bottom = b["box"][3]
                i += 1
                continue

            if (in_sc and SC_HEADER_RE.search(txt)) or (in_chat and SC_HEADER_RE.fullmatch(txt)):
                header_clean = TRAILING_TIME_RE.sub("", SC_HEADER_RE.sub("", txt)).strip(" :：-·|+•✦★☆")
                sender = header_clean or pending_sc_sender
                pending_sc_sender = ""
                j = i + 1
                header_bottom = b["box"][3]
                if sender:
                    known_senders.add(ocr_frames.normalized(sender))
                body_boxes: list[dict] = []
                if in_sc and not in_chat:
                    sc_above_chat = bool(chat_roi and sc_roi and sc_roi[3] <= chat_roi[1] + 0.02)
                    while (
                        j < len(boxes)
                        and _inside(boxes[j]["box"], sc_roi, tol=0.005)
                        and not (sc_above_chat and chat_roi and boxes[j]["box"][1] >= chat_roi[1] - 0.006)
                        and not SC_HEADER_RE.search(boxes[j]["text"])
                    ):
                        prev_y1 = body_boxes[-1]["box"][3] if body_boxes else header_bottom
                        if boxes[j]["box"][1] - prev_y1 > 0.08:
                            break
                        body_boxes.append(boxes[j])
                        j += 1
                if in_chat and chat_roi and j < len(boxes) and _inside(boxes[j]["box"], chat_roi):
                    if (
                        -0.012 <= boxes[j]["box"][1] - header_bottom <= 0.035
                        and not _is_chat_header_line(boxes[j]["text"], known_senders)
                    ):
                        body_boxes, j = _collect_wrapped_body(boxes, j, chat_roi, known_senders,
                                                              chat_style=chat_style, wrap_edge=wrap_edge)
                if body_boxes:
                    body_text = _join_wrapped_lines([bx["text"] for bx in body_boxes])
                    if not _is_noise_token(body_text):
                        observations.append({"t_s": t, "type": "sc", "sender": sender[:24],
                                             "text": body_text, "score": _weighted_score(body_boxes)})
                prev_bottom = boxes[j - 1]["box"][3]
                i = j
                continue
            pending_sc_sender = ""

            if not in_chat:
                i += 1
                continue

            # The amount may already have scrolled past the top while the wrapped body remains.
            if b["box"][1] <= chat_roi[1] + 0.04 and not _is_chat_header_line(txt, known_senders):
                parts, next_i = _collect_wrapped_body(boxes, i, chat_roi, known_senders,
                                                      chat_style=chat_style, wrap_edge=wrap_edge)
                if len(parts) > 1:
                    observations.append({"t_s": t, "text": _join_wrapped_lines([part["text"] for part in parts]),
                                         "score": _weighted_score(parts), "scroll_tail": True})
                    prev_bottom = parts[-1]["box"][3]
                    i = next_i
                    continue

            ht = HEADER_TIME_RE.match(" ".join(txt.split()))
            if ht:
                sender = (ht.group(1) or ht.group(2) or "").strip(" :：+·")
                known_senders.add(ocr_frames.normalized(sender))
                if (
                    i + 1 < len(boxes)
                    and 0 <= boxes[i + 1]["box"][1] - b["box"][3] <= 0.055
                    and not HEADER_TIME_RE.match(boxes[i + 1]["text"].strip())
                    and not SC_HEADER_RE.fullmatch(boxes[i + 1]["text"].strip())
                ):
                    i, prev_bottom = _take_stacked_body(i + 1, sender)
                    continue
                prev_bottom = b["box"][3]
                i += 1
                continue

            # A single layout label covers the entire clip. Some headers lack a clock.
            if (chat_style in {"stacked_bubble", "header_time_body"} and i + 1 < len(boxes)
                    and chat_roi and _inside(b["box"], chat_roi) and _inside(boxes[i + 1]["box"], chat_roi)
                    and not HEADER_TIME_RE.match(boxes[i + 1]["text"].strip())
                    and not SC_HEADER_RE.search(boxes[i + 1]["text"])):
                norm_txt = ocr_frames.normalized(txt)
                if PLUS_HANDLE_RE.match(txt) or norm_txt in known_senders:
                    sender = txt.strip("+·•✦★☆ ")
                    known_senders.add(ocr_frames.normalized(sender))
                    if -0.012 <= boxes[i + 1]["box"][1] - b["box"][3] <= 0.045 and not PLUS_HANDLE_RE.match(boxes[i + 1]["text"].strip()):
                        i, prev_bottom = _take_stacked_body(i + 1, sender)
                        continue
                    prev_bottom = b["box"][3]
                    i += 1
                    continue
                if (chat_style == "stacked_bubble" and _reaches_wrap_edge(b, wrap_edge)
                        and boxes[i + 1]["box"][1] - b["box"][3] <= 0.1 * (b["box"][3] - b["box"][1])):
                    # A line that ran into the wrap edge and continues at line leading is message text whose
                    # nickname row was not read in this frame.  Keep it unlabelled rather than invent a sender.
                    i, prev_bottom = _take_stacked_body(i, "")
                    continue
                if _looks_like_stacked_header(b, boxes[i + 1], gap_above):
                    sender = txt.strip("+·•✦★☆ ")
                    known_senders.add(ocr_frames.normalized(sender))
                    i, prev_bottom = _take_stacked_body(i + 1, sender)
                    continue

            if not SC_HEADER_RE.fullmatch(txt):
                sender, body = _parse_inline_chat_line(txt)
                if body and ocr_frames.normalized(body) not in known_senders:
                    if sender:
                        known_senders.add(ocr_frames.normalized(sender))
                    observations.append({"t_s": t, "sender": sender, "text": body, "score": b["score"]})
            prev_bottom = b["box"][3]
            i += 1

    cleaned = [r for r in observations if ocr_frames.normalized(r["text"]) not in known_senders or len(r["text"]) > 16]
    return deduplicate_observations(cleaned)


def _sample_times(duration_s: float, count: int) -> list[float]:
    if duration_s <= 1.0:
        return [round(max(0.0, duration_s / 2.0), 2)]
    span = max(0.2, duration_s - 0.8)
    return [round(0.4 + span * k / max(1, count - 1), 2) for k in range(count)]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cut")
    ap.add_argument("frame_dir")
    ap.add_argument("out_layout")
    ap.add_argument("out_lines")
    ap.add_argument("duration_s", nargs="?", type=float, default=None)
    ap.add_argument("--duration-s", dest="duration_s_flag", type=float, default=None)
    ap.add_argument("--layout-only", action="store_true")
    ap.add_argument("--known-chat", default="")
    ap.add_argument("--known-layout", default="")
    args = ap.parse_args(argv[1:])

    cut, frame_dir = args.cut, Path(args.frame_dir)
    out_layout, out_lines = Path(args.out_layout), Path(args.out_lines)
    dur_raw = args.duration_s_flag if args.duration_s_flag is not None else args.duration_s
    if dur_raw is None:
        ap.error("duration_s (positional or --duration-s) is required")
    out_layout.parent.mkdir(parents=True, exist_ok=True)
    out_lines.parent.mkdir(parents=True, exist_ok=True)

    known_zones = json.loads(Path(args.known_layout).read_text(encoding="utf-8"))["zones"] if args.known_layout else None

    ocr_ok = ocr_frames.ocr_available()
    base, key, vision_ok = _vision_configured() if known_zones is None else ("", "", False)
    if not ocr_ok and not vision_ok and known_zones is None:
        out_layout.write_text(json.dumps({"available": False, "zones": {}, "calls": []}, ensure_ascii=False, indent=1), encoding="utf-8")
        out_lines.write_text("[]\n", encoding="utf-8")
        return 0

    known_chat: list[dict] = []
    if args.known_chat and Path(args.known_chat).is_file():
        try:
            known_chat = json.loads(Path(args.known_chat).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known_chat = []

    frame_dir.mkdir(parents=True, exist_ok=True)
    extracted: dict[float, str] = {}
    pick_frame.CALLS.clear()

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

    if known_zones is not None:
        zones = known_zones
        survey_reqs: list[dict] = []
    else:
        grid_reqs = ensure_frames(_sample_times(dur_raw, 4), "g")
        vision_zones = None
        if vision_ok:
            try:
                sheet_b64 = build_contact_sheet([r["path"] for r in grid_reqs], frame_dir / "layout_sheet_2x2.jpg")
                raw_ans = pick_frame.ask(base, key, sheet_b64, LAYOUT_SURVEY_PROMPT, max_tokens=700, kind="layout_survey", t=grid_reqs[0]["t"])
                vision_zones = parse_vision_layout(raw_ans)
            except Exception:
                vision_zones = None

        survey_n = 4 if vision_zones is not None else min(10, max(4, round(dur_raw / 15.0)))
        survey_reqs = grid_reqs if survey_n == 4 else ensure_frames(_sample_times(dur_raw, survey_n), "s")
        survey_doc = ocr_frames.read_batch("tiny", survey_reqs) if ocr_ok else {"frames": []}
        zones = survey_zones((survey_doc or {"frames": []})["frames"], known_chat=known_chat, vision_zones=vision_zones)

    lines: list[dict] = []
    step_s = max(1.5, round(dur_raw / 160.0, 2))
    active_rois = [r for r in (zones.get("chat_roi"), zones.get("sc_roi")) if r is not None]
    dense_doc = None
    if not args.layout_only and ocr_ok and active_rois:
        roi = _union_roi(active_rois)
        dense_times, t = [], 0.2
        while t < max(0.3, dur_raw - 0.1):
            dense_times.append(round(t, 2))
            t += step_s
        dense_doc = ocr_frames.read_batch("small", ensure_frames(dense_times, "d"), roi=roi)
        if dense_doc is not None:
            lines = extract_lines_from_frames(dense_doc["frames"], zones)

    layout_payload = {
        "available": True,
        "layout_only": bool(args.layout_only),
        "dense_available": dense_doc is not None,
        "survey_frames": len(survey_reqs),
        "sample_step_s": (step_s if active_rois and not args.layout_only else None),
        "extracted_lines": len(lines),
        "zones": zones,
        "calls": list(pick_frame.CALLS),
    }
    out_layout.write_text(json.dumps(layout_payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    out_lines.write_text(json.dumps(lines, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
