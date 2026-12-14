"""Offline admission contracts, including original transport/checkpoint identity."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from threading import Barrier, Event

import pytest

from src.autoslice import provider_admission as shared


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import socket
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: pytest.fail('OFFLINE_NO_NETWORK'))


def test_success_additive_increase_and_no_fixed_ceiling():
    controller = shared.ProviderController()
    route = shared.Route('offline', 'text')
    for _ in range(300):
        controller.acquire(route)
        controller.finish(route, shared.RateFeedback())
    assert controller.windows[('offline', 'text')] == shared.ProviderWindow(320, 0, 0.0)
    with pytest.raises(FrozenInstanceError):
        route.provider = 'other'


@pytest.mark.parametrize('signal', [
    {'provider_http_status': 429, 'provider_retry_after_seconds': 7},
    {'http_status': '429', 'retry_after_seconds': 7},
    {'provider_error_code': 'insufficient_quota', 'retry_after': 7},
    {'quota_exhausted': True, 'retry_after': 7},
    {'nested': [{'metadata': {'error_code': 'RESOURCE_EXHAUSTED', 'retry_after': 7}}]},
])
def test_explicit_rate_limit_halves_window_and_retains_retry_after(signal):
    controller = shared.ProviderController(clock=lambda: 100.0)
    with shared.provider_admission('offline', 'text', controller=controller) as report:
        report(signal)
    assert controller.windows[('offline', 'text')] == shared.ProviderWindow(10, 0, 107.0)


def test_retry_after_blocks_next_admission_until_deadline():
    now = [100.0]
    controller = shared.ProviderController(clock=lambda: now[0])
    route = shared.Route('offline', 'text')
    controller.acquire(route)
    controller.finish(route, shared.RateFeedback(True, 30.0, False))
    started, acquired = Event(), Event()
    def later():
        started.set()
        controller.acquire(route)
        acquired.set()
        controller.finish(route, shared.RateFeedback())
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(later)
        try:
            assert started.wait(5)
            assert not acquired.wait(.03)
        finally:
            with controller.condition:
                now[0] = 130.0
                controller.condition.notify_all()
        future.result(timeout=5)
    assert acquired.is_set() and controller.windows[('offline', 'text')].inflight == 0


def test_grown_window_actually_admits_more_than_initial_twenty():
    controller = shared.ProviderController()
    route = shared.Route('offline', 'text')
    for _ in range(10):
        controller.acquire(route)
        controller.finish(route, shared.RateFeedback())
    barrier = Barrier(26)
    def invoke(_):
        controller.acquire(route)
        try:
            barrier.wait(timeout=5)
            barrier.wait(timeout=5)
        finally:
            controller.finish(route, shared.RateFeedback())
    with ThreadPoolExecutor(max_workers=25) as pool:
        futures = [pool.submit(invoke, index) for index in range(25)]
        barrier.wait(timeout=5)
        try:
            assert controller.windows[('offline', 'text')].inflight == 25
        finally:
            barrier.wait(timeout=5)
        for future in futures:
            future.result(timeout=5)


def test_nested_same_owner_uses_one_lease_and_combines_report_with_error():
    controller = shared.ProviderController(clock=lambda: 1.0)
    failure = RuntimeError('429 in arbitrary text is not a signal')
    with pytest.raises(RuntimeError) as caught:
        with shared.provider_admission('offline', 'audio', controller=controller) as outer:
            with shared.provider_admission('offline', 'audio', controller=controller) as inner:
                assert outer is inner
                assert controller.windows[('offline', 'audio')].inflight == 1
                inner({'http_status': 429, 'retry_after': 5})
                raise failure
    assert caught.value is failure
    assert controller.windows[('offline', 'audio')] == shared.ProviderWindow(10, 0, 6.0)


def test_structured_exception_feedback_is_used():
    error = RuntimeError('unread error text')
    error.provider_diagnostics = {'provider_http_status': 429, 'provider_retry_after_seconds': 12}
    assert shared.rate_feedback(error) == shared.RateFeedback(True, 12, False)
    for delay in (float('nan'), float('inf'), -1, True, '12'):
        error.retry_after = delay
        error.provider_diagnostics = {}
        assert shared.rate_feedback(error).retry_after == 0
