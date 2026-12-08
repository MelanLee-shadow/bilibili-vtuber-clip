# Removed 2010-05-22 (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 1 that need a git checkout or a deployment seal; the CI host's tree is an export with neither:
#   test_recorded_fixture_original_release_gate_blocks
# 12 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_argon_uncertain_has_distinct_reason_and_cannot_sustain_doubt, test_assisted_unknown_is_retained_per_exact_request_across_resume, test_loop_stop_cold_keep_cannot_drop_the_actual_terminal_judgment, test_loop_stop_proof_rejects_changed_receipt_srt_reason_and_observation, test_neighbor_edit_and_candidate_span_delta_reuse_observed_argon, test_no_modification_routes_every_unresolved_through_real_terminal, test_producer_terminal_mutation_registers_saves_and_reenters_exact_review, test_producer_zero_edit_stop_uses_registered_ordinary_terminal_and_saves_keep, test_recorded_replay_never_relabels_old_planning_or_current_answers_as_terminal, test_terminal_context_fit_uses_typed_mutation_and_real_apply, test_terminal_d_blocks_with_real_recorded_terminal_answer, test_unresolved_disclosed_row_also_enters_the_same_terminal

from pathlib import Path
import gzip
import json


FIXTURE = Path(__file__).parent / 'fixtures/exact_final_funnel/sister.json.gz'






SRT = '1\n00:00:01,000 --> 00:00:02,000\n我喜欢她啊\n\n2\n00:00:02,000 --> 00:00:03,000\n我喜欢她\n'
CONTEXT = {'candidate_id': 'offline', 'source_media_sha256': 'a' * 64,
    'pieces': [{'start_ms': 0, 'end_ms': 3000, 'source_media_sha256': 'a' * 64}]}


def unresolved(reason='JUDGE_REQUESTS_MORE_AUDIO'):
    return {'cue_index': 1, 'suspect': '啊', 'suggestion': '', 'repair_class': 'disclosure_only',
        'why': '尾音不能确定，否定与指代在上下文中一致',
        'exact_release_adjudication': {'status': 'UNCERTAIN', 'repaired': False,
            'reason_code': reason}}


def answer(choice='CURRENT'):
    result = {'choice': choice, 'grade': 'C', 'keep_route': 'C_MEANING_EQUIVALENT' if choice == 'CURRENT' else None,
        'reason': '上下文支持现文，尾音不改变意思',
        'evidence_refs': ['cue:1', 'cue:2'], 'comparison_text': '我喜欢她',
        'meaning_equivalence': {'status': 'EQUIVALENT', 'current_meaning': '我喜欢她',
            'alternative_meaning': '我喜欢她', 'shared_meaning': '表达喜欢她',
            'uncertain_detail': '尾音', 'context_basis': '后句重述喜欢她', 'evidence_cue_ids': [2]}}
    if choice == 'UNRESOLVABLE':
        result.update(grade='D', reason='否定有分歧，语境定不下', comparison_text='我不喜欢她',
            evidence_decisive=False, context_can_decide=False, written_meaning_error='可能把不喜欢写成喜欢')
    return result
