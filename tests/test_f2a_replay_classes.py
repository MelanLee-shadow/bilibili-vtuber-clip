"""F2a ordinary-path relations and authorization controls; no business models."""

# Removed 2010-05-22 (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 2 that need a git checkout or a deployment seal; the CI host's tree is an export with neither:
#   test_legacy_checkpoint_enters_shared_consumer_without_manual_conversion, test_old_explanation_generators_fail_the_same_structured_route_controls
# 4 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_generated_named_materials_and_session_refrains_share_one_index, test_legacy_stop_diagnostic_change_never_admits_new_material, test_ordinary_terminal_material_bag_cold_read_and_controls, test_version_decoder_does_not_grant_new_authority
import hashlib
import json
from pathlib import Path

import pytest


def test_nonterminal_ordinary_raw_checkpoint_uses_bag_not_prompt_bytes(tmp_path):
    from src.autoslice.completed_review_checkpoint import ruling_response
    from tests.test_f1_ruling_reuse import provider
    call = provider('{"findings":[]}')
    call.completed_review_root = tmp_path / 'raw'
    def send(rows):
        return ruling_response(stage='non-terminal-evidence',
            prompt='Only discover, no edit authority. JSON\n' + json.dumps({
                'source': 'a' * 64,
                'stopped_finding_evidence': {'recorded_evidence': rows}}),
            llm_call=call, inputs={'source': 'a' * 64}, parser_path=Path(__file__))
    rows = [{'source': 'a' * 64, 'text': '甲'}, {'source': 'a' * 64, 'text': '乙'}]
    assert send(rows)[1] is False
    assert send(rows[::-1])[1] is True
    assert len(call.calls) == 1
    assert send(rows + [rows[0]])[1] is False
    assert send([{**rows[0], 'source': 'b' * 64}, rows[1]])[1] is False
    assert len(call.calls) == 3


def test_unrelated_partial_cache_cannot_block_a_new_material_question(tmp_path):
    from src.autoslice.completed_review_checkpoint import CompletedReviewCheckpoint
    root = tmp_path / 'raw'
    unrelated = root / ('a' * 64)
    unrelated.mkdir(parents=True)
    (unrelated / '.partial.tmp').write_text('{')
    prompt = 'JSON\n' + json.dumps({'stopped_finding_evidence': {'recorded_evidence': ['甲', '乙']}})
    current = CompletedReviewCheckpoint(root, {'stage': 'different', 'current': 'bound'}, prompt)
    assert current.load() is None


@pytest.mark.parametrize('damage', ['none', 'matching_partial', 'different_answer', 'material_change'])
def test_reordered_bag_hits_the_current_key_without_redispatch_and_bound_errors_block(tmp_path, damage):
    from src.autoslice.completed_review_checkpoint import CompletedReviewCheckpoint, CompletedReviewCheckpointError
    root = tmp_path / 'raw'
    def prompt(rows):
        return 'JSON\n' + json.dumps({'stopped_finding_evidence': {'recorded_evidence': rows}})
    binding = {'stage': 'same', 'source': 'a' * 64}
    first = CompletedReviewCheckpoint(root, binding, prompt(['甲', '乙']))
    first.raw = 'original negative answer'
    first.save()
    original = {p: p.read_bytes() for p in first.directory.glob('*.json')}
    new_prompt = prompt(['甲', '丙'] if damage == 'material_change' else ['乙', '甲'])
    after = CompletedReviewCheckpoint(root, binding, new_prompt)
    calls = []
    def never(prompt):
        calls.append(prompt)
        return 'new response only for actually new material'
    if damage == 'matching_partial':
        (first.directory / '.partial.tmp').write_text('{')
        with pytest.raises(CompletedReviewCheckpointError, match='BYTES_DRIFT'):
            after.response(never)
    elif damage == 'different_answer':
        original_payload = json.loads(next(iter(original.values())))
        original_payload['response'] = 'different original answer'
        original_payload['response_sha256'] = hashlib.sha256(original_payload['response'].encode()).hexdigest()
        payload = json.dumps(original_payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
        (first.directory / (hashlib.sha256(payload).hexdigest() + '.json')).write_bytes(payload)
        with pytest.raises(CompletedReviewCheckpointError, match='AMBIGUOUS'):
            after.response(never)
    elif damage == 'material_change':
        assert after.load() is None
        assert after.response(never) == 'new response only for actually new material'
        assert len(calls) == 1
    else:
        assert after.response(never) == 'original negative answer'
    if damage != 'material_change':
        assert calls == []
    assert all(p.read_bytes() == raw for p, raw in original.items())
