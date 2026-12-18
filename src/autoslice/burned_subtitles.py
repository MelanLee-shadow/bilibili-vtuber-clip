"""Which lines of speaker.srt are burned into the picture, and with which words: the one definition the burn step
(manual_lane.step5_burn) burns by and the finished-media check A3 (review_package_ass_audit) expects from.

When the watched video carries its own subtitles (step 4's decision.json: `video_subtitled`), the video's lines are
left out, and parts already displayed can be left out of a retained line. A `shortened_cues` entry is bound to the
original cue order, interval, speaker and text. Older packages can still carry the text-only host rule (`shortened`).
The package's `cues` record where the burn step placed the selected text on the clock."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any, TypeVar

Cue = TypeVar("Cue", bound=Mapping[str, Any])
WATCH_MODE = "other_voices_video"
_QUOTE_PAIRS = dict(zip("「『“‘（《([", "」』”’）》)]", strict=True))
_EMPTY_QUOTES = re.compile(r"[「『“‘（《(\[\"][\s，。！？、；：,.!?;:…]*[」』”’）》)\]\"]")
_OPEN_QUOTE_PUNCT = re.compile(r"([「『“‘（《(\[])[，。！？、；：,.!?;:\s]+")
_SPACE_BEFORE_MARK = re.compile(r"\s+([，。！？、；：,.!?;:…])")
_MARK_UNIT = r"(?:…+|[，。！？、；：,.!?;:])"
_MARK_RUN = re.compile(rf"({_MARK_UNIT})(?:\s*{_MARK_UNIT})+")


def _letters(text: object) -> str:
    return "".join(ch for ch in str(text) if ch.isalnum())


def _strip_screen_subtitles(words: str, screen_subtitles: Sequence[str]) -> str:
    """Strip contiguous 2+ character runs matching `screen_subtitles` from a Step-9-edited cue."""
    pos = [i for i, ch in enumerate(words) if ch.isalnum()]
    text = "".join(words[i] for i in pos)
    if not text:
        return words
    gone = [False] * len(text)
    for raw in screen_subtitles:
        for ln in str(raw).splitlines():
            cleaned = " ".join(p for p in ln.split() if not p.startswith("*")) if "*" in ln else ln
            sub = _letters(cleaned)
            if len(sub) < 2:
                continue
            for m in SequenceMatcher(None, text, sub, autojunk=False).get_matching_blocks():
                if m.size >= 2:
                    gone[m.a : m.a + m.size] = [True] * m.size
    if not any(gone):
        return words
    for k in range(len(text)):
        if gone[k]:
            continue
        left_glued = k > 0 and pos[k] == pos[k - 1] + 1
        right_glued = k + 1 < len(text) and pos[k + 1] == pos[k] + 1
        if ((not left_glued or gone[k - 1])
                and (not right_glued or gone[k + 1])
                and ((left_glued and gone[k - 1]) or (right_glued and gone[k + 1]))):
            gone[k] = True
    if all(gone):
        return ""
    out, at = [], 0
    for ch in words:
        if ch.isalnum():
            if not gone[at]:
                out.append(ch)
            at += 1
        else:
            out.append(ch)
    left = _EMPTY_QUOTES.sub("", "".join(out))
    while left and not left[0].isalnum():
        if (close := _QUOTE_PAIRS.get(left[0])) and close in left[1:]:
            break
        left = left[1:]
    left = _OPEN_QUOTE_PUNCT.sub(r"\1", left)
    left = _SPACE_BEFORE_MARK.sub(r"\1", left)
    left = " ".join(_MARK_RUN.sub(r"\1", left).split())
    return left if any(ch.isalnum() for ch in left) else ""


def uses_burned_cues(rule: Mapping[str, Any]) -> bool:
    return bool(rule.get("video_subtitled") or rule.get("watch_projection"))


def _legacy_watch_row(row: Mapping[str, Any], video_subtitled: bool) -> str:
    if row.get("source") == "维护者":
        return "owner_legacy" if video_subtitled else "owner"
    if (row.get("keep_screen_uncertain") and row.get("burned_text")
            and row.get("speaker_cpa") and row.get("speaker_cpa") != row.get("speaker")
            and row.get("speaker_cpa") != "不确定" and row.get("speaker") == row.get("speaker_acoustic")):
        return "legacy_quote"
    if row.get("keep_screen_uncertain"):
        return "default"
    if row.get("speaker_how") in ("本句逐字显示在画面字幕", "画内连续字幕显示全句，下一句主播评论已开始"):
        return "omit"
    if video_subtitled:
        return "legacy_subtitled"
    if row.get("speaker_cpa") == "不确定":
        return "default"
    return "legacy"


def burn_rule(decision: Mapping[str, Any], *, project_legacy_watch: bool = True) -> dict[str, Any]:
    """What step 4 decided that the burn reads: whether the video shows its own subtitles, and the shortened lines."""
    keep, shortened, bound, watch = [], {}, [], []
    rows = decision.get("cues") or ()
    video_subtitled = bool(decision.get("video_subtitled"))
    project_watch = (project_legacy_watch and decision.get("mode") == WATCH_MODE
                     or any(row.get("watch_display") for row in rows))
    for index, row in enumerate(rows):
        if project_watch and {"start_ms", "end_ms", "speaker"} <= row.keys():
            w_entry: dict[str, Any] = {
                "cue_index": index,
                "start_ms": row["start_ms"],
                "end_ms": row["end_ms"],
                "speaker": row["speaker"],
                "action": row.get("watch_display") or _legacy_watch_row(row, video_subtitled),
                "original_text": row.get("watch_original_text"),
                "reviewed_speaker": row.get("speaker_cpa"),
            }
            if isinstance(subs := row.get("screen_subtitles"), list) and subs:
                w_entry["screen_subtitles"] = list(subs)
            watch.append(w_entry)
        if row.get("keep_screen_uncertain"):
            keep.append([int(row["start_ms"]), int(row["end_ms"])])
        if not row.get("burned_text"):
            continue
        if "start_ms" in row and "end_ms" in row and row.get("speaker"):
            bound.append({"cue_index": index,
                          **{k: row[k] for k in ("start_ms", "end_ms", "speaker", "burned_from", "burned_text")}})
        else:
            shortened[str(row["burned_from"])] = str(row["burned_text"])   # old decisions without cue identity
    return {"video_subtitled": video_subtitled, "shortened": shortened,
            **({"uncertain_intervals_ms": keep} if keep else {}), **({"shortened_cues": bound} if bound else {}),
            **({"watch_projection": watch} if project_watch else {})}


def _matches(row: Mapping[str, Any], span: tuple[int, int], text: str, original: str) -> bool:
    label = f"[{row['speaker']}] "
    return (span == (row["start_ms"], row["end_ms"]) and text.startswith(label)
            and (not row.get(original) or text.removeprefix(label) == row[original]))


def _matches_watch_slot(row: Mapping[str, Any], span: tuple[int, int], text: str) -> bool:
    """Match a step-4 watch_projection row by timestamp and speaker label even after step-9 text edits."""
    return span == (row["start_ms"], row["end_ms"]) and text.startswith(f"[{row['speaker']}] ")


def _watched_text(row: Mapping[str, Any] | None, text: str, replacement: str,
                  span: tuple[int, int], *, host: str, guest: str,
                  video_subtitled: bool = False) -> str | None:
    is_guest = text.startswith(f"[{guest}] ")
    if not row or not (_matches(row, span, text, "original_text") or _matches_watch_slot(row, span, text)):
        return replacement.removeprefix(f"[{guest}] ") if is_guest else replacement
    action = row["action"]
    label = f"[{row['speaker']}] "
    words = replacement.removeprefix(label)
    if action == "omit" or action in ("owner_legacy", "legacy_subtitled") and is_guest:
        return None
    stripped = False
    raw_words = text.removeprefix(label)
    if (video_subtitled
            and row.get("original_text") is not None
            and raw_words != row["original_text"]
            and row.get("screen_subtitles")):
        words = _strip_screen_subtitles(" ".join(words.split()), row["screen_subtitles"])
        if not words:
            return None
        stripped = True
    if action == "host" or (action == "legacy_quote" and is_guest and row.get("reviewed_speaker") == host):
        return f"[{host}] {words}"
    if action in ("default", "legacy_quote"):
        return words
    if action == "legacy" and is_guest:
        return words
    return f"{label}{words}" if stripped else replacement


def burned_selection(cues: Sequence[Cue], rule: Mapping[str, Any], *, host: str, guest: str) -> list[dict[str, Any]]:
    """The cues that are burned, in order, each with the text it is burned with (times as given)."""
    if not uses_burned_cues(rule):
        return [dict(c) for c in cues]
    partly = {f"[{host}] {k}": f"[{host}] {v}" for k, v in (rule.get("shortened") or {}).items()}
    short_rows = list(rule.get("shortened_cues") or ())
    partly_at = {d["cue_index"]: d for d in short_rows}
    keep = rule.get("uncertain_intervals_ms") or ()
    watch_rows = list(rule.get("watch_projection") or ())
    watch = {r["cue_index"]: r for r in watch_rows}
    video_subtitled = bool(rule.get("video_subtitled"))
    last_short, last_watch = -1, -1
    out = []
    for index, cue in enumerate(cues):
        text = " ".join(str(cue["text"]).split())
        guest_line = str(cue["text"]).startswith(f"[{guest}]")
        if guest_line and not keep and not watch:
            continue
        replacement = partly.get(text, cue["text"])
        if (guest_line or short_rows or watch) and "start_s" in cue and "end_s" in cue:
            a, b = round(float(cue["start_s"]) * 1000), round(float(cue["end_s"]) * 1000)
            if not watch and guest_line and not any(start < b and a < end for start, end in keep):
                continue
            bound = partly_at.get(index)
            if not (bound and bound["cue_index"] > last_short and _matches(bound, (a, b), text, "burned_from")):
                bound = next((d for d in short_rows if d["cue_index"] > max(index, last_short)
                              and _matches(d, (a, b), text, "burned_from")), None)
            if bound is not None:
                last_short = bound["cue_index"]
                replacement = f"[{bound['speaker']}] {bound['burned_text']}"
            if watch:
                w_row = watch.get(index)
                if not (w_row and w_row["cue_index"] > last_watch
                        and (_matches(w_row, (a, b), text, "original_text")
                             or _matches_watch_slot(w_row, (a, b), text))):
                    w_row = next(
                        (r for r in watch_rows if r["cue_index"] > max(index, last_watch)
                         and (_matches(r, (a, b), text, "original_text")
                              or _matches_watch_slot(r, (a, b), text))),
                        None,
                    )
                if w_row is not None:
                    last_watch = w_row["cue_index"]
                replacement = _watched_text(
                    w_row, text, replacement, (a, b),
                    host=host, guest=guest, video_subtitled=video_subtitled,
                )
                if replacement is None:
                    continue
        out.append(dict(cue, text=replacement))
    return out
