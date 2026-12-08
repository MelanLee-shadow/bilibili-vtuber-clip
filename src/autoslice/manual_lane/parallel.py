"""One parallel executor for the lane's independent provider calls (TASK-31).

维护者's rule (2010-04-01/10-22): API calls belong in parallel; a concurrency bound comes from the provider's own
limit (429, quota), a local number is only a guard against one clip's fan-out starving everything else; the call
itself runs outside any lock, and a cache is written to a temporary place and renamed into place.

What this module does:

- ``run(items, call, provider=...)`` calls ``call(item)`` for every item, as many at a time as the provider's gate allows;
- results come back in **input order**, whatever the completion order (so a record list, a merged answer and the
  PROCESS lines are the same as a serial pass);
- when a call raises, the calls already running finish, the queued ones are cancelled, and the **earliest**
  exception in input order is raised — a serial pass and a parallel pass then fail with the same error;
- ``Stats`` reports calls, peak concurrency and wall clock; ``LEDGER`` keeps every run of the process so a step can
  write what actually happened (``snapshot``).

Two kinds of gate, both shared by everything in the process (clips run side by side as threads, multi_run.py, so the open
calls are counted over all of them, not per ``run``; ``slot`` is that one gate):

- a **resource** (lane_rules `concurrency.<name>.limit`, today only ``host_encode``: the media host's CPU) has a fixed
  number of places — a real limit of our own machine;
- an **API provider** (everything else: CPA, the public lookup APIs, the subtitle agents that call CPA) has **no number
  of its own** (REQUIREMENTS §8, U152: concurrency is not capped by hand, it follows the provider's real rate limit).  It
  starts at `concurrency.<name>.start` (a free public API starts small), and the gate adapts: a call that met the
  provider's pressure (``note_pressure``: 429, Retry-After, 5xx, "no service") halves what the gate lets in at once and
  holds new calls back for the provider's Retry-After or a jittered, doubling wait; after a full window of calls that met
  none, it lets one more in, with no ceiling but the work at hand.  Pressure noticed inside a call also lowers the gates
  that call itself holds (a subtitle agent that runs CPA calls).  A call must not itself call ``run`` or ``slot`` for the
provider it holds a slot of: that would wait on itself, so it raises.

What it deliberately does not do: **retry**.  Retry and backoff already live in the adapters, once:
``assets/manual_lane/remote/cpa_text.py`` retries 408/429/5xx and waits out 524/503 in-process,
``listen_windows.py`` retries a window three times and turns a 429 into a QUOTA record, ``witness_windows.py``
caches by excerpt bytes, ``free_asr_paced.py`` paces one call per provider, and ``scripts/free_asr_client.py``
waits out bcut's 412/429/-509 and resubmits a task bcut reports failed under one host-wide cooldown (every bcut caller,
step 8's audio gate included).  A second retry layer here would
re-send on its own timing and hide the provider's own signal.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable, Iterator, Sequence
import contextvars
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TypeVar, TypedDict, cast

from .lane_rules import ProviderLimit, rules

T = TypeVar("T")
R = TypeVar("R")

DEFAULT_START = 2   # where an API provider starts when lane_rules has no `start` for it: small, it only grows on success
PAUSE_BASE_S = 2.0  # the first hold-back after a provider's pressure; doubles with each further drop, jittered
PAUSE_CAP_S = 120.0
LEDGER: list[Stats] = []
_LEDGER_LOCK = threading.Lock()
_GATES: dict[str, _Gate] = {}
_FIXED: dict[tuple[str, int], threading.BoundedSemaphore] = {}
_HELD = threading.local()            # the providers whose slot the current thread holds, and whether each met pressure


class ProviderStats(TypedDict):
    limit: int
    drops: int
    calls: int
    peak: int
    wall_s: float
    runs: int


class StatsSnapshot(TypedDict):
    providers: dict[str, ProviderStats]
    peak: int


def _row(provider: str) -> ProviderLimit:
    try:
        return cast(ProviderLimit, rules("concurrency").get(provider) or {})
    except KeyError:                 # a rules file without the section (an old experiment copy)
        return {}


def fixed_limit(provider: str) -> int | None:
    """The fixed number of places of a resource (lane_rules `concurrency.<name>.limit`); None for an API provider, which
    has no number of its own (module note)."""
    try:
        value = int(_row(provider).get("limit") or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else None


def start(provider: str) -> int:
    """Where an API provider's gate starts (lane_rules `concurrency.<name>.start`); it is not a ceiling."""
    try:
        value = int(_row(provider).get("start") or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else DEFAULT_START


def retry_after_seconds(value: object) -> float | None:
    """A Retry-After header value (seconds, or an HTTP date) as seconds from now; None when absent or unreadable."""
    if value is None or value == "":
        return None
    try:
        return max(0.0, float(str(value).strip()))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        return max(0.0, parsedate_to_datetime(str(value)).timestamp() - time.time())
    except (TypeError, ValueError, IndexError):
        return None


class _Gate:
    """How many calls of one API provider are open at once: AIMD on the provider's own signal (module note)."""

    def __init__(self, start_at: int) -> None:
        self._cv = threading.Condition()
        self.allowed = max(1, start_at)
        self.inflight = 0
        self.pause_until = 0.0
        self.clean = 0              # calls since the last change that met no pressure
        self.streak = 0             # drops in a row without a clean window between them: doubles the wait
        self.drops = 0

    def acquire(self) -> None:
        with self._cv:
            while True:
                now = time.monotonic()
                if self.inflight < self.allowed and now >= self.pause_until:
                    self.inflight += 1
                    return
                self._cv.wait(timeout=self.pause_until - now if now < self.pause_until else None)

    def release(self, pressured: bool) -> None:
        with self._cv:
            self.inflight -= 1
            if not pressured:
                self.clean += 1
                if self.clean >= self.allowed and time.monotonic() >= self.pause_until:
                    self.allowed, self.clean, self.streak = self.allowed + 1, 0, 0
            self._cv.notify_all()

    def pressure(self, retry_after: float | None = None) -> None:
        with self._cv:
            now = time.monotonic()
            self.clean = 0
            wait = min(PAUSE_BASE_S * 2 ** self.streak, PAUSE_CAP_S) * random.uniform(0.5, 1.0)
            if now >= self.pause_until:          # a new burst of pressure, not the rest of the one already answered
                self.allowed = max(1, self.allowed // 2)
                self.streak += 1
                self.drops += 1
            else:
                wait = 0.0
            self.pause_until = max(self.pause_until, now + wait, now + (retry_after or 0.0))
            self._cv.notify_all()


def _gate(provider: str) -> _Gate:
    with _LEDGER_LOCK:
        gate = _GATES.get(provider)
        if gate is None:
            gate = _GATES[provider] = _Gate(start(provider))
        return gate


def allowance(provider: str) -> int:
    """What the provider's gate lets in at once now: the fixed number of a resource, the current allowance of an API."""
    fixed = fixed_limit(provider)
    return fixed if fixed is not None else _gate(provider).allowed


def note_pressure(provider: str, retry_after: float | None = None) -> None:
    """The provider just answered with pressure (429, Retry-After, 5xx, no service): lower its gate and hold new calls back
    for `retry_after` seconds at least.  The gates the calling thread holds (an agent running CPA calls) are lowered too.
    A resource with a fixed number of places has nothing to adapt."""
    held = _held()
    for name in {provider, *held}:
        if fixed_limit(name) is None:
            _gate(name).pressure(retry_after if name == provider else None)
        if name in held:
            held[name] = True


@dataclass
class Stats:
    """What one `run` did: the provider, its places or allowance, the calls, the peak concurrency, the wall clock."""
    provider: str = ""
    limit: int = 0                   # a resource's places; for an API provider the gate's allowance when the run ended
    calls: int = 0
    peak: int = 0
    wall_s: float = 0.0
    drops: int = 0                   # how many times the provider's pressure lowered its gate during the run


class _Meter:
    """In-flight counter behind Stats: peak concurrency is what the executor actually had open."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.inflight = 0
        self.peak = 0
        self.calls = 0

    def enter(self) -> None:
        with self._lock:
            self.inflight += 1
            self.calls += 1
            self.peak = max(self.peak, self.inflight)

    def leave(self) -> None:
        with self._lock:
            self.inflight -= 1


def _held() -> dict[str, bool]:
    """The providers whose slot the current thread holds, each with whether a call under it met the provider's pressure."""
    if not hasattr(_HELD, "names"):
        _HELD.names = {}
    return cast("dict[str, bool]", _HELD.names)


@contextmanager
def slot(provider: str) -> Iterator[None]:
    """One of the provider's places: waits while all of them are taken, by any clip."""
    names = _held()
    if provider in names:
        raise RuntimeError(f"parallel: a call holding a {provider!r} slot asked for another {provider!r} slot")
    fixed = fixed_limit(provider)
    if fixed is not None:
        with _LEDGER_LOCK:
            sem = _FIXED.setdefault((provider, fixed), threading.BoundedSemaphore(fixed))
        sem.acquire()

        def fixed_release(_pressured: bool) -> None:
            sem.release()

        release: Callable[[bool], None] = fixed_release
    else:
        gate = _gate(provider)
        gate.acquire()
        release = gate.release
    names[provider] = False
    try:
        yield
    finally:
        release(names.pop(provider))


def run(items: Sequence[T], call: Callable[[T], R], *, provider: str, stats: Stats | None = None) -> list[R]:
    """`call` on every item, as many at once as the provider's gate allows, results in input order."""
    jobs = list(items)
    if provider in _held():
        raise RuntimeError(f"parallel.run({provider!r}) inside a call that holds a {provider!r} slot")
    fixed = fixed_limit(provider)
    record = stats if stats is not None else Stats()
    record.provider, record.limit = provider, allowance(provider)
    drops_before = 0 if fixed is not None else _gate(provider).drops
    if not jobs:
        _keep(record)
        return []
    started = time.monotonic()
    # a resource never needs more threads than it has places; an API provider's gate decides at every moment
    workers = max(1, min(fixed, len(jobs)) if fixed is not None else len(jobs))
    try:
        if workers == 1:
            results: list[R] = []
            for job in jobs:
                with slot(provider):
                    results.append(call(job))
            record.calls, record.peak = len(jobs), 1
            return results
        meter = _Meter()

        def one(job: T) -> R:
            with slot(provider):
                meter.enter()
                try:
                    return call(job)
                finally:
                    meter.leave()

        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"lane-{provider}")
        futures = [pool.submit(contextvars.copy_context().run, one, job) for job in jobs]
        try:
            return [future.result() for future in futures]      # input order, not completion order
        except BaseException:
            for future in futures:                              # queued work does not start after a failure
                future.cancel()
            raise
        finally:
            pool.shutdown(wait=True)
            record.calls, record.peak = meter.calls, meter.peak
    finally:
        record.wall_s = round(time.monotonic() - started, 2)
        if fixed is None:
            record.drops = _gate(provider).drops - drops_before
            record.limit = allowance(provider)       # where the gate stands after this run
        _keep(record)


def _keep(record: Stats) -> None:
    with _LEDGER_LOCK:
        LEDGER.append(record)


def reset() -> None:
    """Forget this process's runs (a step starts its own account).  The API gates keep what they learned."""
    with _LEDGER_LOCK:
        LEDGER.clear()


def forget_gates() -> None:
    """Drop every gate, so each API provider starts again from `start` (a test; a new process does the same)."""
    with _LEDGER_LOCK:
        _GATES.clear()
        _FIXED.clear()


def snapshot() -> StatsSnapshot:
    """{provider: {limit, calls, peak, wall_s}} over this process's runs, plus the largest peak of any one run."""
    with _LEDGER_LOCK:
        rows = list(LEDGER)
    out: dict[str, ProviderStats] = {}
    for row in rows:
        acc = out.setdefault(row.provider, {"limit": row.limit, "drops": 0, "calls": 0, "peak": 0, "wall_s": 0.0, "runs": 0})
        acc["limit"] = row.limit
        acc["drops"] += row.drops
        acc["calls"] += row.calls
        acc["peak"] = max(acc["peak"], row.peak)
        acc["wall_s"] = round(acc["wall_s"] + row.wall_s, 2)
        acc["runs"] += 1
    return {"providers": out, "peak": max((r["peak"] for r in out.values()), default=0)}
