"""One definition of what an anchor-timing result means for delivery (subtitle_audio_correspondence).

Evidence that is *missing* is not evidence of a fault.  A receipt whose anchors do not
cover start, middle and end (INSUFFICIENT) blocks delivery only when the anchors it does
have contradict each other or the clip; contradictions are judged by the same thresholds
as a full receipt.  Every consumer asks ``blocks_delivery`` instead of comparing
``status == "PASS"`` itself.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from typing import Any

# A 1.5 s common shift or a 3 s spread / 1 s MAD among the anchors is a timing fault.
GLOBAL_SHIFT_THRESHOLD_MS = 1_500
INCONSISTENT_SPREAD_THRESHOLD_MS = 3_000
INCONSISTENT_MAD_THRESHOLD_MS = 1_000
MIN_ANCHORS = 3

INSUFFICIENT_CODE = "INSUFFICIENT_UNIQUE_ANCHORS_START_MIDDLE_END"
# Current rule, written into every new receipt's anchor_policy.insufficient_anchors.
INSUFFICIENT_RESOLUTION = "consistent-anchors-not-block.v1"
# Replay-only identity of receipts written before the key existed (any insufficiency blocked).
LEGACY_INSUFFICIENT_RESOLUTION = "legacy-insufficient-blocks"
_RESOLUTIONS = frozenset({INSUFFICIENT_RESOLUTION, LEGACY_INSUFFICIENT_RESOLUTION})
_DELIVERABLE = frozenset({("PASS", "PASS"), ("INSUFFICIENT", "INSUFFICIENT")})


def blocks_delivery(status: object, timing_status: object) -> bool:
    """True unless the receipt is a full PASS or an INSUFFICIENT without contradiction."""
    return (status, timing_status) not in _DELIVERABLE


def insufficiency_resolution_of(receipt: Mapping[str, Any]) -> str:
    """The rule a stored receipt was produced under; an unknown declared rule is refused."""
    policy = receipt.get("anchor_policy") if isinstance(receipt, Mapping) else None
    if not isinstance(policy, Mapping) or "insufficient_anchors" not in policy:
        return LEGACY_INSUFFICIENT_RESOLUTION
    declared = policy["insufficient_anchors"]
    if declared != INSUFFICIENT_RESOLUTION:
        from src.autoslice.subtitle_audio_correspondence import CorrespondenceInputError

        raise CorrespondenceInputError(
            "INSUFFICIENT_ANCHORS_POLICY_UNSUPPORTED", f"anchor_policy.insufficient_anchors={declared!r}"
        )
    return declared


def policy_entry(resolution: str) -> dict[str, str]:
    return {} if resolution == LEGACY_INSUFFICIENT_RESOLUTION else {"insufficient_anchors": resolution}


def _contradictions(deltas: Sequence[int], intro_offset_ms: int) -> tuple[list[str], dict[str, Any]]:
    median_delta = int(statistics.median(deltas))
    spread = max(deltas) - min(deltas)
    mad = int(statistics.median([abs(delta - median_delta) for delta in deltas]))
    summary = {
        "median_start_delta_ms": median_delta,
        "minimum_start_delta_ms": min(deltas),
        "maximum_start_delta_ms": max(deltas),
        "start_delta_spread_ms": spread,
        "median_absolute_deviation_ms": mad,
    }
    if abs(median_delta) > GLOBAL_SHIFT_THRESHOLD_MS:
        codes = ["GLOBAL_TIMING_SHIFT"]
        if intro_offset_ms > 0 and median_delta < 0 and abs(abs(median_delta) - intro_offset_ms) <= 500:
            codes.append("INTRO_OFFSET_MAY_ALREADY_BE_INCLUDED")
        return codes, summary
    if (
        spread > INCONSISTENT_SPREAD_THRESHOLD_MS
        or mad > INCONSISTENT_MAD_THRESHOLD_MS
        or max(abs(delta) for delta in deltas) > INCONSISTENT_SPREAD_THRESHOLD_MS
    ):
        return ["INCONSISTENT_TIMING_DRIFT"], summary
    return [], summary


def judge_timing(
    deltas: Sequence[int],
    *,
    coverage_pass: bool,
    intro_offset_ms: int,
    timeline_end_ms: int,
    resolution: str,
) -> dict[str, Any]:
    """``status``, ``timing_status``, ``reasons`` and ``summary`` of one anchor set."""
    if resolution not in _RESOLUTIONS:
        raise ValueError(f"unknown insufficient-anchors resolution {resolution!r}")
    summary: dict[str, Any] = {
        "anchor_count": len(deltas),
        "timeline_end_ms": timeline_end_ms,
        "median_start_delta_ms": None,
        "minimum_start_delta_ms": None,
        "maximum_start_delta_ms": None,
        "start_delta_spread_ms": None,
        "median_absolute_deviation_ms": None,
    }
    reasons: list[str] = [] if coverage_pass else [INSUFFICIENT_CODE]
    # Too few anchors say nothing about alignment, so "no contradiction" is not yet evidence.
    if not coverage_pass and (resolution == LEGACY_INSUFFICIENT_RESOLUTION or len(deltas) < MIN_ANCHORS):
        return {"status": "BLOCK", "timing_status": "INSUFFICIENT", "reasons": reasons, "summary": summary}
    codes, stats = _contradictions(deltas, intro_offset_ms)
    summary.update(stats)
    if codes:
        return {"status": "BLOCK", "timing_status": "BLOCK", "reasons": reasons + codes, "summary": summary}
    verdict = "PASS" if coverage_pass else "INSUFFICIENT"
    return {"status": verdict, "timing_status": verdict, "reasons": reasons, "summary": summary}
