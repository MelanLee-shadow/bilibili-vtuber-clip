"""Ordinary persisted pending inputs reuse work, never a release or stale proof."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from src.autoslice import review_evidence_store as store
from src.autoslice import validation_memo
from src.autoslice.continuation_subchecks import cold_read_session, session_validated


def test_session_key_walks_shared_content_and_detects_mutation_without_tree_json(monkeypatch):
    calls, encoded = [], []
    dumps = json.dumps

    def scalar_only(value, **kwargs):
        assert not isinstance(value, (dict, list, tuple)), 'serialized the expanded argument tree'
        encoded.append(1)
        return dumps(value, **kwargs)

    monkeypatch.setattr(validation_memo.json, 'dumps', scalar_only)
    leaf = {'raw': 'one retained original' * 100}
    graph = {'history': [leaf] * 200}

    @session_validated('shared-input')
    def validate(value):
        calls.append(1)

    with cold_read_session():
        validate(graph)
        validate(deepcopy(graph))
        assert len(calls) == 1
        assert len(encoded) < 20  # Counts unique graph atoms, not 400 copies.
        leaf['raw'] += 'changed'
        validate(graph)
        assert len(calls) == 2
    assert validation_memo.validation_content_key([True]) != validation_memo.validation_content_key([1])
    assert validation_memo.validation_content_key([1]) != validation_memo.validation_content_key((1,))
    assert validation_memo.validation_content_key(b'original') != validation_memo.validation_content_key('original')


def test_session_result_budget_evicts_without_limiting_valid_inputs(monkeypatch):
    monkeypatch.setattr(validation_memo.SessionValidationMemo, 'MAX_BYTES', 1500)
    memo = validation_memo.SessionValidationMemo()
    for index in range(100):
        memo.remember(index, {'payload': str(index) * 100}, ())
        assert memo.size <= memo.MAX_BYTES and len(memo.entries) <= memo.MAX_ENTRIES
    memo.remember('oversize', {'payload': 'x' * 3000}, ())
    assert memo.recall('oversize') == (False, None)


def test_shared_blob_cache_preserves_explicit_nested_store_binding(tmp_path):
    original_root = tmp_path / 'original'
    original_root.mkdir()
    packed = store.persist_document(original_root / 'owner.json', {
        'request': {'adjudication': {'retained_original': 'unchanged source ' * 1000}}})
    reference = dict(packed['request'])
    raw = Path(reference['path']).read_bytes()
    relocated = tmp_path / 'relocated' / 'evidence-store'
    assert store.store.blob(relocated, raw) == reference['sha256']
    reference['path'] = str(relocated / 'blobs' / (reference['sha256'] + '.bin'))
    with cold_read_session():
        assert store.expand({'request': reference})['request']['adjudication']['retained_original']
        # The same outer bytes now require their nested blob in the explicit
        # relocated store; a prior native-path hit cannot satisfy that binding.
        with pytest.raises(ValueError, match='REVIEW_EVIDENCE_BLOB_MISSING'):
            store.expand({'request': reference}, store_root=relocated)
