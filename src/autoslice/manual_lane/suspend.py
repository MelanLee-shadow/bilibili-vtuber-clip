"""Suspending a clip's step while the model channels give nothing, and resuming it on a later round.

When a step ends because every channel of its model chain is silent -- STALL, QUOTA, BALANCE or UPSTREAM_BUSY
(provider_failure_class.WAITING_KINDS) -- the step does not sleep in its process.  The step is marked SUSPENDED in the clip's
state (`state.data["suspended"][step]`: cause, detail, since, not_before, attempts), the step stops like any step that
needs something it has not got, the round goes on with the other clips, and the next round that starts after `not_before`
runs the clip again: the steps already DONE are reused, and so is every answer the model already gave (the media host
gives a finished request its answer again; listening records are reused by their key).  A step that then passes clears the
mark.

This is the one waiting mechanism of the lane (the channel's request).
Two ways in:
  * a step that knows it must wait raises StepSuspended(cause, detail, not_before=...) (step3_evidence._listen_pass does when
    windows are still not heard), or returns `suspend.outcome(ctx, step_key, cause, detail, ...)` (entity settlement);
  * a step that fails on a model call the channels could not answer is marked by the runner from the failed call
    (`cause_of`), with its own reason unchanged.

A suspension older than WAIT_LIMIT_S (one live day) has run out: `expired` is true, a listening pass then goes on with the
windows unheard (听音缺失), the final review judges them from the whole clip, and a failed model call counts as an
ordinary stop (auto_run.provider_failed no longer reads it as waiting).  auto_run.pending leaves a clip alone while any of its
suspensions has not reached `not_before`.
"""
from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .. import provider_failure_class as pfc

if TYPE_CHECKING:
    from .runner import Ctx, StepOutcome
    from .state import ClipState, CpaEvent

REASON = "SUSPENDED"                                   # StepOutcome.reason is f"{REASON}:{cause}" for a step that raised
BACKOFF_S = (300.0, 600.0, 1200.0, 2400.0, 3600.0)     # wait before the next try, by how many times the step has suspended
MAX_S = pfc.WAIT_LIMIT_S


class StepSuspended(Exception):
    """A step cannot go on until a channel answers: `cause` is a provider_failure_class kind, `not_before` the earliest time
    (epoch seconds) worth trying again (None: the backoff for the step's attempt count)."""

    def __init__(self, cause: str, detail: str, *, not_before: float | None = None) -> None:
        super().__init__(f"{cause}: {detail}")
        self.cause, self.detail, self.not_before = cause, detail, not_before


def _table(state: ClipState) -> dict[str, dict[str, Any]]:
    return state.data.setdefault("suspended", {})      # type: ignore[typeddict-item,return-value]


def attempts(state: ClipState, step: str) -> int:
    return int(_table(state).get(step, {}).get("attempts", 0))


def mark(state: ClipState, step: str, *, cause: str, detail: str, not_before: float | None = None,
         now: float | None = None) -> dict[str, Any]:
    """Record that `step` waits for a channel; returns the record.  `since` is kept from the first mark."""
    ts = time.time() if now is None else now
    with state.lock:
        table = _table(state)
        prev = table.get(step)
        count = int(prev["attempts"]) + 1 if prev else 1
        wait = BACKOFF_S[min(count, len(BACKOFF_S)) - 1]
        record = {"cause": cause, "detail": detail[:300], "since": prev["since"] if prev else ts, "attempts": count,
                  "not_before": max(ts + wait if not_before is None else not_before, ts)}
        table[step] = record
        state.save()
    return record


def clear(state: ClipState, step: str) -> None:
    with state.lock:
        if _table(state).pop(step, None) is not None:
            state.save()


def waiting_until(state: ClipState, now: float | None = None) -> float | None:
    """When the clip may be run again, or None when none of its suspensions is still waiting (all passed their time, or ran out)."""
    ts = time.time() if now is None else now
    ends = [float(r["not_before"]) for r in _table(state).values() if float(r["not_before"]) > ts and ts - float(r["since"]) < MAX_S]
    return max(ends) if ends else None


def expired(state: ClipState, step: str | None, now: float | None = None) -> bool:
    """The step has been suspended for a live day (MAX_S): the gap is recorded, no further waiting."""
    rec = _table(state).get(step or "")
    return bool(rec) and (time.time() if now is None else now) - float(rec["since"]) >= MAX_S


def any_expired(state: ClipState, now: float | None = None) -> bool:
    return any(expired(state, step, now) for step in list(_table(state)))


def suspended_steps(state: ClipState) -> dict[str, dict[str, Any]]:
    return dict(_table(state))


def outcome(ctx: Ctx, step: str, cause: str, detail: str, *, cpa: Sequence[CpaEvent] = (), process: Sequence[str] = (),
            not_before: float | None = None) -> StepOutcome:
    """The stop of a step that waits: marks it SUSPENDED and returns the StepOutcome the step hands back (not a failure of the
    clip: auto_run runs it again once `not_before` has passed)."""
    from .runner import StepOutcome
    record = mark(ctx.state, step, cause=cause, detail=detail, not_before=not_before)
    when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record["not_before"]))
    return StepOutcome(False, reason=f"{REASON}:{cause}", cpa=list(cpa), process=list(process),
                       note=f"挂起（{cause}）：{detail[:200]}；最早 {when} 之后下一轮自动从这一步续跑（第 {record['attempts']} 次挂起）")


def cause_of(cpa: Sequence[Mapping[str, Any]]) -> str | None:
    """The waiting kind of a step's failed model calls (the first that is one), else None: a call the model answered, or one
    that failed for the request's own fault, is not waited for."""
    for call in cpa:
        if call.get("rc") in (0, None) or call.get("tolerated"):
            continue
        rows = call.get("http_log") or []
        last: Mapping[str, Any] = rows[-1] if rows and isinstance(rows[-1], Mapping) else {}
        error = last.get("provider_error") if isinstance(last.get("provider_error"), Mapping) else {}
        http = last.get("http") if isinstance(last.get("http"), int) else None
        codes = [v for v in error.values() if isinstance(v, str)]
        words = f"{call.get('reason') or ''} {call.get('stderr_tail') or ''}"
        kind = (pfc.classify_failure(http, last.get("seconds"), False, codes, words) if http is not None
                else pfc.classify_text(f"{words} {' '.join(codes)}", seconds=last.get("seconds")))
        if kind in pfc.WAITING_KINDS:
            return kind
    return None
