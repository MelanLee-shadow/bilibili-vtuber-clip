"""Separate watched-video attribution from the channel's subtitle display choice."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from . import speaker_v8, step4_other_voices as ov, text_overlap
from .config import SpeakerPeople, participant_names
from .lane_rules import rules
from .screen_subtitle_display import _quoted_unresolved_words, _voice_tie, plain_text_of
from .srt_text import SrtCue

SCREEN_EVIDENCE = "画面字幕"
MEDIA_EVIDENCE = "画内角色对白"


def confirmed_solo(session: SpeakerPeople) -> bool:
    from .step_io import linked_session

    return (
        len(session.get("participants") or []) == 1
        and participant_names(session, visual=True) == [speaker_v8.HOST]
        and not linked_session(session)
    )


def adopt_video(row: speaker_v8.SpeakerDecision, answer: speaker_v8.SpeakerReview | None, text: str,
                 frames: Sequence[ov.FrameReading]) -> speaker_v8.AdoptedSpeaker:
    """The label the review leaves on one cue: v8's label stands unless the review is unsure (guest colour; the host
    when the cue holds words the screen subtitles do not show: no strong evidence for the video), the
    voiceprint ties (then the review decides), or the review overturns it with evidence the code can check: a screen
    subtitle quoted from this cue's frames (for the guest only), or explicit content evidence."""
    current = str(row["speaker"])
    if answer is None:
        return {"speaker": current, "how": "CPA 未答，按声音证据"}
    said = str(answer.get("speaker") or "").strip()
    if said == "不确定":
        if row.get("unshown"):    # heard, and the screen does not show it: only strong evidence takes it from the host
            return {"speaker": speaker_v8.HOST, "how": "拿不准，画面字幕里没有，默认主播"}
        return {"speaker": speaker_v8.GUEST_LABEL, "how": "拿不准，按嘉宾色"}
    if said not in (speaker_v8.HOST, speaker_v8.GUEST_LABEL):
        return {"speaker": current, "how": "CPA 答案无效，按声音证据"}
    if _voice_tie(row):   # v8's label here is a coin toss, so the reading decides, whatever it equals
        if said == speaker_v8.GUEST_LABEL and (left := _beyond_quote(row, answer, frames)):
            return {"speaker": speaker_v8.HOST, "how": "复核引的画面字幕没盖住这几个字，按默认主播", "unshown": left}
        return {"speaker": said, "how": "画面字幕里没有，按内容" if row.get("unshown") else "声纹打平，按画面字幕与语境"}
    if said == current:
        return {"speaker": current, "how": "与声音证据一致"}
    if str(answer.get("evidence") or "").strip() == SCREEN_EVIDENCE:
        if said != speaker_v8.GUEST_LABEL:
            why = "画面字幕只能证明这句来自被看视频，不能证明是主播"
        elif not ov.quote_in_readings(str(answer.get("quote") or ""), frames):
            why = "摘抄的画面字幕不在本句取到的帧里"
        else:
            return {"speaker": said, "how": "画面字幕"}
    else:
        why = speaker_v8.content_evidence(answer, text)
        if not why:
            return {"speaker": said, "how": "内容证据"}
    return {"speaker": current, "how": "按声音证据", "refused": why}


def _beyond_quote(row: speaker_v8.SpeakerDecision, answer: speaker_v8.SpeakerReview,
                  frames: Sequence[ov.FrameReading]) -> str:
    """The words of a cue that the review's guest verdict, a screen subtitle it quotes, does not reach: the cue's
    unshown words that no line read from this cue's frames holds (the quoted line is one of them), at any time and
    under the recogniser's spelling.  The screen does not hold them, so they keep the default of a sentence the screen
    does not hold, the host's (926880: 「虽然是异性，但只能是朋友」 in front of the quoted 「怎么感觉你俩一股茶味呢」; the
    front half of 1542160 「这些嗑……不嗑甜甜甜的人」 is read in an earlier frame, so the review's verdict stands).
    Digits are not counted: the recogniser writes 「20」 where the video writes 「二十」.  Empty when the verdict covers
    them, or fewer than `unshown_min_letters` letters are left (a scrap is a doubt, not a verdict: `_doubt_scrap`)."""
    if str(answer.get("evidence") or "").strip() != SCREEN_EVIDENCE or not row.get("unshown"):
        return ""
    lines = [str(f.get("video_subtitle") or "") for f in frames if f["ok"]]
    left = ov.without_lines(str(row["unshown"]), [line for line in lines if line])
    return left if sum(ch.isalnum() and not ch.isdigit() for ch in left) >= int(rules("other_voices")["unshown_min_letters"]) else ""


def _media_claim(answer: speaker_v8.SpeakerReview, text: str, acoustic: str | None) -> bool:
    if answer.get("speaker") != speaker_v8.GUEST_LABEL:
        return False
    if not speaker_v8.content_evidence(answer, text):
        return True
    if acoustic == speaker_v8.GUEST_LABEL and answer.get("evidence") == MEDIA_EVIDENCE:
        quote = text_overlap.letters(answer.get("quote") or "")
        return len(quote) >= 2 and text_overlap.letters(text).count(quote) == 1
    return False


def _quoted_caption(answer: speaker_v8.SpeakerReview, text: str, frames: Sequence[ov.FrameReading]) -> bool:
    if answer.get("speaker") != speaker_v8.GUEST_LABEL or answer.get("evidence") != SCREEN_EVIDENCE:
        return False
    quote = text_overlap.letters(answer.get("quote") or "")
    if not quote:
        return False
    letters = text_overlap.letters(text)
    for frame in frames:
        if not (frame["ok"] and frame.get("video_playing")):
            continue
        raw = str(frame.get("video_subtitle") or "")
        lines = [text_overlap.letters(line) for line in raw.split()
                 if not line.startswith("*")]
        lines.extend(text_overlap.letters(region["text"]) for region in frame.get("subtitle_regions", ()))
        if "*" not in raw:
            lines.append(text_overlap.letters(raw))
        if quote in lines and (quote == letters or answer.get("caption_scope") == "整句"):
            return True
    return False


def no_caption_on_screen(frame: ov.FrameReading) -> bool:
    """This frame shows no subtitle for the voice: the watched video is on it with no dialogue subtitle (verified), or
    no watched video is on it at all (a played song or recording with nothing to read: nothing on the screen can
    subtitle it).  An unreadable or unresolved frame is neither."""
    return ov.verified_no_caption(frame) or bool(frame["ok"] and frame.get("video_playing") is False
                                                 and not ov.is_unresolved(frame))


def _other_than_host(row: speaker_v8.SpeakerDecision, answer: speaker_v8.SpeakerReview) -> bool:
    """The voiceprint (clear, not a tie or a voice mixed with the host's) and the review both give the cue to someone
    other than the host.  维护者: a voice in the clip that is not hers is a guest's unless the screen subtitles
    it; a played song has no 'in-picture character dialogue' to quote, and its voiceprint is the evidence."""
    return (row["speaker"] == answer.get("speaker") == row.get("speaker_acoustic") == speaker_v8.GUEST_LABEL
            and not _voice_tie(row))


def _display_choice(row: speaker_v8.SpeakerDecision, answer: speaker_v8.SpeakerReview, text: str, *,
                    media: bool, missing: bool, originally_hidden: bool) -> tuple[str, str]:
    if media or _other_than_host(row, answer):
        return ("guest" if missing else "omit" if originally_hidden else "default"), "source_media"
    if originally_hidden:
        return "omit", "unknown"
    if row["speaker"] == speaker_v8.HOST and row.get("speaker_cpa") not in (speaker_v8.GUEST_LABEL, "不确定"):
        audio_host = row.get("speaker_acoustic") == speaker_v8.HOST
        if (audio_host and (row.get("speaker_cpa") == speaker_v8.HOST or not _voice_tie(row))
                or not speaker_v8.content_evidence(answer, text)):
            return "host", "host"
    return "default", "unknown"


def apply_watch_display(rows: Sequence[speaker_v8.SpeakerDecision], cues: Sequence[SrtCue],
                        frames: Sequence[ov.FrameReading], answers: Mapping[int, speaker_v8.SpeakerReview]) -> None:
    """Finalize display for one confirmed human watching a video, leaving the evidence in the row."""
    confirmed = ov.confirmed_dialogue(frames)
    video_subtitled = ov.own_subtitles(frames)
    # a watched video that carries its own subtitles: a frame that read "no video playing" may be a misread of it, so only
    # a verified caption-less video frame counts as absence there (a played song with no video is the other case)
    absent = ov.verified_no_caption if video_subtitled else no_caption_on_screen
    complete = ov.completely_read_cues(cues, frames, confirmed, extra_absence=absent)
    by_cue = ov.by_cue(frames)
    for i, (row, cue) in enumerate(zip(rows, cues, strict=True)):
        if row.get("source") == "维护者":
            continue
        text = " ".join(plain_text_of(cue["text"]).split())
        start, end = float(cue["start_s"]), float(cue["end_s"])
        answer = answers.get(i, {})
        acoustic = row.get("speaker_acoustic")
        local_frames = by_cue.get(i, ())
        covered = _quoted_caption(answer, text, local_frames)
        media = _media_claim(answer, text, acoustic)
        original_hidden = video_subtitled and row["speaker"] == speaker_v8.GUEST_LABEL and not row.get("keep_screen_uncertain")
        if covered or row.get("watch_display") == "omit":      # omit: step 4's screen check (_already_on_screen)
            row.update(watch_speech_source="source_media" if covered or media else "unknown",
                       watch_display="omit", watch_original_text=text)
            continue
        allowed_ev = ("语境", "自称", "只能出自一方", "画面字幕", "声音") if any(f.get("synced_lyrics") for f in local_frames) else ("语境", "自称", "只能出自一方")
        host_claim = answer.get("speaker") == speaker_v8.HOST and answer.get("evidence") in allowed_ev
        guest_mixed_claim = (
            video_subtitled
            and answer.get("speaker") == speaker_v8.GUEST_LABEL
            and answer.get("evidence") == SCREEN_EVIDENCE
            and answer.get("caption_scope") != "整句"
        )
        if ((host_claim or guest_mixed_claim)
                and str(answer.get("reason") or "").strip()
                and isinstance(quote := answer.get("host_part"), str)
                and quote.strip()):
            part = _quoted_unresolved_words(text, quote, start, end, confirmed.get(i, ()))
            if part and guest_mixed_claim:
                screen_lines = [
                    *(row.get("screen_subtitles") or ()),
                    *(str(f.get("video_subtitle") or "") for f in local_frames if f["ok"] and f.get("video_playing")),
                    *str(answer.get("quote") or "").splitlines(),
                ]
                if (text_overlap.letters(ov.without_lines(part, screen_lines)) != text_overlap.letters(part)
                        or text_overlap.letters(part) == text_overlap.letters(text)):
                    part = ""
            if part:
                row.update(speaker=speaker_v8.HOST, speaker_how="复核逐字确认主播插话", watch_speech_source="host",
                           watch_display="host", watch_original_text=text, burned_from=text, burned_text=part)
                row.pop("keep_screen_uncertain", None)
                continue
        missing = i in complete and all(absent(f) for f in local_frames)
        display, speech = _display_choice(row, answer, text, media=media, missing=missing, originally_hidden=original_hidden)
        if row.get("speaker_how") == "拿不准，按嘉宾色":
            row["speaker_how"] = "拿不准，按本句显示证据处理"
        row.update(watch_speech_source=speech, watch_display=display, watch_original_text=text)
