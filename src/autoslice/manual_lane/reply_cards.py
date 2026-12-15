"""Bind anonymous viewer quotes to the host track. Only the source row supplies display text."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from src.autoslice.text.chat_read_aloud_match import chat_end_s, in_chat_time_window, is_screen_clock

from . import channel, chat_window, read_aloud_copy, speaker_v8, text_overlap
from .evidence_attach import DANMAKU_BEFORE_S
from .recorder_events import event_lookback_s

LINKS = "subs/reply_links.json"


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _source(row):
    if not isinstance(row, dict) or not _number(row.get("t_s")):
        return None
    if row.get("type") not in (None, "", "comment", "danmaku", "sc"):
        return None
    text = row.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 180 or not text_overlap.key(text):
        return None
    # Never promote a sender line, inline handle, escape or a raw OCR header to the picture.
    sender = str(row.get("sender") or "").strip()
    if (sender and sender in text) or any(c in text for c in "@＠{}\\") or not text.isprintable():
        return None
    if is_screen_clock(row) and not sender and (":" in text or "：" in text):
        return None
    return row["t_s"], text


def agent_links(answers, bcut, events):
    """Keep only references this writer actually saw. No free-form display copy."""
    requested = [
        a
        for a in answers
        if a.get("reply_to")
        and not a.get("drop")
        and a.get("confidence") == "高"
        and a.get("state") != "UNRESOLVED"
    ]
    if not requested:
        return []
    seen = set()
    for event in events:
        req = event.get("request")
        if event.get("event") != "tool_result" or not isinstance(req, dict) or req.get("tool") != "danmaku":
            continue
        data = event.get("result")
        rows = data.get("rows") if isinstance(data, dict) else data
        if isinstance(rows, list):
            seen.update(filter(None, map(_source, rows)))
    sources = {f"d{int(c['id']):03d}": c for c in bcut}
    links = []
    for a in requested:
        ref = _source(a["reply_to"])
        cue = sources.get(a["id"])
        if ref in seen and cue:
            links.append(
                {
                    "t_s": ref[0],
                    "text": ref[1],
                    "spoken": a["final_text"],
                    "start_s": cue["start_s"],
                    "end_s": cue["end_s"],
                }
            )
    return links


def agreed_links(answers, bcut, drafts):
    """Check each independent lookup against its own trace, then the accepted wording."""
    kept = {
        a["id"]: text_overlap.key(a["final_text"])
        for a in answers
        if not a.get("drop") and a.get("confidence") == "高" and a.get("state") != "UNRESOLVED"
    }
    links = []
    for agent, rows in drafts:
        same = [r for r in rows if kept.get(r["id"]) == text_overlap.key(r["final_text"])]
        for link in agent_links(same, bcut, agent.trace["events"]):
            if link not in links:
                links.append(link)
    return links


def save_agreed(lead, answers, drafts):
    links = agreed_links(answers, lead.bcut, drafts or [(lead, answers)])
    return write_links(lead.ctx.clip_dir, links)


def _available(row, cue, delay):
    # A later viewer echo is never a source, even inside the OCR pairing tolerance.
    start, end = cue["start_s"], cue["end_s"]
    lookback = event_lookback_s("sc") if row.get("type") == "sc" else DANMAKU_BEFORE_S
    if row["t_s"] > start - (0 if is_screen_clock(row) else delay):
        return False
    return in_chat_time_window(row, start, end, lookback_s=lookback)


def _same_spoken(spoken: str, cue_text: str) -> bool:
    ck = text_overlap.key(cue_text)
    if not ck:
        return False
    lk = text_overlap.key(spoken)
    if lk == ck or (len(ck) >= 4 and any(text_overlap.key(part) == ck for part in str(spoken).splitlines())):
        return True
    return len(lk) == len(ck) >= 6 and sum(a != b for a, b in zip(lk, ck)) <= 1


def _explicit(links, cue):
    return {
        (link["t_s"], link["text"])
        for link in links
        if min(link["end_s"], cue["end_s"]) > max(link["start_s"], cue["start_s"])
        and _same_spoken(link["spoken"], cue["text"])
    }


def _repeated_reading(spoken, key):
    """A whole repeated message, read at least three times, optionally ending in a short echo."""
    # The first shifted copy starts at the shortest period, even for nested repeats.
    period = (key + key).find(key, 1)
    phrase = key[:period]
    if period < 4 or len(set(phrase)) < 4 or len(key) < 3 * period or not spoken.startswith(phrase * 3):
        return None
    if phrase.isdigit() or re.fullmatch(r"(?:是的|没错|确实|好的|好吧|就是|对|好|[嗯啊呃哦呀哈])+", phrase):
        return None
    tail = spoken
    while tail.startswith(phrase):
        tail = tail[period:]
    echo = tail.lstrip("嗯啊呃哦呀")
    if not echo or (2 <= len(echo) < period and phrase.endswith(echo)):
        return phrase
    return None


def _one(cue, following, rows, refs, delay):
    """No arbitrary tie break between two possible quotes; join a reading split by line wrapping."""
    first = text_overlap.key(cue["text"])
    if not first or len(refs) > 1:
        return None
    second = text_overlap.key(following["text"]) if following else ""
    found = []
    recent = []
    for row, key in rows:
        if not _available(row, cue, delay):
            continue
        text = row["text"]
        if refs:
            if any(r_text == text and abs(float(row["t_s"]) - float(r_ts)) <= 0.025 for r_ts, r_text in refs):
                found.append((row, False))
        else:
            if len(key) >= read_aloud_copy.MIN_SPAN and len(set(key)) >= 3 and (key == first or (second and key == first + second)):
                found.append((row, key != first))
            if cue["start_s"] - chat_end_s(row) <= (5 if is_screen_clock(row) else 15):
                recent.append((row, key))
    if found or refs:
        return found[0] if len({(r["text"], r.get("type") == "sc", sp) for r, sp in found}) == 1 else None
    for row, key in recent:
        if row.get("type") == "sc" and (phrase := _repeated_reading(first, key)):
            # Even a recent single copy of the phrase could be what the host read.
            if sum(phrase in other for _, other in recent) == 1:
                return row, False
    return None


def write_links(clip_dir, links):
    path = clip_dir / LINKS
    if not links:
        path.unlink(missing_ok=True)
        return {}
    path.write_text(json.dumps(links, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"reply_links": str(path)}


def _links(path):
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def carry_trim(source, push, windows, offset):
    """Rebase both ends of a link. Never move a removed message to a nearby surviving line."""
    from .trim import moved_bcut

    links = _links(source / LINKS)
    moved = []
    for link in moved_bcut(links, windows):
        t = link["t_s"]
        point = moved_bcut([{"start_s": t, "end_s": t}], windows)
        if point:
            moved.append(
                dict(
                    link,
                    t_s=round(point[0]["start_s"] - offset, 2),
                    start_s=round(link["start_s"] - offset, 3),
                    end_s=round(link["end_s"] - offset, 3),
                )
            )
    write_links(push, moved)


def plan(clip_dir: Path, cues):
    from .reply_layout import position
    from .screen_danmaku_ocr import load_zones

    multi = any(c.get("speaker") not in (None, "", speaker_v8.HOST) for c in cues)
    place = position(load_zones(clip_dir), ceiling=0.54 if multi else 0.61)
    if not place:
        return []
    rows = [(r, text_overlap.key(r["text"])) for r in chat_window.rows(clip_dir) if _source(r)]
    if not rows:
        return []
    links = _links(clip_dir / LINKS)
    delay = channel.read_aloud_min_delay_s()
    cards, shown = [], set()
    for n, cue in enumerate(cues):
        if cue.get("speaker") not in (None, speaker_v8.HOST):
            continue
        following = cues[n + 1] if n + 1 < len(cues) else None
        if following and (
            following.get("speaker") not in (None, speaker_v8.HOST) or following["start_s"] - cue["end_s"] > 0.6
        ):
            following = None
        match = _one(cue, following, rows, _explicit(links, cue), delay)
        if not match:
            continue
        row, split = match
        key = text_overlap.key(row["text"])
        if key in shown:
            continue
        start = round(cue["start_s"] * 1000)
        end = round((following if split else cue)["end_s"] * 1000)
        if cards and cards[-1]["end_ms"] > start:
            cards[-1]["end_ms"] = start
            if start - cards[-1]["start_ms"] < 1600:
                cards.pop()
        kind = "sc" if row.get("type") == "sc" else "danmaku"
        hold = max(3000, min(6500, len(key) * 220), end - start + 1000)
        card = {"start_ms": start, "end_ms": start + min(hold, 7000), "type": kind, "text": row["text"], **place}
        if following and not split:
            # The host often repeats the punch line immediately after reading it.
            quote = row["text"].rstrip("。！？!?…，, ")
            echo = following["text"].rstrip("。！？!?…，, ")
            for size in range(min(6, len(quote) - 1, len(echo)), 1, -1):
                suffix = quote[-size:].removeprefix("是")
                if len(suffix) >= 2 and echo.endswith(suffix) and suffix.isalnum() and quote.count(suffix) == 1:
                    card["emphasis"] = suffix
                    card["end_ms"] = max(card["end_ms"], min(start + 7000, round(following["end_s"] * 1000) + 350))
                    break
        cards.append(card)
        shown.add(key)
    return cards
