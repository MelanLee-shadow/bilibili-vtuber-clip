from __future__ import annotations


import pytest

from src.autoslice.witness_disagreement import NativeSegment, find_witness_disagreements


@pytest.fixture(autouse=True)
def per_finding_discovery_mode(monkeypatch):
    """WP-D contracts exercise the explicitly selected migration path."""
    monkeypatch.setenv('AUTOSLICE_FINAL_REVIEW_MODE', 'per_finding')


def srt(*texts):
    return '\n\n'.join(f'{i}\n00:00:{i*3:02d},000 --> 00:00:{i*3+2:02d},000\n{text}'
        for i, text in enumerate(texts, 1)) + '\n'


def row(cue=1, proposal=None):
    return {'cue': cue, 'kind': 'context', 'repair_class': 'phonetic',
        'proposed_full_cue': proposal, 'why': '需要核对当前整句',
        'content_risk': 'meaning_reversal', 'risk_basis': '当前整句无法确定原意'}


def test_traditional_simplified_aligns_without_a_partial_translation_table():
    source = srt('辩论队非常厉害')
    assert not find_witness_disagreements(source, '', intro_offset_ms=0,
        native_segments=(NativeSegment(0, 10000, '辯論隊非常厲害'),), observation_window_ms=(0, 10000))
