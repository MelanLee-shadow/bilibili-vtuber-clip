"""F1: original bytes, current consumers, semantic identity and answer provenance."""

from pathlib import Path

import pytest

from src.autoslice.completed_review_checkpoint import CompletedReviewCheckpoint
from src.autoslice.llm_client import LlmConfig, build_llm_call


def provider(raw='{"findings":[]}', model='top'):
    calls = []
    def call(prompt):
        calls.append(prompt)
        return raw
    call.cpa_cache_identity = {'transport': 'recorded', 'models': [model], 'effort': 'high'}
    call.calls = calls
    return call


def bound_transport(tmp_path, version, *, wrapper='bash', env_tag='one'):
    script = tmp_path / 'versions' / version / 'scripts/llm_via_cpa.sh'
    script.parent.mkdir(parents=True)
    script.write_text('# offline framing ' + version)
    call = build_llm_call(LlmConfig(transport='command',
        command_template=f'{wrapper} {script} {{prompt_file}} {{completion_file}} offline high 1',
        command_child_env={'CPA_BASE_URL': 'https://offline.invalid/v1', 'CPA_API_KEY': 'fictional',
                           'CPA_TEST_TAG': env_tag}))
    call.cpa_cache_identity = {'transport': 'cpa_command', 'models': ['offline'], 'effort': 'high'}
    call.provider_runtime_binding = {'provider_transport': 'runtime_cpa',
        'provider_credential_source': str(script.parent.parent / 'cpa.env')}
    return call


def test_deployment_command_env_and_parser_change_reuses_original(tmp_path):
    first = bound_transport(tmp_path, 'a' * 40)
    second = bound_transport(tmp_path, 'b' * 40, wrapper='/bin/bash', env_tag='two')
    args = dict(stage='ruling', prompt='same material', inputs={'audio': 'a' * 64},
                parser_path=Path(__file__), root=tmp_path / 'raw')
    old = CompletedReviewCheckpoint.for_call(llm_call=first, **args)
    new = CompletedReviewCheckpoint.for_call(llm_call=second, **args)
    assert old.directory == new.directory
    assert old.binding['provider']['bound_transport_sha256'] != new.binding['provider']['bound_transport_sha256']
    old.response(lambda _: 'original negative answer', preserve_raw=True)
    original = {p: p.read_bytes() for p in old.directory.glob('*.json')}
    new.binding['parser_sha256'] = 'c' * 64  # Current parser reconsumes old bytes.
    assert new.response(lambda _: pytest.fail('relocation redispatched')) == 'original negative answer'
    assert all(p.read_bytes() == raw for p, raw in original.items())


@pytest.mark.parametrize('change', ['candidate', 'audio', 'context', 'window', 'source', 'current',
                                   'prompt', 'model', 'effort', 'policy'])
def test_substantive_material_or_rule_change_is_a_new_key(tmp_path, change):
    call = provider()
    inputs = {'candidate': '甲', 'audio': 'a' * 64, 'context': '前文',
              'window': [10, 20], 'source': 'b' * 64, 'current': '乙'}
    def checkpoint():
        return CompletedReviewCheckpoint.for_ruling(stage='ruling', prompt=prompt,
            llm_call=call, inputs=inputs, parser_path=Path(__file__), root=tmp_path)
    prompt = 'same prompt'
    before = checkpoint()
    if change in inputs:
        inputs[change] = {'changed': True}
    elif change == 'prompt':
        prompt += ' changed'
    elif change == 'policy':
        call.semantic_policy_version = 'new-policy'
    else:
        call.cpa_cache_identity['models' if change == 'model' else 'effort'] = ['other'] if change == 'model' else 'low'
    assert before.directory != checkpoint().directory


def test_concurrent_same_question_dispatches_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    call = provider('original answer')
    kwargs = dict(stage='ruling', prompt='same question', llm_call=call, inputs={},
                  parser_path=Path(__file__), root=tmp_path)
    start = threading.Barrier(2)
    def run():
        checkpoint = CompletedReviewCheckpoint.for_ruling(**kwargs)
        start.wait()
        return checkpoint.response(call, preserve_raw=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        assert [f.result() for f in futures] == ['original answer', 'original answer']
    assert len(call.calls) == 1
