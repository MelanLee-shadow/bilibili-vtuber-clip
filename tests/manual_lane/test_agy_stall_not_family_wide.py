"""A call that ran out of time idles that call, not the Antigravity subscription (REQUIREMENTS §8, U337: a refusal that names no
time is probed, not waited out).  12-06 OCI3: 30 of 37 `print timeout after 4m0s` were neon-high still writing a 24-59k-token
answer when the 240 s ran out (agy's own `duration_seconds` 17-37 is the time of its last finished step; the wall was 241 s,
no 429, no `Resets in`); each one cooled the whole family for 30 minutes without any probe, 331 of 624 minutes in all, while
the same family answered small requests.  Fakes only: no agy, no network."""
from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import time
import types
from pathlib import Path

import pytest

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters

REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent
LONG = "LONG-ANSWER"     # a prompt whose answer does not fit the time
# what agy printed on OCI3 (rc=3), the answer cut off by its own print timeout; the reason sits past the first 300 characters
PRINT_TIMEOUT = json.dumps({
    "conversation_id": "44c4043f-78a5-4900-ad47-568b52c5ba63", "status": "ERROR",
    "response": "```json\n{\n  \"action\": \"final\",\n  \"self_check\": \"" + "逐类复核全片55句：" * 60,
    "error": "print timeout after 4m0s with the turn still in progress; the response is partial", "duration_seconds": 37.41}, ensure_ascii=False)
QUOTA_OUT = "Error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 2h5m10s."
LOGGED_OUT = "You are not logged into Antigravity."


def _agy_cli():
    spec = importlib.util.spec_from_file_location("agy_cli_stall_test", REMOTE_DIR / "agy_cli.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Agy:
    """A fake agy: `slow` is the shape of a call too long for its time; `healthy` says whether small requests are answered."""

    def __init__(self, slow: str = "doc", healthy: bool = True, answer: str = "OK"):
        self.slow, self.healthy, self.answer = slow, healthy, answer
        self.prompts: list[str] = []

    def __call__(self, cmd, **kw):
        prompt = cmd[cmd.index("-p") + 1]
        self.prompts.append(prompt)
        if self.healthy and LONG not in prompt:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "SUCCESS", "response": self.answer, "usage": {}}), "")
        if self.slow == "expired" or not self.healthy:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        if self.slow == "rc3":
            return subprocess.CompletedProcess(cmd, 3, PRINT_TIMEOUT, "")
        return subprocess.CompletedProcess(cmd, 0, PRINT_TIMEOUT, "")

    @property
    def probes(self) -> int:
        return sum(p.startswith("Reply with") for p in self.prompts)


@pytest.fixture
def env(tmp_path):
    agy_cli = _agy_cli()
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    return agy_cli, {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake),
                     agy_cli.STATE_DIR_ENV: str(tmp_path / "state")}, tmp_path / "state"


def _windows(agy_cli, state) -> dict[str, float]:
    return {k: v for k, v in agy_cli._read_cooldowns(agy_cli._cooldown_path(state)).items() if v > time.time()}


# ----- guard: red on 05fb896cf --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("slow", ["doc", "rc3", "expired"])
def test_a_call_that_ran_out_of_time_does_not_idle_the_family_that_still_answers(env, slow):
    agy_cli, e, state = env
    agy = Agy(slow=slow)
    with pytest.raises(agy_cli.AgyFallbackError) as slow_call:
        agy_cli.invoke_agy(f"{LONG} 全片", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert slow_call.value.category == "timeout"
    assert _windows(agy_cli, state) == {}, "it answered: the family is not idled"
    assert agy.probes == 1, "one small request asked whether the family is stuck"
    text, receipt = agy_cli.invoke_agy("短请求", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert (text, receipt["transport"]) == ("OK", "agy_cli"), "the next call goes to the subscription, not to CPA"
    assert slow_call.value.kind == pfc.STALL
    assert pfc.backoff_state(state, "agy-quota:neon")["failures"] == 0


def test_listen_audio_after_a_call_that_ran_out_of_time_still_uses_the_subscription(env, tmp_path):
    """An unseen caller of invoke_agy, through its ordinary entry."""
    agy_cli, e, state = env
    mp3 = tmp_path / "clip.mp3"
    mp3.write_bytes(b"fake-mp3")
    lines = json.dumps({"lines": [{"start_s": 0.0, "text": "好"}]}, ensure_ascii=False)
    agy = Agy(answer=lines)
    with pytest.raises(agy_cli.AgyFallbackError) as slow_call:
        agy_cli.listen_audio(f"{LONG} dictate", "gemini-4-neon", mp3, env=e, runner=agy)
    assert slow_call.value.category == "timeout"
    text, receipt = agy_cli.listen_audio("dictate", "gemini-4-neon", mp3, env=e, runner=agy)
    assert json.loads(text)["lines"][0]["text"] == "好" and receipt["transport"] == "agy_cli"


def test_ask_vision_after_a_call_that_ran_out_of_time_still_uses_the_subscription(env, tmp_path):
    from PIL import Image
    agy_cli, e, state = env
    png = tmp_path / "frame.png"
    Image.new("RGB", (8, 8), "white").save(png)
    agy = Agy(answer="是")
    with pytest.raises(agy_cli.AgyFallbackError):
        agy_cli.ask_vision(f"{LONG} 这帧是什么", [(png, 64)], "gemini-4-neon", env=e, runner=agy)
    text, receipt = agy_cli.ask_vision("这帧是什么", [(png, 64)], "gemini-4-neon", env=e, runner=agy)
    assert text == "是" and receipt["transport"] == "agy_cli"


def test_the_failure_record_of_a_text_call_names_a_timeout_a_stall_not_a_filtered_answer(env, tmp_path):
    """run_text_cli cut the diagnostic to 300 characters before classifying it: the reason fell off and the record said
    `filtered` for a timeout (the 12-06 sidecars)."""
    agy_cli, e, state = env
    prompt, out = tmp_path / "p.txt", tmp_path / "o.json"
    prompt.write_text(f"{LONG}\n", encoding="utf-8")
    assert agy_cli.run_text_cli([str(prompt), str(out), "--model", "gemini-4-neon", "--effort", "high"], runner=Agy(slow="rc3"), env=e) == 1
    sidecar = json.loads(Path(f"{out}.agy-failure.json").read_text(encoding="utf-8"))
    assert (sidecar["category"], sidecar["kind"]) == ("timeout", pfc.STALL)


def test_the_measured_wall_time_classifies_a_silent_failure(env, monkeypatch):
    """A failure with no words that ran past STALL_AFTER_S gave no answer in its time (provider_failure_class.classify_text
    takes the seconds); the same failure at once belongs to the one request."""
    agy_cli, e, state = env
    clock = iter([0.0, 300.0, 300.0, 300.0, 300.0, 300.0])
    monkeypatch.setattr(agy_cli, "time", types.SimpleNamespace(time=time.time, monotonic=lambda: next(clock)))
    silent = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "") if LONG in cmd[cmd.index("-p") + 1] else \
        subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "SUCCESS", "response": "OK"}), "")
    with pytest.raises(agy_cli.AgyFallbackError) as slow_call:
        agy_cli.invoke_agy(LONG, model="gemini-4-neon", env=e, runner=silent)
    assert (slow_call.value.category, slow_call.value.kind) == ("timeout", pfc.STALL)
    monkeypatch.setattr(agy_cli, "time", time)
    with pytest.raises(agy_cli.AgyFallbackError) as quick:
        agy_cli.invoke_agy(LONG, model="gemini-4-hydrogen", env=e, runner=silent)
    assert quick.value.category == "subprocess_error"


# ----- a family that is stuck is still cooled, by the probe, and comes back by it -----------------------------------------
def test_a_stuck_family_is_idled_by_the_probe_not_hammered_and_comes_back_when_it_answers(env):
    agy_cli, e, state = env
    agy = Agy(healthy=False)
    with pytest.raises(agy_cli.AgyFallbackError) as first:
        agy_cli.invoke_agy("请求", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert first.value.category == "timeout" and agy.probes == 1, "the real call and one probe, both without an answer"
    assert _windows(agy_cli, state)["neon"] > time.time() + 1500
    memory = pfc.backoff_state(state, "agy-quota:neon")
    assert memory["interval"] == pfc.BUSY_WINDOW_BASE_S
    sent = len(agy.prompts)
    with pytest.raises(agy_cli.AgyFallbackError) as inside:       # inside the quiet interval nothing is sent
        agy_cli.invoke_agy("再来", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert inside.value.category == "cooldown" and len(agy.prompts) == sent

    path = state / "backoff-agy-quota_neon.json"
    path.write_text(json.dumps({**memory, "next_at": time.time() - 1}), encoding="utf-8")       # the interval is over
    with pytest.raises(agy_cli.AgyFallbackError):                  # one probe, refused: the interval doubles
        agy_cli.invoke_agy("再来", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert agy.probes == 2 and pfc.backoff_state(state, "agy-quota:neon")["interval"] == 2 * pfc.BUSY_WINDOW_BASE_S

    agy.healthy = True                                             # agy answers again: the next probe closes the window
    path.write_text(json.dumps({**pfc.backoff_state(state, "agy-quota:neon"), "next_at": time.time() - 1}), encoding="utf-8")
    text, receipt = agy_cli.invoke_agy("再来", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert text == "OK" and receipt["transport"] == "agy_cli" and _windows(agy_cli, state) == {}
    assert pfc.backoff_state(state, "agy-quota:neon")["failures"] == 0


def test_only_one_caller_asks_whether_the_family_is_stuck(env):
    agy_cli, e, state = env
    inner: list[str] = []
    agy_cli._after_stall(lambda: inner.append("outer") or agy_cli._after_stall(lambda: inner.append("second"), state, "neon", None),
                         state, "neon", None)
    assert inner == ["outer"], "the second timeout of the burst found the probe lease taken"


def test_a_probe_the_provider_refuses_on_quota_keeps_the_providers_own_window(env):
    agy_cli, e, state = env

    def runner(cmd, **kw):
        if cmd[cmd.index("-p") + 1].startswith("Reply with"):
            return subprocess.CompletedProcess(cmd, 3, QUOTA_OUT, "")
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    with pytest.raises(agy_cli.AgyFallbackError) as slow_call:
        agy_cli.invoke_agy("请求", model="gemini-4-neon", effort="high", env=e, runner=runner)
    assert slow_call.value.category == "timeout"
    assert 2 * 3600 < _windows(agy_cli, state)["neon"] - time.time() < 2.2 * 3600, "agy's own `Resets in`, not a fixed guess"


# ----- controls: green before and after ----------------------------------------------------------------------------------
@pytest.mark.parametrize("stdout,rc,expected", [
    (QUOTA_OUT, 3, {"neon": (2 * 3600, 2.2 * 3600)}),                       # a spent quota: that family until its reset time
    (LOGGED_OUT, 3, {"*": (1500, 1900), "neon": None}),                     # a login failure: every family
    ("not json at all", 0, {}),                                             # one call's own bad output: nothing
    (json.dumps({"status": "SUCCESS", "response": "  "}), 0, {}),           # an empty answer: nothing
    (json.dumps({"status": "ERROR", "error": "model refused the request"}), 0, {}),
])
def test_the_failures_that_say_what_they_are_cool_what_they_say_and_one_call_s_own_error_cools_nothing(env, stdout, rc, expected):
    agy_cli, e, state = env
    runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, stdout, "")
    with pytest.raises(agy_cli.AgyFallbackError):
        agy_cli.invoke_agy("请求", model="gemini-4-neon", effort="high", env=e, runner=runner)
    windows = {k: v - time.time() for k, v in _windows(agy_cli, state).items()}
    for family, span in expected.items():
        if span is None:
            continue
        assert span[0] < windows[family] < span[1], (family, windows)
    assert set(windows) == {k for k, v in expected.items() if v is not None}, windows


# ----- the future member -------------------------------------------------------------------------------------------------
def test_a_window_is_written_only_where_the_one_classification_decides():
    """A new failure branch that writes a cooldown for itself (the old `except TimeoutExpired: record_cooldown(...)`) turns
    this red: record_cooldown may be called from _cool_for (the class decides) and _after_stall (the probe decides) only."""
    tree = ast.parse((REMOTE_DIR / "agy_cli.py").read_text(encoding="utf-8"))
    callers: set[str] = set()
    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
            if isinstance(call.func, ast.Name) and call.func.id == "record_cooldown":
                callers.add(fn.name)
    assert callers <= {"_cool_for", "_after_stall"}, callers
