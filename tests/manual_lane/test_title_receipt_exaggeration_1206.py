"""The receipt keeps the line the fact judge was shown, and every later fact-judge run on that title is given the same one.

Witness (12-06): a title using an exaggerated name passed the fact judge only because the writer's `exaggeration_support`
line backed it; the receipt did not keep the line, so each re-judge of the receipt's title (title_current, the review's
cover re-judge, cover text repair, cover layout feedback, the package-time title fix, step 6's prior accepted candidate)
asked the judge without it, which could fail the same title on the same subtitles.  The fake judge here passes the title
only when the line is in its prompt, so a re-judge that lacks the line fails like the real one can.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import ACCEPTED_JUDGE, JUDGE_PASS, FakeCpa, FakeRemote, is_judge, is_quality, judge_fail, make_ctx, srt

from src.autoslice.manual_lane import review_cover, stage_package, step6_title, title_acceptance
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.runner import StepOutcome

SUPPORT = "第3句：她把积木全扫了"
TITLE = "【李豆沙】暴力女一路扫积木"
SECTION = "=== 写手声明的夸张支撑"
SRC = Path(__file__).resolve().parents[2] / "src/autoslice"


class SupportAwareCpa(FakeCpa):
    """The fact judge passes the title only when the writer's support line is in its prompt (the case the line exists for);
    every other call is FakeCpa's."""

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, **kw):
        if not (is_judge(call_id) and not is_quality(call_id)):
            return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort, remote_dir=remote_dir, **kw)
        with self._lock:
            self._rows.append((call_id, prompt_text))
        text = JUDGE_PASS if SUPPORT in prompt_text else judge_fail("夸张叫法在字幕里找不到支撑")
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1, "response_text": text, "stderr_tail": ""}


def _ctx(tmp_path, cpa):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    return ctx


def _first_pass(ctx, *, by="step6", **write):
    """The title's first judgement as step 6 makes it (the line given with the candidate), and the receipt it writes."""
    _track, lines, _srt = step6_title.title_inputs(ctx, ["李豆沙"])
    judged = step6_title.title_judge(ctx, "title-judge-first", lines, TITLE, ["", ""], [], exaggeration_support=SUPPORT)
    assert not isinstance(judged, StepOutcome) and judged["overall"] == "PASS" and judged["exaggeration_support"] == SUPPORT
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text(TITLE + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, TITLE, by, {**judged, "authorities": []}, **write)     # no authorities: "judged by another skill version"
    return lines


def _old_receipt(ctx):
    """A reviewer's receipt written before the line was kept: the judge's verdict has no `exaggeration_support`."""
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text(TITLE + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, TITLE, "reviewer", {**ACCEPTED_JUDGE, "authorities": []}, reviewer="r", review_reason="首判")
    assert "exaggeration_support" not in title_acceptance.load_receipt(ctx.clip_dir).receipt["judge"]


# ----- the receipt ---------------------------------------------------------------------------------------------------
def test_the_receipt_keeps_the_line_the_fact_judge_was_shown_and_gives_it_back_for_that_title_only(tmp_path):
    cpa = SupportAwareCpa([])
    ctx = _ctx(tmp_path, cpa)
    _first_pass(ctx)
    receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt
    assert receipt["judge"]["exaggeration_support"] == SUPPORT
    assert title_acceptance.support_of_receipt(receipt, TITLE) == SUPPORT
    assert title_acceptance.support_of_receipt(receipt, "【李豆沙】另一个标题") == ""      # the line backs this title only
    assert title_acceptance.support_of_receipt(None, TITLE) == ""
    broken = {**receipt, "judge": {**receipt["judge"], "exaggeration_support": 5}}
    (ctx.clip_dir / title_acceptance.RECEIPT).write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    assert title_acceptance.load_receipt(ctx.clip_dir).status == "corrupt"


def test_no_claim_means_no_line_and_a_writing_only_judge_shows_none(tmp_path):
    cpa = FakeCpa([])
    ctx = _ctx(tmp_path, cpa)
    _track, lines, _srt = step6_title.title_inputs(ctx, ["李豆沙"])
    plain = step6_title.title_judge(ctx, "title-judge-a", lines, TITLE, ["", ""], [])
    writing_only = step6_title.title_judge(ctx, "title-judge-b", lines, TITLE, ["", ""], [], facts=False, exaggeration_support=SUPPORT)
    assert plain["exaggeration_support"] == "" and writing_only["exaggeration_support"] == ""


def test_an_old_receipt_without_the_field_reads_as_no_line(tmp_path):
    ctx = _ctx(tmp_path, FakeCpa([]))
    _old_receipt(ctx)
    receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt
    assert receipt is not None and title_acceptance.support_of_receipt(receipt, TITLE) == ""


# ----- every re-judge of the receipt's title, in the ordinary path -------------------------------------------------------
def _title_current(ctx):
    out = step6_title.title_current(ctx, [])
    assert not isinstance(out, StepOutcome), (out.reason, out.note)
    assert title_acceptance.load_receipt(ctx.clip_dir).receipt["judge"]["overall"] == "PASS"


def _review_cover_rejudge(ctx):
    cpa_calls: list = []
    got = review_cover._judge_kept_title(ctx, ["暴力女", "扫积木"], "1 0:00.00 [李豆沙] 句子", cpa_calls, [], 1)
    assert isinstance(got, tuple) and got[1] == []          # no cover failure: the title's own verdict is the receipt's


def _cover_text_repair(ctx):
    mended = json.dumps({"cover_lines": ["暴力女", "扫积木"]}, ensure_ascii=False)
    ctx.adapters.cpa.responses.append(mended)
    got = step6_title._accepted_cover_text(ctx, ["李豆沙"], TITLE, ["元气李小妹", "给你摸摸耳朵"],
                                           {"overall": "FAIL", "fail_reasons": ["封面字不对"]}, [], [],
                                           exaggeration_support=title_acceptance.support_of_receipt(
                                               title_acceptance.load_receipt(ctx.clip_dir).receipt, TITLE))
    assert not isinstance(got, StepOutcome), (got.reason, got.note)


def _cover_layout_feedback(ctx):
    from test_cover_u608_flow import _intent

    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx._cover_layout_intent = _intent("side-left")
    ctx.adapters.cpa.responses.append(json.dumps({"cover_lines": ["不会饿死", "笑点"]}, ensure_ascii=False))
    first = CoverRenderResult(False, reason=si.COVER_TEXT_TOO_LONG, note="封面字过长")
    cover, _lines = step6_title._shortened_cover(ctx, first, ["这一行有十一个字那么长", "笑点"], lambda lines: CoverRenderResult(True), [], [])
    assert cover.ok


def _package_title_fix(ctx):
    prepared: dict = {}
    skipped: list[str] = []
    again = stage_package._title_fix(ctx, TITLE, skipped, [], by="reviewer", reviewer="r", review_reason="首判", prepared=prepared)
    assert again and not skipped, skipped


def _prior_accepted_in_step_6(ctx):
    cpa = ctx.adapters.cpa
    cpa.responses.append(json.dumps({"candidates": [{"title_body": "她嘴硬说顶多买一点", "on_stage": ["李豆沙"], "landing": 1}],
                                     "recommended": 0, "cover_lines": ["嘴硬", "买一点"]}, ensure_ascii=False))
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), (picked.reason, picked.note)


MEMBERS = [_title_current, _review_cover_rejudge, _cover_text_repair, _cover_layout_feedback, _package_title_fix, _prior_accepted_in_step_6]


@pytest.fixture
def shown(monkeypatch):
    """The `exaggeration_support` each fact-judge prompt is built with (title_authority.judge_prompt is the one place it is).
    A re-judge given the same line builds the same prompt, which the CPA seam answers from the first run, so the prompt
    build is what shows what the judge was given."""
    from src.autoslice.manual_lane import title_authority

    seen: list[str] = []
    real = title_authority.judge_prompt

    def spy(*args, exaggeration_support="", **kw):
        seen.append(exaggeration_support)
        return real(*args, exaggeration_support=exaggeration_support, **kw)

    monkeypatch.setattr(title_authority, "judge_prompt", spy)
    return seen


@pytest.mark.parametrize("rejudge", MEMBERS, ids=lambda f: f.__name__.strip("_"))
def test_a_title_that_passed_on_its_support_line_is_judged_again_with_the_same_line_and_passes(tmp_path, shown, rejudge):
    cpa = SupportAwareCpa([])
    ctx = _ctx(tmp_path, cpa)
    _first_pass(ctx, by="reviewer", reviewer="r", review_reason="首判")
    asked = len(shown)
    rejudge(ctx)                      # each member asserts its own outcome: the fake judge fails any prompt without the line
    assert len(shown) > asked, "the member never built a fact-judge prompt"
    assert set(shown[asked:]) == {SUPPORT}, shown


@pytest.mark.parametrize("rejudge", MEMBERS, ids=lambda f: f.__name__.strip("_"))
def test_an_old_receipt_is_judged_again_as_before_without_a_line_and_without_error(tmp_path, shown, rejudge):
    ctx = _ctx(tmp_path, FakeCpa([]))
    _old_receipt(ctx)
    rejudge(ctx)
    assert shown and set(shown) == {""}, shown


def test_step_6_hands_the_chosen_candidates_line_to_its_cover_text_repair(tmp_path, monkeypatch):
    seen: dict = {}

    def accepted(ctx, names, title, cover_lines, verdict, cpa_calls, process, other_landing=(), read_spoiler=True, exaggeration_support=""):
        seen["support"] = exaggeration_support
        return cover_lines, verdict, []

    monkeypatch.setattr(step6_title, "_accepted_cover_text", accepted)
    cands = tmp_path / "candidates.json"
    cands.write_text("{}", encoding="utf-8")
    chosen = {"title": TITLE, "judge": {"overall": "PASS", "fail_reasons": [], "cover": {"overall": "PASS", "fail_reasons": []}},
              "exaggeration_support": SUPPORT}
    rnd: dict = {"call_id": "title", "parsed": {"recommended": 0}, "candidates": [chosen], "order": [0], "pick_call": None}
    out = step6_title._settled_cover_text(SimpleNamespace(state=SimpleNamespace(data={})), ("李豆沙",), TITLE, ["暴力女", "扫积木"], chosen, rnd, cands, [], [], kept_online=False)
    assert not isinstance(out, StepOutcome) and seen["support"] == SUPPORT


# ----- the guard for members that do not exist yet ---------------------------------------------------------------------------
def _title_judge_calls() -> list[tuple[str, int, ast.Call]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                fn = node.func
                if (isinstance(fn, ast.Name) and fn.id == "title_judge") or (isinstance(fn, ast.Attribute) and fn.attr == "title_judge"):
                    found.append((str(path.relative_to(SRC)), node.lineno, node))
    return found


def test_every_title_judge_call_either_passes_a_line_or_asks_the_writing_judge_alone():
    """A call that does not run from a candidate must hand the fact judge the receipt's line (`exaggeration_support=`); the only
    exception is `facts=False`, which asks no fact judge.  A re-judge point added later that forgets it fails here."""
    calls = _title_judge_calls()
    assert len(calls) >= 7, [(f, n) for f, n, _c in calls]       # step 6 (candidates, online recheck, title_current) + the four other modules
    for name, line, call in calls:
        keywords = {k.arg: k.value for k in call.keywords}
        writing_alone = "facts" in keywords and isinstance(keywords["facts"], ast.Constant) and keywords["facts"].value is False
        assert "exaggeration_support" in keywords or writing_alone, f"{name}:{line} judges a title without the receipt's support line"


def test_the_fact_judges_prompt_is_built_only_inside_title_judge():
    users = sorted(str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if "title_authority.judge_prompt(" in p.read_text(encoding="utf-8"))
    assert users == ["manual_lane/step6_title.py"], users
