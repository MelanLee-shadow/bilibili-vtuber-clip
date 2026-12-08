"""Semantic-authority behavior: LLM-recalled windows are gated semantically
(CPA QA + viewer-context check), while keyword boundary/content heuristics are
demoted to advisory for those candidates."""

import json

from src.autoslice.auto_review import DecisionAction
from src.autoslice.boundary_resolver import AnchorCandidate, BoundaryResolution
from src.autoslice.full_session_candidate_selector import FullSessionCandidate
from src.autoslice.review_evidence import SourceCue


def _cue(cue_id: str, start_ms: int, end_ms: int, text: str) -> SourceCue:
    return SourceCue(
        cue_id=cue_id,
        source_start_ms=start_ms,
        source_end_ms=end_ms,
        text=text,
        language="zh",
        kind="speech",
        confidence=1.0,
    )


# Reactive banter with an open loop and no closure keywords: the keyword talk
# resolver DROPs this window (NO_NATURAL_CLOSURE).
_DANMAKU_BANTER_CUES = [
    _cue("u_1", 1_000, 4_000, "为什么你们都在刷这个"),
    _cue("u_2", 5_000, 9_000, "这真的不是融了阿朵吗"),
    _cue("u_3", 10_000, 14_000, "一眼AI 好吧"),
    _cue("u_4", 15_000, 19_000, "它胸口那个毛好可爱"),
]


def _job(**overrides) -> dict:
    job = {
        "candidate_id": "semantictalk_0000_19000",
        "timeline": {"anchor_start_ms": 1_000, "anchor_end_ms": 19_000},
    }
    job.update(overrides)
    return job


def _talk_candidate(cues) -> FullSessionCandidate:
    anchor = AnchorCandidate(
        candidate_id="fallbacktalk_00000_19000",
        anchor_start_ms=10_000,
        anchor_end_ms=19_000,
    )
    boundary = BoundaryResolution(
        candidate_id=anchor.candidate_id,
        action=DecisionAction.AUTO_RECUT,
        resolved_start_ms=10_000,
        resolved_end_ms=19_000,
        start_boundary_score=0.9,
        end_boundary_score=0.9,
        reason_codes=(),
        next_start_ms=10_000,
        next_end_ms=19_000,
    )
    window = tuple(cue for cue in cues if cue.source_start_ms >= 10_000)
    return FullSessionCandidate(
        anchor=anchor,
        boundary=boundary,
        cues=window,
        text_preview=" ".join(cue.text for cue in window),
        content_type_hint="talk",
    )


def _write_response(tmp_path, viewer_context: dict):
    response_json = tmp_path / "resp.json"
    response_json.write_text(
        json.dumps({"metadata": {"viewer_context": viewer_context}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return response_json


def test_command_transport_wraps_timeout_as_llm_call_error(tmp_path):
    """TimeoutExpired must become LlmCallError so fail-open stages survive
    (an 11-min clip's reconcile crashed produce on raw TimeoutExpired, 2009-11-07)."""
    import pytest

    from src.autoslice.llm_client import LlmCallError, LlmConfig, build_llm_call

    call = build_llm_call(
        LlmConfig(transport="command", command_template="sleep 5", timeout_seconds=0.2)
    )
    with pytest.raises(LlmCallError, match="timed out"):
        call("prompt")
