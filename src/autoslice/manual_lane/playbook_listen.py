"""The subtitle agent's listening results, and its PENDING (待听) windows settled before its final stands.

A window whose model gave no answer comes back PENDING (listen_windows STALL / PENDING, admin rulings 2010-06-09): the
same model is asked again later, never a dearer one.  The agent is not held for it: it gets the other recognisers and
goes on.  When it gives its final, every window it asked for that is still PENDING is heard now (the pass waits as the
tool says, bounded by listen_windows.PENDING_BACKOFF_S / PENDING_TOTAL_S), the new results are handed to it as tool
results, and it gives its final again.  A window the tool ends as 听音缺失 is handed over the same way (its record
says to settle it from the whole clip)."""
from __future__ import annotations

import hashlib
import json

from .step3_evidence import ARGON, M38
from .step_io import _local

PENDING_SETTLED = ('你此前请求的听音里有「待听」的窗，终审前已用同一模型补听（结果见上面最新的 listen_result）。'
                   '按补听结果核对这些窗涉及的句，必要时修订，再给出 final；补听仍是「听音缺失」的，按全片上下文定字。')


def heard(agent, window, model, slug, records):
    """The agent's tool result for one listening pass of one window: (result, problem)."""
    if records is None or len(records) != 1:
        agent.event('listen_failed', records=records)
        return None, 'CPA_AGENT_USAGE_UNKNOWN'
    record = records[0]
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
            agent.argon_down = agent.argon_down or (slug, record['status']) == ('argon', 'UNAVAILABLE')
        agent.event('listen_result', result=result)
        return result, ''
    problem = agent.charge(receipt.get('usage'))
    result = {'window': window, 'record': record, 'usage': receipt.get('usage'), 'receipt': str(local)}
    earlier = record.get('attempts')
    if type(earlier) is int and earlier > 1:    # the receipt is the last try's; earlier failed tries have none
        result['earlier_failed_attempts_without_receipt'] = earlier - 1
    if record.get('status') == 'OK':
        agent.trace.setdefault('completed_listens', []).append(
            {'start': window['audio'][0], 'end': window['audio'][1], 'model': slug})
    else:
        raw_remote = f"{agent.ctx.remote_dir}/listen/out/{window['win']}.{slug}.raw.txt"
        raw_local = _local(agent.ctx, f"listen/raw/{window['win']}.{slug}.txt")
        try:
            agent.ctx.adapters.remote.get(raw_remote, raw_local)
            raw = raw_local.read_text(encoding='utf-8')
        except (OSError, ValueError, RuntimeError) as exc:
            agent.event('listen_raw_missing', error=str(exc))
            agent.event('listen_result', result=result)
            return None, 'LISTEN_TOOL_FAILED'
        if hashlib.sha256(raw.encode('utf-8')).hexdigest() != receipt.get('text_sha256'):
            agent.event('listen_raw_mismatch', path=str(raw_local))
            agent.event('listen_result', result=result)
            return None, 'LISTEN_TOOL_FAILED'
        result['raw_response'] = raw
    agent.event('listen_result', result=result)
    return result, problem


def pending_windows(events):
    """(window, slug) of every window whose latest listening result is PENDING."""
    latest = {}
    for e in events:
        result = e.get('result') if e.get('event') == 'listen_result' else None
        if isinstance(result, dict) and isinstance(result.get('window'), dict) and isinstance(result.get('record'), dict):
            latest[result['window']['win']] = result
    return [(r['window'], r['record'].get('slug') or '38m') for r in latest.values()
            if r['record'].get('status') == 'PENDING']


def settle_pending(agent):
    """Before the final stands: hear the agent's PENDING windows (waiting as the tool says).  Returns (asked_again,
    problem): asked_again when results were handed to the agent, which then gives its final again."""
    windows = pending_windows(agent.trace['events'])
    if not windows:
        return False, ''
    for window, slug in windows:
        model = M38 if slug == '38m' else ARGON
        agent.event('listen_pending_settle', window=window['win'], model=slug)
        _result, problem = heard(agent, window, model, slug, agent._hear(window, model, slug, wait=True))
        if problem:
            return False, problem
    agent.event('pending_settled', instruction=PENDING_SETTLED, windows=[w['win'] for w, _ in windows])
    return True, ''
