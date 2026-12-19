"""`admin_inbox` against the real `admin-inbox` executable, in a throw-away inbox home (never the real `vtuber` project).

When the inbox changes its commands, this goes red instead of the alerts silently stopping.  Machines without the command (the
public tree, CI) skip it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from src.autoslice.manual_lane import admin_inbox

REAL = shutil.which("admin-inbox") or shutil.which("admin-inbox", path=admin_inbox.LOCAL_BIN)
pytestmark = pytest.mark.skipif(REAL is None, reason="no admin-inbox executable on this machine")


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_INBOX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ADMIN_ATTEMPT_OUTBOX", str(tmp_path / "must-not-be-used.json"))
    monkeypatch.setattr(admin_inbox, "ADMIN_INBOX", REAL)

    def cli(*args: str) -> str:
        done = subprocess.run([REAL, *args], capture_output=True, text=True, check=True, env={
            k: v for k, v in os.environ.items() if k != "ADMIN_ATTEMPT_OUTBOX"})
        return done.stdout + done.stderr

    cli("init", "--project", "contract", "--dir", str(tmp_path / "proj"))
    config = tmp_path / "proj" / "admin-inbox.json"
    config.write_text(json.dumps({**json.loads(config.read_text()), "wake": "none"}))  # a tick must not wake or notify anyone

    def task() -> dict:
        return json.loads(cli("status", "--project", "contract", "--json"))["contract"]["events"]["a-task"]

    def alerts() -> list[list[str]]:
        text = cli("tick", "--project", "contract")
        return json.loads(text[text.index("{"):])["alerts"] if "{" in text else []  # a tick with nothing to say prints nothing

    return cli, task, alerts


def test_open_renew_and_close_against_the_real_inbox(inbox, tmp_path):
    cli, task, alerts = inbox
    evidence = tmp_path / "evidence.json"
    admin_inbox.open_event("contract", "a-task", "first text about the gap", evidence=evidence, question="should anyone look?")
    assert alerts() == [["FAILED", "a-task"]]
    assert task()["status"] == "escalated_upstream" and str(evidence) in task()["summary"] and "should anyone look?" == task()["question"]
    assert not (tmp_path / "must-not-be-used.json").exists()

    # the same task opened again is accepted and replaces the text, but wakes nobody: the alert is once per attempt
    admin_inbox.open_event("contract", "a-task", "second text")
    assert task()["summary"] == "second text" and alerts() == []
    # renewed, it is one event again with the latest text, and the admin is alerted again
    admin_inbox.open_event("contract", "a-task", "third text", renew=True)
    assert task()["status"] == "escalated_upstream" and task()["summary"] == "third text"
    assert alerts() == [["FAILED", "a-task"]]

    # a close is accepted quiet or loud (the DONE wake itself is off while the project's wake is "none"); the task opens again after it
    admin_inbox.close_event("contract", "a-task", "quiet close", evidence=evidence, quiet=True)
    assert task()["status"] == "done" and task()["summary"] == "quiet close" and alerts() == []
    admin_inbox.open_event("contract", "a-task", "fourth text")
    assert alerts() == [["FAILED", "a-task"]]
    admin_inbox.close_event("contract", "a-task", "loud close")
    assert task()["status"] == "done" and task()["summary"] == "loud close"


def test_a_refused_command_is_an_error(inbox):
    with pytest.raises(OSError, match="rc="):
        admin_inbox.open_event("no-such-project", "a-task", "text for nowhere")
    with pytest.raises(OSError, match="admin-inbox"):
        admin_inbox.close_event("contract", "bad task name", "text for nowhere")


def test_the_command_is_found_without_local_bin_on_path(inbox, monkeypatch):
    """launchd's PATH has no ~/.local/bin."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(admin_inbox, "ADMIN_INBOX", Path(REAL).name)
    admin_inbox.open_event("contract", "a-task", "text found through the local bin")
