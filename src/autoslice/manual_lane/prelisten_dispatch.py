"""Subtract verified on-screen dialogue from a wording-only step 3 listen."""
from __future__ import annotations

import json
import math
import re
from itertools import groupby
from typing import TYPE_CHECKING, cast

from . import channel, listen_obs
from .config import participant_names
from .lane_rules import rules
from .text_overlap import letters, shared

if TYPE_CHECKING:
    from .runner import Ctx


CONTEXT_S = 0.35  # Keep adjacent sound in the mix even where the screen has already supplied the words.
_EXTRA_OVERLAP_S = 0.25  # A near boundary by itself is insufficient to infer simultaneous speech.
_EXTRA_LETTERS = 3
_WORDS = re.compile(r'听清|核听|复听|听一下|说了什么|唱了什么|原话|逐字|原文|字幕|歌词|词句|字词|用词|说法|写法|字形|听写|转写|错[字词]|[人地]名|专名|怎么写|如何写|到底是.{1,30}还是')
_PROTECTED = re.compile(r'主播|主持|跟[读唱]|复述|念弹幕|念[读出]|插话|接话|抢话|回应|反应|重叠|叠声|混声|另[一个].{0,6}声|'
                        r'谁.{0,6}[说唱念]|声源|声纹|[人男女性]声|画[内外]声|声音来自|区分|分辨|两路|两人|'
                        r'语气|停[顿歇]|断句|分句|标点|时间|时长|起止|边界|分界|起句|起头|句尾|嘴型|音[色量高形节]|发音|读音|读法|口音|'
                        r'杂音|伴音|背景(?:声|音乐|歌[曲词声]|唱词)|[笑咳哭喘]声|音效|静音|能否听见|有没有说|是否有.{0,6}声|是否在.{0,4}说|'
                        r'(?:口播|对白|歌词).{0,12}分[离开]|分[离开].{0,12}(?:口播|对白|歌词)|'
                        r'漏[掉了听字句词写]|省略|删[留字句词]|留删|去留|保留|重复|是不是一直|几次|几遍|听.{0,8}未识别|'
                        r'(?:是否|还是).{0,6}(?:唱歌|演唱|口播|字幕)|'
                        r'同时|分别|以及|并(?:核对|判断|确认)|另外|还要|一并')
_QUOTE = re.compile(r'''[「『“‘"']([^」』”’"']+)[」』”’"']''')
_SINGLE_SPELLING = re.compile(r'(?:请)?(?:只|仅)?(?:核对|核实|确认|查)?\s*〈目标〉(?:的|这个[字词])?\s*'
                              r'(?:写法|字形|怎么写|如何写)[。？?]?')


def _overlaps(row, start, end):
    return row['start_s'] < end and start < row['end_s']


def requested_range(req, duration, *, before=False):
    a, b = req.get('start'), req.get('end')
    low, high = (-math.inf, duration + 30) if before else (0, duration)  # paid chat events reach back to session start
    if type(a) not in (int, float) or type(b) not in (int, float) or not low <= a < b <= high:
        raise ValueError('invalid requested time range')
    return float(a), float(b)


def window_request(req, duration, bcut, argon_down, completed):
    """Validate the original request, then give what it hears: ([block, ...], model).  The audio follows from the cue ids
    alone (listen_obs.ask_blocks: the fixed block holding each asked cue, in time order, each {cue_ids, asked, audio,
    core}); a start, end or core in the request is not read."""
    ids = req.get('cue_ids')
    valid_ids = {c['id'] for c in bcut}
    if not isinstance(ids, list) or not ids or any(type(i) is not int or i not in valid_ids for i in ids):
        raise ValueError('cue_ids must identify input cues')
    if not isinstance(req.get('reason'), str) or not req['reason'].strip():
        raise ValueError('listening request needs a reason')
    slug = req.get('model')
    if slug not in ('38m', 'argon'):
        raise ValueError('model must be 38m or argon')
    blocks = listen_obs.ask_blocks(ids, bcut, duration, rules('listen_obs'))
    if slug == 'argon' and argon_down:
        raise ValueError('argon cannot be heard now; decide this from the other evidence')
    if slug == 'argon' and not all(any(r['model'] == '38m' and r['start'] < w['audio'][1] and w['audio'][0] < r['end']
                                       for r in completed) for w in blocks):
        raise ValueError('argon requires an overlapping completed 3.8 observation first')
    return blocks, slug


def screen_audit(req, block, screen, bcut, jianying):
    """The screen's decision on one block of the ask: resolve about the cues the agent asked in it, over their own range
    (not the block's), or None.  A block is heard whole or not at all; the screen decides only which."""
    return resolve({**req, 'cue_ids': block['asked']}, block['asked_window']['audio'], block['asked_window']['core'],
                   screen, bcut, jianying)


def _keys(rows):
    return ''.join(letters(row['text']) for row in rows)


def _validate(raw, bcut, jianying, cut_len, *, others=None):
    if not isinstance(raw, dict):
        return None
    start, end, text, ids = (raw.get(k) for k in ('start', 'end', 'text', 'cue_ids'))
    scope = raw.get('scope')
    if (scope not in (None, 'column') or type(start) not in (int, float) or type(end) not in (int, float)
            or not 0 <= start < end <= cut_len
            or not isinstance(text, str) or not (key := letters(text)) or not isinstance(ids, list) or not ids
            or any(type(i) is not int for i in ids)):
        return None
    a = [c for c in bcut if c['id'] in ids]
    if [c['id'] for c in a] != ids or not all(_overlaps(c, start, end) for c in a):
        return None
    # The producer binds the screen to these cues. Independently check both old readings and never
    # extend a screen interval past the time spanned by those cues, even if the caption itself lingered.
    start, end = max(start, a[0]['start_s']), min(end, a[-1]['end_s'])
    j = [c for c in jianying if _overlaps(c, start, end)]
    if start >= end or key not in (bcut_key := _keys(a)) or key not in (jy_key := _keys(j)):
        return None
    # A mixed cue may answer a precise spelling question. The rest of that cue has no independently
    # bound word times, so it is never part of a cut. An extra overlapping BCUT cue is also unclaimed.
    full = (scope != 'column' and key == bcut_key == jy_key
            and all(c['id'] in ids for c in bcut if _overlaps(c, start, end)))
    screen = {'start': start, 'end': end, 'text': text, 'cue_ids': ids, 'full': full,
              **({'scope': scope} if scope else {})}
    if others and (extra := _extra_asr(screen, bcut, jianying, others)):
        screen.update(full=False, extra_asr=extra)
    return screen


def _unexplained(words, witness, bcut, jianying):
    if len(words) < _EXTRA_LETTERS:
        return False
    return not any(words in _keys(c for c in reading if _overlaps(c, witness['start_s'], witness['end_s']))
                   for reading in (bcut, jianying))


def _extra_asr(screen, bcut, jianying, others):
    """Use another whole-clip transcript as a veto, never as speaker identity or proof of silence."""
    start, end, visible = screen['start'], screen['end'], letters(screen['text'])
    for provider in ('mai', 'moss'):
        nearby = [(row, letters(row['text'])) for row in others.get(provider) or []
                  if min(end, row['end_s']) - max(start, row['start_s']) >= _EXTRA_OVERLAP_S and row['text']]
        anchors = [row for row, words in nearby if visible in words]
        for row, words in nearby:
            if not _row_has_extra(row, words, visible, start, end, anchors, bcut, jianying):
                continue
            return {'provider': provider, 'start_s': row['start_s'], 'end_s': row['end_s'], 'text': row['text']}
    return None


def _row_has_extra(row, words, visible, start, end, anchors, bcut, jianying):
    if visible in words:
        # A long segment may simply extend into the neighboring line. Only consider tight clock bounds here.
        before, _, after = words.partition(visible)
        return (row['start_s'] >= start - CONTEXT_S and row['end_s'] <= end + CONTEXT_S
                and any(_unexplained(part, row, bcut, jianying) for part in (before, after)))
    if not _unexplained(words, row, bcut, jianying) or shared(words, visible) >= len(words) - 1:
        return False
    # Simultaneous separately timed recognition is stronger than a different reading of the same utterance.
    return any(min(end, anchor['end_s'], row['end_s']) - max(start, anchor['start_s'], row['start_s']) >= _EXTRA_OVERLAP_S
               for anchor in anchors)


# The clip state's record that the screen applied to the clip and did not run (行政 12-06: never silently absent; the
# clip is not stopped).  step 3 writes it (prepare) and says it in PROCESS (account); step 9's review reads it.
ABSENT_KEY = 'prelisten_absent'


def _absent(ctx, why):
    ctx.state.put(ABSENT_KEY, {'why': str(why)[:400]})
    return []


def absence(ctx: Ctx) -> str | None:
    """Why the screen did not run although it applied to the clip, or None."""
    row = cast("dict[str, object]", ctx.state.data).get(ABSENT_KEY)
    return str(row.get('why') or '原因未记录') if isinstance(row, dict) else None


def review_note(ctx: Ctx) -> str:
    """The line step 9's review material carries when the screen was absent (empty otherwise)."""
    why = absence(ctx)
    return f'\n（预听筛查缺席：{why}。疑点表以外的句子没有经过画面预听核对。）' if why else ''


def prepare(ctx, bcut, jianying, clip, cut_len, paths, *, others=None):
    if ctx.state.data.get(ABSENT_KEY) is not None:
        ctx.state.put(ABSENT_KEY, None)         # a new run says its own absence
    if (len(ctx.session.get('participants') or []) != 1 or participant_names(ctx.session, visual=True) != [channel.HOST]
            or ctx.session.get('speaker_count') not in (None, 1, '1') or not jianying):
        return []
    # A resumed vote must keep its original prompt and screen material, or the saved CPA dispatches
    # no longer match. A legacy vote, malformed trace, or mixed set must never start new screen work.
    existing = [path for path in paths if path.exists()]
    try:
        if existing:
            old = [json.loads(path.read_text(encoding='utf-8')).get('prelisten', []) for path in existing]
            if not isinstance(old[0], list) or not all(rows == old[0] for rows in old):
                return _absent(ctx, '沿用的投票记录是旧格式或几份不一致，按兼容不重做筛查')
            raw = old[0]
        else:
            from . import prelisten_screen
            raw = prelisten_screen.prepare(ctx, bcut, jianying, clip, cut_len)
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        return _absent(ctx, f'{type(exc).__name__}: {exc}')
    if not isinstance(raw, list):
        return _absent(ctx, f'筛查结果不是列表（{type(raw).__name__}）')
    if not raw and (failed := _remote_failure(ctx)) is not None:      # evidence that came back is never dropped
        return _absent(ctx, failed)
    checked = [row for r in raw if (row := _validate(r, bcut, jianying, cut_len, others=others)) is not None]
    return sorted(checked, key=lambda r: (r['start'], r['end'], r['cue_ids']))


def prompt_addendum(screen, prompt):
    listen = sorted({i for row in screen if row.get('extra_asr') for i in row['cue_ids']})
    eligible = [row for row in screen if row.get('scope') != 'column' and not set(row['cue_ids']).intersection(listen)]
    if not eligible and not listen:
        return ''
    full = sorted({i for row in eligible if row['full'] for i in row['cue_ids']})
    ranges = []
    for _, items in groupby(enumerate(full), key=lambda item: item[1] - item[0]):
        ids = [i for _, i in items]
        ranges.append(str(ids[0]) if len(ids) == 1 else f'{ids[0]}-{ids[-1]}')
    partial = [','.join(map(str, row['cue_ids'])) + '「' + row['text'][:18] + '」'
               for row in eligible if not row['full']]
    return ('\n' + prompt.strip() + '\n画内已核对｜整句片段：' + (','.join(ranges) or '无')
            + ('｜局部：' + '；'.join(dict.fromkeys(partial)) if partial else '')
            + ('｜其他转写疑有额外说话，照常听：' + ','.join(map(str, listen)) if listen else ''))


HINTS_SENT = '与此前 hints 工具的结果相同，见上面那条 tool_result'


def _listen_tool_result(e):
    return (e.get('event') == 'tool_result' and isinstance(e.get('request'), dict) and e['request'].get('tool') == 'listen'
            and isinstance(e.get('result'), dict))


def _listen_views(x):
    """The listening results a listen tool result holds in full: those of its blocks, and their second samples."""
    blocks = [b for b in x['result'].get('blocks') or [] if isinstance(b, dict)]
    return [*blocks, *(b['second_sample'] for b in blocks if isinstance(b.get('second_sample'), dict))]


def _carried(e, later):
    """An event a later tool result carries in full: a tool request (its result holds the same request), a listening
    dispatch without a prelisten audit (the listen result holds its window and the model that answered), a listening
    result (the listen tool result holds every item of it, or its second sample does).  One that nothing later carries -- a request still unanswered,
    a dispatch that failed -- is sent as it is."""
    kind = e.get('event')
    if kind == 'tool_request':
        return any(x.get('event') == 'tool_result' and x.get('request') == e.get('request') for x in later)
    if kind == 'listen_dispatch' and isinstance(e.get('window'), dict):
        return any(_listen_tool_result(x) and any(isinstance(v.get('window'), dict)
                                                  and all(v['window'].get(k) == w for k, w in e['window'].items())
                                                  for v in _listen_views(x)) for x in later)
    result = e.get('result')
    return kind == 'listen_result' and isinstance(result, dict) and any(
        _listen_tool_result(x) and any(all(v.get(k) == w for k, w in result.items()) for v in _listen_views(x))
        for x in later)


def prompt_events(events):
    """Keep detailed cost/interval audits in the trace and send only the evidence the agent can use.  One thing is
    sent once (input-size diagnosis 2010-06-09): an event a later tool result carries in full (`_carried`), and
    self-check hints identical to an earlier `hints` tool result; the trace itself keeps everything."""
    rendered, hints_seen = [], []
    for i, e in enumerate(events):
        if _carried(e, events[i + 1:]):
            continue
        if e.get('event') == 'draft_recorded' and 'hints' in e and e['hints'] in hints_seen:
            rendered.append({**e, 'hints': HINTS_SENT})
            continue
        if e.get('event') == 'tool_result' and isinstance(e.get('request'), dict) and e['request'].get('tool') == 'hints':
            hints_seen.append(e.get('result'))
        result = e.get('result')
        if _listen_tool_result(e) and any('prelisten' in b for b in result.get('blocks') or [] if isinstance(b, dict)):
            rendered.append({**e, 'result': {**result, 'blocks': [_screened(b) for b in result['blocks']]}})
        else:
            rendered.append(e)
    return json.dumps(rendered, ensure_ascii=False)


def _screened(block):
    """A block answered from the screen, as the agent reads it: the words on screen, not the audit."""
    if 'prelisten' not in block:
        return block
    audit = block['prelisten']
    evidence = ([[r['start'], r['end'], r['text'], r['cue_ids']] for r in audit['screen']]
                if 'column_spelling' not in audit else {'字词': audit['column_spelling'], '范围': '仅单栏写法'})
    return {'cue_ids': block['cue_ids'], 'asked': block['asked'], 'record': block['record'], 'screen_words': evidence}


# The screen's own outcomes (prelisten_screen, prelisten_screen_frames): it looked, and found or did not find the
# player; or it did not apply (no rough window, not one confirmed participant).  Any other status (unavailable,
# ocr_unavailable, a refused or mismatched route, a scout limit, the cut changing ...) is a screen that did not run.
SCREEN_RAN = frozenset({'complete', 'player_not_confirmed', 'no_picture_matches_player', 'no_local_scout',
                        'scouts_found', 'no_aligned_rough_windows', 'not_confirmed_single_participant'})


def _remote_failure(ctx):
    """Why the screen worker did not run, as its receipt records it, or None (it ran, or there is no receipt)."""
    from .prelisten_screen import RECEIPT

    try:
        receipt = json.loads((ctx.clip_dir / RECEIPT).read_bytes())
    except (OSError, ValueError):
        return None             # no receipt: the screen did not run here (a resumed vote keeps its own rows)
    if not isinstance(receipt, dict) or receipt.get('status') in SCREEN_RAN:
        return None
    rc = receipt.get('remote_rc')
    detail = '，'.join(str(x) for x in (receipt.get('diagnostic'), None if rc is None else f'远端返回 {rc}') if x)
    return f"筛查未完成：{receipt.get('status') or '没有状态'}" + (f'（{detail}）' if detail else '')


def account(outcome, ctx):
    """The single physical screen receipt belongs to the step, once, rather than to each agent."""
    from .prelisten_screen import RECEIPT

    if (why := absence(ctx)) is not None:
        outcome.process.append(f'预听筛查缺席（{why}）。')
    path = ctx.clip_dir / RECEIPT
    if not path.is_file():
        return outcome
    try:
        receipt = json.loads(path.read_bytes())
    except (OSError, ValueError):
        receipt = None
    if not isinstance(receipt, dict) or not isinstance(receipt.get('calls'), list):
        outcome.process.append('精听前画面回执不可读，调用费用未知。')
        return outcome
    stamp = str(receipt.get('stamp') or 'unbound')[:16]
    calls = receipt.get('calls') or []
    outcome.cpa.extend({**call, 'call_id': f'prelisten-screen-{stamp}-{i + 1}', 'purpose': 'prelisten-screen'}
                       for i, call in enumerate(calls) if isinstance(call, dict))
    outcome.process.append(f"精听前画面核对（{receipt.get('status')}），画面调用记录 {len(calls)} 条。")
    return outcome


def _is_wording(req):
    reason = req['reason']
    purpose = req.get('purpose')
    host = channel.profile()
    host_names = {host.display_name, host.short_name, *host.self_reference_aliases, *host.speaker_identity_aliases}
    return (req.get('model') == '38m' and req.get('force_audio', False) is False
            and not any(name and name.casefold() in reason.casefold() for name in host_names)
            and purpose in (None, 'words') and not _PROTECTED.search(reason)
            and (purpose == 'words' or _WORDS.search(reason)))


def _continuous(rows):
    """Merge overlapping verified time, without bridging an unverified internal gap."""
    spans = []
    for row in rows:
        start, end = row['start'], row['end']
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    return spans


def _spelling_focus(req):
    """Only a single written target can be answered with part of a mixed cue."""
    if not re.search(r'写法|字形|怎么写|如何写|字怎么写|哪[个一]字', req['reason']):
        return ''
    found = _QUOTE.findall(req['reason'])
    focus = req.get('focus')
    if isinstance(focus, str) and (not found or found == [focus]):
        return letters(focus)
    return letters(found[0]) if focus is None and len(found) == 1 else ''


def _column_spelling(req, audio, matching, focus):
    """One column cannot attest to the other column or the rest of the acoustic window."""
    reason = req['reason'].strip()
    quote = _QUOTE.search(reason)
    if (not focus or not quote or len(set(req['cue_ids'])) != 1
            or not _SINGLE_SPELLING.fullmatch(_QUOTE.sub('〈目标〉', reason))
            or re.search(r'\s|[、，。；！？/／|]', quote[1])):
        return []
    return [r for r in matching if r.get('scope') == 'column' and r['start'] <= audio[0] < audio[1] <= r['end']
            and focus in letters(r['text'])]


def _covered_ids(ids, rows, core):
    return ids <= {i for row in rows if row['start'] < core[1] and core[0] < row['end'] for i in row['cue_ids']}


def _padding_clear(start, end, spans, rows, bcut, jianying):
    near = [r for r in rows if r['start'] < spans[1] and spans[0] < r['end']]
    near_ids = {i for r in near for i in r['cue_ids']}
    unclaimed_bcut = (c for c in bcut if c['id'] not in near_ids)
    unclaimed_jy = (c for c in jianying if not any(_overlaps(c, r['start'], r['end']) for r in near))
    return not any(_overlaps(c, start, end) for c in (*unclaimed_bcut, *unclaimed_jy))


def _covers_audio(audio, core, rows, bcut, jianying):
    start, end = audio
    for left, right in _continuous(rows):
        if (left <= core[0] < core[1] <= right
                and start >= left - CONTEXT_S and end <= right + CONTEXT_S
                and (left <= start or _padding_clear(start, left, (left, right), rows, bcut, jianying))
                and (end <= right or _padding_clear(right, end, (left, right), rows, bcut, jianying))):
            return True
    return False


def resolve(req, audio, core, screen, bcut, jianying):
    """Whether the screen has answered the cues asked (`req['cue_ids']`) over the given window: an auditable decision not to
    listen, or None (listen).  The window is the asked cues' own range, never what is heard (that is the whole block)."""
    if (not screen or not _is_wording(req)
            or any(r.get('extra_asr') and r['start'] < audio[1] and audio[0] < r['end'] for r in screen)):
        return None
    ids = set(req['cue_ids'])
    matching = [r for r in screen if ids.intersection(r['cue_ids']) and r['start'] < audio[1] and audio[0] < r['end']]
    full = [r for r in matching if r.get('scope') != 'column' and r['full'] and set(r['cue_ids']) <= ids]
    spans = _continuous(full)
    exact = [r for r in matching if r.get('scope') != 'column' and r['start'] <= core[0] < core[1] <= r['end']
             and ids <= set(r['cue_ids'])]
    focus = _spelling_focus(req)
    answered = [r for r in exact if focus and focus in letters(r['text'])]
    if (not answered and any(start <= core[0] < core[1] <= end for start, end in spans)
            and _covered_ids(ids, full, core)):
        answered = [r for r in full if r['start'] < core[1] and core[0] < r['end']]
    if answered and _covers_audio(audio, core, answered, bcut, jianying):
        return _audit(audio, core, 'same_time_screen_words', answered)
    if column := _column_spelling(req, audio, matching, focus):
        return {**_audit(audio, core, 'same_time_column_spelling', column), 'column_spelling': focus}
    return None


def _audit(audio, core, reason, evidence):
    return {'requested_audio': audio, 'requested_core': core, 'requested_audio_s': round(audio[1] - audio[0], 6),
            'reason': reason, 'screen': evidence}


def valid_replay(req, event, agent):
    """An edited or partial screen decision cannot silently stand in for a provider receipt.  `event` is a listening
    dispatch (one block's window) or a tool result (its blocks)."""
    if not isinstance(event, dict):
        return True
    return all(_stands(req, entry, agent) for entry in (event['blocks'] if isinstance(event.get('blocks'), list) else [event]))


def _stands(req, entry, agent):
    """One entry stands when it is a heard observation, or a block the screen answered that the screen still answers."""
    if not isinstance(entry, dict):
        return False
    skipped = entry.get('record') == {'status': 'SCREEN_TEXT_ALREADY_VERIFIED'}
    if 'prelisten' not in entry:
        return not skipped
    if req.get('tool') != 'listen' or not skipped or 'usage' in entry or 'window' in entry:
        return False
    try:
        blocks, slug = window_request(req, agent.cut_len, agent.bcut, False, [])
    except ValueError:
        return False
    block = next((b for b in blocks if b['cue_ids'] == entry.get('cue_ids')), None)
    return (slug == '38m' and block is not None
            and entry['prelisten'] == screen_audit(req, block, agent.screen, agent.bcut, agent.jianying))
