"""Offline guards for the 1533470 review and related retry loops."""


from fakes import FakeCpa, FakeRemote, make_ctx
from test_review_cover_reaches_package import (
    NEW_LINES, NEW_TITLE, OLD_TITLE, SHORT_LINES,
)

from src.autoslice.manual_lane import step6_title
from src.autoslice.manual_lane.runner import StepOutcome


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
            ("five", "字幕变了", NEW_TITLE, SHORT_LINES),   # the same input as the one before: its verdict is reused
        ):
            result = step6_title.title_judge(ctx, "title-judge-" + call_id, subtitles, title, cover, calls)
            assert not isinstance(result, StepOutcome)
    ids = [event["call_id"] for event in calls]
    # the fact judge reads title, cover and subtitles: any change is asked again, the same input as the last one is not
    assert ids == ["title-judge-one-1", "title-judge-two-1", "title-judge-three-1", "title-judge-four-1"]
