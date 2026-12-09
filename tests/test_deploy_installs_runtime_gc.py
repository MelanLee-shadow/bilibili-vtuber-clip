"""A production deploy leaves the scheduled runtime GC on the deployed code (or proves it did not change).

The scheduled GC runs the version pinned in /usr/local/sbin/oci3-runtime-gc, not /opt/bilive/autoslice/current,
so a fix to GC code never took effect without a manual reinstall. Nothing here touches /opt or the network:
the deploy tail runs against a fake installer, and the real installer's --status runs against a fake ssh.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "scripts/deploy_oci3_shadow_autoslice.sh"
INSTALLER = ROOT / "scripts/install_oci3_runtime_gc.sh"
COMMIT = "c" * 40
OLD = "a" * 40

FAKE_INSTALLER = """#!/bin/bash
echo "$*" >> "$STATE/calls.log"
if [ "$1" = --status ]; then
    pinned=$(cat "$STATE/pinned"); tree=$(cat "$STATE/tree")
    echo "GC_STATUS pinned=$pinned target=$3 tree=$tree"
    [ "$tree" = same ]
    exit
fi
rc=$(cat "$STATE/install_rc"); [ "$rc" = 0 ] || exit "$rc"
echo same > "$STATE/tree"
[ -e "$STATE/pin_stays" ] || printf '%s\\n' "$2" > "$STATE/pinned"
"""


def _run_tail(tmp_path: Path, *, tree: str, install_rc: int = 0, pin_stays: bool = False, crawler: int = 0):
    state = tmp_path / "state"
    (state).mkdir()
    (state / "pinned").write_text(OLD + "\n")
    (state / "tree").write_text(tree + "\n")
    (state / "install_rc").write_text(f"{install_rc}\n")
    if pin_stays:
        (state / "pin_stays").touch()
    fake_root = tmp_path / "root"
    (fake_root / "scripts").mkdir(parents=True)
    installer = fake_root / "scripts/install_oci3_runtime_gc.sh"
    installer.write_text(FAKE_INSTALLER)
    installer.chmod(0o755)
    source = DEPLOY.read_text(encoding="utf-8")
    tail = source[source.index("# Independent read-only crawler timers"):]
    script = tmp_path / "tail.sh"
    script.write_text(textwrap.dedent(f"""
        set -Eeuo pipefail
        export STATE={state}
        ROOT={fake_root} HOST=oci3 BASE=/opt/bilive/autoslice COMMIT={COMMIT} OWNER={COMMIT}-20100609T000000Z-1 VERSIONED=1
        MANIFEST_SHA={"a" * 64} MIN_AVAILABLE_BYTES=2147483648 TEMPORARY_MINIMUM_ARGUMENT=default BOOTSTRAP_LEASE_ACK=0
        ssh() {{ return {crawler}; }}
        remote() {{ return 0; }}
        set +e
        """).lstrip() + tail)
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True)
    calls = (state / "calls.log").read_text().splitlines()
    return result, calls


def test_changed_gc_code_installs_through_the_installer_and_reads_the_pin_back(tmp_path):
    result, calls = _run_tail(tmp_path, tree="differs")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [f"--status oci3 {COMMIT}", f"oci3 {COMMIT}", f"--status oci3 {COMMIT}"]
    assert "NOT on this commit" not in result.stderr


def test_unchanged_gc_code_skips_the_install_and_says_so(tmp_path):
    result, calls = _run_tail(tmp_path, tree="same")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [f"--status oci3 {COMMIT}"]
    assert "install skipped" in result.stdout


@pytest.mark.parametrize("kwargs", [{"install_rc": 5}, {"pin_stays": True}], ids=["installer-fails", "readback-differs"])
def test_gc_not_installed_fails_the_deploy_without_undoing_the_commit(tmp_path, kwargs):
    result, calls = _run_tail(tmp_path, tree="differs", **kwargs)
    assert result.returncode == 9, result.stdout + result.stderr
    assert "scheduled runtime GC is NOT on this commit" in result.stderr
    assert "remains COMMITTED" in result.stderr and "no main rollback was attempted" in result.stderr
    assert calls[:2] == [f"--status oci3 {COMMIT}", f"oci3 {COMMIT}"]


def test_gc_step_is_independent_of_the_other_post_commit_components(tmp_path):
    result, calls = _run_tail(tmp_path, tree="differs", crawler=4)
    assert result.returncode == 9
    assert "crawler timer installation incomplete" in result.stderr
    assert "NOT on this commit" not in result.stderr  # GC was installed although the crawler timers failed
    assert len(calls) == 3


def test_deploy_runs_the_gc_step_after_commit_and_never_in_stage_mode():
    source = DEPLOY.read_text(encoding="utf-8")
    step = source.index('"$GC_INSTALLER" --status')
    assert source.index("COMMITTED=1") < step
    assert source.index('if [ "$STAGE_VERSION" = 1 ]; then\n    printf \'OCI3 sealed version staged') < step
    assert "systemctl" not in source  # the installer, not the deployer, owns the unit files


# --- the real installer's --status against a fake ssh ------------------------------------------------

FAKE_SSH = """#!{python}
import os, sys
cmd = sys.argv[-1]
state = os.environ["GC_FAKE_REMOTE"]
if cmd == "sudo -n cat /usr/local/sbin/oci3-runtime-gc":
    sys.stdout.write(open(state + "/wrapper").read() if os.path.exists(state + "/wrapper") else "")
    sys.exit(0 if os.path.exists(state + "/wrapper") else 1)
prefix, suffix = "sudo -n cat /opt/bilive/runtime-gc/", "/SOURCE_COMMIT"
if cmd.startswith(prefix) and cmd.endswith(suffix):
    sha = cmd[len(prefix):-len(suffix)]
    path = state + "/source-" + sha
    if os.path.exists(path):
        sys.stdout.write(open(path).read()); sys.exit(0)
    sys.exit(1)
sys.exit(97)
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture
def gc_history(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts/lib").mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "T")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "commit.gpgsign", "false")
    shutil.copyfile(INSTALLER, root / "scripts/install_oci3_runtime_gc.sh")
    shutil.copyfile(ROOT / "scripts/lib/explicit_commit.sh", root / "scripts/lib/explicit_commit.sh")
    shas = {}
    for name, files in (
        ("base", {"src/a": "1", "assets/x": "1", "config/c": "1", "profiles/p": "1", "docs/d": "1", "tests/t": "1"}),
        ("docs-only", {"docs/d": "2", "tests/t": "2", "README.md": "2"}),
        ("src", {"src/a": "2"}),
        ("assets", {"assets/x": "2"}),
        ("new-script", {"scripts/new.py": "1"}),
    ):
        for relative, text in files.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text)
        _git(root, "add", ".")
        _git(root, "commit", "-qm", name)
        shas[name] = _git(root, "rev-parse", "HEAD")
    remote = tmp_path / "remote"
    remote.mkdir()
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    ssh = fakebin / "ssh"
    ssh.write_text(FAKE_SSH.format(python=sys.executable))
    ssh.chmod(0o755)
    env = {**os.environ, "PATH": f"{fakebin}{os.pathsep}{os.environ['PATH']}", "GC_FAKE_REMOTE": str(remote)}

    def pin(sha: str, *, source: str | None = None) -> None:
        (remote / "wrapper").write_text(
            "#!/bin/sh\nset -eu\nexec /opt/bilive/autoslice/venv-main/bin/python -B \\\n"
            f"    /opt/bilive/runtime-gc/{sha}/scripts/runtime_gc.py --scheduled\n")
        (remote / f"source-{sha}").write_text((source or sha) + "\n")

    def status(target: str):
        return subprocess.run(["bash", str(root / "scripts/install_oci3_runtime_gc.sh"), "--status", "oci3", target],
                              cwd=root, env=env, text=True, capture_output=True, timeout=30)
    return shas, remote, pin, status


@pytest.mark.parametrize(("target", "same"), [("docs-only", True), ("src", False), ("assets", False), ("new-script", False)])
def test_status_compares_exactly_the_directories_the_version_ships(gc_history, target, same):
    shas, _, pin, status = gc_history
    pin(shas["base"])
    # a path the version ships (config, profiles, scripts too) is judged by tree identity, not a hand-listed file
    result = status(shas[target])
    assert (result.returncode == 0) == same, result.stdout + result.stderr
    assert f"pinned={shas['base']} target={shas[target]} tree={'same' if same else 'differs'}" in result.stdout


def test_status_is_same_for_the_pinned_commit_itself_and_for_a_later_docs_only_one(gc_history):
    shas, _, pin, status = gc_history
    pin(shas["base"])
    assert status(shas["base"]).returncode == 0


@pytest.mark.parametrize("damage", ["no-wrapper", "unpinned-wrapper", "source-mismatch", "pinned-commit-unknown-locally", "no-source"])
def test_status_reports_unknown_not_same_when_the_installed_version_is_unreadable(gc_history, damage):
    shas, remote, pin, status = gc_history
    if damage == "unpinned-wrapper":
        (remote / "wrapper").write_text("#!/bin/sh\nexec /opt/bilive/runtime-gc/current/scripts/runtime_gc.py\n")
    elif damage == "source-mismatch":
        pin(shas["base"], source=shas["src"])
    elif damage == "pinned-commit-unknown-locally":
        pin("9" * 40)
    elif damage == "no-source":
        pin(shas["base"])
        (remote / f"source-{shas['base']}").unlink()
    result = status(shas["docs-only"])  # the trees would be equal, so only "unreadable" can make this fail
    assert result.returncode == 3, result.stdout + result.stderr
    assert "tree=unknown" in result.stdout


def test_archive_and_status_share_the_one_definition_of_gc_code():
    source = INSTALLER.read_text(encoding="utf-8")
    assert len(re.findall(r"^gc_tree_paths=\(", source, re.M)) == 1
    assert 'archive "$commit" "${gc_tree_paths[@]}"' in source
    assert 'for path in "${gc_tree_paths[@]}"' in source
    assert not re.search(r"archive \"\$commit\" src", source)
