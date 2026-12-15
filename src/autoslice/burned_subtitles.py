"""Which lines of speaker.srt are burned into the picture, and with which words: the one definition the burn step
(manual_lane.step5_burn) burns by and the finished-media check A3 (review_package_ass_audit) expects from.

When the watched video carries its own subtitles (step 4's decision.json: `video_subtitled`), the video's lines are
left out, and parts already displayed can be left out of a retained line. A `shortened_cues` entry is bound to the
original cue order, interval, speaker and text. Older packages can still carry the text-only host rule (`shortened`).
The package's `cues` record where the burn step placed the selected text on the clock."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, TypeVar

Cue = TypeVar("Cue", bound=Mapping[str, Any])
WATCH_MODE = "other_voices_video"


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
            watch.append({"cue_index": index, "start_ms": row["start_ms"], "end_ms": row["end_ms"],
                          "speaker": row["speaker"], "action": row.get("watch_display") or _legacy_watch_row(row, video_subtitled),
                          "original_text": row.get("watch_original_text"), "reviewed_speaker": row.get("speaker_cpa")})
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
                  span: tuple[int, int], *, host: str, guest: str) -> str | None:
    is_guest = text.startswith(f"[{guest}] ")
    if not row or not (_matches(row, span, text, "original_text") or (is_guest and _matches_watch_slot(row, span, text))):
        return replacement.removeprefix(f"[{guest}] ") if is_guest else replacement
    action = row["action"]
    label = f"[{row['speaker']}] "
    words = replacement.removeprefix(label)
    if action == "omit" or action in ("owner_legacy", "legacy_subtitled") and is_guest:
        return None
    if action == "host" or (action == "legacy_quote" and is_guest and row.get("reviewed_speaker") == host):
        return f"[{host}] {words}"
    if action in ("default", "legacy_quote"):
        return words
    if action == "legacy" and is_guest:
        return words
    return replacement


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
                             or (guest_line and _matches_watch_slot(w_row, (a, b), text)))):
                    w_row = next(
                        (r for r in watch_rows if r["cue_index"] > max(index, last_watch)
                         and (_matches(r, (a, b), text, "original_text")
                              or (guest_line and _matches_watch_slot(r, (a, b), text)))),
                        None,
                    )
                if w_row is not None:
                    last_watch = w_row["cue_index"]
                replacement = _watched_text(w_row, text, replacement, (a, b), host=host, guest=guest)
                if replacement is None:
                    continue
        out.append(dict(cue, text=replacement))
    return out
