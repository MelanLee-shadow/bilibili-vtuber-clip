"""The shared retry budget and busy window of a CPA model (REQUIREMENTS §8, 2010-06-09).

A CPA answer that came back 503 busy (or upstream_overloaded) has already been retried inside CPA, through every channel it
has; asking the same request ten times more is the same sweep ten more times (12-05, semantictalk_0_090910: three judges on
Neon, ten tries each, 1932-2003 s, then Hydrogen answered in 49-113 s).  So the memory of "this model is busy" belongs to the
model, not to a call:

- every busy result, and every probe before it is sent, is counted in one memory per model (provider_failure_class.backoff_*),
  shared by all threads and processes of the host; the budget is the same ten as cpa_text's --tries, counted since the last
  success;
- the first one opens a short window (provider_failure_class.open_window, the mechanism a spent quota uses, under the key
  `cpa-busy:<model>`); a failure after it ended opens a longer one: 120 s, doubled each time, at most 900 s;
- a call that starts inside a window sends one probe, a call whose own first try came back busy sends one more (the
  "immediately once more" of §8); a busy probe ends the call, which the caller moves to the same-price or cheaper
  fallback model; once the budget is spent only one probe per window is allowed, to every call;
- one whole answer closes the window and clears the memory.

Standard library plus the one provider_failure_class passed in: this file is uploaded next to cpa_text.py."""
from __future__ import annotations

import re
import time
from pathlib import Path

BUDGET = 10
# The busy signals of one finished attempt: the statuses a gateway answers when it has nothing to serve, the code CPA
# puts in the error event of a 200 stream, and the words of the busy error codes.  Not group_capability_unavailable
# (a random route draw that the next request survives) and not a 524 (the stream's own timeout).
BUSY_STATUSES = frozenset({502, 503, 504})
BUSY_WORDS = re.compile(r"(?<![a-z_])(upstream_overloaded|server_is_overloaded|overloaded_error|service_unavailable_error|unavailable)(?![a-z_])")


def is_busy_result(row: dict, kind: str, pfc) -> bool:
    """A finished attempt without an answer that the gateway says is busy: kind UPSTREAM_BUSY or STALL (a CPA sweep that
    took 150 s is a STALL by duration) and one of the busy signals."""
    if row.get("status") != "FINISHED" or row.get("complete") is True or kind not in (pfc.UPSTREAM_BUSY, pfc.STALL):
        return False
    error = row.get("provider_error") if isinstance(row.get("provider_error"), dict) else {}
    words = f"{row.get('reason') or ''} {row.get('body') or ''}".lower()
    return (row.get("http") in BUSY_STATUSES or str(error.get("code")) in {str(s) for s in BUSY_STATUSES}
            or BUSY_WORDS.search(words) is not None)


class BusyWindow:
    """One call's view of its model's shared busy memory."""

    def __init__(self, pfc, model: str, *, root: Path | None = None, clock=time.time, budget: int = BUDGET):
        self.pfc, self.clock, self.budget = pfc, clock, budget
        self.root = pfc.window_dir() if root is None else Path(root)
        self.channel = pfc.channel_key("cpa-busy", model)
        self.started_inside = pfc.window_until(self.channel, root=self.root, now=clock()) is not None
        self.probed = False          # this call has sent its one probe
        self.probing = False         # the attempt being made is that probe (already counted in the budget)
        self.refused: str | None = None
        self.opened_until: float | None = None

    def refusal(self, run_attempt: int, last_busy: bool) -> str | None:
        """None: send the next attempt; else why this call sends nothing more.  `last_busy`: the attempt before this one
        (of this call) was busy."""
        self.probing = False
        if not (self.started_inside if run_attempt == 1 else last_busy):
            return None                                   # a normal attempt, not a probe
        now = self.clock()
        window = self.pfc.window_until(self.channel, root=self.root, now=now)
        if self.probed:
            self.refused = "CPA_BUSY_WINDOW: the probe was busy too"
        elif (self.pfc.backoff_reserve(self.root, self.channel, limit=self.budget)
              or (window is None and self.pfc.probe_claim(self.root, self.channel, now=now))):
            self.probed = self.probing = True             # inside the budget, or the one probe of the window that ended
            return None
        else:
            until = f" until {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(window['until'])))}" if window else ""
            self.refused = f"CPA_BUSY_WINDOW: the shared budget of {self.budget} busy answers is spent, window{until}, not asked"
        return self.refused

    def busy(self) -> float:
        """A busy result: count it and (re)open the window to the memory's interval end; returns when it ends."""
        now = self.clock()
        state = self.pfc.backoff_failure(self.root, self.channel, base=self.pfc.BUSY_WINDOW_BASE_S,
                                         cap=self.pfc.BUSY_WINDOW_MAX_S, now=now, counted=self.probing)
        self.opened_until = self.pfc.open_window(self.channel, self.pfc.UPSTREAM_BUSY, code="upstream_overloaded",
                                                 seconds=float(state["next_at"]) - now, now=now, root=self.root)
        return self.opened_until

    def answered(self) -> None:
        """A whole answer: the model is not busy."""
        self.pfc.close_window(self.channel, root=self.root)
        self.pfc.backoff_success(self.root, self.channel)

    def record(self) -> dict | None:
        """What the window did to this call, for its output file; None when it did nothing."""
        if self.refused is None and self.opened_until is None and not self.started_inside:
            return None
        return {"started_inside": self.started_inside, "probed": self.probed, "refused": self.refused,
                "window_until": self.opened_until}
