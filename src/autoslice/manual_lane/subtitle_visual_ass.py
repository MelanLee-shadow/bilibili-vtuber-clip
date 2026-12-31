"""Render pure-ASS 1v2 multi-speaker pill badges + 3-state secondary track beside final.ass."""

from __future__ import annotations

import colorsys
from dataclasses import dataclass
from functools import lru_cache
import importlib
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from src.autoslice.base._contracts import ensure

from .colour_metrics import (
    contrast_ratio as _contrast_ratio,
    rgb_to_lab as _rgb_to_lab,
)

PLAY_RES_X = 1920
PLAY_RES_Y = 1080
MARGIN_X = 36
BOTTOM_ANCHOR_Y = 1040
TRACK_GAP_Y = 18
PUSH_UP_SLIDE_MS = 150
PUSH_UP_FADE_MS = 250
SIDE_REMARK_FADE_IN_MS = 100
SIDE_REMARK_FADE_OUT_MS = 150
MIN_PRIMARY_DUR_MS = 40
MIN_SECONDARY_DUR_MS = 80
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
_SIDE_REMARK_EXACT_TAGS = frozenset({"added", "secondary", "side_remark", "sub", "副句"})
_SIDE_REMARK_SUBSTR_TAGS = ("secondary", "side_remark", "副句")
_SIDE_REMARK_SUB_WORD_RX = re.compile(r"(?:^|[^a-z0-9])sub(?:$|[^a-z0-9])")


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
    name: str = ""
    effect: str = ""


@dataclass(frozen=True)
class PillPalette:
    fill_bgr: str
    border_bgr: str
    text_bgr: str
    sub_outline_bgr: str


@dataclass(frozen=True)
class _UnitLayout:
    has_pill: bool
    pill_w: float
    pill_h: float
    gap: float
    fscx: float
    x0: float
    box_h: float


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


@ensure(
    lambda rgb, result: (
        isinstance(result, bool)
        and (not (max(rgb) - min(rgb) == 0 or max(rgb) < 66) or result is True)
        and (not (min(rgb) == 0 and max(rgb) == 255) or result is False)
    ),
    "Pure grey/near-black RGB must be neutral (True) and pure saturated primaries must be chromatic (False).",
)
def is_neutral_pill_outline(rgb: tuple[int, int, int]) -> bool:
    """True when an outline RGB falls in the neutral/near-black gate G_neutral -> slate fallback."""
    rf, gf, bf = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    hi, lo = max(rf, gf, bf), min(rf, gf, bf)
    chroma = hi - lo
    l_star, a_star, b_star = _rgb_to_lab(rgb)
    c_star = math.hypot(a_star, b_star)
    return chroma < 0.13 or hi < 0.26 or l_star < 22.0 or c_star < 16.0


@ensure(
    lambda outline_bgr, result: (
        _contrast_ratio(_bgr_to_rgb(result.fill_bgr), _bgr_to_rgb(result.text_bgr)) >= _MIN_PILL_CONTRAST
        and (
            result.fill_bgr == _DEFAULT_FALLBACK_FILL_BGR
            or (
                max(_bgr_to_rgb(result.fill_bgr)) - min(_bgr_to_rgb(result.fill_bgr))
                <= 2 * (max(_bgr_to_rgb(outline_bgr)) - min(_bgr_to_rgb(outline_bgr))) + 2
            )
        )
    ),
    "Pill text contrast >= 3.5 and pill true chroma never suffers singular >2x explosion.",
)
def pill_palette_from_outline(outline_bgr: str) -> PillPalette:
    """Derive pill background, bright border, readable pill text, and preserved subtitle outline."""
    r, g, b = _bgr_to_rgb(outline_bgr)
    if is_neutral_pill_outline((r, g, b)):
        fill_rgb = _bgr_to_rgb(_DEFAULT_FALLBACK_FILL_BGR)
    else:
        rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
        chroma = max(rf, gf, bf) - min(rf, gf, bf)
        h, lum, sat = colorsys.rgb_to_hls(rf, gf, bf)
        adj_lum = max(0.38, min(0.54, lum))
        c_cap = 1.0 - abs(2.0 * adj_lum - 1.0)
        c_target = min(c_cap * max(sat, 0.54), max(chroma, min(2.0 * chroma, 0.44)))
        adj_sat = 0.0 if c_cap <= 0.0 else min(1.0, c_target / c_cap)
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


def _is_explicit_side_remark(dialogue: ParsedDialogue) -> bool:
    for raw in (dialogue.name, dialogue.effect):
        token = raw.strip().lower()
        if not token:
            continue
        if token in _SIDE_REMARK_EXACT_TAGS:
            return True
        if any(marker in token for marker in _SIDE_REMARK_SUBSTR_TAGS):
            return True
        if _SIDE_REMARK_SUB_WORD_RX.search(token):
            return True
    return False


@ensure(
    lambda result: (
        all(d.end_ms > d.start_ms and bool(d.text) for d in result[1])
        and all(
            result[1][i].start_ms <= result[1][i + 1].start_ms
            for i in range(len(result[1]) - 1)
        )
    ),
    "Parsed dialogues must have positive duration, non-empty text, and non-decreasing start_ms.",
)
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
                        name=fields[4].strip(),
                        effect=fields[8].strip(),
                    )
                )
    dialogues.sort(key=lambda d: (d.start_ms, 1 if _is_explicit_side_remark(d) else 0, d.end_ms))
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


def _default_speaker_name(style_name: str, host_name: str, guest_fallback: str = "嘉宾") -> str:
    if style_name == "Default":
        return ""
    if style_name == "LDS":
        return short_pill_name(host_name) or "主播"
    if style_name == "GUEST":
        return guest_fallback or "嘉宾"
    if style_name.startswith("GUEST-"):
        return style_name[len("GUEST-"):] or guest_fallback or "嘉宾"
    return style_name


def _piece_index_for_dialogue(d: ParsedDialogue, spans: Sequence[Mapping[str, Any]]) -> int:
    if len(spans) <= 1:
        return 0
    best_idx, best_ov = 0, -1
    for idx, sp in enumerate(spans):
        ov = min(d.end_ms, int(sp["end_ms"])) - max(d.start_ms, int(sp["start_ms"]))
        if ov > best_ov:
            best_ov, best_idx = ov, idx
    if best_ov > 0:
        return best_idx
    mid = (d.start_ms + d.end_ms) / 2.0
    return min(range(len(spans)), key=lambda i: abs(mid - (int(spans[i]["start_ms"]) + int(spans[i]["end_ms"])) / 2.0))


def _label_from_cue_spans(d: ParsedDialogue, cue_spans: Sequence[Mapping[str, Any]]) -> tuple[bool, str | None]:
    """Match a rendered ASS Dialogue back to its source SRT cue span by speaker polarity and max time overlap."""
    d_is_guest = d.style == "GUEST" or d.style.startswith("GUEST-")
    same_pol = [sp for sp in cue_spans if bool(sp.get("style_is_guest")) == d_is_guest]
    if not same_pol:
        return False, None
    best_sp: Mapping[str, Any] | None = None
    best_ov = 0
    for sp in same_pol:
        ov = min(d.end_ms, int(sp["end_ms"])) - max(d.start_ms, int(sp["start_ms"]))
        if ov > best_ov:
            best_ov, best_sp = ov, sp
    if best_sp is not None:
        raw = best_sp.get("label")
        return True, None if raw is None else str(raw)
    # Centisecond rounding tolerance (<= 50 ms) when a short split fragment touches a boundary
    best_gap = 51
    for sp in same_pol:
        gap = max(0, max(d.start_ms - int(sp["end_ms"]), int(sp["start_ms"]) - d.end_ms))
        if gap < best_gap:
            best_gap, best_sp = gap, sp
    if best_sp is not None:
        raw = best_sp.get("label")
        return True, None if raw is None else str(raw)
    return False, None


def _measure_unit_layout(
    *,
    pill_label: str,
    raw_text: str,
    sub_fs: float,
    pill_fs: int,
    outline_w: float,
    font_path: Path | None,
) -> _UnitLayout:
    lines = [seg.strip() for seg in re.split(r"\\N|\\n|\n", raw_text) if seg.strip()] or [raw_text]
    em_sub = sub_fs * ASS_EM_RATIO
    text_w = max(_measure_line_px(ln, sub_fs, font_path) for ln in lines)
    text_block_h = em_sub + max(0, len(lines) - 1) * (em_sub * _SUB_LINE_HEIGHT_RATIO)

    has_pill = bool(pill_label)
    pill_text_w = _measure_line_px(pill_label, float(pill_fs), font_path) if has_pill else 0.0
    pad_x = max(14.0, round(sub_fs * 0.24)) if has_pill else 0.0
    pill_w = float(round(pill_text_w + pad_x * 2)) if has_pill else 0.0
    pill_h = max(36.0, float(round(sub_fs * 0.70))) if has_pill else 0.0
    gap = max(12.0, float(round(sub_fs * 0.22))) if has_pill else 0.0

    max_content_w = PLAY_RES_X - MARGIN_X * 2
    avail_text_w = max_content_w - pill_w - gap - outline_w * 2
    fscx = 100.0
    effective_text_w = text_w
    if text_w > avail_text_w > 0:
        fscx = max(78.0, 100.0 * avail_text_w / text_w)
        effective_text_w = text_w * (fscx / 100.0)

    total_w = pill_w + gap + effective_text_w
    x0 = max(float(MARGIN_X), float(round((PLAY_RES_X - total_w) / 2.0)))
    box_h = max(pill_h, text_block_h)
    return _UnitLayout(
        has_pill=has_pill,
        pill_w=pill_w,
        pill_h=pill_h,
        gap=gap,
        fscx=fscx,
        x0=x0,
        box_h=box_h,
    )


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
    layout: _UnitLayout | None = None,
    from_bottom_y: float | None = None,
    slide_ms: int = 0,
    fade_in_ms: int = 0,
    fade_out_ms: int | None = None,
) -> float:
    """Emit 4 ASS layers for `[pill] text` anchored cleanly at bottom_y; returns unit top_y."""
    unit = layout or _measure_unit_layout(
        pill_label=pill_label,
        raw_text=raw_text,
        sub_fs=sub_fs,
        pill_fs=pill_fs,
        outline_w=outline_w,
        font_path=font_path,
    )
    top_y = bottom_y - unit.box_h
    center_y = top_y + unit.box_h / 2.0

    pill_x0 = unit.x0
    pill_cx = pill_x0 + unit.pill_w / 2.0
    text_x0 = pill_x0 + unit.pill_w + unit.gap

    t_start = _format_ass_time_ms(start_ms)
    t_end = _format_ass_time_ms(end_ms)
    dur_ms = max(0, end_ms - start_ms)

    # Local-origin (0, 0) vector drawing guarantees 100% pixel-lock with both \pos and \move in libass.
    local_pill_draw = (
        _rounded_rect_drawing(0.0, 0.0, unit.pill_w, unit.pill_h, unit.pill_h / 2.0)
        if unit.has_pill
        else ""
    )

    is_gliding = is_secondary and from_bottom_y is not None and slide_ms > 0
    if is_gliding:
        assert from_bottom_y is not None
        eff_slide_ms = min(int(slide_ms), max(1, dur_ms))
        delta_y = bottom_y - from_bottom_y
        center_y_from = from_bottom_y - unit.box_h / 2.0
        center_y_to = center_y_from + delta_y
        pill_y0_from = float(round(center_y_from - unit.pill_h / 2.0))
        pill_y0_to = pill_y0_from + delta_y
        pill_cy_from = pill_y0_from + unit.pill_h / 2.0
        pill_cy_to = pill_y0_to + unit.pill_h / 2.0

        sh_place = f"\\move({pill_x0 + 3.0:.1f},{pill_y0_from + 4.0:.1f},{pill_x0 + 3.0:.1f},{pill_y0_to + 4.0:.1f},0,{eff_slide_ms})"
        pill_place = f"\\move({pill_x0:.1f},{pill_y0_from:.1f},{pill_x0:.1f},{pill_y0_to:.1f},0,{eff_slide_ms})"
        ptxt_place = f"\\move({pill_cx:.1f},{pill_cy_from:.1f},{pill_cx:.1f},{pill_cy_to:.1f},0,{eff_slide_ms})"
        body_place = f"\\move({text_x0:.1f},{center_y_from:.1f},{text_x0:.1f},{center_y_to:.1f},0,{eff_slide_ms})"

        sh_alpha = f"\\1a&H46&\\t(0,{eff_slide_ms},\\1a&HB4&)"
        pill_alpha = f"\\1a&H00&\\3a&H00&\\t(0,{eff_slide_ms},\\1a&H59&\\3a&H59&)"
        ptxt_alpha = f"\\1a&H00&\\t(0,{eff_slide_ms},\\1a&H59&)"
        body_alpha = f"\\1a&H00&\\3a&H00&\\4a&H70&\\t(0,{eff_slide_ms},\\1a&H59&\\3a&H59&\\4a&H80&)"

        fo_limit = PUSH_UP_FADE_MS if fade_out_ms is None else fade_out_ms
        fo = min(fo_limit, dur_ms // 2) if dur_ms > 0 else 0
        fad_tag = f"\\fad(0,{fo})" if fo > 0 else ""
    else:
        pill_y0 = float(round(center_y - unit.pill_h / 2.0))
        pill_cy = pill_y0 + unit.pill_h / 2.0

        sh_place = f"\\pos({pill_x0 + 3.0:.1f},{pill_y0 + 4.0:.1f})"
        pill_place = f"\\pos({pill_x0:.1f},{pill_y0:.1f})"
        ptxt_place = f"\\pos({pill_cx:.1f},{pill_cy:.1f})"
        body_place = f"\\pos({text_x0:.1f},{center_y:.1f})"

        if is_secondary:
            sh_alpha = "\\1a&HB4&"
            pill_alpha = "\\1a&H59&\\3a&H59&"
            ptxt_alpha = "\\1a&H59&"
            body_alpha = "\\1a&H59&\\3a&H59&\\4a&H80&"
            fi = min(fade_in_ms, dur_ms // 3) if fade_in_ms > 0 and dur_ms > 0 else 0
            fo_limit = PUSH_UP_FADE_MS if fade_out_ms is None else fade_out_ms
            fo = min(fo_limit, dur_ms // 2) if fo_limit > 0 and dur_ms > 0 else 0
            fad_tag = f"\\fad({fi},{fo})" if (fi > 0 or fo > 0) else ""
        else:
            sh_alpha = "\\1a&H46&"
            pill_alpha = ""
            ptxt_alpha = ""
            body_alpha = ""
            fad_tag = ""

    scale_tag = f"\\fscx{unit.fscx:.1f}" if unit.fscx < 99.9 else ""
    if unit.has_pill:
        out.append(
            f"Dialogue: 1,{t_start},{t_end},PillShape,,0,0,0,,"
            f"{{\\an7{sh_place}\\bord0\\shad0\\blur3.5\\1c&H000000&{sh_alpha}{fad_tag}\\p4}}{local_pill_draw}{{\\p0}}"
        )
        out.append(
            f"Dialogue: 2,{t_start},{t_end},PillShape,,0,0,0,,"
            f"{{\\an7{pill_place}\\bord2.5\\shad0\\1c{palette.fill_bgr}\\3c{palette.border_bgr}{pill_alpha}{fad_tag}\\p4}}"
            f"{local_pill_draw}{{\\p0}}"
        )
        out.append(
            f"Dialogue: 3,{t_start},{t_end},PillText,,0,0,0,,"
            f"{{\\an5{ptxt_place}\\fs{pill_fs}\\bord0\\shad0"
            f"\\1c{palette.text_bgr}{ptxt_alpha}{fad_tag}}}{pill_label}"
        )
    out.append(
        f"Dialogue: 4,{t_start},{t_end},SubBody,,0,0,0,,"
        f"{{\\an4{body_place}\\fs{sub_fs:g}\\bord{outline_w:g}\\shad{shadow_w:g}"
        f"\\1c&H00FFFFFF&\\3c{palette.sub_outline_bgr}\\4c&H70000000&{scale_tag}{body_alpha}{fad_tag}}}{raw_text}"
    )
    return top_y


def _effective_secondary_bottom_y(
    s_start: int,
    s_end: int,
    sec_bottom_y: float,
    primary_slots: Sequence[Sequence[int]],
    primary_top_ys: Sequence[float],
) -> float:
    overlapping_tops = [
        primary_top_ys[m]
        for m, p_start, p_end in primary_slots
        if (p_end - p_start >= MIN_PRIMARY_DUR_MS) and max(s_start, p_start) < min(s_end, p_end)
    ]
    return min(sec_bottom_y, min(overlapping_tops) - TRACK_GAP_Y) if overlapping_tops else sec_bottom_y


def _schedule_visual_slots(
    dialogues: Sequence[ParsedDialogue],
    primary_top_ys: Sequence[float],
    *,
    piece_of: Sequence[int] | None = None,
    can_secondary: Sequence[bool] | None = None,
) -> tuple[list[list[int]], list[list[Any]]]:
    """Single-pass deterministic 3-state machine partitioning cues into primary & secondary slots."""
    pieces = list(piece_of) if piece_of is not None else [0] * len(dialogues)
    sec_ok = list(can_secondary) if can_secondary is not None else [d.style != "Default" for d in dialogues]
    primary_slots: list[list[int]] = []  # [cue_idx, start_ms, end_ms]
    secondary_slots: list[list[Any]] = []  # [cue_idx, start_ms, end_ms, bottom_y, is_push_up]

    regular_indices = [i for i, d in enumerate(dialogues) if not _is_explicit_side_remark(d)]
    explicit_sub_indices = [i for i, d in enumerate(dialogues) if _is_explicit_side_remark(d)]

    active_main_pos: int | None = None
    active_main_orig_end: int = 0

    for i in regular_indices:
        cur = dialogues[i]
        if active_main_pos is None:
            primary_slots.append([i, cur.start_ms, cur.end_ms])
            active_main_pos = len(primary_slots) - 1
            active_main_orig_end = cur.end_ms
            continue

        main_idx, main_start, main_end = primary_slots[active_main_pos]
        main_cue = dialogues[main_idx]

        # Case 1: Turn-taking (no overlap) -> strictly single bottom primary track only.
        if cur.start_ms >= main_end:
            primary_slots.append([i, cur.start_ms, cur.end_ms])
            active_main_pos = len(primary_slots) - 1
            active_main_orig_end = cur.end_ms
            continue

        # Overlap with active main cue: require same piece & both cues eligible for secondary before Case 2/3.
        can_pair_secondary = (
            pieces[i] == pieces[main_idx]
            and sec_ok[i]
            and sec_ok[main_idx]
            and cur.style != main_cue.style
        )
        is_contained_sub = can_pair_secondary and (
            (main_start < cur.start_ms and cur.end_ms <= main_end)
            or (cur.start_ms == main_start and cur.end_ms <= main_end)
        )

        if is_contained_sub:
            # Case 2: Side remark / subordinate interjection -> main stays untouched on bottom.
            sec_end = cur.end_ms
            if sec_end - cur.start_ms >= MIN_SECONDARY_DUR_MS:
                secondary_slots.append(
                    [i, cur.start_ms, sec_end, primary_top_ys[main_idx] - TRACK_GAP_Y, False]
                )
            continue

        if can_pair_secondary and cur.end_ms > main_end:
            # Case 3: True overlap interruption / floor takeover.
            # Trim main primary track at exact cur.start_ms (0ms gap).
            primary_slots[active_main_pos][2] = cur.start_ms
            sec_start = cur.start_ms
            sec_end = min(cur.end_ms, active_main_orig_end)

            # Promote cur to active bottom primary track.
            primary_slots.append([i, cur.start_ms, cur.end_ms])
            active_main_pos = len(primary_slots) - 1
            active_main_orig_end = cur.end_ms

            if sec_end - sec_start >= MIN_SECONDARY_DUR_MS:
                secondary_slots.append(
                    [main_idx, sec_start, sec_end, primary_top_ys[i] - TRACK_GAP_Y, True]
                )
            continue

        # Same-speaker overlap, cross-piece seam overlap, or ineligible cue: trim previous primary, no secondary.
        primary_slots[active_main_pos][2] = cur.start_ms
        primary_slots.append([i, cur.start_ms, cur.end_ms])
        active_main_pos = len(primary_slots) - 1
        active_main_orig_end = cur.end_ms

    # Explicit side remarks (Name=added / secondary / ...) never hijack active primary slots,
    # and only pair with overlapping primaries in the same piece that satisfy can_secondary.
    for i in explicit_sub_indices:
        cur = dialogues[i]
        overlapping_tops = (
            [
                primary_top_ys[m]
                for m, p_start, p_end in primary_slots
                if (p_end - p_start >= MIN_PRIMARY_DUR_MS)
                and pieces[m] == pieces[i]
                and sec_ok[m]
                and max(cur.start_ms, p_start) < min(cur.end_ms, p_end)
            ]
            if sec_ok[i]
            else []
        )
        if overlapping_tops:
            if cur.end_ms - cur.start_ms >= MIN_SECONDARY_DUR_MS:
                secondary_slots.append(
                    [i, cur.start_ms, cur.end_ms, min(overlapping_tops) - TRACK_GAP_Y, False]
                )
        else:
            # Pure gap monologue (or no eligible same-piece primary): keep on bottom track without primary collision.
            eff_start, eff_end = cur.start_ms, cur.end_ms
            for slot in primary_slots:
                _, p_start, p_end = slot
                if p_end - p_start < MIN_PRIMARY_DUR_MS or max(eff_start, p_start) >= min(eff_end, p_end):
                    continue
                if p_start < eff_start and eff_end >= p_end:
                    slot[2] = eff_start
                elif eff_start < p_start:
                    eff_end = min(eff_end, p_start)
                else:
                    eff_start = max(eff_start, p_end)
            if eff_end - eff_start >= MIN_PRIMARY_DUR_MS:
                primary_slots.append([i, eff_start, eff_end])

    primary_slots.sort(key=lambda s: (s[1], s[2]))
    return primary_slots, secondary_slots


@ensure(
    lambda pill_badges, result: (
        (result is None if not pill_badges else True)
        and (
            result is None
            or (
                "[Events]" in result
                and ",SubBody," in result
                and all(
                    d.end_ms > d.start_ms
                    for d in parse_ass_styles_and_dialogues(result)[1]
                )
            )
        )
    ),
    "build_visual_ass returns None when pill_badges=False, and valid ASS with [Events] and SubBody otherwise.",
)
def build_visual_ass(
    ass_text: str,
    *,
    speaker_names: Mapping[str, str] | None = None,
    host_name: str = "主播",
    font_path: Path | None = None,
    pill_badges: bool = True,
    piece_spans: Sequence[Mapping[str, Any]] | None = None,
    cue_pill_labels: Sequence[str | None] | None = None,
    cue_pill_spans: Sequence[Mapping[str, Any]] | None = None,
    default_guest_name: str = "嘉宾",
) -> str | None:
    """Return 1v2 pill+3-state secondary ASS text for live multi-speaker scripts, or None for solo/media-only clips."""
    if not pill_badges:
        return None
    styles, dialogues = parse_ass_styles_and_dialogues(ass_text)
    if not dialogues:
        return None

    spans = list(piece_spans) if piece_spans else None
    if spans is not None:
        if not any(bool(sp.get("pill_badges", True)) for sp in spans):
            return None
        piece_of = [_piece_index_for_dialogue(d, spans) for d in dialogues]
        active_dialogues = [d for d, p_i in zip(dialogues, piece_of, strict=True) if bool(spans[p_i].get("pill_badges", True))]
        if not is_multi_speaker_ass(active_dialogues):
            return None
    else:
        if not is_multi_speaker_ass(dialogues):
            return None
        piece_of = [0] * len(dialogues)

    ref_style = (
        styles.get("LDS")
        or styles.get("Default")
        or next(iter(styles.values()), AssStyleSpec("Default", "Resource Han Rounded CN Heavy", 84.0, "&H00BA520F", 6.0, 2.0))
    )
    sub_fs = ref_style.fontsize
    pill_fs = max(20, int(round(sub_fs * PILL_SIZE_RATIO)))

    palettes = {name: pill_palette_from_outline(spec.outline_colour) for name, spec in styles.items()}
    names_map = dict(speaker_names or {})
    norm_cue_spans = list(cue_pill_spans) if cue_pill_spans else None
    aligned_labels = (
        list(cue_pill_labels)
        if cue_pill_labels is not None and len(cue_pill_labels) == len(dialogues)
        else None
    )
    has_linked_collab = bool(spans and any(str(sp.get("regime") or "") == "LINKED_COLLAB" for sp in spans))

    def _is_active(idx: int) -> bool:
        return True if spans is None else bool(spans[piece_of[idx]].get("pill_badges", True))

    def _pill_label_for(idx: int) -> str:
        cur = dialogues[idx]
        if not _is_active(idx) or cur.style == "Default":
            return ""
        sp_cur = spans[piece_of[idx]] if spans is not None else None
        piece_guest = str(sp_cur.get("default_guest_name") or default_guest_name) if sp_cur is not None else default_guest_name
        regime = str(sp_cur.get("regime") or "") if sp_cur is not None else ""
        is_callin = regime == "LIVE_CALLIN" or piece_guest == "连线"
        matched_span, span_lbl = _label_from_cue_spans(cur, norm_cue_spans) if norm_cue_spans is not None else (False, None)
        if matched_span and span_lbl is not None:
            raw_lbl = span_lbl
        elif aligned_labels is not None and aligned_labels[idx] is not None:
            raw_lbl = str(aligned_labels[idx])
        elif is_callin and cur.style == "GUEST" and (
            has_linked_collab or default_guest_name != "连线" or (cue_pill_labels is not None and aligned_labels is None)
        ):
            # Never inherit a LINKED_COLLAB colleague or misaligned clip-wide GUEST fallback into a LIVE_CALLIN cue
            raw_lbl = piece_guest or "连线"
        else:
            raw_lbl = names_map.get(cur.style) or _default_speaker_name(cur.style, host_name, guest_fallback=piece_guest)
        lbl = short_pill_name(raw_lbl) if raw_lbl else ""
        if is_callin and lbl == "嘉宾":
            lbl = "连线"
        return lbl

    # Precompute style, label, palette, layout, primary top_y, and secondary eligibility per cue once.
    specs: list[AssStyleSpec] = []
    labels: list[str] = []
    cue_palettes: list[PillPalette] = []
    layouts: list[_UnitLayout] = []
    primary_top_ys: list[float] = []
    can_secondary: list[bool] = []
    for i, cue in enumerate(dialogues):
        spec = styles.get(cue.style, ref_style)
        label = _pill_label_for(i)
        palette = palettes.get(cue.style) or pill_palette_from_outline(spec.outline_colour)
        layout = _measure_unit_layout(
            pill_label=label,
            raw_text=cue.text,
            sub_fs=spec.fontsize,
            pill_fs=pill_fs,
            outline_w=spec.outline_width,
            font_path=font_path,
        )
        specs.append(spec)
        labels.append(label)
        cue_palettes.append(palette)
        layouts.append(layout)
        primary_top_ys.append(float(BOTTOM_ANCHOR_Y) - layout.box_h)
        can_secondary.append(_is_active(i) and bool(label) and cue.style != "Default")

    primary_slots, secondary_slots = _schedule_visual_slots(
        dialogues,
        primary_top_ys,
        piece_of=piece_of,
        can_secondary=can_secondary,
    )

    events: list[str] = []

    # Pass 1: emit fixed bottom primary track (at most 1 active primary at any timestamp).
    for cue_idx, p_start, p_end in primary_slots:
        if p_end - p_start < MIN_PRIMARY_DUR_MS:
            continue
        cue = dialogues[cue_idx]
        spec = specs[cue_idx]
        _emit_unit_events(
            events,
            start_ms=p_start,
            end_ms=p_end,
            bottom_y=float(BOTTOM_ANCHOR_Y),
            pill_label=labels[cue_idx],
            palette=cue_palettes[cue_idx],
            raw_text=cue.text,
            sub_fs=spec.fontsize,
            pill_fs=pill_fs,
            outline_w=spec.outline_width,
            shadow_w=spec.shadow,
            font_path=font_path,
            is_secondary=False,
            layout=layouts[cue_idx],
        )

    # Pass 2: emit upper secondary slot (capped before any subsequent secondary event -> zero slot overlap).
    secondary_slots.sort(key=lambda s: (s[1], s[2]))
    for idx, (cue_idx, s_start, s_end, sec_bottom_y, is_push_up) in enumerate(secondary_slots):
        if idx + 1 < len(secondary_slots):
            s_end = min(s_end, secondary_slots[idx + 1][1])
        sec_dur = s_end - s_start
        if sec_dur < MIN_SECONDARY_DUR_MS:
            continue
        cue = dialogues[cue_idx]
        spec = specs[cue_idx]
        eff_bottom_y = _effective_secondary_bottom_y(
            s_start, s_end, sec_bottom_y, primary_slots, primary_top_ys
        )
        if is_push_up:
            slide_ms = min(PUSH_UP_SLIDE_MS, max(60, sec_dur // 2))
            _emit_unit_events(
                events,
                start_ms=s_start,
                end_ms=s_end,
                bottom_y=eff_bottom_y,
                pill_label=labels[cue_idx],
                palette=cue_palettes[cue_idx],
                raw_text=cue.text,
                sub_fs=spec.fontsize,
                pill_fs=pill_fs,
                outline_w=spec.outline_width,
                shadow_w=spec.shadow,
                font_path=font_path,
                is_secondary=True,
                layout=layouts[cue_idx],
                from_bottom_y=float(BOTTOM_ANCHOR_Y),
                slide_ms=slide_ms,
                fade_in_ms=0,
                fade_out_ms=PUSH_UP_FADE_MS,
            )
        else:
            _emit_unit_events(
                events,
                start_ms=s_start,
                end_ms=s_end,
                bottom_y=eff_bottom_y,
                pill_label=labels[cue_idx],
                palette=cue_palettes[cue_idx],
                raw_text=cue.text,
                sub_fs=spec.fontsize,
                pill_fs=pill_fs,
                outline_w=spec.outline_width,
                shadow_w=spec.shadow,
                font_path=font_path,
                is_secondary=True,
                layout=layouts[cue_idx],
                from_bottom_y=None,
                slide_ms=0,
                fade_in_ms=SIDE_REMARK_FADE_IN_MS,
                fade_out_ms=SIDE_REMARK_FADE_OUT_MS,
            )

    if not events:
        return None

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
    piece_spans: Sequence[Mapping[str, Any]] | None = None,
    cue_pill_labels: Sequence[str | None] | None = None,
    cue_pill_spans: Sequence[Mapping[str, Any]] | None = None,
    default_guest_name: str = "嘉宾",
) -> Path | None:
    """Write `<ass_path>.burn.ass` for live multi-speaker clips, or remove stale copy for solo/media-only clips."""
    out_path = visual_ass_path(ass_path)
    visual_text = build_visual_ass(
        ass_path.read_text(encoding="utf-8"),
        speaker_names=speaker_names,
        host_name=host_name,
        font_path=font_path,
        pill_badges=pill_badges,
        piece_spans=piece_spans,
        cue_pill_labels=cue_pill_labels,
        cue_pill_spans=cue_pill_spans,
        default_guest_name=default_guest_name,
    )
    if visual_text is None:
        out_path.unlink(missing_ok=True)
        return None
    out_path.write_text(visual_text, encoding="utf-8")
    return out_path
