"""Where the lane process's `logging` lines go: its stderr, which the service journal records.

Python drops INFO from a process that never configured logging, so a module's own `logging.getLogger(...).info(...)`
(the day's paid total, runner.py) never reached the journal.  An entry point that starts a lane process calls
`configure_lane_logging()` once, before it runs anything; the modules keep using plain `logging`.  One format, INFO and
above (DEBUG stays out).  `tests/manual_lane/test_log_sink.py` fails for a service entry that does not call it."""

from __future__ import annotations

import logging
import sys

FORMAT = "%(levelname)s %(name)s: %(message)s"      # the journal stamps the time itself


def configure_lane_logging() -> None:
    """Send every logger's INFO-and-above records to stderr in `FORMAT`.  A second call changes nothing."""
    root = logging.getLogger()
    if any(getattr(h, "_lane_sink", False) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(FORMAT))
    handler._lane_sink = True      # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(logging.INFO)
