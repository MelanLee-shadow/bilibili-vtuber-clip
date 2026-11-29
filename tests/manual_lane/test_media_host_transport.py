"""Ordinary media-host execution and CPA response transport, with no network calls."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice.manual_lane import adapters, cli
from src.autoslice.manual_lane.adapters import RemoteResult, SshCpaJudge
from src.autoslice.manual_lane.state import ClipState


def test_cli_run_selects_local_only_when_explicit(tmp_path, monkeypatch):
    task = tmp_path / "task"
    ClipState.create(task / "state/c.json", clip={"cid": "c", "remote_dir": str(tmp_path / "media")}, session={})
    selected = []

    def run(ctx, *args, **kwargs):
        selected.append(ctx.adapters.remote)
        return SimpleNamespace(passed=[], reused=[], stopped_at=None, reason=None, halted_before_upload=True)

    monkeypatch.setattr(cli, "run_clip", run)
    args = ["run", "--task-dir", str(task), "--cid", "c", "--until", "0"]
    assert cli.main(args) == 0
    assert isinstance(selected[-1], adapters.SshRemote)
    assert cli.main([*args, "--on-media-host"]) == 0
    assert isinstance(selected[-1], adapters.LocalRemote)
    assert selected[-1] is not selected[0]


def test_local_scripts_use_bash_preserve_result_and_timeout(tmp_path):
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    result = remote.run_script(name="failure", body="printf 'ok'; printf 'bad' >&2; exit 7\n", timeout=5)
    assert (result.rc, result.stdout, result.stderr) == (7, "ok", "bad")
    assert (tmp_path / "scripts/failure.sh").read_text().startswith("#!/bin/bash\nset -uo pipefail\n")
    assert remote.run_script(name="intentional-124", body="exit 124\n", timeout=5).rc == 124
    with pytest.raises(subprocess.TimeoutExpired):
        remote.run_script(name="timeout", body="sleep 3\n", timeout=1)


def test_local_copy_is_byte_preserving_for_same_and_different_paths(tmp_path):
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    source = tmp_path / "source.bin"
    data = bytes(range(256)) * 9
    source.write_bytes(data)
    remote.put(source, str(source))
    remote.get(str(source), source)
    hardlink = tmp_path / "hardlink.bin"
    hardlink.hardlink_to(source)
    remote.put(source, str(hardlink))
    remote.get(str(hardlink), source)
    copy = tmp_path / "target" / "copy.bin"
    remote.put(source, str(copy))
    received = tmp_path / "received" / "copy.bin"
    remote.get(str(copy), received)
    assert all(p.read_bytes() == data for p in (source, hardlink, copy, received))
    assert remote.sha256(str(copy)) == hashlib.sha256(data).hexdigest()
    assert remote.sha256(str(tmp_path / "absent")) is None
    with pytest.raises((OSError, RuntimeError)):
        remote.get(str(tmp_path / "absent"), received)


@pytest.mark.parametrize("complete", [True, False])
def test_cpa_reads_actual_json_through_remote_without_ssh(tmp_path, monkeypatch, complete):
    local = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    clip = tmp_path / "clip"
    calls = []

    class OfflineProvider:
        def put(self, source: Path, target: str):
            local.put(source, target)

        def run_script(self, *, name, body, timeout):
            calls.append(name)
            if name == "cpa-synthetic":
                out = clip / "cpa/synthetic.out.json"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps({"complete": complete, "text": "synthetic", "attempts": 1,
                                           "prompt_sha256": hashlib.sha256(adapters._wire_prompt("synthetic").encode()).hexdigest(),
                                           "model": adapters.CPA_JUDGE_MODEL, "effort": adapters.CPA_JUDGE_EFFORT, "stream": True,
                                           "http_log": [{"http": 200}], "usage": {"output_tokens": 3}}))
                return RemoteResult(0, "", "")
            return local.run_script(name=name, body=body, timeout=timeout)

    def forbidden(*args, **kwargs):
        raise AssertionError("the CPA read must use the selected Remote")

    monkeypatch.setattr(adapters, "_ssh", forbidden)
    result = SshCpaJudge(OfflineProvider()).ask(call_id="synthetic", prompt_text="synthetic", remote_dir=str(clip))
    assert calls == ["cpa-synthetic", "cpa-read-synthetic"]
    assert result["complete"] is complete and result["rc"] == (0 if complete else 1)
    assert result["response_text"] == ("synthetic" if complete else "")
    assert result["http_log"] == [{"http": 200}] and result["usage"] == {"output_tokens": 3}


def test_ssh_scripts_use_host_timeout_and_pass_root_deadline(tmp_path, monkeypatch):
    calls = []

    def fake_ssh(host, command, *, timeout, input_bytes=None):
        calls.append((command, timeout, input_bytes))
        return RemoteResult(0, "", "")

    monkeypatch.setattr(adapters, "_ssh", fake_ssh)
    remote = adapters.SshRemote(host="offline", scripts_dir="/tmp/offline")
    assert remote.run_script(name="fake", body="sleep 99\n", timeout=30).rc == 0
    assert calls[1][0].startswith("timeout -k 2.25 34.5 bash ") and calls[1][1] == 39        # script limit 30 + 2 graces, local wait 30 + margin
    assert b"MANUAL_LANE" in calls[0][2]
    root = adapters.root_script("sleep 99", env=())
    assert "sudo -n timeout -k " in root and "MANUAL_LANE" in root


def test_ssh_script_ended_by_the_host_watchdog_is_a_timeout_not_a_result(monkeypatch):
    import time

    def watchdog_after(seconds, rc):
        def fake_ssh(host, command, *, timeout, input_bytes=None):
            if input_bytes is not None:                 # the script upload
                return RemoteResult(0, "", "")
            time.sleep(seconds)
            return RemoteResult(rc, "", "")
        return fake_ssh

    remote = adapters.SshRemote(host="offline", scripts_dir="/tmp/offline")
    monkeypatch.setattr(adapters, "_ssh", watchdog_after(0, 124))
    assert remote.run_script(name="own-124", body="exit 124\n", timeout=30).rc == 124     # the script's own code, long before the limit
    monkeypatch.setattr(adapters, "_ssh", watchdog_after(2, 124))
    with pytest.raises(subprocess.TimeoutExpired):
        remote.run_script(name="slow", body="sleep 99\n", timeout=2)
    monkeypatch.setattr(adapters, "_ssh", watchdog_after(2, 137))
    with pytest.raises(subprocess.TimeoutExpired):
        remote.run_script(name="killed", body="sleep 99\n", timeout=2)


def test_local_timeout_kills_term_ignoring_child_and_grandchild(tmp_path):
    import os
    import signal
    import sys
    import time

    pids = tmp_path / "pids"
    worker = tmp_path / "worker.py"
    worker.write_text("""import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, '-c', 'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)'])
with open(sys.argv[1], 'w') as f: f.write(f'{os.getpid()} {child.pid}')
time.sleep(30)
""")
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    try:
        try:
            remote.run_script(name="tree", body=f'trap "exit 0" TERM\n{sys.executable} {worker} {pids} >/dev/null 2>&1 &\nwait\n', timeout=2)
        except subprocess.TimeoutExpired:
            pass
        ids = [int(x) for x in pids.read_text().split()]
        def alive(pid):
            try:
                os.kill(pid, 0)
                state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
                return bool(state) and not state.startswith("Z")
            except ProcessLookupError:
                return False
        deadline = time.monotonic() + 1
        while any(alive(pid) for pid in ids) and time.monotonic() < deadline:
            time.sleep(.05)
        assert not any(alive(pid) for pid in ids)
    finally:
        if pids.exists():
            for pid in map(int, pids.read_text().split()):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_root_watchdog_uses_remaining_caller_budget_and_kills_ignored_children(tmp_path, monkeypatch):
    import os
    import shlex
    import signal
    import sys
    import time

    shim = tmp_path / 'bin'
    shim.mkdir()
    sudo = shim / 'sudo'
    sudo.write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
    sudo.chmod(0o755)
    monkeypatch.setenv('PATH', str(shim) + os.pathsep + os.environ['PATH'])
    pids = tmp_path / 'root-pids'
    worker = tmp_path / 'root-worker.py'
    worker.write_text("""import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, '-c', 'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)'])
with open(sys.argv[1], 'w') as f: f.write(f'{os.getpid()} {child.pid}')
time.sleep(30)
""")
    command = shlex.join([sys.executable, str(worker), str(pids)]) + ' >/dev/null 2>&1 & wait'
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / 'scripts'))
    try:
        try:
            remote.run_script(name='root-tree', body=adapters.root_script(command, env=()), timeout=2)
        except subprocess.TimeoutExpired:
            pass
        ids = [int(value) for value in pids.read_text().split()]
        def alive(pid):
            try:
                os.kill(pid, 0)
                state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
                return bool(state) and not state.startswith('Z')
            except ProcessLookupError:
                return False
        deadline = time.monotonic() + 1
        while any(alive(pid) for pid in ids) and time.monotonic() < deadline:
            time.sleep(.05)
        assert not any(alive(pid) for pid in ids)
    finally:
        if pids.exists():
            for pid in map(int, pids.read_text().split()):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_a_monitor_shell_sleeps_the_grace_period_plus_margin_on_term_not_a_minute():
    script, watchdog = adapters._script("true\n", 1800)
    _, grace, _ = adapters._timeout_limits(1800)
    assert f"trap 'sleep {grace + adapters.TRAP_MARGIN_S:g}' TERM" in script and f"timeout -k {grace:g} " in watchdog
    assert f"export MANUAL_LANE_ROOT_GRACE={grace:g} MANUAL_LANE_TRAP_SLEEP={grace + adapters.TRAP_MARGIN_S:g}" in script
    assert "sleep 60" not in script
    untimed, _ = adapters._script("true\n", None)
    assert f"trap 'sleep {adapters.DEFAULT_TRAP_SLEEP_S:g}' TERM" in untimed
    root = adapters.root_script("true", env=())
    assert 'trap "sleep $MANUAL_LANE_TRAP_SLEEP" TERM' in root and "sleep 60" not in root


def test_root_output_is_handed_back_even_when_the_root_timeout_killed_the_command(tmp_path, monkeypatch):
    import os

    shim = tmp_path / 'bin'
    shim.mkdir()
    (shim / 'sudo').write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
    (shim / 'chown').write_text(f'#!/bin/sh\nsleep 0.2\necho "$@" >> {tmp_path}/chowned\n')
    for name in ('sudo', 'chown'):
        (shim / name).chmod(0o755)
    monkeypatch.setenv('PATH', str(shim) + os.pathsep + os.environ['PATH'])
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / 'scripts'))
    body = adapters.root_script('sleep 30', env=(), owned=str(tmp_path / 'out'), recursive=True)
    with pytest.raises(subprocess.TimeoutExpired):          # the root deadline passed long before the script's own end
        remote.run_script(name='handback', body=body, timeout=6)
    assert (tmp_path / 'chowned').read_text().split()[0] == '-R'


@pytest.mark.parametrize("call,margin,grace", [(60, 18, 4.5), (120, 25, 6.25), (180, 25, 6.25), (1800, 25, 6.25)])
def test_the_command_keeps_the_whole_call_timeout_and_only_the_report_comes_later(call, margin, grace):
    assert adapters._timeout_limits(call) == (margin, grace, call)         # (margin, grace, root limit)
    script, watchdog = adapters._script("true\n", call)
    assert watchdog == f"timeout -k {grace:g} {call + 2 * grace:g}"          # the host's limit on the whole script
    assert f"time.time()+{call:g})" in script                                # the root command's deadline: the full call timeout
    assert adapters._local_wait(call) == call + margin                      # the local wait behind them


def test_an_untimed_call_has_no_limit_anywhere():
    script, watchdog = adapters._script("true\n", None)
    assert watchdog == "timeout -k 1 0" and "MANUAL_LANE_ROOT_DEADLINE=$(" not in script
    assert adapters._local_wait(None) is None


def _tree_body(tmp_path):
    import sys

    worker = tmp_path / "interrupt-worker.py"
    worker.write_text("""import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, '-c',
    'import os,signal,subprocess,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
    'g = subprocess.Popen([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"]); '
    'print(os.getpid(), g.pid, flush=True); time.sleep(30)'], stdout=subprocess.PIPE, text=True)
c, g = child.stdout.readline().split()
with open(sys.argv[1], 'w') as f: f.write(f'{os.getpid()} {c} {g}')
time.sleep(30)
""")
    pids = tmp_path / "interrupt-pids"
    return f"{sys.executable} {worker} {pids} >/dev/null 2>&1 &\nwait\n", pids


def _alive(pid):
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _interrupt_after(seconds, exc):
    import signal

    def fire(_signum, _frame):
        raise exc

    signal.signal(signal.SIGALRM, fire)
    signal.setitimer(signal.ITIMER_REAL, seconds)


@pytest.mark.parametrize("via_root", [False, True])
@pytest.mark.parametrize("exc", [KeyboardInterrupt(), SystemExit(3)])
def test_an_interrupted_controller_leaves_no_process_of_the_script_tree(tmp_path, monkeypatch, via_root, exc):
    import os
    import signal
    import time

    if via_root:
        shim = tmp_path / "bin"
        shim.mkdir()
        # like the real sudo, which stays in the controller's group and relays TERM to the command it started
        (shim / "sudo").write_text('#!/bin/sh\n[ "$1" = -n ] && shift\n"$@" &\npid=$!\ntrap \'kill -TERM $pid\' TERM INT\n'
                                   'while kill -0 $pid 2>/dev/null; do wait $pid; done\nwait $pid\n')
        (shim / "sudo").chmod(0o755)
        monkeypatch.setenv("PATH", str(shim) + os.pathsep + os.environ["PATH"])
    command, pids = _tree_body(tmp_path)
    body = adapters.root_script(command.replace("\n", " "), env=()) if via_root else command
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    try:
        started = time.monotonic()
        _interrupt_after(1.5, exc)
        with pytest.raises(type(exc)):                      # the original exception propagates
            remote.run_script(name="interrupted", body=body, timeout=10)
        assert time.monotonic() - started < 6               # ... after the group was stopped, not after the script's own limit (10 s)
        assert pids.exists()
        assert not any(_alive(int(pid)) for pid in pids.read_text().split())
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        if pids.exists():
            for pid in map(int, pids.read_text().split()):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
