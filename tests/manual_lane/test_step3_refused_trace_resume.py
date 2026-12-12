"""A subtitle agent's trace left by a channel that gave nothing for a while (quota, balance, a busy gateway) must let the next
attempt of the step after the window go on, with the answers it already paid for reused (step3_refused.py;
three production clips stopped for good on CPA_AGENT_EXISTING_TRACE after a Neon 403 balance refusal).  Ordinary entry
(step3_subtitles._step3_body), fakes only."""
import json
import re
import shutil
from pathlib import Path

import pytest

from agent_fakes import AgentCpa
from fakes import FakeRemote, make_ctx
from test_playbook_vote import _TaggedCpa, _clip
from test_step3_cpa_agent import context, row
from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import channel_facts, playbook_step3 as pb, step3_materials, step3_refused, step3_subtitles as step, suspend
from src.autoslice.manual_lane.step_io import CpaVisionUnavailable

BALANCE_WORDS = 'CPA_NOT_COMPLETE HTTP 403 insufficient_user_quota，用户额度不足'


def refused(call_id, model, effort, words=BALANCE_WORDS, reason='HTTP 403'):
    return {'call_id': call_id, 'model': model, 'effort': effort, 'rc': 1, 'complete': False, 'elapsed_s': 0.1,
            'response_text': '', 'usage': None, 'attempts': 1, 'reason': reason, 'stderr_tail': words, 'http_log': []}


class QuotaCpa(AgentCpa):
    """The model channel as the media host gives it: an answer, or a refusal that opens the channel's window
    (cpa_text.open_channel_window); while a window is open nothing is sent (cpa_text: 'channel window open, not asked')."""

    def __init__(self, *args, refuse_after=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.refuse_after, self.refusing, self.answered, self.sent = refuse_after, True, 0, 0
        self.words, self.reason = BALANCE_WORDS, 'HTTP 403'

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, **extra):
        key = pfc.channel_key('cpa', model)
        if not call_id.startswith('agent'):                  # the reference lookup before the conversation: not under test
            return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort, remote_dir=remote_dir)
        if pfc.window_until(key) or (self.refusing and self.answered >= self.refuse_after):
            if not pfc.window_until(key):
                self.sent += 1
                if self.reason == 'HTTP 403':
                    pfc.open_window(key, pfc.BALANCE, code='insufficient_user_quota')
            return refused(call_id, model, effort, self.words, self.reason)
        self.sent += 1
        self.answered += 1
        return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort, remote_dir=remote_dir,
                           max_output_tokens=extra.get('max_output_tokens'))

    def window_passes(self):
        self.refusing = False
        shutil.rmtree(pfc.window_dir(), ignore_errors=True)


@pytest.fixture(autouse=True)
def windows(tmp_path, monkeypatch):
    monkeypatch.setenv('MANUAL_LANE_CHANNEL_WINDOW_DIR', str(tmp_path / 'channel-windows'))


def trace_of(ctx, name='agent-trace.json'):
    return json.loads((ctx.clip_dir / 'subs' / name).read_text())


def asked(cpa):
    return [c for c in cpa.calls if c.startswith('agent')]


@pytest.mark.parametrize('paid', [0, 2])
def test_the_attempt_after_the_window_goes_on_and_the_paid_answers_are_not_asked_again(tmp_path, monkeypatch, paid):
    """The first call refused (paid=0) and the third refused after two paid answers (paid=2): the same step, asked again."""
    cpa = QuotaCpa(row('结果'), refuse_after=paid)
    ctx = context(tmp_path, monkeypatch, cpa)
    first = step._step3_body(ctx)
    assert first.reason == 'CPA_CALL_FAILED' and trace_of(ctx)['status'] == 'REFUSED' and cpa.answered == paid
    assert pfc.channel_window('cpa', cpa_model(ctx, cpa)) is not None
    sent = cpa.sent
    inside = step._step3_body(ctx)                     # the window is still open: nothing is sent, the step stays unfinished
    assert inside.reason == 'CPA_CALL_FAILED' and cpa.sent == sent and not (ctx.clip_dir / 'subs/final.srt').exists()
    cpa.window_passes()
    after = step._step3_body(ctx)
    assert after.ok, (after.reason, after.note)
    assert asked(cpa) == ['agent-001', 'agent-002', 'agent-003'] and cpa.answered == 3      # no paid answer asked twice
    trace = trace_of(ctx)
    assert trace['status'] == 'COMPLETE' and trace['text_calls'] == 3 and 'refusal' not in trace
    assert trace['refused_after']['count'] == 2 and '结果' in (ctx.clip_dir / 'subs/final.srt').read_text()
    assert not list((ctx.clip_dir / 'subs').glob('agent-trace*.stale-*.json'))


def cpa_model(ctx, cpa):
    return next(e['model'] for e in trace_of(ctx)['events'] if e['event'] == 'cpa_result')


def test_a_trace_an_older_version_left_is_taken_up_by_the_lane_s_mark_of_the_step(tmp_path, monkeypatch):
    """The production traces do not say what the refusal was; the step's suspension (runner: cause_of the failed call) does."""
    cpa = QuotaCpa(row('结果'), refuse_after=1)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    path = ctx.clip_dir / 'subs/agent-trace.json'
    old = json.loads(path.read_text())
    for event in old['events']:
        event.pop('wait', None)
    path.write_text(json.dumps(old))
    cpa.window_passes()
    assert step._step3_body(ctx).reason == 'CPA_AGENT_EXISTING_TRACE'       # nothing says it was a wait
    suspend.mark(ctx.state, 'subtitles', cause=pfc.BALANCE, detail='403')
    assert step._step3_body(ctx).ok and asked(cpa) == ['agent-001', 'agent-002', 'agent-003']


@pytest.mark.parametrize('why', ['unknown', 'other-refusal', 'not-a-wait', 'finished', 'unreadable'])
def test_what_is_not_a_known_wait_keeps_its_refusal_and_its_file(tmp_path, monkeypatch, why):
    cpa = QuotaCpa(row('结果'), refuse_after=1)
    ctx = context(tmp_path, monkeypatch, cpa)
    path = ctx.clip_dir / 'subs/agent-trace.json'
    if why == 'not-a-wait':
        cpa.words, cpa.reason = 'CPA_ANSWER_FILTERED: content_filter', 'FILTERED'
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    old = json.loads(path.read_text())
    if why == 'unknown':                                 # dispatched, no result recorded: never sent again
        old['events'].pop()
    elif why == 'other-refusal':
        old['refusal'] = 'CPA_AGENT_CALL_CAP'
    elif why == 'finished':
        old['status'], old['final_rows'] = 'COMPLETE', []
    path.write_text('{not json' if why == 'unreadable' else json.dumps(old, ensure_ascii=False))
    cpa.window_passes()
    kept, sent = path.read_bytes(), cpa.sent
    out = step._step3_body(ctx)
    if why == 'finished':                                  # a complete trace whose rows do not fit the cues: refused as before
        assert not out.ok
    else:
        assert out.reason == 'CPA_AGENT_EXISTING_TRACE'
    assert path.read_bytes() == kept and cpa.sent == sent and not list(path.parent.glob('*.stale-*'))


def test_turned_down_paid_answers_keep_their_evidence_so_the_refused_trace_is_archived_once_and_the_step_starts_again(tmp_path, monkeypatch):
    cpa = QuotaCpa(row('结果'), refuse_after=2)
    script = list(cpa.responses)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    path = ctx.clip_dir / 'subs/agent-trace.json'
    old = json.loads(path.read_text())
    old['events'][-1]['rejected_answers'] = [{'attempt': 1, 'reason': 'CPA_ANSWER_INCOMPLETE', 'chars': 5, 'usage': {'total_tokens': 7}}]
    old['total_tokens'] += 7
    path.write_text(json.dumps(old, ensure_ascii=False))
    kept = path.read_bytes()
    cpa.window_passes()
    cpa.responses = script[1:]        # the first answer comes back from the call cache; the rest are asked again (their prompts differ by `cached`)
    out = step._step3_body(ctx)
    archived = list(path.parent.glob('agent-trace.stale-*.json'))
    assert out.ok and [a.read_bytes() for a in archived] == [kept]
    assert trace_of(ctx)['status'] == 'COMPLETE' and 'refused_after' not in trace_of(ctx)
    assert step._step3_body(ctx).reason == 'CPA_AGENT_EXISTING_TRACE'          # finished: nothing archived or reopened again
    assert len(list(path.parent.glob('agent-trace.stale-*.json'))) == 1


def test_an_unchanged_refusal_inside_the_window_is_not_archived_or_reopened_in_a_loop(tmp_path, monkeypatch):
    cpa = QuotaCpa(row('结果'), refuse_after=1)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    sent, text_calls = cpa.sent, trace_of(ctx)['text_calls']
    for _ in range(3):
        assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    assert cpa.sent == sent and cpa.answered == 1 and trace_of(ctx)['text_calls'] == text_calls    # the open window: nothing is sent
    assert trace_of(ctx)['refused_after']['count'] == 3 and not list((ctx.clip_dir / 'subs').glob('*.stale-*'))


def test_a_run_of_three_that_one_run_was_refused_in_takes_only_that_run_up_again(tmp_path, monkeypatch):
    """The unseen member: run b of the clip's independent runs, through the ordinary entry (the other two finished)."""
    class OneRun(_TaggedCpa):
        down = True

        def ask(self, *, call_id, **kwargs):
            if call_id.startswith('agentb-') and self.down:
                return refused(call_id, kwargs['model'], kwargs['effort'])
            return super().ask(call_id=call_id, **kwargs)

    cpa = OneRun({'': '多数写法', 'b': '多数写法', 'c': '多数写法'})
    ctx = _clip(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).ok                                   # b gave nothing, the clip goes on with two runs
    assert trace_of(ctx, 'agent-trace.b.json')['status'] == 'REFUSED'
    cpa.down = False
    before = {t: list(c) for t, c in cpa.calls_by_tag.items()}
    assert step._step3_body(ctx).ok
    assert cpa.calls_by_tag[''] == before[''] and cpa.calls_by_tag['c'] == before['c']          # the finished runs asked nothing
    assert trace_of(ctx, 'agent-trace.b.json')['status'] == 'COMPLETE'
    assert [c for c in cpa.calls_by_tag['b'] if c.startswith('agentb-')][-3:] == ['agentb-001', 'agentb-002', 'agentb-003']


def listen_answers():
    request = {'tool': 'listen', 'start': 0, 'end': 2, 'cue_ids': [1], 'reason': '核实读音', 'model': '38m'}
    return [{'action': 'plan', 'doubts': [], 'tools': [request]}, {'action': 'draft', 'rows': row('结果')},
            {'action': 'final', 'self_check': '核对完毕', 'rows': row('结果')}]


def test_a_listening_pass_suspended_for_its_window_is_run_again_by_the_same_trace(tmp_path, monkeypatch):
    import hashlib
    import time

    from src.autoslice.manual_lane import step3_evidence as si
    from src.autoslice.manual_lane.subtitle_models import running

    calls = []

    def once(ctx, label, windows, models, **_kw):
        win = windows[0]['win']
        calls.append(win)
        if len(calls) < 2:
            return [{'win': win, 'status': 'QUOTA', 'retry_at': time.time() + 40, 'lines': [], 'error': '429 on attempt 1'}]
        suffix = hashlib.sha256(models[0]['name'].encode()).hexdigest()[:12]
        ctx.adapters.remote.files[f'{ctx.remote_dir}/listen/out/audio/{win}.{suffix}.receipt.json'] = (
            json.dumps({'usage': {'totalTokenCount': 12}}).encode())
        return [{'win': win, 'status': 'OK', 'lines': [{'start_s': 0.0, 'text': '结果'}]}]

    monkeypatch.setattr(si, '_listen_once', lambda ctx, *a, **k: once(ctx, *a, **k))
    monkeypatch.setattr(pb, 'upload_listen_tools', lambda *_args: None)
    cpa = AgentCpa([], answers=listen_answers())
    ctx = context(tmp_path, monkeypatch, cpa)
    with running('subtitles'), pytest.raises(suspend.StepSuspended):
        step._step3_body(ctx)
    with running('subtitles'):
        out = step._step3_body(ctx)                                    # the same clip, the same trace
    assert out.ok, (out.reason, out.note) and len(calls) == 2
    trace = trace_of(ctx)
    assert trace['listening_calls'] == {'38m': 1, 'argon': 0} and trace['tool_calls'] == 1 and trace['text_calls'] == 3
    assert asked(cpa) == ['agent-001', 'agent-002', 'agent-003'] and trace['status'] == 'COMPLETE'


def test_a_picture_lookup_both_routes_refused_is_run_again_not_the_answers_before_it(tmp_path, monkeypatch):
    seen = []

    def lookup(self, req):
        seen.append(req)
        if len(seen) == 1:
            raise CpaVisionUnavailable('CPA_FALLBACK_FAILED: 原模型 gemini-4-hydrogen 额度不足（HTTP 403 insufficient_user_quota）')
        return {'frames': [{'t': 1.0, 'seen': True, 'answer': '一副墨镜'}]}

    monkeypatch.setattr(pb._Agent, 'lookup', lookup)
    ask = {'tool': 'frame', 't': 1.0, 'question': '戴着什么'}
    answers = [{'action': 'plan', 'doubts': [], 'tools': [ask]}, {'action': 'draft', 'rows': row('结果')},
               {'action': 'final', 'self_check': '核对完毕', 'rows': row('结果')}]
    cpa = AgentCpa([], answers=answers)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED' and trace_of(ctx)['status'] == 'REFUSED'
    assert step._step3_body(ctx).ok and len(seen) == 2 and seen[0] == seen[1] == ask
    assert asked(cpa) == ['agent-001', 'agent-002', 'agent-003'] and trace_of(ctx)['tool_calls'] == 1


def test_a_lookup_failing_for_its_own_reason_is_not_taken_up(tmp_path, monkeypatch):
    def lookup(self, req):
        raise CpaVisionUnavailable('CPA_FALLBACK_FAILED: 原模型 回答被过滤 content_filter；回退模型 也被过滤')

    monkeypatch.setattr(pb._Agent, 'lookup', lookup)
    ask = {'tool': 'frame', 't': 1.0, 'question': '戴着什么'}
    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [ask]}])
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    assert step._step3_body(ctx).reason == 'CPA_AGENT_EXISTING_TRACE'


def deploy(monkeypatch):
    """A deploy that changes the subtitle prompt: a rule added to what every conversation is told."""
    monkeypatch.setattr(step3_materials, 'AGENT_PRINCIPLES', step3_materials.AGENT_PRINCIPLES + '\n新加的一条规则')


def stale_files(ctx, name='agent-trace'):
    return sorted((ctx.clip_dir / 'subs').glob(f'{name}.stale-*.json'))


@pytest.mark.parametrize('paid', [0, 2])
def test_a_trace_of_another_prompt_is_put_aside_and_the_step_starts_again_with_no_deadlock(tmp_path, monkeypatch, paid):
    """14:40: three clips stayed on CPA_AGENT_EXISTING_TRACE after deploys changed what their prompts said."""
    cpa = QuotaCpa(row('结果'), refuse_after=paid)
    script = list(cpa.responses)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    path = ctx.clip_dir / 'subs/agent-trace.json'
    kept = path.read_bytes()
    deploy(monkeypatch)
    sent = cpa.sent
    for _ in range(3):                      # the window is open: a new conversation asks nothing, and is refused as a wait
        assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    assert cpa.sent == sent
    assert [a.read_bytes() for a in stale_files(ctx)] == [kept]               # put aside once, not again every round
    assert trace_of(ctx)['status'] == 'REFUSED' and trace_of(ctx)['input_sha256'] != json.loads(kept)['input_sha256']
    cpa.window_passes()
    cpa.responses = list(script)            # the new conversation is scripted from its first answer
    assert step._step3_body(ctx).ok
    assert trace_of(ctx)['status'] == 'COMPLETE' and len(stale_files(ctx)) == 1
    assert cpa.answered == paid + 3        # the new conversation is asked afresh: its prompts are not the old ones


@pytest.mark.parametrize('state', ['refused', 'dispatch-unknown', 'running', 'complete', 'no-input-recorded'])
def test_a_trace_of_another_prompt_is_put_aside_whatever_state_it_was_left_in(tmp_path, monkeypatch, state):
    """A new conversation is not the dispatch the old one left unknown: that one is not sent again, this one is a new request."""
    cpa = QuotaCpa(row('结果'), refuse_after=1)
    script = list(cpa.responses)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    path = ctx.clip_dir / 'subs/agent-trace.json'
    old = json.loads(path.read_text())
    if state == 'dispatch-unknown':
        old['events'].pop()
    elif state == 'running':
        old['status'] = 'RUNNING'
    elif state == 'complete':
        old.update(status='COMPLETE', final_rows=[])
    if state == 'no-input-recorded':
        del old['input_sha256']
    else:
        old['input_sha256'] = '0' * 64
    path.write_text(json.dumps(old, ensure_ascii=False))
    kept = path.read_bytes()
    cpa.window_passes()
    cpa.responses = list(script)
    out = step._step3_body(ctx)
    assert out.ok, (out.reason, out.note)
    assert [a.read_bytes() for a in stale_files(ctx)] == [kept] and trace_of(ctx)['status'] == 'COMPLETE'
    assert step._step3_body(ctx).reason == 'CPA_AGENT_EXISTING_TRACE'          # finished, same input: kept as before
    assert len(stale_files(ctx)) == 1


def test_what_changes_between_rounds_of_one_version_does_not_make_the_trace_stale_and_paid_answers_stay(tmp_path, monkeypatch):
    """The cause on MOSS answered a round after the trace began, so the prompt gained a reading; the task's
    observed names grow as other clips end.  A run that began keeps the readings and names it began with."""
    now = {'others': {'mai': [{'start_s': 0.0, 'end_s': 2.0, 'text': '原句'}]}, 'observed': '## 切片里多次观察到\n- 甲（2 场）'}
    asked_for = []
    monkeypatch.setattr(pb, 'other_recognitions', lambda _ctx: asked_for.append(1) or now['others'])
    monkeypatch.setattr(channel_facts, 'observed', lambda _task: now['observed'])
    cpa = QuotaCpa(row('结果'), refuse_after=2)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED' and cpa.answered == 2
    first = trace_of(ctx)['input_sha256']
    now['others'] = {**now['others'], 'moss': [{'start_s': 0.0, 'end_s': 2.0, 'text': '原句。'}]}      # a recogniser that came back
    now['observed'] = now['observed'] + '\n- 乙（3 场）'                                               # another clip ended
    cpa.window_passes()
    assert step._step3_body(ctx).ok
    trace = trace_of(ctx)
    assert trace['input_sha256'] == first and trace['refused_after']['count'] == 1 and not stale_files(ctx)
    assert asked(cpa) == ['agent-001', 'agent-002', 'agent-003'] and cpa.answered == 3          # the two paid answers were not asked again
    assert 'moss' not in trace['frozen']['others'] and '乙' not in trace['frozen']['observed']
    assert '"moss"' not in (ctx.clip_dir / 'cpa/agent-003.prompt.txt').read_text(encoding='utf-8') and len(asked_for) == 1
    assert (ctx.clip_dir / 'subs/agent-trace.pre-resume.json').exists()


def test_a_trace_from_before_the_inputs_were_kept_is_given_them_when_it_is_taken_up(tmp_path, monkeypatch):
    cpa = QuotaCpa(row('结果'), refuse_after=1)
    ctx = context(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).reason == 'CPA_CALL_FAILED'
    path = ctx.clip_dir / 'subs/agent-trace.json'
    old = json.loads(path.read_text())
    del old['frozen']
    path.write_text(json.dumps(old, ensure_ascii=False))
    cpa.window_passes()
    assert step._step3_body(ctx).ok and not stale_files(ctx)
    assert set(trace_of(ctx)['frozen']) == set(step3_refused.FROZEN)


def test_a_run_of_three_all_of_another_prompt_start_again_each_with_its_own_stale_file(tmp_path, monkeypatch):
    """The unseen member: the clip's other independent runs (tags b and c), through the ordinary entry; the first
    round finished two of them and refused b, then a deploy changed the prompt."""
    class OneRun(_TaggedCpa):
        down = True

        def ask(self, *, call_id, **kwargs):
            if call_id.startswith('agentb-') and self.down:
                return refused(call_id, kwargs['model'], kwargs['effort'])
            return super().ask(call_id=call_id, **kwargs)

    cpa = OneRun({'': '多数写法', 'b': '多数写法', 'c': '多数写法'})
    ctx = _clip(tmp_path, monkeypatch, cpa)
    assert step._step3_body(ctx).ok
    kept = {n: (ctx.clip_dir / 'subs' / f'agent-trace{n}.json').read_bytes() for n in ('', '.b', '.c')}
    deploy(monkeypatch)
    cpa.down, cpa.turn, before = False, {}, {t: len(c) for t, c in cpa.calls_by_tag.items()}
    out = step._step3_body(ctx)
    assert out.ok, (out.reason, out.note)
    for n in ('', '.b', '.c'):
        assert [a.read_bytes() for a in stale_files(ctx, f'agent-trace{n}')] == [kept[n]]
        assert trace_of(ctx, f'agent-trace{n}.json')['status'] == 'COMPLETE'
    assert all(len(cpa.calls_by_tag[t]) == before.get(t, 0) + 3 for t in ('', 'b', 'c'))


def test_every_input_of_the_prompt_is_a_file_the_clip_owns_or_is_kept_in_the_trace():
    """The guard for inputs that do not exist yet.  A prompt input that a round can change (a recogniser that answers late, the
    names other clips add) makes the same conversation look like another one: the trace says it began with other words and is
    put aside, and what it paid is asked again.  The two that do are in step3_refused.FROZEN and travel in the trace.  Anything a
    new line of `base_prompt` reads must be named here, in one of the two lists, by whoever adds it."""
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(step3_materials.base_prompt)))
    reads = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)} | {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id.isupper()}
    fixed_text = {"'\\n'.join", '(PROMPTS / name).read_text', 'channel.fill', 'json.dumps', 'list', 'clip.get', 'refs.get',
                  'AGENT_PRINCIPLES', 'PROMPTS', 'PRONOUN_RULE', 'work_context.agent_view',
                  'COLLAB_TURN_RULE', 'COLLAB_TURN_RULE.format', 'HOST_LABEL',          # constants the version owns
                  'linked_session', 'participant_description'}                          # pure functions of the clip's session
    kept_in_trace = {'channel_facts.for_subtitles'}                                             # FROZEN['observed']
    assert reads == fixed_text | kept_in_trace, reads ^ (fixed_text | kept_in_trace)
    assert step3_refused.FROZEN == ('others', 'observed')
    # the session the linked-session lines read is the clip's own and is part of the conversation's identity
    assert 'identity = json.dumps([self.base_prompt, clip, ctx.session]' in inspect.getsource(pb._Agent.__init__)
    payload = step3_materials.base_prompt([], [], {'mai': [], 'moss': []}, 1.0, {}, {'status': 'NONE'},
                                          {'leads': [], 'clues': ['x']}, None, '').split('初始转写与片长：')[1]
    keys = set(json.loads(payload))
    assert keys - {'mai', 'moss'} == {'bcut', 'jianying', 'cut_duration_s', 'work_context', 'references', 'reference_clues', 'hook'}


def test_every_tool_the_agent_runs_is_named_here_so_a_new_one_must_say_how_it_is_taken_up_after_a_refusal():
    """The guard for members that do not exist yet.  step3_refused.rewind takes up a trace whose last asked thing was refused
    for a wait; it knows the model call (cpa_dispatch/cpa_result), the listening pass (listen_dispatch/listen_quota_wait) and
    the picture lookup (tool_result error).  A tool that reaches a model or a recogniser on its own would leave another kind of
    tail: adding one makes this list fail until it is classified, and the tests above are the template for its case."""
    source = Path(pb.__file__).read_text(encoding='utf-8')
    tools = set(re.findall(r"tool'?\)? == '(\w+)'", source)) | set(re.findall(r"tool == (agent_frame\.TOOL)", source))
    local = {'danmaku', 'words', 'spelling', 'names', 'hints', 'compare', 'work'}
    reaches_a_channel = {'listen', 'agent_frame.TOOL'}
    assert tools == local | reaches_a_channel, tools ^ (local | reaches_a_channel)


def test_a_one_attempt_listening_call_refused_by_balance_is_asked_again_after_its_window_but_an_unknown_one_never(tmp_path):
    """The hybrid draft's dispatch marker (listen_windows.one, max_attempts=1): a refusal is an answer, a lost reply is not."""
    import threading

    from assets.manual_lane.remote.listen_windows import one

    class Refused(RuntimeError):
        code, said = 403, 'HTTP 403 insufficient_user_quota，用户额度不足'

    window = {'win': 'HY0001', 'audio': [0., 2.], 'core': [0., 2.], 'tempo': 1., 'mp3': 'unused'}
    model = {'name': 'Gemini 4 Hydrogen (High)', 'slug': 'hybrid'}
    now, asked = [1_000_000.0], []

    def gateway(*_args, **_kwargs):
        asked.append(now[0])
        if len(asked) == 1:
            raise Refused('CPA_GEMINI_HTTP_ERROR')
        return json.dumps({'lines': [{'start_s': 0., 'end_s': 2., 'text': '你好'}]})

    def run(outdir):
        return one((dict(window), model), outdir=outdir, prompt_tpl='t', state={'exhausted': {}, 'lock': threading.Lock()},
                   generate=gateway, max_attempts=1, clock=lambda: now[0])
    assert run(tmp_path)[1] == 'QUOTA' and len(asked) == 1
    record = json.loads((tmp_path / 'HY0001.hybrid.json').read_text())
    assert record['status'] == 'QUOTA' and record['retry_at'] > now[0]
    assert run(tmp_path)[1] == 'quota_wait' and len(asked) == 1              # inside the window nothing is sent
    now[0] = record['retry_at'] + 1
    assert run(tmp_path)[1] == 'OK' and len(asked) == 2                       # after it the same window is asked again
    unknown = tmp_path / 'unknown'
    unknown.mkdir()

    def lost(*_args, **_kwargs):
        asked.append('lost')
        raise OSError('response unknown')
    gateway_before = len(asked)
    one((dict(window), model), outdir=unknown, prompt_tpl='t', state={'exhausted': {}, 'lock': threading.Lock()},
        generate=lost, max_attempts=1, clock=lambda: now[0])
    assert one((dict(window), model), outdir=unknown, prompt_tpl='t', state={'exhausted': {}, 'lock': threading.Lock()},
               generate=lost, max_attempts=1, clock=lambda: now[0])[1] == 'dispatch_unknown' and len(asked) == gateway_before + 1


def test_a_hybrid_draft_the_model_refused_suspends_the_step_instead_of_stopping_it(tmp_path, monkeypatch):
    from test_subtitle_hybrid import setup_drafts

    from src.autoslice.manual_lane import step3_evidence, step3_materials

    agents, _seen, _ctx = setup_drafts(tmp_path, monkeypatch)
    until = __import__('time').time() + 600
    monkeypatch.setattr(step3_evidence, '_listen_once', lambda _ctx, _label, windows, _models, **_kw: [
        {'win': w['win'], 'status': 'QUOTA', 'retry_at': until, 'lines': []} for w in windows])
    with pytest.raises(suspend.StepSuspended) as caught:
        step3_materials.prepare_hybrid(agents)
    assert caught.value.cause == pfc.QUOTA and caught.value.not_before == until


@pytest.mark.parametrize('blocks, suspended_at', [(2, 0), (2, 1), (1, 1)],
                         ids=['first block', 'second block', 'second sample of the one block'])
def test_a_listen_suspended_for_its_window_is_run_again_and_every_usage_is_in_the_resumed_trace_exactly_once(
        tmp_path, monkeypatch, blocks, suspended_at):
    """A listen over two blocks (or a second sample) stopped by a rate limit after some of it was heard: the pass is run again by
    the same trace; what was heard is in the clip's table, and its usage is recorded by the trace that records it, once
    (listen_obs.claim), so the trace's total is the text calls and the observations' usage, nothing more or less."""
    import hashlib
    import time

    from fakes import rules_with
    from src.autoslice.manual_lane import step3_evidence as si
    from src.autoslice.manual_lane.subtitle_models import running

    sections = {'blocks': {'cap_s': 5, 'min_s': 1, 'source': 'a test: one cue a block'}}
    if blocks == 1:       # the name rule asks for a second sample of the one cue
        sections = {'second_sample': {'rules': {'sample0_empty': True, 'name_candidate': True}}}
        monkeypatch.setattr(pb._Agent, 'hints', lambda self, ids=None: {'checked_cues': [1], 'hints': [
            {'id': 1, 'near_names': [{'name': '某某', 'spellings': ['某某']}]}]})
    rules_with(tmp_path, monkeypatch, listen_obs=sections)
    calls = []

    def once(ctx, label, windows, models, **_kw):
        win = windows[0]['win']
        calls.append(win)
        if len(calls) == suspended_at + 1:
            return [{'win': win, 'status': 'QUOTA', 'retry_at': time.time() + 40, 'lines': [], 'error': '429 on attempt 1'}]
        suffix = hashlib.sha256(models[0]['name'].encode()).hexdigest()[:12]
        ctx.adapters.remote.files[f'{ctx.remote_dir}/listen/out/audio/{win}.{suffix}.receipt.json'] = (
            json.dumps({'usage': {'totalTokenCount': 12}}).encode())
        return [{'win': win, 'status': 'OK', 'lines': [{'start_s': 0.0, 'text': '结果'}]}]

    monkeypatch.setattr(si, '_listen_once', lambda ctx, *a, **k: once(ctx, *a, **k))
    monkeypatch.setattr(pb, 'upload_listen_tools', lambda *_args: None)
    answers = listen_answers()
    two = row('结果')
    if blocks == 2:
        answers[0]['tools'][0]['cue_ids'] = [1, 2]
        two = [*two, {**two[0], 'id': 'd002'}]
    answers[1]['rows'], answers[2]['rows'] = two, two
    cpa = AgentCpa([], answers=answers)
    ctx = context(tmp_path, monkeypatch, cpa)
    if blocks == 2:
        for name, text in [('bcut', '原句'), ('jianying', '另一句')]:
            (ctx.clip_dir / f'asr/{name}.srt').write_text(
                f'1\n00:00:00,000 --> 00:00:02,000\n{text}\n\n2\n00:00:12,000 --> 00:00:14,000\n{text}\n')
    with running('subtitles'), pytest.raises(suspend.StepSuspended):
        step._step3_body(ctx)
    suspended = trace_of(ctx)
    assert suspended['total_tokens'] == 10 and not [e for e in suspended['events'] if e['event'] == 'listen_result']   # the plan call only: nothing heard is taken
    with running('subtitles'):
        out = step._step3_body(ctx)
    assert out.ok, (out.reason, out.note)
    trace = trace_of(ctx)
    assert trace['listening_calls'] == {'38m': blocks, 'argon': 0} and trace['tool_calls'] == 1 and trace['status'] == 'COMPLETE'
    recorded = [e for e in trace['events'] if e['event'] == 'listen_result']
    assert len(recorded) == 2 and not any(e['reused'] for e in recorded)
    assert sum(e['result']['usage']['totalTokenCount'] for e in recorded) == 24
    assert trace['total_tokens'] == 3 * 10 + 24                       # three text calls and the two observations, each once
    tables = [json.loads(p.read_text()) for p in sorted((ctx.clip_dir / 'listen/obs').glob('*.json'))]
    assert len(tables) == 2 and all(t['usage_recorded'] for t in tables)
    assert sum(t['result']['usage']['totalTokenCount'] for t in tables) == 24
