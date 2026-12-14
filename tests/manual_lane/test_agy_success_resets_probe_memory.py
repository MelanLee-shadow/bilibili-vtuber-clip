"""The quota-probe memory of an Antigravity family starts over on ANY answer from it, not only on a probe's .

12-13 on OCI3: backoff-agy-quota_hydrogen/_neon.json sat at failures 37/35, interval 14400 s after the subscription came back,
because the window ended by the clock and later calls were ordinary requests that never passed through a probe.  The next
quota refusal would have waited the 4 h cap before its first probe.  The memory belongs to the family: every answer it gives
(a whole turn, or one agy ended at its print timeout with the answer whole) forgets it.  The other probe memory of the lane,
a busy CPA model's (cpa_busy_window), already forgets on every whole answer: test_cpa_busy_window
test_one_whole_answer_closes_the_window_and_forgets_the_failures."""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters

REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent
KEY = "agy-quota:neon"


@pytest.fixture
def env(tmp_path):
    spec = importlib.util.spec_from_file_location("agy_cli_reset_test", REMOTE_DIR / "agy_cli.py")
    agy_cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agy_cli)
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    e = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(state)}
    return agy_cli, e, state


def _worn_memory(state):
    """What OCI3 held on 12-13: many refusals, the interval at its 4 h cap, no window any more."""
    for _ in range(6):
        pfc.backoff_failure(state, KEY, base=pfc.QUOTA_PROBE_BASE_S, cap=pfc.QUOTA_PROBE_MAX_S, now=1.0)
        pfc.backoff_failure(state, KEY, base=pfc.QUOTA_PROBE_BASE_S, cap=pfc.QUOTA_PROBE_MAX_S, now=1e9)
    assert pfc.backoff_state(state, KEY)["failures"] >= 6 and pfc.backoff_state(state, KEY)["interval"] > pfc.QUOTA_PROBE_BASE_S


def _ok(cmd, **_kw):
    return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "SUCCESS", "response": "答", "usage": {}}), "")


def test_an_ordinary_answer_after_the_window_ran_out_resets_the_probe_memory(env):
    agy_cli, e, state = env
    _worn_memory(state)
    text, receipt = agy_cli.invoke_agy("真请求", model="gemini-4-neon", effort="high", env=e, runner=_ok)
    assert text == "答" and receipt["transport"] == "agy_cli"
    assert pfc.backoff_state(state, KEY) == {"failures": 0, "interval": 0.0, "next_at": 0.0, "lease_until": 0.0}
    assert not list(state.glob("backoff-*.json")), "forgotten, not zeroed in a file"


def test_an_answer_agy_ended_at_its_print_timeout_with_the_answer_whole_resets_it_too(env, monkeypatch):
    agy_cli, e, state = env
    _worn_memory(state)
    monkeypatch.setattr(agy_cli, "finished_answer", lambda *_a: "整答")
    timed_out = lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, json.dumps({"status": "ERROR"}), "")
    text, receipt = agy_cli.invoke_agy("真请求", model="gemini-4-neon", effort="high", env=e, runner=timed_out)
    assert text == "整答" and receipt["turn_ended"] is False
    assert pfc.backoff_state(state, KEY)["failures"] == 0


def test_listening_goes_through_the_same_reset(env, tmp_path):
    agy_cli, e, state = env
    _worn_memory(state)
    mp3 = tmp_path / "w.mp3"
    mp3.write_bytes(b"x")
    lines = lambda cmd, **_kw: subprocess.CompletedProcess(
        cmd, 0, json.dumps({"status": "SUCCESS", "response": json.dumps({"lines": []}), "usage": {}}), "")
    _, receipt = agy_cli.listen_audio("听", "gemini-4-neon", mp3, env=e, runner=lines)
    assert receipt["transport"] == "agy_cli" and pfc.backoff_state(state, KEY)["failures"] == 0


def test_a_refused_call_does_not_reset_it_and_another_family_is_untouched(env):
    agy_cli, e, state = env
    _worn_memory(state)
    pfc.backoff_failure(state, "agy-quota:hydrogen", base=pfc.QUOTA_PROBE_BASE_S, cap=pfc.QUOTA_PROBE_MAX_S)
    refused = lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 3, "", "429 quota exhausted")
    with pytest.raises(agy_cli.AgyFallbackError):
        agy_cli.invoke_agy("真请求", model="gemini-4-neon", effort="high", env=e, runner=refused)
    assert pfc.backoff_state(state, KEY)["failures"] >= 6, "a refusal only adds"
    assert pfc.backoff_state(state, "agy-quota:hydrogen")["failures"] == 1, "the other family's memory is not touched"
    agy_cli.invoke_agy("真请求", model="gemini-4-hydrogen", effort="low", env=e, runner=_ok)
    assert pfc.backoff_state(state, "agy-quota:hydrogen")["failures"] == 0 and pfc.backoff_state(state, KEY)["failures"] >= 6
