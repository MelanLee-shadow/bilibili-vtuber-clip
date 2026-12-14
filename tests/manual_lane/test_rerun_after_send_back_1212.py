"""A step sent back or run again never stops only because an earlier attempt spent the request budget (h1212-v3-finish-2).

12-12 replay: in five of twelve runs the first pass of step 6 read the clip only on the fallback model (title-read-1's
first model answered ten times with a value left out), the review sent the pair back, and step 6's rerun stopped in 0 s
on CPA_ANSWER_BUDGET_SPENT without reusing the reading it had accepted.  The budget belongs to one question (the exact
prompt, cpa_ledger): the same question reuses its accepted answer, a changed one is asked afresh within its own budget.

Offline fakes only: no network, no SSH, no paid API calls."""
from __future__ import annotations

import json

from fakes import READING, make_ctx
from test_pipeline_fake_e2e import ScriptedCpa, _fake_fmr, _remote

from src.autoslice.manual_lane import step_io
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.adapters import CPA_TEXT_TRIES
from src.autoslice.manual_lane.cpa_ledger import LEFT_OUT_STREAK
from src.autoslice.manual_lane.runner import run_clip
from src.autoslice.manual_lane.stages import STEPS

LEFT_OUT = '{"main_line": "李豆沙讲了她的主线", "landings": [], "topic_cues":,"answer_cues":}'   # not whole
def _title(body, cover):
    return json.dumps({"candidates": [{"title": f"【李豆沙】{body}", "on_stage": ["李豆沙"], "punchline_person": "她破防了",
                                       "swap_check": {"holds_with_other_host": False, "reason": "测试"}}],
                       "recommended": 0, "cover_lines": cover}, ensure_ascii=False)


FIRST, AGAIN = _title("半分钟后她破防了", ["破防了", "半分钟就崩"]), _title("她半分钟就破防了", ["破防了", "撑了半分钟"])
OBJECTION = {"kind": "事实", "why": "第 2 句说的是另一件事，标题写反了"}


def _review(objection=None, subtitles=()):
    return json.dumps({"verdict": "PASS" if objection is None else "FAIL", "findings": [], "holds": [],
                       "doubt_decisions": [], "rechoose": [], "review_md": "复审",
                       "fixes": {"subtitles": list(subtitles), "title": None, "tags": None,
                                 **({"title_cover": objection} if objection else {})}}, ensure_ascii=False)


class _FirstModelLeavesValuesOut(ScriptedCpa):
    """title-read-1 on the first model it is asked on answers with a value left out, every time; any other model reads."""

    def __init__(self, answers):
        super().__init__(answers)
        self.reads: list[str] = []          # the model of each title-read-1 request

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None,
            json_object=False, cache_key=None):
        if call_id.startswith("title-read-1"):
            self.reads.append(model)
            text = LEFT_OUT if model == self.reads[0] else READING
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                    "response_text": text, "stderr_tail": ""}
        return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort, remote_dir=remote_dir,
                           tries=tries, max_output_tokens=max_output_tokens, json_object=json_object, cache_key=cache_key)


def _run(tmp_path, monkeypatch, reviews):
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")
    monkeypatch.setattr(sp, "_fmr", _fake_fmr)
    monkeypatch.setattr(sp, "description_text", lambda t, p=None: "简介")
    cpa = _FirstModelLeavesValuesOut({"boundary": json.dumps({"verdict": "ACCEPT", "start_cue": 6, "end_cue": 40,
                                                              "reason": "完整"}),
                                      "title": [FIRST, FIRST, AGAIN, AGAIN, AGAIN], "review": list(reviews)})
    ctx = make_ctx(tmp_path, remote=_remote(), cpa=cpa)
    return ctx, cpa, run_clip(ctx, STEPS)


def test_a_pair_sent_back_after_the_read_budget_was_spent_reuses_the_accepted_read_and_reaches_step_9(tmp_path, monkeypatch):
    ctx, cpa, report = _run(tmp_path, monkeypatch, [_review(OBJECTION), _review()])
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert "title_cover" in report.rewinds and cpa.calls.count("review") == 2       # sent back once, read again
    first, fallback = cpa.reads[0], step_io.fallback_chain(cpa.reads[0])[0]
    # the first pass asked the first model twice (two answers with a value left out in a row) and read on the fallback; the
    # rerun asked nothing new
    assert cpa.reads == [first] * LEFT_OUT_STREAK + [fallback]
    assert ctx.state.data["cover_retry"]["review_sent_back"] is True


def test_a_pair_sent_back_with_changed_subtitles_asks_the_new_question_afresh_and_reaches_step_9(tmp_path, monkeypatch):
    changed = [{"cue_id": 2, "text": "改后的句子"}]
    ctx, cpa, report = _run(tmp_path, monkeypatch, [_review(OBJECTION, subtitles=changed), _review()])
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    first, fallback = cpa.reads[0], step_io.fallback_chain(cpa.reads[0])[0]
    # a new question has its own count: two more on the first model, then the fallback once more
    assert cpa.reads == ([first] * LEFT_OUT_STREAK + [fallback]) * 2
    assert "改后的句子" in (ctx.clip_dir / "cpa/title-read-1.prompt.txt").read_text(encoding="utf-8")


def test_the_same_question_asked_again_gets_no_new_budget_and_a_refusal_kept_before_counts_against_every_question(tmp_path):
    """The budget of one question is not given back by a rerun (44-models §4); a refusal written before refusals named
    their question counts against any question, as it did."""
    class _Outside:
        def __init__(self):
            self.asks = 0

        def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None, source=None):
            self.asks += 1
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1, "attempts": 1,
                    "response_text": '{"ok": false}', "stderr_tail": ""}

    from fakes import FakeRemote
    cpa = _Outside()
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    refuse = lambda _v: "CPA_ANSWER_OUTSIDE_CONTRACT (test)"
    assert step_io._ask_cpa(ctx, "c1", "question A", accepts=refuse)["rc"] != 0 and cpa.asks == CPA_TEXT_TRIES
    assert step_io._ask_cpa(ctx, "c1", "question A", accepts=refuse)["rc"] != 0 and cpa.asks == CPA_TEXT_TRIES
    assert step_io._ask_cpa(ctx, "c1", "question B", accepts=refuse)["rc"] != 0 and cpa.asks == 2 * CPA_TEXT_TRIES
    old = ctx.clip_dir / "cpa/c2.rejected-1.completion.txt"
    old.write_text("{}", encoding="utf-8")
    (ctx.clip_dir / "cpa/c2.rejected-2.completion.txt").write_text("{}", encoding="utf-8")
    (ctx.clip_dir / "cpa/c2.rejected-2.asked.json").write_text('{"question": "ab', encoding="utf-8")   # cut by a kill
    step_io._ask_cpa(ctx, "c2", "question C", accepts=refuse)
    assert cpa.asks == 3 * CPA_TEXT_TRIES - 2          # both count against every question; neither raises


def test_step_3_archiving_a_trace_of_another_input_takes_each_refusal_with_the_record_of_its_question(tmp_path):
    """step3_refused.archive renames the refusals of a trace of another input to `.stale-N`; the record of the question
    each answered goes with it, so it is never paired with a later refusal that reuses the number."""
    import json as _json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import cpa_ledger, step3_refused

    cpa = tmp_path / "clip/cpa"
    cpa.mkdir(parents=True)
    trace = tmp_path / "clip/subs/agent-trace.json"
    trace.parent.mkdir(parents=True)
    trace.write_text(_json.dumps({"input_sha256": "old"}), encoding="utf-8")
    refused = cpa / "agent-001.rejected-1.completion.txt"
    refused.write_text("{}", encoding="utf-8")
    cpa_ledger.keep(refused, "the old question", "CPA_ANSWER_OUTSIDE_CONTRACT (test)")
    agent = SimpleNamespace(path=trace, identity="new", tag="", ctx=SimpleNamespace(clip_dir=tmp_path / "clip"),
                            save=lambda: None)
    step3_refused.archive(agent)
    assert sorted(p.name for p in cpa.iterdir()) == ["agent-001.stale-1.rejected-1.asked.json",
                                                     "agent-001.stale-1.rejected-1.completion.txt"]


def test_a_question_moves_on_when_its_last_refusal_was_not_whole_as_the_first_run_did(tmp_path):
    """The first run moves to the fallback on its last refusal's kind (step_io._outside_contract); so does the ledger, read
    in the order the refusals were made (10 after 9), whatever came before; a refusal kept before the ledger never moves on."""
    from src.autoslice.manual_lane import cpa_ledger

    cpa = tmp_path / "cpa"
    cpa.mkdir()
    for n in range(1, 11):
        path = cpa / f"c.rejected-{n}.completion.txt"
        path.write_text("{}", encoding="utf-8")
        cpa_ledger.keep(path, "Q", "CPA_ANSWER_OUTSIDE_CONTRACT (x)" if n in (1, 9) else "CPA_ANSWER_INCOMPLETE (cut)")
    assert cpa_ledger.spent(cpa, "c", "Q") == (10, 10, True)
    assert cpa_ledger.spent(cpa, "c", "other") == (10, 0, False)
    (cpa / "c.rejected-11.completion.txt").write_text("{}", encoding="utf-8")       # kept before the ledger
    assert cpa_ledger.spent(cpa, "c", "Q") == (11, 11, False)


def test_a_rerun_of_a_question_that_moved_on_reuses_the_fallback_answer_without_asking_the_first_model_again(tmp_path, monkeypatch):
    """D6 (12-12 replay 1587650): the first pass kept nine refusals that were not whole for ten requests (one request was
    tried twice inside the provider), moved on, and the fallback answered; the rerun asked the first model once more (183 s
    of an empty answer) before reusing that answer.  A question that moved on, whose fallback answer is cached, asks the
    first model nothing; a question that never moved on still probes it first (test_gateway_fallback, step 2)."""
    from fakes import FakeRemote

    class _CutOnFirst:
        def __init__(self):
            self.models: list[str] = []

        def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None, source=None):
            self.models.append(model)
            first = model == self.models[0]
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                    "attempts": 2 if len(self.models) == 1 else 1,
                    "response_text": '{"main_line": "x", "landings":' if first else '{"main_line": "fallback"}', "stderr_tail": ""}

    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")
    cpa = _CutOnFirst()
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    rec = step_io._ask_cpa(ctx, "title-read-1", "Q", purpose="title-read")
    first, fallback = cpa.models[0], step_io.fallback_chain(cpa.models[0])[0]
    assert cpa.models == [first] * 9 + [fallback] and rec["model"] == fallback      # ten requests, nine refusals, moved on
    again = step_io._ask_cpa(ctx, "title-read-1", "Q", purpose="title-read")
    assert cpa.models == [first] * 9 + [fallback], "the rerun asked a model again"
    assert again["response_text"] == '{"main_line": "fallback"}' and again.get("cached") is True
