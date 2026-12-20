"""Bind anonymous viewer quotes to the host track. Only the source row supplies display text."""

from __future__ import annotations

from difflib import SequenceMatcher
import json
import math
import re
from pathlib import Path

from src.autoslice.text.chat_read_aloud_match import chat_end_s, in_chat_time_window, is_screen_clock

from . import channel, chat_window, read_aloud_copy, speaker_v8, text_overlap
from .reply_popup_ass import display_text
from .evidence_attach import DANMAKU_BEFORE_S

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
    # Line breaks and zero-width joiners do not make a quote unfit for the picture (display_text); other control marks do.
    if (sender and sender in text) or any(c in text for c in "@＠{}\\") or not display_text(text).isprintable():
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


def _saw_frame_near(events, cue) -> bool:
    for ev in events:
        req = ev.get("request")
        if ev.get("event") != "tool_result" or not isinstance(req, dict) or req.get("tool") != "frame":
            continue
        res = ev.get("result")
        for fr in (res.get("frames") if isinstance(res, dict) else None) or []:
            if isinstance(fr, dict) and not fr.get("error") and (fr.get("attached_to_agent") or fr.get("seen")):
                if _number(fr.get("t")) and cue["start_s"] - 45.0 <= float(fr["t"]) <= cue["end_s"] + 5.0:
                    return True
    return False


def _consensus_links(answers, bcut, drafts):
    if len(drafts) < 2:
        return [], []
    all_kept = {a["id"]: a for a in answers if not a.get("drop") and a.get("state") != "UNRESOLVED"}
    sources = {f"d{int(c['id']):03d}": c for c in bcut}
    dm_votes, fr_votes = {}, {}
    for idx, (agent, rows) in enumerate(drafts):
        evs = agent.trace["events"]
        seen_dm = set()
        for ev in evs:
            req = ev.get("request")
            if ev.get("event") == "tool_result" and isinstance(req, dict) and req.get("tool") == "danmaku":
                data = ev.get("result")
                rlist = data.get("rows") if isinstance(data, dict) else data
                if isinstance(rlist, list):
                    seen_dm.update(filter(None, map(_source, rlist)))
        for r in rows:
            cid = r.get("id")
            cue = sources.get(cid)
            ref = _source(r.get("reply_to"))
            if not cue or not ref or cid not in all_kept or r.get("drop") or r.get("state") == "UNRESOLVED":
                continue
            if not _same_spoken(r.get("final_text", ""), all_kept[cid]["final_text"]):
                continue
            if ref in seen_dm:
                dm_votes.setdefault((cid, ref), set()).add(idx)
            elif _saw_frame_near(evs, cue):
                fr_votes.setdefault((cid, ref), set()).add(idx)
    extra_links, frame_rows = [], []
    for (cid, ref), voters in dm_votes.items():
        if len(voters) >= 2 and all_kept[cid].get("confidence") != "高":
            cue = sources[cid]
            extra_links.append({"t_s": ref[0], "text": ref[1], "spoken": all_kept[cid]["final_text"], "start_s": cue["start_s"], "end_s": cue["end_s"]})
    for (cid, ref), voters in fr_votes.items():
        if len(voters) >= 2 and all_kept[cid].get("confidence") == "高":
            cue = sources[cid]
            extra_links.append({"t_s": ref[0], "text": ref[1], "spoken": all_kept[cid]["final_text"], "start_s": cue["start_s"], "end_s": cue["end_s"]})
            frame_rows.append({"t_s": ref[0], "end_t_s": round(max(float(ref[0]), float(cue["start_s"])), 2), "text": ref[1], "clock": "screen", "source": "subtitle_frame_chat"})
    return extra_links, frame_rows


def agreed_links(answers, bcut, drafts):
    """Check each independent lookup against its own trace, then the accepted wording."""
    kept = {
        a["id"]: a["final_text"]
        for a in answers
        if not a.get("drop") and a.get("confidence") == "高" and a.get("state") != "UNRESOLVED"
    }
    links = []
    for agent, rows in drafts:
        same = [
            dict(r, final_text=kept[r["id"]])
            for r in rows
            if r["id"] in kept and _same_spoken(r["final_text"], kept[r["id"]])
        ]
        for link in agent_links(same, bcut, agent.trace["events"]):
            if link not in links:
                links.append(link)
    extra_links, _ = _consensus_links(answers, bcut, drafts)
    for link in extra_links:
        if link not in links:
            links.append(link)
    return links


def save_agreed(lead, answers, drafts):
    from . import paid_replay
    from .step_io import _write_atomic

    runs = drafts or [(lead, answers)]
    links = agreed_links(answers, lead.bcut, runs)
    _, frame_rows = _consensus_links(answers, lead.bcut, runs)
    if frame_rows:
        lpath = lead.ctx.clip_dir / chat_window.LINES_FILE
        existing = json.loads(lpath.read_text(encoding="utf-8")) if lpath.is_file() else []
        existing_keys = {(round(float(r["t_s"]), 2), text_overlap.key(r.get("text", ""))) for r in existing if isinstance(r, dict) and _number(r.get("t_s"))}
        changed = False
        for fr in frame_rows:
            k = (round(float(fr["t_s"]), 2), text_overlap.key(fr["text"]))
            if k[1] and k not in existing_keys:
                existing.append(fr)
                existing_keys.add(k)
                changed = True
        if changed:
            _write_atomic(lpath, json.dumps(existing, ensure_ascii=False, indent=1))
    for link in paid_replay.merge(lead.ctx.clip_dir, answers, runs, lead.bcut):
        if link not in links and _source(link):
            links.append(link)
    return write_links(lead.ctx.clip_dir, links)


def _available(row, cue, delay, *, explicit: bool = False):
    # A later viewer echo is never a source, even inside the OCR pairing tolerance;
    # an explicit Step-3 reply_to on a 1.5s-sampled screen_ocr row may first register mid-cue (t_s <= end).
    start, end = cue["start_s"], cue["end_s"]
    ceiling = end if (explicit and is_screen_clock(row)) else (start - (0 if is_screen_clock(row) else delay))
    if row["t_s"] > ceiling:
        return False
    if row.get("type") == "sc" and not is_screen_clock(row):
        if explicit or len(text_overlap.key(str(row.get("text") or ""))) >= 6:
            return True
        return in_chat_time_window(row, start, end, lookback_s=900.0)
    return in_chat_time_window(row, start, end, lookback_s=DANMAKU_BEFORE_S)


_EDGE_FILLERS = "嗯啊呃哦呀噢诶欸唉哈唔"
_CLAUSE_SPLIT_RE = re.compile(r"[\r\n，,。！？!?；;…]+")


def _trim_fillers(k: str) -> str:
    trimmed = k.strip(_EDGE_FILLERS)
    return trimmed if len(trimmed) >= 2 else k


def _utterance_match(a: str, b: str) -> bool:
    ka, kb = text_overlap.key(a), text_overlap.key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    ta, tb = _trim_fillers(ka), _trim_fillers(kb)
    if ta == tb:
        return True
    if min(len(ta), len(tb)) >= 4 and SequenceMatcher(None, ta, tb).ratio() >= 0.78:
        return True
    return False


def _same_spoken(spoken: str, cue_text: str) -> bool:
    if _utterance_match(spoken, cue_text):
        return True
    s_parts = [p for p in _CLAUSE_SPLIT_RE.split(str(spoken)) if len(_trim_fillers(text_overlap.key(p))) >= 4]
    c_parts = [p for p in _CLAUSE_SPLIT_RE.split(str(cue_text)) if len(_trim_fillers(text_overlap.key(p))) >= 4]
    if len(_trim_fillers(text_overlap.key(cue_text))) >= 4 and any(_utterance_match(p, cue_text) for p in s_parts):
        return True
    if len(_trim_fillers(text_overlap.key(spoken))) >= 4 and any(_utterance_match(spoken, p) for p in c_parts):
        return True
    return any(_utterance_match(sp, cp) for sp in s_parts for cp in c_parts)


def _clause_mentions_quote(cue_text: str, quote_text: str) -> bool:
    qk = _trim_fillers(text_overlap.key(quote_text))
    if len(qk) < 2:
        return False
    for part in _CLAUSE_SPLIT_RE.split(str(cue_text)):
        pk = _trim_fillers(text_overlap.key(part))
        if pk and (pk == qk or (len(qk) >= 3 and qk in pk)):
            return True
    return False


def _explicit(links, cue):
    matched = []
    for link in links:
        if min(link["end_s"], cue["end_s"]) <= max(link["start_s"], cue["start_s"]):
            continue
        was_split = (link["end_s"] - link["start_s"]) - (cue["end_s"] - cue["start_s"]) > 0.25
        if _same_spoken(link["spoken"], cue["text"]) or (was_split and _clause_mentions_quote(cue["text"], link["text"])):
            matched.append(link)
    if len({(m["t_s"], m["text"]) for m in matched}) > 1:
        direct = [m for m in matched if _clause_mentions_quote(cue["text"], m["text"])]
        if len({(m["t_s"], m["text"]) for m in direct}) == 1:
            matched = direct
    return {(m["t_s"], m["text"]) for m in matched}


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
        if not _available(row, cue, delay, explicit=bool(refs)):
            continue
        text = row["text"]
        if refs:
            if any(r_text == text and abs(float(row["t_s"]) - float(r_ts)) <= 0.025 for r_ts, r_text in refs):
                found.append((row, False))
        else:
            fc, sc = _trim_fillers(first), (_trim_fillers(second) if second else "")
            if len(key) >= read_aloud_copy.MIN_SPAN and len(set(key)) >= 3:
                if key in (first, fc):
                    found.append((row, False))
                elif second and key in (first + second, fc + sc):
                    found.append((row, True))
                elif (sp := read_aloud_copy._span(cue["text"], text, ())) and sp[2] and sp[3] and sp[0] == 0 and sp[1] == len(first):
                    found.append((row, False))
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
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(links, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"reply_links": str(path)}


def _links(path):
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def _rebase_chat_time(t: float, windows, offset: float, answered_at: float | None = None) -> float | None:
    """A chat time on the trimmed clip's clock.  Sent in a part that was cut: None, unless a kept host line still answers
    it (`answered_at`, that line's start on the new clock): then the cut it fell into, never later than the line's
    reading delay before it and never earlier than the chat window reaches back."""
    from .trim import moved_bcut

    if windows and t < windows[0][0]:
        return round(t - windows[0][0] - offset, 2)
    point = moved_bcut([{"start_s": t, "end_s": t}], windows)
    if point:
        return round(point[0]["start_s"] - offset, 2)
    after = next((low for low, _ in windows if low > t), None)
    if answered_at is None or after is None:
        return None
    junction = moved_bcut([{"start_s": after, "end_s": after}], windows)[0]["start_s"] - offset
    latest = answered_at - channel.read_aloud_min_delay_s() - 0.05
    return round(min(max(junction, answered_at - (DANMAKU_BEFORE_S - 10)), latest), 2)


def _rescued(source: Path, windows, offset: float) -> dict:
    """{(t_s, text): its time on the new clock} for the quotes whose own moment the trim cut out but that a kept host
    line still reads or answers: the quote stays, with the line that points at it."""
    from .subtitle_track import parse_blocks
    from .trim import moved_bcut

    srt = source / "speaker/speaker.srt"
    if not srt.is_file():
        return {}
    earliest: dict = {}
    for row, start, end in _walk(source, parse_blocks(srt.read_text(encoding="utf-8")))[2]:
        kept = moved_bcut([{"start_s": start, "end_s": end}], windows)
        if kept:
            key = (row["t_s"], row["text"])
            earliest[key] = min(earliest.get(key, math.inf), round(kept[0]["start_s"] - offset, 2))
    return {
        key: t
        for key, at in earliest.items()
        if _rebase_chat_time(key[0], windows, offset) is None
        and (t := _rebase_chat_time(key[0], windows, offset, at)) is not None
    }


def carry_trim(source, push, windows, offset):
    """Rebase both ends of a link.  Never move a removed message to a nearby surviving line; a message sent in a cut
    part that a kept line still answers keeps its link, at the cut."""
    from .trim import moved_bcut

    links = _links(source / LINKS)
    rescued = _rescued(source, windows, offset)
    moved = []
    for link in moved_bcut(links, windows):
        rebased_t = _rebase_chat_time(float(link["t_s"]), windows, offset)
        if rebased_t is None:
            rebased_t = rescued.get((link["t_s"], link["text"]))
        if rebased_t is not None:
            moved.append(
                dict(
                    link,
                    t_s=rebased_t,
                    start_s=round(link["start_s"] - offset, 3),
                    end_s=round(link["end_s"] - offset, 3),
                )
            )
    write_links(push, moved)


def carry_trim_context(source: Path, dest: Path, windows, offset: float) -> None:
    """Carry surveyed screen layout and rebased chat/OCR timeline onto a trimmed successor clip."""
    import shutil
    from .screen_danmaku_ocr import LAYOUT_FILE

    src_layout = source / LAYOUT_FILE
    if src_layout.is_file():
        dst_layout = dest / LAYOUT_FILE
        dst_layout.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_layout, dst_layout)
    src_chat = source / "danmaku/lines.json"
    dst_chat = dest / "danmaku/lines.json"
    if src_chat.is_file() and not dst_chat.is_file():
        rows = json.loads(src_chat.read_text(encoding="utf-8"))
        rescued = _rescued(source, windows, offset)
        rebased = []
        for row in rows:
            if not isinstance(row, dict) or not _number(row.get("t_s")):
                continue
            t0 = float(row["t_s"])
            new_t = _rebase_chat_time(t0, windows, offset)
            if new_t is None:
                new_t = rescued.get((t0, row.get("text")))
            if new_t is None:
                continue
            item = dict(row, t_s=new_t)
            if _number(row.get("end_t_s")):
                dur = max(0.0, float(row["end_t_s"]) - t0)
                new_end = _rebase_chat_time(float(row["end_t_s"]), windows, offset)
                item["end_t_s"] = new_end if (new_end is not None and new_end >= new_t) else round(new_t + dur, 2)
            rebased.append(item)
        dst_chat.parent.mkdir(parents=True, exist_ok=True)
        dst_chat.write_text(json.dumps(rebased, ensure_ascii=False, indent=1), encoding="utf-8")


def pair(clip_dir: Path, cues):
    """The distinct viewer quotes the host's lines answer, with their times: (cards not yet placed on the screen,
    quotes that were paired but given up because the next card needed their time)."""
    return _walk(clip_dir, cues)[:2]


def _walk(clip_dir: Path, cues):
    """`pair`, and with it every (chat row, the host line's start and end) that was matched, repeats included."""
    rows = [(r, text_overlap.key(r["text"])) for r in chat_window.rows(clip_dir) if _source(r)]
    if not rows:
        return [], [], []
    links = _links(clip_dir / LINKS)
    delay = channel.read_aloud_min_delay_s()
    cards, shown, given_up, matches = [], set(), [], []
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
        matches.append((row, cue["start_s"], cue["end_s"]))
        key = text_overlap.key(row["text"])
        if key in shown:
            continue
        start = round(cue["start_s"] * 1000)
        end = round((following if split else cue)["end_s"] * 1000)
        if cards and cards[-1]["end_ms"] > start:
            cards[-1]["end_ms"] = start
            if start - cards[-1]["start_ms"] < 1600:
                given_up.append({"text": cards.pop()["text"], "why": "和下一张卡的显示时间重叠，只剩不到 1.6 秒"})
        kind = "sc" if row.get("type") == "sc" else "danmaku"
        hold = max(3000, min(6500, len(key) * 220), end - start + 1000)
        card = {"start_ms": start, "end_ms": start + min(hold, 7000), "type": kind, "text": row["text"]}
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
    return cards, given_up, matches


def place(clip_dir: Path, cards, cues):
    """Put the paired cards where the clip's one card rectangle is: (placed cards, why none could be placed)."""
    from .reply_layout import position
    from .screen_danmaku_ocr import load_zones

    if not cards:
        return [], ""
    zones = load_zones(clip_dir)
    if zones is None:
        return [], "没有画面分区结果（subs/screen_layout.json）：这个频道或主机没有看图和 OCR 的能力，不知道画面上哪里能放"
    multi = any(c.get("speaker") not in (None, "", speaker_v8.HOST) for c in cues)
    spot = position(zones, ceiling=0.54 if multi else 0.61)
    if spot is None:
        return [], "口播字幕以上、醒目留言正文和播放器之外，画面上已经没有一块放得下卡的地方"
    return [dict(card, **spot) for card in cards], ""


def plan(clip_dir: Path, cues):
    return place(clip_dir, pair(clip_dir, cues)[0], cues)[0]


_REPORT_RE = re.compile(r"^REPLY_CARDS (\{.*\})$", re.M)


def report_lines(paired, given_up, placed, why_unplaced, render_stdout):
    """What step 5 records when it matched quotes to the host's lines: how many were matched, how many the render drew,
    and, for each one not drawn, which quote and why."""
    matched = len(paired) + len(given_up)
    if not matched:
        return []
    left_out = list(given_up)
    drawn = None
    if not placed:
        left_out += [{"text": c["text"], "why": why_unplaced} for c in paired]
        drawn = 0
    elif found := _REPORT_RE.search(render_stdout):
        report = json.loads(found.group(1))
        drawn = report["drawn"]
        left_out += [{"text": placed[int(i)]["text"], "why": why} for i, why in report["skipped"].items()]
    head = f"回应弹幕：配上 {matched} 张，画出 {'（渲染没有回报）' if drawn is None else drawn} 张"
    return [head, *(f"没画「{x['text']}」：{x['why']}" for x in left_out)]
