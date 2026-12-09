"""Offline production-entry equivalence against the unchanged HEAD serial code."""

import json
import subprocess
import types

import pytest


CONTEXT = {"candidate_id": "offline", "source_media_sha256": "a" * 64,
           "pieces": [{"source_media_sha256": "a" * 64, "start_ms": 0, "end_ms": 100000}]}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode()


@pytest.fixture(scope="module")
def serial_oracle():
    """Load the actual pre-change functions, rather than a reimplemented loop."""
    modules = []
    for name in ("final_review_provider_budget", "final_review_auditor"):
        path = f"src/autoslice/{name}.py"
        code = subprocess.check_output(["git", "show", f"cf15de922:{path}"], text=True)
        module = types.ModuleType("offline_serial_" + name)
        exec(compile(code, path, "exec"), module.__dict__)
        modules.append(module)
    modules[1].ContextAdjudicationBudget = modules[0].ContextAdjudicationBudget
    return modules[1]


def fixture_agenda(count=20, *, interleaved=True):
    texts = [f"这是第{i}句" for i in range(1, count + 1)]
    srt = "\n\n".join(f"{i}\n00:00:{2*i:02d},000 --> 00:00:{2*i+1:02d},000\n{text}"
                          for i, text in enumerate(texts, 1)) + "\n"
    rows = [{"cue_index": i, "suspect": text, "suggestion": text + "吗",
             "repair_class": "phonetic", "why": f"question-{i}"}
            for i, text in enumerate(texts, 1)]
    # Interleaved repeated question, distinct candidate and a missing proposal.
    if interleaved and count >= 8:
        rows[6] = {**rows[0], "suggestion": texts[0] + "呢", "why": "another-candidate"}
        rows[7] = {"cue_index": 8, "suspect": texts[7], "why": "missing proposal", "repair_class": "phonetic"}
    return srt, rows


def files(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file()}


def test_argon_create_only_storage_parallel_distinct_roots_and_collision(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from src.autoslice import argon_escalation_storage as store
    root = tmp_path/'private'
    store.directory(root)
    def write(index):
        target = root/str(index)
        store.directory(target)
        with store.locked(target):
            store.immutable(target/'fixed.json', b'{"fixed":true}')
            store.immutable(target/'fixed.json', b'{"fixed":true}')
            return store.read(target/'fixed.json')
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(write, range(20))) == [b'{"fixed":true}']*20
    with store.locked(root/'0'), pytest.raises(ValueError):
        store.immutable(root/'0'/'fixed.json', b'{"different":true}')
