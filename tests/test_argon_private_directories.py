"""Private artifact creation must not depend on the caller's umask."""

from contextlib import contextmanager
import os

import pytest

from src.autoslice import argon_escalation_storage as store


@contextmanager
def process_umask(value):
    previous = os.umask(value)
    try:
        yield
    finally:
        os.umask(previous)


@pytest.mark.parametrize("mask", [0o022, 0o077])
@pytest.mark.parametrize("kind", ["insecure-target", "target-symlink", "parent-symlink"])
def test_existing_untrusted_directory_is_rejected_without_mutation(tmp_path, mask, kind):
    owned = tmp_path / "owned"
    owned.mkdir(mode=0o700)
    target = owned / "unsafe"
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    if kind == "insecure-target":
        target.mkdir(mode=0o755)
        target.chmod(0o755)  # Only deliberately construct the negative fixture.
    else:
        target.symlink_to(other, target_is_directory=True)
    before = {p: (p.lstat().st_mode, p.lstat().st_ino) for p in [owned, target, other]}
    requested = target / "child" if kind == "parent-symlink" else target
    with process_umask(mask), pytest.raises(ValueError):
        store.immutable(requested / "do-not-write.json", b"{}")
    assert {p: (p.lstat().st_mode, p.lstat().st_ino) for p in before} == before
    assert not (other / "child").exists() and list(other.iterdir()) == []
    assert not (target / "do-not-write.json").exists()
