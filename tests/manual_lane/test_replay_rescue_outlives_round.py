"""The rescue's download outlives the lane round that starts it (12 launches by the timer-driven round, 12 times
PROCESS_VANISHED).  `oci3-lane-auto.service` is `Type=oneshot, KillMode=control-group`: `start_new_session` is a session of its own, not a
control group of its own, so systemd killed the download with the round.  Inside a service the host tool now starts `run` as a transient
unit (detach.py); elsewhere it is the process it was.  The fake `sudo` and `systemd-run` below are real executables on PATH; the one test
against a real systemd needs a Linux host with passwordless `sudo` and skips, saying why, anywhere else.  No network, no real recording.
"""

import contextlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
import replay_world as w
from test_replay_rescue_state import GAP, NOW, InProcessHost, advance, ledger_day
from test_replay_rescue_state import world as state_world  # noqa: F401 - the state tests' fixture

from src.autoslice.manual_lane import detach
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_state as rs
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.layout import REPO_ROOT
from src.autoslice.manual_lane.replay_job import FAILED
from src.autoslice.manual_lane.replay_rescue_config import Copy, HostConfig
from src.autoslice.profile.channel_profile import PROFILE_ENV, PROFILE_MANIFEST_ENV, resolve_channel_profile_manifest

SERVICE = "0::/system.slice/oci3-lane-auto.service\n"
SESSION = "0::/user.slice/user-1000.slice/session-3.scope\n"
FAKE_SYSTEMD_RUN = f"""#!{sys.executable}
import json, os, subprocess, sys
args = sys.argv[1:]
if os.environ.get("FAKE_SYSTEMD_FAIL"):
    print("Failed to start transient service unit: Access denied", file=sys.stderr)
    raise SystemExit(1)
opts, command = args[:args.index("--")], args[args.index("--") + 1:]
with open(os.environ["FAKE_SYSTEMD_LOG"], "a") as log:
    log.write(json.dumps({{"opts": opts, "command": command}}) + "\\n")
env = dict(o[len("--setenv="):].split("=", 1) for o in opts if o.startswith("--setenv="))
where = next(o.split("=", 1)[1] for o in opts if o.startswith("--working-directory="))
out = next(o.split("append:", 1)[1] for o in opts if o.startswith("--property=StandardOutput=append:"))
with open(out, "ab") as handle:
    subprocess.Popen(command, cwd=where, env=env, stdout=handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
"""
FAKE_SUDO = """#!/bin/sh
echo "sudo $*" >> "$FAKE_SYSTEMD_LOG.sudo"
[ "$1" = "-n" ] && shift
exec "$@"
"""


def _executable(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def fake_systemd(tmp_path, monkeypatch):
    """Fake `sudo` and `systemd-run` first on PATH; the lane's process claims to be in the lane service's control group.  Returns the calls
    `systemd-run` got.  The fake starts the command the way systemd would: in the asked directory, with only the asked environment."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "systemd-run", FAKE_SYSTEMD_RUN)
    _executable(bin_dir / "sudo", FAKE_SUDO)
    log = tmp_path / "systemd-run.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SYSTEMD_LOG", str(log))
    monkeypatch.delenv("FAKE_SYSTEMD_FAIL", raising=False)
    monkeypatch.chdir(REPO_ROOT)                      # where the lane service runs: `-m src.autoslice...` is found from here
    cgroup = tmp_path / "cgroup"
    cgroup.write_text(SERVICE, encoding="utf-8")
    monkeypatch.setattr(detach, "CGROUP_FILE", cgroup)
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _job_file(tmp_path, *, copies=(), job_id="outlive-1") -> Path:
    config = HostConfig(True, tuple(copies), ("fake-downloader",), "", None)
    job = w.job_for(tmp_path, (), ((0, 300),), config=config)
    job = replace(job, job_id=job_id)
    path = tmp_path / "work" / "job.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(job.document()), encoding="utf-8")
    return path


def _status(work: Path, job_id: str) -> dict:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rr.status(work, job_id)
    return json.loads(out.getvalue())


def _wait(until, *, seconds=90.0, what="the condition"):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if (found := until()):
            return found
        time.sleep(0.2)
    raise AssertionError(f"{what} did not come within {seconds:g} s")


# ===== which control group the process is in ==============================================================================================

@pytest.mark.parametrize("text, unit", [
    ("0::/system.slice/oci3-lane-auto.service\n", "oci3-lane-auto.service"),
    ("0::/system.slice/oci3-lane-auto.service/payload\n", "oci3-lane-auto.service"),
    ("12:cpu:/\n1:name=systemd:/system.slice/oci3-lane-auto.service\n0::/system.slice/oci3-lane-auto.service\n", "oci3-lane-auto.service"),
    ("0::/user.slice/user-1000.slice/user@1000.service/app.slice/some.service\n", "some.service"),
    ("0::/user.slice/user-1000.slice/session-3.scope\n", None),                                   # a login: nothing kills it with a service
    ("0::/user.slice/user-1000.slice/user@1000.service/app.slice/tmux-spawn-1.scope\n", None),    # the innermost unit is a scope
    ("0::/\n", None),                                                                              # a container
    ("", None),
])
def test_the_service_whose_control_group_holds_the_process(text, unit):
    assert detach.enclosing_service(text) == unit


# ===== inside the service: a transient unit; elsewhere: the process it was ===============================================================

def test_inside_the_lane_service_the_rescue_is_a_unit_of_its_own_and_runs_to_a_result(tmp_path, monkeypatch, fake_systemd, capsys):
    monkeypatch.setenv("MANUAL_LANE_PROBE", "kept")
    monkeypatch.setenv("SOME_CREDENTIAL", "do-not-hand-over")
    job_path = _job_file(tmp_path)
    assert rr.main(["launch", str(job_path)]) == 0
    said = json.loads(capsys.readouterr().out)
    assert said == {"unit": "vtuber-rescue-outlive-1", "job_id": "outlive-1"}
    (call,) = fake_systemd()
    opts, hours = call["opts"], w.rules_for_test().max_running_hours
    assert "--unit=vtuber-rescue-outlive-1" in opts and "--collect" in opts
    assert f"--uid={os.geteuid()}" in opts and f"--gid={os.getegid()}" in opts and f"--working-directory={os.getcwd()}" in opts
    assert f"--property=RuntimeMaxSec={int(hours * 3600)}" in opts and "--property=Type=exec" in opts
    assert f"--property=StandardOutput=append:{tmp_path / 'work' / 'run.log'}" in opts
    assert "--setenv=MANUAL_LANE_PROBE=kept" in opts and not [o for o in opts if "SOME_CREDENTIAL" in o or "do-not-hand-over" in o]
    assert call["command"] == [sys.executable, "-B", "-m", "src.autoslice.manual_lane.replay_rescue", "run", str(job_path)]
    if os.geteuid() != 0:                     # systemd-run needs root: the service's own user asks for it through sudo -n
        assert (tmp_path / "systemd-run.log.sudo").read_text(encoding="utf-8").startswith("sudo -n systemd-run ")
    # the unit does the attempt: its result is read by the same status the controller asks
    result = _wait(lambda: _status(tmp_path / "work", "outlive-1")["result"], what="the result of the unit's run")
    assert result["job_id"] == "outlive-1" and result["replay"] == "NOT_CONFIGURED"


@pytest.mark.parametrize("cgroup", [SESSION, "0::/\n", None])
def test_outside_a_service_it_stays_a_process_of_its_own_and_asks_systemd_for_nothing(tmp_path, monkeypatch, fake_systemd, capsys, cgroup):
    if cgroup is None:
        monkeypatch.setattr(detach, "CGROUP_FILE", tmp_path / "no-such-cgroup-file")           # not Linux
    else:
        detach.CGROUP_FILE.write_text(cgroup, encoding="utf-8")
    job_path = _job_file(tmp_path)
    assert rr.main(["launch", str(job_path)]) == 0
    said = json.loads(capsys.readouterr().out)
    assert isinstance(said["pid"], int) and said["job_id"] == "outlive-1"
    assert fake_systemd() == []
    result = _wait(lambda: _status(tmp_path / "work", "outlive-1")["result"], what="the result of the process")
    assert result["replay"] == "NOT_CONFIGURED"


def test_a_unit_that_cannot_be_started_fails_the_launch_loudly(tmp_path, monkeypatch, fake_systemd):
    monkeypatch.setenv("FAKE_SYSTEMD_FAIL", "1")
    with pytest.raises(OSError, match="systemd-run could not start the unit vtuber-rescue-outlive-1.*Access denied"):
        rr.launch(_job_file(tmp_path))
    assert not (tmp_path / "work" / "result-outlive-1.json").exists()


def test_the_unit_works_for_the_channel_the_round_works_for_even_when_only_a_manifest_path_selects_it(tmp_path, monkeypatch, fake_systemd):
    """A user who selects the channel by AUTOSLICE_PROFILE_MANIFEST alone (the public version's way): without it the unit resolves the
    default channel's profile.  The fake systemd-run hands the unit only what it was asked to, as systemd does."""
    manifest = tmp_path / "other-channel" / "profile.json"
    monkeypatch.delenv(PROFILE_ENV, raising=False)
    monkeypatch.setenv(PROFILE_MANIFEST_ENV, str(manifest))
    monkeypatch.setenv("MANUAL_LANE_SEARCH_MCP_URL", "https://search.example/?key=do-not-hand-over")
    show = "from pathlib import Path; from src.autoslice.profile.channel_profile import resolve_channel_profile_manifest as r; print(r(Path('.')))"
    log = tmp_path / "which-profile.log"
    assert detach.start([sys.executable, "-B", "-c", show], unit="vtuber-rescue-profile-probe", log=log, max_seconds=60) == {"unit": "vtuber-rescue-profile-probe"}
    parent = resolve_channel_profile_manifest(REPO_ROOT)
    assert parent == manifest.resolve()
    assert _wait(lambda: log.read_text(encoding="utf-8").strip(), seconds=30, what="the unit's answer") == str(parent)
    (call,) = fake_systemd()
    assert not [o for o in call["opts"] if "do-not-hand-over" in o]


# ===== why a process that ended without a result ended ===================================================================================

def test_a_process_that_gets_a_stop_signal_says_so_in_its_log_and_status_shows_the_end_of_it(tmp_path, monkeypatch, fake_systemd):
    """A copy's rsync (a fake one on PATH) keeps `run` busy; the SIGTERM a control group's end sends is answered in run.log."""
    sleeper = tmp_path / "bin" / "rsync"
    _executable(sleeper, "#!/bin/sh\nexec sleep 300\n")
    detach.CGROUP_FILE.write_text(SESSION, encoding="utf-8")          # the plain process: its pid is ours to signal
    job_path = _job_file(tmp_path, copies=[Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rr.launch(job_path)
    pid = json.loads(out.getvalue())["pid"]
    work = tmp_path / "work"
    _wait(lambda: _status(work, "outlive-1")["running"], what="the run to hold its lock")
    os.kill(pid, signal.SIGTERM)
    _wait(lambda: not _status(work, "outlive-1")["running"], what="the run to end")
    seen = _status(work, "outlive-1")
    assert seen["result"] is None and seen["log_tail"][-1] == "terminated by SIGTERM before it had a result"


def test_the_vanished_process_event_carries_the_end_of_its_log_and_an_empty_log_says_it_is_empty(tmp_path, state_world):         # noqa: F811
    class Gone(InProcessHost):
        def __init__(self, tail):
            super().__init__()
            self.tail = tail

        def run_script(self, *, name, body, timeout):
            self.calls.append(name)
            if "launch" in name:
                return RemoteResult(0, json.dumps({"unit": "u"}), "")
            return RemoteResult(0, json.dumps({"running": False, "result": None, **({"log_tail": self.tail} if self.tail else {})}), "")
    for tail, said in (([ "Traceback (most recent call last):", "OSError: boom"], "OSError: boom"), ([], "its log is empty")):
        day = ledger_day(state_world, tmp_path / str(len(tail)))
        host = Gone(tail)
        advance(tmp_path / str(len(tail)), day, host)
        advance(tmp_path / str(len(tail)), day, host, now=NOW + rs.LAUNCH_GRACE_S + 100)
        entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
        assert entry["state"] == FAILED and entry["kind"] == "PROCESS_VANISHED" and said in entry["detail"]
        assert entry["detail"].startswith("the rescue process ended without a result")


def test_an_exhausted_gaps_detail_is_its_last_attempts_own_and_does_not_nest_round_after_round(tmp_path, monkeypatch, state_world):    # noqa: F811
    monkeypatch.setattr(rr, "list_series", w.lister([]))
    rules, host, day, clock = w.rules_for_test(max_attempts=2), InProcessHost(), ledger_day(state_world, tmp_path), NOW
    for _ in range(4):
        advance(tmp_path, day, host, now=clock, rules=rules)
        clock += 3 * 3600
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    first = entry["detail"]
    assert entry["state"] == "EXHAUSTED" and "attempts made" not in first
    for _ in range(3):                      # three more rounds on an exhausted gap
        advance(tmp_path, day, host, now=clock, rules=rules)
        clock += 3 * 3600
    again = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert again["detail"] == first and "attempts made" not in again["detail"]
    assert entry["kind"] in rs.describe(again) and first in rs.describe(again)


# ===== a real systemd =====================================================================================================================

def _real_systemd_unavailable() -> str | None:
    if not sys.platform.startswith("linux") or not Path("/run/systemd/system").is_dir():
        return "this host does not run systemd"
    if shutil.which("systemd-run") is None or shutil.which("systemctl") is None:
        return "systemd-run / systemctl are not installed"
    if os.geteuid() != 0 and subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode != 0:
        return "sudo -n does not work here: systemd-run cannot be asked for (the lane service's user needs it too)"
    return None


def _sudo(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run([*([] if os.geteuid() == 0 else ["sudo", "-n"]), *argv], capture_output=True, text=True, check=False)


@pytest.mark.skipif(_real_systemd_unavailable() is not None, reason=_real_systemd_unavailable() or "")
def test_a_rescue_started_by_a_oneshot_service_is_alive_after_the_service_ended_and_its_ordinary_child_is_not(tmp_path):
    """The shape of the lane round: a `Type=oneshot`, `KillMode=control-group` service whose process starts an ordinary child (like the
    round's ffmpeg) and the rescue (`launch`), then ends.  Afterwards the rescue's run is still alive (its unit active, its lock held, its
    fake rsync running), the ordinary child is gone.  Every name carries a random suffix; the one thing started here that outlives the
    test is stopped by its exact name."""
    tag = uuid.uuid4().hex[:8]
    job_id, inner = f"detach-{tag}", f"vtuber-rescue-detach-{tag}.service"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "rsync", f"#!/bin/sh\necho $$ > {tmp_path / 'rsync.pid'}\nexec sleep 600\n")
    job_path = _job_file(tmp_path, copies=[Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")], job_id=job_id)
    round_py = tmp_path / "round.py"
    round_py.write_text(
        "import subprocess, sys\n"
        f"child = subprocess.Popen(['sleep', '600'], start_new_session=True)\n"
        f"open({str(tmp_path / 'child.pid')!r}, 'w').write(str(child.pid))\n"
        f"subprocess.run([sys.executable, '-B', '-m', 'src.autoslice.manual_lane.replay_rescue', 'launch', {str(job_path)!r}], check=True)\n",
        encoding="utf-8")
    outer = f"vtuber-detach-test-{tag}"
    try:
        round_ = _sudo("systemd-run", f"--unit={outer}", "--wait", "--collect", "--quiet", f"--uid={os.geteuid()}", f"--gid={os.getegid()}",
                       f"--working-directory={REPO_ROOT}", "--property=Type=oneshot", "--property=KillMode=control-group",
                       f"--setenv=PATH={bin_dir}{os.pathsep}{os.environ['PATH']}", "--", sys.executable, "-B", str(round_py))
        assert round_.returncode == 0, round_.stderr
        assert _sudo("systemctl", "is-active", inner).stdout.strip() == "active", "the rescue's unit is not running after the service ended"
        _wait(lambda: _status(tmp_path / "work", job_id)["running"], what="the rescue's run to hold its lock")
        rsync_pid = int((tmp_path / "rsync.pid").read_text(encoding="utf-8"))
        assert Path(f"/proc/{rsync_pid}").exists()
        child_pid = int((tmp_path / "child.pid").read_text(encoding="utf-8"))
        assert not Path(f"/proc/{child_pid}").exists() or Path(f"/proc/{child_pid}/stat").read_text(encoding="utf-8").split()[2] == "Z", \
            "the round's ordinary child outlived the round"
    finally:
        _sudo("systemctl", "stop", inner)
        _sudo("systemctl", "stop", f"{outer}.service")
    assert _sudo("systemctl", "is-active", inner).stdout.strip() != "active"
