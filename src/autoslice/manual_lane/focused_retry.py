"""Classify recorded focused-review failures before resuming the original request; read the targets of a focused request."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from src.autoslice import provider_failure_class as pfc
from .adapters import CPA_TEXT_TRIES

if TYPE_CHECKING:
    from .state import CpaEvent


def may_resume_focused(event: CpaEvent) -> bool:
    """Whether a recorded failed focused call is asked again: only a failure of the channel or the account is, never an answer.

    A recorded failure is not a terminal answer (REQUIREMENTS section 8, COST-07): the model's own whole answer is what a
    resume reuses.  A channel kind (pfc.WAITING_KINDS: refused account or balance 402/403, quota 429, busy 5xx, timeout) or a
    request that was never sent (a closed channel window, attempts 0) is asked again; the window and the client's retry
    journal (cpa_text.py, budget_attempts) still decide whether anything goes out, and the bound below stops a call whose
    unknown outcomes used the budget up."""
    attempts = event.get("attempts")
    if type(attempts) is not int or attempts < 0:
        return False
    budget = event.get("budget_attempts")
    if budget is not None and (type(budget) is not int or budget < 0 or budget >= CPA_TEXT_TRIES):
        return False
    # Legacy state omitted the budget and HTTP log.  The ordinary client must inspect its durable journal;
    # guessing from the total here would block a mixture of quota refusals and unknown outcomes.
    reason = str(event.get("reason") or "")
    return ((budget is None and reason == "CPA_TEXT_RETRY_EXHAUSTED")
            or reason.startswith(("CPA_QUOTA_REFUSED", "CPA_FALLBACK_FAILED"))
            or pfc.classify_text(reason) in pfc.WAITING_KINDS
            or reason == "EMPTY_ANSWER" or reason.startswith("NO_TERMINAL_EVENT"))


def valid_held_targets(value: object) -> list[str] | None:
    if (not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value)
            or len(set(value)) != len(value)):
        return None
    return value


def held_targets_from_prompt(prompt: str) -> list[str] | None:
    marker = "## 本次只处置的疑点 ID\n"
    if marker not in prompt:
        return None
    try:
        value = json.loads(prompt.split(marker, 1)[1].splitlines()[0])
    except (ValueError, IndexError):
        return None
    return valid_held_targets(value)
