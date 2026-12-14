"""Class coverage: ordinary structured dispatch, raw persistence and consumers."""

import pytest

from src.autoslice.llm_client import extract_json_object
from src.autoslice.structured_output import call_json


def provider(raw):
    calls = []
    def call(prompt):
        calls.append(prompt)
        return raw
    call.cpa_cache_identity = {'transport': 'recorded', 'models': ['same-model'], 'effort': 'high'}
    call.calls = calls
    return call


def test_new_structured_judge_uses_shared_default_without_registration(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    call = provider('{"decision":"REJECT"}')
    call.cpa_resource_pressure = {'provider_call_count': 1}
    assert extract_json_object(call_json(call, 'same question JSON')) == {'decision': 'REJECT'}
    call.cpa_resource_pressure = {'provider_call_count': 99}
    assert call_json(call, 'same question JSON') == '{"decision":"REJECT"}'
    assert len(call.calls) == 1
    observations = list((tmp_path / 'cache/completed-reviews').rglob('*.json'))
    assert len(observations) == 1
    before = {p: p.read_bytes() for p in observations}
    with pytest.raises(ValueError, match='CURRENT_CONSUMER_REJECTION'):
        call_json(call, 'same question JSON', validate=lambda _: (_ for _ in ()).throw(
            ValueError('CURRENT_CONSUMER_REJECTION')))
    assert all(p.read_bytes() == raw for p, raw in before.items())
    assert len(call.calls) == 1


def test_creative_opt_out_has_no_ruling_cache(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    call = provider('{"visual_brief":"draft"}')
    for _ in range(2):
        call_json(call, 'write a new visual brief JSON', reuse=False)
    assert len(call.calls) == 2
    assert not (tmp_path / 'cache/completed-reviews').exists()


def test_producer_rescore_cache_uses_shared_material_key_and_preserves_no_dispatch_guard(tmp_path, monkeypatch):
    from src.autoslice.normal_text_generation_checkpoint import completed_generation
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    call = provider('{"score":7}')
    material = {'audio_sha256': 'a' * 64, 'context': 'same source'}
    legacy = tmp_path / '.normal-text-generations/legacy.json'
    legacy.parent.mkdir()
    legacy.write_bytes(b'original legacy observation')
    def run(version, attempt=1, *, allow_dispatch=True, candidate_id='same-candidate'):
        return completed_generation(artifact_root=tmp_path / 'versions' / version,
            candidate_id=candidate_id, lane='selection_rescore', attempt=attempt,
            prompt='rescore this candidate JSON', call=call,
            dependencies=lambda: dict(material), allow_dispatch=allow_dispatch)
    assert extract_json_object(run('a' * 40)) == {'score': 7}
    assert extract_json_object(run('b' * 40, 9, allow_dispatch=False)) == {'score': 7}
    assert len(call.calls) == 1
    material['audio_sha256'] = 'b' * 64
    with pytest.raises(ValueError, match='TEXT_CHECKPOINT_NO_COMPLETE_RESPONSE'):
        run('b' * 40, allow_dispatch=False)
    assert len(call.calls) == 1
    run('b' * 40)
    run('b' * 40, candidate_id='new-candidate')
    call.semantic_policy_version = 'new-rule'
    run('b' * 40, candidate_id='new-candidate')
    assert len(call.calls) == 4
    with pytest.raises(ValueError, match='TEXT_CHECKPOINT_IDENTITY_INVALID'):
        run('a' * 40, 0)
    with pytest.raises(ValueError, match='TEXT_CHECKPOINT_UNSAFE_DIRECTORY'):
        run('../unsafe')
    assert len(call.calls) == 4
    assert legacy.read_bytes() == b'original legacy observation'


def test_producer_rescore_still_rejects_material_drift_during_dispatch(tmp_path, monkeypatch):
    from src.autoslice.normal_text_generation_checkpoint import completed_generation
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    material = {'audio_sha256': 'a' * 64}
    def call(prompt):
        material['audio_sha256'] = 'b' * 64
        return '{"score":7}'
    call.cpa_cache_identity = {'transport': 'recorded', 'models': ['same-model'], 'effort': 'high'}
    with pytest.raises(ValueError, match='TEXT_CHECKPOINT_INPUT_DRIFT'):
        completed_generation(artifact_root=tmp_path, candidate_id='same-candidate',
            lane='selection_rescore', attempt=1, prompt='rescore JSON', call=call,
            dependencies=lambda: dict(material))


@pytest.mark.parametrize('change', ['candidate', 'audio', 'context', 'rule'])
def test_default_generator_distinguishes_true_material_changes(tmp_path, monkeypatch, change):
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    call = provider('{"decision":"REJECT"}')
    call.completed_review_binding = {'candidate': '甲', 'audio': 'a' * 64, 'context': '原文'}
    call_json(call, 'same physical question JSON')
    if change == 'rule':
        call.semantic_policy_version = 'new-rule'
    else:
        call.completed_review_binding[change] = 'substantively changed'
    call_json(call, 'same physical question JSON')
    assert len(call.calls) == 2


def test_remote_provider_binding_survives_deployment_path_normalization(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    call = provider('{"decision":"REJECT"}')
    call.provider_runtime_binding = {'provider_transport': 'ssh_runtime_cpa',
        'provider_runtime_host': 'origin-a', 'provider_credential_source': '/versions/aaa/cpa.env'}
    call_json(call, 'same JSON question')
    call.provider_runtime_binding['provider_credential_source'] = '/versions/bbb/cpa.env'
    call_json(call, 'same JSON question')
    assert len(call.calls) == 1
    call.provider_runtime_binding['provider_runtime_host'] = 'origin-b'
    call_json(call, 'same JSON question')
    assert len(call.calls) == 2


def test_default_json_contract_error_is_engineering_failure_and_replays_original(tmp_path, monkeypatch):
    from src.autoslice.llm_client import LlmJsonParseError
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path))
    call = provider('not JSON')
    for _ in range(2):
        with pytest.raises(LlmJsonParseError) as error:
            call_json(call, 'same question JSON', validate=extract_json_object)
        assert error.value.reason_code == 'LLM_JSON_NO_OBJECT'
        assert error.value.failure_layer == 'CONTRACT_ERROR'
    assert len(call.calls) == 1
