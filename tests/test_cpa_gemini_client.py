"""Offline gateway contract; no real credential, provider or socket is used."""
from __future__ import annotations

from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
from pathlib import Path
import sys
import urllib.error

import pytest

from src.autoslice import cpa_gemini_client as cpa


HEARD = {'promptTokenCount': 44, 'candidatesTokenCount': 3,    # an answer to audio: the official receipt counts it
         'promptTokensDetails': [{'modality': 'TEXT', 'tokenCount': 12}, {'modality': 'AUDIO', 'tokenCount': 32}]}


class Response(io.BytesIO):
    def __init__(self, text='accepted', trace='1729850000-0123456789abcdef-request', usage=None):
        super().__init__(json.dumps({'candidates': [{'content': {'parts': [{'text': text}]}}],
            'usageMetadata': usage or {'promptTokenCount': 12, 'candidatesTokenCount': 3}}).encode())
        self.status = 200
        self.headers = {'X-CPA-TRACE-ID': trace}


@pytest.fixture
def environment(tmp_path, monkeypatch):
    for name in ('GEMINI_API_KEY', 'GEMINI_API_KEY_2', 'GEMINI_API_KEY_3', 'GEMINI_KEY_BACKUP',
                 'AUTOSLICE_CPA_USAGE_FILE', 'AUTOSLICE_CPA_GEMINI_AUTH_TIERS'):
        monkeypatch.delenv(name, raising=False)
    values = {cpa.ENABLE_ENV: '1', 'CPA_BASE_URL': 'https://fake-cpa.invalid',
        'CPA_API_KEY': 'synthetic-gateway-token', 'AUTOSLICE_CPA_GEMINI_LEDGER': str(tmp_path / 'ledger.jsonl')}
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


def rows(environment):
    return [json.loads(line) for line in Path(environment['AUTOSLICE_CPA_GEMINI_LEDGER']).read_text().splitlines()]


def historical(name):
    path = Path(__file__).parent / 'fixtures/cpa_gemini_baseline' / (name + '.py.txt')
    fullname = 'src.autoslice._cpa_baseline_' + name
    loader = SourceFileLoader(fullname, str(path))
    spec = importlib.util.spec_from_loader(fullname, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[fullname] = module
    loader.exec_module(module)
    return module


@pytest.mark.parametrize('attachments', [[], [(b'\x00whole-audio\xff', 'audio/mpeg')]])
def test_native_text_and_exact_inline_audio(environment, attachments):
    captured = []
    def server(request, **kwargs):
        captured.append(request)
        return Response(usage=HEARD if attachments else None)
    completion = cpa.generate(prompt='same question', model='gemini-3.8-flash', purpose='offline',
        inline_parts=attachments, environment=environment, opener=server)
    assert completion.text == 'accepted'
    request = captured[0]
    assert request.full_url == 'https://fake-cpa.invalid/v1beta/models/gemini-3.8-flash:generateContent'
    assert request.get_header('X-goog-api-key') is None
    assert request.get_header('Authorization') == 'Bearer synthetic-gateway-token'
    body = json.loads(request.data)
    assert body['contents'][0]['parts'][0] == {'text': 'same question'}
    if attachments:
        import base64
        part = body['contents'][0]['parts'][1]['inline_data']
        assert base64.b64decode(part['data']) == attachments[0][0]
        assert part['mime_type'] == attachments[0][1]
    ledger = rows(environment)
    assert [row['status'] for row in ledger] == ['DISPATCH_RESERVED', 'RESPONDED']
    assert ledger[0]['request_id'] == ledger[1]['request_id']
    assert ledger[1]['key_tier'] == ledger[1]['cost_usd'] == ledger[1]['upstream_attempts'] == 'UNKNOWN'
    assert 'synthetic-gateway-token' not in json.dumps(ledger)
    assert 'same question' not in json.dumps(ledger)


@pytest.mark.parametrize('status,delay', [(429, 7200), (503, None), (403, None)])
def test_cooldown_quota_and_server_failure_are_not_client_retries(environment, status, delay):
    calls = []
    def server(request, **kwargs):
        calls.append(request)
        headers = {'Retry-After': str(delay)} if delay is not None else {}
        raise urllib.error.HTTPError(request.full_url, status, 'synthetic', headers, io.BytesIO(b'not logged'))
    with pytest.raises(cpa.CpaGeminiError) as error:
        cpa.generate(prompt='q', model='gemini-3.8-flash', purpose='offline',
            environment=environment, opener=server)
    assert error.value.code == status
    assert error.value.retry_after_seconds == delay
    assert len(calls) == 1
    assert rows(environment)[-1]['status'] == 'HTTP_ERROR'
    assert rows(environment)[-1]['retry_after_seconds'] == delay


def test_what_the_gateway_said_is_kept_with_key_like_strings_masked(environment):
    key = environment['CPA_API_KEY']
    said = {'error': {'code': 'model_unavailable', 'message': '当前分组「Gemini group」下模型 gemini-3.1-flash-lite '
                      f'暂无可用服务，请稍后重试。 key {key} (request id: 202611141638012493410758268d9d62n1sCa25)'}}
    def server(request, **kwargs):
        raise urllib.error.HTTPError(request.full_url, 503, 'synthetic', {},
                                     io.BytesIO(json.dumps(said, ensure_ascii=False).encode()))
    with pytest.raises(cpa.CpaGeminiError) as error:
        cpa.generate(prompt='q', model='gemini-3.1-flash-lite', purpose='offline',
            environment=environment, opener=server)
    assert error.value.said.startswith('model_unavailable 当前分组「Gemini group」')
    assert '暂无可用服务' in str(error.value)
    ledger = json.dumps(rows(environment), ensure_ascii=False)
    assert '暂无可用服务' in ledger
    assert key not in ledger and key not in str(error.value)
    assert '202611141638012493410758268d9d62n1sCa25' not in ledger


def test_fake_cpa_503_to_paid_is_one_gateway_call_and_one_accounted_attempt(environment):
    # This simulates the server's routing outcome, not a claim about live CPA.
    upstream = []
    gateway = []
    environment['AUTOSLICE_CPA_GEMINI_AUTH_TIERS'] = json.dumps({'0123456789abcdef': 'paid'})
    def server(request, **kwargs):
        gateway.append(request)
        upstream.extend([('subscription', 503), ('free', 429), ('paid', 200)])
        return Response()
    result = cpa.generate(prompt='q', model='gemini-4-hydrogen', purpose='offline',
        environment=environment, opener=server)
    assert len(gateway) == 1 and len(upstream) == 3
    terminal = rows(environment)[-1]
    assert terminal['key_tier'] == 'paid'
    assert terminal['cost_usd'] == terminal['upstream_attempts'] == 'UNKNOWN'
    assert result.receipt['identity_model'] == 'gemini-4-hydrogen'


def test_failed_paid_attempt_is_also_accounted(environment):
    environment['AUTOSLICE_CPA_GEMINI_AUTH_TIERS'] = json.dumps({'0123456789abcdef': 'paid'})
    def server(request, **kwargs):
        raise urllib.error.HTTPError(request.full_url, 503, 'synthetic',
            {'X-CPA-TRACE-ID': '1729850000-0123456789abcdef-request'}, None)
    with pytest.raises(cpa.CpaGeminiError):
        cpa.generate(prompt='q', model='gemini-3.8-flash', purpose='offline',
            environment=environment, opener=server)
    assert rows(environment)[-1]['key_tier'] == 'paid'


def test_ledger_failure_prevents_dispatch(environment, monkeypatch):
    calls = []
    def fail(*args):
        raise OSError('disk unavailable')
    monkeypatch.setattr(cpa, '_append', fail)
    with pytest.raises(OSError):
        cpa.generate(prompt='q', model='gemini-3.8-flash', purpose='offline',
            environment=environment, opener=lambda *a, **kw: calls.append(a))
    assert calls == []


@pytest.mark.parametrize('model,expected,level', [
    ('Gemini 3.8 Flash (High)', 'gemini-3.8-flash', 'HIGH'),
    ('gemini-3.8-flash-low', 'gemini-3.8-flash', 'LOW'),
    ('Gemini 4 Hydrogen (Low)', 'gemini-4-hydrogen', 'LOW'),
    ('gemini-4-hydrogen-low', 'gemini-4-hydrogen', 'LOW'),
    ('gemini-4-carbon-low', 'gemini-4-carbon-low', None),
    ('gemini-3.6-flash', 'gemini-3.6-flash', None)])
def test_names_change_spelling_without_upgrading_identity(environment, model, expected, level):
    calls = []
    result = cpa.generate(prompt='q', model=model, purpose='offline', environment=environment,
        opener=lambda request, **kwargs: (calls.append(request) or Response()))
    assert result.receipt['identity_model'] == model
    assert result.receipt['wire_model'] == expected
    assert json.loads(calls[0].data)['generationConfig'].get('thinkingConfig', {}).get('thinkingLevel') == level


def test_oversized_inline_is_local_rejection_not_google_fallback(environment):
    requests = []
    with pytest.raises(ValueError, match='REQUEST_TOO_LARGE'):
        cpa.generate(prompt='q', model='gemini-3.8-flash', purpose='offline',
            inline_parts=[(b'x' * cpa.MAX_REQUEST_BYTES, 'audio/mpeg')], environment=environment,
            opener=lambda *a, **kw: requests.append(a))
    assert requests == []
    assert not Path(environment['AUTOSLICE_CPA_GEMINI_LEDGER']).exists()


def test_legacy_transcription_cli_native_default_is_current_model(environment, monkeypatch, tmp_path):
    from scripts.cpa_gemini_transcribe import main
    media = tmp_path / 'input.mp4'
    media.write_bytes(b'exact full capture')
    srt, notes = tmp_path / 'output.srt', tmp_path / 'notes.json'
    payload = {'srt': '1\n00:00:00,000 --> 00:00:01,000\n原话\n',
               'notes': {'talking_confirmed': True, 'funny_moments': [], 'topics': [], 'notes': ''}}
    monkeypatch.delenv('AGY_MODEL', raising=False)
    monkeypatch.setattr(cpa, '_open', lambda *a, **kw: Response(json.dumps(payload), usage=HEARD))
    monkeypatch.setattr(sys, 'argv', ['cpa_gemini_transcribe.py', 'talk', str(media), str(srt), str(notes)])
    main()
    assert srt.read_text() == payload['srt']
    assert json.loads(notes.read_text()) == payload['notes']
    assert rows(environment)[-1]['wire_model'] == 'gemini-3.8-flash'
