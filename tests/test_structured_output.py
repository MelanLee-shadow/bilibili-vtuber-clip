"""Offline transport contracts: no provider, credentials, or production writes.

Test dependency: python3 -m pip install -r tests/requirements-structured-output.txt
"""
from contextlib import nullcontext
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest


from src.autoslice import agy_gemini_client as gemini, llm_client as llm
from src.autoslice import structured_output as output


# These fixtures replace the original Google HTTP / AGY process boundary.
pytestmark = pytest.mark.usefixtures("legacy_gemini_transport")

class Response(io.BytesIO):
    status = 200

    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())


@pytest.mark.parametrize('response_format', [{'type': 'json_object'}, None])
def test_cpa_shell_reads_request_sidecar_before_ambient_format(tmp_path, response_format):
    from test_llm_via_cpa import _run_bridge
    (tmp_path / 'prompt.txt.response-format.json').write_text(json.dumps(response_format))
    result, capture, _, _ = _run_bridge(tmp_path, prompt_text='Return JSON',
        env_overrides={'AUTOSLICE_RESPONSE_FORMAT': '{"type":"json_schema","name":"stale"}'})
    assert result.returncode == 0
    if response_format:
        assert capture['bodies'][0]['text']['format'] == response_format
    else:
        assert 'text' not in capture['bodies'][0]


def test_cpa_remote_request_rebuilds_sidecar_without_environment_mutation(tmp_path, monkeypatch):
    from scripts import cpa_request_body, llm_via_runtime_cpa_ssh as bridge
    from src.autoslice import provider_slots
    fmt = {'type': 'json_object'}
    child_env = {'CPA_BASE_URL': 'https://fictional.invalid/v1', 'CPA_API_KEY': 'fictional'}
    monkeypatch.setattr(llm, 'runtime_cpa_command_environment', lambda root: child_env)
    monkeypatch.setattr(provider_slots, 'runtime_provider_slot', lambda **kwargs: nullcontext())
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'runtime_root': str(tmp_path),
        'prompt': 'original JSON prompt', 'model': 'same-model', 'effort': 'medium',
        'attempts': 1, 'response_format': fmt})))
    monkeypatch.setattr(sys, 'stdout', io.StringIO())
    monkeypatch.setattr(sys, 'path', list(sys.path))
    seen = []
    def run(argv, **kwargs):
        prompt = Path(argv[2])
        body = cpa_request_body.build_body(prompt.read_text(), argv[4], argv[5],
            cpa_request_body.load_response_format(prompt))
        seen.append(body)
        assert kwargs['env'] is child_env
        assert 'AUTOSLICE_RESPONSE_FORMAT' not in child_env
        Path(argv[3]).write_text('{}')
        return subprocess.CompletedProcess(argv, 0, '', '')
    monkeypatch.setattr(bridge.subprocess, 'run', run)
    exec(compile(bridge.REMOTE_PROGRAM, '<offline-remote-bridge>', 'exec'), {})
    assert len(seen) == 1 and seen[0]['text']['format'] == fmt
    assert seen[0]['input'] == 'original JSON prompt'
    assert json.loads(sys.stdout.getvalue())['completion'] == '{}'


def test_cpa_shell_explicit_json_object_with_prompt_word(tmp_path):
    from test_llm_via_cpa import _run_bridge
    result, capture, _, _ = _run_bridge(tmp_path, prompt_text='Return JsOn only',
        env_overrides={'AUTOSLICE_RESPONSE_FORMAT': '{"type":"json_object"}'})
    assert result.returncode == 0
    assert capture['bodies'][0]['text']['format'] == {'type': 'json_object'}


def assisted_answer():
    return {'schema_version': 'context-assisted-audio-response.v1', 'status': 'OBSERVED',
        'target_audible': True, 'heard': 'heard', 'full_transcript': 'heard', 'inferred': [], 'uncertain': [],
        'segments': [{'segment': 'complete_block', 'start_ms': 0, 'end_ms': 1000, 'transcript': 'heard'}],
        'audio_observations': []}


def test_network_failure_is_never_a_format_retry():
    calls = []
    def fail(prompt):
        calls.append(prompt)
        raise OSError('offline')
    with pytest.raises(OSError):
        output.format_retry_call('original', fail, validate=json.loads)
    assert len(calls) == 1


def test_hidden_cpa_wrapper_does_not_multiply_retries(monkeypatch):
    monkeypatch.setenv('STRUCTURED_TEST_KEY', 'fictional')
    bodies = []
    def post(request, timeout):
        bodies.append(json.loads(request.data))
        return Response({'output_text': 'invalid'})
    monkeypatch.setattr(llm.urllib.request, 'urlopen', post)
    config = llm.LlmConfig(transport='direct', api_mode='responses', api_base='https://fictional.invalid/v1',
        api_key_env='STRUCTURED_TEST_KEY', model='same-model')
    transport = llm.build_llm_call(config)
    def opaque_wrapper(prompt):
        return transport(prompt)
    with pytest.raises(llm.LlmJsonParseError):
        llm.call_and_extract_json_with_parse_retry('original', llm_call=opaque_wrapper,
            extract_json=llm.extract_json_object)
    assert len(bodies) == 2
    assert bodies[0]['input'] == bodies[1]['input'] == 'original'


def test_parse_retry_transport_does_not_retry_schema_failure(monkeypatch):
    monkeypatch.setenv('STRUCTURED_TEST_KEY', 'fictional')
    bodies = []
    def post(request, timeout):
        bodies.append(json.loads(request.data))
        return Response({'output_text': '{}'})
    monkeypatch.setattr(llm.urllib.request, 'urlopen', post)
    call = llm.build_llm_call(llm.LlmConfig(transport='direct', api_mode='responses',
        api_base='https://fictional.invalid/v1', api_key_env='STRUCTURED_TEST_KEY', model='same-model'))
    def extract(_raw):
        raise ValueError('SCHEMA_INVALID')
    with pytest.raises(ValueError, match='SCHEMA_INVALID'):
        llm.call_and_extract_json_with_parse_retry('original', llm_call=call, extract_json=extract)
    assert len(bodies) == 1


def test_opaque_command_does_not_enable_outer_format_retry(monkeypatch):
    calls = []
    def command(prompt, config):
        calls.append(prompt)
        return 'invalid'
    monkeypatch.setattr(llm, '_call_command', command)
    call = llm.build_llm_call(llm.LlmConfig(transport='command', command_template='unknown-command'))
    with pytest.raises(llm.LlmJsonParseError):
        llm.call_and_extract_json_with_parse_retry('original', llm_call=lambda prompt: call(prompt),
            extract_json=llm.extract_json_object)
    assert len(calls) == 1


def test_gemini_retry_keeps_key_audio_and_one_observation(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOSLICE_CPA_USAGE_FILE', str(tmp_path / 'usage.jsonl'))
    requests = []
    def post(request, timeout):
        requests.append(request)
        raw = 'invalid' if len(requests) == 1 else '{}'
        return Response({'candidates': [{'content': {'parts': [{'text': raw}]}}]})
    monkeypatch.setattr(gemini.urllib.request, 'urlopen', post)
    gemini.generate_content(prompt='original', key='fictional', model='gemini-3.8-flash',
        inline_data=b'same-audio', mime_type='audio/wav', response_validator=llm.extract_json_object)
    assert len(requests) == 2 and requests[0].headers == requests[1].headers
    first, second = [json.loads(request.data) for request in requests]
    assert first['contents'][0]['parts'][1:] == second['contents'][0]['parts'][1:]
    assert second['contents'] == first['contents']
    rows = [json.loads(line) for line in (tmp_path / 'usage.jsonl').read_text().splitlines()]
    assert len([r for r in rows if r['event_type'] == 'audio_http_attempt']) == 2
    assert [r['attempt'] for r in rows if r['event_type'] == 'audio_format_attempt'] == [1, 2]
    assert len({r['observation_input_sha256'] for r in rows}) == 1
