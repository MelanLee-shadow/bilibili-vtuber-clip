"""Phase-2 whole-path guard fixes: one rule-asserted regression per FALSE/POLICY check.

Every fixture is synthetic and offline. No test injects a ground-truth answer;
each assertion is the governing rule itself (docs/pipeline/41-semantic-repair.md):

* 41:1489-1492  same source/target/context/clock keeps an existing hearing;
                 source, window or clock drift is still rejected (K01, K02).
* 41:48-56      the only retained original that counts as resolved is an audio
                 ruling of KEEP_CURRENT (K27).
* 41:1540-1541  native occupation/failures/cache are never refunded or reset and
                 usable observations are reused first (K29, K07).
* 41:1540       an outcome that cannot be checked stays UNKNOWN; evidence must be
                 durable before judging it (K19).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path


# --------------------------------------------------------------------- K01


# --------------------------------------------------------------------- K02

def _seven_cue_source(texts=None):
    from tests.test_independent_context_adjudication import _srt
    return _srt(*(texts or ["第一句", "第二句", "当前句", "第四句", "第五句", "第六句", "窗外句"]))


_FOUR_CUE_SRT = (
    "1\n00:00:05,000 --> 00:00:09,000\n第一句\n\n"
    "2\n00:00:10,000 --> 00:00:14,000\n当前句\n\n"
    "3\n00:00:15,000 --> 00:00:19,000\n第三句\n\n"
    "4\n00:00:25,000 --> 00:00:28,000\n窗外句\n"
)


# --------------------------------------------------------------------- K27


# --------------------------------------------------------------------- K29


# --------------------------------------------------------------------- K07

def _store_entry(verifier_module, output_dir, clip_sha):
    job_dir = output_dir / "entity_verdicts" / "job"
    job_dir.mkdir(parents=True)
    prompt_path = job_dir / "prompt.md"
    response_path = job_dir / "response.json"
    prompt_path.write_text("candidate-free prompt", encoding="utf-8")
    observed = {
        "schema_version": verifier_module.WITNESS_SCHEMA, "status": "OBSERVED",
        "target_audible": True, "heard_pinyin": "yuan shi ting xie",
        "uncertain_positions": [], "syllable_count": 4, "confidence": 0.95, "reason": "clear",
    }
    response_path.write_text(json.dumps(observed), encoding="utf-8")
    outcome = verifier_module._EntityProviderOutcome(
        observed=observed, provider="agy", model=verifier_module.ENTITY_AUDIO_MODEL,
        prompt_path=prompt_path, response_path=response_path, accepted_key_tier=None,
        paid_policy_stamp=None, provider_failures=[])
    identity = verifier_module._sha256(prompt_path)
    verifier_module._store_witness_acoustic_cache(
        output_dir=output_dir, clip_sha256=clip_sha, observed=observed, outcome=outcome,
        prompt_identity_sha256=identity)
    return identity


# --------------------------------------------------------------------- K19


# ------------------------------------------------------------------- COST-01


def _http(status):
    import urllib.error
    return urllib.error.HTTPError("https://example.invalid", status, "failure", {}, None)


def _paid_ledger(tmp_path):
    rows = []
    for path in (tmp_path / "base" / "state" / "gemini-paid-backup").glob("usage-*.jsonl"):
        rows.extend(json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return rows


# ------------------------------------------------- evidence identity (inode)

def _restore_copy(path):
    """Byte-identical restore: new inode/ctime, restored mtime (copy2)."""
    import os
    import shutil
    backup = path.with_name(path.name + ".backup")
    shutil.copy2(path, backup)
    before = path.stat()
    path.unlink()
    shutil.copy2(backup, path)
    backup.unlink()
    after = path.stat()
    assert after.st_ino != before.st_ino or after.st_ctime_ns != before.st_ctime_ns
    assert after.st_mtime_ns == before.st_mtime_ns
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def _flip_one_byte_keep_attributes(path):
    import os
    info = path.stat()
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    path.write_bytes(bytes(raw))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))


def test_identity_helpers_ignore_placement_but_bind_content():
    from src.autoslice.evidence_identity import content_view, recorded_source_stat_matches

    recorded = [1, 100, 0o100644, 0, 10, 555, 999]
    restored = [2, 200, 0o100644, 1001, 10, 555, 1234]
    assert recorded_source_stat_matches(recorded, restored)
    assert not recorded_source_stat_matches(recorded, [2, 200, 0o100644, 0, 11, 555, 1234])
    assert not recorded_source_stat_matches(recorded, [2, 200, 0o100644, 0, 10, 556, 1234])
    row = {"path": "/x", "sha256": "a" * 64, "stat": {"st_dev": 1, "st_ino": 2, "st_size": 3,
                                                     "st_mtime_ns": 4, "st_ctime_ns": 5}}
    moved = {**row, "stat": {**row["stat"], "st_dev": 9, "st_ino": 8, "st_ctime_ns": 7}}
    assert content_view(row) == content_view(moved)
    assert content_view(row) != content_view({**row, "sha256": "b" * 64})


def test_persisted_stat_bindings_are_compared_only_through_the_shared_helper():
    """Structural guard: no evidence reader compares a recorded stat binding by equality."""
    import re
    root = Path(__file__).resolve().parents[1]
    offenders = []
    pattern = re.compile(
        r"""(get\(\s*["']source_stat_binding["']\s*\)|\[\s*["']source_stat_binding["']\s*\])\s*(==|!=)"""
        r"""|(==|!=)\s*\S*get\(\s*["']source_stat_binding["']\s*\)""")
    for path in list((root / "src").rglob("*.py")) + list((root / "scripts").rglob("*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(root)}:{number}")
    assert offenders == []


# ---------------------------------------- shared identity helpers (tier 2)

_CONSUMED_TEXT_CALLERS = {
    "src/autoslice/independent_context_adjudication.py": (
        "_validate_range_acoustic_observation",
        "validate_native_range_context_observation",
        "validate_segmented_range_context_observation",
    ),
}


def _function_source(rel, name):
    import ast
    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment((root / rel).read_text(encoding="utf-8"), node)
    raise AssertionError(f"{rel}:{name} missing")


# ------------------------------------------- xiamen published-recall wiring


# ------------------------------------- C legacy: completed retained + entity


# ---------------------------- tier-2 identity scan: durable stat comparisons

def _restore_in_place(path: Path, payload: bytes | None = None):
    """A byte-identical (or changed) restore: new inode, same size/mtime."""
    import os
    info = os.stat(path)
    data = path.read_bytes() if payload is None else payload
    staged = path.with_name(path.name + ".restored")
    staged.write_bytes(data)
    os.utime(staged, ns=(info.st_atime_ns, info.st_mtime_ns))
    os.replace(staged, path)
    assert os.stat(path).st_ino != info.st_ino


# ------------------------------- K21: read-aloud reuses complete responses

def _bound_cpa_call(tmp_path, calls, *, models=("gpt-fixture",)):
    def llm_call(prompt):
        calls.append(prompt)
        return json.dumps({"is_read_aloud": False, "confidence": 0.99})
    llm_call.cpa_cache_identity = {"transport": "cpa_command", "models": list(models), "effort": "low"}
    llm_call.provider_runtime_binding = {"provider_transport": "command",
                                         "provider_credential_source": "FIXTURE_BOUND"}
    llm_call.completed_review_root = tmp_path / "completed-reviews"
    return llm_call


# ------------- C legacy forward: pronoun discovery keeps its complete reply

def _bound(llm, tmp_path, models=("gpt-fixture",)):
    llm.cpa_cache_identity = {"transport": "cpa_command", "models": list(models), "effort": "low"}
    llm.provider_runtime_binding = {"provider_transport": "command",
                                    "provider_credential_source": "FIXTURE_BOUND"}
    llm.completed_review_root = tmp_path / "completed-reviews"
    return llm
