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

from fakes import ACCEPTED_JUDGE, JUDGE_PASS, FakeCpa, FakeRemote, is_judge, judge_fail, make_ctx, srt

from src.autoslice.manual_lane import step6_title, title_acceptance
from src.autoslice.manual_lane.runner import StepOutcome

SUPPORT = "第3句：她把积木全扫了"
TITLE = "【李豆沙】暴力女一路扫积木"
SECTION = "=== 写手声明的夸张支撑"
SRC = Path(__file__).resolve().parents[2] / "src/autoslice"


class SupportAwareCpa(FakeCpa):
    """The fact judge passes the title only when the writer's support line is in its prompt (the case the line exists for);
    every other call is FakeCpa's."""

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, **kw):
        if not (is_judge(call_id) and "-pair" not in call_id):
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


def test_no_claim_means_no_line(tmp_path):
    cpa = FakeCpa([])
    ctx = _ctx(tmp_path, cpa)
    _track, lines, _srt = step6_title.title_inputs(ctx, ["李豆沙"])
    plain = step6_title.title_judge(ctx, "title-judge-a", lines, TITLE, ["", ""], [])
    assert plain["exaggeration_support"] == ""


def test_an_old_receipt_without_the_field_reads_as_no_line(tmp_path):
    ctx = _ctx(tmp_path, FakeCpa([]))
    _old_receipt(ctx)
    receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt
    assert receipt is not None and title_acceptance.support_of_receipt(receipt, TITLE) == ""


def test_current_title_reuses_the_receipts_support_line(tmp_path):
    ctx = _ctx(tmp_path, SupportAwareCpa([]))
    _first_pass(ctx)
    out = step6_title.title_current(ctx, [])
    assert not isinstance(out, StepOutcome), (out.reason, out.note)
    judge = title_acceptance.load_receipt(ctx.clip_dir).receipt["judge"]
    assert judge["overall"] == "PASS" and judge["exaggeration_support"] == SUPPORT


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


def test_every_title_judge_call_passes_a_line():
    """Every call hands the fact judge a line (`exaggeration_support=`): the candidate's, or for a re-judge the receipt's.
    A re-judge point added later that forgets it fails here."""
    calls = _title_judge_calls()
    assert len(calls) >= 4, [(f, n) for f, n, _c in calls]       # step 6 (candidates, online recheck, title_current), the reviewer retitle, the blocks
    for name, line, call in calls:
        keywords = {k.arg for k in call.keywords}
        assert "exaggeration_support" in keywords, f"{name}:{line} judges a title without the receipt's support line"


def test_the_fact_judges_prompt_is_built_only_inside_title_judge():
    users = sorted(str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if "title_authority.judge_prompt(" in p.read_text(encoding="utf-8"))
    assert users == ["manual_lane/step6_title.py"], users
