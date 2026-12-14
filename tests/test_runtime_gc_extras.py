"""Tests for runtime_gc_extras: sandbox GC, agy-cli session expiry, and scheduled version retirement."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time

import pytest

from src.autoslice import runtime_gc as gc
from src.autoslice import runtime_gc_extras as extras
from src.autoslice.version_retirement import RetirementRefused
from tests.test_runtime_gc_terminal_nonmedia import age_tree, declare, put

BIG = gc.DECISION_RECORD_MAX_BYTES + 1


def _fake_proc(tmp_path: Path, procs: dict[int, tuple[bytes, list[str]]] | None = None) -> Path:
    proc = tmp_path / "proc"
    proc.mkdir(exist_ok=True)
    (proc / "locks").write_text("", encoding="utf-8")
    for pid, (cmd, fds) in (procs or {}).items():
        pdir = proc / str(pid)
        (pdir / "fd").mkdir(parents=True)
        (pdir / "cmdline").write_bytes(cmd)
        (pdir / "cwd").symlink_to(tmp_path)
        for idx, target in enumerate(fds):
            (pdir / "fd" / str(idx)).symlink_to(target)
    return proc


def _sandbox_tree(root: Path) -> dict[str, Path]:
    return {
        "media": put(root / "work" / "clip.mp4", 32),
        "recording_name": put(root / "22966160_20261205-20-00-00.flv", 32),
        "recordings_dir": put(root / "recordings" / "raw.mp4", 32),
        "bulk_cache": put(root / "runs" / "packets.jsonl", BIG),
        "repo_copy": put(root / "runs" / "code" / "src" / "autoslice" / "runtime_gc.py"),
        "pycache": put(root / "runs" / "__pycache__" / "x.cpython-311.pyc"),
        "result": put(root / "RESULT.json", BIG),
        "spec": put(root / "SPEC.json", 64),
        "srt": put(root / "clip.srt", BIG),
        "local_script": put(root / "experiment.py", 64),
        "small_json": put(root / "runs" / "cache.json", gc.DECISION_RECORD_MAX_BYTES),
    }


def test_sandbox_discovery_across_home_base_work_and_lane(tmp_path: Path):
    base = tmp_path / "base"
    home = tmp_path / "home"
    work = tmp_path / "work"
    (work / "lane" / "task" / "state").mkdir(parents=True)
    expected = {
        base / "sandbox-b",
        home / "sandbox-h",
        work / "sandbox-w",
        work / "lane" / "sandbox-l",
        work / "lane" / "sb-short",
    }
    for d in expected:
        d.mkdir(parents=True)
    (home / "not-a-sandbox").mkdir()
    link = home / "sandbox-symlink"
    link.symlink_to(home / "not-a-sandbox")

    found = extras.sandbox_roots(base, home, [work])
    assert {p for p, cat in found if cat == "sandbox"} == expected
    assert link not in {p for p, _ in found}


def test_sandbox_idle_and_terminal_gc_protect_recordings_and_records(tmp_path: Path):
    base = tmp_path / "base"
    base.mkdir(parents=True)
    home = tmp_path / "home"
    work = tmp_path / "work"
    (work / "lane" / "task" / "state").mkdir(parents=True)

    sb_idle = work / "lane" / "sandbox-trial"
    sb_pressure = home / "sandbox-pressure"
    sb_term = work / "lane" / "sb-declared"
    idle_files = _sandbox_tree(sb_idle)
    pressure_files = _sandbox_tree(sb_pressure)
    term_files = _sandbox_tree(sb_term)
    declare(sb_term, "abandoned")

    age_tree(tmp_path, days=10)
    # Put sb_pressure back at 3 days old (kept at >=20 GiB free, reclaimed under <20 GiB pressure).
    age_tree(sb_pressure, days=3)

    normal = gc.collect(
        base,
        home=home,
        live=gc.Activity(),
        free_bytes=30 * gc.GIB,
        configured=frozenset({str(work)}),
    )
    normal_targets = {Path(row["path"]): row["lifecycle"] for row in normal["targets"]}
    for files in (idle_files, term_files):
        assert files["media"] in normal_targets
        assert files["bulk_cache"] in normal_targets
        assert files["repo_copy"] in normal_targets
        assert files["pycache"] in normal_targets
        for keep_key in ("recording_name", "recordings_dir", "result", "spec", "srt", "local_script", "small_json"):
            assert files[keep_key] not in normal_targets
    assert pressure_files["media"] not in normal_targets

    pressured = gc.collect(
        base,
        home=home,
        live=gc.Activity(),
        free_bytes=15 * gc.GIB,
        configured=frozenset({str(work)}),
    )
    pressured_targets = {Path(row["path"]) for row in pressured["targets"]}
    assert pressure_files["media"] in pressured_targets
    assert pressure_files["bulk_cache"] in pressured_targets
    assert pressure_files["repo_copy"] in pressured_targets
    assert pressure_files["recording_name"] not in pressured_targets

    # Recent write (<24h) or active process protects the sandbox.
    put(sb_idle / "note.md", content=b"fresh")
    after_write = gc.collect(
        base,
        home=home,
        live=gc.Activity(),
        free_bytes=30 * gc.GIB,
        configured=frozenset({str(work)}),
    )
    assert all(not str(p).startswith(str(sb_idle)) for p in {row["path"] for row in after_write["targets"]})

    busy = gc.collect(
        base,
        home=home,
        live=gc.Activity(paths={term_files["media"]}),
        free_bytes=30 * gc.GIB,
        configured=frozenset({str(work)}),
    )
    assert all(not str(p).startswith(str(sb_term)) for p in {row["path"] for row in busy["targets"]})


def test_recycle_agy_sessions_respects_expiry_proc_and_non_uuid_files(tmp_path: Path):
    home = tmp_path / "home"
    cli = home / ".gemini" / "antigravity-cli"
    convs = cli / "conversations"
    brain = cli / "brain"
    convs.mkdir(parents=True)
    brain.mkdir(parents=True)
    (cli / "log").mkdir()

    settings = put(cli / "settings.json", content=b"{}")
    summaries = put(convs / "conversation_summaries.db", content=b"summary")
    protos = put(cli / "log" / "jetbox.log", content=b"log")

    uid_old = "11111111-1111-1111-1111-111111111111"
    uid_ro = "22222222-2222-2222-2222-222222222222"
    uid_live = "33333333-3333-3333-3333-333333333333"
    uid_recent = "44444444-4444-4444-4444-444444444444"

    for uid in (uid_old, uid_ro, uid_live, uid_recent):
        put(convs / f"{uid}.db", 128)
        put(convs / f"{uid}.db-wal", 64)
        put(brain / uid / ".system_generated" / "logs" / "transcript.jsonl", 256)

    age_tree(cli, days=10)
    age_tree(brain / uid_recent, days=1)
    age_tree(convs, days=10)
    now = time.time()
    os.utime(convs / f"{uid_recent}.db", (now - gc.DAY, now - gc.DAY))

    # Simulate read-only mode bits on uid_ro brain subtree (e.g., locked fixture).
    ro_file = brain / uid_ro / ".system_generated" / "logs" / "transcript.jsonl"
    os.chmod(ro_file, 0o444)
    os.chmod(ro_file.parent, 0o555)

    proc = _fake_proc(tmp_path, {4242: (f"agy --resume {uid_live}".encode(), [])})
    dry = extras.recycle_agy_sessions(home, pressure=False, proc=proc, now=now, apply=False)
    assert dry["status"] == "DRY_RUN"
    assert dry["expired_sessions"] == 2
    assert dry["active_protected"] == 1
    assert dry["recent_retained"] == 1
    assert (brain / uid_old).exists()

    applied = extras.recycle_agy_sessions(home, pressure=False, proc=proc, now=now, apply=True)
    assert applied["status"] == "APPLIED"
    assert applied["expired_sessions"] == 2
    assert applied["removed_paths"] == 6  # 2 * (db + db-wal + brain_dir)
    assert not (brain / uid_old).exists() and not (convs / f"{uid_old}.db").exists()
    assert not (brain / uid_ro).exists() and not (convs / f"{uid_ro}.db").exists()
    assert (brain / uid_live).is_dir() and (convs / f"{uid_live}.db").is_file()
    assert (brain / uid_recent).is_dir() and (convs / f"{uid_recent}.db").is_file()
    assert settings.is_file() and summaries.is_file() and protos.is_file()


def test_retire_scheduled_versions_and_main_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    base = tmp_path / "base"
    base.mkdir(parents=True)
    home = tmp_path / "home"
    (base / "runtime-gc.json").write_text(json.dumps({"apply_enabled": True, "home": str(home)}), encoding="utf-8")
    monkeypatch.setattr(gc, "activity", lambda *_: gc.Activity())

    # Without versions/ -> SKIPPED_NO_VERSIONS
    assert extras.retire_scheduled_versions(base)["status"] == "SKIPPED_NO_VERSIONS"

    (base / "versions").mkdir()
    monkeypatch.setattr(extras.os, "geteuid", lambda: 1000)
    assert extras.retire_scheduled_versions(base)["status"] == "SKIPPED_NOT_ROOT"

    monkeypatch.setattr(extras.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        extras,
        "retire_versions",
        lambda *_a, **_kw: {"status": "APPLIED", "removed": ["a" * 40], "runtime_gc": {"removed": ["b" * 40]}},
    )
    rep = extras.retire_scheduled_versions(base)
    assert rep == {"status": "APPLIED", "removed": ["a" * 40], "gc_removed": ["b" * 40], "error": ""}

    proc = _fake_proc(tmp_path)
    capsys.readouterr()
    rc = gc.main(["--base", str(base), "--home", str(home), "--proc", str(proc), "--scheduled"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["status"] == "APPLIED"
    assert out["agy_sessions"]["status"] == "ABSENT"
    assert out["retired_versions"]["removed"] == ["a" * 40]

    monkeypatch.setattr(extras, "retire_versions", lambda *_a, **_kw: (_ for _ in ()).throw(RetirementRefused("NO_WRAPPER")))
    refused = extras.retire_scheduled_versions(base)
    assert refused["status"] == "REFUSED" and "NO_WRAPPER" in refused["error"]
