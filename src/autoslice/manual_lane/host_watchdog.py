"""Watchdog that ends the whole process tree of a script, whatever `timeout` program the host has.

Standard library only, ASCII only and free of single quotes: adapters sends the text of this file to the host as
`/usr/bin/python3 -I -c <text> LIMIT KILL_DELAY LC_CTYPE_STATE COMMAND...` (the same way for the user part of a script and,
behind `sudo -n`, for its root part), so nothing has to be installed on the host and no quoting layer changes its meaning.

The command gets the environment the caller had.  Python coerces the C/POSIX locale at start-up and writes LC_CTYPE into its
own environment, so the caller passes the state its LC_CTYPE had: "=" and the value when it was set, the empty string when it
was unset (a value always starts with "=": the two cannot be mistaken); this process puts that state back for the command.

The command runs in a session and process group of its own, and so does this process.  When LIMIT seconds (0: none) have
passed, or this process gets TERM, INT or HUP, the whole group of the command gets TERM; KILL_DELAY seconds later what is left
of the group gets KILL.  SIGQUIT means "KILL the group now" (after TERM, which is never skipped).  The exit code tells how it
ended: the own code of the command (128 + signal if a signal ended it) when nobody stopped it; 124 when the limit stopped it and
TERM was enough, 137 when KILL was needed; 128 + signal number when a signal stopped it.  When the command ends by itself the
rest of its group is left alone.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable

LIMIT_TERM = 124
LIMIT_KILL = 137
POLL_S = 0.05
REAP_S = 3.0        # after KILL: how long to wait for the group to disappear


def command_environment(lc_ctype_state: str) -> dict[str, str]:
    """This process environment with LC_CTYPE as the caller had it (the Python start-up coerces it)."""
    env = dict(os.environ)
    if lc_ctype_state == "":
        env.pop("LC_CTYPE", None)
    elif lc_ctype_state.startswith("="):
        env["LC_CTYPE"] = lc_ctype_state[1:]
    else:
        raise ValueError(f"bad LC_CTYPE state: {lc_ctype_state!r}")
    return env


def _group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _send(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _code(returncode: int) -> int:
    return 128 - returncode if returncode < 0 else returncode


def supervise(proc: subprocess.Popen[bytes], limit: float, kill_delay: float, signals: list[int], hurry: list[bool],
              clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> int:
    """Wait for `proc`; stop its group when `limit` seconds (0: none) have passed or `signals` / `hurry` got an entry.  A
    command that has ended by itself is never reported as stopped by the limit, whatever the time: the return code is looked
    at before the clock."""
    pgid = proc.pid
    end = clock() + limit if limit > 0 else None
    cause: int | None = None        # the signal that stopped the command; None: the limit
    termed_at: float | None = None
    killed_at: float | None = None
    while True:
        returncode = proc.poll()
        now = clock()
        if termed_at is None:
            if returncode is not None and not (signals or hurry):
                return _code(returncode)
            if signals or hurry or (end is not None and now >= end):
                cause = signals[0] if signals else (signal.SIGQUIT if hurry else None)
                _send(pgid, signal.SIGTERM)
                termed_at = now
        if termed_at is not None:
            if returncode is not None and not _group_exists(pgid):
                break
            if killed_at is None and (hurry or now >= termed_at + kill_delay):
                _send(pgid, signal.SIGKILL)
                killed_at = now
            if killed_at is not None and now >= killed_at + REAP_S:
                break
        sleep(POLL_S)
    if proc.poll() is None:
        try:
            proc.wait(timeout=REAP_S)
        except subprocess.TimeoutExpired:
            pass
    if cause is None:
        return LIMIT_KILL if killed_at is not None else LIMIT_TERM
    return 128 + cause


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        print("usage: watchdog LIMIT KILL_DELAY LC_CTYPE_STATE COMMAND...", file=sys.stderr)
        return 2
    limit, kill_delay = float(argv[0]), float(argv[1])
    environment = command_environment(argv[2])
    command = argv[3:]
    signals: list[int] = []
    hurry: list[bool] = []

    def on_signal(number: int, _frame: object) -> None:
        signals.append(number)

    def on_quit(_number: int, _frame: object) -> None:
        hurry.append(True)

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, on_signal)
    signal.signal(signal.SIGQUIT, on_quit)
    try:
        os.setsid()         # a group of its own: the KILL of a group above this one does not take this process out first
    except OSError:
        pass                # already the leader of a session of its own
    try:
        proc = subprocess.Popen(command, start_new_session=True, env=environment)
    except OSError as exc:
        print(f"watchdog: cannot start {command[0]}: {exc}", file=sys.stderr)
        return 127 if isinstance(exc, FileNotFoundError) else 126
    return supervise(proc, limit, kill_delay, signals, hurry)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
