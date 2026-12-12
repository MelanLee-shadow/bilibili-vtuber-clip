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


def test_1533470_unchanged_accepted_title_cannot_reject_the_new_cover(tmp_path, monkeypatch):
    asked = _quality_fails_in_review(monkeypatch)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES])
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert asked == [] and not cpa.rewrite_prompts
    receipt = json.loads((ctx.clip_dir / "title/accepted.json").read_text())
    assert receipt["title"] == OLD_TITLE and receipt["cover_lines"] == NEW_LINES
    assert title_acceptance.problem(ctx.clip_dir) == ""


def test_failed_review_title_keeps_step6_title_and_does_not_blame_cover(tmp_path, monkeypatch):
    asked = _quality_fails_in_review(monkeypatch)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES])
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert len(asked) == 2 and not cpa.rewrite_prompts
    assert (ctx.clip_dir / "title/title.txt").read_text().strip() == OLD_TITLE
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_lines"] == NEW_LINES
    assert "缺少过桥前提" in (ctx.clip_dir / "PROCESS.md").read_text()


def test_step6_cover_retry_with_identical_judge_input_reuses_the_previous_verdict(tmp_path):
    fixed = json.dumps({"cover_lines": ["她嘴硬了", "顶多买点"]}, ensure_ascii=False)
    cpa = FakeCpa([title_answer(), fixed, fixed], judge=[cover_fail("封面字事实不符")] * 3)
    _, result = _pick(tmp_path, cpa)
    assert isinstance(result, StepOutcome) and result.reason == "COVER_TEXT_NOT_ACCEPTED"
    assert any(event["call_id"].startswith("title-judge-cover1") for event in result.cpa)
    assert not any(event["call_id"].startswith("title-judge-cover2") for event in result.cpa)
    assert any("输入未变，不重判" in line for line in result.process)


def test_changed_review_title_and_cover_both_reach_judges(tmp_path, monkeypatch):
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}))
    assert report.stopped_at is None
    assert len([x for x in cpa.calls if x.startswith("review-title-judge-q")]) == 2
    assert any(x == "review-title-judge-1" for x in cpa.calls)
    assert (ctx.clip_dir / "title/title.txt").read_text().strip() == NEW_TITLE


def test_real_cover_failure_is_rewritten_and_rejudged(tmp_path, monkeypatch):
    original = step6_title._ask_cpa
    asked = []

    def ask(ctx, call_id, prompt, **kwargs):
        if call_id.startswith("review-title-judge-cover-") and not is_quality(call_id):
            asked.append((call_id, prompt))
            response = cover_fail("封面说话人错误") if all(x in prompt for x in NEW_LINES) else JUDGE_PASS
            return {"call_id": call_id, "rc": 0, "response_text": response, "stderr_tail": ""}
        return original(ctx, call_id, prompt, **kwargs)

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}), rewrites=[SHORT_LINES])
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert len(cpa.rewrite_prompts) == 1 and "封面说话人错误" in cpa.rewrite_prompts[0]
    assert any(all(x in prompt for x in SHORT_LINES) for _, prompt in asked)
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_lines"] == SHORT_LINES


def test_title_and_cover_failure_on_rejected_review_title_is_not_a_cover_reason(tmp_path, monkeypatch):
    original = step6_title._ask_cpa
    title_reasons = "新标题说错人物"
    cover_reasons = "只针对新标题的封面问题"

    def ask(ctx, call_id, prompt, **kwargs):
        if call_id.startswith("review-title-judge-") and not is_quality(call_id) and NEW_TITLE in prompt:
            answer = json.loads(judge_fail(title_reasons))
            answer.update(cover_overall="FAIL", cover_hit_rule="cover_wrong_speaker", cover_fail_reasons=[cover_reasons])
            return {"call_id": call_id, "rc": 0, "response_text": json.dumps(answer), "stderr_tail": ""}
        return original(ctx, call_id, prompt, **kwargs)

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES])
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert not cpa.rewrite_prompts
    assert (ctx.clip_dir / "title/title.txt").read_text().strip() == OLD_TITLE
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert title_reasons in process and "复审封面未通过" not in process


def test_step6_cover_rejudge_keeps_the_accepted_title_verdict(tmp_path):
    """The title already passed both judges; a cover-only re-judge cannot flip it, nor charge it to the cover."""
    fixed = json.dumps({"cover_lines": ["她嘴硬了", "顶多买点"]}, ensure_ascii=False)
    cpa = FakeCpa([title_answer(), fixed], judge=[cover_fail("旧封面有误"), judge_fail("标题人物说错")])
    _, result = _pick(tmp_path, cpa)
    assert not isinstance(result, StepOutcome), result
    assert [c for c in cpa.calls if c.startswith("cover-text-fix")] == ["cover-text-fix-1"]


def test_review_repair_rejudges_the_writing_votes_when_the_cover_changes_because_the_pair_is_judged(tmp_path, monkeypatch):
    def render_failure(job):
        return _small_title(job) if job["lines"] == NEW_LINES else None

    ctx, _, report, _ = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}),
                             rewrites=[SHORT_LINES], render_failure=render_failure)
    assert report.stopped_at is None
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    first_review = process.split("## 步骤 9", 1)[1].split("## 步骤 7", 1)[0]
    assert "输入未变，不重判（写法判官）" not in process       # the writing judge reads the cover (the pair): a new cover is a new input
    assert first_review.count("CPA 调用 `review-title-judge-q1`") == 2
    assert first_review.count("CPA 调用 `review-title-judge-q2`") == 2
    assert first_review.count("CPA 调用 `review-title-judge-1`") == 2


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


def test_unmodified_title_keeps_its_accepted_fact_verdict_too(tmp_path, monkeypatch):
    original = step6_title._ask_cpa

    def ask(ctx, call_id, prompt, **kwargs):
        if call_id.startswith("review-title-judge-cover-") and not is_quality(call_id):
            return {"call_id": call_id, "rc": 0, "response_text": judge_fail("标题单读有问题"), "stderr_tail": ""}
        return original(ctx, call_id, prompt, **kwargs)

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES])
    assert report.stopped_at is None and not cpa.rewrite_prompts
    assert title_acceptance.problem(ctx.clip_dir) == ""
    receipt = json.loads((ctx.clip_dir / "title/accepted.json").read_text())
    assert receipt["judge"]["overall"] == "PASS" and receipt["judge"]["cover"]["overall"] == "PASS"


def test_title_rejected_then_cover_failure_uses_only_original_titles_cover_reasons(tmp_path, monkeypatch):
    original = step6_title._ask_cpa

    def ask(ctx, call_id, prompt, **kwargs):
        if call_id.startswith("review-title-judge-") and not is_quality(call_id):
            if NEW_TITLE in prompt:
                response = json.loads(judge_fail("新标题虚构人物"))
                response.update(cover_overall="FAIL", cover_hit_rule="cover_wrong_speaker",
                                cover_fail_reasons=["针对新标题的封面异议"])
                return {"call_id": call_id, "rc": 0, "response_text": json.dumps(response), "stderr_tail": ""}
            response = cover_fail("原题下的封面说话人错误") if all(x in prompt for x in NEW_LINES) else JUDGE_PASS
            return {"call_id": call_id, "rc": 0, "response_text": response, "stderr_tail": ""}
        return original(ctx, call_id, prompt, **kwargs)

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"title": NEW_TITLE, "cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES])
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    prompt, = cpa.rewrite_prompts
    assert "原题下的封面说话人错误" in prompt
    assert "新标题虚构人物" not in prompt and "针对新标题的封面异议" not in prompt and NEW_TITLE not in prompt
    assert (ctx.clip_dir / "title/title.txt").read_text().strip() == OLD_TITLE


def test_layout_rewrite_does_not_let_a_cover_rejudge_flip_the_title(tmp_path):
    from test_cover_u608_order import _ctx, _measured, _refused
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    answer = json.dumps({"cover_lines": ["就说一会", "好嘛"]}, ensure_ascii=False)
    ctx, cpa = _ctx(tmp_path, [answer], "side-right")
    cpa.judge = [judge_fail("标题人物有误")]
    rendered = []

    def render(lines):
        rendered.append(lines)
        return CoverRenderResult(True)

    result, _ = step6_title._shortened_cover(
        ctx, _refused(_measured(ctx, 662)), ["你让我现在说一下嘛", "好嘛好嘛好嘛好吗？"],
        render, [], [])
    assert result.ok and rendered == [["就说一会", "好嘛"]]


def test_stale_title_during_cover_review_uses_title_rejection_path(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import stage_package

    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer())
    assert report.stopped_at is None
    path = ctx.clip_dir / "title/accepted.json"
    receipt = json.loads(path.read_text())
    receipt["judge"]["authorities"] = [{"path": "old", "sha256": "0" * 64}]
    path.write_text(json.dumps(receipt, ensure_ascii=False))
    original = step6_title._ask_cpa
    asked = []

    def ask(ctx, call_id, prompt, **kwargs):
        if call_id.startswith("current-title-judge") and is_quality(call_id):
            asked.append(call_id)
            return {"call_id": call_id, "rc": 0, "response_text": quality_fail("现行规则不通过"), "stderr_tail": ""}
        return original(ctx, call_id, prompt, **kwargs)

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    result = stage_package.apply_fixes(ctx, {"fixes": {"cover": NEW_LINES}})
    assert isinstance(result, StepOutcome) and result.reason == "TITLE_NOT_ACCEPTED"
    assert len(asked) == 2 and "现行规则不通过" in result.note
    assert not cpa.rewrite_prompts
