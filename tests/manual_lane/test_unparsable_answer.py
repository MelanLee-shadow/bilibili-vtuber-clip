"""A title judge's answer that cannot be read as its verdict is no conclusion: never a FAIL (nor a PASS).
`step6_title.title_judge` stops on it as on a judge call that gave no answer (`CPA_CALL_FAILED`), not on
`TITLE_NOT_ACCEPTED`, and sends the requests a normal judgement sends.  A cut answer is still asked again by the
existing mechanism (TASK-35); that is the control that passes with and without this change.

Every text is invented sample text.  Fakes only: no model, no network."""

from __future__ import annotations

import json
import threading
from dataclasses import replace

import pytest
from fakes import JUDGE_PASS, QUALITY_PASS, FakeCpa, FakeRemote, make_ctx, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step6_title, title_authority
from src.autoslice.manual_lane.runner import StepOutcome

CUT_TAIL = '{"named":{"ok":true,"why":"甲说了乙"},"overall":"FAIL","fail_reasons":["丙"],"z_end_turn_review":"'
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
        text = self.script.get(call_id) or (QUALITY_PASS if "-q" in call_id else JUDGE_PASS)
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                "response_text": text, "stderr_tail": ""}


def _judge(tmp_path, cpa):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    calls: list[dict] = []
    return step6_title.title_judge(ctx, "title-judge-x", "1 0:00.00 一句", "【李豆沙】她半分钟后真的破防了",
                                   ["甲", "乙"], calls), calls


def test_a_normal_judgement_sends_the_requests_it_always_did(tmp_path):
    cpa = Scripted()
    judged, calls = _judge(tmp_path, cpa)
    assert not isinstance(judged, StepOutcome) and judged["overall"] == "PASS"
    assert sorted(cpa.ids) == ["title-judge-x-1", "title-judge-x-2", "title-judge-x-q1", "title-judge-x-q2"]
    assert len(calls) == 4


@pytest.mark.parametrize("bad", [CLOSED_BROKEN, PROSE, NO_VERDICT_FIELDS, NOT_AN_OBJECT])
def test_a_fact_judge_answer_that_is_no_verdict_is_a_tool_failure(tmp_path, bad):
    cpa = Scripted({"title-judge-x-1": bad})
    judged, calls = _judge(tmp_path, cpa)
    assert isinstance(judged, StepOutcome) and judged.reason == "CPA_CALL_FAILED", judged
    assert "title-judge-x-1" in judged.note and "读不成判官的结论" in judged.note
    assert sorted(cpa.ids) == ["title-judge-x-1", "title-judge-x-2", "title-judge-x-q1", "title-judge-x-q2"]   # no extra request
    assert {c["call_id"] for c in calls} == {"title-judge-x-1", "title-judge-x-2", "title-judge-x-q1", "title-judge-x-q2"}


@pytest.mark.parametrize("bad", [CLOSED_BROKEN, PROSE, NOT_AN_OBJECT, NO_VERDICT_FIELDS, "{}",
                                 '{"unrelated": "answer"}'])
def test_a_writing_judge_answer_that_is_no_verdict_is_a_tool_failure(tmp_path, bad):
    cpa = Scripted({"title-judge-x-q1": bad})
    judged, _calls = _judge(tmp_path, cpa)
    assert isinstance(judged, StepOutcome) and judged.reason == "CPA_CALL_FAILED", judged
    assert "title-judge-x-q1" in judged.note and "读不成判官的结论" in judged.note
    assert len(cpa.ids) == 4


@pytest.mark.parametrize("key", [*title_authority.QUALITY_OK, "last_clause", "banned", "pronouns", "swap"])
def test_a_partial_writing_answer_is_a_verdict_even_if_its_one_item_is_unjudged(key):
    verdict = title_authority.quality_verdict({key: None})
    assert verdict["overall"] == "FAIL" and verdict["fail_reasons"]


@pytest.mark.parametrize("answer", [{}, {"overall": "FAIL", "fail_reasons": ["原因"]}, {"unrelated": "answer"}])
def test_a_writing_object_without_any_judged_items_is_unreadable(answer):
    with pytest.raises(title_authority.UnreadableVerdict):
        title_authority.quality_verdict(answer)


@pytest.mark.parametrize("writing", [True, False])
def test_invalid_writing_template_stops_before_any_judge_request(tmp_path, monkeypatch, writing):
    method = title_authority.load_title_editorial_method()
    broken = method.quality_template.replace('{"named"', '{"not_named"')
    assert broken != method.quality_template
    monkeypatch.setattr(title_authority, "load_title_editorial_method", lambda: replace(method, quality_template=broken))
    cpa = Scripted()
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    calls: list[dict] = []
    with pytest.raises(title_authority.AuthorityError, match="writing-judge template"):
        step6_title.title_judge(ctx, "title-judge-x", "一句", "【李豆沙】标题", ["封面"], calls, writing=writing)
    assert cpa.ids == [] and calls == []


def test_the_title_stops_on_the_tool_not_answering_never_on_not_accepted(tmp_path):
    answer = json.dumps({"candidates": [{"title_body": "她半分钟后真的破防了", "on_stage": ["李豆沙"], "landing": 1}],
                         "recommended": 0, "cover_lines": ["破防了", "半分钟"]}, ensure_ascii=False)

    class BrokenFactJudge(FakeCpa):
        def _judge_answer(self, call_id):
            return super()._judge_answer(call_id) if "-q" in call_id else CLOSED_BROKEN

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=BrokenFactJudge([answer] * 4))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert isinstance(picked, StepOutcome) and picked.reason == "CPA_CALL_FAILED", (picked.reason, picked.note)


def test_a_cut_answer_is_still_asked_again_by_the_existing_mechanism(tmp_path):
    """Control (passes before this change too): the cut answer is no answer to the existing mechanism (TASK-35); the
    second request is the one that counts, the cut one is not read."""
    cpa = Scripted({"title-judge-x-q1": CUT_TAIL})
    judged, calls = _judge(tmp_path, cpa)
    assert not isinstance(judged, StepOutcome) and judged["overall"] == "PASS"
    assert sorted(cpa.ids) == ["title-judge-x-1", "title-judge-x-2", "title-judge-x-q1", "title-judge-x-q1--reply-2", "title-judge-x-q2"]
