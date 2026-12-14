"""A spent Antigravity quota is probed, not only waited out (REQUIREMENTS §8; the channel's request.  On 12-05 the OCI3 ledger held neon/hydrogen/carbon cooled until 12-08 06:04Z, by the provider's own reset
time, and nothing asked again while the quota had come back.  Same window mechanism as the busy windows (provider_failure_class
backoff memory): a window longer than the ordinary 30 minutes is probed with the cheapest request by one caller when its quiet
interval is over; an answer closes it, a refusal keeps it and doubles the interval (15 min .. 4 h)."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import time
from pathlib import Path

import pytest

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters

REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent
QUOTA_OUT = "429 quota exhausted. Resets in 3h2m53s"


def _agy_cli():
    spec = importlib.util.spec_from_file_location("agy_cli_probe_test", REMOTE_DIR / "agy_cli.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(tmp_path):
    agy_cli = _agy_cli()
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    return agy_cli, {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake),
                     agy_cli.STATE_DIR_ENV: str(tmp_path / "state")}, tmp_path / "state"


class Agy:
    """The fake agy binary: `quota_back` decides whether the subscription answers; every run is recorded."""

    def __init__(self, quota_back: bool):
        self.quota_back = quota_back
        self.prompts: list[str] = []

    def __call__(self, cmd, **_kw):
        self.prompts.append(cmd[cmd.index("-p") + 1])
        if self.quota_back:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "SUCCESS", "response": "OK", "usage": {}}), "")
        return subprocess.CompletedProcess(cmd, 3, "", QUOTA_OUT)


def _spend_quota(agy_cli, state, family="neon", hours=54):
    """A window the old code left behind (no probe memory): the OCI3 ledger of 12-05, agy's own reset time."""
    agy_cli.record_cooldown(state, family, hours * 3600.0)


def test_a_probe_that_answers_closes_the_window_and_the_call_goes_to_the_subscription(env):
    agy_cli, e, state = env
    _spend_quota(agy_cli, state)
    agy = Agy(quota_back=True)
    text, receipt = agy_cli.invoke_agy("真请求", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert text == "OK" and receipt["transport"] == "agy_cli"
    assert [p.startswith("Reply with") for p in agy.prompts] == [True, False], "one probe first, then the real request"
    assert agy_cli.check_cooldown(state, "neon") == 0.0, "the window is closed, the subscription is used again"
    assert pfc.backoff_state(state, "agy-quota:neon")["failures"] == 0


def test_a_probe_that_is_refused_keeps_the_window_and_doubles_the_interval(env):
    agy_cli, e, state = env
    _spend_quota(agy_cli, state)
    agy = Agy(quota_back=False)
    with pytest.raises(agy_cli.AgyFallbackError) as refused:
        agy_cli.invoke_agy("真请求", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert refused.value.category == "cooldown" and len(agy.prompts) == 1 and agy.prompts[0].startswith("Reply with")
    assert agy_cli.check_cooldown(state, "neon") > time.time() + 3600, "the window stays"
    first = pfc.backoff_state(state, "agy-quota:neon")
    assert first["interval"] == pfc.QUOTA_PROBE_BASE_S
    with pytest.raises(agy_cli.AgyFallbackError):                      # inside the quiet interval: nothing is sent
        agy_cli.invoke_agy("再来一个", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert len(agy.prompts) == 1


def test_the_quiet_interval_doubles_with_every_refused_probe_up_to_four_hours(env):
    agy_cli, e, state = env
    _spend_quota(agy_cli, state, hours=60)
    now, intervals = time.time(), []
    probes = []
    refuse = lambda: (probes.append(now), (_ for _ in ()).throw(agy_cli.AgyFallbackError("quota", "429")))[1]
    for _ in range(8):
        until = agy_cli.check_cooldown(state, "neon", now=now)
        assert agy_cli.recovered_by_probe(state, "neon", until, refuse, now=now) is False
        assert not agy_cli.recovered_by_probe(state, "neon", until, refuse, now=now + 1), "not due again at once"
        s = pfc.backoff_state(state, "agy-quota:neon")
        intervals.append(s["interval"])
        now = s["next_at"] + 1
    assert intervals == [900.0, 1800.0, 3600.0, 7200.0, 14400.0, 14400.0, 14400.0, 14400.0]
    assert len(probes) == 8


def test_a_later_probe_that_answers_closes_the_window_for_every_family_caller(env):
    agy_cli, e, state = env
    _spend_quota(agy_cli, state, "hydrogen")
    now = time.time()
    until = agy_cli.check_cooldown(state, "hydrogen", now=now)
    assert agy_cli.recovered_by_probe(state, "hydrogen", until, lambda: (_ for _ in ()).throw(agy_cli.AgyFallbackError("quota", "x")), now=now) is False
    later = pfc.backoff_state(state, "agy-quota:hydrogen")["next_at"] + 5
    assert agy_cli.recovered_by_probe(state, "hydrogen", until, lambda: None, now=later) is True
    assert agy_cli.check_cooldown(state, "hydrogen", now=later) == 0.0
    assert pfc.backoff_state(state, "agy-quota:hydrogen")["next_at"] == 0.0


def test_only_one_caller_probes_at_a_time(env):
    agy_cli, e, state = env
    _spend_quota(agy_cli, state)
    until = agy_cli.check_cooldown(state, "neon")
    inner: list[bool] = []

    def probe():
        inner.append(agy_cli.recovered_by_probe(state, "neon", until, lambda: inner.append(True)))   # a second caller meanwhile

    assert agy_cli.recovered_by_probe(state, "neon", until, probe) is True
    assert inner == [False], "the second caller found the probe lease taken and did not probe"


def test_a_short_window_is_not_probed_and_an_auth_window_is_left_alone(env):
    agy_cli, e, state = env
    agy_cli.record_cooldown(state, "neon", 600.0)                # shorter than the ordinary 30 minutes: it simply ends
    agy_cli.record_cooldown(state, "*", 1800.0)
    agy = Agy(quota_back=True)
    with pytest.raises(agy_cli.AgyFallbackError) as refused:
        agy_cli.invoke_agy("x", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert refused.value.category == "cooldown" and agy.prompts == []
    _spend_quota(agy_cli, state, "hydrogen")                       # a long family window under an auth window: auth first
    with pytest.raises(agy_cli.AgyFallbackError):
        agy_cli.invoke_agy("x", model="gemini-4-hydrogen", effort="high", env=e, runner=agy)
    assert agy.prompts == []


def test_a_fresh_quota_refusal_is_not_probed_at_once(env):
    """The refusal that opens a window starts the first interval: the next call right after it asks nobody (the tests of
    test_agy_first_fallback rely on it as well)."""
    agy_cli, e, state = env
    agy = Agy(quota_back=False)
    with pytest.raises(agy_cli.AgyFallbackError) as first:
        agy_cli.invoke_agy("x", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert first.value.category == "quota"
    with pytest.raises(agy_cli.AgyFallbackError) as second:
        agy_cli.invoke_agy("x", model="gemini-4-neon", effort="high", env=e, runner=agy)
    assert second.value.category == "cooldown" and len(agy.prompts) == 1
    assert pfc.backoff_state(state, "agy-quota:neon")["interval"] == pfc.QUOTA_PROBE_BASE_S
