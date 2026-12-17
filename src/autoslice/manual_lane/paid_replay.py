"""Bind a replay SC to frames seen by the subtitle writer and the accepted host reading."""
from __future__ import annotations

import json
import math
import re

from ..text.chat_read_aloud_match import SCREEN_CHAT_LOOKBACK_S, normalize_chat_text
from . import chat_window, read_aloud_copy
from .screen_danmaku_ocr import public_replay
from .step_io import _write_atomic

_CUE = re.compile(r"醒目留言|付费(?:留言|弹幕|卡片?)|钢[镚蹦]|[读念谢收].{0,16}(?:[sＳ][cＣ]|super\s*chat)(?![a-z])", re.I)
_PRICE = re.compile(r"(?:CN¥|RMB|￥|¥)\s*\d+(?:\.\d+)?", re.I)
_SOURCE = "subtitle_frame"


def _frames(events):
    for event in events:
        req = event.get('request')
        if event.get('event') != 'tool_result' or not isinstance(req, dict) or req.get('tool') != 'frame':
            continue
        result = event.get('result')
        if not isinstance(result, dict) or result.get('error'):
            continue
        for frame in result.get('frames', []):
            if isinstance(frame, dict) and not frame.get('error') and (frame.get('attached_to_agent') or 'seen' in frame):
                yield frame


def _supported(frame, text, *, literal_only=False):
    """A monetary header followed by a body in the same zone, or an explicit vision reading."""
    key = normalize_chat_text(text)
    if not literal_only and frame.get('seen') is True:
        answer = str(frame.get('answer', ''))
        if (_PRICE.search(answer) or _CUE.search(answer)) and key in normalize_chat_text(answer):
            return True
    boxes = str(frame.get('ocr_hint', '')).split(' / ')
    for idx, header in enumerate(boxes):
        zone, _, amount = header.partition('] ')
        if not _PRICE.fullmatch(amount):
            continue
        acc = ''
        for nxt in boxes[idx + 1:]:
            if not nxt.startswith(zone + '] '):
                break
            part = nxt[len(zone) + 2:]
            if _PRICE.fullmatch(part):
                break
            acc += part
            if normalize_chat_text(acc) == key:
                return True
    return False


def _time(t):
    return type(t) in (float, int) and math.isfinite(t) and t >= 0


def problem(agent, answers):
    """Send missing evidence back through the normal tool loop, including on resume."""
    cues = {f"d{c['id']:03d}": c for c in agent.bcut}
    frames = list(_frames(agent.trace['events']))
    checked = []
    for row in answers:
        if 'paid_card' not in row:
            continue
        card = row['paid_card']
        cue = cues[row['id']]
        t = card.get('t_s') if isinstance(card, dict) else None
        if (not _time(t) or not cue['start_s'] - SCREEN_CHAT_LOOKBACK_S <= t <= cue['end_s']
                or not any(f.get('t') == t for f in frames)):
            return f"{row['id']} paid_card 需要本次 frame 实际看过的时间，须在该句前或句内"
        status = card.get('status')
        if status == 'readable':
            if not any(f.get('t') == t and (f.get('seen') or f.get('attached_to_agent')) for f in frames):
                return f"{row['id']} 未取得可读画面，不得提交 readable"
            text = card.get('text')
            if (not isinstance(text, str) or not normalize_chat_text(text) or len(text) > 180
                    or not isinstance(card.get('sender', ''), str) or _PRICE.search(text)
                    or not text.isprintable() or any(c in text for c in '@＠{}\\')
                    or (card.get('sender') and card['sender'] in text)):
                return f"{row['id']} paid_card 只交可读的完整正文，署名和金额不能混入正文"
        elif status not in ('absent', 'unclear') or card.get('text'):
            return f"{row['id']} paid_card 须交 readable、absent 或 unclear，后两种不能猜正文"
        checked.append(t)
    if public_replay(agent.ctx.clip_dir):
        for row in answers:
            cue = cues[row['id']]
            if row.get('drop') or not _CUE.search(row.get('final_text', '')):
                continue
            if not any(cue['start_s'] - 5 <= t <= cue['end_s'] + 5 for t in checked):
                return f"{row['id']} 公开回放弹幕不含付费事件。请用 frame 看本句及随后念读处，交 paid_card 结构化读数或未见、看不清的状态"
    return ''


def merge(clip_dir, answers, drafts, bcut):
    """Commit once after voting. Literal OCR corroboration or two independent readers are required."""
    kept = {r['id']: r['final_text'] for r in answers if not r.get('drop') and r.get('confidence') == '高'
            and r.get('state') != 'UNRESOLVED'}
    votes = {}
    cues = {f"d{int(c['id']):03d}": c for c in bcut}
    for idx, (agent, rows) in enumerate(drafts):
        frames = list(_frames(agent.trace['events']))
        for row in rows:
            card = row.get('paid_card') or {}
            if not card and row.get('id') in kept and row['id'] in cues:
                # Replay saved, pre-contract traces only with literal card evidence from the same frame.
                cue = cues[row['id']]
                body = kept[row['id']]
                match = next((f for f in frames if _time(f.get('t')) and cue['start_s'] - SCREEN_CHAT_LOOKBACK_S <= f['t'] <= cue['end_s']
                              and _supported(f, body, literal_only=True)), None)
                if match and len(normalize_chat_text(body)) >= read_aloud_copy.MIN_SPAN:
                    literal = next(box.partition('] ')[2] for box in match['ocr_hint'].split(' / ')
                                   if normalize_chat_text(box.partition('] ')[2]) == normalize_chat_text(body))
                    card = dict(status='readable', t_s=match['t'], text=literal)
            if card.get('status') != 'readable' or row.get('drop') or row.get('confidence') != '高':
                continue
            key = normalize_chat_text(card['text'])
            spoken_raw = kept.get(row['id'], '')
            spoken_key = normalize_chat_text(spoken_raw)
            if not key or (
                key != spoken_key
                and not (len(key) >= read_aloud_copy.MIN_SPAN and key in spoken_key)
                and read_aloud_copy.reading(spoken_raw, card['text']) is None
            ):
                continue
            seen = [f for f in frames if f.get('t') == card['t_s'] and (f.get('attached_to_agent') or f.get('seen'))]
            if seen:
                votes.setdefault(row['id'], {}).setdefault(key, {})[idx] = (card, any(_supported(f, card['text']) for f in seen))
    path = clip_dir / chat_window.LINES_FILE
    original = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
    timeline = [r for r in original if r.get('source') != _SOURCE]
    links = []
    for cue in bcut:
        cid = f"d{int(cue['id']):03d}"
        by_key = votes.get(cid, {})
        valid_groups = [list(g.values()) for g in by_key.values() if len(g) >= 2 or (len(g) == 1 and next(iter(g.values()))[1])]
        if len(valid_groups) != 1:
            continue
        readings = valid_groups[0]
        key = normalize_chat_text(readings[0][0]['text'])
        card = min((v[0] for v in readings), key=lambda c: c['t_s'])
        matches = [r for r in timeline if r.get('type') == 'sc' and normalize_chat_text(r['text']) == key
                   and r['t_s'] <= cue['end_s']]
        if len(matches) > 1:
            continue
        if matches:
            source = matches[0]
        else:
            source = dict(type='sc', clock='screen', source=_SOURCE, t_s=card['t_s'], text=card['text'],
                          sender=card.get('sender', ''), cue_id=cid, frame_times=sorted({v[0]['t_s'] for v in readings}))
            timeline.append(source)
        links.append(dict(t_s=source['t_s'], text=source['text'], spoken=kept[cid],
                          start_s=cue['start_s'], end_s=cue['end_s']))
    if original != timeline:
        _write_atomic(path, json.dumps(timeline, ensure_ascii=False, indent=1))
    return links
