"""A subtitle agent's trace that the next attempt of the step cannot simply go on from: left because a model channel gave
nothing for a while (rewind), or recorded for another input than the attempt's own (stale).

An attempt ends this way when its model call is refused (quota, a spent balance, a busy gateway: provider_failure_class
WAITING_KINDS, the lane's one definition of a channel that is waited for, the one suspend.cause_of reads), when its picture
lookup finds both routes refused, or when its listening pass is suspended for a window (suspend.StepSuspended).  The last
thing it asked got a known "no", never an answer, so nothing is unknown about it, and everything before it was settled and
paid.  The next attempt of the step, once the channel's window has passed, goes on from the last settled event: the paid
answers stay in the trace and are not asked again, the refused tail is dropped (kept in `refused_after`), and the tool
requests it cut off are run again (`replay`).  The refused call that also spent tokens on turned-down answers, whose cost
evidence the trace must keep, is the one case of this input that is archived (`archive`) and the step starts a new one; the
answers it paid come back from the call cache.  A settled part that `resume` does not recognise (an answer's bytes changed, an
event of a kind it does not know) is not archived: the refusal stays and the file is left as it is, for a person to read.

A trace of another input (`stale`: a deploy changed the prompt, a recogniser answered late, anything else) is archived the
same way whatever its status, and the step opens a new conversation: it is not the dispatch the old one left unknown, so
nothing is sent twice.  The prompt's two inputs that change between rounds of one version (`FROZEN`: the whole-clip
recognisers' readings, the task's observed names) are kept in the trace and read back from it (`frozen`), so a round that
changes them does not make the trace stale.

Everything else keeps the old refusal (playbook_step3._pick_up): a finished trace, a dispatch with no recorded result
(unknown, never sent again, same input), a refusal that is not a wait (a per-clip guard, a protocol error, a filtered
answer), a file that cannot be read.  Taking a trace up again does not hide a window that is still open: the model's channel
then refuses without a request (cpa_text.py), the trace is refused again with the same tail, and the next round tries again.
"""
from __future__ import annotations

import json
import os
import re

from .. import provider_failure_class as pfc
from . import channel_facts, suspend
from .srt_text import _json_from_text
from .step_io import _cpa_ok, _write_atomic

STEP = 'subtitles'
REFUSAL = 'CPA_CALL_FAILED'
CALLS = r'agent{tag}-\d+(--fallback)?'    # the call ids a conversation asks under (playbook_step3.ask; `--fallback` is step_io._ask_cpa's)
FROZEN = ('others', 'observed')       # the prompt inputs a round of one version can change: kept in the trace once started


def wait_of(call):
    """The `cpa_result` event's field for a failed call: the kind of wait it ended on ('' when it is not one)."""
    return {} if _cpa_ok(call) else {'wait': suspend.cause_of([call]) or ''}


def waited(agent, event):
    """Whether the failed model call `event` ended on a channel that gives nothing for a while.  The attempt recorded it;
    a trace from before that was recorded has the lane's own mark on the step (runner: suspend.cause_of the failed call)."""
    kind = event.get('wait')
    if kind is not None:
        return kind in pfc.WAITING_KINDS
    return (suspend.suspended_steps(agent.ctx.state).get(STEP) or {}).get('cause') in pfc.WAITING_KINDS


def failed(result):
    """Whether a recorded tool result is the attempt's error record, {'error': ...} (playbook_step3.tools: a request that
    could not be answered, a source that could not be read, a lookup both routes refused).  It holds nothing to check."""
    return isinstance(result, dict) and set(result) == {'error'}


def unrunnable(event):
    """Whether a `tool_result` event answers a request that is not an object: `tools` counts it and records the error alone,
    with no `tool_request` before it."""
    return event.get('event') == 'tool_result' and not isinstance(event.get('request'), dict) and failed(event.get('result'))


def words_stand(agent, result):
    """Whether a recorded `words` result still holds: the word rows it listed are the clip's.  An error record lists none."""
    if not isinstance(result, dict) or failed(result):
        return True
    current = agent.word_rows()
    if result.get('available') != bool(current):
        return False
    for word in result.get('words', []):
        index = word.get('index')
        if type(index) is not int or not 0 <= index < len(current) or dict(current[index], index=index) != word:
            return False
    return True


def _tail(agent, old):
    """Where the unanswered, known-refused tail of `old` starts, else None."""
    events = old.get('events') if isinstance(old, dict) else None
    if (not events or not isinstance(events, list) or not all(isinstance(e, dict) for e in events)
            or old.get('input_sha256') != agent.identity or old.get('status') not in ('REFUSED', 'RUNNING')
            or old.get('refusal', REFUSAL) != REFUSAL):
        return None
    n, last = len(events), events[-1]
    if last.get('event') == 'cpa_result':      # the model call: dispatched, answered "no"
        asked = events[-2] if n > 1 else {}
        return n - 2 if (last.get('rc') != 0 and asked.get('event') == 'cpa_dispatch'
                         and asked.get('call_id') == last.get('call_id') and waited(agent, last)) else None
    i = n
    while i and events[i - 1].get('event') == 'listen_quota_wait':      # a listening pass suspended for its window
        i -= 1
    if old['status'] == 'RUNNING':
        k = i                                   # one `listen_dispatch` for each block of the request, all before any hearing
        while k and events[k - 1].get('event') == 'listen_dispatch':
            k -= 1
        return k - 1 if i < n and k < i and k > 0 and events[k - 1].get('event') == 'tool_request' else None
    result = last.get('result')               # a picture lookup that found both routes refused (CpaVisionUnavailable)
    return n - 2 if (n > 1 and last.get('event') == 'tool_result' and events[-2].get('event') == 'tool_request'
                     and last.get('request') == events[-2].get('request') and failed(result)
                     and pfc.classify_text(str(result['error'])) in pfc.WAITING_KINDS) else None


def _unfinished(settled, request):
    """The tool requests of the last answer from `request` on, the ones the cut-off lookup belonged to, else None."""
    answers = [i for i, e in enumerate(settled) if e.get('event') == 'cpa_result']
    try:
        tools = _json_from_text(settled[answers[-1]]['response']).get('tools')
    except (IndexError, KeyError, ValueError, AttributeError):
        return None
    done = sum(e.get('event') == 'tool_result' for e in settled[answers[-1] + 1:])
    return tools[done:] if isinstance(tools, list) and done < len(tools) and tools[done] == request else None


def _paid_turned_down(result):
    """Whether the refused call's `cpa_result` event records answers it turned down but paid for."""
    return any(isinstance(r, dict) and r.get('usage') is not None for r in result.get('rejected_answers') or [])


def _healed(old, cut):
    """`old` without its tail, running again, its counters as before the tail was asked; None when that cannot be done."""
    events = old['events']
    tail = events[cut:]
    healed = {k: v for k, v in old.items() if k not in ('refusal', 'detail')}
    healed.update(events=events[:cut], status='RUNNING', replay=[])
    try:
        if tail[0]['event'] == 'cpa_dispatch':
            healed['text_calls'] = old['text_calls'] - int(tail[1]['requests'])
        else:
            healed['tool_calls'] = old['tool_calls'] - 1
            healed['listening_calls'] = dict(old['listening_calls'])
            for dispatch in (e for e in tail[1:] if e['event'] == 'listen_dispatch'):
                healed['listening_calls'][dispatch['model']] -= 1
            healed['replay'] = _unfinished(events[:cut], tail[0]['request'])
            if healed['replay'] is None:
                return None
    except (KeyError, TypeError, ValueError):
        return None
    healed['refused_after'] = {'count': int((old.get('refused_after') or {}).get('count', 0)) + 1, 'tail': tail}
    return healed


def rewind(agent, old):
    """True when `old` was taken up again (`agent.trace` is its settled part, or a new trace after the refused one was
    archived), False when it keeps its refusal.  The one archive of a trace of this input is the refused call that also spent
    tokens on turned-down answers (their cost evidence stays in the file); a settled part `resume` does not recognise is not
    archived but kept, so the attempt refuses it as before and nothing is asked again."""
    cut = _tail(agent, old)
    if cut is None:
        return False
    if old['events'][cut]['event'] == 'cpa_dispatch' and _paid_turned_down(old['events'][cut + 1]):
        if old['status'] == 'REFUSED':
            archive(agent)
        return old['status'] == 'REFUSED'
    healed = _healed(old, cut)
    return healed is not None and agent.resume(healed)


def archive(agent):
    """The trace file put aside as `<trace>.stale-N.json` (the one name for every trace not gone on from); a new one starts.
    A trace of another input also takes the answers its calls turned down with it (`<call>.stale-N.rejected-K...`): a call's
    budget of requests (cpa_ledger, read by step_io._ask_cpa_model) belongs to the question it was asked, and the
    new conversation reuses the numbers `agent-001...` for other questions.  The same input keeps its count (a rewind)."""
    n = 1 + len(list(agent.path.parent.glob(f'{agent.path.stem}.stale-*.json')))
    try:
        began_with = json.loads(agent.path.read_text(encoding='utf-8')).get('input_sha256')
    except (OSError, ValueError, AttributeError):
        began_with = agent.identity
    os.replace(agent.path, agent.path.with_name(f'{agent.path.stem}.stale-{n}.json'))
    if began_with != agent.identity:
        mine = re.compile(CALLS.format(tag=agent.tag) + r'\.rejected-\d+\.completion\.txt')
        for path in sorted((agent.ctx.clip_dir / 'cpa').glob('*.rejected-*.completion.txt')):
            if mine.fullmatch(path.name):       # with cpa_ledger's record of the question it answered (`.asked.json`)
                for one in (path, path.with_name(path.name.removesuffix('.completion.txt') + '.asked.json')):
                    if one.exists():
                        one.rename(one.with_name(one.name.replace('.rejected-', f'.stale-{n}.rejected-', 1)))
    agent.save()


def restart(agent, old):
    """True when `old` is a trace of another input than this attempt's (a dict that records none, or a different one), whatever
    its status: it is archived and a new conversation starts.  Not the dispatch an old trace left unknown: that stays refused."""
    if not isinstance(old, dict) or old.get('input_sha256') == agent.identity:
        return False
    archive(agent)
    return True


def snapshot(agent):
    """The trace as this attempt took it up, kept once (`<trace>.pre-resume.json`)."""
    path = agent.path.with_name(agent.path.stem + '.pre-resume.json')
    if not path.exists():
        _write_atomic(path, agent.path.read_text(encoding='utf-8'))


def inputs(ctx, paths, recognitions):
    """The `FROZEN` inputs of this attempt: those the first of the clip's traces that recorded them began with, else the
    current ones (`recognitions(ctx)`: the whole-clip recognisers' readings; the task's observed names)."""
    for path in paths:
        try:
            held = json.loads(path.read_text(encoding='utf-8')).get('frozen')
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(held, dict) and set(held) == set(FROZEN) and isinstance(held['observed'], str):
            return dict(held)
    return {'others': recognitions(ctx), 'observed': channel_facts.observed(ctx.clip_dir.parent.parent)}


def replay(agent):
    """The lookups a taken-up trace was cut off from, run again: None, or the refusal when they fail."""
    requests = agent.trace.pop('replay', None)
    problem = agent.tools(requests) if requests else ''
    return agent.refuse(problem, 'requested evidence failed or the per-clip guard was reached') if problem else None
