"""One sub-check list for cold continuation authority, shared by producer and preflight.

The producer runs every ``check`` fail-fast: the first exception propagates
unchanged, so production behavior and reason codes are exactly those of the
inline validator.  The offline preflight enters :func:`audit` and the same
calls then record PASS/FAIL, reason code, elapsed time and bytes read for each
item, continue to the next independent item, and finally raise the first
failure.  The preflight therefore cannot drift from the producer's checks and
never reports a later item as passing when an earlier one failed.

``audit(collect=True)`` is the only stop-versus-collect switch, used solely by
the offline whole-path observation (``whole_path_observation``): a failed group
is recorded (one ``COLLECTED`` row) instead of raised, so the observed path
continues to its later stages.  Everything observed after such a row runs on
state the producer would have rejected and is reported as tainted, never as a
production prediction.  Outside ``audit`` (production) nothing changes.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_ROWS: ContextVar[list[dict[str, Any]] | None] = ContextVar("continuation_subcheck_rows", default=None)
_COLLECT: ContextVar[bool] = ContextVar("continuation_subcheck_collect", default=False)
_SESSION: ContextVar[dict[str, dict] | None] = ContextVar("continuation_cold_read_session", default=None)


@contextmanager
def cold_read_session():
    """One producer cold read of persisted authority.

    The same immutable persisted content is validated by several ingress
    validators (snapshot, source clock, current checkpoint, continuation).
    Inside one session a content-addressed replay that already passed is not
    recomputed. Only explicitly selected completed results (including typed
    release blockers) are remembered, never exceptions. Provider stages run outside
    (:func:`end_cold_read`), so a live review revalidates everything.
    """
    if _SESSION.get() is not None:
        yield
        return
    token = _SESSION.set({})
    try:
        yield
    finally:
        _SESSION.reset(token)


def end_cold_read() -> None:
    """Leave the session for the rest of this stage (its owner restores on exit)."""
    if _SESSION.get() is not None:
        _SESSION.set(None)


def session_memo(kind: str) -> dict | None:
    session = _SESSION.get()
    return None if session is None else session.setdefault(kind, {})


def _session_validation_memo():
    from .validation_memo import SessionValidationMemo

    session = session_memo('validation_results')
    if session is None:
        return None
    if 'memo' not in session:
        session['memo'] = SessionValidationMemo()
    return session['memo']


def session_cached_validation(kind: str, *, cache_result, evict=True, named_blobs=False):
    """Reuse selected completed results with current content and dependencies.

    A typed blocker is still a blocker, not permission to resume or release.
    The original caller owns that decision and all its scope/binding checks.
    """
    from functools import wraps
    from .validation_memo import (validation_content_key,
                                  capture_validation_dependencies)

    def decorate(function):
        @wraps(function)
        def validate(*args, **kwargs):
            memo = _session_validation_memo()
            if memo is None:
                return function(*args, **kwargs)
            try:
                key = (kind, function, validation_content_key((args, kwargs)))
            except (TypeError, ValueError, RecursionError):
                return function(*args, **kwargs)
            hit, result = memo.recall(key)
            if hit:
                return result
            with capture_validation_dependencies() as dependencies:
                result = function(*args, **kwargs)
            if cache_result(result):
                memo.remember(key, result, tuple(dependencies.values()), evict=evict, named_blobs=named_blobs)
            return result
        return validate
    return decorate


def session_validated(kind: str):
    """Reuse only successful ``None`` validators; failures always run again."""
    return session_cached_validation(kind, cache_result=lambda result: result is None)


@contextmanager
def audit(*, collect: bool = False):
    """Record every sub-check of the enclosed continuation validations.

    ``collect=True`` (offline whole-path observation only) records a failed
    group instead of raising it; see the module docstring.
    """
    rows: list[dict[str, Any]] = []
    token = _ROWS.set(rows)
    collect_token = _COLLECT.set(bool(collect))
    try:
        yield rows
    finally:
        _COLLECT.reset(collect_token)
        _ROWS.reset(token)


def collecting() -> bool:
    """True only inside ``audit(collect=True)``."""
    return _ROWS.get() is not None and _COLLECT.get()
