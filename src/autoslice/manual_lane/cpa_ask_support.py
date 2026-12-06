"""What `step_io._ask_cpa_model` needs around one CPA ask, apart from the asking itself: whether a whole-looking answer is
usable, what an adapter's `ask` accepts, and what an answer tells the CPA concurrency gate (parallel.py).  Kept out of
step_io so that file stays under its size ratchet; step_io imports every name below."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any

from src.autoslice import provider_failure_class as pfc

from . import parallel
from .srt_text import JSONMalformed, JSONNotFound, JSONTruncated, _json_from_text


def _answer_problem(text: str, accepts: Callable[[Any], str] | None,
                    answer_parser: Callable[[str], Any] | None = None) -> str:
    """Why a whole-looking answer is not usable, or "" when it is.

    TASK-35: a cut answer raises JSONTruncated — it is asked again.  A first value that closes but does not parse
    (JSONMalformed) and an answer with no JSON at all (JSONNotFound) are different failure classes and are left to
    the caller's own read, as before: re-sending the same prompt does not turn broken JSON or prose into JSON, and
    the caller already names those (CPA_RESPONSE_UNPARSEABLE).  `accepts` is the caller's own contract on the parsed
    value (the adjudication's batch ids)."""
    if answer_parser is not None:
        try:
            value = answer_parser(text)
        except JSONTruncated as exc:     # a cut answer is the same failure with or without a parser: the fallback model is tried
            return f"CPA_ANSWER_INCOMPLETE ({exc})"
        except ValueError as exc:
            return f"CPA_ANSWER_UNPARSEABLE ({exc})"
        return accepts(value) if accepts else ""
    try:
        value = _json_from_text(text)
    except JSONTruncated as exc:
        return f"CPA_ANSWER_INCOMPLETE ({exc})"
    except (JSONMalformed, JSONNotFound):
        return ""
    return accepts(value) if accepts else ""


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    """True when `fn` accepts keyword argument `name` or `**kwargs`."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(p.name == name or p.kind == inspect.Parameter.VAR_KEYWORD for p in params)


def _names_kwarg(fn: Callable[..., Any], name: str) -> bool:
    """True only when `fn` names parameter `name` itself: a `**kwargs` wrapper may sit on something that does not take it."""
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def note_cpa_pressure(answer: Mapping[str, Any]) -> None:
    """Tell the CPA gate (parallel.py) when this answer met the gateway's pressure: a 429/408/5xx anywhere in its tries (the
    client waited it out and may have succeeded after it), or a failure the one classification calls quota, busy or
    silent.  Balance and filtered answers are the account's or the content's, not the load, so they do not lower anything."""
    statuses = [row.get("http") for row in answer.get("http_log") or [] if isinstance(row, dict)]
    pressed = any(isinstance(n, int) and (n in (408, 429) or n >= 500) for n in statuses)
    if not pressed and not (answer.get("rc") == 0 and str(answer.get("response_text", "")).strip()):
        said = f"{answer.get('reason') or ''} {answer.get('stderr_tail') or ''}"
        pressed = pfc.classify_text(said) in (pfc.QUOTA, pfc.UPSTREAM_BUSY, pfc.STALL)
    if pressed:
        parallel.note_pressure("cpa")
