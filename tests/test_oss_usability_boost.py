"""Regression tests for OSS cross-platform usability, topology decoupling, and runtime GC."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.autoslice import runtime_gc as rgc
from src.autoslice import runtime_gc_extras as rgc_extras
from src.autoslice import version_retirement as vr
from src.autoslice.manual_lane import adapters, detach, layout as lane_layout


def _write_min_gc_config(base: Path) -> None:
    base.mkdir(parents=True, exist_ok=True)
    (base / "runtime-gc.json").write_text(
        json.dumps(
            {
                "schema_version": "autoslice-runtime-gc.v1",
                "preserve": [],
                "retention_days": {"staging": 3, "scratch": 7, "tasks": 30},
            }
        )
        + "\n",
        encoding="utf-8",
    )




def test_portable_sha256_expr_avoids_arithmetic_expansion():
    expr = adapters._portable_sha256_expr("/tmp/sample.bin")
    assert "$(( " not in expr and "$((" not in expr
    assert "sha256sum" in expr and "shasum" in expr and "hashlib" in expr


def test_runtime_gc_cli_dry_run_report_and_history(tmp_path, capsys):
    base = tmp_path / "base"
    home = tmp_path / "home"
    home.mkdir()
    _write_min_gc_config(base)
    plan_file = tmp_path / "plan.json"

    rc = rgc.main(["--base", str(base), "--home", str(home), "--json", str(plan_file)])
    assert rc == 0
    _ = capsys.readouterr()
    out = json.loads(plan_file.read_text(encoding="utf-8"))
    assert out["schema_version"] == rgc.SCHEMA

    rc_rep = rgc.main(["--base", str(base), "--home", str(home), "--report"])
    assert rc_rep == 0
    rep_out = capsys.readouterr().out
    assert "Runtime GC" in rep_out

    rc_hist = rgc.main(["--base", str(base), "--home", str(home), "--show-history"])
    assert rc_hist == 0
    hist_out = capsys.readouterr().out
    assert "history" in hist_out.lower() or "no history" in hist_out.lower() or "Runtime GC" in hist_out


def test_runtime_gc_mutual_exclusion_flags(tmp_path, capsys):
    base = tmp_path / "base"
    _write_min_gc_config(base)
    dummy_plan = tmp_path / "dummy.json"
    dummy_plan.write_text("{}", encoding="utf-8")
    rc = rgc.main(["--base", str(base), "--apply-plan", str(dummy_plan), "--report"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "cannot be combined" in err or "mutually exclusive" in err


def test_runtime_gc_apply_plan_handles_tmp_symlink_and_deletes_safe_file(tmp_path, monkeypatch):
    base = tmp_path / "base"
    home = tmp_path / "home"
    home.mkdir()
    _write_min_gc_config(base)
    old_file = base / "private-runs" / "old-item" / "clip.mp4"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"0123456789")
    old_mtime = 1_600_000_000.0
    os.utime(old_file, (old_mtime, old_mtime))
    os.utime(old_file.parent, (old_mtime, old_mtime))

    monkeypatch.setattr(rgc, "activity", lambda *args, **kwargs: rgc.Activity())
    plan = rgc.collect(base, home=home, now=1_700_000_000.0, live=rgc.Activity())
    target_paths = {t["path"] for t in plan["targets"]}
    assert str(old_file) in target_paths or str(old_file.resolve()) in target_paths
    res = rgc.apply_plan(plan)
    assert res.get("removed") or res.get("deleted") or not old_file.exists()
    assert not old_file.exists()


def test_activity_macos_fails_closed_when_ps_errors(monkeypatch, tmp_path):
    base = tmp_path / "base"
    base.mkdir()

    def _boom(*args, **kwargs):
        raise OSError("ps unavailable")

    monkeypatch.setattr(subprocess, "run", _boom)
    with pytest.raises(RuntimeError, match="macos ps activity scan failed"):
        rgc._activity_macos(base)


@pytest.mark.parametrize("fatal_rc", [2, -9])
def test_activity_macos_fails_closed_on_fatal_lsof_rc_with_partial_output(monkeypatch, tmp_path, fatal_rc):
    base = tmp_path / "base"
    base.mkdir()

    def _fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "/sbin/mount":
            return subprocess.CompletedProcess(cmd, 0, stdout="/dev/disk3s1s1 on / (apfs, local)\n", stderr="")
        if cmd and cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout="100 /bin/zsh /bin/zsh\n", stderr="")
        if cmd and cmd[0] == "/usr/sbin/lsof":
            return subprocess.CompletedProcess(
                cmd, fatal_rc, stdout="p100\nczsh\nf0\nD0x1\ni1\nn/dev/null\n", stderr="fatal\n"
            )
        raise AssertionError(f"unexpected cmd: {cmd!r}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    with pytest.raises(RuntimeError, match="lsof"):
        rgc._activity_macos(base)


@pytest.mark.parametrize("fatal_rc", [2, -9])
def test_active_macos_uuids_fails_closed_on_fatal_lsof_rc_with_partial_output(monkeypatch, fatal_rc):
    def _fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout="/bin/zsh\n", stderr="")
        if cmd and cmd[0] == "/usr/sbin/lsof":
            return subprocess.CompletedProcess(cmd, fatal_rc, stdout="p100\nn/dev/null\n", stderr="fatal\n")
        raise AssertionError(f"unexpected cmd: {cmd!r}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    with pytest.raises(RuntimeError, match="lsof"):
        rgc_extras._active_macos_uuids()


def test_activity_macos_runner_lock_ignores_cross_device_inode_collision_and_detects_real_flock(monkeypatch, tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    lock_file = base / "runner.lock"
    lock_file.write_text("", encoding="utf-8")
    st = os.lstat(lock_file)
    other_dev = st.st_dev + 999

    def _fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "/sbin/mount":
            return subprocess.CompletedProcess(cmd, 0, stdout="/dev/disk3s1s1 on / (apfs, local)\n", stderr="")
        if cmd and cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout="100 /bin/zsh /bin/zsh\n", stderr="")
        if cmd and cmd[0] == "/usr/sbin/lsof":
            out = f"p100\nczsh\nf3\nD{hex(other_dev)}\ni{st.st_ino}\nn/other_vol/unrelated.txt\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        raise AssertionError(f"unexpected cmd: {cmd!r}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert rgc._activity_macos(base).runner_locked is False

    fd = os.open(lock_file, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert rgc._activity_macos(base).runner_locked is True
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def test_retire_versions_refuses_cleanly_on_non_linux_or_non_systemd(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    lay = vr.Layout(root=base)
    with pytest.raises(vr.RetirementRefused) as excinfo:
        vr.retire(lay, apply=False)
    msg = str(excinfo.value)
    assert "UNSUPPORTED_PLATFORM" in msg or "NOT_MULTI_VERSION_SYSTEMD" in msg


def test_detach_local_fallback_without_systemd_or_sudo(monkeypatch, tmp_path):
    monkeypatch.setattr(detach.shutil, "which", lambda name: None)
    log_file = tmp_path / "bg.log"
    res = detach.start(
        [sys.executable, "-c", "print('hello-detach')"],
        unit="test-detach-unit",
        log=log_file,
        max_seconds=30.0,
        cwd=tmp_path,
        cgroup_file=tmp_path / "nonexistent-cgroup",
    )
    assert "pid" in res and int(res["pid"]) > 0


def test_runtime_gc_format_history_reads_daily_timeline(tmp_path):
    ledger = {
        "daily_timeline": {
            "2026-12-28": {
                "runs_total": 3,
                "cumulative_accounted_freed_bytes": 4096,
                "min_free_bytes": 1024 * 1024,
                "runs_refused": 1,
            }
        },
        "journal": [
            {"timestamp_epoch": 1735344000.0, "mode": "dry_run", "status": "DRY_RUN", "accounted_freed_bytes": 0}
        ],
    }
    text = rgc._format_gc_history(ledger, tmp_path / "history.json")
    assert "2026-12-28: runs=3 | freed=4.00 KiB" in text
    assert "refused=1" in text


def test_silero_vad_spans_help_works_without_onnxruntime():
    repo_root = Path(__file__).resolve().parents[1]
    res = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "silero_vad_spans.py"), "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res.returncode == 0
    assert "wav_path" in res.stdout


@pytest.mark.parametrize("fatal_rc", [2, -9])
def test_runtime_gc_main_e2e_refuses_when_macos_lsof_fails_with_partial_output(monkeypatch, tmp_path, fatal_rc, capsys):
    if sys.platform != "darwin":
        pytest.skip("macOS-specific lsof activity scan path")
    base = tmp_path / "base"
    home = tmp_path / "home"
    home.mkdir()
    _write_min_gc_config(base)
    old_file = base / "private-runs" / "active-item" / "clip.mp4"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"0123456789")
    old_mtime = 1_600_000_000.0
    os.utime(old_file, (old_mtime, old_mtime))
    os.utime(old_file.parent, (old_mtime, old_mtime))

    def _fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "/sbin/mount":
            return subprocess.CompletedProcess(cmd, 0, stdout="/dev/disk3s1s1 on / (apfs, local)\n", stderr="")
        if cmd and cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout="100 /bin/zsh /bin/zsh\n", stderr="")
        if cmd and cmd[0] == "/usr/sbin/lsof":
            return subprocess.CompletedProcess(
                cmd, fatal_rc, stdout="p100\nczsh\nf0\nD0x1\ni1\nn/dev/null\n", stderr="fatal\n"
            )
        raise AssertionError(f"unexpected cmd: {cmd!r}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    rc = rgc.main(["--base", str(base), "--home", str(home)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["status"] == "REFUSED"
    assert old_file.exists()


def test_activity_macos_unreadable_runner_lock_fails_closed(monkeypatch, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root bypasses chmod 0000 read checks")
    base = tmp_path / "base"
    base.mkdir()
    lock_file = base / "runner.lock"
    lock_file.write_text("", encoding="utf-8")
    lock_file.chmod(0o000)

    def _fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "/sbin/mount":
            return subprocess.CompletedProcess(cmd, 0, stdout="/dev/disk3s1s1 on / (apfs, local)\n", stderr="")
        if cmd and cmd[0] == "/bin/ps":
            return subprocess.CompletedProcess(cmd, 0, stdout="100 /bin/zsh /bin/zsh\n", stderr="")
        if cmd and cmd[0] == "/usr/sbin/lsof":
            return subprocess.CompletedProcess(
                cmd, 0, stdout="p100\nczsh\nf0\nD0x1\ni1\nn/dev/null\n", stderr=""
            )
        raise AssertionError(f"unexpected cmd: {cmd!r}")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    try:
        assert rgc._activity_macos(base).runner_locked is True
    finally:
        lock_file.chmod(0o600)


def test_activity_macos_real_lsof_protects_open_hardlinked_inode(tmp_path):
    if sys.platform != "darwin":
        pytest.skip("macOS-only zero-mock lsof inode protection test")
    base = tmp_path / "base"
    home = tmp_path / "home"
    ext_dir = tmp_path / "ext"
    home.mkdir()
    ext_dir.mkdir()
    _write_min_gc_config(base)

    cand = base / "private-runs" / "active-item" / "clip.mp4"
    cand.parent.mkdir(parents=True, exist_ok=True)
    cand.write_bytes(b"0123456789" * 64)
    ext_link = ext_dir / "active_hardlink.mp4"
    os.link(cand, ext_link)
    old_mtime = 1_600_000_000.0
    os.utime(cand, (old_mtime, old_mtime))
    os.utime(cand.parent, (old_mtime, old_mtime))

    st = os.lstat(cand)
    holder = subprocess.Popen(
        [sys.executable, "-c", f"import time; f = open({str(ext_link)!r}, 'rb'); print('OPEN', flush=True); time.sleep(30)"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "OPEN"
        act = rgc._activity_macos(base)
        assert (st.st_dev, st.st_ino) in act.inodes
        plan = rgc.collect(base, home=home, now=1_700_000_000.0, live=act)
        assert plan["targets"] == []
    finally:
        holder.terminate()
        holder.wait(timeout=5)


@pytest.mark.parametrize(
    "euid, stderr_text, expect_fallback",
    [
        (1000, "sudo: password required\n", True),
        (1000, "sudo: a password is required\n", True),
        (1000, "sudo: no tty present and no askpass program specified\n", True),
        (1000, "Sorry, user alice is not allowed to execute '/usr/bin/systemd-run' as root.\n", True),
        (1000, "alice is not in the sudoers file. This incident will be reported.\n", True),
        (1000, "sudo: 需要密码\n", True),
        (1000, "sudo: unable to resolve host box\nsudo: 需要密码\n", True),
        (1000, "Failed to start transient service unit: Access denied\n", False),
        (1000, "Failed to start transient service unit: Unit demo.service already exists.\n", False),
        (1000, "Failed to connect to bus: No such file or directory\n", False),
        (1000, "sudo: unable to resolve host box\nFailed to start transient service unit: Access denied\n", False),
        (1000, "sudo: unable to resolve host oci3: Name or service not known\nFailed to find executable /nonexistent/bin: No such file or directory\n", False),
        (1000, "sudo: unable to resolve host oci3\nInvalid unit name\n", False),
        (1000, "sudo: unable to resolve host oci3\nInteractive authentication required.\n", False),
        (1000, "sudo: unable to resolve host oci3\n", False),
        (1000, "sudo: unable to resolve host oci3\nsudo: systemd-run: command not found\n", False),
        (1000, "unexpected failure without sudo marker\n", False),
        (0, "Failed to start transient service unit: Access denied\n", False),
        (0, "sudo: password required\n", False),
    ],
)
def test_detach_service_stderr_classification_matrix(monkeypatch, tmp_path, euid, stderr_text, expect_fallback):
    cgroup = tmp_path / "cgroup"
    cgroup.write_text("0::/system.slice/demo.service\n", encoding="utf-8")
    log_file = tmp_path / "bg.log"
    monkeypatch.setattr(detach.os, "geteuid", lambda: euid)
    monkeypatch.setattr(detach.shutil, "which", lambda name: f"/usr/bin/{name}")
    real_run = subprocess.run

    def _fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "sudo":
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=stderr_text)
        if cmd and cmd[0] == "systemd-run":
            if "--user" in cmd:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Failed to connect to bus\n")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=stderr_text)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(detach.subprocess, "run", _fake_run)
    if expect_fallback:
        res = detach.start(
            [sys.executable, "-c", "print('ok')"],
            unit="test-detach-matrix",
            log=log_file,
            max_seconds=30.0,
            cwd=tmp_path,
            cgroup_file=cgroup,
        )
        assert "pid" in res and int(res["pid"]) > 0
    else:
        with pytest.raises(OSError, match="systemd-run could not start the unit test-detach-matrix"):
            detach.start(
                [sys.executable, "-c", "print('ok')"],
                unit="test-detach-matrix",
                log=log_file,
                max_seconds=30.0,
                cwd=tmp_path,
                cgroup_file=cgroup,
            )
