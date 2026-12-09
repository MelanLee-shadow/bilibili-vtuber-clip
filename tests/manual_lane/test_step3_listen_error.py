"""A failed listening (provider error, no receipt) goes back to CPA as a tool result; it does not refuse the clip."""
import hashlib
import json
import threading

import pytest

from agent_fakes import AgentCpa, answer_rows
from fakes import FakeRemote, make_ctx, with_cut_probe
from src.autoslice.manual_lane import playbook_step3 as pb, step3_subtitles as step

REQUEST = {'tool': 'listen', 'start': 0, 'end': 2, 'cue_ids': [1], 'reason': '核实读音', 'model': '38m'}
ERROR = {'status': 'ERROR', 'lines': [], 'error': 'CpaGeminiError: CPA_GEMINI_EMPTY_RESPONSE', 'attempts': 3}


def row(text):
    return answer_rows([{'id': 'd001', 'state': 'ADOPT', 'final_text': text, 'confidence': '高',
                         'affects_meaning': False}])


def context(tmp_path, monkeypatch, cpa):
    ctx = with_cut_probe(make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa))
    ctx.session['participants'] = [['single speaker']]
    for name, text in [('bcut', '原句'), ('jianying', '另一句')]:
        path = ctx.clip_dir / f'asr/{name}.srt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'1\n00:00:00,000 --> 00:00:02,000\n{text}\n')
    monkeypatch.setenv('MANUAL_LANE_ADJUDICATE_MODE', 'C')
    monkeypatch.setattr(pb, 'upload_listen_tools', lambda *_args: None)
    return ctx


def trace_of(ctx):
    return json.loads((ctx.clip_dir / 'subs/agent-trace.json').read_text())


def test_error_without_receipt_is_returned_to_cpa_and_the_clip_continues(tmp_path, monkeypatch):
    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [REQUEST]},
                                {'action': 'tools', 'tools': []},
                                {'action': 'draft', 'rows': row('草稿')},
                                {'action': 'final', 'self_check': '听写失败，按文字证据定', 'rows': row('结果')}])
    ctx = context(tmp_path, monkeypatch, cpa)
    monkeypatch.setattr(pb, '_listen', lambda _ctx, windows, *_a: [dict(ERROR, win=windows[0]['win'])])
    assert step._step3_body(ctx).ok
    trace = trace_of(ctx)
    result, = next(e['result'] for e in trace['events'] if e['event'] == 'tool_result')['blocks']
    assert result['usage_unavailable_on_error'] is True and result['usage'] is None
    assert result['record']['error'] == 'CpaGeminiError: CPA_GEMINI_EMPTY_RESPONSE'
    assert result['window']['audio'] == [0.0, 2.7] and 'CPA_GEMINI_EMPTY_RESPONSE' in cpa.prompts[1]
    assert trace['status'] == 'COMPLETE' and trace['listening_calls'] == {'38m': 1, 'argon': 0}
    assert 'completed_listens' not in trace and trace['total_tokens'] == 40     # four text turns, listening 0
    assert '结果' in (ctx.clip_dir / 'subs/final.srt').read_text()


def test_failed_listening_counts_against_the_listening_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(pb, 'MAX_LISTEN_CALLS', 1)
    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [REQUEST, REQUEST]}])
    ctx = context(tmp_path, monkeypatch, cpa)
    monkeypatch.setattr(pb, '_listen', lambda _ctx, windows, *_a: [dict(ERROR, win=windows[0]['win'])])
    assert step._step3_body(ctx).reason == 'CPA_AGENT_CALL_CAP'
    assert trace_of(ctx)['listening_calls'] == {'38m': 1, 'argon': 0}


def test_ok_record_without_receipt_still_refuses_by_name(tmp_path, monkeypatch):
    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [REQUEST]}])
    ctx = context(tmp_path, monkeypatch, cpa)
    monkeypatch.setattr(pb, '_listen', lambda *_args: [{'status': 'OK', 'lines': []}])
    outcome = step._step3_body(ctx)
    assert outcome.reason == 'CPA_AGENT_USAGE_UNKNOWN' and trace_of(ctx)['refusal'] == outcome.reason
    assert len(cpa.calls) == 1


def test_interrupted_run_resumes_over_a_failed_listening_without_usage(tmp_path, monkeypatch):
    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [REQUEST]},
                                {'action': 'draft', 'rows': row('草稿')},
                                {'action': 'final', 'self_check': '复查', 'rows': row('结果')}])
    ctx = context(tmp_path, monkeypatch, cpa)
    monkeypatch.setattr(pb, '_listen', lambda _ctx, windows, *_a: [dict(ERROR, win=windows[0]['win'])])
    original = pb._Agent.finish
    monkeypatch.setattr(pb._Agent, 'finish', lambda *_args: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError, match='interrupted'):
        step._step3_body(ctx)
    monkeypatch.setattr(pb._Agent, 'finish', original)
    monkeypatch.setattr(pb, '_listen', lambda *_args: pytest.fail('listened again on resume'))
    assert step._step3_body(ctx).ok and len(cpa.calls) == 3


def test_agent_listening_uses_the_pipeline_retry_and_reports_earlier_failed_tries(tmp_path, monkeypatch):
    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [REQUEST]},
                                {'action': 'draft', 'rows': row('草稿')},
                                {'action': 'final', 'self_check': '复查', 'rows': row('结果')}])
    ctx = context(tmp_path, monkeypatch, cpa)
    seen = {}

    def listen_pass(_ctx, label, windows, models, **kwargs):
        seen.update(kwargs)
        suffix = hashlib.sha256(models[0]['name'].encode()).hexdigest()[:12]
        ctx.adapters.remote.files[f'{ctx.remote_dir}/listen/out/audio/{label}.{suffix}.receipt.json'] = (
            json.dumps({'usage': {'totalTokenCount': 12}}).encode())
        return [{'win': label, 'status': 'OK', 'lines': [{'start_s': 0, 'text': '听到的话'}], 'attempts': 2}]

    monkeypatch.setattr(pb, '_listen_pass', listen_pass)
    assert step._step3_body(ctx).ok
    assert not seen.get('one_attempt')
    trace = trace_of(ctx)
    result, = next(e['result'] for e in trace['events'] if e['event'] == 'tool_result')['blocks']
    assert result['earlier_failed_attempts_without_receipt'] == 1 and trace['total_tokens'] == 42


def test_listening_tool_retries_an_empty_answer_then_succeeds_and_keeps_the_raw_answer(tmp_path, monkeypatch):
    from assets.manual_lane.remote import listen_windows

    window = {'win': 'AG0001', 'audio': [0., 2.], 'core': [0., 2.], 'tempo': 1., 'mp3': 'unused'}
    model = {'name': 'model', 'slug': '38m'}
    state = {'exhausted': {}, 'lock': threading.Lock()}
    waits, answers = [], [RuntimeError('CPA_GEMINI_EMPTY_RESPONSE'), '{"lines": []}']
    monkeypatch.setattr(listen_windows.time, 'sleep', waits.append)

    def generate(*_args):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert listen_windows.one((window, model), outdir=tmp_path, prompt_tpl='test', state=state,
                              generate=generate, max_attempts=3)[1] == 'OK'
    assert waits == [45] and json.loads((tmp_path / 'AG0001.38m.json').read_text())['attempts'] == 2
    assert (tmp_path / 'AG0001.38m.raw.txt').read_text() == '{"lines": []}'


def test_a_model_that_gives_no_answer_for_minutes_is_not_asked_again_and_the_next_model_is(tmp_path, monkeypatch):
    """2010-05-12: the first level's model returned empty replies after six minutes, three tries a window."""
    from assets.manual_lane.remote import listen_windows

    window = {'win': 'AG0001', 'audio': [0., 2.], 'core': [0., 2.], 'tempo': 1., 'mp3': 'unused'}
    state = {'exhausted': {}, 'lock': threading.Lock()}
    now, asked = [1000.0], []
    monkeypatch.setattr(listen_windows.time, 'sleep', lambda _s: None)

    def generate(_prompt, name, _mp3):
        asked.append(name)
        if name == 'slow':
            now[0] += 370                     # the attempt hangs, then comes back empty
            raise RuntimeError('CPA_GEMINI_EMPTY_RESPONSE')
        return '{"lines": []}'

    level = {'name': 'slow', 'slug': '38m', 'then': ['other']}
    assert listen_windows.one((window, level), outdir=tmp_path, prompt_tpl='test', state=state, generate=generate,
                              max_attempts=3, clock=lambda: now[0])[1] == 'OK'
    assert asked == ['slow', 'other']         # one try of the silent model, not three; then the level's next model
    second = dict(window, win='AG0002')
    assert listen_windows.one((second, level), outdir=tmp_path, prompt_tpl='test', state=state, generate=generate,
                              max_attempts=3, clock=lambda: now[0])[1] == 'OK'
    assert asked == ['slow', 'other', 'other']                     # the next window does not wait for it again
    # a level with no other model records the stall as 待听 on that model (no quota, no ten-minute wait), within the
    # window's budget (listen_windows STALL / PENDING, 2010-06-09)
    alone, state2 = {'name': 'slow', 'slug': 'argon'}, {'exhausted': {}, 'lock': threading.Lock()}
    assert listen_windows.one((window, alone), outdir=tmp_path, prompt_tpl='test', state=state2, generate=generate,
                              max_attempts=3, clock=lambda: now[0])[1] == 'PENDING'
    assert asked.count('slow') == 2 and state2['exhausted'] == {}
    # a quick failure is still a transient error: retried as before
    quick = [RuntimeError('CPA_GEMINI_EMPTY_RESPONSE'), '{"lines": []}']
    def flaky(*_a):
        answer = quick.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    third = dict(window, win='AG0003')
    assert listen_windows.one((third, {'name': 'm', 'slug': '38m'}), outdir=tmp_path, prompt_tpl='test',
                              state={'exhausted': {}, 'lock': threading.Lock()}, generate=flaky, max_attempts=3,
                              clock=lambda: now[0])[1] == 'OK'


class _Down(RuntimeError):
    def __init__(self, said):
        super().__init__('CPA_GEMINI_HTTP_ERROR')
        self.code, self.said = 503, said


def test_first_failure_asks_the_model_and_the_cheapest_model_a_one_line_question(tmp_path, monkeypatch):
    """维护者 2010-05-12: a relay says why a model is down; then it is not asked again and again."""
    from assets.manual_lane.remote import listen_windows

    monkeypatch.setattr(listen_windows.time, 'sleep', lambda _s: None)
    window = {'win': 'AG0001', 'audio': [0., 2.], 'core': [0., 2.], 'tempo': 1., 'mp3': 'unused'}
    said = 'model_unavailable 当前分组「Gemini argon」下模型 暂无可用服务'
    now, asked, probed = [1000.0], [], []

    def generate(_prompt, name, _mp3):
        asked.append(name)
        raise _Down(said)

    def probe_ask(name):
        probed.append(name)
        raise _Down(said)

    state = {'exhausted': {}, 'lock': threading.Lock()}
    alone = {'name': 'm', 'slug': 'argon'}
    how = dict(outdir=tmp_path, prompt_tpl='test', generate=generate, max_attempts=3, clock=lambda: now[0],
               probe_ask=probe_ask, cheapest='lite')
    # a route that says the model has no service (not a quota, not a balance): 待听 on the same model, asked again
    # after the probe's wait (2010-06-09: never a QUOTA wait for this, never another model)
    assert listen_windows.one((window, alone), state=state, **how)[1] == 'PENDING'
    assert asked == ['m'] and probed == ['m', 'lite']          # one try, not three; both one-line questions failed
    record = json.loads((tmp_path / 'AG0001.argon.json').read_text())
    assert said in record['error'] and record['retry_at'] == now[0] + listen_windows.WAIT_DOWN_S
    assert json.loads((tmp_path / listen_windows.PROBE_LOG).read_text())[0]['gateway_down'] is True
    # the whole gateway is down: another model of another level is not asked either, and nothing is probed again
    other = dict(window, win='AG0002')
    assert listen_windows.one((other, {'name': 'n', 'slug': '38m'}), state=state, **how)[1] == 'quota_wait'
    assert asked == ['m'] and probed == ['m', 'lite']


def test_a_model_that_answers_a_one_line_question_is_retried_as_before(tmp_path, monkeypatch):
    from assets.manual_lane.remote import listen_windows

    waits = []
    monkeypatch.setattr(listen_windows.time, 'sleep', waits.append)
    window = {'win': 'AG0001', 'audio': [0., 2.], 'core': [0., 2.], 'tempo': 1., 'mp3': 'unused'}
    answers, probed = [RuntimeError('CPA_GEMINI_EMPTY_RESPONSE'), '{"lines": []}'], []

    def generate(*_a):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    state = {'exhausted': {}, 'lock': threading.Lock()}
    assert listen_windows.one((window, {'name': 'm', 'slug': '38m'}), outdir=tmp_path, prompt_tpl='test', state=state,
                              generate=generate, max_attempts=3, probe_ask=probed.append, cheapest='lite')[1] == 'OK'
    assert probed == ['m'] and waits == [45]       # the model answered the question: not the cheapest, retried once


def test_a_one_line_question_that_only_times_out_does_not_stop_the_model(tmp_path, monkeypatch):
    """2010-05-12 16:41Z one word took 72-333 s and 1-28 s thirteen minutes later: slow is not down."""
    from assets.manual_lane.remote import listen_windows

    monkeypatch.setattr(listen_windows.time, 'sleep', lambda _s: None)
    window = {'win': 'AG0001', 'audio': [0., 2.], 'core': [0., 2.], 'tempo': 1., 'mp3': 'unused'}
    answers = [RuntimeError('CPA_GEMINI_EMPTY_RESPONSE'), '{"lines": []}']

    def generate(*_a):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def probe_ask(_name):
        raise TimeoutError('timed out')

    state = {'exhausted': {}, 'lock': threading.Lock()}
    assert listen_windows.one((window, {'name': 'm', 'slug': '38m'}), outdir=tmp_path, prompt_tpl='test', state=state,
                              generate=generate, max_attempts=3, probe_ask=probe_ask, cheapest='lite')[1] == 'OK'
    assert state['exhausted'] == {}


def test_a_pass_that_probed_writes_only_listening_records_to_all_json(tmp_path, monkeypatch):
    """2010-05-12 18:33Z: the probe's answers were collected into all.json as a record and step 3 crashed reading it."""
    from assets.manual_lane.remote import listen_windows

    monkeypatch.setattr(listen_windows.time, 'sleep', lambda _s: None)
    answers = [RuntimeError('CPA_GEMINI_EMPTY_RESPONSE'), '{"lines": []}']

    def generate(*_a):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    windows = [{'win': 'AG0001', 'audio': [0., 2.], 'core': [0., 2.], 'tempo': 1.}]
    listen_windows.run(windows, [{'name': 'm', 'slug': '38m'}], 'unused.mp4', tmp_path, 'test',
                       excerpt_fn=lambda *_a: tmp_path / 'a.mp3', generate=generate, workers=1,
                       probe_ask=lambda _name: None, cheapest='lite')
    assert (tmp_path / listen_windows.PROBE_LOG).is_file()             # the probe ran and left its answers
    records = json.loads((tmp_path / 'all.json').read_text())
    assert [(r['win'], r['status']) for r in records] == [('AG0001', 'OK')]
    (tmp_path / 'stray.json').write_text('[1]')
    with pytest.raises(SystemExit, match='LISTEN_STRAY_FILES: stray.json'):
        listen_windows.run(windows, [{'name': 'm', 'slug': '38m'}], 'unused.mp4', tmp_path, 'test',
                           excerpt_fn=lambda *_a: tmp_path / 'a.mp3', generate=generate, reuse_only=True, workers=1)


def test_a_probe_that_trickles_past_its_deadline_is_slow_not_down_and_is_not_waited_for(monkeypatch):
    """2010-05-12 18:4xZ: one-word probes stayed open 128-363 s (the client's timeout bounds each read)."""
    import time as real_time
    from assets.manual_lane.remote import listen_windows

    monkeypatch.setattr(listen_windows, "PROBE_TIMEOUT_S", -9.8)       # deadline 0.2 s
    started = real_time.monotonic()
    seen = listen_windows._probe_one("m", lambda _name: real_time.sleep(5), real_time.monotonic)
    assert real_time.monotonic() - started < 2
    assert seen["answered"] is True and "no answer within" in seen["said"]


def test_missing_audio_error_payload_is_unavailable_on_multi_model_and_never_ok_on_single_model(tmp_path, monkeypatch):
    from assets.manual_lane.remote import listen_windows

    monkeypatch.setattr(listen_windows.time, "sleep", lambda _s: None)
    window = {"win": "AG0001", "audio": [0.0, 2.0], "core": [0.0, 2.0], "tempo": 1.0, "mp3": "unused"}
    level = {"name": "stripped", "slug": "38m", "then": ["good"]}
    asked = []

    def generate_level(_prompt, name, _mp3):
        asked.append(name)
        if name == "stripped":
            return '{"lines": [], "error": "No audio attachment received"}'
        return '{"lines": [{"start_s": 0.1, "text": "正常听写"}]}'

    state = {"exhausted": {}, "lock": threading.Lock()}
    assert listen_windows.one((window, level), outdir=tmp_path, prompt_tpl="test", state=state,
                              generate=generate_level, max_attempts=3)[1] == "OK"
    assert asked == ["stripped", "good"]
    assert json.loads((tmp_path / "AG0001.38m.json").read_text())["lines"] == [{"start_s": 0.1, "text": "正常听写"}]

    # Single-model level retries across CPA keys instead of accepting empty lines, and ends ERROR if all strip audio.
    alone = {"name": "Gemini 4 Hydrogen (Low)", "slug": "38m"}
    other = dict(window, win="AG0002")
    assert listen_windows.one((other, alone), outdir=tmp_path, prompt_tpl="test",
                              state={"exhausted": {}, "lock": threading.Lock()},
                              generate=lambda *_a: '{"error": "missing inline audio/mpeg"}',
                              max_attempts=2)[1] == "PENDING"
    rec = json.loads((tmp_path / "AG0002.38m.json").read_text())
    assert rec["status"] == "PENDING" and "missing-audio" in rec["error"]      # never OK; asked again later


def test_a_pending_window_lets_the_agent_go_on_and_is_heard_before_its_final_stands(tmp_path, monkeypatch):
    """listen_windows PENDING (待听, 2010-06-09): the agent gets the window back as not heard yet, with the other
    recognisers, and goes on (no wait in its tool call); at its final the window is heard by the same model (the pass
    now waits), the answer is handed to it, and it gives its final again, which stands."""
    from src.autoslice.manual_lane import playbook_listen

    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [REQUEST]},
                                {'action': 'draft', 'rows': row('草稿')},
                                {'action': 'final', 'self_check': '待听窗还没结果，先按文字证据', 'rows': row('先定')},
                                {'action': 'final', 'self_check': '按补听结果核对', 'rows': row('补听后')}])
    ctx = context(tmp_path, monkeypatch, cpa)
    deferred = []

    def listen(_ctx, windows, model, _label, _on_wait=None, defer_pending=True):
        deferred.append(defer_pending)
        win = windows[0]['win']
        if defer_pending:
            return [{'win': win, 'model': model['name'], 'status': 'PENDING', 'lines': [], 'retry_at': 1.0,
                     'listen_pending': '待听'}]
        suffix = hashlib.sha256(model['name'].encode()).hexdigest()[:12]
        ctx.adapters.remote.files[f'{ctx.remote_dir}/listen/out/audio/{win}.{suffix}.receipt.json'] = (
            json.dumps({'usage': {'totalTokenCount': 12}}).encode())
        return [{'win': win, 'model': model['name'], 'status': 'OK', 'lines': [{'start_s': 0.1, 'text': '补听'}]}]
    monkeypatch.setattr(pb, '_listen', listen)
    assert step._step3_body(ctx).ok
    trace = trace_of(ctx)
    kinds = [e['event'] for e in trace['events']]
    assert deferred == [True, False]                     # the agent's own call did not wait; the final's did
    first, = next(e['result'] for e in trace['events'] if e['event'] == 'tool_result')['blocks']
    assert first['record']['status'] == 'PENDING' and 'other_recognisers' in first
    assert kinds.index('listen_pending_settle') < kinds.index('pending_settled')
    settled = next(e for e in trace['events'] if e['event'] == 'pending_settled')
    assert settled['instruction'] == playbook_listen.PENDING_SETTLED
    assert playbook_listen.PENDING_SETTLED in cpa.prompts[3]          # the agent was told before its second final
    assert playbook_listen.pending_windows(trace['events']) == []
    assert trace['status'] == 'COMPLETE' and '补听后' in (ctx.clip_dir / 'subs/final.srt').read_text()
    assert trace['completed_listens'] and trace['total_tokens'] == 40 + 12
