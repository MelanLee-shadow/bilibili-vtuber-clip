"""Concurrency contracts for content-addressed review evidence blobs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import multiprocessing
from pathlib import Path

import pytest


def _publish_process(root: str, payloads: tuple[bytes, ...], loops: int, output) -> None:
    """Publish and cold-read blobs in a fresh interpreter."""

    from src.autoslice import argon_escalation_storage as store

    try:
        for index in range(loops):
            raw = payloads[index % len(payloads)]
            digest = store.blob(Path(root), raw)
            if digest != hashlib.sha256(raw).hexdigest():
                raise AssertionError("blob digest drifted")
            if store.get_blob(Path(root), digest) != raw:
                raise AssertionError("blob bytes drifted")
    except BaseException as exc:  # pragma: no cover - reported by the parent
        output.put((type(exc).__name__, str(exc)))
    else:
        output.put(None)


def test_blob_publishers_are_content_addressed_and_do_not_change_immutable_writes(tmp_path):
    from src.autoslice import argon_escalation_storage as store

    root = tmp_path / "evidence-store"
    first = b"same immutable artifact"
    second = b"different immutable artifact"
    assert store.blob(root, first) == hashlib.sha256(first).hexdigest()
    assert store.blob(root, first) == hashlib.sha256(first).hexdigest()
    assert store.get_blob(root, hashlib.sha256(first).hexdigest()) == first

    ordinary = root / "ordinary.json"
    assert store.atomic_write(ordinary, first, create_only=True)
    assert not store.atomic_write(ordinary, second, create_only=True)
    assert store.read(ordinary) == first

    immutable = root / "immutable.json"
    store.immutable(immutable, first)
    store.immutable(immutable, first)
    with pytest.raises(ValueError, match="IMMUTABLE_ARTIFACT_CONFLICT"):
        store.immutable(immutable, second)


def test_blob_publish_and_cold_read_survive_threaded_same_hash_replacement(tmp_path):
    from src.autoslice import argon_escalation_storage as store

    root = tmp_path / "threaded"
    raw = (b"threaded content-addressed payload\0" * 32_768)
    digest = store.blob(root, raw)

    def writer(_index: int) -> str:
        for _ in range(30):
            assert store.blob(root, raw) == digest
        return digest

    def reader(_index: int) -> bytes:
        for _ in range(60):
            assert store.get_blob(root, digest) == raw
        return raw

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(writer, index) for index in range(4)]
        futures.extend(pool.submit(reader, index) for index in range(8))
        assert [future.result() for future in futures[:4]] == [digest] * 4
        assert [future.result() for future in futures[4:]] == [raw] * 8


def test_blob_publish_and_cold_read_survive_multiprocess_same_and_distinct_hashes(tmp_path):
    from src.autoslice import argon_escalation_storage as store

    root = tmp_path / "multiprocess"
    payloads = (
        b"multiprocess-a\0" * 65_536,
        b"multiprocess-b\0" * 65_536,
        b"multiprocess-c\0" * 65_536,
    )
    # Create the private root before workers race to create its blobs child.
    store.directory(root)
    context = multiprocessing.get_context("spawn")
    output = context.Queue()
    processes = [
        context.Process(target=_publish_process, args=(str(root), payloads, 24, output))
        for _ in range(6)
    ]
    for process in processes:
        process.start()
    results = [output.get(timeout=30) for _ in processes]
    for process in processes:
        process.join(timeout=30)
        assert process.exitcode == 0
    assert results == [None] * len(processes)
    for raw in payloads:
        digest = hashlib.sha256(raw).hexdigest()
        assert (root / "blobs" / f"{digest}.bin").is_file()
        assert store.get_blob(root, digest) == raw


def test_locked_keeps_nonblocking_create_only_signature():
    from inspect import signature

    from src.autoslice import argon_escalation_storage as store

    assert "blocking" not in signature(store.locked).parameters


def _compact_review_fixture(tmp_path: Path) -> tuple[dict, Path]:
    from src.autoslice.review_evidence_store import persist_review

    review = {
        "schema_version": "final-review-audit.v2",
        "findings": [],
        "request": {"payload": "compact source reader evidence" * 2_000},
    }
    path = tmp_path / "review-flags.json"
    persist_review(path, review)
    assert "review-evidence-reference.v1" in path.read_text(encoding="utf-8")
    return review, path
