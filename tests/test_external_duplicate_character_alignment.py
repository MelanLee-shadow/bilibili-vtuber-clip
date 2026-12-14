"""ASR variation, monotone timing, and rejection controls for public clip comparison."""
import json
from pathlib import Path

import pytest

from src.autoslice.external_duplicate_check import Cue, compare
from tests.test_external_duplicate_check import OWN, PublicBilibili, ReplayClient, NOW, check, package


def fuzzy_track():
    # Same speech, a homophone and similar glyph; punctuation and cue breaks differ.
    return [Cue(1.5, 6.5, '今天来聊契约练爱！我觉得，这个故事很好看。'),
            Cue(7.5, 9.5, '最侯再补充一句话')]


def test_asr_substitutions_punctuation_and_segmentation_cover_every_sentence():
    result = compare(OWN, 9, fuzzy_track(), 10)
    assert result.decision == 'FULL_DUPLICATE'
    assert result.covered_sentences == result.total_sentences == 3
    assert result.coverage_ratio == 1
    assert .9 <= result.character_coverage_ratio < 1
    assert sum(r.substituted_characters for r in result.sentence_alignments) == 2
    assert all(r.covered for r in result.sentence_alignments)
    assert result.sentence_alignments[0].external_start_seconds == 1.5
    assert result.sentence_alignments[-1].external_end_seconds == 9.5


def test_fuzzy_prefix_only_reports_proven_extra_sentence_and_seconds():
    result = compare(OWN, 9, fuzzy_track()[:1], 7)
    assert result.decision == 'HAS_EXTRA'
    assert result.extra_sentences == result.unmatched_sentences == (OWN[-1],)
    assert result.extra_seconds == 3
    assert result.unmatched_seconds == 2


@pytest.mark.parametrize('order', [(2, 0, 1), (1, 0, 2), (2, 1, 0)])
def test_reordering_cannot_prove_complete_coverage(order):
    external = [Cue(i * 3 + 1.5, i * 3 + 3.5, OWN[n].text) for i, n in enumerate(order)]
    assert compare(OWN, 9, external, 12).decision != 'FULL_DUPLICATE'


def test_complementary_external_parts_are_never_combined():
    data = json.loads((Path(__file__).parent / 'fixtures/external_duplicate_check/protocol_cases.json').read_text())
    page = data['view']['data']['pages'][0]
    data['view']['data']['pages'] = [dict(page, cid=1), dict(page, cid=2)]
    api = PublicBilibili(ReplayClient(data), now=NOW)
    api.subtitles = lambda _bv, cid: [Cue(c.start + 1, c.end + 1, c.text) for c in (OWN[:2] if cid == 1 else OWN[1:])]
    result = check(package(), api)
    assert result['decision'] != 'FULL_DUPLICATE'
    assert result['block_upload'] is False


def test_fuzzy_repeated_occurrences_remain_ambiguous():
    track = fuzzy_track()
    track += [Cue(c.start + 12, c.end + 12, c.text) for c in track]
    assert compare(OWN, 9, track, 24).decision == 'UNKNOWN'


def test_internal_deletion_is_diagnostic_coverage_but_not_complete_media_proof():
    external = [Cue(c.start + 1, c.end + 1, c.text.replace('很好看', '好看')) for c in OWN]
    result = compare(OWN, 9, external, 10)
    assert result.decision == 'UNKNOWN'
    assert result.coverage_ratio == 1
    assert result.sentence_alignments[1].unmapped_characters == 1
    assert not result.extra_sentences and result.extra_seconds == 0


def test_internal_missing_sentence_is_not_extra_video_proof():
    result = compare(OWN, 9, [Cue(c.start + 1, c.end + 1, c.text) for c in (OWN[0], OWN[2])], 10)
    assert result.decision == 'UNKNOWN'
    assert result.unmatched_sentences == (OWN[1],)
    assert result.unmatched_seconds == 2
    assert not result.extra_sentences


@pytest.mark.parametrize('external', [
    [Cue(0, 1, '好的'), Cue(2, 3, '好得')],
    [Cue(1.5, 3.5, OWN[0].text)],
    [Cue(1.5, 9.5, '完全不相干的另外一个故事')],
])
def test_weak_evidence_stays_unknown(external):
    assert compare(OWN, 9, external, 10).decision == 'UNKNOWN'


def test_fuzzy_text_does_not_relax_exact_timing_requirement():
    track = fuzzy_track()
    track[-1] = Cue(track[-1].start, track[-1].end + .01, track[-1].text)
    assert compare(OWN, 9, track, 11).decision == 'UNKNOWN'


def test_high_overlap_but_different_speech_cannot_block():
    track = [Cue(c.start + 1, c.end + 1, c.text.replace('今天来聊', '今天不聊')) for c in OWN]
    result = compare(OWN, 9, track, 10)
    assert result.coverage_ratio == 1
    assert result.decision == 'UNKNOWN'


def test_similar_glyphs_are_covered_but_different_sounds_do_not_prove_full():
    own = (Cue(.5, 2.5, '今天已经准备开始讨论'), *OWN[1:])
    track = [Cue(c.start + 1, c.end + 1, c.text.replace('已经', '己经')) for c in own]
    result = compare(own, 9, track, 10)
    assert result.coverage_ratio == 1
    assert result.sentence_alignments[0].substituted_characters == 1
    assert result.decision == 'UNKNOWN'


def test_missing_phonetic_dependency_keeps_fuzzy_full_proof_unknown(monkeypatch):
    import src.autoslice.external_duplicate_check as module
    monkeypatch.setattr(module, 'text_pinyin_tokens', lambda _text: None)
    assert compare(OWN, 9, fuzzy_track(), 10).decision == 'UNKNOWN'
    assert compare(OWN, 9, [Cue(c.start + 1, c.end + 1, c.text) for c in OWN], 10).decision == 'FULL_DUPLICATE'


def test_unmatched_duration_counts_overlapping_cues_once():
    own = (*OWN, Cue(8, 9, '额外的内容'))
    result = compare(own, 9, fuzzy_track()[:1], 7)
    assert result.unmatched_seconds == 2.5


# ----- timeline runs (N8: recent clips' checks all ended UNKNOWN) ---------------------------------------------
TALK = tuple(Cue(2.0 * n, 2.0 * n + 1.6, f'第{n}句说的是编号{n}号的事情') for n in range(20))


def test_an_edit_that_cut_our_middle_shows_as_an_offset_jump_and_proves_extra():
    """11-24: another clip had our 7-37 s at +45.85 s, then a cut, our 59-107 s at +29.13 s - no single offset fits."""
    kept = [Cue(c.start + 10, c.end + 10, c.text) for c in TALK[:8]] + [Cue(c.start - 2, c.end - 2, c.text) for c in TALK[14:]]
    result = compare(TALK, 40, kept, 40)
    assert result.decision == 'HAS_EXTRA' and result.reason == 'TIMELINE_PROVES_EXTRA'
    assert [(r.offset_seconds, r.sentences) for r in result.timeline_runs] == [(10.0, 8), (-2.0, 6)]
    assert set(result.extra_sentences) <= set(TALK[8:14]) and result.extra_sentences
    assert result.extra_seconds > 5          # 12 s cut; at most 1.5x faster on their side, less the timing tolerance
    assert result.outside_sentences == TALK[8:14]


def test_a_clip_of_another_moment_holds_none_of_our_speech():
    other = [Cue(2.0 * n, 2.0 * n + 1.6, f'别的话题第{n}段完全不同') for n in range(20)]
    other[5] = Cue(10, 11.6, TALK[3].text)           # one sentence in common (a stray) is not a run
    result = compare(TALK, 40, other, 40)
    assert result.decision == 'HAS_EXTRA' and result.reason == 'NO_SHARED_SPEECH'
    assert result.timeline_runs == () and result.shared_seconds == 0 and len(result.outside_sentences) == 20


def test_same_moment_spelled_differently_by_the_two_asrs_is_one_run_with_nothing_outside():
    noisy = [Cue(c.start + 30, c.end + 30, c.text if n % 3 else c.text.replace('事情', '是请').replace('说的', '硕得'))
             for n, c in enumerate(TALK)]
    result = compare(TALK, 40, noisy, 80)
    assert result.covered_sentences < 20               # the sentence-level count misses the respelled ones
    assert [(r.offset_seconds, r.sentences) for r in result.timeline_runs] == [(30.0, result.covered_sentences)]
    assert result.outside_sentences == () and result.decision != 'FULL_DUPLICATE'


SPOKEN = tuple(Cue(2.5 * n, 2.5 * n + 2.2, f'第{n}句说的是编号{n}号的事情') for n in range(30))


@pytest.mark.parametrize('external', [
    [Cue(c.start / 1.4, c.end / 1.4, c.text) for c in SPOKEN],                       # played 1.4x faster: the offset drifts
    [Cue(c.start - 1.1 * n, c.end - 1.1 * n, c.text) for n, c in enumerate(SPOKEN)],  # 1.1 s cut between every sentence
])
def test_found_sentences_at_no_single_offset_are_not_absence(external):
    """N8 review: every sentence found but no run - the clip may well hold all of ours, so not 没撞 (NO_SHARED_SPEECH)."""
    result = compare(SPOKEN, 75, external, external[-1].end + 1)
    assert result.covered_sentences == 30 and result.timeline_runs == ()
    assert result.decision == 'UNKNOWN' and result.reason == 'FOUND_SENTENCES_WITHOUT_TIMELINE_RUN'


def test_a_near_empty_external_transcript_does_not_prove_absence():
    """Music over the speech, the ASR returns a few grunts: nothing found, but nothing shown missing either."""
    result = compare(SPOKEN, 75, [Cue(10 * n, 10 * n + 2, '嗯啊') for n in range(8)], 200)
    assert result.decision == 'UNKNOWN' and result.reason == 'EXTERNAL_TRANSCRIPT_TOO_SPARSE'
