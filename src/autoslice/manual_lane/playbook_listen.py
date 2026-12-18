"""The subtitle agent's listening results, and its PENDING (待听) windows settled before its final stands.

A window whose model gave no answer comes back PENDING (listen_windows STALL / PENDING, admin rulings): the
same model is asked again later, never a dearer one.  The agent is not held for it: it gets the other recognisers and
goes on.  When it gives its final, every window it asked for that is still PENDING is heard now (the pass waits as the
tool says, bounded by listen_windows.PENDING_BACKOFF_S / PENDING_TOTAL_S), the new results are handed to it as tool
results, and it gives its final again.  A window the tool ends as 听音缺失 is handed over the same way (its record
says to settle it from the whole clip).

What a window hears is one observation of the clip's table (listen_obs): asked once, shared by every run, and a PENDING
one is settled once for all of them.  The agent's request names the cues and the model; the window follows from them.
A window whose model answered without its audio (provider_failure_class AUDIO_NOT_CONSUMED) is counted in the trace
(`audio_not_consumed`: window -> such tries), which the step's PROCESS.md accounting line shows."""
from __future__ import annotations

import hashlib
import json

from src.autoslice import provider_failure_class as pfc

from . import listen_obs
from .lane_rules import rules
from .step3_evidence import m38_model
from .step_io import _local, linked_session

PENDING_SETTLED = ('你此前请求的听音里有「待听」的窗，终审前已用同一模型补听（结果见上面最新的 listen_result）。'
                   '按补听结果核对这些窗涉及的句，必要时修订，再给出 final；补听仍是「听音缺失」的，按全片上下文定字。')


def heard(agent, window, model, slug, records):
    """The tool result of one listening pass of one window, and its problem: (result, problem).  A result may come with a
    problem (the receipt or the raw answer cannot be taken): the caller records it, then refuses by the problem."""
    if records is None or len(records) != 1:
        agent.event('listen_failed', records=records)
        return None, 'CPA_AGENT_USAGE_UNKNOWN'
    record = records[0]
    if unheard := sum(pfc.AUDIO_NOT_CONSUMED in str(t.get('error', '')) for t in record.get('tried') or []):
        agent.trace.setdefault('audio_not_consumed', {})[window['win']] = unheard
    suffix = hashlib.sha256(record.get('model', model['name']).encode()).hexdigest()[:12]
    remote = f"{agent.ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json"
    local = _local(agent.ctx, f"listen/receipts/{window['win']}.{slug}.json")
    try:
        agent.ctx.adapters.remote.get(remote, local)
        receipt = json.loads(local.read_text(encoding='utf-8'))
    except (OSError, ValueError, RuntimeError) as exc:
        agent.event('listen_receipt_missing', error=str(exc))
        if record.get('status') == 'OK':    # an answer was used but its spend is unknown: a real gap
            return None, 'CPA_AGENT_USAGE_UNKNOWN'
        # A provider failure (empty answer, quota ...) leaves no receipt and no usage figure in the listening
        # layer: hand the failure to CPA as a tool result; CPA decides whether to retry, move or go on.
        result = {'window': window, 'record': record, 'usage': None, 'usage_unavailable_on_error': True}
        if record.get('status') in ('QUOTA', 'UNAVAILABLE', 'STALL', 'PENDING'):   # not heard now: other recognisers
            result['other_recognisers'] = agent.other_recognisers(window)
        return result, ''
    problem = '' if agent.usage_known(receipt.get('usage')) else 'CPA_AGENT_USAGE_UNKNOWN'     # charged where it is recorded
    result = {'window': window, 'record': record, 'usage': receipt.get('usage'), 'receipt': str(local)}
    if record.get('status') != 'OK' and receipt.get('status') == pfc.AUDIO_NOT_CONSUMED:
        # The spend is charged. There is no raw answer for this unheard audio.
        return {**result, 'other_recognisers': agent.other_recognisers(window)}, problem
    earlier = record.get('attempts')
    if type(earlier) is int and earlier > 1:    # the receipt is the last try's; earlier failed tries have none
        result['earlier_failed_attempts_without_receipt'] = earlier - 1
    if record.get('status') == 'OK':
        mai_rows = (agent.window_mai_recogniser(window) if hasattr(agent, 'window_mai_recogniser')
                    else window_mai(agent, window))
        if mai_rows:
            result['other_recognisers'] = mai_rows
    else:
        if record.get('status') in ('PENDING', 'STALL') and receipt.get('status') == 'RESPONDED':
            # The receipt can land before the timed-out worker writes raw text. Keep the usage and retry the window.
            return {**result, 'other_recognisers': agent.other_recognisers(window)}, problem
        raw_remote = f"{agent.ctx.remote_dir}/listen/out/{window['win']}.{slug}.raw.txt"
        raw_local = _local(agent.ctx, f"listen/raw/{window['win']}.{slug}.txt")
        try:
            agent.ctx.adapters.remote.get(raw_remote, raw_local)
            raw = raw_local.read_text(encoding='utf-8')
        except (OSError, ValueError, RuntimeError) as exc:
            agent.event('listen_raw_missing', error=str(exc))
            return result, 'LISTEN_TOOL_FAILED'
        if hashlib.sha256(raw.encode('utf-8')).hexdigest() != receipt.get('text_sha256'):
            agent.event('listen_raw_mismatch', path=str(raw_local))
            return result, 'LISTEN_TOOL_FAILED'
        result['raw_response'] = raw
    return result, problem


def fetch(agent, key, window, model, slug, *, wait=False):
    """One observation, not yet recorded: (result, problem).  The table's, else heard here (listen_obs.hear: once for all
    runs).  A table result is this run's own window over the stored hearing, with the stored usage, which `record` gives
    to one trace only."""
    def listen():
        return heard(agent, window, model, slug, agent.records(window, model, slug, wait))

    result, problem, reused = listen_obs.hear(listen_obs.table_path(agent.ctx, key), listen_obs.clip_lock(agent.ctx, 'listen'), listen)
    return (listen_obs.shared_result(result, window, with_usage=True) if reused else result), problem


def record(agent, key, sample, window, slug, result):
    """Enter an observation in this run's trace: its `listen_result` event, and its window among the completed ones when it was answered.  Its usage is charged here, not where it was heard, and only when
    this trace is the one that records it (listen_obs.claim; one not in the table is this trace's alone); any other
    trace has it as `reused`, without usage.  Returns (the result as recorded, the charge's problem)."""
    if result is None:
        return None, ''
    mine = not listen_obs.success(result) or listen_obs.claim(listen_obs.table_path(agent.ctx, key), listen_obs.clip_lock(agent.ctx, 'listen'))
    if not mine:
        result = listen_obs.shared_result(result, window)
    problem = agent.charge(result['usage']) if mine and result.get('usage') is not None else ''
    agent.event('listen_result', result=result, obs_key=key, sample=sample, reused=not mine)
    return result, problem


def _names(agent, ids, rule):
    """{cue id: names} the hints tool finds near the cue's readings; only looked up when the rule that reads them is on."""
    if not rule['second_sample']['rules'].get('name_candidate'):
        return {}
    return {h['id']: [n['name'] for n in h['near_names']] for h in agent.hints(ids)['hints'] if h.get('near_names')}


def listen(agent, req, slug, blocks, audits):
    """The agent's listening request, once what it hears is settled: (result, problem).  `blocks` are the blocks that
    hold the asked cues (listen_obs.ask_blocks), `audits` the screen's decision on each (prelisten_dispatch.screen_audit).
    A block the screen answered is not heard.  Each other block is one observation: one `listen_dispatch`, all before any
    hearing, then (taken from the table or heard) one `listen_result` for each sample, the first and, when listen_obs
    .second_sample_reason gives a reason, a second.  The tool result lists the blocks in time order: the block's cues
    and which of them were asked, its window and its hearing (with the second sample and where they differ).  Nothing is
    recorded until everything is heard, so a pass suspended for a rate limit leaves only the dispatches behind."""
    model = m38_model()
    rule = rules('listen_obs')
    clip, prompt = listen_obs.clip_audio_sha256(agent.ctx), listen_obs.prompt_sha256(linked=linked_session(agent.ctx.session))
    ignored = [k for k in ('start', 'end', 'core') if k in req]       # what the ask hears follows from the cues alone

    def sample(block, n):
        audio, core = block['audio'], block['core']                   # the whole block, whoever asked and whatever the screen shows
        key = listen_obs.obs_key(clip, listen_obs.model_id(model), audio, core, 1., prompt, n)
        return key, {'win': listen_obs.window_name(key), 'audio': audio, 'core': core, 'cue_ids': block['cue_ids'],
                     'tempo': 1., 'triggers': [{'reason': req['reason'], 'cue_ids': block['asked']}]}

    heard = []
    for block, audit in zip(blocks, audits, strict=True):
        if audit:
            heard.append((block, None, {'cue_ids': block['cue_ids'], 'asked': block['asked'],
                                        'record': {'status': 'SCREEN_TEXT_ALREADY_VERIFIED'}, 'prelisten': audit}))
            continue
        key, window = sample(block, 0)
        agent.trace['listening_calls'][slug] += 1
        agent.event('listen_dispatch', window=window, model=slug, obs_key=key, sample=0,
                    **({'ignored_request_fields': ignored} if ignored else {}))
        heard.append((block, (key, window), None))
    plan, problem = [], ''
    for block, asked, answered in heard:
        if answered is not None:
            plan.append((answered, [], None))
            continue
        key, window = asked
        result, problem = fetch(agent, key, window, model, slug)
        samples, why = [(key, 0, window, result)], None
        first = result['record'] if result is not None and result['record'].get('status') == 'OK' else None
        readings = {c['id']: [c['text'], agent.jy.text(c['id'])] for c in agent.bcut if c['id'] in block['cue_ids']}
        if first is not None and not problem and (why := listen_obs.second_sample_reason(
                first, block['asked'], readings, _names(agent, block['asked'], rule), rule)):
            key1, window1 = sample(block, 1)
            second, problem = fetch(agent, key1, window1, model, slug)
            samples.append((key1, 1, window1, second))
        plan.append(({'cue_ids': block['cue_ids'], 'asked': block['asked']}, samples, why))
        if problem:
            break
    entries = []
    for head, samples, why in plan:
        recorded = []
        for key, n, window, result in samples:
            result, owed = record(agent, key, n, window, slug, result)
            recorded.append(result)
            problem = problem or owed
        if not samples:
            entries.append(head)
        elif recorded[0] is not None:
            result, second = recorded[0], recorded[1] if len(recorded) > 1 else None
            if second is not None:
                differs = {'differs': listen_obs.differences(result['record'], second['record'])} if second['record'].get('status') == 'OK' else {}
                result = {**result, 'second_sample': {**second, 'reason': why, **differs}}
            entries.append({**head, **result})
    return ({'blocks': entries} if not problem else None), problem


def pending_windows(events):
    """(window, slug, observation key, sample) of every window whose latest listening result is PENDING."""
    latest = {}
    for e in events:
        result = e.get('result') if e.get('event') == 'listen_result' else None
        if isinstance(result, dict) and isinstance(result.get('window'), dict) and isinstance(result.get('record'), dict):
            latest[result['window']['win']] = (result, e)
    return [(r['window'], r['record'].get('slug') or '38m', e['obs_key'], e['sample']) for r, e in latest.values()
            if r['record'].get('status') == 'PENDING']


def settle_pending(agent):
    """Before the final stands: hear the agent's PENDING windows (waiting as the tool says).  Returns (asked_again,
    problem): asked_again when results were handed to the agent, which then gives its final again."""
    windows = pending_windows(agent.trace['events'])
    if not windows:
        return False, ''
    for window, slug, key, sample in windows:
        model = m38_model()
        agent.event('listen_pending_settle', window=window['win'], model=slug)
        result, problem = fetch(agent, key, window, model, slug, wait=True)     # a run before this one may have settled it
        _, owed = record(agent, key, sample, window, slug, result)
        problem = problem or owed
        if problem:
            return False, problem
    agent.event('pending_settled', instruction=PENDING_SETTLED, windows=[w['win'] for w, *_ in windows])
    return True, ''



def window_mai(agent, window) -> list[dict]:
    """MAI-2.5 (with channel + session/danmaku dynamic hotwords) as a co-listener on Step 3 re-listen windows when
    whole-clip MAI is not already in `agent.others`."""
    if 'mai' in (getattr(agent, 'others', None) or {}):
        return []
    if hasattr(agent, 'window_mai_recogniser'):
        return agent.window_mai_recogniser(window)
    ctx = getattr(agent, 'ctx', None)
    if ctx is None or not hasattr(agent, 'other_recognisers'):
        return []
    from . import playbook_step3 as pb
    with pb._clip_lock(ctx, 'witness'):
        records = pb._asr_window_pass(ctx, window['win'], [window], ('mai',), stats_out={})
    if not records:
        return []
    return [{'recogniser': 'mai', 'status': 'OK',
             'text': ''.join(str(seg.get('text') or '') for seg in r.get('segments') or [])}
            for r in records if r.get('provider') == 'mai' and r.get('status') == 'OK']


def cue_readings(agent) -> dict[int, dict[str, str]]:
    """Attach `listen/obs`, `listen/out`, and trace blind-listen records to `agent.bcut` via `evidence_attach`."""
    from . import evidence_attach

    extras = [
        ev["result"] for ev in (agent.trace.get("events") or ())
        if isinstance(ev, dict) and ev.get("event") == "listen_result" and isinstance(ev.get("result"), dict)
    ]
    return evidence_attach.attach_observations(
        agent.bcut, evidence_attach.load_clip_observations(agent.ctx.clip_dir, extras)
    )
