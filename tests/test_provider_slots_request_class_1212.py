"""12-12 (the channel's request ()), in the
cross-process gate.  Which a request is comes from `request_class` (one definition, shared with manual_lane/parallel.py):

- a metered request (a Gemini model through CPA, an image edit, the Google paid key) has no window: 40 at once all hold a
  place; only the provider's own retry_at holds new ones back, and a 429 never halves anything;
- a subscription-first request (a GPT model through CPA, agy) keeps the window it had (AUTOSLICE_PROVIDER_CONCURRENCY, halves
  on a 429, grows on success);
- the two classes of CPA text never share a window or a cooldown.

Before: every route had the window (20), so 40 Gemini calls went out 20 at a time and one 429 halved it.
"""
from contextlib import ExitStack
from pathlib import Path
import json
import time

import pytest

from src.autoslice import provider_admission as admission
from src.autoslice import provider_slots as slots

GEMINI, GPT, IMAGE = "gemini-4-neon", "gpt-6.2-sol", "gpt-image-2.6-sunburst"
N = 40


def _state(root, provider, modality, model=None):
    return json.loads((slots._route_root(Path(root), provider, modality, model) / "window.json").read_text())


def _hold(root, n, **route):
    held = ExitStack()
    try:
        for _ in range(n):
            held.enter_context(slots.provider_slot(Path(root), timeout_seconds=.3, **route))
        return held
    except BaseException:
        held.close()
        raise


@pytest.mark.parametrize("route", [
    dict(provider="cpa", modality="text", model=GEMINI),
    dict(provider="cpa", modality="text", model="Gemini 4 Hydrogen (High)"),
    dict(provider="cpa", modality="image", model=IMAGE),
    dict(provider="gemini", modality="audio"),
])
def test_forty_metered_requests_all_hold_a_place_at_once(tmp_path, monkeypatch, route):
    monkeypatch.setenv("AUTOSLICE_PROVIDER_CONCURRENCY", "2")
    with _hold(tmp_path, N, **route):
        assert len(_state(tmp_path, route["provider"], route["modality"], route.get("model"))["active"]) == N


@pytest.mark.parametrize("route", [
    dict(provider="cpa", modality="text", model=GPT),
    dict(provider="cpa", modality="text"),                 # no model name: the paced side
    dict(provider="agy", modality="audio_video"),
])
def test_subscription_requests_stay_paced(tmp_path, monkeypatch, route):
    monkeypatch.setenv("AUTOSLICE_PROVIDER_CONCURRENCY", "2")
    with _hold(tmp_path, 2, **route):
        with pytest.raises(slots.ProviderSlotTimeout):
            with slots.provider_slot(tmp_path, timeout_seconds=.1, **route):
                pytest.fail("a third subscription request was admitted")


def test_a_429_on_a_metered_request_pauses_but_halves_nothing_and_never_pauses_the_subscription(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOSLICE_PROVIDER_CONCURRENCY", "8")
    with slots.provider_slot(tmp_path, provider="cpa", modality="text", model=GEMINI) as lease:
        lease.report({"http_status": 429, "retry_after_seconds": 5})
    metered = _state(tmp_path, "cpa", "text", GEMINI)
    assert metered["limit"] == 8 and metered["retry_at"] > time.time() + 3        # a pause, not a lower window
    with pytest.raises(slots.ProviderSlotTimeout):                                # the provider's own signal still holds new ones
        with slots.provider_slot(tmp_path, provider="cpa", modality="text", model=GEMINI, timeout_seconds=.1):
            pytest.fail("a metered request ran inside the provider's Retry-After")
    with slots.provider_slot(tmp_path, provider="cpa", modality="text", model=GPT, timeout_seconds=.1):
        pass                                                                       # the GPT subscription's route has its own cooldown


def test_a_429_on_a_gpt_request_halves_the_subscription_window_and_leaves_gemini_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOSLICE_PROVIDER_CONCURRENCY", "8")
    with slots.provider_slot(tmp_path, provider="cpa", modality="text", model=GPT) as lease:
        lease.report({"http_status": 429, "retry_after_seconds": 5})
    assert _state(tmp_path, "cpa", "text", GPT)["limit"] == 4
    with slots.provider_slot(tmp_path, provider="cpa", modality="text", model=GEMINI, timeout_seconds=.1):
        pass


def test_the_subscription_window_still_grows_on_success_and_a_metered_one_has_nothing_to_grow(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOSLICE_PROVIDER_CONCURRENCY", "3")
    for model in (GPT, GEMINI):
        with slots.provider_slot(tmp_path, provider="cpa", modality="text", model=model):
            pass
    assert _state(tmp_path, "cpa", "text", GPT)["limit"] == 4
    assert _state(tmp_path, "cpa", "text", GEMINI)["limit"] == 3


def test_the_model_name_travels_from_the_llm_client_to_the_route(tmp_path, monkeypatch):
    from src.autoslice import llm_client
    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path))
    seen = []
    monkeypatch.setattr(llm_client, "runtime_provider_slot", lambda **kw: __import__("contextlib").nullcontext(seen.append(kw)))
    llm_client._provider_dispatch(lambda: "ok", str(tmp_path), timeout_seconds=5, model=GEMINI)
    assert seen and seen[0]["model"] == GEMINI


def test_the_in_process_controller_has_no_window_for_a_metered_route_and_keeps_it_for_the_subscription():
    controller = admission.ProviderController(clock=lambda: 100.0)
    gemini, cpa = admission.Route("gemini", "audio"), admission.Route("cpa", "text")
    for _ in range(N):
        controller.acquire(gemini)
    controller.finish(gemini, admission.RateFeedback(rate_limited=True))
    assert controller.windows[("gemini", "audio")].limit == 20                       # nothing halved
    for _ in range(20):
        controller.acquire(cpa)
    controller.finish(cpa, admission.RateFeedback(rate_limited=True))
    assert controller.windows[("cpa", "text")].limit == 10
