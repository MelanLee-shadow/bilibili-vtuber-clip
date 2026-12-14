"""12-12 (the channel owner): where a request lands decides how it is paced. 「对于API API你只要不请求到API自己的rate limit就无所谓」;
「订阅也不要薅的太猛，以免订阅被封号」; 「剪映、CapCut这种免费接口不要薅太猛」.

CPA is not one class (docs/pipeline/44-models.md item 14): a GPT model goes to the GPT Plus subscription first, a Gemini model to
free keys, then the paid relay and the paid official API, an image edit is a metered call. `request_class` reads the provider and
the model name the call already carries; `parallel` builds one gate per (provider, class):

- metered (a Gemini model through CPA): N requests that are ready all run at once, N well above 12; a 429 holds new requests
 back, then the gate is open again with nothing to climb back from;
- subscription-first (a GPT model through CPA): still starts at lane_rules `cpa.start`, halves on a 429, climbs after a clean window;
- free (lookup): still starts small and adapts;
- subscription reached without CPA (agy): still paced by its own adapter (`agy_cli`), default two at a time.

Before: round 1 took every CPA request as paid (no pacing at all, GPT subscription included); before that the one `cpa` gate
started at 8 for everything and 40 metered requests went out 8 at a time.
"""
from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path

import pytest

from src.autoslice.manual_lane import adapters, cpa_ask_support, parallel
from src.autoslice.base.request_class import FREE, METERED, SUBSCRIPTION, request_class

N = 40
GEMINI, GPT, IMAGE = "gemini-4-neon", "gpt-6.2-sol", "gpt-image-2.6-sunburst"
REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent


@pytest.fixture(autouse=True)
def _fast_pauses(monkeypatch):
    monkeypatch.setattr(parallel, "PAUSE_BASE_S", 0.05)
    monkeypatch.setattr(parallel, "PAUSE_CAP_S", 0.2)


def _all_at_once(model: str = GEMINI, n: int = N) -> parallel.Stats:
    """n requests that are all ready: each waits at a barrier *inside* its place, so the barrier opens only when every one of
    them holds a place at the same time (a gate with fewer places breaks it)."""
    barrier = threading.Barrier(n, timeout=5)
    stats = parallel.Stats()

    def request(_i: int) -> None:
        with parallel.slot("cpa", model):
            barrier.wait()

    parallel.run(range(n), request, provider="cpa", stats=stats)
    return stats


# ----- through the real entry every local CPA request takes (cpa_ask_support.ask_under_slot) ---------------------------------
def _peak_through_ask_under_slot(model: str, n: int) -> int:
    """n requests for `model` made at once through the one CPA entry; each stays in flight a moment so the gate shows."""
    live, peak, lock = [0], [0], threading.Lock()

    def ask(**_kwargs):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.15)
        with lock:
            live[0] -= 1
        return {"rc": 0, "response_text": "x", "http_log": [{"http": 200}]}

    parallel.run(range(n), lambda _i: cpa_ask_support.ask_under_slot(ask, model=model, call_id="c", prompt_text="p"), provider="cpa")
    return peak[0]


def test_forty_gemini_requests_through_cpa_are_all_in_flight_together():
    assert _peak_through_ask_under_slot(GEMINI, N) == N


def test_gpt_requests_through_cpa_are_held_to_the_subscriptions_gate():
    """They start at lane_rules' 8 and the gate climbs one place per clean window, as it always did: well short of all 40."""
    assert parallel.start("cpa") == 8
    assert 8 <= _peak_through_ask_under_slot(GPT, N) <= 14


# ----- the one definition -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("provider, model, modality, expected", [
    ("cpa", "gpt-6.2-sol", None, SUBSCRIPTION),            # a GPT model through CPA lands in the subscription class
    ("cpa", "gpt-6.1-sol", "text", SUBSCRIPTION),
    ("canonical-runtime-cpa:x", "gpt-6.2-sol", None, SUBSCRIPTION),
    ("cpa", "gemini-4-neon", None, METERED),
    ("cpa", "Gemini 4 Hydrogen (High)", None, METERED),
    ("cpa", "gpt-image-2.6-sunburst", None, METERED),       # an image model is metered even though its name starts with gpt
    ("cpa", "gpt-6.2-sol", "image", METERED),
    ("cpa", None, "text", SUBSCRIPTION),                    # no model name: the paced side
    ("gemini", None, "audio", METERED),
    ("agy", None, "audio_video", SUBSCRIPTION),
    ("lookup", None, None, FREE),
    ("some-new-provider", None, None, FREE),
])
def test_a_request_is_classified_by_where_it_lands(provider, model, modality, expected):
    assert request_class(provider, model, modality) == expected


def test_one_gate_per_provider_and_class():
    assert parallel._gate("cpa", METERED) is not parallel._gate("cpa", SUBSCRIPTION)
    assert parallel.allowance("cpa", GPT) == parallel.start("cpa") and parallel.allowance("cpa", GEMINI) is None


# ----- metered: no hand-set number ------------------------------------------------------------------------------------
def test_forty_metered_requests_all_run_at_once():
    stats = _all_at_once()
    assert stats.peak == N and stats.calls == N, stats
    assert parallel._gate("cpa", METERED).allowed is None and parallel._gate("cpa", METERED).drops == 0


def test_forty_image_requests_all_run_at_once():
    stats = _all_at_once(IMAGE)
    assert stats.peak == N and stats.calls == N, stats


def test_a_429_holds_new_metered_requests_back_and_then_the_gate_is_unlimited_again():
    parallel.note_pressure("cpa", retry_after=0.3, model=GEMINI)
    gate = parallel._gate("cpa", METERED)
    assert gate.allowed is None and gate.drops == 1                        # a pause, not a lower allowance
    started = time.monotonic()
    with parallel.slot("cpa", GEMINI):
        waited = time.monotonic() - started
    assert waited >= 0.25, "the Retry-After was not waited out"
    stats = _all_at_once()                                                 # the pause is over: unlimited again
    assert stats.peak == N and gate.allowed is None


def test_a_metered_request_already_in_flight_is_not_cut_by_a_429_and_the_pause_ends_without_a_clean_window():
    gate = parallel._gate("cpa", METERED)
    inside, release = threading.Event(), threading.Event()

    def long_request():
        with parallel.slot("cpa", GEMINI):
            inside.set()
            release.wait(5)

    t = threading.Thread(target=long_request)
    t.start()
    assert inside.wait(5)
    parallel.note_pressure("cpa", model=GEMINI)                            # no Retry-After: the jittered wait
    time.sleep(parallel.PAUSE_BASE_S + 0.05)                               # base is the longest the first wait can be
    with parallel.slot("cpa", GEMINI):                                     # a new request passes with the old one still open
        assert gate.inflight == 2
    release.set()
    t.join(5)


def test_repeated_pressure_backs_off_longer_and_a_clean_request_resets_it():
    gate = parallel._gate("cpa", METERED)
    parallel.note_pressure("cpa", model=GEMINI)
    first_streak = gate.streak
    time.sleep(parallel.PAUSE_CAP_S + 0.05)
    parallel.note_pressure("cpa", model=GEMINI)                            # a new burst after the pause ended
    assert gate.streak == first_streak + 1 and gate.drops == 2
    time.sleep(parallel.PAUSE_CAP_S + 0.05)
    with parallel.slot("cpa", GEMINI):
        pass                                                               # one clean request after the pause
    assert gate.streak == 0 and gate.allowed is None


# ----- subscription-first: the gate it had before round 1 -----------------------------------------------------------------
def test_a_gpt_request_through_cpa_is_still_paced_at_the_start_it_had(monkeypatch):
    monkeypatch.setattr(parallel, "start", lambda name: 3)
    assert parallel.allowance("cpa", GPT) == 3
    release, held = threading.Event(), threading.Semaphore(0)

    def hold():
        with parallel.slot("cpa", GPT):
            held.release()
            release.wait(5)

    threads = [threading.Thread(target=hold) for _ in range(3)]
    for t in threads:
        t.start()
    for _ in range(3):
        assert held.acquire(timeout=5)
    got = threading.Event()

    def fourth():
        with parallel.slot("cpa", GPT):
            got.set()

    t4 = threading.Thread(target=fourth)
    t4.start()
    assert not got.wait(0.3), "a fourth GPT request ran while three places were taken"
    with parallel.slot("cpa", GEMINI):                                     # a metered request is not held behind the subscription's gate
        pass
    release.set()
    assert got.wait(5)
    for t in (*threads, t4):
        t.join(5)


def test_a_gpt_request_through_cpa_starts_where_lane_rules_says():
    assert parallel.start("cpa") == 8 and parallel.allowance("cpa", GPT) == 8


def test_a_429_on_a_gpt_request_halves_its_gate_and_it_climbs_after_a_clean_window(monkeypatch):
    monkeypatch.setattr(parallel, "start", lambda name: 4)
    gate = parallel._gate("cpa", SUBSCRIPTION)
    parallel.note_pressure("cpa", model=GPT)
    assert gate.allowed == 2 and gate.drops == 1
    time.sleep(parallel.PAUSE_CAP_S + 0.05)
    for _ in range(2):                                                     # a clean window of `allowed` requests lets one more in
        with parallel.slot("cpa", GPT):
            pass
    assert gate.allowed == 3


def test_a_gemini_429_does_not_touch_the_subscription_gate_and_a_gpt_429_does_not_pause_gemini():
    parallel.note_pressure("cpa", model=GEMINI)
    assert parallel._gate("cpa", SUBSCRIPTION).allowed == parallel.start("cpa") and parallel._gate("cpa", SUBSCRIPTION).drops == 0
    parallel.forget_gates()
    parallel.note_pressure("cpa", retry_after=5, model=GPT)
    started = time.monotonic()
    with parallel.slot("cpa", GEMINI):
        pass
    assert time.monotonic() - started < 0.5, "a GPT request's pause held a metered request back"


# ----- free and subscription channels outside CPA -------------------------------------------------------------------------
def test_a_free_endpoint_is_still_paced(monkeypatch):
    """lookup (free) starts at its small start: a third request waits for a place while two are open."""
    monkeypatch.setattr(parallel, "start", lambda name: 2)
    assert parallel.allowance("lookup") == 2
    release, held = threading.Event(), threading.Semaphore(0)

    def hold():
        with parallel.slot("lookup"):
            held.release()
            release.wait(5)

    threads = [threading.Thread(target=hold) for _ in range(2)]
    for t in threads:
        t.start()
    assert held.acquire(timeout=5) and held.acquire(timeout=5)
    got = threading.Event()

    def third():
        with parallel.slot("lookup"):
            got.set()

    t3 = threading.Thread(target=third)
    t3.start()
    assert not got.wait(0.3), "a third lookup request ran while two places were taken"
    release.set()
    assert got.wait(5)
    for t in (*threads, t3):
        t.join(5)


def test_a_free_endpoint_still_halves_on_a_429(monkeypatch):
    monkeypatch.setattr(parallel, "start", lambda name: 4)
    parallel.note_pressure("lookup")
    assert parallel._gate("lookup", FREE).allowed == 2


def test_a_free_endpoints_429_does_not_touch_the_cpa_gates():
    parallel.note_pressure("lookup")
    assert parallel._gate("cpa", METERED).drops == 0 and parallel._gate("cpa", SUBSCRIPTION).drops == 0


def test_the_subscription_channel_is_still_paced_by_its_own_adapter(monkeypatch):
    """agy rides 维护者's personal subscription: `agy_cli` holds at most MANUAL_LANE_AGY_CONCURRENCY (default 2) calls at once."""
    monkeypatch.delenv("MANUAL_LANE_AGY_CONCURRENCY", raising=False)
    spec = importlib.util.spec_from_file_location("agy_cli_pacing_test", REMOTE_DIR / "agy_cli.py")
    agy_cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agy_cli)
    gate = agy_cli._concurrency_semaphore()
    assert gate.acquire(blocking=False) and gate.acquire(blocking=False)
    assert not gate.acquire(blocking=False), "a third agy call was admitted"
