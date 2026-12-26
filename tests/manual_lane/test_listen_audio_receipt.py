"""A listening answer whose receipt shows the audio was not consumed is not heard (h1212-audio-receipt-gate).

12-12 15:26-17:28Z the relay pool behind CPA's Gemini route dropped the inline audio: 19 Gemini 4 Hydrogen Low windows
came back 200 with invented lines from a prompt counted at 355-358 tokens whatever the window (12-11 production: about
+30 tokens per audio second), once 「抱歉，未检测到附件音频文件，无法进行听写。」, and listen_windows recorded every one as OK.
The provider's own receipt says how much audio it took in (provider_failure_class.gemini_audio_check).  These tests drive
the production call path (listen_windows._cpa_generate -> cpa_gemini_client) with only the HTTP boundary faked: the
answer without its audio is a STALL (asked once more, then 待听 on the same model), its receipt and ledger row say
AUDIO_NOT_CONSUMED, a one-attempt draft may be asked again, and an OK record whose kept receipt says so is not reused."""
import base64
import hashlib
import io
import json
import threading
from types import SimpleNamespace

import pytest

from assets.manual_lane.remote import listen_windows as lw
from src.autoslice import cpa_gemini_client, provider_failure_class as pfc
from src.autoslice.manual_lane import playbook_listen

HYDROGEN = 'Gemini 4 Hydrogen (Low)'
LEVEL = {'name': HYDROGEN, 'slug': '38m'}
LINES = '{"lines": [{"start_s": 0.4, "text": "因为我也不知道"}]}'
WITNESS_USAGE = {'candidatesTokenCount': 10329, 'promptTokenCount': 358, 'totalTokenCount': 10687}   # FAULT W001
HEARD_USAGE = {'promptTokenCount': 1689, 'candidatesTokenCount': 106, 'thoughtsTokenCount': 480, 'promptTokensDetails': [
    {'modality': 'TEXT', 'tokenCount': 1278}, {'modality': 'AUDIO', 'tokenCount': 411}]}
SUFFIX = hashlib.sha256(HYDROGEN.encode()).hexdigest()[:12]
# the witness request's text: 633 characters, 278 of them Han, the transport's own instructions included
_TRANSPORT = len(cpa_gemini_client.files_body(prompt='', model=HYDROGEN, files=[])['contents'][0]['parts'][0]['text'])
PROMPT = '听' * 278 + 'a' * (355 - _TRANSPORT)


class Answer(io.BytesIO):
    def __init__(self, usage):
        super().__init__(json.dumps({'candidates': [{'content': {'parts': [{'text': LINES}]}}], 'usageMetadata': usage,
                                     'modelVersion': 'gemini-4-hydrogen'}).encode())
        self.status = 200
        self.headers = {'X-CPA-TRACE-ID': '1765553213-db9b553105358a40-request'}


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    """The CPA boundary answering every request with `usage`; returns (set usage, ledger rows, requests seen)."""
    for name, value in {cpa_gemini_client.ENABLE_ENV: '1', 'CPA_BASE_URL': 'https://fake-cpa.invalid',
                        'CPA_API_KEY': 'synthetic-gateway-token',
                        'AUTOSLICE_CPA_GEMINI_LEDGER': str(tmp_path / 'ledger.jsonl')}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(lw, '_load_agy_cli', lambda: None)       # the CPA leg only: AGY has no audio count to check
    usage, seen = {'now': WITNESS_USAGE}, []
    monkeypatch.setattr(cpa_gemini_client, '_open', lambda request, **_kw: (seen.append(request), Answer(usage['now']))[1])

    def ledger():
        return [json.loads(line) for line in (tmp_path / 'ledger.jsonl').read_text().splitlines()]
    return usage, ledger, seen


def window(tmp_path, name='W001'):
    (tmp_path / 'audio').mkdir(exist_ok=True)
    mp3 = tmp_path / 'audio' / f'{name}.mp3'
    mp3.write_bytes(b'\xff\xf3fake-mp3-frames')
    return {'win': name, 'audio': [60.8, 74.5], 'core': [61.2, 74.1], 'tempo': 1.0, 'mp3': str(mp3)}


def ask(tmp_path, win, **how):
    state = {'exhausted': {}, 'lock': threading.Lock()}
    status = lw.one((dict(win), LEVEL), outdir=tmp_path, prompt_tpl=PROMPT, state=state, **how)[1]
    return status, json.loads((tmp_path / f"{win['win']}.38m.json").read_text())


def test_the_audio_reaches_the_model_client_as_the_window_s_own_bytes_whatever_type_the_window_holds_it_in(tmp_path, gateway):
    """The window's `mp3` is a str (it is read back from JSON); listen_windows hands the model clients a Path (`Path(mp3)` in
    _cpa_generate) and the real cpa_gemini_client reads it.  Only the HTTP boundary is faked."""
    usage, _ledger, seen = gateway
    usage['now'] = HEARD_USAGE
    win = window(tmp_path)
    assert isinstance(win['mp3'], str)
    status, record = ask(tmp_path, win, max_attempts=1)
    assert status == 'OK' and record['lines'] and len(seen) == 1
    parts = json.loads(seen[0].data)['contents'][0]['parts']
    assert [p['inline_data']['data'] for p in parts if 'inline_data' in p] == [base64.b64encode(b'\xff\xf3fake-mp3-frames').decode()]


def test_an_answer_without_its_audio_is_a_stall_not_heard(tmp_path, monkeypatch, gateway):
    monkeypatch.setattr(lw.time, 'sleep', lambda _s: pytest.fail('a stall is asked again at once'))
    _usage, ledger, seen = gateway
    status, record = ask(tmp_path, window(tmp_path), max_attempts=3)
    assert status == 'PENDING' and record['status'] == 'PENDING' and record['lines'] == []
    assert len(seen) == 2 and [t['status'] for t in record['tried']] == ['STALL', 'STALL']
    assert all(pfc.AUDIO_NOT_CONSUMED in t['error'] for t in record['tried'])
    rows = [r for r in ledger() if r['status'] != 'DISPATCH_RESERVED']
    assert [r['status'] for r in rows] == [pfc.AUDIO_NOT_CONSUMED] * 2
    assert rows[0]['audio_check']['verdict'] == pfc.NOT_CONSUMED and rows[0]['audio_check']['basis'] == 'total'
    assert rows[0]['audio_check']['seconds'] == pytest.approx(13.7) and rows[0]['usage']['promptTokenCount'] == 358
    receipt = json.loads((tmp_path / 'audio' / f'W001.{SUFFIX}.receipt.json').read_text())
    assert receipt['status'] == pfc.AUDIO_NOT_CONSUMED and receipt['usage'] == rows[-1]['usage']


def test_the_same_answer_with_its_audio_counted_is_heard(tmp_path, gateway):
    usage, ledger, _seen = gateway
    usage['now'] = HEARD_USAGE
    status, record = ask(tmp_path, window(tmp_path), max_attempts=3)
    assert status == 'OK' and record['lines'][0]['text'] == '因为我也不知道'
    row = ledger()[-1]
    assert row['status'] == 'RESPONDED' and row['prompt_tokens_by_modality'] == {'TEXT': 1278, 'AUDIO': 411}
    assert row['audio_check']['verdict'] == pfc.CONSUMED and row['audio_check']['basis'] == 'modality'
    assert lw.reusable(tmp_path / 'W001.38m.json', window(tmp_path), LEVEL, PROMPT)


def test_a_one_attempt_draft_answered_without_audio_is_asked_again_by_a_later_run(tmp_path, gateway):
    """The hybrid draft asks once per run (an unknown dispatch is not resent); an answer without the audio is a known
    outcome, so the next run asks again instead of stopping at dispatch_unknown."""
    usage, _ledger, seen = gateway
    win = window(tmp_path, 'HYBRID1')
    status, record = ask(tmp_path, win, max_attempts=1)
    assert status == 'STALL' and record['listen_missing'] and len(seen) == 1
    assert not list(tmp_path.glob('.HYBRID1.38m*.dispatched'))
    usage['now'] = HEARD_USAGE
    status, record = ask(tmp_path, win, max_attempts=1)
    assert status == 'OK' and len(seen) == 2


def test_an_ok_record_whose_kept_receipt_shows_no_audio_is_not_reused(tmp_path):
    """A record written before the gate (the 12-12 sandbox, 11-18..11-25 production) keeps its OK and its receipt, which
    holds the totals only: worked out from them, the window is asked again; a heard one is reused as before."""
    win = window(tmp_path)
    key = lw.key_for(win['audio'], 1.0, HYDROGEN, '38m', PROMPT)
    (tmp_path / 'W001.38m.json').write_text(json.dumps({**{k: win[k] for k in ('win', 'audio', 'core', 'tempo')},
        'model': HYDROGEN, 'slug': '38m', 'key': key, 'status': 'OK', 'lines': json.loads(LINES)['lines']}))
    body = cpa_gemini_client.files_body(prompt=PROMPT, model=HYDROGEN, files=[tmp_path / 'audio/W001.mp3'],
                                        generation_config={'maxOutputTokens': 65536})
    (tmp_path / 'audio' / f'W001.{SUFFIX}.request.json').write_text(json.dumps(body, ensure_ascii=False))
    receipt = tmp_path / 'audio' / f'W001.{SUFFIX}.receipt.json'
    receipt.write_text(json.dumps({'transport': 'cpa_gemini_native', 'status': 'RESPONDED', 'usage': WITNESS_USAGE}))
    assert not lw.reusable(tmp_path / 'W001.38m.json', win, LEVEL, PROMPT)
    receipt.write_text(json.dumps({'transport': 'cpa_gemini_native', 'status': 'RESPONDED',
                                   'usage': {'promptTokenCount': 1727, 'candidatesTokenCount': 106}}))
    assert lw.reusable(tmp_path / 'W001.38m.json', win, LEVEL, PROMPT)
    receipt.write_text(json.dumps({'transport': 'agy_cli', 'status': 'RESPONDED', 'usage': {'input_tokens': 13815}}))
    assert lw.reusable(tmp_path / 'W001.38m.json', win, LEVEL, PROMPT)


def test_the_agent_trace_counts_windows_answered_without_audio(tmp_path):
    """The step's PROCESS.md accounting line (playbook_step3.finish) shows the trace's audio_not_consumed."""
    events = []

    def no_receipt(*_a):
        raise OSError('no receipt')
    agent = SimpleNamespace(trace={}, event=lambda kind, **_kw: events.append(kind),
                            other_recognisers=lambda _w: [],
                            ctx=SimpleNamespace(remote_dir='/r', clip_dir=tmp_path,
                                                adapters=SimpleNamespace(remote=SimpleNamespace(get=no_receipt))))
    win = {'win': 'AGC0001', 'audio': [0.0, 8.0]}
    tried = [{'model': HYDROGEN, 'status': 'STALL', 'error': 'CpaGeminiError: AUDIO_NOT_CONSUMED (answered without the audio)'}]
    result, problem = playbook_listen.heard(agent, win, LEVEL, '38m', [{'status': 'PENDING', 'model': HYDROGEN,
                                                                        'tried': tried * 2}])
    assert problem == '' and result['record']['status'] == 'PENDING'
    assert agent.trace['audio_not_consumed'] == {'AGC0001': 2}


def test_a_kept_unheard_receipt_hands_the_window_over_without_a_tool_failure(tmp_path):
    """The receipt of an answer without its audio is kept (its spend is charged), but its text is no evidence: the agent
    gets the window as not heard with the other recognisers, not LISTEN_TOOL_FAILED for a missing raw answer."""
    receipt = {'transport': 'cpa_gemini_native', 'status': pfc.AUDIO_NOT_CONSUMED, 'usage': WITNESS_USAGE,
               'text_sha256': hashlib.sha256(LINES.encode()).hexdigest()}

    def get(remote, local):
        if not remote.endswith('.receipt.json'):
            raise OSError('no raw answer kept for an unheard call')
        local.write_text(json.dumps(receipt))
    agent = SimpleNamespace(trace={}, event=lambda _kind, **_kw: None, usage_known=bool,
                            other_recognisers=lambda _w: [{'source': 'asr:mai@win', 'text': '因为我也不知道'}],
                            ctx=SimpleNamespace(remote_dir='/r', clip_dir=tmp_path,
                                                adapters=SimpleNamespace(remote=SimpleNamespace(get=get))))
    tried = [{'model': HYDROGEN, 'status': 'STALL', 'error': 'CpaGeminiError: AUDIO_NOT_CONSUMED (answered without the audio)'}]
    result, problem = playbook_listen.heard(agent, {'win': 'AGC0001', 'audio': [0.0, 8.0]}, LEVEL, '38m',
                                            [{'status': 'PENDING', 'model': HYDROGEN, 'tried': tried * 2}])
    assert problem == '' and result['usage'] == WITNESS_USAGE and 'raw_response' not in result
    assert result['other_recognisers'] and agent.trace['audio_not_consumed'] == {'AGC0001': 2}


def test_late_http_200_receipt_keeps_usage_and_pending_queue_entry(tmp_path):
    events, charges = [], []
    receipt = {'status': 'RESPONDED', 'http_status': 200, 'usage': HEARD_USAGE,
               'text_sha256': hashlib.sha256(LINES.encode()).hexdigest()}

    def get(remote, local):
        if not remote.endswith('.receipt.json'):
            raise FileNotFoundError(remote)
        local.write_text(json.dumps(receipt))

    agent = SimpleNamespace(trace={}, event=lambda kind, **kw: events.append({'event': kind, **kw}),
                            usage_known=bool, charge=lambda usage: charges.append(usage) or '',
                            other_recognisers=lambda _w: [], ctx=SimpleNamespace(remote_dir='/r', clip_dir=tmp_path,
                            adapters=SimpleNamespace(remote=SimpleNamespace(get=get))))
    win = {'win': 'W001', 'audio': [0.0, 8.0]}
    result, problem = playbook_listen.heard(agent, win, LEVEL, '38m', [{'status': 'PENDING', 'model': HYDROGEN}])
    assert problem == '' and 'raw_response' not in result
    _, owed = playbook_listen.record(agent, 'binding', 0, win, '38m', result)
    assert owed == '' and charges == [HEARD_USAGE]
    assert playbook_listen.pending_windows(events) == [(win, '38m', 'binding', 0)]
