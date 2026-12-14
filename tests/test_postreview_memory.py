"""Receipt consumers must not allocate a serialized copy just to inspect it."""
from copy import deepcopy
import json
import tracemalloc

import pytest

from src.autoslice.validation_memo import memoized_validation


def _peak(call):
    tracemalloc.start()
    try:
        result = call()
        return result, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_validation_cache_budget_does_not_serialize_oversize_history():
    shared = {'raw_completion': 'saved observation' * 32_000}
    original = {'passes': [shared] * 32}
    calls = []
    @memoized_validation(lambda: 'large-receipt')
    def owner():
        calls.append(1)
        return original
    result, peak = _peak(owner)
    assert result is original
    assert peak < 2_000_000, peak
    assert owner() is original
    assert len(calls) == 2  # Oversize results remain uncached, not rejected.


def test_cached_small_receipts_remain_copy_isolated_and_same_json_budget():
    from src.autoslice.validation_memo import _small_json_result
    for value in (None, {}, {'raw': '中' * 999_980}, [True, False, 3.5, ('a', None)]):
        assert _small_json_result(value) == (len(json.dumps(value, ensure_ascii=False)) <= 1_000_000)
    assert not _small_json_result({'raw': 'x' * 1_000_000})
    assert not _small_json_result(object())
    source = {'history': [{'status': 'UNKNOWN'}]}
    calls = []
    @memoized_validation(lambda: 'small-receipt')
    def owner():
        calls.append(1)
        return deepcopy(source)
    owner()['history'][0]['status'] = 'invented'
    assert owner() == source and len(calls) == 1


def test_streamed_receipt_hash_keeps_json_rejections_and_bounded_workspace():
    from src.autoslice.canonical_json_hash import canonical_sha256
    for value in (float('nan'), {'mixed': object()}):
        with pytest.raises((TypeError, ValueError)):
            canonical_sha256(value)
    leaf = {'text': 'original observation'*10_000}
    _result, peak = _peak(lambda: canonical_sha256([leaf]*40))
    assert peak < 2_000_000, peak
