"""REQUIREMENTS §8 / U152: an API provider's concurrency is not capped by hand; it follows the provider's real limit.

- the rules file carries no fixed number for CPA or the lookup APIs: only where a paced request starts (a GPT model through CPA
  rides the subscription, the lookup APIs are free endpoints; a metered request has none, see test_request_class_gate_1212.py);
- on a paced gate a call that meets pressure (429 / Retry-After / 5xx / no service) lowers what the gate lets in at once and holds new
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
from src.autoslice.base.request_class import FREE, METERED, SUBSCRIPTION

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fast_pauses(monkeypatch):
    monkeypatch.setattr(parallel, "PAUSE_BASE_S", 0.05)
    monkeypatch.setattr(parallel, "PAUSE_CAP_S", 0.2)


def _starts(monkeypatch, **rows):
    monkeypatch.setattr(parallel, "start", lambda name: rows.get(name, 2))


def test_the_rules_file_has_no_fixed_number_for_an_api_provider():
    row = json.loads((REPO / "assets/manual_lane/lane_rules.json").read_text(encoding="utf-8"))["concurrency"]
    for api in ("cpa", "lookup"):
        assert "limit" not in row[api], f"{api} still carries a hand-set cap"
    assert row["cpa"]["start"] >= 1 and row["lookup"]["start"] >= 1            # where a paced request starts, not a ceiling
    assert "class" not in row["cpa"] and "class" not in row["lookup"]         # the class is request_class.py's, nowhere else
    assert row["host_encode"]["limit"] >= 1       # a real resource (the media host's CPU) keeps its fixed places
    assert parallel.fixed_limit("cpa") is None and parallel.fixed_limit("host_encode") == row["host_encode"]["limit"]


def test_pressure_lowers_the_gate_and_holds_new_calls_back(monkeypatch):
    _starts(monkeypatch, lookup=8)
    gate = parallel._gate("lookup", FREE)
    assert gate.allowed == 8
    parallel.note_pressure("lookup")
    assert gate.allowed == 4 and gate.drops == 1
    parallel.note_pressure("lookup")                      # the same burst: answered once, not halved again
    assert gate.allowed == 4 and gate.drops == 1
    t0 = time.monotonic()
    with parallel.slot("lookup"):
        pass
    assert time.monotonic() - t0 >= 0.02               # held back for the pause


def test_retry_after_is_waited_out(monkeypatch):
    _starts(monkeypatch, lookup=2)
    parallel.note_pressure("lookup", retry_after=0.3)
    t0 = time.monotonic()
    with parallel.slot("lookup"):
        pass
    assert time.monotonic() - t0 >= 0.25
    assert parallel.retry_after_seconds("2") == 2.0 and parallel.retry_after_seconds(None) is None
    assert parallel.retry_after_seconds("not a date") is None


def test_a_throttled_run_concurrency_falls_and_then_rises_again(monkeypatch):
    """Eight workers start; the provider pushes back on the first calls; later calls run at a lower peak; after a clean
    window the gate lets more in again."""
    _starts(monkeypatch, lookup=8)
    live = {"now": 0, "peak": 0}
    lock = threading.Lock()
    throttled = threading.Event()
    throttled.set()

    def call(item: int) -> int:
        with parallel.slot("lookup"):                     # the request, as step_io makes it
            with lock:
                live["now"] += 1
                live["peak"] = max(live["peak"], live["now"])
            time.sleep(0.02)
            if throttled.is_set() and item < 4:
                parallel.note_pressure("lookup")          # the request met a 429
            with lock:
                live["now"] -= 1
        return item

    stats = parallel.Stats()
    parallel.run(range(16), call, provider="lookup", stats=stats)
    assert stats.drops >= 1 and stats.limit < 8, stats          # it came down

    low = parallel._gate("lookup", FREE).allowed
    throttled.clear()                                           # the provider recovers
    live["peak"] = 0
    stats2 = parallel.Stats()
    parallel.run(range(60), call, provider="lookup", stats=stats2)
    assert parallel._gate("lookup", FREE).allowed > low, "no rise after a clean window"
    assert stats2.drops == 0


def test_there_is_no_ceiling_other_than_the_work(monkeypatch):
    _starts(monkeypatch, lookup=2)
    stats = parallel.Stats()
    parallel.run(range(80), _request, provider="lookup", stats=stats)
    assert parallel._gate("lookup", FREE).allowed > 2           # grew past where it started
    assert stats.peak >= 2


def _request(_i: int) -> None:
    with parallel.slot("lookup"):
        time.sleep(0.005)


def test_a_task_holds_a_place_only_while_a_request_is_in_flight(monkeypatch):
    """A task that makes several requests and idles between them (a subtitle agent's pass) holds no place of the gate
    while it idles; the 429 one of its requests meets lowers the gate once."""
    _starts(monkeypatch, lookup=8)
    gate = parallel._gate("lookup", FREE)
    seen: list[int] = []

    def agent(_i):
        for n in range(3):
            with parallel.slot("lookup"):
                seen.append(gate.inflight)             # inside a request: this one only
                if n == 1:
                    parallel.note_pressure("lookup")
            seen.append(-gate.inflight)                # between requests: nothing held

    parallel.run([0], agent, provider="lookup")
    assert seen == [1, 0, 1, 0, 1, 0] and gate.allowed == 4 and gate.drops == 1
    assert gate.clean == 1                              # the pressured request was not counted clean, the next one was


def test_a_fixed_resource_does_not_adapt(monkeypatch):
    monkeypatch.setattr(parallel, "fixed_limit", lambda name: 2 if name == "host_encode" else None)
    parallel.note_pressure("host_encode")
    assert parallel.allowance("host_encode") == 2


# ----- the two signal sources ----------------------------------------------------------------------------------
_ANSWERS = [
    ({"rc": 0, "response_text": "x", "http_log": [{"http": 429}, {"http": 200}]}, True),     # waited out a 429, then answered
    ({"rc": 0, "response_text": "x", "http_log": [{"http": 200}]}, False),
    ({"rc": 1, "response_text": "", "reason": "CPA_QUOTA_REFUSED: channel window open (quota RESOURCE_EXHAUSTED)", "http_log": []}, True),
    ({"rc": 1, "response_text": "", "stderr_tail": "HTTP 503 upstream_overloaded", "http_log": []}, True),
    ({"rc": 1, "response_text": "", "stderr_tail": "HTTP 403 monthly spend limit", "http_log": []}, False),   # the account, not the load
]


@pytest.mark.parametrize("answer, lowers", _ANSWERS)
def test_cpa_answers_tell_the_gate_only_about_real_pressure(answer, lowers):
    """What counts as pressure is unchanged.  A GPT model's gate (the subscription) answers it with a lower allowance; a
    Gemini model's gate (metered) answers it with a pause only (drops counts the bursts)."""
    cpa_ask_support.note_cpa_pressure(answer, "gpt-6.2-sol")
    sub_gate = parallel._gate("cpa", SUBSCRIPTION)
    assert sub_gate.allowed == (4 if lowers else 8) and (sub_gate.drops == 1) is lowers
    assert parallel._gate("cpa", METERED).drops == 0                      # the other class heard nothing
    parallel.forget_gates()
    cpa_ask_support.note_cpa_pressure(answer, "gemini-4-neon")
    metered = parallel._gate("cpa", METERED)
    assert metered.allowed is None and (metered.drops == 1) is lowers
    assert parallel._gate("cpa", SUBSCRIPTION).drops == 0


def test_a_429_from_a_lookup_api_lowers_the_lookup_gate(monkeypatch):
    _starts(monkeypatch, lookup=4)
    headers = Message()
    headers["Retry-After"] = "0"
    err = urllib.error.HTTPError("http://x", 429, "Too Many Requests", headers, None)
    monkeypatch.setattr(work_lookup.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(err))
    web = work_lookup.WebLookup(timeout=5, search_mcp_url="")
    with pytest.raises(urllib.error.HTTPError):
        web._open(work_lookup.urllib.request.Request("http://x"))
    assert parallel._gate("lookup", FREE).allowed == 2
