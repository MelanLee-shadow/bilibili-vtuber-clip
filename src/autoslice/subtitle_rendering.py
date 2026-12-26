"""Shared SRT parsing and production ASS layout/rendering helpers."""

from __future__ import annotations

from pathlib import Path
from functools import lru_cache
from dataclasses import dataclass
import re
from typing import Mapping, Sequence

from src.autoslice.review_evidence import SourceCue
from src.autoslice.speaker_label_display import speaker_display
from src.autoslice.subtitle_display_limits import display_width
from src.autoslice.term_lexicon import load_discovered_term_lexicon, normalize_text
from src.autoslice.subtitle_validation import _blocks as _srt_blocks


def _parse_srt(
    path: Path, *, source_offset_ms: int = 0, normalize_terms: bool = True,
) -> list[SourceCue]:
    """Read source cues, optionally retaining the final delivery spelling.

    Draft/source consumers keep legacy normalization. Final rendering consumes
    already-finalized text and must not make a new lexical choice here.
    """
    raw = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    lexicon = load_discovered_term_lexicon(path) if normalize_terms else None
    cues: list[SourceCue] = []
    # Match the existing release validator's nonempty blocks. A separator
    # containing spaces/tabs must not turn the next index and time into text.
    for index, lines in enumerate(_srt_blocks(raw), start=1):
        if len(lines) < 2:
            continue
        if "-->" in lines[0]:
            timing = lines[0]
            text_lines = lines[1:]
        else:
            timing = lines[1]
            text_lines = lines[2:]
        if "-->" not in timing:
            continue
        start, end = [part.strip() for part in timing.split("-->", 1)]
        text = normalize_text("\n".join(text_lines).strip(), lexicon=lexicon)
        kind = (
            "singing"
            if any(marker in text for marker in ("《", "啦", "アイドル", "言って"))
            else "speech"
        )
        cues.append(
            SourceCue(
                cue_id=f"u_{index:06d}",
                source_start_ms=source_offset_ms + _parse_time_ms(start),
                source_end_ms=source_offset_ms + _parse_time_ms(end),
                text=text,
                language="zh",
                kind=kind,
                confidence=1.0,
            )
        )
    return cues


def _parse_time_ms(value: str) -> int:
    hhmmss, millis = value.replace(",", ".").split(".", 1)
    hours, minutes, seconds = [int(part) for part in hhmmss.split(":")]
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + int(millis[:3].ljust(3, "0"))


PERSON_STYLE_PREFIX = "GUEST-"   # a guest's own style: the guest style with her colour (manual_lane.person_colours)


@dataclass(frozen=True)
class BurnedAssCue:
    start_ms: int
    end_ms: int
    text: str
    speaker: str | None = None
    layer: int = 0
    placement: str = "main"
    style: str | None = None        # a guest line's own style (PERSON_STYLE_PREFIX) over the label's; the label still keys the layout


@dataclass(frozen=True)
class AssLaneStyle:
    styles: tuple[tuple[str, str], ...]
    include_unused_styles: bool = False
    play_res: tuple[int, int] = (1920, 1080)
    wrap_style: int = 2
    escaping: str = "song"
    # The external timed-lyrics tool historically delegates wrapping to libass.
    # Keep its cue grid/bytes; this affects layout, never speaker-label policy.
    preserve_cue_layout: bool = False
    max_chars_per_line: int | None = None


def _escape_burned_ass_text(text: str, mode: str) -> str:
    if mode == "song":
        return _ass_escape_text(text)
    if mode == "timed_lyrics":
        return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", r"\N")
    if mode != "talk":
        raise ValueError(f"unknown ASS escaping profile: {mode}")
    line_break = "\u0000ASS_LINE_BREAK\u0000"
    return (text.replace(r"\N", line_break).replace("\\", r"\\")
            .replace("{", r"\{").replace("}", r"\}")
            .replace("\n", line_break).replace(line_break, r"\N"))


def render_burned_ass(
    cues: Sequence[BurnedAssCue], *, host_speaker: str, lane: AssLaneStyle,
) -> str:
    """The single cue/metadata + lane typography -> burned ASS projection."""
    displays = [speaker_display(cue.text, host_speaker=host_speaker, speaker=cue.speaker)
                for cue in cues]
    rows = [(cue.start_ms, cue.end_ms, display.text)
            for cue, display in zip(cues, displays)]
    keys = [(display.speaker, cue.layer, cue.placement)
            for cue, display in zip(cues, displays)]
    projected = ([(i, a, b, text) for i, (a, b, text) in enumerate(rows)]
                 if lane.preserve_cue_layout else
                 _layout_cue_sequence_for_display(rows, continuity_keys=keys,
                                                  max_chars=lane.max_chars_per_line))
    chosen = [cue.style or display.style for cue, display in zip(cues, displays, strict=True)]
    if any(cue.style and display.style != "GUEST" for cue, display in zip(cues, displays, strict=True)):
        raise ValueError("a person's style is a guest line's only")
    styles = set(chosen)
    if not styles <= dict(lane.styles).keys():
        raise ValueError("ASS lane lacks a required speaker style")
    events = []
    for index, start_ms, end_ms, text in projected:
        cue = cues[index]
        margin_v = 142 if cue.placement == "above" else 0
        text = _escape_burned_ass_text(text, lane.escaping)
        events.append(
            f"Dialogue: {cue.layer},{_format_ass_time(start_ms)},{_format_ass_time(end_ms)},"
            f"{chosen[index]},,0,0,{margin_v},,{text}"
        )
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+",
        f"PlayResX: {lane.play_res[0]}", f"PlayResY: {lane.play_res[1]}",
        f"WrapStyle: {lane.wrap_style}", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        *(f"Style: {name},{value}" for name, value in lane.styles
          if lane.include_unused_styles or name == "Default" or name in styles),
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, "",
    ])


def _write_sapphire_ass_from_srt(
    srt_path: Path, ass_path: Path, *, max_chars_per_line: int | None = None,
    person_styles: Mapping[str, str] | None = None, cue_styles: Sequence[str | None] | None = None,
) -> None:
    """`person_styles`: {style name: ASS style value} of the guests told apart (PERSON_STYLE_PREFIX); `cue_styles`: per
    cue of the SRT, the person's style of a guest line, or None (the label's style)."""
    # The final SRT is the input authority for this display-only projection.
    # Discovering a new lexicon here could silently disagree with that file
    # (or a later operator correction) while leaving its recorded hash intact.
    cues = _parse_srt(srt_path, normalize_terms=False)
    # SRT labels are metadata: colour/style distinguishes speech from lyrics.
    # The host/guest styles are the active channel's (profile asset subtitle_burn_style).
    from scripts.apply_speaker_turn_overrides import HOST_SPEAKER, channel_burn_styles
    styles = channel_burn_styles()
    ass_path.parent.mkdir(parents=True, exist_ok=True)
    # Typography retains the approved sapphire72 metrics emitted by
    # .agent/skills/song-lyrics-timeline-aligner/scripts/align_timed_lyrics.py
    # write_ass at --play-res 1920x1080: Fontsize 72 belongs to the 1080p
    # PlayRes with margins 60,60,40, Shadow 2, BackColour &H70000000
    cue_styles = list(cue_styles) if cue_styles is not None else [None] * len(cues)
    if len(cue_styles) != len(cues):
        raise ValueError(f"{len(cue_styles)} person styles for {len(cues)} cues")
    if any(not name.startswith(PERSON_STYLE_PREFIX) for name in person_styles or {}):
        raise ValueError(f"a person's style is named {PERSON_STYLE_PREFIX}<id>")
    ass_path.write_text(render_burned_ass(
        [BurnedAssCue(c.source_start_ms, c.source_end_ms, c.text, style=style) for c, style in zip(cues, cue_styles, strict=True)],
        host_speaker=HOST_SPEAKER,
        lane=AssLaneStyle(styles=(("Default", styles["host"]),
                                 ("LDS", styles["host"]), ("GUEST", styles["guest"]),
                                 *sorted((person_styles or {}).items())),
                          max_chars_per_line=max_chars_per_line),
    ), encoding="utf-8")


def _format_ass_time(ms: int) -> str:
    # round (not floor) to centiseconds — flooring made every cue start up to
    # 9ms early, which compounds with other sources of "subtitles feel early"
    total_centiseconds = max(0, (int(ms) + 5) // 10)
    centiseconds = total_centiseconds % 100
    total_seconds = total_centiseconds // 100
    seconds = total_seconds % 60
    total_minutes = total_seconds // 60
    minutes = total_minutes % 60
    hours = total_minutes // 60
    return f"{hours}:{minutes:02d}:{seconds:02d}.{centiseconds:02d}"


ASS_MAX_CHARS_PER_LINE = 28
ASS_MAX_VISUAL_LINES = 2
ASS_MIN_SUBCUE_MS = 700
# 24 full-width glyphs * 72 px = 1728px, inside the unchanged 1800px content
# width (1920 - 2*60 margins), including outline. Do not let libass re-wrap
# a planned word at arbitrary glyph boundaries. 28 remains the audit ceiling.
# Measured in display width (subtitle_display_limits.display_width), whose
# half-width weights are derived so that a line of width 24 stays inside it.
ASS_SAFE_DISPLAY_CHARS = 24
ASS_MAX_JOIN_GAP_MS = 120
ASS_MAX_JOIN_DURATION_MS = 6000

_TEXT_BREAK_STRONG = "。！？…；;!?"
_TEXT_BREAK_WEAK = "，、,: ：~〜 "


@lru_cache(maxsize=1)
def _layout_protected_terms() -> frozenset[str]:
    # Existing profile glossary/referent authority, used only for display
    # segmentation. It never replaces a word or certifies an acoustic reading.
    from src.autoslice.term_authority import protected_terms

    return protected_terms()


def _unsafe_word_cuts(text: str) -> set[int]:
    blocked: set[int] = set()
    for term in _layout_protected_terms():
        for match in re.finditer(re.escape(term), text, re.IGNORECASE):
            blocked.update(range(match.start() + 1, match.end()))
    # Latin words, acronyms and numbers should not be split into glyphs either.
    for match in re.finditer(r"[A-Za-z0-9]+(?:[._'’-][A-Za-z0-9]+)*", text):
        blocked.update(range(match.start() + 1, match.end()))
    return blocked


def _display_breaks(text: str, max_chars: int) -> set[int]:
    """Use the manual lane's word and title boundaries for its narrower layout."""
    if max_chars < ASS_SAFE_DISPLAY_CHARS:
        # Import lazily: the shared boundary module also uses the renderer's
        # existing protected-term authority when calculating its cuts.
        from src.autoslice.manual_lane.subtitle_shape import legal_breaks

        return legal_breaks(text)
    return set(range(1, len(text))) - _unsafe_word_cuts(text)


def _term_crosses_cue_boundary(left: str, right: str) -> bool:
    seam = len(left)
    text = left + right
    return any(
        match.start() < seam < match.end()
        for term in _layout_protected_terms()
        for match in re.finditer(re.escape(term), text, re.IGNORECASE)
    )


def _small_boundary_shift(left: str, right: str, *, max_chars: int = ASS_SAFE_DISPLAY_CHARS) -> tuple[str, str]:
    """Move <=2 lexical characters (plus attached punctuation), never merge cues.

    The concatenated spelling is immutable.  Natural punctuation breaks ties;
    phrase length alone is not a reason to advance an entire next sentence.
    """
    text = left + right
    seam = len(left)
    if not _term_crosses_cue_boundary(left, right):
        return left, right
    allowed = _display_breaks(text, max_chars)
    closing = "，。！？、；：,.!?;:…~〜）)]】』」”’"
    punctuation = closing + "（([【『「“‘ "
    candidates = []
    for cut in range(max(1, seam - 4), min(len(text), seam + 5)):
        moved = text[min(cut, seam) : max(cut, seam)]
        lexical = sum(char not in punctuation for char in moved)
        new_left, new_right = text[:cut], text[cut:]
        if (
            cut == seam
            or cut not in allowed
            or not 1 <= lexical <= 2
            or max(display_width(new_left), display_width(new_right)) > max_chars
            or not new_left.strip(punctuation)
            or not new_right.strip(punctuation)
            or new_right[0] in closing
        ):
            continue
        # Prefer the smallest lexical adjustment.  Punctuation must stay with
        # its phrase; do not carry the rest of that phrase across the cue seam.
        score = (lexical, 0 if new_left[-1] in closing else 1, abs(cut - seam))
        candidates.append((score, cut))
    if not candidates:
        return left, right
    cut = min(candidates)[1]
    return text[:cut], text[cut:]


def _normalize_display_source_text(text: str) -> str:
    """Normalize whitespace without discarding authoritative physical lines."""

    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [" ".join(line.split()) for line in raw_lines]
    if not lines or any(not line for line in lines):
        raise ValueError("subtitle contains an empty physical display line")
    if len(lines) > ASS_MAX_VISUAL_LINES:
        raise ValueError("subtitle has more than two physical display lines")
    return "\n".join(lines)


def _layout_cue_sequence_for_display(
    cues: Sequence[tuple[int, int, str]],
    *,
    continuity_keys: Sequence[object] | None = None,
    max_chars: int | None = None,
) -> list[tuple[int, int, int, str]]:
    """Source-index/start/end/display projection with bounded seam adjustments.

    Keep both events and both time intervals.  Only move a split word's small
    prefix/suffix between touching same-speaker cues. Explicit physical lines
    are immutable display authority and never participate in cross-cue shifts.
    The source SRT remains byte-identical; deterministic long-line layout
    continues independently.
    """
    limit = ASS_SAFE_DISPLAY_CHARS if max_chars is None else min(max_chars, ASS_SAFE_DISPLAY_CHARS)
    if limit < 1:
        raise ValueError("subtitle display width must be positive")
    keys = list(continuity_keys) if continuity_keys is not None else [None] * len(cues)
    if len(keys) != len(cues):
        raise ValueError("display continuity key count differs from source cues")
    texts = [_normalize_display_source_text(text) for _, _, text in cues]
    original_joined = "".join(text.replace("\n", "") for text in texts)
    for index in range(len(cues) - 1):
        start, end, _ = cues[index]
        next_start, next_end, _ = cues[index + 1]
        if "\n" in texts[index] or "\n" in texts[index + 1]:
            continue
        if (
            keys[index] == keys[index + 1]
            and 0 <= next_start - end <= ASS_MAX_JOIN_GAP_MS
            and end < next_end
            and next_end - start <= ASS_MAX_JOIN_DURATION_MS
        ):
            texts[index], texts[index + 1] = _small_boundary_shift(texts[index], texts[index + 1], max_chars=limit)
    if "".join(text.replace("\n", "") for text in texts) != original_joined:
        raise ValueError("display boundary adjustment changed words")
    return [
        (index, a, b, text)
        for index, ((start, end, _), visible) in enumerate(zip(cues, texts, strict=True))
        for a, b, text in _layout_cue_for_display(start, end, visible, max_chars=limit)
    ]


def _safe_long_segments(segment: str, max_chars: int) -> list[str]:
    result: list[str] = []
    while display_width(segment) > max_chars:
        allowed = _display_breaks(segment, max_chars)
        valid = [i for i in range(1, len(segment)) if i in allowed and display_width(segment[:i]) <= max_chars]
        if not valid:
            raise ValueError("an indivisible subtitle word exceeds display width")
        cut = valid[-1]
        result.append(segment[:cut])
        segment = segment[cut:]
    if segment:
        result.append(segment)
    return result


def _split_text_segments(text: str, *, max_chars: int = ASS_SAFE_DISPLAY_CHARS) -> list[str]:
    """Natural punctuation first; word-safe length split only when necessary."""
    normalized = " ".join(text.replace("\r", "\n").split())
    allowed = _display_breaks(normalized, max_chars)
    segments: list[str] = []
    start = 0
    for index, char in enumerate(normalized):
        if char in _TEXT_BREAK_STRONG + _TEXT_BREAK_WEAK and index + 1 in allowed:
            segments.append(normalized[start : index + 1])
            start = index + 1
    if start < len(normalized):
        segments.append(normalized[start:])
    return [
        part
        for segment in segments
        for part in _safe_long_segments(segment, max_chars)
    ]


def _pack_segments(segments: Sequence[str], max_chars: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for segment in segments:
        if current and display_width(current) + display_width(segment) > max_chars:
            chunks.append(current.rstrip())
            current = segment.lstrip()
        else:
            current += segment
    if current:
        chunks.append(current.rstrip())
    return chunks


def _layout_cue_for_display(start_ms: int, end_ms: int, text: str, *,
                            max_chars: int = ASS_SAFE_DISPLAY_CHARS) -> list[tuple[int, int, str]]:
    """Prefer one complete phrase per line, with <=2 safe visual lines.

    This is presentation only. Existing long cues retain bounded sequential
    display subcues; no recognized term is cut in half to balance line lengths.
    An explicit two-line SRT cue is already a display decision: retain its line
    boundary for the whole cue instead of flattening and rebalancing it.
    """
    physical_lines = text.split("\n")
    if len(physical_lines) > 1:
        if len(physical_lines) > ASS_MAX_VISUAL_LINES or any(not line for line in physical_lines):
            raise ValueError("subtitle physical line contract is invalid")
        if any(display_width(line) > max_chars for line in physical_lines):
            raise ValueError("subtitle physical line exceeds the safe display width")
        return [(start_ms, end_ms, r"\N".join(physical_lines))]

    segments = _split_text_segments(text, max_chars=max_chars)
    if not segments:
        return []
    duration_ms = max(0, end_ms - start_ms)
    chunks = _pack_segments(segments, max_chars)
    if len(chunks) > 1 and duration_ms // len(chunks) < ASS_MIN_SUBCUE_MS:
        chunks = _pack_segments(segments, max_chars * ASS_MAX_VISUAL_LINES)
    total_chars = sum(len(chunk) for chunk in chunks) or 1
    result: list[tuple[int, int, str]] = []
    cursor_ms = start_ms
    for index, chunk in enumerate(chunks):
        chunk_end_ms = (
            end_ms
            if index == len(chunks) - 1
            else min(end_ms, cursor_ms + max(1, (duration_ms * len(chunk)) // total_chars))
        )
        display = _wrap_ass_text(chunk, max_chars=max_chars)
        if chunk_end_ms > cursor_ms and display:
            result.append((cursor_ms, chunk_end_ms, display))
        cursor_ms = chunk_end_ms
    return result


def _wrap_ass_text(text: str, *, max_chars: int = ASS_MAX_CHARS_PER_LINE) -> str:
    line = " ".join(text.replace("\r", "\n").split())
    max_chars = min(max_chars, ASS_SAFE_DISPLAY_CHARS)
    if display_width(line) <= max_chars:
        return line
    allowed = _display_breaks(line, max_chars)
    valid = [
        i
        for i in range(1, len(line))
        if display_width(line[:i]) <= max_chars and display_width(line[i:]) <= max_chars and i in allowed
    ]
    if not valid:
        raise ValueError("subtitle cannot fit two lines without splitting a protected word")
    natural = [i for i in valid if line[i - 1] in _TEXT_BREAK_STRONG + _TEXT_BREAK_WEAK]
    half = display_width(line) / 2
    cut = min(natural or valid, key=lambda i: abs(display_width(line[:i]) - half))
    return line[:cut].rstrip() + r"\N" + line[cut:].lstrip()


def _ass_escape_text(text: str) -> str:
    return text.replace("{", "（").replace("}", "）")


