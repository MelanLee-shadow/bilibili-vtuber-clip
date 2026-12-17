"""Three more records that are written per call or per step and refused when found, after the subtitle trace's :
the next ordinary attempt must be able to go on when the record's route or input is no longer the deployed one, with what was
paid kept and counted once.  1: a prepared focused review call whose model or effort a deploy changed; 2: the budget of
rejected answers of a call id a new conversation reuses; 3: the cost summary's reading of the trace's copies and archives.
Ordinary entries, fakes only."""
import json
import re
from pathlib import Path

import pytest
import test_cpa_terminal_recovery as tcr
from test_cpa_terminal_recovery import _start
from test_cost_summary import PAID, SUB, sol, write
from test_playbook_vote import _TaggedCpa, _clip
from test_review_doubt_authority import _row
from test_step3_cpa_agent import context, row
from test_step3_refused_trace_resume import QuotaCpa, asked, deploy, stale_files, trace_of, windows  # noqa: F401  (the autouse window directory)

from src.autoslice.manual_lane import cost_summary as cost, doubt_policy, stage_package as sp, step3_refused, step3_subtitles as step, step_io
from src.autoslice.manual_lane.runner import run_clip



@pytest.fixture(autouse=True)
def _isolate_from_post_review_listening(monkeypatch):
    """As in test_cpa_terminal_recovery: the review's own call is under test, not the rounds of listening after it."""
    monkeypatch.setattr(sp, '_finish_or_wide', lambda ctx, record, process: sp._finish(ctx, cpa=record['cpa'], process=process))


# ---- 1: the focused review call -------------------------------------------------------------------------------------------
def deployed(monkeypatch, *, model=None, effort=None):
    """A deploy that changes the review's model or effort (lane_rules cpa.model / effort.purposes.review)."""
    real = step_io._cpa_settings_of

    def settings(purpose):
        m, e, tokens, note = real(purpose)
        return (model or m, effort or e, tokens, note) if purpose == 'review' else (m, e, tokens, note)

    monkeypatch.setattr(step_io, '_cpa_settings_of', settings)
    monkeypatch.setattr(sp, '_cpa_settings_of', settings)


def focused(ctx, call_id='review-held'):
    return [c for c in ctx.state.data['review']['cpa'] if c['call_id'] == call_id]


@pytest.mark.parametrize('change', [{'model': 'gpt-6.1-sol'}, {'effort': 'xhigh'}])
def test_a_prepared_focused_call_with_no_answer_is_prepared_afresh_when_a_deploy_changes_its_route(tmp_path, monkeypatch, change):
    """The question went out and the process died before the answer was kept (result unknown); then a deploy changed the review's
    model or effort.  Another route is another request: the call is put aside as `.stale-1` and asked once on the deployed one."""
    ctx, steps, _, remote, main_original = _start(tmp_path, monkeypatch)
    old_prompt = (ctx.clip_dir / 'cpa/review-held.prompt.txt').read_bytes()
    deployed(monkeypatch, **change)
    before = len(remote.requests)
    outcome = run_clip(ctx, steps)
    assert outcome.stopped_at is None, outcome
    assert len(remote.requests) == before + 1 and not doubt_policy.is_hold(_row(ctx))
    asked_as = remote.requests[-1]
    assert asked_as.get('model') == change.get('model', 'gpt-6.2-sol')
    if 'effort' in change:
        assert asked_as['reasoning']['effort'] == 'xhigh'
    calls = ctx.state.data['review']['cpa']
    assert [c['call_id'] for c in calls] == ['review', 'review-held.stale-1', 'review-held'] and calls[2]['complete'] is True
    assert (ctx.clip_dir / 'cpa/review-held.stale-1.prompt.txt').read_bytes() == old_prompt
    assert (ctx.clip_dir / 'cpa/review-held.prompt.txt').exists() and 'rc' not in calls[1]
    assert all(p.read_bytes() == v for p, v in main_original.items())
    again = len(remote.requests)
    _remove = ctx.clip_dir / 'pkg/REVIEW.md'
    _remove.unlink(missing_ok=True)
    assert run_clip(ctx, steps).stopped_at is None and len(remote.requests) == again      # settled: not asked again
    assert len(focused(ctx)) == 1 and not (ctx.clip_dir / 'cpa/review-held.stale-2.prompt.txt').exists()


def test_the_route_unchanged_a_result_unknown_call_is_not_sent_again_and_nothing_is_put_aside(tmp_path, monkeypatch):
    """Control: the deployed route is the prepared one and the remote's answer cannot be read back: stopped, nothing sent."""
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    remote.recovery_rc = 1
    before = len(remote.requests)
    outcome = run_clip(ctx, steps)
    assert outcome.stopped_at == 9 and outcome.reason == 'CPA_CALL_FAILED' and len(remote.requests) == before
    assert not list((ctx.clip_dir / 'cpa').glob('review-held.stale-*')) and len(focused(ctx)) == 1


def test_a_focused_call_with_a_terminal_answer_is_reused_whatever_the_deployed_route(tmp_path, monkeypatch):
    """Control: an answer the lane already has is reused when the route changes after it; the call is not put aside."""
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch, crash=False)
    assert run_clip(ctx, steps).stopped_at is None
    sent = len(remote.requests)
    (ctx.clip_dir / 'pkg/REVIEW.md').unlink()
    deployed(monkeypatch, model='gpt-6.1-sol', effort='xhigh')
    assert run_clip(ctx, steps).stopped_at is None and len(remote.requests) == sent
    assert [c['call_id'] for c in ctx.state.data['review']['cpa']] == ['review', 'review-held']
    assert not list((ctx.clip_dir / 'cpa').glob('*.stale-*'))


def failed(ctx, reason, attempts, budget):
    event = focused(ctx)[0]
    event.update(rc=1, complete=False, reason=reason, attempts=attempts, budget_attempts=budget, stderr_tail=reason, stream=True)
    ctx.state.save()


def test_a_channel_failure_of_the_old_route_is_asked_again_on_the_deployed_one(tmp_path, monkeypatch):
    """A refusal of the channel (resumable) recorded under the old model: the deployed route asks, once, and puts the old one aside."""
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    failed(ctx, 'HTTP 429', 3, 3)
    deployed(monkeypatch, model='gpt-6.1-sol')
    before = len(remote.requests)
    assert run_clip(ctx, steps).stopped_at is None and len(remote.requests) == before + 1
    assert [c['call_id'] for c in ctx.state.data['review']['cpa']] == ['review', 'review-held.stale-1', 'review-held']


def test_a_recorded_failure_that_is_not_a_channel_failure_stays_stopped_whatever_the_route(tmp_path, monkeypatch):
    """Control (the bound this change keeps): the provider's own refusal of the request (401) is a result, not a prepared call."""
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    failed(ctx, 'HTTP 401', 1, 1)
    deployed(monkeypatch, model='gpt-6.1-sol')
    before = len(remote.requests)
    outcome = run_clip(ctx, steps)
    assert outcome.stopped_at == 9 and outcome.reason == 'CPA_CALL_FAILED' and len(remote.requests) == before
    assert not list((ctx.clip_dir / 'cpa').glob('review-held.stale-*'))


def test_the_wide_round_focused_call_is_prepared_afresh_too_and_its_own_targets_are_kept(tmp_path, monkeypatch):
    """The unseen member: another call id and target key of the same function (`review-wide-held-N`, the post-review rounds)."""
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    record = ctx.state.data['review']
    call = dict(call_id='review-wide-held-1', target_key='wide_held_ids_1', addition='\n补听材料')
    with monkeypatch.context() as died:
        died.setattr(sp, '_ask_cpa', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('died after the question was prepared')))
        with pytest.raises(RuntimeError):
            sp._focused_terminal(ctx, record, ['d493'], **call)
    prepared = focused(ctx, 'review-wide-held-1')
    assert len(prepared) == 1 and 'rc' not in prepared[0]
    first = (ctx.clip_dir / 'cpa/review-wide-held-1.prompt.txt').read_bytes()
    deployed(monkeypatch, effort='xhigh')
    remote.streams.append(tcr._complete_stream('{"fixes": {}, "holds": [], "notes": []}'))
    before = len(remote.requests)
    got = sp._focused_terminal(ctx, record, [], **call)            # the lane's own re-entry asks with no ids: the saved targets are used
    assert not hasattr(got, 'reason') and got['complete'] is True and len(remote.requests) == before + 1
    assert record['wide_held_ids_1'] == ['d493'] and [c['call_id'] for c in record['cpa']][-2:] == ['review-wide-held-1.stale-1', 'review-wide-held-1']
    assert (ctx.clip_dir / 'cpa/review-wide-held-1.stale-1.prompt.txt').read_bytes() == first
    assert focused(ctx, 'review-held')[0]['call_id'] == 'review-held'


# ---- 2: the budget of rejected answers ------------------------------------------------------------------------------------
def spent(ctx, name, n=10):
    """What an earlier conversation's call `name` left: n answers turned down (step_io._ask_cpa_model: one request each)."""
    for k in range(1, n + 1):
        (ctx.clip_dir / 'cpa' / f'{name}.rejected-{k}.completion.txt').write_text('{"cut', encoding='utf-8')


def test_a_new_conversation_does_not_inherit_the_spent_budget_of_the_old_ones_calls(tmp_path, monkeypatch):
    """The old conversation's agent-001 spent its ten requests on answers turned down; a deploy changed the prompt; the new
    conversation asks another question under the same call id and has its own ten."""
    cpa = QuotaCpa(row('结果'), refuse_after=0)
    script = list(cpa.responses)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    spent(ctx, 'agent-001')
    deploy(monkeypatch)
    cpa.window_passes()
    cpa.responses = list(script)
    out = step._step3_body(ctx)
    assert out.ok, (out.reason, out.note)
    assert asked(cpa)[-3:] == ['agent-001', 'agent-002', 'agent-003'] and trace_of(ctx)['status'] == 'COMPLETE'
    cpa_dir = ctx.clip_dir / 'cpa'
    assert not list(cpa_dir.glob('agent-001.rejected-*')) and len(list(cpa_dir.glob('agent-001.stale-1.rejected-*.completion.txt'))) == 10
    assert len(stale_files(ctx)) == 1


def test_the_same_conversation_keeps_counting_its_budget_and_stops_when_it_is_spent(tmp_path, monkeypatch):
    """Control: no deploy between the rounds, so the same question is asked again and its ten requests are not given back."""
    cpa = QuotaCpa(row('结果'), refuse_after=0)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    spent(ctx, 'agent-001')
    cpa.window_passes()
    sent = cpa.sent
    out = step._step3_body(ctx)
    assert out.reason != '' and not out.ok and cpa.sent == sent                   # nothing was asked: CPA_ANSWER_BUDGET_SPENT
    assert len(list((ctx.clip_dir / 'cpa').glob('agent-001.rejected-*'))) == 10 and not stale_files(ctx)


def test_each_of_three_runs_puts_aside_only_its_own_rejected_answers(tmp_path, monkeypatch):
    """The unseen members: the clip's other independent runs (tags b and c) through the ordinary entry, a deploy between rounds."""
    cpa = _TaggedCpa({'': '多数写法', 'b': '多数写法', 'c': '多数写法'})
    ctx = _clip(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).ok
    for tag in ('', 'b', 'c'):
        spent(ctx, f'agent{tag}-001')
    spent(ctx, 'agentb-001--fallback', 2)
    deploy(monkeypatch)
    cpa.turn = {}
    out = step._step3_body(ctx)
    assert out.ok, (out.reason, out.note)
    cpa_dir = ctx.clip_dir / 'cpa'
    for tag in ('', 'b', 'c'):
        assert not list(cpa_dir.glob(f'agent{tag}-001.rejected-*'))
        assert len(list(cpa_dir.glob(f'agent{tag}-001.stale-1.rejected-*.completion.txt'))) == 10
    assert len(list(cpa_dir.glob('agentb-001--fallback.stale-1.rejected-*'))) == 2


def test_every_call_the_conversations_ask_is_under_an_id_the_archive_knows(tmp_path, monkeypatch):
    """The guard for call ids that do not exist yet: the archive puts aside the rejected answers of the ids it knows
    (step3_refused.CALLS); a conversation that asks under another family of ids, whose answers a new conversation would then count
    against its own budget, turns this red."""
    cpa = _TaggedCpa({'': '多数写法', 'b': '多数写法', 'c': '多数写法'})
    ctx = _clip(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).ok
    known = [re.compile(step3_refused.CALLS.format(tag=t) + r'\.prompt\.txt') for t in ('', 'b', 'c')]
    ids = sorted(p.name for p in (ctx.clip_dir / 'cpa').glob('agent*.prompt.txt'))
    assert ids and all(any(k.fullmatch(n) for k in known) for n in ids), ids


# ---- 3: the cost summary --------------------------------------------------------------------------------------------------
def listen(n):
    return {'event': 'listen_result', 'result': {'usage': {'input_tokens': n, 'output_tokens': 1}, 'record': {'status': 'OK'}}}


def cpa_result(call_id, n, **fields):
    return {'event': 'cpa_result', **sol(call_id, n, 1, **fields)}


def clip_with_traces(tmp_path):
    """One clip: the old conversation (stale-1: agent-001 and agent-002 paid, one listening pass), the new one (agent-001 came
    from the call cache, agent-002 asked again and paid, the old pass came from the shared cache, another pass paid), and the copy
    taken when the new one was taken up."""
    old = [cpa_result('agent-001', 1001), cpa_result('agent-002', 1002), listen(1003)]
    heard_again = {'event': 'listen_result', 'result': {'usage': {'input_tokens': 1003, 'output_tokens': 1}, 'shared_cache': True}}
    new = [cpa_result('agent-001', 1001, cached=True), cpa_result('agent-002', 2002), heard_again, listen(2003)]
    write(tmp_path / 'subs/agent-trace.stale-1.json', {'status': 'REFUSED', 'events': old})
    write(tmp_path / 'subs/agent-trace.json', {'status': 'COMPLETE', 'events': new})
    write(tmp_path / 'subs/agent-trace.pre-resume.json', {'status': 'REFUSED', 'events': new})
    state = {'steps': {'subtitles': {'status': 'DONE', 'reason': '', 'products': {}, 'note': '', 'at': PAID + 'T01:00:00Z',
                                     'cpa': [sol('agent-002', 2002, 1, purpose='subtitle-agent')]}}}
    return state


def inputs_of(calls):
    return sorted(c.tokens.input for c in calls)


def test_every_real_request_is_counted_once_whatever_copies_and_archives_the_trace_has(tmp_path):
    state = clip_with_traces(tmp_path)
    # paid: old agent-001 (1001), old agent-002 (1002), listening 1003 once, new agent-002 (2002), listening 2003;
    # not paid again: the cached agent-001 of the new conversation, the copy `.pre-resume`
    assert inputs_of(cost.summarize_clip(state, tmp_path)) == [1001, 1002, 1003, 2002, 2003]


def test_the_daily_total_counts_the_same_requests_once(tmp_path, monkeypatch):
    monkeypatch.setenv('MANUAL_LANE_SOL_PAID_AFTER', SUB)
    write(tmp_path / 'state/c1.json', clip_with_traces(tmp_path / 'clips/c1'))
    for name in ('agent-trace.json', 'agent-trace.pre-resume.json', 'agent-trace.stale-1.json'):
        doc = json.loads((tmp_path / 'clips/c1/subs' / name).read_text())
        for event in doc['events']:
            event['at'] = PAID + 'T02:00:00Z'
        write(tmp_path / 'clips/c1/subs' / name, doc)
    assert inputs_of(cost._daily_calls(tmp_path, PAID)) == [1001, 1002, 1003, 2002, 2003]


def test_a_clip_with_one_record_counts_as_before(tmp_path):
    write(tmp_path / 'subs/agent-trace.json', {'events': [cpa_result('agent-001', 11), listen(12)]})
    write(tmp_path / 'subs/agent-trace.b.json', {'events': [cpa_result('agentb-001', 13)]})
    assert inputs_of(cost.summarize_clip({}, tmp_path)) == [11, 12, 13]


def test_every_trace_file_the_step_writes_is_named_for_the_cost_summary(tmp_path, monkeypatch):
    """The guard for copies and archives that do not exist yet.  The summary reads a trace file only when its name is one it
    knows (`TRACE_FILE`: the run's own, or an archived conversation) and leaves the resume's copy alone.  The step's own cycle
    (refused, taken up again, put aside) writes every kind of file there is; a new kind of copy or archive that the step writes
    but the summary does not know turns this red, instead of being counted twice or not at all."""
    cpa = QuotaCpa(row('结果'), refuse_after=2)
    script = list(cpa.responses)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    cpa.window_passes()
    assert step._step3_body(ctx).ok                                        # taken up again: `.pre-resume`
    deploy(monkeypatch)
    cpa.responses = list(script)
    assert step._step3_body(ctx).ok                                        # another prompt: `.stale-1`
    names = sorted(p.name for p in (ctx.clip_dir / 'subs').glob('agent-trace*'))
    assert names == ['agent-trace.json', 'agent-trace.pre-resume.json', 'agent-trace.stale-1.json'], names
    counted = [n for n in names if cost.TRACE_FILE.fullmatch(n)]
    assert counted == ['agent-trace.json', 'agent-trace.stale-1.json']
    assert [n for n in names if n not in counted] == ['agent-trace.pre-resume.json']
