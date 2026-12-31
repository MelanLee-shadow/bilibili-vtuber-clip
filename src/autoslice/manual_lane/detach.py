"""Start a background program that must outlive the process starting it, even when that process is a systemd service's last one.

`start_new_session` gives a child a session of its own, not a control group of its own.  A lane round runs as a `Type=oneshot` service
(config/lane-auto/oci3-lane-auto.service, `KillMode=control-group`): when the round's main process exits, systemd kills every process
left in the service's control group, a detached child included.  So inside a service the child is started as a transient unit of its
own, by `systemd-run`, with a name that carries its job id, a run-time limit and `--collect` (the unit is removed when it ends); the
round's ordinary children (ffmpeg, the transcriber) stay in the round's group and are still collected when the round is stopped or times
out.  Anywhere else - a shell, a container, a machine without systemd (a Mac) - the child just gets a session of its own.

systemd-run needs root: the service runs as an ordinary user, so it goes through `sudo -n`, as the other root commands of the lane do, and
the unit runs as the same user, in the same directory, with the settings the lane's tools read and nothing else of the environment
(KEPT_ENV below): the four variables that select the channel profile, AUTOSLICE_BASE, the `MANUAL_LANE_*` overrides (paths, ids,
switches; not the search address) and PATH, HOME and the locale.  No credential is among them: nothing is put on a command line that a
credential could be in.  A failure to start the unit is an error, never a quiet fall back to the child that would be killed at once.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from src.autoslice.profile.channel_profile import PROFILE_BINDING_ENV, PROFILE_ENV, PROFILE_MANIFEST_ENV, PROFILE_SNAPSHOT_ENV

CGROUP_FILE = Path("/proc/self/cgroup")
# What the host tool (`replay_rescue run`, with the modules it imports) reads, and nothing it does not: the channel selection
# (resolve_channel_profile_manifest and the task binding, read by layout.room_id) must be the parent's or the unit would work for the
# default channel; AUTOSLICE_BASE is set by every host-tool command line of the lane; the MANUAL_LANE_* names are layout's override
# namespace (layout.py), lane_rules, the models file and the rescue's own switches.  Not kept: AUTOSLICE_RUNTIME_VERSION_ROOT (only a
# check that the running code is the pinned version, and the unit runs the same code); every other variable.
KEPT_ENV = frozenset({"PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "AUTOSLICE_BASE",
                      PROFILE_ENV, PROFILE_MANIFEST_ENV, PROFILE_BINDING_ENV, PROFILE_SNAPSHOT_ENV})
KEPT_ENV_PREFIX = "MANUAL_LANE_"
NOT_KEPT_ENV = frozenset({"MANUAL_LANE_SEARCH_MCP_URL"})        # an address that may carry a key; only the search steps read it


_SUDO_BENIGN_WARNING_MARKERS = (
    "unable to resolve host",
)
_SUDO_NON_DENIAL_ERROR_MARKERS = (
    "command not found",
    "no such file or directory",
)
_SUDO_DENIED_MARKERS = (
    "password is required",
    "a password is required",
    "password required",
    "password:",
    "not allowed to execute",
    "not in the sudoers",
    "a terminal is required",
    "no tty present",
)
_SYSTEMD_RUN_ERROR_MARKERS = (
    "failed to start transient",
    "failed to connect to bus",
    "already exists",
    "systemd-run:",
)


def _is_sudo_denied(stderr: str) -> bool:
    """Return True only when stderr indicates sudo -n auth/policy refusal rather than a systemd-run error."""
    meaningful = [
        ln.strip().lower()
        for ln in (stderr or "").splitlines()
        if ln.strip() and not any(warn in ln.lower() for warn in _SUDO_BENIGN_WARNING_MARKERS)
    ]
    if not meaningful:
        return False
    if any(marker in ln for ln in meaningful for marker in _SYSTEMD_RUN_ERROR_MARKERS):
        return False
    if any(marker in ln for ln in meaningful for marker in _SUDO_DENIED_MARKERS):
        return True
    # Localized sudo -n auth refusals (e.g. "sudo: 需要密码") emit only `sudo:` lines
    # with no non-sudo command output and no executable-missing error.
    return all(
        ln.startswith("sudo:")
        and not any(err in ln for err in _SUDO_NON_DENIAL_ERROR_MARKERS)
        for ln in meaningful
    )


def enclosing_service(cgroup_text: str) -> str | None:
    """The service unit whose control group holds the process (`/proc/self/cgroup`'s text), or None: in a login session or a tmux scope
    (the innermost unit is a `.scope`), in a container, or with no systemd.  The innermost unit counts: a scope started inside a user's
    manager is not that manager's service."""
    for line in cgroup_text.splitlines():
        _, controllers, path = line.split(":", 2)
        if controllers not in ("", "name=systemd"):
            continue
        units = [part for part in path.split("/") if part.endswith((".service", ".scope"))]
        return units[-1] if units and units[-1].endswith(".service") else None
    return None


def _kept_environment(environ: Mapping[str, str]) -> list[str]:
    return [f"--setenv={k}={v}" for k, v in sorted(environ.items()) if k not in NOT_KEPT_ENV and (k in KEPT_ENV or k.startswith(KEPT_ENV_PREFIX))]


def start(argv: Sequence[str], *, unit: str, log: Path, max_seconds: float, cwd: Path | str | None = None,
          environ: Mapping[str, str] | None = None, cgroup_file: Path | None = None) -> dict[str, int | str]:
    """Start `argv` detached, its output appended to `log`, and return how: {"pid": n} (a session of its own) or {"unit": name} (a transient
    systemd unit of that name, ended by systemd after `max_seconds`).  `log` is created (emptied) here, by the caller's user, so the file a
    unit's output is appended to is the caller's.  Raises OSError when the transient unit cannot be started."""
    env = dict(os.environ if environ is None else environ)
    workdir = str(cwd if cwd is not None else os.getcwd())
    with open(log, "wb") as out:
        try:
            service = enclosing_service((cgroup_file or CGROUP_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:                    # no /proc/self/cgroup: not Linux
            service = None
        if service is None:
            process = subprocess.Popen(list(argv), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=workdir, env=env,
                                       start_new_session=True)
            return {"pid": process.pid}
    def _fallback_session(reason: str) -> dict[str, int | str]:
        with open(log, "ab") as out:
            out.write(f"[detach] {reason}; falling back to start_new_session=True\n".encode("utf-8"))
            process = subprocess.Popen(list(argv), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       cwd=workdir, env=env, start_new_session=True)
            return {"pid": process.pid}

    if shutil.which("systemd-run") is None:
        return _fallback_session("systemd-run unavailable")

    command = ["systemd-run", f"--unit={unit}", "--collect", "--quiet", f"--description=detached from {service}",
               f"--uid={os.geteuid()}", f"--gid={os.getegid()}", f"--working-directory={workdir}",
               "--property=Type=exec", f"--property=RuntimeMaxSec={int(max_seconds)}",
               f"--property=StandardOutput=append:{log}", f"--property=StandardError=append:{log}",
               *_kept_environment(env), "--", *argv]
    user_bus = Path(f"/run/user/{os.geteuid()}/bus")

    def _try_user_unit() -> dict[str, int | str] | None:
        if not (env.get("DBUS_SESSION_BUS_ADDRESS") or user_bus.exists()):
            return None
        user_cmd = ["systemd-run", "--user", f"--unit={unit}", "--collect", "--quiet",
                    f"--description=detached from {service}", f"--working-directory={workdir}",
                    "--property=Type=exec", f"--property=RuntimeMaxSec={int(max_seconds)}",
                    f"--property=StandardOutput=append:{log}", f"--property=StandardError=append:{log}",
                    *_kept_environment(env), "--", *argv]
        res = subprocess.run(user_cmd, capture_output=True, text=True, check=False, timeout=120)
        return {"unit": unit} if res.returncode == 0 else None

    if os.geteuid() != 0:
        if shutil.which("sudo") is None:
            return _try_user_unit() or _fallback_session("non-root service without sudo")
        command = ["sudo", "-n", *command]
    started = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    if started.returncode != 0:
        sudo_denied = os.geteuid() != 0 and _is_sudo_denied(started.stderr or "")
        if sudo_denied:
            return _try_user_unit() or _fallback_session("non-root service without passwordless sudo")
        raise OSError(f"systemd-run could not start the unit {unit} (rc={started.returncode}): {started.stderr.strip()[-300:]}")
    return {"unit": unit}
