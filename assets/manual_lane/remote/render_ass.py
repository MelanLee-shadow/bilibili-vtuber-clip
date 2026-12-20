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
import subprocess
import sys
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


def drawable(fontsdir: Path | None, ass_text: str = "") -> list[tuple[int, int]]:
    """The code points the burn can draw: fontconfig's fonts (libass's fallback), and the FONTSDIR fonts a style of
    `ass_text` names."""
    found = _ranges(subprocess.run(["fc-list", "--format", "%{charset}\n"], capture_output=True, text=True, check=True).stdout)
    named = {line.split(":", 1)[1].split(",")[1].strip() for line in ass_text.splitlines() if line.startswith("Style:")}
    for font in sorted(fontsdir.iterdir()) if fontsdir and fontsdir.is_dir() else []:
        if font.suffix.lower() in {".ttf", ".otf", ".ttc"}:
            got = subprocess.run(["fc-query", "--format", "%{family}\t%{charset}\n", str(font)],
                                 capture_output=True, text=True).stdout.splitlines()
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
