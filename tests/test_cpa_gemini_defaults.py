"""Default routing and the two temporary protocol exceptions, offline only."""
import base64
import json

import pytest

from src.autoslice import agy_gemini_client as agy
from src.autoslice import cpa_gemini_client as cpa
from test_cpa_gemini_client import HEARD, Response, environment, rows


@pytest.fixture
def defaults(environment, monkeypatch):
    environment.pop(cpa.ENABLE_ENV)
    monkeypatch.delenv(cpa.ENABLE_ENV)
    return environment


@pytest.mark.parametrize('audio', [None, b'\x00exact-audio\xff'])
def test_unset_switch_routes_shared_text_and_audio_to_cpa(defaults, monkeypatch, audio):
    captured = []
    def server(request, **kwargs):
        captured.append(request)
        return Response(usage=HEARD if audio is not None else None)
    monkeypatch.setattr(cpa, '_open', server)
    assert cpa.enabled() and cpa.enabled(defaults)
    assert agy.generate_content(prompt='same question', key='unused', model='gemini-3.8-flash',
        inline_data=audio, mime_type='audio/mpeg') == 'accepted'
    assert len(captured) == 1
    assert captured[0].full_url.startswith('https://fake-cpa.invalid/v1beta/')
    if audio is not None:
        part = json.loads(captured[0].data)['contents'][0]['parts'][1]['inline_data']
        assert base64.b64decode(part['data']) == audio
    assert [r['status'] for r in rows(defaults)] == ['DISPATCH_RESERVED', 'RESPONDED']
    assert rows(defaults)[-1]['key_tier'] == 'UNKNOWN'


def test_unknown_operations_and_cpa_errors_never_gain_a_direct_fallback(defaults, monkeypatch):
    with pytest.raises(cpa.CpaGeminiError, match='UNSUPPORTED_OPERATION'):
        cpa.require_operation('new_unregistered_protocol')
    calls = []
    def server(request, **kwargs):
        calls.append(request)
        raise cpa.CpaGeminiError(503, 'synthetic')
    monkeypatch.setattr(cpa, '_open', server)
    monkeypatch.setattr(agy.urllib.request, 'urlopen', lambda *a, **kw: pytest.fail('direct fallback'))
    with pytest.raises(cpa.CpaGeminiError):
        agy.generate_content(prompt='q', key='unused', model='gemini-3.8-flash')
    assert len(calls) == 1
