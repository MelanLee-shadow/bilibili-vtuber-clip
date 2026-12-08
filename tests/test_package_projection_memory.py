"""Progress snapshots and immutable ledger writes must not unfold history."""
import gc
import tracemalloc

import pytest


SRT = '1\n00:00:00,000 --> 00:00:01,000\n原话\n'


def history():
    value = {'rows': [{'index': i, 'words': [i, '原答', None]} for i in range(100)]}
    for _ in range(10):
        value = {'previous': value, 'same_original': value}
    return value


class ProjectionFinished(Exception):
    pass


@pytest.mark.parametrize('invalid', [False, True])
def test_validation_key_releases_scratch_digests_before_cyclic_gc(invalid):
    from src.autoslice.validation_memo import validation_content_key
    value = {'a': [{'index': i, 'values': [i, str(i), None]} for i in range(1000)]}
    if invalid:
        value['z'] = object()
    else:
        expected = validation_content_key(value)
    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    tracemalloc.start()
    try:
        for _ in range(20):
            if invalid:
                with pytest.raises(TypeError, match='non-JSON validation input'):
                    validation_content_key(value)
            else:
                assert validation_content_key(value) == expected
        retained, _ = tracemalloc.get_traced_memory()
        assert retained < 100_000, retained
    finally:
        tracemalloc.stop()
        if was_enabled:
            gc.enable()
        gc.collect()
