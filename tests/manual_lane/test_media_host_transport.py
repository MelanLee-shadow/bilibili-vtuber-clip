"""Ordinary media-host execution and CPA response transport, with no network calls."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice.manual_lane import adapters, cli, host_watchdog
from src.autoslice.manual_lane.adapters import RemoteResult, SshCpaJudge
from src.autoslice.manual_lane.state import ClipState

# What a host `timeout` of another implementation may look like: it moves into a group of its own like every `timeout`, runs the
# command, and limits nothing and kills nothing.  Every test here has it first on PATH: the watchdog must not depend on it.
FAKE_TIMEOUT = """#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
while args and args[0].startswith("-"):
    args = args[2:] if args[0] == "-k" else args[1:]
try:
    os.setpgid(0, 0)
except OSError:
    pass
os.execvp(args[1], args[1:])
"""
RELAYING_SUDO = ('#!/bin/sh\n[ "$1" = -n ] && shift\n"$@" &\npid=$!\ntrap \'kill -TERM $pid\' TERM INT\n'
                 'while :; do wait $pid; rc=$?; kill -0 $pid 2>/dev/null || break; done\nexit $rc\n')    # like the real sudo: relays TERM


@pytest.fixture(autouse=True)
def fake_host_timeout(tmp_path_factory, monkeypatch):
    shim = tmp_path_factory.mktemp("fake-timeout")
    (shim / "timeout").write_text(FAKE_TIMEOUT)
    (shim / "timeout").chmod(0o755)
    monkeypatch.setenv("PATH", str(shim) + os.pathsep + os.environ["PATH"])


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")      # a zombie has ended; only its parent has yet to look


def _survivors(pids, seconds=3.0):
    """Those of `pids` still alive after up to `seconds`: on a slow machine a process disappears a little after the KILL."""
    deadline = time.monotonic() + seconds
    alive = [pid for pid in pids if _alive(pid)]
    while alive and time.monotonic() < deadline:
        time.sleep(0.05)
        alive = [pid for pid in alive if _alive(pid)]
    return alive


def _ids(path):
    return [int(value) for value in path.read_text().split()]


def _kill_all(path):
    if path.exists():
        for pid in _ids(path):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_cli_run_selects_local_only_when_explicit(tmp_path, monkeypatch):
    task = tmp_path / "task"
    ClipState.create(task / "state/c.json", clip={"cid": "c", "remote_dir": str(task / "media")}, session={})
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


def test_ssh_scripts_run_under_the_host_watchdog_and_pass_root_deadline(tmp_path, monkeypatch):
    calls = []

    def fake_ssh(host, command, *, timeout, input_bytes=None):
        calls.append((command, timeout, input_bytes))
        return RemoteResult(0, "", "")

    monkeypatch.setattr(adapters, "_ssh", fake_ssh)
    remote = adapters.SshRemote(host="offline", scripts_dir="/tmp/offline")
    assert remote.run_script(name="fake", body="sleep 99\n", timeout=30).rc == 0
    # the host command is the watchdog program and its arguments, then the script: script limit 30 + 2 graces, local wait 30 + margin
    assert shlex.split(calls[1][0]) == [adapters.REMOTE_SYSTEM_PY, "-I", "-c", adapters.WATCHDOG_SOURCE, "34.5", "2.25",
                                        "${LC_CTYPE+=$LC_CTYPE}", "bash", "/tmp/offline/fake.sh"] and calls[1][1] == 39
    assert b"MANUAL_LANE_ROOT_DEADLINE" in calls[0][2] and b"\nMANUAL_LANE_WATCHDOG=" in calls[0][2]
    assert b"export MANUAL_LANE_WATCHDOG" not in calls[0][2]            # a shell variable of the script, not in any child environment
    root = adapters.root_script("sleep 99", env=())
    assert '\nsudo -n /usr/bin/python3 -I -c "${MANUAL_LANE_WATCHDOG:?' in root and "MANUAL_LANE_ROOT_DEADLINE" in root
    assert "timeout" not in root.replace("MANUAL_LANE_ROOT_DEADLINE", "")


def test_a_root_command_outside_an_adapters_script_stops_loudly_instead_of_running_nothing(tmp_path):
    script = tmp_path / "bare.sh"
    script.write_text(adapters.root_script("echo ran", env=()))
    done = subprocess.run(["bash", str(script)], capture_output=True, text=True, check=False)
    assert done.returncode != 0 and "ran" not in done.stdout and "MANUAL_LANE_WATCHDOG" in done.stderr


def test_the_watchdog_program_travels_as_text_that_needs_no_quoting_change():
    assert adapters.WATCHDOG_SOURCE == Path(host_watchdog.__file__).read_text(encoding="utf-8")
    assert adapters.WATCHDOG_SOURCE.isascii() and "'" not in adapters.WATCHDOG_SOURCE


def test_ssh_script_ended_by_the_host_watchdog_is_a_timeout_not_a_result(monkeypatch):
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


def _tree_body(tmp_path, name="tree"):
    """A script that starts a worker, which starts a child, which starts a grandchild: all three ignore TERM.  The script
    writes their pids to a file and waits."""
    worker = tmp_path / f"{name}-worker.py"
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
    pids = tmp_path / f"{name}-pids"
    return f"{sys.executable} {worker} {pids} >/dev/null 2>&1 &\nwait\n", pids


def _wait_for_file(path, seconds=120.0):
    """Waits for the tree to say it is up.  The give-up time only ends a tree that never starts: no behaviour under test is
    timed by it, so a busy machine that starts processes slowly just waits longer."""
    deadline = time.monotonic() + seconds
    while not path.exists() or not path.read_text().count(" ") == 2:
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.05)


def _relaying_sudo(tmp_path, monkeypatch):
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "sudo").write_text(RELAYING_SUDO)
    (shim / "sudo").chmod(0o755)
    monkeypatch.setenv("PATH", str(shim) + os.pathsep + os.environ["PATH"])


def _limit_for(tmp_path):
    """The caller's limit for a test whose limit must find the whole tree already up.  How long the tree takes to start is
    the machine's, not the test's: start the same tree once without any limit, see how long it took to say it is up, and
    give the real run eight times that (never less than the 2 s a quiet machine needs).  The limit under test still ends
    the tree; only the wall time the tree needs before it can be ended is no longer assumed."""
    command, pids = _tree_body(tmp_path, "calibration")
    started = time.monotonic()
    proc = subprocess.Popen(["bash", "-c", command], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _wait_for_file(pids)
        up = time.monotonic() - started
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        _kill_all(pids)
    return max(2, math.ceil(8 * up))


def test_local_timeout_kills_term_ignoring_child_and_grandchild(tmp_path):
    limit = _limit_for(tmp_path)
    command, pids = _tree_body(tmp_path)
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    try:
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            remote.run_script(name="tree", body=f'trap "exit 0" TERM\n{command}', timeout=limit)
        assert caught.value.timeout == limit and caught.value.cmd == "tree"      # the caller's own limit, not the local wait
        assert pids.exists() and not _survivors(_ids(pids))
    finally:
        _kill_all(pids)


def test_the_local_wait_behind_the_host_watchdog_also_ends_the_tree_and_reports_the_callers_limit(tmp_path, monkeypatch):
    limit = _limit_for(tmp_path)
    command, pids = _tree_body(tmp_path)
    monkeypatch.setattr(adapters, "_local_wait", lambda timeout: limit)      # as if the host watchdog had not ended the script
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    try:
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            remote.run_script(name="tree", body=command, timeout=10 * limit)
        assert caught.value.timeout == 10 * limit
        assert pids.exists() and not _survivors(_ids(pids))
    finally:
        _kill_all(pids)


def test_root_watchdog_uses_remaining_caller_budget_and_kills_ignored_children(tmp_path, monkeypatch):
    limit = _limit_for(tmp_path)
    _relaying_sudo(tmp_path, monkeypatch)
    command, pids = _tree_body(tmp_path, "root")
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    try:
        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            remote.run_script(name="root-tree", body=adapters.root_script(command.replace("\n", " "), env=()), timeout=limit)
        assert time.monotonic() - started < limit + 8
        assert pids.exists() and not _survivors(_ids(pids))
    finally:
        _kill_all(pids)


def test_the_script_header_has_no_trap_and_the_watchdog_carries_the_grace():
    script, watchdog = adapters._script("true\n", 1800)
    _, grace, _ = adapters._timeout_limits(1800)
    own = script.replace(shlex.quote(adapters.WATCHDOG_SOURCE), "")          # the header without the watchdog program itself
    assert "trap" not in own and "sleep" not in own
    assert f"export MANUAL_LANE_ROOT_GRACE={grace:g}\n" in script and watchdog[-2:] == [f"{1800 + 2 * grace:g}", f"{grace:g}"]
    untimed, _ = adapters._script("true\n", None)
    assert "trap" not in untimed.replace(shlex.quote(adapters.WATCHDOG_SOURCE), "")
    root = adapters.root_script("true", env=())
    assert "trap" not in root and "sleep" not in root


def test_root_output_is_handed_back_even_when_the_root_timeout_killed_the_command(tmp_path, monkeypatch):
    shim = tmp_path / 'bin'
    shim.mkdir()
    (shim / 'sudo').write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
    (shim / 'chown').write_text(f'#!/bin/sh\nsleep 0.2\necho "$@" >> {tmp_path}/chowned\n')
    for name in ('sudo', 'chown'):
        (shim / name).chmod(0o755)
    monkeypatch.setenv('PATH', str(shim) + os.pathsep + os.environ['PATH'])
    # The hand-back runs after the root deadline, in what is left of the script's own limit: root limit + 2 graces.  With the
    # graces of a 6 s call (0.45 s) that is 0.9 s for a root command to end, a shell to read its code and two more processes to
    # start, and a loaded machine overran it (the script was ended before the chown ran).  The test is about the hand-back not
    # being under the root deadline, so it takes graces that leave seconds.
    monkeypatch.setattr(adapters, '_timeout_limits', lambda timeout: (8.0, 2.0, float(timeout)))
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / 'scripts'))
    monkeypatch.setattr(remote, 'uses_sudo', lambda: True)
    body = adapters.root_script('sleep 30', env=(), owned=str(tmp_path / 'out'), recursive=True)
    with pytest.raises(subprocess.TimeoutExpired):          # the root deadline passed long before the script's own end
        remote.run_script(name='handback', body=body, timeout=3)
    assert (tmp_path / 'chowned').read_text().split()[0] == '-R'


@pytest.mark.parametrize("call,margin,grace", [(60, 18, 4.5), (120, 25, 6.25), (180, 25, 6.25), (1800, 25, 6.25)])
def test_the_command_keeps_the_whole_call_timeout_and_only_the_report_comes_later(call, margin, grace):
    assert adapters._timeout_limits(call) == (margin, grace, call)         # (margin, grace, root limit)
    script, watchdog = adapters._script("true\n", call)
    assert watchdog[-2:] == [f"{call + 2 * grace:g}", f"{grace:g}"]          # the host's limit on the whole script, and its grace
    assert f"time.time()+{call:g})" in script                                # the root command's deadline: the full call timeout
    assert adapters._local_wait(call) == call + margin                      # the local wait behind them


def test_an_untimed_call_has_no_limit_anywhere():
    script, watchdog = adapters._script("true\n", None)
    assert watchdog[-2:] == ["0", "1"] and "MANUAL_LANE_ROOT_DEADLINE=$(" not in script       # limit 0: none
    assert adapters._local_wait(None) is None


def _interrupt_once_up(pids, exc, every=0.0, times=1):
    """Raise `exc` in the main thread as soon as the tree has said it is up (its pids file is complete), then every `every`
    seconds, `times` times in all.  The Ctrl-C comes at that event, not at a wall-clock time a slow machine may not have
    reached the tree by.  Returns the list that gets the time of the first one."""
    fired = []

    def fire(_signum, _frame):
        fired.append(time.monotonic())
        if len(fired) >= times:
            signal.setitimer(signal.ITIMER_REAL, 0)
        raise exc

    signal.signal(signal.SIGALRM, fire)          # the handler is the main thread's; only the arming waits for the tree

    def arm():
        _wait_for_file(pids)
        signal.setitimer(signal.ITIMER_REAL, 0.01, every)

    threading.Thread(target=arm, daemon=True).start()
    return fired


@pytest.mark.parametrize("via_root", [False, True])
@pytest.mark.parametrize("exc", [KeyboardInterrupt(), SystemExit(3)])
def test_an_interrupted_controller_leaves_no_process_of_the_script_tree(tmp_path, monkeypatch, via_root, exc):
    if via_root:
        _relaying_sudo(tmp_path, monkeypatch)
    command, pids = _tree_body(tmp_path, "interrupt")
    body = adapters.root_script(command.replace("\n", " "), env=()) if via_root else command
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    timeout = 5 * _limit_for(tmp_path)                      # 10 s on a quiet machine: far beyond the tree's start, and the stop's grace scales with it
    _, grace, _ = adapters._timeout_limits(timeout)
    try:
        fired = _interrupt_once_up(pids, exc)
        with pytest.raises(type(exc)):                      # the original exception propagates
            remote.run_script(name="interrupted", body=body, timeout=timeout)
        # ... after the tree was stopped (the grace it ignores TERM for, the controller's margin, and 2.75 s of slack), not after the script's own limit
        assert time.monotonic() - fired[0] < grace + adapters.STOP_WAIT_MARGIN_S + 2.75
        assert pids.exists()
        assert not _survivors(_ids(pids))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        _kill_all(pids)


def test_a_second_interrupt_during_the_stop_only_shortens_it_and_the_tree_still_ends(tmp_path):
    command, pids = _tree_body(tmp_path, "twice")
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    timeout = 5 * _limit_for(tmp_path)
    try:
        _interrupt_once_up(pids, KeyboardInterrupt(), every=0.1, times=5)     # Ctrl-C, and then Ctrl-C again, four times
        try:
            with pytest.raises(KeyboardInterrupt):
                remote.run_script(name="twice", body=command, timeout=timeout)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)         # no further Ctrl-C reaches the test itself
        assert not _survivors(_ids(pids))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        _kill_all(pids)


def test_a_second_interrupt_arriving_while_the_term_is_sent_does_not_skip_it(monkeypatch):
    calls = []
    real = adapters._signal_group

    def spy(pgid, sig):
        if not calls:
            os.kill(os.getpid(), signal.SIGINT)            # the second Ctrl-C lands right while the TERM is being sent
        calls.append(sig)
        real(pgid, sig)

    monkeypatch.setattr(adapters, "_signal_group", spy)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        try:
            adapters._stop_group(proc, 10)
        except KeyboardInterrupt:
            pytest.fail(f"the second interrupt left the stop half done (signals sent: {calls})")
        assert calls[0] == signal.SIGTERM and calls[-1] == signal.SIGKILL      # TERM first, KILL only last
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_a_second_interrupt_during_the_wait_asks_the_watchdog_to_kill_at_once_not_the_group_first(monkeypatch, tmp_path):
    calls = []
    real = adapters._signal_group
    monkeypatch.setattr(adapters, "_signal_group", lambda pgid, sig: (calls.append(sig), real(pgid, sig)))
    ready = tmp_path / "handlers-installed"
    proc = subprocess.Popen([sys.executable, "-c", "import pathlib,signal,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                             "signal.signal(signal.SIGQUIT, lambda *a: __import__('os')._exit(0)); "
                             "pathlib.Path(sys.argv[1]).touch(); time.sleep(30)", str(ready)],
                            start_new_session=True)
    waits = []

    def wait(timeout=None, _real=proc.wait):
        waits.append(timeout)
        if len(waits) == 1:
            raise KeyboardInterrupt                         # the second Ctrl-C, while the first wait runs
        return _real(timeout=timeout)

    monkeypatch.setattr(proc, "wait", wait)
    give_up = time.monotonic() + 30                         # until the stand-in has installed its handlers
    while not ready.exists():
        assert time.monotonic() < give_up, "the stand-in never installed its handlers"
        time.sleep(0.01)
    try:
        try:
            adapters._stop_group(proc, 10)
        except KeyboardInterrupt:
            pytest.fail(f"the second interrupt left the stop half done (signals sent: {calls})")
        assert calls == [signal.SIGTERM, signal.SIGQUIT, signal.SIGKILL] and proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


class _Sent(Exception):
    pass


def _host_command(tmp_path, monkeypatch, body, timeout):
    """The command line the SSH executor sends to the host for `body`, after the script itself was uploaded."""
    sent = []

    def fake_ssh(host, command, *, timeout, input_bytes=None):
        if input_bytes is not None:
            subprocess.run(["bash", "-c", command], input=input_bytes, check=True)      # the upload, done for real
            return RemoteResult(0, "", "")
        sent.append(command)
        raise _Sent

    monkeypatch.setattr(adapters, "_ssh", fake_ssh)
    with pytest.raises(_Sent):
        adapters.SshRemote(host="offline", scripts_dir=str(tmp_path / "scripts")).run_script(name="host", body=body, timeout=timeout)
    return sent[0]


@pytest.mark.parametrize("via_root", [False, True], ids=["user", "root"])
@pytest.mark.parametrize("how", ["limit", "term"])
def test_the_host_ends_the_whole_tree_by_itself_with_a_host_timeout_that_limits_nothing(tmp_path, monkeypatch, how, via_root):
    """The host side alone, as an ssh session leaves it (nothing of the controller helps): the limit is reached, or the
    watchdog gets TERM (a stop of its service, a closed connection).  The fake `timeout` first on PATH does nothing."""
    if via_root:
        _relaying_sudo(tmp_path, monkeypatch)
    command, pids = _tree_body(tmp_path, "host")
    body = adapters.root_script(command.replace("\n", " "), env=()) if via_root else command
    limit = _limit_for(tmp_path) if how == "limit" else 60       # "term" ends it long before any limit
    host = subprocess.Popen(["bash", "-c", _host_command(tmp_path, monkeypatch, body, limit)], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if how == "term":
            _wait_for_file(pids)
            host.terminate()
        rc = host.wait(timeout=limit + 17 if how == "limit" else 20)      # without a working watchdog the tree runs 30 s
        assert rc == 143 if how == "term" else rc in (124, 137), rc       # 128 + TERM; the limit (124, or 137 after a KILL)
        assert pids.exists() and not _survivors(_ids(pids))
    finally:
        if host.poll() is None:
            host.kill()
            host.wait()
        _kill_all(pids)


def _watch(limit, grace, *command, ctype="", **kwargs):
    return subprocess.Popen([sys.executable, "-I", host_watchdog.__file__, str(limit), str(grace), ctype, *map(str, command)], **kwargs)


def test_the_watchdog_returns_the_codes_that_tell_how_it_ended():
    assert _watch(0, 1, "sh", "-c", "exit 7").wait(10) == 7
    assert _watch(0, 1, "sh", "-c", "kill -9 $$").wait(10) == 137          # the command's own death by a signal: 128 + signal
    assert _watch(0, 1, "/no/such/program").wait(10) == 127
    started = time.monotonic()
    assert _watch(1, 5, "sleep", 30).wait(10) == 124                        # the limit, and TERM was enough
    assert time.monotonic() - started < 4
    assert _watch(1, 0.5, "sh", "-c", 'trap "" TERM; sleep 30').wait(10) == 137      # the limit, and KILL was needed


def test_a_command_that_ends_by_itself_leaves_the_rest_of_its_group_alone(tmp_path):
    marker = tmp_path / "background"
    assert _watch(0, 1, "sh", "-c", f"sleep 30 >/dev/null 2>&1 & echo $! > {marker}").wait(10) == 0
    pid = int(marker.read_text())
    try:
        assert _alive(pid)
    finally:
        os.kill(pid, signal.SIGKILL)


def test_quit_makes_the_watchdog_kill_at_once_after_the_term_instead_of_after_the_grace(tmp_path):
    command, pids = _tree_body(tmp_path, "quit")
    script = tmp_path / "quit.sh"
    script.write_text(command)
    dog = _watch(0, 60, "bash", script, start_new_session=True)
    try:
        _wait_for_file(pids)
        started = time.monotonic()
        dog.send_signal(signal.SIGTERM)
        time.sleep(0.3)
        assert dog.poll() is None                           # the tree ignores TERM: the watchdog waits out its 60 s grace
        dog.send_signal(signal.SIGQUIT)
        assert dog.wait(10) == 128 + signal.SIGTERM and time.monotonic() - started < 8
        assert not _survivors(_ids(pids))
    finally:
        if dog.poll() is None:
            dog.kill()
            dog.wait()
        _kill_all(pids)


# ----- the command's environment is the caller's ----------------------------------------------------------------------
CTYPE_STATES = [pytest.param(None, id="unset"), pytest.param("C", id="C"), pytest.param("", id="empty"),
                pytest.param("en_US.UTF-8", id="en_US")]
PRINT_CTYPE = 'printf %s "${LC_CTYPE-UNSET}" > '


def _caller_environment(monkeypatch, ctype):
    for name in ("LC_ALL", "LANG", "LC_CTYPE"):
        monkeypatch.delenv(name, raising=False)
    if ctype is not None:
        monkeypatch.setenv("LC_CTYPE", ctype)


@pytest.mark.parametrize("ctype", CTYPE_STATES)
@pytest.mark.parametrize("via_root", [False, True], ids=["user", "root"])
def test_the_command_sees_the_callers_lc_ctype_not_the_one_python_writes_at_start_up(tmp_path, monkeypatch, ctype, via_root):
    _relaying_sudo(tmp_path, monkeypatch)
    _caller_environment(monkeypatch, ctype)
    out = tmp_path / "ctype"
    body = adapters.root_script(PRINT_CTYPE + str(out), env=()) if via_root else PRINT_CTYPE + f"{out}\n"
    assert adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts")).run_script(name="ctype", body=body, timeout=10).rc == 0
    assert out.read_text() == ("UNSET" if ctype is None else ctype)


@pytest.mark.parametrize("ctype", CTYPE_STATES)
@pytest.mark.parametrize("via_root", [False, True], ids=["user", "root"])
def test_the_ssh_command_hands_the_hosts_lc_ctype_to_the_command(tmp_path, monkeypatch, ctype, via_root):
    _relaying_sudo(tmp_path, monkeypatch)
    out = tmp_path / "ctype"
    body = adapters.root_script(PRINT_CTYPE + str(out), env=()) if via_root else PRINT_CTYPE + f"{out}\n"
    command = _host_command(tmp_path, monkeypatch, body, 10)
    _caller_environment(monkeypatch, ctype)                       # what the host's login shell has
    assert subprocess.run(["bash", "-c", command], check=False).returncode == 0
    assert out.read_text() == ("UNSET" if ctype is None else ctype)


def test_the_watchdog_restores_only_lc_ctype_and_refuses_a_state_it_does_not_know():
    assert host_watchdog.command_environment("=C")["LC_CTYPE"] == "C"
    assert "LC_CTYPE" not in host_watchdog.command_environment("")
    with pytest.raises(ValueError):
        host_watchdog.command_environment("C")


def test_no_child_of_a_script_sees_the_watchdog_program_in_its_environment(tmp_path, monkeypatch):
    _relaying_sudo(tmp_path, monkeypatch)
    user, root = tmp_path / "user-sees", tmp_path / "root-sees"
    check = 'if printenv MANUAL_LANE_WATCHDOG >/dev/null; then echo seen; else echo not; fi > '
    body = check + f"{user}\n" + adapters.root_script(check + str(root), env=())
    assert adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts")).run_script(name="env", body=body, timeout=10).rc == 0
    assert (user.read_text(), root.read_text()) == ("not\n", "not\n")        # and the root part above did run


# ----- a command that ended by itself is its own result ---------------------------------------------------------------
class _FakeProc:
    pid = 2 ** 22 + 7                       # no such process: nothing is signalled

    def __init__(self, returncodes):
        self._returncodes = list(returncodes)

    def poll(self):
        return self._returncodes.pop(0) if len(self._returncodes) > 1 else self._returncodes[0]

    def wait(self, timeout=None):
        return self._returncodes[-1]


def test_a_command_that_ended_in_the_last_poll_before_the_limit_returns_its_own_code(monkeypatch):
    sent = []
    monkeypatch.setattr(host_watchdog, "_send", lambda pgid, sig: sent.append(sig))
    monkeypatch.setattr(host_watchdog, "_group_exists", lambda pgid: False)
    ticks = iter([0.0] + [5.0] * 20)        # the clock: the start, then already past the limit of 1 s at the first look
    code = host_watchdog.supervise(_FakeProc([0]), 1, 1, [], [], clock=lambda: next(ticks), sleep=lambda s: None)
    assert code == 0 and sent == []                                  # not 124, and nothing was signalled
    ticks = iter([0.0] + [5.0] * 20)
    assert host_watchdog.supervise(_FakeProc([3]), 1, 1, [], [], clock=lambda: next(ticks), sleep=lambda s: None) == 3
    ticks = iter([0.0] + [5.0] * 20)                                # the same command still running at the limit: stopped
    code = host_watchdog.supervise(_FakeProc([None, 0]), 1, 1, [], [], clock=lambda: next(ticks), sleep=lambda s: None)
    assert code == host_watchdog.LIMIT_TERM and sent == [signal.SIGTERM]


# ----- the watchdog travels with whatever follows the imports of adapters ---------------------------------------------
def _import_closure(root, module):
    """The repository files `module` reaches through `import` statements (what the public-tree exporter keeps)."""
    import ast

    seen, todo = set(), [module]
    while todo:
        name = todo.pop()
        path = root / (name.replace(".", "/") + ".py")
        if not path.is_file():
            path = root / name.replace(".", "/") / "__init__.py"
        if name in seen or not path.is_file():
            continue
        seen.add(name)
        parent = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                todo.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(parent.split(".")[: len(parent.split(".")) - node.level + 1]) + ("." + node.module if node.module else "") \
                    if node.level else node.module
                todo.append(base)
                todo.extend(f"{base}.{alias.name}" for alias in node.names)
    return seen


def test_adapters_imports_with_only_the_modules_its_imports_reach_and_the_watchdog_is_one_of_them(tmp_path):
    root = Path(adapters.__file__).resolve().parents[3]
    closure = _import_closure(root, "src.autoslice.manual_lane.adapters")
    assert "src.autoslice.manual_lane.host_watchdog" in closure
    tree = tmp_path / "tree"
    for name in closure:
        for relative in (name.replace(".", "/") + ".py", name.replace(".", "/") + "/__init__.py"):
            if (root / relative).is_file():
                target = tree / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((root / relative).read_bytes())
    for directory in {p.parent for p in tree.rglob("*.py")}:                         # every package on the way
        for parent in [directory, *directory.parents]:
            if parent == tree.parent:
                break
            (parent / "__init__.py").touch(exist_ok=True)
    for relative in ("profiles", "assets", "config"):          # data the import reads (layout, profile): the tree, files copied
        for source in (root / relative).rglob("*"):
            target = tree / source.relative_to(root)
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes() if source.stat().st_size < 200_000 else b"")      # a big file need only exist
    probe = "import src.autoslice.manual_lane.adapters as a; print(len(a.WATCHDOG_SOURCE))"
    done = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(tree)!r}); {probe}"],
                          cwd=tree, capture_output=True, text=True, check=False)
    assert done.returncode == 0 and int(done.stdout) == len(adapters.WATCHDOG_SOURCE), done.stderr[-600:]
    (tree / "src/autoslice/manual_lane/host_watchdog.py").unlink()                    # a tree without it fails at import
    gone = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(tree)!r}); {probe}"],
                          cwd=tree, capture_output=True, text=True, check=False)
    assert gone.returncode != 0 and "host_watchdog" in gone.stderr


def test_ssh_cpa_judge_preserves_model_names_with_spaces_under_root_script(tmp_path, monkeypatch):
    _relaying_sudo(tmp_path, monkeypatch)
    cpa_env = tmp_path / "cpa.env"
    cpa_env.write_text("CPA_BASE_URL=http://127.0.0.1:0/v1\nCPA_API_KEY=test\n", encoding="utf-8")
    cpa_env.chmod(0o600)
    stub = tmp_path / "stub_cpa.py"
    stub.write_text(
        "import argparse, hashlib, json, pathlib\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('prompt'); ap.add_argument('out'); ap.add_argument('--model'); ap.add_argument('--effort')\n"
        "ap.add_argument('--tries', type=int); ap.add_argument('--max-tokens', type=int, default=16000)\n"
        "ap.add_argument('--stream', action='store_true'); ap.add_argument('--journal-dir'); ap.add_argument('--logical-id'); ap.add_argument('--source'); ap.add_argument('--route-salt')\n"
        "a = ap.parse_args()\n"
        "psha = hashlib.sha256(pathlib.Path(a.prompt).read_bytes()).hexdigest()\n"
        "pathlib.Path(a.out).write_text(json.dumps({'model': a.model, 'effort': a.effort,\n"
        "  'max_output_tokens': a.max_tokens, 'stream': a.stream, 'prompt_sha256': psha,\n"
        "  'complete': True, 'text': '{\"ok\": true}', 'http_log': []}))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    monkeypatch.setattr(adapters, "CPA_TEXT_SCRIPT", stub)
    monkeypatch.setattr(adapters, "_LAYOUT", SimpleNamespace(env_file=lambda _: str(cpa_env),
                                                             work_root=str(tmp_path), remote_user=os.environ.get("USER", "root")))
    monkeypatch.setattr(adapters, "layout", lambda: SimpleNamespace(cpa_journal_dir=str(tmp_path / ".cpa-text-journal"),
                                                                    work_root=str(tmp_path)))
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    res = SshCpaJudge(remote).ask(call_id="space-model", prompt_text="hello", model="Claude Sonnet 5.5",
                                  effort="high", remote_dir=str(tmp_path / "r"), max_output_tokens=16000)
    assert res["rc"] == 0 and res["complete"] is True and res["model"] == "Claude Sonnet 5.5"
    assert res["response_text"] == '{"ok": true}'
