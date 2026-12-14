"""Exercise real consumers with API fields and native stdout events, offline."""
from contextlib import contextmanager
from dataclasses import replace
import importlib.util
import importlib
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from src.autoslice import llm_client as llm, structured_output as output


ROOT = Path(__file__).resolve().parents[1]
CONSUMER_COVERAGE = set()


@pytest.fixture(autouse=True)
def _save_consumer_coverage():
    yield
    if os.environ.get('STRUCTURED_CONSUMER_COVERAGE'):
        Path(os.environ['STRUCTURED_CONSUMER_COVERAGE']).write_text(json.dumps(sorted(CONSUMER_COVERAGE), indent=2))


def _scenario(path):
    name = '_structured_scenario_' + path.replace('/', '_').replace('.', '_')
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _api_probe(monkeypatch, field):
    """Send each scenario's fake answer through the actual CPA decoder.

    Keep each scenario's business assertions. Only the fake provider boundary
    changes: consumers must receive the field's text, never the API envelope.
    """
    class Probe(list):
        pass
    hits = Probe()
    config = llm.LlmConfig(transport='direct', api_mode='responses', model='offline',
        api_base='https://offline.invalid/v1', api_key_env='STRUCTURED_CONSUMER_TEST_KEY')
    monkeypatch.setenv('STRUCTURED_CONSUMER_TEST_KEY', 'fictional')
    original_json = output.call_json
    original_retry = llm.call_and_extract_json_with_parse_retry

    def transport(call):
        identity = getattr(call, 'cpa_cache_identity', None) or {}
        models = identity.get('models') or []
        bound_config = replace(config, model=models[0]) if models else config
        def send(prompt):
            saved = llm.observed_cpa_request
            @contextmanager
            def post(request, **kwargs):
                body = json.loads(request.data)
                # The original callback remains a test fixture, with its own
                # invocation counters, failures, and evidence assertions.
                with patch.object(llm, 'observed_cpa_request', saved):
                    raw = call(body['input'])
                envelope = {'model': getattr(raw, 'answering_model', None) or body['model'],
                    'choices': [{'message': {'content': 'WRONG_OLD_FIELD'}}],
                    'structured_output': {'wrong': 'WRONG_ENVELOPE'}}
                if field == 'output_text':
                    envelope['output_text'] = raw
                else:
                    envelope['output'] = [{'type': 'reasoning', 'content': []},
                        {'type': 'message', 'content': [{'type': 'output_text', 'text': raw}]}]
                hits.append((body, raw))
                yield io.BytesIO(json.dumps(envelope).encode())
            with patch.object(llm, 'observed_cpa_request', post):
                # This adapter probes one physical API decode; the surrounding
                # scenario owns retries and its declared model/cache binding.
                return llm._call_direct_once(prompt, bound_config)
        for key, value in getattr(call, '__dict__', {}).items():
            setattr(send, key, value)
        return send

    def mark_site():
        caller = inspect.stack()[2]
        CONSUMER_COVERAGE.add(f'{Path(caller.filename).relative_to(ROOT)}:{caller.function}:{caller.lineno}')

    def call_json(call, prompt, **kwargs):
        mark_site()
        return original_json(transport(call), prompt, **kwargs)

    def parse_retry(prompt, *, llm_call, **kwargs):
        mark_site()
        return original_retry(prompt, llm_call=transport(llm_call), **kwargs)

    for module in list(sys.modules.values()):
        if not getattr(module, '__name__', '').startswith(('src.autoslice.', 'scripts.')):
            continue
        for name, value in list(vars(module).items()):
            if value is original_json:
                monkeypatch.setattr(module, name, call_json)
            elif value is original_retry:
                monkeypatch.setattr(module, name, parse_retry)
    hits.transport = transport
    return hits


# Reuse complete business scenarios instead of duplicating their large evidence
# fixtures. Every case keeps the original consumer's assertions on its result.
SCENARIOS = [
    ('tests/test_community_name_crawler.py', 'test_repeated_cross_uploader_name_is_accepted_but_remains_occurrence_neutral'),
    ('tests/test_community_name_crawler.py', 'test_relation_review_splits_cards_into_bounded_cpa_requests_in_order'),
    ('tests/test_semantic_candidate_selector.py', 'test_selects_talk_candidate_with_semantic_boundary'),
    ('tests/lidousha/test_cpa_semantic_qa_llm.py', 'test_judge_binds_hash_and_paths_from_request_not_llm'),
]


@pytest.mark.parametrize('field', ['output_text', 'output'])
@pytest.mark.parametrize('path,name', SCENARIOS, ids=[name for _, name in SCENARIOS])
def test_cpa_business_consumer_reads_api_text_field(tmp_path, monkeypatch, path, name, field):
    scenario = getattr(_scenario(path), name)
    hits = _api_probe(monkeypatch, field)
    if path == 'tests/test_normal_text_generation_checkpoint.py':
        module = _scenario(path)
        original_fixture = module.fixture_call
        monkeypatch.setattr(module, 'fixture_call', lambda *args, **kwargs:
            hits.transport(original_fixture(*args, **kwargs)))
    fixtures = {'tmp_path': tmp_path, 'monkeypatch': monkeypatch}
    if 'terminal_rig' in inspect.signature(scenario).parameters:
        module = _scenario(path)
        fixtures['terminal_rig'] = module.terminal_rig.__wrapped__(tmp_path, monkeypatch)
    kwargs = {key: fixtures[key]
              for key in inspect.signature(scenario).parameters}
    scenario(**kwargs)
    assert hits, 'scenario must exercise a JSON dispatch and its real consumer'
    for body, _ in hits:
        assert body['input']
        if 'json' in body['input'].lower():
            assert body['text']['format']['type'] in {'json_object', 'json_schema'}
    if os.environ.get('STRUCTURED_CONSUMER_COVERAGE'):
        Path(os.environ['STRUCTURED_CONSUMER_COVERAGE']).write_text(json.dumps(sorted(CONSUMER_COVERAGE), indent=2))


@pytest.mark.parametrize('explicit', [False, True])
@pytest.mark.parametrize('api_mode', ['responses', 'chat'])
def test_no_json_word_omits_format_and_records_reason(monkeypatch, tmp_path, explicit, api_mode):
    monkeypatch.setenv('STRUCTURED_CONSUMER_TEST_KEY', 'fictional')
    monkeypatch.setenv('AUTOSLICE_CPA_USAGE_FILE', str(tmp_path / 'usage.jsonl'))
    bodies = []
    @contextmanager
    def post(request, **kwargs):
        bodies.append(json.loads(request.data))
        yield io.BytesIO(json.dumps({'output_text': 'free text',
            'choices': [{'message': {'content': 'free text'}}]}).encode())
    monkeypatch.setattr(llm, 'observed_cpa_request', post)
    config = llm.LlmConfig(transport='direct', api_mode=api_mode, model='offline',
        api_base='https://offline.invalid/v1', api_key_env='STRUCTURED_CONSUMER_TEST_KEY', json_mode=explicit)
    assert llm.build_llm_call(config)('Please answer freely') == 'free text'
    assert 'text' not in bodies[0] and 'response_format' not in bodies[0]
    if explicit:
        assert 'JSON_MODE_SKIPPED_NO_JSON_WORD' in (tmp_path / 'usage.jsonl').read_text()
    assert output.current_contract()['json_mode'] is False


def test_default_prompt_containing_json_does_not_opt_in(monkeypatch):
    monkeypatch.setenv('STRUCTURED_CONSUMER_TEST_KEY', 'fictional')
    @contextmanager
    def post(request, **kwargs):
        assert 'text' not in json.loads(request.data)
        yield io.BytesIO(b'{"output_text":"freely discuss JSON"}')
    monkeypatch.setattr(llm, 'observed_cpa_request', post)
    call = llm.build_llm_call(llm.LlmConfig(transport='direct', api_mode='responses', model='offline',
        api_base='https://offline.invalid/v1', api_key_env='STRUCTURED_CONSUMER_TEST_KEY'))
    assert call('Explain JSON freely') == 'freely discuss JSON'


@pytest.mark.parametrize('explicit', [False, True])
def test_cpa_command_default_or_missing_word_has_no_format(tmp_path, monkeypatch, explicit):
    seen = []
    def run(argv, **kwargs):
        assert kwargs['env'] is None
        seen.append((Path(argv[-2]).read_text(),
            json.loads(Path(argv[-2] + '.response-format.json').read_text())))
        Path(argv[-1]).write_text('free answer')
        return subprocess.CompletedProcess(argv, 0, '', '')
    monkeypatch.setattr(llm.subprocess, 'run', run)
    call = llm.build_llm_call(llm.LlmConfig(transport='command', json_mode=explicit,
        command_template='offline-command {prompt_file} {completion_file}'))
    prompt = 'Please answer freely' if explicit else 'Explain JSON freely'
    assert call(prompt) == 'free answer'
    assert seen == [(prompt, None)]
