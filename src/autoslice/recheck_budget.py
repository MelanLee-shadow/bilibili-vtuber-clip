"""The time budget of one external-duplicate recheck: a deadline, and the cut into a call that runs past it.

`check()` takes a Clock (default: real time) so a test can drive the budget with a fake one, whose time moves only when the
fake API says it waited: whether the budget runs out then never depends on how busy the machine is.
"""
from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager
import signal
import time
from typing import Callable, Iterator, Protocol


class RecheckDeadline(BaseException):
    """A budget expiration is not an audio/ASR failure and must bypass provider failover."""


class Clock(Protocol):
    def monotonic(self) -> float: ...

    def alarm(self, seconds: float, expire: Callable[[], None]) -> AbstractContextManager[None]:
        """While inside, call `expire` (which raises) once `seconds` have passed."""


class _SystemClock:
    """Real time: a monotonic reading, and a SIGALRM interval timer that interrupts a call stuck past the deadline."""

    def monotonic(self) -> float:
        return time.monotonic()

    @contextmanager
    def alarm(self, seconds: float, expire: Callable[[], None]) -> Iterator[None]:
        if signal.getitimer(signal.ITIMER_REAL)[0]:
            raise RuntimeError('recheck cannot replace an existing alarm')
        previous = signal.getsignal(signal.SIGALRM)
        signal.signal(signal.SIGALRM, lambda _signum, _frame: expire())
        try:
            signal.setitimer(signal.ITIMER_REAL, seconds)
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


SYSTEM_CLOCK = _SystemClock()


def _expired() -> None:
    raise RecheckDeadline


@contextmanager
def within_budget(deadline: float | None, clock: Clock = SYSTEM_CLOCK) -> Iterator[None]:
    if deadline is None:
        yield
        return
    remaining = deadline - clock.monotonic()
    if remaining <= 0:
        raise RecheckDeadline
    with clock.alarm(remaining, _expired):
        yield
