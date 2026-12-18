"""B-style viewer quotes in the same 1920×1080 ASS as the final spoken subtitles."""

from __future__ import annotations

import math
from pathlib import Path
import re

from .subtitle_visual_ass import PLAY_RES_X, PLAY_RES_Y, _format_ass_time_ms, _measure_line_px

_STYLE = (
    "Style: ReplyPopup,Resource Han Rounded CN Heavy,75,&H00FFFFFF,&H000000FF,&H00AF7F9E,"
    "&H60000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n"
)
# Label, background, border, star, heading in ASS BGR.
_THEMES = {
    "sc": ("醒目留言", "42223A", "F8DAF6", "8CDEFF", "B4E8FF"),
    "danmaku": ("弹幕", "462A20", "FAE6D8", "FFD89C", "FFE8C8"),
}
_STAR = "m 20 0 b 24 14 29 18 39 21 b 27 24 24 27 20 42 b 15 27 12 24 0 21 b 12 18 15 14 20 0"
# Font size, first line y, line height, bottom padding. Try prototype size first.
_TIERS = (
    (85, 98, 100, 44),
    (74, 96, 86, 38),
    (64, 94, 74, 34),
    (54, 92, 61, 28),
    (44, 90, 49, 22),
    (40, 84, 45, 20),
    (34, 72, 38, 16),
    (29, 62, 32, 12),
)
_PAD, _COMPACT_PAD, _TAIL, _SLIDE = 44, 30, 30, 18
_MAX_LINES, _BOX_V_MARGIN, _MIN_HEADER_GAP = 6, 40, 10


def _star_path(scale: float = 1.0) -> str:
    """Scale the ASS \\p1 star path in integer coordinates for deterministic vector bounds."""
    if scale == 1.0:
        return _STAR
    return re.sub(r"\d+", lambda m: str(round(int(m.group(0)) * scale)), _STAR)


def _header_spec(size: int, width: int, label: str, font: Path | None):
    """Proportional header (head_fs, star_x, star_y, star_h, star_draw, head_x, head_y, header_w) for `size`."""
    if size >= 44:
        if width >= 103 + _measure_line_px(label, 50, font) + _PAD:
            head_fs, star_x, star_y, head_x, head_y, rpad = 50, 46, 38, 103, 30, _PAD
        else:
            head_fs, star_x, star_y, head_x, head_y, rpad = 40, 34, 32, 88, 26, 32
        scale = 1.0
    elif size >= 40:
        if width >= 88 + _measure_line_px(label, 42, font) + _PAD:
            head_fs, star_x, star_y, head_x, head_y, rpad = 42, 44, 30, 88, 24, _PAD
        else:
            head_fs, star_x, star_y, head_x, head_y, rpad = 40, 34, 28, 78, 24, 32
        scale = 32 / 42
    elif size >= 34:
        head_fs, star_x, star_y, head_x, head_y, rpad, scale = 34, 30, 22, 64, 18, _COMPACT_PAD, 24 / 42
    else:
        head_fs, star_x, star_y, head_x, head_y, rpad, scale = 30, 30, 19, 60, 16, _COMPACT_PAD, 22 / 42
    star_draw = _star_path(scale)
    star_h = max(map(int, re.findall(r"\d+", star_draw)[1::2]))
    return head_fs, star_x, star_y, star_h, star_draw, head_x, head_y, head_x + _measure_line_px(label, head_fs, font) + rpad


def _wrap(text, size, width, font):
    """Prefer phrase boundaries. Do not split a Latin name or start a line on punctuation."""
    lines = []
    while text:
        if _measure_line_px(text, size, font) <= width:
            return [*lines, text]
        cuts = []
        for i in range(1, len(text)):
            if _measure_line_px(text[:i], size, font) > width:
                break
            if text[i] in "，。！？、；：,.!?;:…~〜）)]】』」”’》〉" or text[i - 1] in "（([【『「“‘《〈":
                continue
            if re.fullmatch("[a-zA-Z0-9]{2}", text[i - 1 : i + 1]):
                continue
            cuts.append(i)
        if not cuts or len(lines) >= _MAX_LINES - 1:
            return []
        stop = next((i for i in reversed(cuts) if text[i - 1] in "。！？…；;!?，、,:： "), cuts[-1])
        lines.append(text[:stop])
        text = text[stop:]
    return lines


def _bubble(w, h, left):
    """Rounded outline with the tail pointing into the scene."""
    x = 0 if left else _TAIL
    r, c, y = 39, 17, round(h * 0.47)
    end = x + w
    right_edge = f"{end} {y} {end + _TAIL} {y + 25} {end} {y + 40} " if left else ""
    left_edge = "" if left else f"{x} {y + 40} 0 {y + 25} {x} {y} "
    return (
        f"m {x + r} 0 l {end - r} 0 b {end - c} 0 {end} {c} {end} {r} "
        f"l {right_edge}{end} {h - r} b {end} {h - c} {end - c} {h} {end - r} {h} "
        f"l {x + r} {h} b {x + c} {h} {x} {h - c} {x} {h - r} "
        f"l {left_edge}{x} {r} b {x} {c} {x + c} 0 {x + r} 0"
    )


def _events(card, font, ceiling):
    text, box = card["text"], card["box"]
    if not text.strip() or not text.isprintable() or any(c in text for c in r"{}\@＠"):
        return []
    label, fill, border, star, heading = _THEMES[card["type"]]
    left = card["side"] == "left"
    # Leave enough space inside the surveyed rectangle for the entire motion, shadow and tail.
    x0, y0, x1, y1 = [round(v * n) for v, n in zip(box, [PLAY_RES_X, PLAY_RES_Y] * 2, strict=True)]
    y1 = min(y1, ceiling)
    width = x1 - x0 - _TAIL - _SLIDE - 34
    if width < 280:
        return []
    fitting = []
    box_h = y1 - y0
    for size, top, step, pad in _TIERS:
        eff_pad = _COMPACT_PAD if size < 38 else _PAD
        v_margin = 14 if (size < 38 and box_h < 300) else _BOX_V_MARGIN
        hspec = _header_spec(size, width, label, font)
        head_fs, star_x, star_y, star_h, star_draw, head_x, head_y, tier_header_w = hspec
        if tier_header_w > width or top < max(head_y + head_fs, star_y + star_h) + _MIN_HEADER_GAP:
            continue
        lines = _wrap(text, size, width - 2 * eff_pad, font)
        h = top + (len(lines) - 1) * step + size + pad
        if lines and h + v_margin <= box_h:
            fitting.append((size, top, step, pad, eff_pad, lines, h, hspec))
    if not fitting:
        return []
    size, top, step, pad, eff_pad, lines, h, hspec = next(
        (t for t in fitting if len(t[5]) == 1 or sum(ch.isalnum() for ch in t[5][-1]) > 1),
        fitting[0],
    )
    head_fs, star_x, star_y, star_h, star_draw, head_x, head_y, tier_header_w = hspec
    assert top >= max(head_y + head_fs, star_y + star_h) + _MIN_HEADER_GAP
    min_w = 330 if eff_pad == _PAD else 200
    w = math.ceil(max(min(min_w, width), tier_header_w, max(_measure_line_px(s, size, font) for s in lines) + 2 * eff_pad))
    x = x0 + 17 + _SLIDE if left else x1 - 17 - _SLIDE - w
    y = (y0 + y1 - h - 10) // 2
    shape_x = x if left else x - _TAIL
    path = _bubble(w, h, left)
    start, end = (_format_ass_time_ms(card[k]) for k in ("start_ms", "end_ms"))
    events = []

    def add(layer, px, py, tags, body):
        orig = px - _SLIDE if left else px + _SLIDE
        motion = rf"\move({orig},{py},{px},{py},0,160)\fad(140,190)"
        events.append(f"Dialogue: {layer},{start},{end},ReplyPopup,,0,0,0,,{{{motion}{tags}}}{body}")

    add(0, shape_x, y + 10, r"\p1\1c&H34182B&\1a&H86&\blur13.5", path)
    add(1, shape_x, y, rf"\p1\1c&H{fill}&\bord4.5\3c&H{border}&", path)
    add(2, x + star_x, y + star_y, rf"\p1\1c&H{star}&", star_draw)
    add(3, x + head_x, y + head_y, rf"\fs{head_fs}\1c&H{heading}&", label)
    emphasis = card.get("emphasis")
    for i, line in enumerate(lines):
        if emphasis and emphasis in line:
            line = line.replace(emphasis, r"{\1c&H99E2FF&}" + emphasis + r"{\1c&HFFFFFF&}", 1)
        add(3, x + eff_pad, y + top + i * step, rf"\fs{size}", line)
    return events


def append_popups(ass_text: str, cards: list[dict], font_path: Path | None = None) -> str:
    """Append the lane's non-overlapping, verified quotes, retaining every existing event."""
    before, marker, after = ass_text.partition("[Events]")
    if not marker or "Style: ReplyPopup," in before:
        return ass_text
    # Reserve two full double-line tracks for rapid guest/host switches.
    limit = round(PLAY_RES_Y * (0.54 if "Style: SubBody," in before else 0.61))
    events = [event for card in cards for event in _events(card, font_path, limit)]
    if not events:
        return ass_text
    return before + _STYLE + marker + after.rstrip("\n") + "\n" + "\n".join(events) + "\n"
