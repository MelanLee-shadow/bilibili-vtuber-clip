"""The clip's chat on the clip's clock (`danmaku/lines.json`, step 3's product), read in one place.

Selection reads the recording's chat as `danmaku_evidence.DanmakuItem`s, drops what is not a viewer saying something
(`discover_select.counted`: platform 口令, song calls and name chants) and hands the model one line of what the chat said
(`danmaku_evidence.burst_hint_lines`).  The title reading is given the same line over the clip's own span, so it reads
the chat as selection does: `items` turns the file's typed comments into the same `DanmakuItem`s, `reading_block` is
`burst_hint_lines` over the clip.  `rows` is the one read of the file: the spelling pool (`texts`) and the clock-ordered
comments (`timed`) are built on it.

The chat is a signal of what viewers found worth saying at that second (owner densest chat is a probable
highlight, neither sufficient nor necessary), not a source of words: a title or cover quotes the final subtitles only,
and a chat line used anywhere says it is the chat's (`READING_HEAD`)."""

from __future__ import annotations

import json
from pathlib import Path
from collections.abc import Mapping, Sequence
from typing import Any

from src.autoslice.danmaku_evidence import DanmakuBurst, DanmakuItem, burst_hint_lines

from . import text_overlap
import math
from ..text.chat_read_aloud_match import in_chat_time_window, is_screen_clock
from .recorder_events import evidence_texts

LINES_FILE = "danmaku/lines.json"
CHAT_SAMPLES = 60       # distinct lines shown: a guard against flooding the prompt (about 1.5k tokens of a 16k reading), not a service limit
READING_HEAD = ("本片同一时段的录制弹幕（时间和字幕同一个时钟；观众看到这一下时刷的话，条数多、刷同一个梗是看点的线索，"
                "但不是充分也不是必要条件；弹幕不是字幕：事实以字幕为准，landings 的 quote 只抄字幕里的原话，"
                "要用弹幕的话只写进 why 并写明是弹幕说的）：")


def rows(clip_dir: Path) -> list[dict[str, Any]]:
    """The file's rows ([] when the step wrote none or it cannot be read)."""
    path = clip_dir / LINES_FILE
    try:
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    except (OSError, ValueError):
        return []
    return [r for r in loaded if isinstance(r, dict)] if isinstance(loaded, list) else []


def senders(clip_dir: Path) -> list[str]:
    """The names of whoever sent a record the file keeps with its sender (an SC, a gift, a guard purchase), each once,
    whitespace written as single spaces.  An ordinary comment is kept without its sender's name, so it adds none."""
    return list(dict.fromkeys(" ".join(str(r["sender"]).split()) for r in rows(clip_dir) if str(r.get("sender") or "").strip()))


def texts(clip_dir: Path) -> list[str]:
    """Chat text, senders and gift names: the written sources a spelling may come from (e05 §5.4)."""
    try:
        return [text for row in rows(clip_dir) for text in evidence_texts(row)]    # type: ignore[arg-type]
    except (AttributeError, KeyError, TypeError):
        return []


def timed(clip_dir: Path) -> list[tuple[float, str]]:
    """The comments (and SC words) as (second on the clip's clock, text)."""
    try:
        return [(float(r["t_s"]), str(r["text"])) for r in rows(clip_dir) if r.get("text")]
    except (KeyError, TypeError, ValueError):
        return []


def items(clip_dir: Path) -> list[DanmakuItem]:
    """The viewers' typed comments during the clip as selection's `DanmakuItem`s (offset on the clip's clock), in time
    order, with what selection does not count left out (`discover_select.counted`).  The comments before the cut are
    the lead-in's, not this clip's."""
    from .discover_select import counted

    found = [DanmakuItem(offset_ms=round(float(r["t_s"]) * 1000), text=str(r["text"]).strip())
             for r in rows(clip_dir) if r.get("type") is None and str(r.get("text") or "").strip()
             and isinstance(r.get("t_s"), int | float) and r["t_s"] >= 0]
    return sorted((i for i in found if counted(i)), key=lambda i: i.offset_ms)


def reading_block(clip_dir: Path) -> str:
    """What the chat said during the clip, for a reading prompt: selection's hint line over the whole clip (the most
    repeated lines with their counts, then the distinct lines in time order, `CHAT_SAMPLES` at most); "" when there is none."""
    chat = items(clip_dir)
    if not chat:
        return ""
    end = chat[-1].offset_ms + 1
    label, _burst, line = burst_hint_lines(chat, [DanmakuBurst(0, end, len(chat), ())], after_ms=0,
                                           samples=CHAT_SAMPLES)[0]
    return f"{READING_HEAD}\n{line[len(label) + 1:]}"


READ_ALOUD_HEAD = (
    "本片字幕中主播念读观众留言的核实归属（机械对齐弹幕/SC原记录，留言发送时间均早于念读句起点："
    "字面说话人标主播是她出声念出，话本身的发送者是观众 SC 或普通弹幕）："
)


def read_aloud_records(
    clip_dir: Path,
    cues: Sequence[Any],
    *,
    chat_rows: Sequence[Mapping[str, Any]] | None = None,
) -> dict[int, Mapping[str, Any]]:
    """Return `{1-based cue_no: matched_chat_record}` for cues where the host reads a prior viewer SC/comment aloud.
    Enforces:
    - causal timestamp `row['t_s'] <= cue['start_s']` (blocks viewer echo repeats after she spoke);
    - non-spam (<3 distinct senders/timestamps repeating the identical plain comment);
    - minimum length >= 6 alnum chars for plain comments (matching `read_aloud_copy.MIN_SPAN`) and >= 4 for SCs
      (plus adjacent >= 4-char cues reading another piece of the same SC)."""
    if not cues:
        return {}
    raw_rows = list(chat_rows) if chat_rows is not None else rows(clip_dir)
    valid_rows = [r for r in raw_rows if str(r.get("text") or "").strip()]
    if not valid_rows:
        return {}
    from . import read_aloud_copy, writing_canon

    senders_by_text: dict[str, set[str]] = {}
    for r in valid_rows:
        if r.get("type") != "sc":
            key = text_overlap.key(str(r.get("text") or ""))
            if key:
                senders_by_text.setdefault(key, set()).add(str(r.get("sender") or r.get("t_s") or ""))
    filtered_rows = [
        r for r in valid_rows
        if r.get("type") == "sc" or len(senders_by_text.get(text_overlap.key(str(r.get("text") or "")), ())) < 3
    ]
    if not filtered_rows:
        return {}

    plain = [
        {"text": writing_canon.join_lines(str(c["text"])), "start_s": c["start_s"], "end_s": c["end_s"]}
        for c in cues
    ]
    heard = read_aloud_copy.heard_over(clip_dir, plain) if clip_dir.is_dir() else []
    pure: dict[int, Mapping[str, Any]] = {}
    for n, p_cue in enumerate(plain, 1):
        start_s, end_s = float(str(p_cue["start_s"])), float(str(p_cue["end_s"]))
        prior_rows: list[Mapping[str, Any]] = []
        orig_by_id: dict[int, Mapping[str, Any]] = {}
        for r in filtered_rows:
            if not (in_chat_time_window(r, start_s, end_s, lookback_s=math.inf) if is_screen_clock(r)
                    else float(str(r.get("t_s") or 0.0)) <= start_s):
                continue
            nr = {**r, "type": None} if r.get("type") in ("comment", "danmaku") else r
            orig_by_id[id(nr)] = r
            prior_rows.append(nr)
        hit = read_aloud_copy.read_records([p_cue], prior_rows, [heard[n - 1]] if n <= len(heard) else ()).get(1)
        if hit is None:
            continue
        hit = orig_by_id.get(id(hit), hit)
        cue_norm = text_overlap.key(str(p_cue["text"]))
        min_len = 4 if hit.get("type") == "sc" else 6
        span = read_aloud_copy.reading(str(p_cue["text"]), str(hit["text"]))
        read_len = (span[1] - span[0]) if span else 0
        if cue_norm and len(cue_norm) >= min_len and (read_len * 4 >= len(cue_norm) * 3 or cue_norm in text_overlap.key(str(hit["text"]))):
            pure[n] = hit

    for idx in range(1, len(plain) + 1):
        if idx in pure:
            continue
        c_norm = text_overlap.key(str(plain[idx - 1]["text"]))
        if len(c_norm) < 4:
            continue
        start_s = float(str(plain[idx - 1]["start_s"]))
        for nb in (idx - 1, idx + 1):
            rec = pure.get(nb)
            if (rec is not None and rec.get("type") == "sc"
                    and (in_chat_time_window(rec, start_s, float(str(plain[idx - 1]["end_s"])), lookback_s=math.inf) if is_screen_clock(rec)
                         else float(str(rec.get("t_s") or 0.0)) <= start_s)
                    and c_norm in text_overlap.key(str(rec["text"]))):
                pure[idx] = rec
                break
    return pure


def read_aloud_notes(clip_dir: Path, cues: list[Any] | tuple[Any, ...]) -> list[str]:
    pure = read_aloud_records(clip_dir, cues)
    out: list[str] = []
    for n in sorted(pure):
        rec = pure[n]
        kind = "SC" if rec.get("type") == "sc" else "弹幕"
        sender = " ".join(str(rec.get("sender") or "").split())
        tag = f"{kind}（发送者：{sender}）" if kind == "SC" and sender else kind
        rec_txt = " ".join(str(rec["text"]).split())
        out.append(f"- 字幕第 {n} 句是主播念出观众{tag}：「{rec_txt}」")
    return out


def read_aloud_block(clip_dir: Path, cues: list[Any] | tuple[Any, ...]) -> str:
    notes = read_aloud_notes(clip_dir, cues)
    return f"{READ_ALOUD_HEAD}\n" + "\n".join(notes) if notes else ""
