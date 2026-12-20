"""Render pure-ASS 1v2 multi-speaker pill badges + push-up secondary track beside final.ass."""

from __future__ import annotations

import colorsys
from dataclasses import dataclass
from functools import lru_cache
import importlib
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

PLAY_RES_X = 1920
PLAY_RES_Y = 1080
MARGIN_X = 36
BOTTOM_ANCHOR_Y = 1040
TRACK_GAP_Y = 18
RAPID_SWITCH_GAP_MS = 500
PUSH_UP_HOLD_MS = 750
PUSH_UP_FADE_MS = 250
PILL_SIZE_RATIO = 0.56
# ResourceHanRoundedCN-Heavy has unitsPerEm=1000 and hhea ascender-descender=1448,
# which sets FreeType/libass's pixel-to-em ratio for bounding boxes.
ASS_EM_RATIO = 1000.0 / 1448.0
_KAPPA = 0.55228475
_SUB_LINE_HEIGHT_RATIO = 1.15
_MIN_PILL_CONTRAST = 3.5

_STYLE_PREFIX = "Style:"
_DIALOGUE_PREFIX = "Dialogue:"
_DEFAULT_FALLBACK_FILL_BGR = "&H00695547"  # #475569 slate fallback for low-chroma outlines


@dataclass(frozen=True)
class AssStyleSpec:
    name: str
    fontname: str
    fontsize: float
    outline_colour: str
    outline_width: float
    shadow: float


@dataclass(frozen=True)
class ParsedDialogue:
    layer: int
    start_ms: int
    end_ms: int
    style: str
    text: str


@dataclass(frozen=True)
class PillPalette:
    fill_bgr: str
    border_bgr: str
    text_bgr: str
    sub_outline_bgr: str


def short_pill_name(full_name: str) -> str:
    """Shorten '礼墨Sumi' / '安晚awa' / '南町Nightin' -> CJK prefix for compact pill badges."""
    cleaned = full_name.strip()
    if not cleaned:
        return cleaned
    stripped = re.sub(r"[A-Za-z0-9_.\-\s]+$", "", cleaned).strip()
    return stripped if stripped else cleaned


def _parse_ass_time_ms(raw: str) -> int | None:
    match = re.fullmatch(r"(\d+):(\d{2}):(\d{2})[.:](\d{1,3})", raw.strip())
    if not match:
        return None
    h, m, s, frac = match.groups()
    ms_val = int(frac) * (10 if len(frac) == 2 else (100 if len(frac) == 1 else 1))
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + ms_val


def _format_ass_time_ms(ms: int) -> str:
    cs = max(0, (int(ms) + 5) // 10)
    centis = cs % 100
    secs_total = cs // 100
    secs = secs_total % 60
    mins_total = secs_total // 60
    mins = mins_total % 60
    hours = mins_total // 60
    return f"{hours}:{mins:02d}:{secs:02d}.{centis:02d}"


def _bgr_to_rgb(ass_colour: str) -> tuple[int, int, int]:
    hex6 = ass_colour.strip().upper().removeprefix("&H").removeprefix("0X")[-6:].zfill(6)
    return int(hex6[4:6], 16), int(hex6[2:4], 16), int(hex6[0:2], 16)


def _rgb_to_bgr(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(round(c)))) for c in rgb)
    return f"&H00{b:02X}{g:02X}{r:02X}"


def _rel_luminance(rgb: tuple[int, int, int]) -> float:
    def lin(c: int) -> float:
        v = c / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast_ratio(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    l1, l2 = _rel_luminance(c1), _rel_luminance(c2)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def pill_palette_from_outline(outline_bgr: str) -> PillPalette:
    """Derive pill background, bright border, readable pill text, and preserved subtitle outline."""
    r, g, b = _bgr_to_rgb(outline_bgr)
    h, lum, sat = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    if sat < 0.22:
        fill_rgb = _bgr_to_rgb(_DEFAULT_FALLBACK_FILL_BGR)
    else:
        adj_sat = max(sat, 0.58)
        adj_lum = max(0.38, min(0.54, lum))
        fr, fg, fb = colorsys.hls_to_rgb(h, adj_lum, adj_sat)
        fill_rgb = (int(round(fr * 255)), int(round(fg * 255)), int(round(fb * 255)))
    border_rgb = (
        int(round(fill_rgb[0] * 0.40 + 255 * 0.60)),
        int(round(fill_rgb[1] * 0.40 + 255 * 0.60)),
        int(round(fill_rgb[2] * 0.40 + 255 * 0.60)),
    )
    white_contrast = _contrast_ratio(fill_rgb, (255, 255, 255))
    text_rgb = (28, 19, 5) if white_contrast < _MIN_PILL_CONTRAST else (255, 255, 255)
    return PillPalette(
        fill_bgr=_rgb_to_bgr(fill_rgb),
        border_bgr=_rgb_to_bgr(border_rgb),
        text_bgr=_rgb_to_bgr(text_rgb),
        sub_outline_bgr=outline_bgr.strip(),
    )


@lru_cache(maxsize=16)
def _load_pil_font(font_path: str, pil_px: int) -> Any | None:
    path = Path(font_path)
    if not path.is_file():
        return None
    try:
        mod = importlib.import_module("PIL.ImageFont")
    except ImportError:
        return None
    return mod.truetype(str(path), pil_px)


def _measure_line_px(text: str, ass_fontsize: float, font_path: Path | None) -> float:
    clean = text.replace(r"\h", " ")
    if not clean:
        return 0.0
    pil_px = max(8, int(round(ass_fontsize * ASS_EM_RATIO)))
    if font_path is not None:
        font = _load_pil_font(str(font_path), pil_px)
        if font is not None and hasattr(font, "getlength"):
            return float(font.getlength(clean))
    width = 0.0
    for ch in clean:
        if ord(ch) < 0x80:
            width += pil_px * (0.28 if ch.isspace() else 0.56)
        else:
            width += pil_px
    return width


def _rounded_rect_drawing(x0: float, y0: float, w: float, h: float, radius: float) -> str:
    """Return ASS \\p4 (1/8px scaled) cubic-bezier rounded rectangle drawing commands."""
    scale = 8.0
    r = min(radius, w * 0.5, h * 0.5)
    k = r * _KAPPA

    def p(x: float, y: float) -> str:
        return f"{int(round(x * scale))} {int(round(y * scale))}"

    x1 = x0 + w
    y1 = y0 + h
    parts = [
        f"m {p(x0 + r, y0)}",
        f"l {p(x1 - r, y0)}",
        f"b {p(x1 - r + k, y0)} {p(x1, y0 + r - k)} {p(x1, y0 + r)}",
        f"l {p(x1, y1 - r)}",
        f"b {p(x1, y1 - r + k)} {p(x1 - r + k, y1)} {p(x1 - r, y1)}",
        f"l {p(x0 + r, y1)}",
        f"b {p(x0 + r - k, y1)} {p(x0, y1 - r + k)} {p(x0, y1 - r)}",
        f"l {p(x0, y0 + r)}",
        f"b {p(x0, y0 + r - k)} {p(x0 + r - k, y0)} {p(x0 + r, y0)}",
    ]
    return " ".join(parts)


def parse_ass_styles_and_dialogues(ass_text: str) -> tuple[dict[str, AssStyleSpec], list[ParsedDialogue]]:
    styles: dict[str, AssStyleSpec] = {}
    dialogues: list[ParsedDialogue] = []
    for line in ass_text.replace("\r\n", "\n").splitlines():
        if line.startswith(_STYLE_PREFIX):
            raw = line[len(_STYLE_PREFIX):].strip()
            fields = [part.strip() for part in raw.split(",")]
            if len(fields) >= 18:
                try:
                    styles[fields[0]] = AssStyleSpec(
                        name=fields[0],
                        fontname=fields[1],
                        fontsize=float(fields[2]),
                        outline_colour=fields[5],
                        outline_width=float(fields[16]),
                        shadow=float(fields[17]),
                    )
                except ValueError:
                    continue
        elif line.startswith(_DIALOGUE_PREFIX):
            fields = line[len(_DIALOGUE_PREFIX):].strip().split(",", 9)
            if len(fields) != 10:
                continue
            start_ms = _parse_ass_time_ms(fields[1])
            end_ms = _parse_ass_time_ms(fields[2])
            if start_ms is None or end_ms is None or end_ms <= start_ms:
                continue
            text = fields[9].strip()
            if text:
                dialogues.append(
                    ParsedDialogue(
                        layer=int(fields[0]) if fields[0].strip().lstrip("-").isdigit() else 0,
                        start_ms=start_ms,
                        end_ms=end_ms,
                        style=fields[3].strip(),
                        text=text,
                    )
                )
    dialogues.sort(key=lambda d: (d.start_ms, d.end_ms))
    return styles, dialogues


def is_multi_speaker_ass(dialogues: Sequence[ParsedDialogue]) -> bool:
    """True only when >= 2 attributed speaker styles appear or any line belongs to a guest style.

    `Default` is emitted for unattributed lines (e.g. background media/lyrics stripped of `[嘉宾]`),
    so `LDS` + `Default` in a solo stream must never trigger multi-speaker host pill badges.
    """
    if not dialogues:
        return False
    attributed = {d.style for d in dialogues if d.style != "Default"}
    if len(attributed) >= 2:
        return True
    return any(s == "GUEST" or s.startswith("GUEST-") for s in attributed)


def _default_speaker_name(style_name: str, host_name: str) -> str:
    if style_name == "Default":
        return ""
    if style_name == "LDS":
        return short_pill_name(host_name) or "主播"
    if style_name == "GUEST":
        return "嘉宾"
    if style_name.startswith("GUEST-"):
        return style_name[len("GUEST-"):] or "嘉宾"
    return style_name


def _emit_unit_events(
    out: list[str],
    *,
    start_ms: int,
    end_ms: int,
    bottom_y: float,
    pill_label: str,
    palette: PillPalette,
    raw_text: str,
    sub_fs: float,
    pill_fs: int,
    outline_w: float,
    shadow_w: float,
    font_path: Path | None,
    is_secondary: bool,
) -> float:
    """Emit 4 ASS layers for `[pill] text` anchored cleanly at bottom_y; returns unit top_y."""
    lines = [seg.strip() for seg in re.split(r"\\N|\\n|\n", raw_text) if seg.strip()] or [raw_text]
    em_sub = sub_fs * ASS_EM_RATIO
    text_w = max(_measure_line_px(ln, sub_fs, font_path) for ln in lines)
    text_block_h = em_sub + max(0, len(lines) - 1) * (em_sub * _SUB_LINE_HEIGHT_RATIO)

    has_pill = bool(pill_label)
    pill_text_w = _measure_line_px(pill_label, float(pill_fs), font_path) if has_pill else 0.0
    pad_x = max(14.0, round(sub_fs * 0.24)) if has_pill else 0.0
    pill_w = round(pill_text_w + pad_x * 2) if has_pill else 0
    pill_h = max(36.0, round(sub_fs * 0.70)) if has_pill else 0.0
    gap = max(12.0, round(sub_fs * 0.22)) if has_pill else 0.0

    max_content_w = PLAY_RES_X - MARGIN_X * 2
    avail_text_w = max_content_w - pill_w - gap - outline_w * 2
    fscx = 100.0
    effective_text_w = text_w
    if text_w > avail_text_w > 0:
        fscx = max(78.0, 100.0 * avail_text_w / text_w)
        effective_text_w = text_w * (fscx / 100.0)

    total_w = pill_w + gap + effective_text_w
    x0 = max(float(MARGIN_X), round((PLAY_RES_X - total_w) / 2.0))
    box_h = max(pill_h, text_block_h)
    top_y = bottom_y - box_h
    center_y = top_y + box_h / 2.0

    pill_x0 = x0
    pill_y0 = round(center_y - pill_h / 2.0)
    pill_cx = pill_x0 + pill_w / 2.0
    pill_cy = pill_y0 + pill_h / 2.0
    pill_text_cy = pill_cy
    text_x0 = pill_x0 + pill_w + gap

    t_start = _format_ass_time_ms(start_ms)
    t_end = _format_ass_time_ms(end_ms)
    radius = pill_h / 2.0
    shadow_draw = _rounded_rect_drawing(pill_x0 + 3.0, pill_y0 + 4.0, pill_w, pill_h, radius)
    pill_draw = _rounded_rect_drawing(pill_x0, pill_y0, pill_w, pill_h, radius)

    dur_ms = max(0, end_ms - start_ms)
    fad_ms = min(PUSH_UP_FADE_MS, dur_ms // 2) if is_secondary and dur_ms > 0 else 0
    fad_tag = f"\\fad(0,{fad_ms})" if fad_ms > 0 else ""

    if is_secondary:
        sh_alpha = "\\1a&HB4&"
        pill_alpha = "\\1a&H59&\\3a&H59&"
        ptxt_alpha = "\\1a&H59&"
        body_alpha = "\\1a&H59&\\3a&H59&\\4a&H80&"
    else:
        sh_alpha = "\\1a&H46&"
        pill_alpha = ""
        ptxt_alpha = ""
        body_alpha = ""

    scale_tag = f"\\fscx{fscx:.1f}" if fscx < 99.9 else ""
    if has_pill:
        out.append(
            f"Dialogue: 1,{t_start},{t_end},PillShape,,0,0,0,,"
            f"{{\\an7\\pos(0,0)\\bord0\\shad0\\blur3.5\\1c&H000000&{sh_alpha}{fad_tag}\\p4}}{shadow_draw}{{\\p0}}"
        )
        out.append(
            f"Dialogue: 2,{t_start},{t_end},PillShape,,0,0,0,,"
            f"{{\\an7\\pos(0,0)\\bord2.5\\shad0\\1c{palette.fill_bgr}\\3c{palette.border_bgr}{pill_alpha}{fad_tag}\\p4}}"
            f"{pill_draw}{{\\p0}}"
        )
        out.append(
            f"Dialogue: 3,{t_start},{t_end},PillText,,0,0,0,,"
            f"{{\\an5\\pos({pill_cx:.1f},{pill_text_cy:.1f})\\fs{pill_fs}\\bord0\\shad0"
            f"\\1c{palette.text_bgr}{ptxt_alpha}{fad_tag}}}{pill_label}"
        )
    out.append(
        f"Dialogue: 4,{t_start},{t_end},SubBody,,0,0,0,,"
        f"{{\\an4\\pos({text_x0:.1f},{center_y:.1f})\\fs{sub_fs:g}\\bord{outline_w:g}\\shad{shadow_w:g}"
        f"\\1c&H00FFFFFF&\\3c{palette.sub_outline_bgr}\\4c&H70000000&{scale_tag}{body_alpha}{fad_tag}}}{raw_text}"
    )
    return top_y


def build_visual_ass(
    ass_text: str,
    *,
    speaker_names: Mapping[str, str] | None = None,
    host_name: str = "主播",
    font_path: Path | None = None,
    pill_badges: bool = True,
) -> str | None:
    """Return 1v2 pill+push-up ASS text for live multi-speaker scripts, or None for solo/media-only clips."""
    if not pill_badges:
        return None
    styles, dialogues = parse_ass_styles_and_dialogues(ass_text)
    if not is_multi_speaker_ass(dialogues):
        return None

    ref_style = (
        styles.get("LDS")
        or styles.get("Default")
        or next(iter(styles.values()), AssStyleSpec("Default", "Resource Han Rounded CN Heavy", 84.0, "&H00BA520F", 6.0, 2.0))
    )
    sub_fs = ref_style.fontsize
    pill_fs = max(20, int(round(sub_fs * PILL_SIZE_RATIO)))

    palettes = {name: pill_palette_from_outline(spec.outline_colour) for name, spec in styles.items()}
    names_map = dict(speaker_names or {})

    # Precompute rapid cross-speaker transitions for push-up secondary track
    rapid_prev: dict[int, int] = {}
    for i in range(1, len(dialogues)):
        prev, cur = dialogues[i - 1], dialogues[i]
        if prev.style != cur.style and (cur.start_ms - prev.end_ms) <= RAPID_SWITCH_GAP_MS:
            rapid_prev[i] = i - 1

    # Primary start times and secondary end times:
    # - Overlapping true banter trims prev's primary track at cur.start_ms so they never double-draw on bottom.
    # - Each secondary push-up is capped before the next secondary push-up begins so upper slot never overlaps.
    primary_end = [d.end_ms for d in dialogues]
    for cur_i, prev_i in rapid_prev.items():
        if dialogues[prev_i].end_ms > dialogues[cur_i].start_ms:
            primary_end[prev_i] = dialogues[cur_i].start_ms

    events: list[str] = []
    cur_top_ys: dict[int, float] = {}

    # Pass 1: emit fixed bottom primary track and record each cue's top_y
    for i, cur in enumerate(dialogues):
        p_end = primary_end[i]
        if p_end - cur.start_ms < 40:
            # Still compute top_y so a push-up referencing cue i knows its height if ever needed
            pass
        spec = styles.get(cur.style, ref_style)
        label = short_pill_name(names_map.get(cur.style) or _default_speaker_name(cur.style, host_name))
        palette = palettes.get(cur.style) or pill_palette_from_outline(spec.outline_colour)
        if p_end - cur.start_ms >= 40:
            top_y = _emit_unit_events(
                events,
                start_ms=cur.start_ms,
                end_ms=p_end,
                bottom_y=float(BOTTOM_ANCHOR_Y),
                pill_label=label,
                palette=palette,
                raw_text=cur.text,
                sub_fs=spec.fontsize,
                pill_fs=pill_fs,
                outline_w=spec.outline_width,
                shadow_w=spec.shadow,
                font_path=font_path,
                is_secondary=False,
            )
            cur_top_ys[i] = top_y

    # Pass 2: emit uniform-font push-up secondary tracks with zero slot overlap
    sec_entries: list[tuple[int, int, int, int]] = []  # (push_start, push_end, prev_i, cur_i)
    for cur_i in sorted(rapid_prev):
        prev_i = rapid_prev[cur_i]
        cur = dialogues[cur_i]
        prev = dialogues[prev_i]
        p_start = cur.start_ms
        p_end = min(cur.end_ms, max(prev.end_ms, cur.start_ms + PUSH_UP_HOLD_MS))
        if p_end - p_start >= 120 and cur_i in cur_top_ys:
            sec_entries.append((p_start, p_end, prev_i, cur_i))

    for idx, (p_start, p_end, prev_i, cur_i) in enumerate(sec_entries):
        if idx + 1 < len(sec_entries):
            p_end = min(p_end, sec_entries[idx + 1][0])
        if p_end - p_start < 80:
            continue
        prev = dialogues[prev_i]
        spec = styles.get(prev.style, ref_style)
        label = short_pill_name(names_map.get(prev.style) or _default_speaker_name(prev.style, host_name))
        palette = palettes.get(prev.style) or pill_palette_from_outline(spec.outline_colour)
        _emit_unit_events(
            events,
            start_ms=p_start,
            end_ms=p_end,
            bottom_y=cur_top_ys[cur_i] - TRACK_GAP_Y,
            pill_label=label,
            palette=palette,
            raw_text=prev.text,
            sub_fs=spec.fontsize,
            pill_fs=pill_fs,
            outline_w=spec.outline_width,
            shadow_w=spec.shadow,
            font_path=font_path,
            is_secondary=True,
        )

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {PLAY_RES_X}",
        f"PlayResY: {PLAY_RES_Y}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: PillShape,{ref_style.fontname},{int(round(sub_fs))},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        f"Style: PillText,{ref_style.fontname},{pill_fs},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1",
        f"Style: SubBody,{ref_style.fontname},{int(round(sub_fs))},&H00FFFFFF,&H000000FF,{ref_style.outline_colour},&H70000000,0,0,0,0,100,100,0,0,1,{ref_style.outline_width:g},{ref_style.shadow:g},4,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    return "\n".join([*header, *events, ""])


def visual_ass_path(ass_path: Path) -> Path:
    return ass_path.with_suffix(".burn.ass")


def write_visual_ass_beside(
    ass_path: Path,
    *,
    speaker_names: Mapping[str, str] | None = None,
    host_name: str = "主播",
    font_path: Path | None = None,
    pill_badges: bool = True,
) -> Path | None:
    """Write `<ass_path>.burn.ass` for live multi-speaker clips, or remove stale copy for solo/media-only clips."""
    out_path = visual_ass_path(ass_path)
    visual_text = build_visual_ass(
        ass_path.read_text(encoding="utf-8"),
        speaker_names=speaker_names,
        host_name=host_name,
        font_path=font_path,
        pill_badges=pill_badges,
    )
    if visual_text is None:
        out_path.unlink(missing_ok=True)
        return None
    out_path.write_text(visual_text, encoding="utf-8")
    return out_path
