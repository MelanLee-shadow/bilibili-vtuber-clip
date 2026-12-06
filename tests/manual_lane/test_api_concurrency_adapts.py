"""REQUIREMENTS §8 / U152: an API provider's concurrency is not capped by hand; it follows the provider's real limit.

- the rules file carries no fixed number for CPA, the lookup APIs or the subtitle agents (only where they start);
- a call that meets pressure (429 / Retry-After / 5xx / no service) lowers what the gate lets in at once and holds new
  calls back; after a clean window the gate lets one more in, past where it started (there is no ceiling);
- what the CPA gate and the lookup gate hear is the same one signal source each (step_io / work_lookup), nothing else.

Before: `concurrency.cpa.limit=8`, `lookup.limit=4`, `subtitle_agent.limit=12` held a Semaphore of that size whatever the
provider said, so a 429 changed nothing and a healthy provider never got more than the guess.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from src.autoslice.manual_lane import cpa_ask_support, lane_rules, parallel, work_lookup

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fast_pauses(monkeypatch):
    monkeypatch.setattr(parallel, "PAUSE_BASE_S", 0.05)
    monkeypatch.setattr(parallel, "PAUSE_CAP_S", 0.2)


def _starts(monkeypatch, **rows):
    monkeypatch.setattr(parallel, "start", lambda name: rows.get(name, 2))


def test_the_rules_file_has_no_fixed_number_for_an_api_provider():
    row = json.loads((REPO / "assets/manual_lane/lane_rules.json").read_text(encoding="utf-8"))["concurrency"]
    for api in ("cpa", "lookup", "subtitle_agent"):
        assert "limit" not in row[api], f"{api} still carries a hand-set cap"
        assert row[api]["start"] >= 1
    assert row["host_encode"]["limit"] >= 1       # a real resource (the media host's CPU) keeps its fixed places
    assert parallel.fixed_limit("cpa") is None and parallel.fixed_limit("host_encode") == row["host_encode"]["limit"]
    assert lane_rules.rules("concurrency")["lookup"]["start"] < lane_rules.rules("concurrency")["cpa"]["start"]   # free API starts gentler


def test_pressure_lowers_the_gate_and_holds_new_calls_back(monkeypatch):
    _starts(monkeypatch, cpa=8)
    gate = parallel._gate("cpa")
    assert gate.allowed == 8
    parallel.note_pressure("cpa")
    assert gate.allowed == 4 and gate.drops == 1
    parallel.note_pressure("cpa")                      # the same burst: answered once, not halved again
    assert gate.allowed == 4 and gate.drops == 1
    t0 = time.monotonic()
    with parallel.slot("cpa"):
        pass
    assert time.monotonic() - t0 >= 0.02               # held back for the pause


def test_retry_after_is_waited_out(monkeypatch):
    _starts(monkeypatch, cpa=2)
    parallel.note_pressure("cpa", retry_after=0.3)
    t0 = time.monotonic()
    with parallel.slot("cpa"):
        pass
    assert time.monotonic() - t0 >= 0.25
    assert parallel.retry_after_seconds("2") == 2.0 and parallel.retry_after_seconds(None) is None
    assert parallel.retry_after_seconds("not a date") is None


def test_a_throttled_run_concurrency_falls_and_then_rises_again(monkeypatch):
    """Eight workers start; the provider pushes back on the first calls; later calls run at a lower peak; after a clean
    window the gate lets more in again."""
    _starts(monkeypatch, cpa=8)
    live = {"now": 0, "peak": 0}
    lock = threading.Lock()
    throttled = threading.Event()
    throttled.set()

    def call(item: int) -> int:
        with lock:
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
        time.sleep(0.02)
        if throttled.is_set() and item < 4:
            parallel.note_pressure("cpa")              # the call met a 429
        with lock:
            live["now"] -= 1
        return item

    stats = parallel.Stats()
    parallel.run(range(16), call, provider="cpa", stats=stats)
    assert stats.drops >= 1 and stats.limit < 8, stats          # it came down

    low = parallel._gate("cpa").allowed
    throttled.clear()                                           # the provider recovers
    live["peak"] = 0
    stats2 = parallel.Stats()
    parallel.run(range(60), call, provider="cpa", stats=stats2)
    assert parallel._gate("cpa").allowed > low, "no rise after a clean window"
    assert stats2.drops == 0


def test_there_is_no_ceiling_other_than_the_work(monkeypatch):
    _starts(monkeypatch, cpa=2)
    stats = parallel.Stats()
    parallel.run(range(80), lambda _i: time.sleep(0.005), provider="cpa", stats=stats)
    assert parallel._gate("cpa").allowed > 2           # grew past where it started
    assert stats.peak >= 2


def test_pressure_inside_an_agent_lowers_the_agent_gate_too(monkeypatch):
    """A subtitle agent runs CPA calls inside its own slot: the CPA pressure it meets lowers both gates."""
    _starts(monkeypatch, cpa=8, subtitle_agent=6)

    def agent(_i):
        parallel.note_pressure("cpa")

    parallel.run([0], agent, provider="subtitle_agent")
    assert parallel._gate("cpa").allowed == 4 and parallel._gate("subtitle_agent").allowed == 3


def test_a_fixed_resource_does_not_adapt(monkeypatch):
    monkeypatch.setattr(parallel, "fixed_limit", lambda name: 2 if name == "host_encode" else None)
    parallel.note_pressure("host_encode")
    assert parallel.allowance("host_encode") == 2


# ----- the two signal sources ----------------------------------------------------------------------------------
@pytest.mark.parametrize("answer, lowers", [
    ({"rc": 0, "response_text": "x", "http_log": [{"http": 429}, {"http": 200}]}, True),     # waited out a 429, then answered
    ({"rc": 0, "response_text": "x", "http_log": [{"http": 200}]}, False),
    ({"rc": 1, "response_text": "", "reason": "CPA_QUOTA_REFUSED: channel window open (quota RESOURCE_EXHAUSTED)", "http_log": []}, True),
    ({"rc": 1, "response_text": "", "stderr_tail": "HTTP 503 upstream_overloaded", "http_log": []}, True),
    ({"rc": 1, "response_text": "", "stderr_tail": "HTTP 403 monthly spend limit", "http_log": []}, False),   # the account, not the load
])
def test_cpa_answers_tell_the_gate_only_about_real_pressure(monkeypatch, answer, lowers):
    _starts(monkeypatch, cpa=8)
    cpa_ask_support.note_cpa_pressure(answer)
    assert (parallel._gate("cpa").allowed == 4) is lowers


def test_a_429_from_a_lookup_api_lowers_the_lookup_gate(monkeypatch):
    _starts(monkeypatch, lookup=4)
    headers = Message()
    headers["Retry-After"] = "0"
    err = urllib.error.HTTPError("http://x", 429, "Too Many Requests", headers, None)
    monkeypatch.setattr(work_lookup.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(err))
    web = work_lookup.WebLookup(timeout=5, search_mcp_url="")
    with pytest.raises(urllib.error.HTTPError):
        web._open(work_lookup.urllib.request.Request("http://x"))
    assert parallel._gate("lookup").allowed == 2
