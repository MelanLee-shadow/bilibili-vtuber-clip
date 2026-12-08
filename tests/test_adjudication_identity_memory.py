"""Replay admission keeps the same identity without unfolding shared history."""
import hashlib
import json

import pytest

from src.autoslice.canonical_json_hash import canonical_sha256


class UnknownValue:
    def __repr__(self):
        return 'stable fallback 汉字'


def test_bounded_canonical_hash_keeps_standard_default_and_nan_policy():
    value = {'large': ['保留原文' * 10000, UnknownValue()] * 3}
    expected = hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), default=repr).encode()).hexdigest()
    assert canonical_sha256(value, default=repr) == expected
    with pytest.raises(TypeError):
        canonical_sha256(value)
    with pytest.raises(ValueError):
        canonical_sha256({'not_finite': float('nan')}, default=repr)
