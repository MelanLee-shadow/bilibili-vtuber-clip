"""One parallel executor for the lane's independent provider calls (TASK-31).

维护者's rule (/10-22): API calls belong in parallel; a concurrency bound comes from the provider's own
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

Three kinds of gate, all shared by everything in the process (clips run side by side as threads, multi_run.py, so the open
calls are counted over all of them, not per ``run``; ``slot`` is that one gate):

- a **resource** (lane_rules `concurrency.<name>.limit`, today only ``host_encode``: the media host's CPU) has a fixed
  number of places — a real limit of our own machine;
- a **metered API** (a request `request_class` calls METERED: a Gemini or image model through CPA, ...) has **no number at all** (the channel's request: every request goes out as the work produces it.  The only brake is the provider's own
  signal (``note_pressure``: 429, Retry-After, 5xx, "no service"): new requests are held back for its Retry-After or a
  jittered, doubling wait, then the gate is open again, with no lowered allowance to climb back from;
- a **paced** request (`request_class`: SUBSCRIPTION or FREE: a GPT model through CPA, which goes to the GPT Plus subscription
  first, and the public lookup APIs) is not ours to hammer (维护者, same words: "订阅也不要薅的太猛，以免订阅被封号"): its gate
  starts at `concurrency.<provider>.start` and adapts — pressure halves what the gate lets in at once and holds new requests
  back, and after a full window of requests that met none it lets one more in, with no ceiling but the work at hand.

Which of the two a request lands in is decided by `autoslice.base.request_class` from the provider and the model name the call
already carries, in one place (the cross-process gate, provider_slots.py, reads the same function), so CPA has one gate per
class.  Subscription channels reached without CPA (agy) are paced in their own adapter as well.  Waiters are served in arrival order.

What a slot of an API gate is held for: **one request in flight, and nothing else** (the place of the thing the provider
rate-limits).  The slot is taken where the request is made (`cpa_ask_support.ask_under_slot` for CPA, `WebLookup._open` for
the lookup APIs), never around a task that makes many requests or idles between them: a subtitle agent's pass, a title
reading, an adjudication batch.  So `run` over an API provider only fans the tasks out; each task's requests queue at the
gate one by one, and a clip's three agents all start at once instead of one pass holding a place for minutes.  A resource
(`host_encode`) is the opposite: its place *is* the job (a CPU-bound ffmpeg run), so `run` holds one per job.  A call must
not take a slot of a provider it already holds a slot of: that would wait on itself, so it raises.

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
from collections import deque
from collections.abc import Callable, Iterator, Sequence
import contextvars
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from typing import TypeVar, TypedDict, cast

from ..base.request_class import METERED, request_class
from .lane_rules import ProviderLimit, rules

T = TypeVar("T")
R = TypeVar("R")

DEFAULT_START = 2   # where a paced provider starts when lane_rules has no `start` for it: small, it only grows on success
PAUSE_BASE_S = 2.0  # the first hold-back after a provider's pressure; doubles with each further drop, jittered
PAUSE_CAP_S = 120.0
LEDGER: list[Stats] = []
_LEDGER_LOCK = threading.Lock()
_GATES: dict[tuple[str, str], _Gate] = {}      # one gate per (provider, request class)
_FIXED: dict[tuple[str, int], threading.BoundedSemaphore] = {}
_HELD = threading.local()            # the providers whose slot the current thread holds, and whether each met pressure


class ProviderStats(TypedDict):
    limit: int | None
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
    """Where a paced provider's gate starts (lane_rules `concurrency.<name>.start`); it is not a ceiling."""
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
    """How many calls of one provider and class are open at once (module note).  Paced: AIMD on the provider's own signal.
    Metered (`start_at` None): no number, only the pause the provider's pressure sets."""

    def __init__(self, start_at: int | None) -> None:
        self._cv = threading.Condition()
        self._queue: deque[object] = deque()   # the waiters in arrival order; only the head is let in
        self.allowed = None if start_at is None else max(1, start_at)
        self.inflight = 0
        self.pause_until = 0.0
        self.clean = 0              # calls since the last change that met no pressure
        self.streak = 0             # drops in a row without a clean window between them: doubles the wait
        self.drops = 0

    def waiting(self) -> int:
        with self._cv:
            return len(self._queue)

    def acquire(self) -> None:
        """A place, in arrival order: a later arrival never passes an earlier one (a woken waiter is not outrun by a thread
        that asks the instant a place is freed), so no task starves behind the ones that come after it."""
        ticket = object()
        with self._cv:
            self._queue.append(ticket)
            try:
                while True:
                    now = time.monotonic()
                    if (self._queue[0] is ticket and (self.allowed is None or self.inflight < self.allowed)
                            and now >= self.pause_until):
                        self.inflight += 1
                        return
                    self._cv.wait(timeout=self.pause_until - now if now < self.pause_until else None)
            finally:
                self._queue.remove(ticket)
                self._cv.notify_all()          # the next in line may fit too (the allowance can admit several)

    def release(self, pressured: bool) -> None:
        with self._cv:
            self.inflight -= 1
            if not pressured:
                if self.allowed is None:        # metered: a request got through after the pause, so the next wait starts short again
                    if time.monotonic() >= self.pause_until:
                        self.streak = 0
                else:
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
                if self.allowed is not None:
                    self.allowed = max(1, self.allowed // 2)
                self.streak += 1
                self.drops += 1
            else:
                wait = 0.0
            self.pause_until = max(self.pause_until, now + wait, now + (retry_after or 0.0))
            self._cv.notify_all()


def _gate(provider: str, cls: str) -> _Gate:
    with _LEDGER_LOCK:
        gate = _GATES.get((provider, cls))
        if gate is None:
            gate = _GATES[(provider, cls)] = _Gate(None if cls == METERED else start(provider))
        return gate


def allowance(provider: str, model: str | None = None) -> int | None:
    """What the gate of this request's class lets in at once now: the fixed number of a resource, the current allowance of a
    paced provider, None for a metered API (no number)."""
    fixed = fixed_limit(provider)
    if fixed is not None:
        return fixed
    cls = request_class(provider, model)
    return None if cls == METERED else _gate(provider, cls).allowed


def _paced_gates(provider: str) -> list[_Gate]:
    with _LEDGER_LOCK:
        return [gate for (name, cls), gate in _GATES.items() if name == provider and cls != METERED]


def _drops(provider: str) -> int:
    with _LEDGER_LOCK:
        return sum(gate.drops for (name, _), gate in _GATES.items() if name == provider)


def note_pressure(provider: str, retry_after: float | None = None, model: str | None = None) -> None:
    """The provider just answered with pressure (429, Retry-After, 5xx, no service) to a request for `model`: lower the gate of
    that request's class and hold new requests back for `retry_after` seconds at least; when the calling thread holds a place
    of it, that request does not count as a clean one.  A resource with a fixed number of places has nothing to adapt."""
    if fixed_limit(provider) is None:
        _gate(provider, request_class(provider, model)).pressure(retry_after)
    held = _held()
    if provider in held:
        held[provider] = True


@dataclass
class Stats:
    """What one `run` did: the provider, its places or allowance, the calls, the peak concurrency, the wall clock."""
    provider: str = ""
    limit: int | None = 0            # a resource's places; the paced gate's allowance when the run ended; None when the provider has no paced gate (metered only)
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
def slot(provider: str, model: str | None = None, modality: str | None = None) -> Iterator[None]:
    """One of the places of the gate of this request's class (`request_class(provider, model, modality)`): waits while all of them are
    taken, by any clip."""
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
        gate = _gate(provider, request_class(provider, model, modality))
        gate.acquire()
        release = gate.release
    names[provider] = False
    try:
        yield
    finally:
        release(names.pop(provider))


def run(items: Sequence[T], call: Callable[[T], R], *, provider: str, stats: Stats | None = None) -> list[R]:
    """`call` on every item at once, results in input order.  Over a resource each job holds one of its places; over an API
    provider the jobs only fan out, and each takes the provider's `slot` around its own requests (module note)."""
    jobs = list(items)
    fixed = fixed_limit(provider)
    if fixed is not None and provider in _held():
        raise RuntimeError(f"parallel.run({provider!r}) inside a call that holds a {provider!r} slot")
    place = (lambda: slot(provider)) if fixed is not None else nullcontext
    record = stats if stats is not None else Stats()
    record.provider, record.limit = provider, fixed
    drops_before = 0 if fixed is not None else _drops(provider)
    if not jobs:
        _keep(record)
        return []
    started = time.monotonic()
    # a resource never needs more threads than it has places; an API provider's jobs all start, their requests queue at its gate
    workers = max(1, min(fixed, len(jobs)) if fixed is not None else len(jobs))
    try:
        if workers == 1:
            results: list[R] = []
            for job in jobs:
                with place():
                    results.append(call(job))
            record.calls, record.peak = len(jobs), 1
            return results
        meter = _Meter()

        def one(job: T) -> R:
            with place():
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
            record.drops = _drops(provider) - drops_before
            paced = _paced_gates(provider)
            record.limit = max((g.allowed for g in paced if g.allowed is not None), default=None)   # where the paced gate stands after this run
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
