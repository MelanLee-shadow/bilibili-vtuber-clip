"""Use visible subtitle evidence to review a watched video and choose the lines to burn."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from . import speaker_v8, step4_other_voices as ov, subtitle_continuation, text_overlap
from .lane_rules import rules
from .srt_text import SrtCue


def plain_text_of(text: str) -> str:
    from .subtitle_track import plain_text

    return plain_text(text)


def _voice_tie(row: speaker_v8.SpeakerDecision) -> bool:
    """The voiceprint gives no direction: v8's host probability is in the two-person mid band, or no unit could be
    embedded for the cue (then its host/guest default is only 'uncertain means guest')."""
    return row.get("v8_mid") == "tie" or row.get("units") == 0 or bool(row.get("unshown"))


def _before(final_cues: Sequence[SrtCue], i: int) -> str:
    """The text of the cue before cue i (the video's sentence can run from it into cue i: ov._cut_head)."""
    return " ".join(plain_text_of(final_cues[i - 1]["text"]).split()) if i else ""


def _unshown(fused: list[speaker_v8.SpeakerDecision], final_cues: Sequence[SrtCue], frames: Sequence[ov.FrameReading]) -> None:
    """A watched video that carries its own subtitles shows what its people say, so words that are not on the screen
    are the host talking over it or a sound the video left unsubtitled (owner 2010-05-11: a line of hers said over the
    video was given to the video).  Her voice and the video's are then one mixture and the voiceprint has no direction
    (851360: the video's own lines scored 0.05 to 0.998 for her): such a cue is a tie, its `unshown` words are shown to
    the review, and the review decides from what is said.  Only cues the voiceprint did not give to the host."""
    if not ov.own_subtitles(frames):
        return
    cfg = rules("other_voices")
    confirmed = ov.confirmed_dialogue(frames)
    complete = ov.completely_read_cues(final_cues, frames, confirmed)
    own_frames = ov.by_cue(frames)
    for i, (row, cue) in enumerate(zip(fused, final_cues, strict=True)):
        if row.get("source") == "维护者":
            continue
        start, end = float(cue["start_s"]), float(cue["end_s"])
        text = " ".join(plain_text_of(cue["text"]).split())
        if ov.unresolved_near(start, end, frames):
            if i in complete:
                readings = confirmed.get(i, ())
                rest = _without_confirmed_dialogue(text, start, end, readings, complete_frames=own_frames[i])
                empty_at_every_sample = not readings
                if rest and (rest != text or (empty_at_every_sample and row["speaker"] != speaker_v8.HOST
                                              and sum(ch.isalnum() for ch in rest) >= int(cfg["unshown_min_letters"]))):
                    row["unshown"] = rest
            continue
        if row["speaker"] == speaker_v8.HOST:
            continue
        rest = ov.without_shown(text, start, end, frames, _before(final_cues, i))
        if (ov.shown_on_screen(text, start, end, frames, _before(final_cues, i)) < float(cfg["unshown_max_shown"])
                and sum(ch.isalnum() for ch in rest) >= int(cfg["unshown_min_letters"])):
            row["unshown"] = rest


_DIALOGUE_MARKS = "，。！？、；：,.!?;:…"
_AFTER_DIALOGUE = re.compile(rf"[{re.escape(_DIALOGUE_MARKS)}\s]*")
_CLOSING_MARKS = dict(zip("「『“‘（《", "」』”’）》", strict=True))


def _ordered_dialogue(readings: Sequence[tuple[float, list[str]]]) -> str:
    """One whole dialogue line at a time, with repeated samples of the same line collapsed."""
    order: list[str] = []
    for _, lines in sorted(readings):
        if len(lines) != 1 or len(lines[0]) < 3:
            return ""
        if not order or order[-1] != lines[0]:
            order.append(lines[0])
    return "".join(order)


def _without_confirmed_dialogue(text: str, start: float, end: float,
                                readings: Sequence[tuple[float, list[str]]], *,
                                complete_frames: Sequence[ov.FrameReading] | None = None) -> str:
    """Remove only a complete locatable subtitle's exact characters, with its trailing marks."""
    offsets = [i for i, ch in enumerate(text) if ch.isalnum()]
    letters = "".join(text[i] for i in offsets)
    spans, whole = [], False
    own = [(t, lines) for t, lines in readings if start <= t <= end]
    candidates = {line for _, lines in own for line in lines}
    short: set[str] = set()
    if complete_frames is not None:
        short = ov.positioned_short_dialogue(complete_frames, own)
        if letters and _ordered_dialogue(own) == letters:
            candidates.add(letters)
    for line in candidates:
        left = letters.find(line)
        if (len(line) < 3 and line not in short) or left < 0 or left != letters.rfind(line):
            continue
        a, b = offsets[left], offsets[left + len(line) - 1] + 1
        if any(not (ch.isalnum() or ch.isspace() or ch in _DIALOGUE_MARKS) for ch in text[a:b]):
            continue
        # A run of Latin letters inside a larger word is not that word on the screen.
        edges = (text[a - 1:a + 1] if a else "", text[b - 1:b + 1])
        if any(len(edge) == 2 and edge.isascii() and edge.isalnum() for edge in edges):
            continue
        b = _AFTER_DIALOGUE.match(text, b).end()
        if a and b < len(text) and _CLOSING_MARKS.get(text[a - 1]) == text[b]:
            a, b = a - 1, _AFTER_DIALOGUE.match(text, b + 1).end()
        whole = whole or (a == 0 and b == len(text))
        spans.append((a, b))
    parts, cursor = [], 0
    for a, b in sorted(spans):
        if a > cursor:
            parts.append(text[cursor:a])
        cursor = max(b, cursor)
    rest = ("".join(parts) + text[cursor:]).strip()
    return rest if (complete_frames is not None and whole) or any(ch.isalnum() for ch in rest) else text


def _quoted_unresolved_words(text: str, quote: str, start: float, end: float,
                             readings: Sequence[tuple[float, list[str]]]) -> str:
    """Keep a unique verbatim quote only when it does not intersect any proven visible dialogue."""
    letters, part = text_overlap.letters(text), text_overlap.letters(quote)
    first = letters.find(part)
    if not part or first < 0 or first != letters.rfind(part):
        return ""
    for line in {line for t, lines in readings if start <= t <= end for line in lines}:
        if part in line:
            return ""
        # Find even repeated visible text that could cover some of the quoted words.
        lo = max(0, first - len(line) + 1)
        hi = first + len(part) + len(line) - 1
        if line in letters[lo:hi]:
            return ""
    return ov.host_part(text, quote)


def _omit_shown(row: speaker_v8.SpeakerDecision, text: str, why: str) -> bool:
    """The screen already shows this whole cue, so no subtitle of ours is burned for it.  Only the display changes: the
    speaker the review ended on stays (one exit for the speaker; this step and the ones after it never rewrite it).
    True when the cue was not yet marked."""
    fresh = row.get("watch_display") != "omit"
    row.update(watch_display="omit", watch_original_text=text, display_why=why)
    return fresh


def _unclaimed_scrap(rest: str, answer: speaker_v8.SpeakerReview | None) -> bool:
    """What is left of a cue after the video's lines are taken out is a scrap (fewer than `unshown_min_letters`
    letters) that the review did not single out as the host's: its `host_part` is not exactly these words (926880 「或者」:
    a recogniser's garble of the video's line 「然后下一题吧」; the review claimed the whole cue, line included)."""
    letters = text_overlap.letters(rest)
    return (len(letters) < int(rules("other_voices")["unshown_min_letters"])
            and text_overlap.letters((answer or {}).get("host_part")) != letters)


def _doubt_scrap(row: speaker_v8.SpeakerDecision, text: str, rest: str) -> None:
    """A scrap nobody vouches for is neither burned as hers nor dropped: the row stays the host's with the words kept
    as undecided (`keep_screen_uncertain`, counted in PROCESS), the cue is not burned (the screen shows its lines)."""
    row.update(watch_display="omit", watch_original_text=text, display_why="剩下的零碎不足 4 字，复核没单独点名为主播",
               keep_screen_uncertain=True, screen_scrap=rest)


def _display_with_unknown_nearby(row: speaker_v8.SpeakerDecision, text: str, start: float, end: float,
                                 readings: Sequence[tuple[float, list[str]]],
                                 complete_frames: Sequence[ov.FrameReading] | None,
                                 answer: speaker_v8.SpeakerReview | None) -> bool:
    """Keep a possible host interruption and remove only the words established on this cue's own frames."""
    rest = _without_confirmed_dialogue(text, start, end, readings, complete_frames=complete_frames)
    if complete_frames is not None and not rest and text:
        return _omit_shown(row, text, "本句逐字显示在画面字幕")
    unsure = row["speaker"] == speaker_v8.GUEST_LABEL and (row.get("speaker_cpa") == "不确定" or
             (_voice_tie(row) and not row.get("speaker_cpa")))
    if unsure:
        row["keep_screen_uncertain"] = True
    if complete_frames is not None and row["speaker"] == speaker_v8.HOST and row.get("unshown"):
        # A misheard word of the video's line can survive exact matching. Use the review's verified host quote.
        quoted = text_overlap.letters((answer or {}).get("host_part"))
        if quoted and quoted == text_overlap.letters(row["unshown"]) and text_overlap.letters(rest).count(quoted) == 1:
            rest = ov.host_part(rest, quoted)
    if (row["speaker"] == speaker_v8.HOST or unsure) and rest != text:
        row.update(burned_from=text, burned_text=rest)
    return False


def _already_on_screen(fused: list[speaker_v8.SpeakerDecision], final_cues: Sequence[SrtCue],
                       frames: Sequence[ov.FrameReading],
                       answers: Mapping[int, speaker_v8.SpeakerReview] | None = None,
                       asr_dir: Path | None = None) -> list[str]:
    """A watched video that carries its own subtitles (owner 2010-05-11: what the video already shows as a subtitle is
    not written again; only the host's own words get subtitles).  This decides what is burned, never who spoke: the
    speaker is the one the review ended on and is not written here (926880: the review and the voiceprint both said
    host for a line she asked after the video's, and a fuzzy 'the words are on the screen' share handed the whole
    cue to the video; she was left without that subtitle).  A sentence is the video's only where the screen shows it
    line for line: a cue that is wholly shown is not burned (`watch_display` omit), and of a cue that holds a shown line
    and more only the rest is burned (`burned_text`, ov.without_shown).  A voice with no matching line on the screen at
    this moment stays the host's.  Sentences the owner labelled keep his label."""
    if not ov.own_subtitles(frames):
        return []
    confirmed = ov.confirmed_dialogue(frames)
    complete = ov.completely_read_cues(final_cues, frames, confirmed)
    own_frames = ov.by_cue(frames)
    moved = back = 0
    for i, row in enumerate(fused):
        row["video_subtitled"] = True
        cue = final_cues[i]
        start, end = float(cue["start_s"]), float(cue["end_s"])
        text = " ".join(plain_text_of(cue["text"]).split())
        share = ov.shown_on_screen(text, start, end, frames, _before(final_cues, i))
        row["on_screen"] = round(share, 2)
        if row.get("source") == "维护者":
            continue
        answer = (answers or {}).get(i)
        local_frames = own_frames.get(i, ())
        if (row["speaker"] == row.get("speaker_acoustic") == speaker_v8.GUEST_LABEL
                and any(ov.is_unresolved(frame) for frame in local_frames)
                and answer and answer.get("speaker") == speaker_v8.HOST and isinstance(quote := answer.get("host_part"), str)):
            part = _quoted_unresolved_words(text, quote, start, end, confirmed.get(i, ()))
            if part:
                row.update(keep_screen_uncertain=True, burned_from=text, burned_text=part)
                continue
        if (asr_dir is not None and i in complete and i+1 in complete and row["speaker"] == speaker_v8.HOST
                and fused[i+1]["speaker"] == speaker_v8.HOST
                and subtitle_continuation.displayed_ending(text, plain_text_of(final_cues[i+1]["text"]), cue,
                    final_cues[i+1], local_frames, own_frames[i+1], asr_dir, float(rules("other_voices")["screen_window_s"]))):
            moved += _omit_shown(row, text, "画内连续字幕显示全句，下一句主播评论已开始")
            continue
        if (share < 1 or i in complete) and ov.unresolved_near(start, end, frames):
            moved += _display_with_unknown_nearby(row, text, start, end, confirmed.get(i, ()),
                                                  local_frames if i in complete else None, answer)
            continue
        rest = ov.without_shown(text, start, end, frames, _before(final_cues, i))
        if row["speaker"] == speaker_v8.GUEST_LABEL:
            continue
        if row.get("unshown"):                     # words the video does not show, given to the host by the review
            back += 1
            if row["unshown"] != text:
                row.update(burned_from=text, burned_text=row["unshown"])
        elif text_overlap.letters(rest) != text_overlap.letters(text):   # lines of the video are on the screen
            if any(ch.isalnum() for ch in rest):                 # only what is left of the cue is burned
                if _unclaimed_scrap(rest, answer):
                    _doubt_scrap(row, text, rest)
                else:
                    row.update(burned_from=text, burned_text=rest)
            else:
                moved += _omit_shown(row, text, "整句都是画面字幕上的台词")
    hidden = sum(r.get("watch_display") == "omit" or (r["speaker"] == speaker_v8.GUEST_LABEL
                                                       and not r.get("keep_screen_uncertain")) for r in fused)
    shown = sum(1 for r in fused if r["speaker"] != speaker_v8.GUEST_LABEL)
    uncertain = sum(bool(r.get("keep_screen_uncertain")) for r in fused)
    return [f"被看视频自带字幕：{moved} 句整句已在画面字幕上、不另出字幕，{back} 句按内容判给主播；"
            f"判给主播 {shown} 句、画面和说话人均未决 {uncertain} 句，不出字幕的视频台词共 {hidden} 句"]
