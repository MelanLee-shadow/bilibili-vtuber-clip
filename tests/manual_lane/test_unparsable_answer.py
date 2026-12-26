"""A title judge's answer that cannot be read as its verdict is no conclusion: never a FAIL (nor a PASS).
`step6_title.title_judge` stops on it as on a judge call that gave no answer (`CPA_CALL_FAILED`), not on
`TITLE_NOT_ACCEPTED`, and sends the requests a normal judgement sends.  A cut answer is still asked again by the
existing mechanism (TASK-35); that is the control that passes with and without this change.

Every text is invented sample text.  Fakes only: no model, no network."""

from __future__ import annotations

import json
import threading

import pytest
from fakes import JUDGE_PASS, PAIR_PASS, FakeCpa, FakeRemote, make_ctx, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step6_title
from src.autoslice.manual_lane.runner import StepOutcome

CUT_TAIL = '{"pair":{"division_holds":true,"order_ok":true,"why":"'
CLOSED_BROKEN = '{"title_overall": "FAIL" "title_fail_reasons": ["丙"], "cover_overall": "PASS", "cover_fail_reasons": []}'
PROSE = "这一题我没法判断，请补充材料。"
NO_VERDICT_FIELDS = json.dumps({"overall": "PASS", "fail_reasons": []})
NOT_AN_OBJECT = "[1, 2]"


class Scripted:
    """Answers each request by its id: `script` maps a request id to its text; any other gets the judge's PASS."""

    def __init__(self, script=None):
        self.script = dict(script or {})
        self.ids: list[str] = []
        self._lock = threading.Lock()

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, **_extra):
        with self._lock:
            self.ids.append(call_id)
        text = self.script.get(call_id) or (PAIR_PASS if "-pair" in call_id else JUDGE_PASS)
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                "response_text": text, "stderr_tail": ""}


def _judge(tmp_path, cpa):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    calls: list[dict] = []
    return step6_title.title_judge(ctx, "title-judge-x", "1 0:00.00 一句", "【李豆沙】她半分钟后真的破防了",
                                   ["甲", "乙"], calls, pair=True), calls


def test_a_normal_judgement_sends_the_requests_it_always_did(tmp_path):
    cpa = Scripted()
    judged, calls = _judge(tmp_path, cpa)
    assert not isinstance(judged, StepOutcome) and judged["overall"] == "PASS"
    assert sorted(cpa.ids) == ["title-judge-x-1", "title-judge-x-pair1", "title-judge-x-pair2"]
    assert len(calls) == 3


@pytest.mark.parametrize("bad", [CLOSED_BROKEN, PROSE, NO_VERDICT_FIELDS, NOT_AN_OBJECT])
def test_a_fact_judge_answer_that_is_no_verdict_is_a_tool_failure(tmp_path, bad):
    cpa = Scripted({"title-judge-x-1": bad})
    judged, calls = _judge(tmp_path, cpa)
    assert isinstance(judged, StepOutcome) and judged.reason == "CPA_CALL_FAILED", judged
    assert "title-judge-x-1" in judged.note and "读不成判官的结论" in judged.note
    assert sorted(cpa.ids) == ["title-judge-x-1"]                  # stopped there: no pair judge after no verdict
    assert {c["call_id"] for c in calls} == {"title-judge-x-1"}


@pytest.mark.parametrize("bad", [NO_VERDICT_FIELDS, '{"unrelated": "answer"}', '{"pair": {"division_holds": true}}'])
def test_a_pair_judge_answer_that_is_no_verdict_stops_the_title(tmp_path, bad):
    """A JSON object without both pair answers (a text that is no JSON object is asked again by _ask_cpa first)."""
    cpa = Scripted({"title-judge-x-pair1": bad})
    judged, _calls = _judge(tmp_path, cpa)
    assert isinstance(judged, StepOutcome) and judged.reason == "PAIR_NOT_JUDGED", judged
    assert "title-judge-x-pair1" in judged.note


def test_the_title_stops_on_the_tool_not_answering_never_on_not_accepted(tmp_path):
    from test_title_judges import _answer
    answer = _answer()

    class BrokenFactJudge(FakeCpa):
        def _judge_answer(self, call_id):
            return super()._judge_answer(call_id) if "-pair" in call_id else CLOSED_BROKEN

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=BrokenFactJudge([answer] * 4))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert isinstance(picked, StepOutcome) and picked.reason == "CPA_CALL_FAILED", (picked.reason, picked.note)


def test_a_cut_answer_is_still_asked_again_by_the_existing_mechanism(tmp_path):
    """Control (passes before this change too): the cut answer is no answer to the existing mechanism (TASK-35); the
    second request is the one that counts, the cut one is not read."""
    cpa = Scripted({"title-judge-x-pair1": CUT_TAIL})
    judged, calls = _judge(tmp_path, cpa)
    assert not isinstance(judged, StepOutcome) and judged["overall"] == "PASS"
    assert sorted(cpa.ids) == ["title-judge-x-1", "title-judge-x-pair1", "title-judge-x-pair1--reply-2", "title-judge-x-pair2"]
