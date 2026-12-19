"""The one place this repository writes to the admin inbox (`admin-inbox`, V5): open an event, renew it, close it.

The inbox keeps one event per (project, task); the next write of the task replaces the text.  Two commands do the writing for a
script that is not a managed worker: `escalate --to upstream` opens an event and `handover` closes it.  An open event alerts the admin
once per attempt, so a second `escalate` of a still-open task would only change the text and wake nobody: to renew, the task is closed
quietly first, then opened again.  A refused command is an OSError, never skipped.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

ADMIN_INBOX = "admin-inbox"
LOCAL_BIN = os.path.expanduser("~/.local/bin")  # launchd's PATH does not have it
RunCommand = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run_inbox(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    # A worker's outbox variable would divert `escalate` into that worker's outbox instead of the ledger.
    env = {k: v for k, v in os.environ.items() if k != "ADMIN_ATTEMPT_OUTBOX"}
    env["PATH"] = os.pathsep.join([env.get("PATH", ""), LOCAL_BIN])
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=60, check=False, env=env)


def _call(args: list[str], run: RunCommand | None) -> None:
    try:
        done = (run or _run_inbox)([ADMIN_INBOX, *args])
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OSError(f"{ADMIN_INBOX} {args[0]}: {exc}") from exc
    if done.returncode != 0:
        raise OSError(f"{ADMIN_INBOX} {args[0]} failed (rc={done.returncode}): {(done.stderr or done.stdout).strip()[-300:]}")


def open_event(project: str, task: str, summary: str, *, question: str = "", evidence: Path | None = None,
               renew: bool = False, run: RunCommand | None = None) -> None:
    """Open (or, with `renew`, open again and wake the admin again) the event of `task`.  There is no inbox argument for an evidence
    file, so its path goes into the text."""
    text = summary + (f" 证据：{evidence}" if evidence else "")
    if renew:
        close_event(project, task, "再提醒：上一条仍未解决，下一条是最新状态。", quiet=True, run=run)
    _call(["escalate", "--project", project, "--task", task, "--to", "upstream", f"--question={question or text}", f"--summary={text}"], run)


def close_event(project: str, task: str, summary: str, *, evidence: Path | None = None, quiet: bool = False,
                run: RunCommand | None = None) -> None:
    """Close the event of `task`; `quiet` records it without waking the admin."""
    _call(["handover", "--project", project, "--task", task, "--from", "script", "--summary", summary,
           *(["--item", str(evidence)] if evidence else []), *(["--quiet-done"] if quiet else [])], run)
