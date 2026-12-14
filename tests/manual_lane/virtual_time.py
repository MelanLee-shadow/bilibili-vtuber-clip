"""Virtual time for tests of the lane's thread fan-out (parallel.py), independent of how fast the machine is.

Time moves only when every thread that could still act is parked: asleep in a fake request (`Clock.sleep`), waiting inside a
condition of parallel.py (a gate, a fixed-place semaphore) and not yet notified, or queued behind a busy worker of a
fan-out's pool.  Each change that can complete that picture is made under one lock and wakes the driver, so the driver
reads exact counts instead of guessing "nobody is on its way in" from how long the state stayed put.

Use: ``clock = Clock(clips)``; ``clock.watch(monkeypatch, parallel)`` once; ``clock.fan_out`` wraps ``parallel.run`` (see
`Clock.watch`); each clip runs in a thread that calls ``clock.clip_over(failure)`` at its end; the test thread calls
``clock.drive()``, then ``clock.close()``.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

SAFETY_NET_S = 600   # a thread stuck on something the clock does not model; it decides nothing in a normal run


class Clock:
    def __init__(self, clips: int) -> None:
        self.now, self.cv, self.sleepers = 0.0, threading.Condition(), []
        self.clips, self.clips_over, self.in_fan_out = clips, 0, 0   # clip threads: how many, ended, inside parallel.run
        self.expected, self.finished = 0, 0                          # fan-out jobs promised / whose pool job has returned
        self.waits: list[_ParkingCondition] = []
        self.pools: list[_WatchedPool] = []
        self.failure, self.closed = "", False

    # -- what the code under test sees -------------------------------------------------------------------------------

    def sleep(self, seconds: float) -> None:
        event = threading.Event()
        with self.cv:
            if self.closed:
                return
            self.sleepers.append((self.now + seconds, event))
            self.cv.notify_all()
        event.wait()

    def watch(self, monkeypatch, parallel) -> None:
        """Make every place parallel.py waits at visible to the clock, and count each fan-out's jobs."""
        monkeypatch.setattr(parallel, "threading", _ParkingThreading(self))
        monkeypatch.setattr(parallel, "ThreadPoolExecutor", lambda **kwargs: _WatchedPool(self, **kwargs))
        real_run = parallel.run

        def counted_run(items, call, **kwargs):
            with self.cv:                                # the clip thread now waits for its jobs, which are all to come
                self.in_fan_out += 1
                self.expected += len(items)
                self.cv.notify_all()
            try:
                return real_run(items, call, **kwargs)
            finally:
                with self.cv:
                    self.in_fan_out -= 1
                    self.cv.notify_all()

        monkeypatch.setattr(parallel, "run", counted_run)

    def clip_over(self, failure: str = "") -> None:
        with self.cv:
            self.clips_over += 1
            self.failure = self.failure or failure
            self.cv.notify_all()

    # -- the driver --------------------------------------------------------------------------------------------------

    def _everyone_parked(self) -> bool:                  # with self.cv held
        waiting = sum(len(wait.parked) for wait in self.waits)
        could_act = (self.clips - self.clips_over - self.in_fan_out          # clip threads doing their own work
                     + self.expected - self.finished - sum(pool.blocked() for pool in self.pools))   # jobs not behind a worker
        return bool(self.sleepers) and len(self.sleepers) + waiting == could_act

    def _advance(self) -> None:                          # with self.cv held
        wake = min(at for at, _e in self.sleepers)
        self.now = wake
        for at, event in self.sleepers:
            if at == wake:
                event.set()
        self.sleepers = [(at, e) for at, e in self.sleepers if at != wake]

    def drive(self) -> None:
        """Move time whenever everyone is parked, until every clip has ended (or one has failed)."""
        deadline = time.monotonic() + SAFETY_NET_S
        with self.cv:
            while self.clips_over < self.clips and not self.failure:
                if self._everyone_parked():
                    self._advance()
                    continue
                left = deadline - time.monotonic()
                assert left > 0, f"{SAFETY_NET_S} s without a clip ending: a thread is stuck outside the clock"
                self.cv.wait(left)

    def close(self) -> None:                             # a failed run must not leave its threads parked for good
        with self.cv:
            self.closed = True
            parked, self.sleepers = self.sleepers, []
        for _at, event in parked:
            event.set()


class _ParkingCondition(threading.Condition):
    """A condition that says who is parked in it: from the moment a thread waits until it is notified (a notified thread is
    on its way: it may take the place, or wait again); a timeout takes it out too."""

    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self._clock, self.parked = clock, set()
        clock.waits.append(self)

    def wait(self, timeout=None):
        me = threading.get_ident()
        with self._clock.cv:
            self.parked.add(me)
            self._clock.cv.notify_all()
        try:
            return super().wait(timeout)
        finally:
            with self._clock.cv:
                self.parked.discard(me)

    def notify(self, n=1):                               # notify_all is notify(every waiter)
        if n < len(self._waiters):
            raise NotImplementedError("the code under test wakes every waiter; waking some would need its own bookkeeping here")
        with self._clock.cv:
            self.parked.clear()
        super().notify(n)


class _ParkingSemaphore:
    """A fixed number of places, first come first served, whose waiters the clock can see."""

    def __init__(self, value: int, clock: Clock) -> None:
        self._cond, self._value, self._queue = _ParkingCondition(clock), value, deque()

    def acquire(self) -> None:
        ticket = object()
        with self._cond:
            self._queue.append(ticket)
            while not (self._queue[0] is ticket and self._value > 0):
                self._cond.wait()
            self._queue.popleft()
            self._value -= 1
            self._cond.notify_all()

    def release(self) -> None:
        with self._cond:
            self._value += 1
            self._cond.notify_all()


class _ParkingThreading:
    """The `threading` parallel.py sees: its conditions and semaphores report who waits; the rest is threading."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def Condition(self):                                 # noqa: N802
        return _ParkingCondition(self._clock)

    def BoundedSemaphore(self, value: int):              # noqa: N802
        return _ParkingSemaphore(value, self._clock)

    def __getattr__(self, name):
        return getattr(threading, name)


class _WatchedPool(ThreadPoolExecutor):
    """A pool that knows how many of its jobs wait behind busy workers, and when each job has returned."""

    def __init__(self, clock: Clock, **kwargs) -> None:
        super().__init__(**kwargs)
        self._clock, self.submitted, self.started, self.returned = clock, 0, 0, 0
        clock.pools.append(self)

    def blocked(self) -> int:                            # with the clock's lock held
        queued, busy = self.submitted - self.started, self.started - self.returned
        return queued if busy >= self._max_workers else 0   # with a free worker a queued job is on its way in, not parked

    def submit(self, fn, /, *args, **kwargs):
        with self._clock.cv:
            self.submitted += 1
            self._clock.cv.notify_all()

        def job():
            with self._clock.cv:
                self.started += 1
                self._clock.cv.notify_all()
            try:
                return fn(*args, **kwargs)
            finally:
                with self._clock.cv:
                    self.returned += 1
                    self._clock.finished += 1
                    self._clock.cv.notify_all()

        return super().submit(job)
