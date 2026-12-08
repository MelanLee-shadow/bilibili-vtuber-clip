"""The clip's chat on the clip's clock (`danmaku/lines.json`, step 3's product), read in one place.

Selection reads the recording's chat as `danmaku_evidence.DanmakuItem`s, drops what is not a viewer saying something
(`discover_select.counted`: platform 口令, song calls and name chants) and hands the model one line of what the chat said
(`danmaku_evidence.burst_hint_lines`).  The title reading is given the same line over the clip's own span, so it reads
the chat as selection does: `items` turns the file's typed comments into the same `DanmakuItem`s, `reading_block` is
`burst_hint_lines` over the clip.  `rows` is the one read of the file: the spelling pool (`texts`) and the clock-ordered
comments (`timed`) are built on it.

The chat is a signal of what viewers found worth saying at that second (owner 2010-05-27: densest chat is a probable
highlight, neither sufficient nor necessary), not a source of words: a title or cover quotes the final subtitles only,
and a chat line used anywhere says it is the chat's (`READING_HEAD`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.autoslice.danmaku_evidence import DanmakuBurst, DanmakuItem, burst_hint_lines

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
