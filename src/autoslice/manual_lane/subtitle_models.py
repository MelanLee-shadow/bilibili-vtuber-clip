"""Which models the subtitle steps use: one definition, lane_rules `subtitle_models` (docs/pipeline/40 says the same).

维护者 approved the hybrid subtitles for production (U626, 2010-06-08): Hydrogen hears (three whole-clip drafts and every
relisten) and reads the screen, Neon judges at the tier Sol had.  The choice belongs to the steps that make the
subtitles (`steps`, the runner's step keys), not to a purpose name: a purpose such as `writing-canon` also runs in the
cover step, which keeps the ordinary models.  `mode` "sol" keeps the earlier path, where the subtitle steps use the
lane's ordinary models (`cpa.model`, `cpa.vision_model`); MANUAL_LANE_SUBTITLE_HYBRID=1/0 overrides the mode for one run.

The runner names the running step (`running`); a thread a step starts carries it only when it is submitted through
`contextvars.copy_context().run` (tests/manual_lane/test_subtitle_hybrid.py checks every pool in the lane).
"""
from __future__ import annotations

import contextvars
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from .lane_rules import rules

LANE_STEP: contextvars.ContextVar[str | None] = contextvars.ContextVar("lane_step", default=None)
SECTION = "subtitle_models"


def _section() -> Mapping[str, Any]:
    return rules(SECTION)


def hybrid() -> bool:
    """True when the subtitle steps run the hybrid models (the rules' mode, or this run's explicit override)."""
    env = os.environ.get("MANUAL_LANE_SUBTITLE_HYBRID")
    if env in ("0", "1"):
        return env == "1"
    if env:
        raise ValueError(f"MANUAL_LANE_SUBTITLE_HYBRID must be 0 or 1, not {env!r}")
    mode = _section().get("mode")
    if mode not in ("hybrid", "sol"):
        raise ValueError(f"lane_rules subtitle_models.mode must be hybrid or sol, not {mode!r}")
    return mode == "hybrid"


def table() -> Mapping[str, str]:
    """The hybrid models: judge_model (text), vision_model, draft_model (whole-clip hearing), relisten_model."""
    return _section()["hybrid"]


def in_subtitle_step() -> bool:
    return LANE_STEP.get() in tuple(_section()["steps"])


def active() -> Mapping[str, str] | None:
    """The hybrid table when this call is made inside a subtitle step with the hybrid models on, else None."""
    return table() if in_subtitle_step() and hybrid() else None


@contextmanager
def running(step_key: str) -> Iterator[None]:
    token = LANE_STEP.set(step_key)
    try:
        yield
    finally:
        LANE_STEP.reset(token)
