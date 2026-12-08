"""Exercise actual cache/native owners with offline transport replacements."""


import pytest

from src.autoslice import argon_escalation_storage as storage


def test_interrupted_file_publish_keeps_previous_record_and_removes_temp(tmp_path, monkeypatch):
    path = tmp_path/'record.json'
    storage.atomic_write(path, b'previous complete record')
    def fail(*_args):
        raise OSError('synthetic pre-replace failure')
    monkeypatch.setattr(storage.os, 'replace', fail)
    with pytest.raises(OSError, match='pre-replace'):
        storage.atomic_write(path, b'new complete record')
    assert path.read_bytes() == b'previous complete record'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['record.json']
