#!/usr/bin/env python3
"""render_ass.py SRT ASS [FONTSDIR [PERSONS]] : ASS from a clean SRT via the deployed repo's own renderer (display-only
projection).  Run on OCI3 with venv-main.  The repo is read-only; nothing is written into it.  PERSONS (step 5,
burn/speaker.persons.json): {"styles": {style name: ASS style value}, "cues": [per SRT cue, a guest's own style or
null], optional "names": {style name: pill label}, optional "host_name": host pill label}, the guests told apart in
their own colours (manual_lane.person_colours).  For multi-speaker clips (>=2 speaker styles or any guest line), a sibling
`<ASS>.burn.ass` is emitted with 1v2 rounded speaker pill badges and a uniform push-up secondary track while keeping
`<ASS>` canonical and pure. Anonymous reply cards live only in that same visual copy, including on solo clips.

Then every character the ASS shows must have a glyph in a font the burn can use: a character no font draws is burned
as an empty box (2026-11-15: 「南町的🔑」 read from a danmaku came out 「南町的□」).  libass falls back to a character's
glyph only through fontconfig (step 5 adds the lane's own fonts to it, FONTCONFIG_FILE); a FONTSDIR font draws only the
characters of a style that names it (2026-11-16: an emoji font in FONTSDIR still burned 🥺 as a box).  Characters no
such font covers are printed after GLYPH_MISSING and the tool exits 3, so step 5 stops instead of burning the box."""
import os
import re
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True
REPO_ENV = "MANUAL_LANE_REMOTE_REPO"   # the deployed repo, set by the lane (adapters.remote_python)
sys.path.insert(0, os.environ[REPO_ENV])
from src.autoslice.subtitle_rendering import (
    _write_sapphire_ass_from_srt,
)
from src.autoslice.subtitle_display_limits import DEFAULT_MAX_VISUAL_LINE_CHARS
from src.autoslice.manual_lane.subtitle_visual_ass import (
    short_pill_name,
    write_visual_ass_beside,
)


def _ranges(charsets: str) -> list[tuple[int, int]]:
    out = []
    for item in charsets.split():
        low, _, high = item.partition("-")
        out.append((int(low, 16), int(high or low, 16)))
    return out


_FONT_SUFFIXES = {".ttf", ".otf", ".ttc"}


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [ordered[0]]
    for lo, hi in ordered[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi + 1:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def _sfnt_cmap_fmt4(data: bytes, sub_off: int) -> list[tuple[int, int]]:
    if sub_off + 14 > len(data):
        return []
    seg_count = struct.unpack_from(">H", data, sub_off + 6)[0] // 2
    end_base = sub_off + 14
    start_base = end_base + seg_count * 2 + 2
    delta_base = start_base + seg_count * 2
    ro_base = delta_base + seg_count * 2
    if ro_base + seg_count * 2 > len(data):
        return []
    ranges: list[tuple[int, int]] = []
    for seg in range(seg_count):
        end_cp = struct.unpack_from(">H", data, end_base + 2 * seg)[0]
        start_cp = struct.unpack_from(">H", data, start_base + 2 * seg)[0]
        if start_cp == 0xFFFF and end_cp == 0xFFFF:
            break
        delta = struct.unpack_from(">h", data, delta_base + 2 * seg)[0]
        ro = struct.unpack_from(">H", data, ro_base + 2 * seg)[0]
        if ro == 0:
            zero_cp = (-delta) & 0xFFFF
            if start_cp <= zero_cp <= end_cp:
                if start_cp < zero_cp:
                    ranges.append((start_cp, zero_cp - 1))
                if zero_cp < end_cp:
                    ranges.append((zero_cp + 1, end_cp))
            else:
                ranges.append((start_cp, end_cp))
            continue
        run_lo: int | None = None
        for cp in range(start_cp, end_cp + 1):
            addr = ro_base + 2 * seg + ro + 2 * (cp - start_cp)
            if addr + 2 > len(data):
                break
            gid = struct.unpack_from(">H", data, addr)[0]
            if gid != 0 and ((gid + delta) & 0xFFFF) != 0:
                if run_lo is None:
                    run_lo = cp
            elif run_lo is not None:
                ranges.append((run_lo, cp - 1))
                run_lo = None
        if run_lo is not None:
            ranges.append((run_lo, end_cp))
    return ranges


def _sfnt_cmap_fmt12(data: bytes, sub_off: int, fmt: int) -> list[tuple[int, int]]:
    if sub_off + 16 > len(data):
        return []
    num_groups = struct.unpack_from(">I", data, sub_off + 12)[0]
    grp_base = sub_off + 16
    if grp_base + 12 * num_groups > len(data):
        return []
    ranges: list[tuple[int, int]] = []
    for grp in range(num_groups):
        s_cp, e_cp, s_gid = struct.unpack_from(">III", data, grp_base + 12 * grp)
        if s_gid > 0:
            ranges.append((s_cp, e_cp))
        elif fmt == 12 and e_cp > s_cp:
            ranges.append((s_cp + 1, e_cp))
    return ranges


def _sfnt_cmap_ranges(data: bytes, cmap_off: int) -> list[tuple[int, int]]:
    if cmap_off + 4 > len(data):
        return []
    _, num_sub = struct.unpack_from(">HH", data, cmap_off)
    ranges: list[tuple[int, int]] = []
    for i in range(num_sub):
        rec_off = cmap_off + 4 + 8 * i
        if rec_off + 8 > len(data):
            break
        plat_id, enc_id, sub_rel = struct.unpack_from(">HHI", data, rec_off)
        if not (plat_id == 0 or (plat_id == 3 and enc_id in (1, 10))):
            continue
        sub_off = cmap_off + sub_rel
        if sub_off + 2 > len(data):
            continue
        fmt = struct.unpack_from(">H", data, sub_off)[0]
        if fmt == 4:
            ranges.extend(_sfnt_cmap_fmt4(data, sub_off))
        elif fmt in (12, 13):
            ranges.extend(_sfnt_cmap_fmt12(data, sub_off, fmt))
    return ranges


def _sfnt_family_names(data: bytes, name_off: int) -> set[str]:
    if name_off + 6 > len(data):
        return set()
    _, count, storage_off = struct.unpack_from(">HHH", data, name_off)
    storage_base = name_off + storage_off
    families: set[str] = set()
    for i in range(count):
        rec_off = name_off + 6 + 12 * i
        if rec_off + 12 > len(data):
            break
        plat_id, _, _, name_id, length, str_off = struct.unpack_from(">HHHHHH", data, rec_off)
        if name_id not in (1, 16):
            continue
        start = storage_base + str_off
        if start + length > len(data):
            continue
        raw = data[start : start + length]
        if plat_id in (0, 3):
            decoded = raw.decode("utf-16-be", errors="ignore").strip("\x00 ").strip()
        elif plat_id == 1:
            decoded = raw.decode("latin-1", errors="ignore").strip("\x00 ").strip()
        else:
            continue
        if decoded:
            families.add(decoded)
    return families


def _sfnt_cmap_and_families(font_path: Path) -> tuple[list[tuple[int, int]], set[str]]:
    try:
        data = font_path.read_bytes()
    except OSError:
        return [], set()
    if len(data) < 12:
        return [], set()
    if data[:4] == b"ttcf":
        num_fonts = struct.unpack_from(">I", data, 8)[0]
        if 12 + 4 * num_fonts > len(data):
            return [], set()
        offsets = struct.unpack_from(f">{num_fonts}I", data, 12)
    else:
        offsets = (0,)
    ranges: list[tuple[int, int]] = []
    families: set[str] = set()
    for sfnt_off in offsets:
        if sfnt_off + 12 > len(data):
            continue
        num_tables = struct.unpack_from(">H", data, sfnt_off + 4)[0]
        for idx in range(num_tables):
            rec_off = sfnt_off + 12 + 16 * idx
            if rec_off + 16 > len(data):
                break
            tag = data[rec_off : rec_off + 4]
            tbl_off = struct.unpack_from(">I", data, rec_off + 8)[0]
            if tag == b"cmap":
                ranges.extend(_sfnt_cmap_ranges(data, tbl_off))
            elif tag == b"name":
                families.update(_sfnt_family_names(data, tbl_off))
    return _merge_ranges(ranges), families


def _fontconfig_dirs() -> list[Path]:
    fc_file = os.environ.get("FONTCONFIG_FILE", "").strip()
    if fc_file and Path(fc_file).is_file():
        try:
            tree = ET.parse(fc_file)
            dirs = [
                Path(elem.text.strip()).expanduser()
                for elem in tree.findall(".//dir")
                if elem.text and elem.text.strip()
            ]
            if dirs:
                return dirs
        except ET.ParseError:
            pass
    if sys.platform == "darwin":
        return [Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts"]
    return [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".local/share/fonts"]


def _drawable_without_fontconfig(fontsdir: Path | None, ass_text: str) -> list[tuple[int, int]]:
    """Pure-stdlib TrueType/OpenType cmap fallback when fontconfig CLI (`fc-list`) is unavailable (e.g. clean macOS)."""
    found: list[tuple[int, int]] = []
    seen_files: set[Path] = set()
    for root in _fontconfig_dirs():
        if not root.is_dir():
            continue
        for font in sorted(root.rglob("*")):
            if font.is_file() and font.suffix.lower() in _FONT_SUFFIXES and font not in seen_files:
                seen_files.add(font)
                ranges, _ = _sfnt_cmap_and_families(font)
                found.extend(ranges)
    named = {line.split(":", 1)[1].split(",")[1].strip() for line in ass_text.splitlines() if line.startswith("Style:")}
    for font in sorted(fontsdir.iterdir()) if fontsdir and fontsdir.is_dir() else []:
        if font.is_file() and font.suffix.lower() in _FONT_SUFFIXES:
            ranges, families = _sfnt_cmap_and_families(font)
            if named & families:
                found.extend(ranges)
    return _merge_ranges(found)


def drawable(fontsdir: Path | None, ass_text: str = "") -> list[tuple[int, int]]:
    """The code points the burn can draw: fontconfig's fonts (libass's fallback), and the FONTSDIR fonts a style of
    `ass_text` names."""
    try:
        found = _ranges(subprocess.run(["fc-list", "--format", "%{charset}\n"], capture_output=True, text=True, check=True).stdout)
    except FileNotFoundError:
        return _drawable_without_fontconfig(fontsdir, ass_text)
    named = {line.split(":", 1)[1].split(",")[1].strip() for line in ass_text.splitlines() if line.startswith("Style:")}
    for font in sorted(fontsdir.iterdir()) if fontsdir and fontsdir.is_dir() else []:
        if font.suffix.lower() in _FONT_SUFFIXES:
            try:
                got = subprocess.run(["fc-query", "--format", "%{family}\t%{charset}\n", str(font)],
                                     capture_output=True, text=True, check=False).stdout.splitlines()
            except FileNotFoundError:
                ranges, families = _sfnt_cmap_and_families(font)
                if named & families:
                    found += ranges
                continue
            for family, _, charset in (row.partition("\t") for row in got):
                if named & {name.strip() for name in family.split(",")}:
                    found += _ranges(charset)
    return found


_DRAW_BLOCK_RE = re.compile(r"\{[^{}]*\\p[1-9]\d*[^{}]*\}.*?(?=\{[^{}]*\\p0[^{}]*\}|$)")


def missing(ass_text: str, covered: list[tuple[int, int]]) -> list[str]:
    shown = set()
    for line in ass_text.splitlines():
        if line.startswith("Dialogue:"):
            no_draw = _DRAW_BLOCK_RE.sub("", line.split(",", 9)[-1])
            text = re.sub(r"\{[^}]*\}", "", no_draw).replace("\\N", "").replace("\\n", "").replace("\\h", "")
            shown.update(ch for ch in text if ord(ch) > 0x7E and not ch.isspace())
    return sorted(ch for ch in shown if not any(lo <= ord(ch) <= hi for lo, hi in covered)
                  and not (0xFE00 <= ord(ch) <= 0xFE0F or ord(ch) in (0x200D, 0x200B)))   # selectors and joiners draw nothing


def _resolve_measure_font(fontsdir: Path | None) -> Path | None:
    repo_root = Path(os.environ[REPO_ENV])
    candidates = [
        repo_root / "assets/manual_lane/fonts/ResourceHanRoundedCN-Heavy.ttf",
        *((fontsdir / "ResourceHanRoundedCN-Heavy.ttf",) if fontsdir else ()),
    ]
    return next((p for p in candidates if p.is_file()), None)


def _profile_host_name() -> str:
    try:
        from src.autoslice.profile.channel_profile import load_channel_profile

        return short_pill_name(load_channel_profile(Path(os.environ[REPO_ENV])).display_name) or "主播"
    except Exception:
        return "主播"


if __name__ == "__main__":
    import json

    persons = json.loads(Path(sys.argv[4]).read_text(encoding="utf-8")) if len(sys.argv) > 4 else {}
    ass_path = Path(sys.argv[2])
    _write_sapphire_ass_from_srt(
        Path(sys.argv[1]),
        ass_path,
        max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS,
        person_styles=persons.get("styles"),
        cue_styles=persons.get("cues"),
    )
    fontsdir = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    host_name = str(persons.get("host_name") or "").strip() or _profile_host_name()
    burn_ass = write_visual_ass_beside(
        ass_path,
        speaker_names=persons.get("names"),
        host_name=host_name,
        font_path=_resolve_measure_font(fontsdir),
        pill_badges=bool(persons.get("pill_badges", True)),
        piece_spans=persons.get("piece_spans"),
        cue_pill_labels=persons.get("cue_pill_labels"),
        cue_pill_spans=persons.get("cue_pill_spans"),
        default_guest_name=str(persons.get("default_guest_name") or "嘉宾"),
    )
    print("ass written", sys.argv[2], f"visual={burn_ass.name}" if burn_ass else "visual=solo")
    shown = (burn_ass or ass_path).read_text(encoding="utf-8")
    coverage = drawable(fontsdir, shown)
    lost = missing(shown, coverage)
    if lost:
        print("GLYPH_MISSING " + " ".join(f"{ch}(U+{ord(ch):04X})" for ch in lost))
        sys.exit(3)
    if persons.get("reply_cards"):
        from src.autoslice.manual_lane.reply_popup_ass import append_popups_report, display_text

        # Say, for every card, whether it was drawn (step 5 reads this line): a card that is not drawn is never silent.
        # A character no font draws (an emoji) is left out of the quote; the words stay.
        cards, why = [], []
        for card in persons["reply_cards"]:
            text = display_text(card["text"])
            gone = set(missing("Dialogue: 0,,,,,,,,," + text, coverage))
            text = " ".join("".join(ch for ch in text if ch not in gone).split())
            cards.append(dict(card, text=text))
            why.append("" if text else "字体画不了原文里的字")
        usable = [i for i, w in enumerate(why) if not w]
        visual, refused = append_popups_report(shown, [cards[i] for i in usable], font_path=_resolve_measure_font(fontsdir))
        for i, w in zip(usable, refused, strict=True):
            why[i] = w
        if visual != shown and missing(visual, coverage):
            why = [w or "放大框的字体画不了其中的字" for w in why]
        elif visual != shown:
            ass_path.with_suffix(".burn.ass").write_text(visual, encoding="utf-8")
        print("REPLY_CARDS " + json.dumps({"drawn": sum(not w for w in why), "skipped": {str(i): w for i, w in enumerate(why) if w}}, ensure_ascii=False))
