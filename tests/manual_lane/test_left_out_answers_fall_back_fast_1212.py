"""A model that answers twice in a row with a key and no value is not asked a third time: the fallback is (h1212-neon-incomplete-fast).

12-12: title-read-1 on gemini-4-neon answered `"topic_cues":,"answer_cues":}` ten times per clip (6-11 minutes) before the
fallback model answered.  The answer is whole and the same each time, so asking again spends the budget for nothing.
A cut answer or a good one between them starts the count again.  Offline fakes only."""
from __future__ import annotations

import pytest
from fakes import FakeRemote, make_ctx


@pytest.fixture(autouse=True)
def _pure_gemini_neon_chain(monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")

from src.autoslice.manual_lane import cpa_ledger, step_io
from src.autoslice.manual_lane.adapters import CPA_TEXT_TRIES

LEFT_OUT = '{"main_line": "x", "landings": [{"cues":, "why": "y"}], "topic_cues":,"answer_cues":}'
CUT = '{"main_line": "x", "landings":'
GOOD = '{"main_line": "x", "landings": []}'


class _Scripted:
    """The main model answers from `script` in turn (then keeps leaving a value out); any other model answers well."""

    def __init__(self, script):
        self.script, self.models, self.main = list(script), [], step_io._cpa_settings_of("title-merge")[0]

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None, source=None):
        self.models.append(model)
        if model == self.main:
            text = self.script.pop(0) if self.script else LEFT_OUT
        else:
            text = GOOD
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1, "attempts": 1,
                "response_text": text, "stderr_tail": ""}


def _ask(tmp_path, script, call_id="title-read-1"):
    cpa = _Scripted(script)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    return ctx, cpa, step_io._ask_cpa(ctx, call_id, "Q", purpose="title-merge")


def test_two_answers_with_a_value_left_out_in_a_row_send_the_third_request_to_the_fallback(tmp_path):
    ctx, cpa, record = _ask(tmp_path, [LEFT_OUT, LEFT_OUT, LEFT_OUT])
    first, fallback = cpa.main, step_io.fallback_chain(cpa.main)[0]
    assert cpa.models == [first, first, fallback] and record["model"] == fallback
    assert [r["reason"].split(" (")[0] for r in record["rejected_answers"]] == ["CPA_ANSWER_INCOMPLETE"] * 2


def test_an_answer_cut_between_two_left_out_ones_keeps_the_model(tmp_path):
    _, cpa, record = _ask(tmp_path, [LEFT_OUT, CUT, LEFT_OUT, GOOD])
    assert set(cpa.models) == {cpa.main} and len(cpa.models) == 4 and record["model"] == cpa.main


def test_a_good_answer_after_one_left_out_stays_on_the_model(tmp_path):
    _, cpa, record = _ask(tmp_path, [LEFT_OUT, GOOD])
    assert cpa.models == [cpa.main] * 2 and record["model"] == cpa.main and "fallback_from" not in record


def test_a_cut_answer_alone_is_still_asked_again_to_the_end_of_the_budget(tmp_path):
    _, cpa, _ = _ask(tmp_path, [CUT] * CPA_TEXT_TRIES)
    assert cpa.models == [cpa.main] * CPA_TEXT_TRIES + [step_io.fallback_chain(cpa.main)[0]]


def test_a_rerun_counts_the_left_out_answers_earlier_runs_kept(tmp_path):
    """A new process does not ask the model a third time either: the two refusals on disk are the count."""
    cpa = _Scripted([])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "cpa").mkdir(parents=True, exist_ok=True)
    for n in (1, 2):
        path = ctx.clip_dir / f"cpa/title-read-1.rejected-{n}.completion.txt"
        path.write_text(LEFT_OUT, encoding="utf-8")
        cpa_ledger.keep(path, "Q", f"{cpa_ledger.LEFT_OUT}: x)")
    assert cpa_ledger.left_out_streak(ctx.clip_dir / "cpa", "title-read-1", "Q") == 2
    assert cpa_ledger.left_out_streak(ctx.clip_dir / "cpa", "title-read-1", "another question") == 0
    record = step_io._ask_cpa(ctx, "title-read-1", "Q", purpose="title-merge")
    assert cpa.models == [step_io.fallback_chain(cpa.main)[0]] and record["model"] == cpa.models[0]     # the main model is not asked
