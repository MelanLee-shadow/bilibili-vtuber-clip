"""Offline guards for the 1533470 review and related retry loops."""

import json

from fakes import JUDGE_PASS, FakeCpa, FakeRemote, cover_fail, is_quality, judge_fail, make_ctx, quality_fail
from test_review_cover_reaches_package import (
    NEW_LINES, NEW_TITLE, OLD_TITLE, SHORTEST_LINES, SHORT_LINES, _answer, _run, _small_title,
)
from test_title_judges import _answer as title_answer, _pick

from src.autoslice.manual_lane import step6_title, title_acceptance
from src.autoslice.manual_lane.runner import StepOutcome


def _quality_fails_in_review(monkeypatch):
    """A hypothetical repeated writing judge disagrees with step 6, as in 1533470."""
    original = step6_title._ask_cpa
    asked = []

    def ask(ctx, call_id, prompt, **kwargs):
        if call_id.startswith("review-title-judge") and is_quality(call_id):
            asked.append((call_id, prompt))
            return {"call_id": call_id, "rc": 0,
                    "response_text": quality_fail("缺少过桥前提，前后硬拼"), "stderr_tail": ""}
        return original(ctx, call_id, prompt, **kwargs)

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    return asked


def test_judge_input_checks_title_subtitles_and_independent_votes(tmp_path):
    from src.autoslice.manual_lane import judge_reuse

    cpa = FakeCpa([])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    calls = []
    with judge_reuse.session(ctx):
        for call_id, subtitles, title, cover in (
            ("one", "原字幕", OLD_TITLE, NEW_LINES),
            ("two", "原字幕", OLD_TITLE, SHORT_LINES),
            ("three", "原字幕", NEW_TITLE, SHORT_LINES),
            ("four", "字幕变了", NEW_TITLE, SHORT_LINES),
        ):
            result = step6_title.title_judge(ctx, "title-judge-" + call_id, subtitles, title, cover, calls)
            assert not isinstance(result, StepOutcome)
    ids = [event["call_id"] for event in calls]
    assert [x for x in ids if x.startswith("title-judge-one")] == [
        "title-judge-one-1", "title-judge-one-q1", "title-judge-one-q2"]
    # the writing judge reads the cover too (the pair), so a changed cover is asked again by it; the fact judge's title verdict is reused
    assert [x for x in ids if x.startswith("title-judge-two")] == ["title-judge-two-1", "title-judge-two-q1", "title-judge-two-q2"]
    assert len([x for x in ids if x.startswith("title-judge-three")]) == 3
    assert len([x for x in ids if x.startswith("title-judge-four")]) == 3
