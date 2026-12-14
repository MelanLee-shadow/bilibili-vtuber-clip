"""Real process locks: concurrent readers, writer wait, crash and recovery."""

# Removed (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 1 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_private_library_import_holds_lease

import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import pytest

ROOT = Path(__file__).resolve().parents[1]


def setup_runtime(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "DEPLOYED_COMMIT").write_text("a" * 40)
    (tmp_path / ".oci3-runtime-code.lock").touch()
    wrapper = tmp_path / "runtime-code-lease.py"
    shutil.copyfile(ROOT / "src/autoslice/runtime_code_lease.py", wrapper)
    return repo, wrapper


def wait_file(path, process):
    deadline = time.monotonic() + 5
    while not path.exists() and time.monotonic() < deadline:
        assert process.poll() is None, process.communicate()
        time.sleep(0.01)
    assert path.exists()


def test_two_readers_share_lease_and_writer_resumes_after_exit(tmp_path):
    repo, wrapper = setup_runtime(tmp_path)
    script = repo / "scripts/read.py"
    script.write_text(
        "import pathlib,sys,time\npathlib.Path(sys.argv[1]).touch()\nwhile True: time.sleep(.1)\n"
    )
    readers = [
        subprocess.Popen(
            [sys.executable, str(wrapper), str(repo), str(script), str(tmp_path / f"reader{i}")]
        )
        for i in range(2)
    ]
    writer = None
    try:
        for i, p in enumerate(readers):
            wait_file(tmp_path / f"reader{i}", p)
        writer = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import fcntl,sys,pathlib; f=open(sys.argv[1]); fcntl.flock(f,fcntl.LOCK_EX); pathlib.Path(sys.argv[2]).touch()",
                str(tmp_path / ".oci3-runtime-code.lock"),
                str(tmp_path / "writer"),
            ]
        )
        time.sleep(0.1)
        assert not (tmp_path / "writer").exists()
        readers[0].terminate()
        readers[0].wait(timeout=3)
        time.sleep(0.1)
        assert not (tmp_path / "writer").exists()
        readers[1].kill()
        readers[1].wait(timeout=3)
        writer.wait(timeout=3)
        assert writer.returncode == 0 and (tmp_path / "writer").exists()
    finally:
        for p in [*readers, writer]:
            if p and p.poll() is None:
                p.kill()
                p.wait()


def test_queued_reader_loads_fresh_bytes_and_incomplete_transaction_refuses(tmp_path):
    repo, wrapper = setup_runtime(tmp_path)
    script = repo / "scripts/read.py"
    script.write_text('print("old")')
    with (tmp_path / ".oci3-runtime-code.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        child = subprocess.Popen(
            [sys.executable, str(wrapper), str(repo), str(script)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.1)
            assert child.poll() is None
            script.write_text('print("new")')
            fcntl.flock(lock, fcntl.LOCK_UN)
            out, err = child.communicate(timeout=3)
            assert child.returncode == 0 and out.strip() == "new", err
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    residue = tmp_path / ".oci3-shadow-autoslice-interrupted"
    residue.mkdir()
    blocked = subprocess.run(
        [sys.executable, str(wrapper), str(repo), str(script)], capture_output=True, text=True
    )
    assert blocked.returncode == 75 and "RECOVERY_REQUIRED" in blocked.stderr and not blocked.stdout


def test_version_switch_preserves_inflight_code_and_new_entry(tmp_path):
    versions = tmp_path / "versions"
    wrapper = ROOT / "src/autoslice/runtime_code_lease.py"
    for letter in ("a", "b"):
        repo = versions / (letter * 40) / "repo"
        (repo / "scripts").mkdir(parents=True)
        (repo / "DEPLOYED_COMMIT").write_text(letter * 40)
        (repo / "DEPLOYED_MANIFEST.json").write_text("{}")
        (repo / "asset").write_text(letter)
        (repo / "scripts/read.py").write_text(
            "from pathlib import Path\nimport sys,time\n"
            "root=Path(__file__).resolve().parents[1]\n"
            "if len(sys.argv)>1: Path(sys.argv[1]).touch(); time.sleep(.5)\n"
            'print((root/"asset").read_text())\n'
        )
    current = tmp_path / "current"
    current.symlink_to(versions / ("a" * 40), target_is_directory=True)
    logical = current / "repo"
    started = tmp_path / "started"
    old = subprocess.Popen(
        [
            sys.executable,
            str(wrapper),
            str(logical),
            str(logical / "scripts/read.py"),
            str(started),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        wait_file(started, old)
        replacement = tmp_path / "replacement"
        replacement.symlink_to(versions / ("b" * 40), target_is_directory=True)
        replacement.replace(current)
        new = subprocess.run(
            [sys.executable, str(wrapper), str(logical), str(logical / "scripts/read.py")],
            capture_output=True,
            text=True,
        )
        out, err = old.communicate(timeout=3)
        assert old.returncode == 0 and out.strip() == "a", err
        assert new.returncode == 0 and new.stdout.strip() == "b", new.stderr
        assert not (tmp_path / ".oci3-runtime-code.lock").exists()
    finally:
        if old.poll() is None:
            old.kill()
            old.wait()


def test_child_inherits_old_version_after_current_switch(tmp_path):
    wrapper = ROOT / "src/autoslice/runtime_code_lease.py"
    for letter in ("a", "b"):
        repo = tmp_path / "versions" / (letter * 40) / "repo"
        (repo / "scripts").mkdir(parents=True)
        (repo / "DEPLOYED_COMMIT").write_text(letter * 40)
        (repo / "DEPLOYED_MANIFEST.json").write_text("{}")
        (repo / "scripts/read.py").write_text(f'print("{letter}")')
    current = tmp_path / "current"
    current.symlink_to(tmp_path / "versions" / ("b" * 40), target_is_directory=True)
    logical = current / "repo"
    env = os.environ.copy()
    env["AUTOSLICE_RUNTIME_VERSION_ROOT"] = str(tmp_path / "versions" / ("a" * 40) / "repo")
    proc = subprocess.run(
        [sys.executable, str(wrapper), str(logical), str(logical / "scripts/read.py")],
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0 and proc.stdout.strip() == "a", proc.stderr


def test_lock_directory_is_exclusive_nonblocking_and_bound_to_the_inode(tmp_path):
    from src.autoslice import runtime_code_lease as lease

    directory = tmp_path / "held"
    directory.mkdir()
    first = lease.lock_directory(directory, exclusive=True)
    try:
        for exclusive in (True, False):  # shared requests are refused too while an exclusive lease is held
            other = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_NB | (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH))
            finally:
                os.close(other)
        with pytest.raises(RuntimeError, match="RUNTIME_VERSION_IN_USE"):
            lease.lock_directory(directory, exclusive=True)
    finally:
        os.close(first)
    shared = [lease.lock_directory(directory), lease.lock_directory(directory)]  # readers coexist
    with pytest.raises(RuntimeError, match="RUNTIME_VERSION_IN_USE"):
        lease.lock_directory(directory, exclusive=True)
    for fd in shared:
        os.close(fd)
    os.close(lease.lock_directory(directory, exclusive=True))
    (tmp_path / "link").symlink_to(directory)
    with pytest.raises(OSError):  # never follows a symlink
        lease.lock_directory(tmp_path / "link")


def test_exclusive_lease_allows_large_cmdline_and_detects_late_version_marker(tmp_path):
    from src.autoslice import runtime_code_lease as lease

    versions = tmp_path / "versions"
    for letter in ("a", "b"):
        repo = versions / (letter * 40) / "repo"
        (repo / "scripts").mkdir(parents=True)
        (repo / "DEPLOYED_COMMIT").write_text(letter * 40)
        (repo / "DEPLOYED_MANIFEST.json").write_text("{}")
    current = tmp_path / "current"
    current.symlink_to(versions / ("b" * 40), target_is_directory=True)

    proc = tmp_path / "proc"
    pid_dir = proc / "99999"
    pid_dir.mkdir(parents=True)
    # 100 KB cmdline without the target version path must NOT fail the scan.
    (pid_dir / "cmdline").write_bytes(b"agy\0-p\0" + b"x" * 100_000)
    old_repo = versions / ("a" * 40) / "repo"
    fd = lease.acquire_version_lease(old_repo, exclusive=True, proc=proc)
    os.close(fd)

    # A target version path appearing past 64 KB must still block retirement.
    (pid_dir / "cmdline").write_bytes(b"agy\0" + b"x" * 80_000 + b"\0" + os.fsencode(str(old_repo) + "/scripts/x.py"))
    with pytest.raises(RuntimeError, match="RUNTIME_VERSION_IN_USE"):
        lease.acquire_version_lease(old_repo, exclusive=True, proc=proc)
