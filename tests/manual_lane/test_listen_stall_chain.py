"""A listening model that gives no answer costs a window a few minutes, then waits as 待听 on the same model.

On Gemini 4 Hydrogen stopped answering on every route: the gateway retried upstream errors and returned
nothing after 170-376 s, the tool recorded that as a 429 QUOTA with a ten-minute wait, and the pass waited four times,
about 66 minutes for one 8 s window.  Admin rulings, with 维护者's correction the same day (no dearer model
when Hydrogen does not answer): the stall is recorded as a STALL (no HTTP status) and asked once more at once over the
model's own channels (AGY, then CPA's own order); when that fails too the window is PENDING (待听) on the same model,
asked again after PENDING_BACKOFF_S, at most PENDING_TOTAL_S (one live day) after it first went pending, and only then
听音缺失 for the final review.  The step waits as a suspension (suspend.py), not in its process.  The clip's other work goes on meanwhile.  A real 429 and a refused balance keep their rules; a
normal answer is unchanged."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from assets.manual_lane.remote import listen_windows as lw
from src.autoslice.manual_lane import step3_evidence, suspend

HYDROGEN = 'Gemini 4 Hydrogen (Low)'
WINDOW = {'win': 'AGC0001', 'audio': [0.0, 8.0], 'core': [0.2, 7.2], 'tempo': 1.0, 'mp3': 'unused'}
LEVEL = {'name': HYDROGEN, 'slug': '38m'}
LINES = '{"lines": [{"start_s": 0.3, "text": "听到了"}]}'


def state():
    return {'exhausted': {}, 'lock': threading.Lock()}


def ask(tmp_path, generate, window=WINDOW, **how):
    status = lw.one((dict(window), LEVEL), outdir=tmp_path, prompt_tpl='test', state=how.pop('state', state()),
                    generate=generate, max_attempts=3, **how)[1]
    return status, json.loads((tmp_path / f"{window['win']}.38m.json").read_text())


def scripted(answers):
    """generate() answering from a script per model name; any other model name fails the test (KeyError)."""
    asked = []

    def generate(_prompt, name, _mp3):
        asked.append(name)
        answer = answers[name].pop(0) if isinstance(answers[name], list) else answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return generate, asked


def test_a_stall_is_asked_once_more_then_the_window_is_pending_on_the_same_model(tmp_path, monkeypatch):
    monkeypatch.setattr(lw.time, 'sleep', lambda _s: pytest.fail('a stall is retried at once'))
    now = [1_000_000.0]
    generate, asked = scripted({HYDROGEN: lw.Stalled('no answer within 68 s')})
    status, record = ask(tmp_path, generate, clock=lambda: now[0])
    assert status == 'PENDING' and asked == [HYDROGEN, HYDROGEN] and record['model'] == HYDROGEN
    assert record['retry_at'] == now[0] + lw.PENDING_BACKOFF_S[0] and record['pending_rounds'] == 1
    assert record['listen_pending'] == lw.LISTEN_PENDING and 'listen_missing' not in record
    assert [t['status'] for t in record['tried']] == ['STALL', 'STALL'] and 'http_status' not in record


def test_a_pending_window_is_heard_again_by_the_same_model_after_its_backoff(tmp_path, monkeypatch):
    monkeypatch.setattr(lw.time, 'sleep', lambda _s: None)
    now = [1_000_000.0]
    generate, asked = scripted({HYDROGEN: [lw.Stalled('no answer'), lw.Stalled('no answer'), LINES]})
    assert ask(tmp_path, generate, clock=lambda: now[0])[0] == 'PENDING'
    now[0] += lw.PENDING_BACKOFF_S[0] - 1          # before its time: not asked
    assert lw.one((dict(WINDOW), LEVEL), outdir=tmp_path, prompt_tpl='test', state=state(), generate=generate,
                  max_attempts=3, clock=lambda: now[0])[1] == 'pending_wait'
    assert asked == [HYDROGEN, HYDROGEN]
    now[0] += 1
    status, record = ask(tmp_path, generate, clock=lambda: now[0])
    assert status == 'OK' and asked == [HYDROGEN] * 3 and record['model'] == HYDROGEN
    assert record['lines'][0]['text'] == '听到了' and [t['status'] for t in record['tried']] == ['STALL', 'STALL']
    assert record['key'] == lw.key_for(WINDOW['audio'], 1.0, HYDROGEN, '38m', 'test')


def test_the_backoff_is_bounded_then_the_window_is_listen_missing(tmp_path, monkeypatch):
    """Rounds after PENDING_BACKOFF_S (its last value repeats), never past PENDING_TOTAL_S (one live day): then 听音缺失,
    still on the same model."""
    monkeypatch.setattr(lw.time, 'sleep', lambda _s: None)
    now = [1_000_000.0]
    generate, asked = scripted({HYDROGEN: lw.Stalled('no answer')})
    waits = []
    for _ in range(500):
        status, record = ask(tmp_path, generate, clock=lambda: now[0])
        if status != 'PENDING':
            break
        waits.append(round(record['retry_at'] - now[0]))
        now[0] = record['retry_at']
    assert waits[:len(lw.PENDING_BACKOFF_S)] == list(lw.PENDING_BACKOFF_S)
    assert set(waits[len(lw.PENDING_BACKOFF_S):-1]) == {lw.PENDING_BACKOFF_S[-1]}
    assert status == 'STALL' and record['listen_missing'] == lw.LISTEN_MISSING and 'retry_at' not in record
    assert set(asked) == {HYDROGEN} and len(asked) == 2 * (len(waits) + 1)
    assert now[0] - record['pending_since'] == lw.PENDING_TOTAL_S == 86400

    # rounds that cost time end at PENDING_TOTAL_S too
    slow, start = [], [2_000_000.0]
    now[0] = start[0]

    def silent(_prompt, name, _mp3, timeout=None):
        slow.append(name)
        now[0] += 250
        raise lw.Stalled('no answer within 250 s')
    window = dict(WINDOW, win='AGC0002')
    for _ in range(500):
        status, record = ask(tmp_path, silent, window=window, clock=lambda: now[0])
        if status != 'PENDING':
            break
        assert record['retry_at'] <= start[0] + lw.PENDING_TOTAL_S
        now[0] = record['retry_at']
    assert status == 'STALL' and record['listen_missing']
    assert now[0] - start[0] <= lw.PENDING_TOTAL_S + 2 * 250          # the last round starts before the limit and costs its calls


def test_a_call_that_never_answers_is_cut_off_by_its_own_bound(tmp_path, monkeypatch):
    """Real time only for the cut-off itself (a thread that never returns is left behind after the call's bound).  The
    window's budget runs on a frozen clock, so how many calls a round makes does not depend on how busy the machine is
    (the budget arithmetic over a moving clock is the test above)."""
    monkeypatch.setattr(lw, 'CALL_BASE_S', 0.4)
    monkeypatch.setattr(lw, 'CALL_MAX_S', 0.4)
    monkeypatch.setattr(lw, 'WINDOW_CAP_S', 1.0)
    monkeypatch.setattr(lw, 'MIN_CALL_S', 0.1)
    asked = []
    stuck_for = 30

    def silent(_prompt, name, _mp3):
        asked.append(name)
        time.sleep(stuck_for)
    started = time.monotonic()
    status, record = ask(tmp_path, silent, clock=lambda: 1_000_000.0)
    # Two calls of 0.4 s each.  What proves the cut-off is the gap to the 30 s (twice) of a call left to run, which a
    # busy machine cannot close; a bound just above the 0.8 s would flip whenever the machine stalls for a second.
    assert time.monotonic() - started < stuck_for / 2 and status == 'PENDING' and asked == [HYDROGEN, HYDROGEN]


def test_a_later_window_of_the_run_is_pending_without_a_call(tmp_path, monkeypatch):
    monkeypatch.setattr(lw.time, 'sleep', lambda _s: None)
    now, run = [1_000_000.0], state()
    generate, asked = scripted({HYDROGEN: lw.Stalled('no answer')})
    first = ask(tmp_path, generate, state=run, clock=lambda: now[0])[1]
    status, second = ask(tmp_path, generate, window=dict(WINDOW, win='AGC0002'), state=run, clock=lambda: now[0])
    assert status == 'PENDING' and asked == [HYDROGEN, HYDROGEN] and run['exhausted'] == {}
    assert second['retry_at'] == first['retry_at'] and second['tried'][0]['error'].startswith('not asked')
    assert second['pending_rounds'] == 0                  # it was not asked: its rounds start when it is


@pytest.mark.parametrize('defer', [True, False])
def test_the_pass_suspends_the_step_on_a_pending_window_unless_the_agent_defers_it(monkeypatch, defer):
    """The subtitle agent goes on (defer_pending) and waits only at its final; other passes suspend the step (suspend.py) until
    the window's retry time instead of sleeping."""
    passes, now = [], [1_000_000.0]
    monkeypatch.setattr(step3_evidence, 'time', SimpleNamespace(time=lambda: now[0]))

    def listen_once(*_a, **_k):
        passes.append(1)
        return [{'win': 'AGC0001', 'status': 'PENDING', 'lines': [], 'retry_at': now[0] + 120}]
    monkeypatch.setattr(step3_evidence, '_listen_once', listen_once)
    if defer:
        records = step3_evidence._listen_pass(None, 'AGC0001', [WINDOW], [LEVEL], defer_pending=True)
        assert records[0]['status'] == 'PENDING' and passes == [1]
    else:
        with pytest.raises(suspend.StepSuspended) as caught:
            step3_evidence._listen_pass(None, 'AGC0001', [WINDOW], [LEVEL], defer_pending=False)
        assert passes == [1] and caught.value.not_before == now[0] + 120 and caught.value.cause == 'stall'


def test_a_real_429_keeps_its_quota_rule(tmp_path):
    class Quota(RuntimeError):
        code, retry_after_seconds = 429, 30
    generate, asked = scripted({HYDROGEN: Quota('429')})
    status, record = ask(tmp_path, generate)
    assert status == 'QUOTA' and asked == [HYDROGEN] and record['http_status'] == 429 and 'listen_pending' not in record


def test_a_refused_balance_keeps_its_quota_rule(tmp_path, monkeypatch):
    """403 insufficient_user_quota: the probe hears the refusal, the model waits as a QUOTA, not as 待听."""
    monkeypatch.setattr(lw.time, 'sleep', lambda _s: None)

    class Refused(RuntimeError):
        code, said = 403, 'insufficient_user_quota，用户额度不足'

    def probe_ask(_name):
        raise Refused('CPA_GEMINI_HTTP_ERROR')
    generate, asked = scripted({HYDROGEN: Refused('CPA_GEMINI_HTTP_ERROR')})
    status, record = ask(tmp_path, generate, probe_ask=probe_ask, cheapest='lite')
    assert status == 'QUOTA' and asked == [HYDROGEN] and 'insufficient_user_quota' in record['error']


def test_a_normal_answer_is_unchanged(tmp_path):
    generate, asked = scripted({HYDROGEN: LINES})
    status, record = ask(tmp_path, generate)
    assert status == 'OK' and asked == [HYDROGEN] and record['model'] == HYDROGEN and record['attempts'] == 1
    assert not {'tried', 'listen_pending', 'listen_missing', 'retry_at'} & set(record)


def test_the_first_level_has_no_fallback_model():
    assert step3_evidence.M38 == {'name': 'gpt-6.3-astra', 'slug': '38m'}


def test_old_code_waited_four_times_ten_minutes_then_quota_new_code_suspends_and_resumes_on_the_same_model(tmp_path,
                                                                                                          monkeypatch):
    """Counter-proof on the ordinary path (step3 _listen_pass over the tool's one()): a gateway that retries upstream
    errors and gives up after 376 s .  The old tool recorded QUOTA 429 + retry in 600 s, the pass waited
    QUOTA_WAITS times (4 x 602 s) for an 8 s window and ended QUOTA.  Now: no QUOTA, no HTTP status; every pass of the step
    ends in a suspension at the window's 待听 retry time (no sleeping, other clips go on), a later run asks again on
    Hydrogen only, and after PENDING_TOTAL_S the window is 听音缺失."""
    now, asked, suspensions = [1_000_000.0], [], []

    def gateway(_prompt, name, _mp3, timeout=None, audio_seconds=None, route_salt=None):
        asked.append(name)
        now[0] += 376 if timeout is None else min(376, timeout)    # its own timeout, or the gateway gives up
        raise TimeoutError('CpaGeminiError: FAILED_OR_AMBIGUOUS')
    monkeypatch.setattr(lw, '_cpa_generate', gateway)
    monkeypatch.setattr(lw.time, 'sleep', lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(step3_evidence, 'time', SimpleNamespace(time=lambda: now[0]))

    def listen_once(*_a, **_k):
        lw.one((dict(WINDOW), LEVEL), outdir=tmp_path, prompt_tpl='test', state=state(), generate=gateway,
               max_attempts=3, clock=lambda: now[0])
        return [json.loads((tmp_path / 'AGC0001.38m.json').read_text())]
    monkeypatch.setattr(step3_evidence, '_listen_once', listen_once)
    started = now[0]
    for _ in range(500):                                    # one run of the step per round, as auto_run starts them
        try:
            record = step3_evidence._listen_pass(None, 'AGC0001', [WINDOW], [LEVEL])[0]
            break
        except suspend.StepSuspended as wait:
            suspensions.append(round(wait.not_before - now[0]))
            now[0] = max(now[0], wait.not_before) + 1
    spent = now[0] - started
    assert record['status'] != 'QUOTA' and 'http_status' not in record, (record['status'], suspensions, round(spent))
    assert record['status'] == 'STALL' and record['listen_missing'] == lw.LISTEN_MISSING and suspensions
    assert set(asked) == {HYDROGEN} and max(suspensions) <= lw.PENDING_BACKOFF_S[-1] + 2
    assert spent <= lw.PENDING_TOTAL_S + lw.window_budget(WINDOW) + 2 * len(suspensions)


@pytest.mark.parametrize('cpa_says', ['503', 'empty 200'])
def test_agy_cooled_and_cpa_failing_is_pending_on_hydrogen_within_the_budget(tmp_path, monkeypatch, cpa_says):
    """The real channel chain.  AGY's cooldown table marks Hydrogen cooled (skipped), and CPA answers Hydrogen with a
    503 (upstream overloaded; the probe hears the same) or an empty 200.  The window is 待听 within window_budget, no
    other model is asked, and a later window of the same run is 待听 without asking Hydrogen.  The old code wrote
    QUOTA (probe down: wait ten minutes)."""
    import types
    import src.autoslice
    from assets.manual_lane.remote import agy_cli
    cooldowns = tmp_path / 'agy-state'
    cooldowns.mkdir()
    (cooldowns / agy_cli.COOLDOWN_FILENAME).write_text(json.dumps({'hydrogen': time.time() + 86400,
                                                                    'neon': time.time() + 86400}))
    monkeypatch.setenv('MANUAL_LANE_AGY_FIRST', '1')
    monkeypatch.setenv(agy_cli.STATE_DIR_ENV, str(cooldowns))
    monkeypatch.setattr(agy_cli, 'resolve_agy_bin', lambda env=None: '/home/user/.local/bin/agy')
    monkeypatch.setattr(agy_cli, 'run_agy', lambda *a, **k: pytest.fail('a cooled family is not run'), raising=False)
    monkeypatch.setattr(lw, '_load_agy_cli', lambda: agy_cli)
    monkeypatch.setenv(lw.REPO_ENV, str(__import__('pathlib').Path(src.autoslice.__file__).parents[2]))
    now, asked = [1_000_000.0], []

    class Overloaded(RuntimeError):
        code, said = 503, 'upstream_overloaded'

    def generate_files(*, model, timeout_seconds, **_kw):
        asked.append(model)
        assert timeout_seconds <= lw.CALL_MAX_S
        now[0] += 5
        if cpa_says == '503':
            raise Overloaded('CPA_GEMINI_HTTP_ERROR')
        return types.SimpleNamespace(text='', receipt={'transport': 'cpa_gemini_native'})
    fake_cg = types.SimpleNamespace(files_body=lambda **kw: {}, generate_files=generate_files)
    monkeypatch.setattr(src.autoslice, 'cpa_gemini_client', fake_cg, raising=False)
    monkeypatch.setitem(__import__('sys').modules, 'src.autoslice.cpa_gemini_client', fake_cg)

    def probe_ask(_name):
        if cpa_says == '503':
            raise Overloaded('CPA_GEMINI_HTTP_ERROR')
        return 'OK'
    monkeypatch.setattr(lw.time, 'sleep', lambda s: now.__setitem__(0, now[0] + s))
    run = state()
    records = []
    for name in ('AGC0001', 'AGC0002'):
        window = {**WINDOW, 'win': name, 'mp3': str(tmp_path / f'{name}.mp3')}
        (tmp_path / f'{name}.mp3').write_bytes(b'mp3')
        started = now[0]
        status = lw.one((window, LEVEL), outdir=tmp_path, prompt_tpl='test', state=run, generate=lw._cpa_generate,
                        max_attempts=3, clock=lambda: now[0], probe_ask=probe_ask, cheapest='lite')[1]
        records.append(json.loads((tmp_path / f'{name}.38m.json').read_text()))
        assert status == 'PENDING' and now[0] - started <= lw.window_budget(window), (status, now[0] - started)
    first, second = records
    assert first['model'] == HYDROGEN and 'http_status' not in first and first['listen_pending']
    assert first['tried'][0]['model'] == HYDROGEN and first['tried'][0]['status'] == 'ERROR'
    assert second['tried'][0]['error'].startswith('not asked')
    assert set(asked) == {HYDROGEN} and asked.count(HYDROGEN) == (1 if cpa_says == '503' else 3)
