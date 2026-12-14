"""REQUIREMENTS §8 (H31/H32/QA-03, H104): one logical CPA call makes at most CPA_TEXT_TRIES (10) HTTP requests in all.

The provider's own tries (no reply, 429, 5xx: `attempts` in the answer) and the re-asks of an answer outside the
caller's contract (`accepts`) share that one budget; a rerun does not give it back.  Before, `_ask_cpa_model` re-asked
10 times and every re-ask carried up to 10 provider tries, so a call could make about 100 requests.

No ssh, no network: a fake adapter answers, and honours the `tries` it is given as cpa_text.py does.
"""
from __future__ import annotations

from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import step_io
from src.autoslice.manual_lane.adapters import CPA_TEXT_TRIES


class _Cpa:
    """Every ask is answered whole but outside the contract, after `script[i]` provider requests (cycled)."""

    def __init__(self, script):
        self.script = list(script)
        self.asks: list[tuple[str, int]] = []      # (call id, requests made)

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None, source=None):
        wanted = self.script[len(self.asks) % len(self.script)]
        made = min(wanted, tries if tries is not None else CPA_TEXT_TRIES)
        self.asks.append((call_id, made))
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1, "attempts": made,
                "response_text": '{"ok": false}', "stderr_tail": ""}

    @property
    def requests(self) -> int:
        return sum(n for _, n in self.asks)


def _refuse(_value):
    return "CPA_ANSWER_OUTSIDE_CONTRACT (test)"


def _run(tmp_path, script, *, rejected_before=0):
    cpa = _Cpa(script)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    cpa_dir = ctx.clip_dir / "cpa"
    cpa_dir.mkdir(parents=True, exist_ok=True)
    for n in range(1, rejected_before + 1):
        (cpa_dir / f"c1.rejected-{n}.completion.txt").write_text("{}", encoding="utf-8")
    record = step_io._ask_cpa(ctx, "c1", "give me json", accepts=_refuse)
    return cpa, record


def test_content_that_never_fits_the_contract_stops_at_ten_requests(tmp_path):
    """Each ask costs two provider requests (one no-reply, then the answer): ten re-asks used to mean twenty."""
    cpa, record = _run(tmp_path, [2])
    assert cpa.requests == CPA_TEXT_TRIES, cpa.asks
    assert record["rc"] != 0 and record["requests"] == CPA_TEXT_TRIES


def test_no_reply_alternating_with_off_contract_answers_stops_at_ten_requests(tmp_path):
    """A long run of no-reply tries, then a bad answer, then a lone bad answer, ...: still ten in all."""
    cpa, record = _run(tmp_path, [4, 1])
    assert cpa.requests == CPA_TEXT_TRIES, cpa.asks
    assert record["requests"] == CPA_TEXT_TRIES


def test_the_last_ask_is_given_only_what_is_left(tmp_path):
    """The provider is told how many tries remain (`tries`), not the full ten."""
    cpa, _ = _run(tmp_path, [3])
    assert [n for _, n in cpa.asks] == [3, 3, 3, 1]


def test_a_rerun_does_not_give_the_budget_back(tmp_path):
    """Seven answers turned down by earlier runs are on disk: only three requests are left this time."""
    cpa, record = _run(tmp_path, [1], rejected_before=7)
    assert cpa.requests == CPA_TEXT_TRIES - 7, cpa.asks
    assert record["rc"] != 0


def test_a_budget_spent_on_off_contract_answers_asks_nothing_and_does_not_move_to_the_fallback(tmp_path):
    """Ten answers already turned down and no run ever went to the fallback model (an answer outside the contract is not a
    failure to answer): this run asks nothing at all."""
    cpa, record = _run(tmp_path, [1], rejected_before=CPA_TEXT_TRIES)
    assert cpa.asks == [] and record["rc"] != 0
    assert "10 of the 10 requests" in record["stderr_tail"]
