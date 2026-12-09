from __future__ import annotations

from dataclasses import dataclass

from src.autoslice.auto_review import DecisionAction


@dataclass(frozen=True)
class AnchorCandidate:
    """CPA/semantic candidate treated as an interesting anchor, not final bounds."""

    candidate_id: str
    anchor_start_ms: int
    anchor_end_ms: int


@dataclass(frozen=True)
class TalkCue:
    cue_id: str
    start_ms: int
    end_ms: int
    text: str
    starts_topic: bool = False
    ends_topic: bool = False
    has_payoff: bool = False
    open_loop_delta: int = 0


@dataclass(frozen=True)
class BoundaryPolicy:
    # Short complete talk clips are allowed below this; this is a publish warning,
    # not a mechanical padding target.
    min_publish_ms: int = 20_000
    soft_max_ms: int = 180_000
    hard_max_ms: int = 300_000
    start_publish_score: float = 0.92
    end_publish_score: float = 0.95


@dataclass(frozen=True)
class BoundaryResolution:
    candidate_id: str
    action: DecisionAction
    resolved_start_ms: int
    resolved_end_ms: int
    start_boundary_score: float
    end_boundary_score: float
    reason_codes: tuple[str, ...] = ()
    next_start_ms: int | None = None
    next_end_ms: int | None = None

    @property
    def duration_ms(self) -> int:
        return max(0, self.resolved_end_ms - self.resolved_start_ms)
