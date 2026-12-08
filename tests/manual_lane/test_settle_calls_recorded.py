"""Every model call step 3's end-of-clip settlement makes is in `outcome.cpa`, so the cost summary sees it (acceptance finding 2010-06-09:
the pronoun gender lookup was in the journal and cpa/*.txt only).  One clip holds a pronoun of a named person (answer + gender lookup)
and a heard noun (answer + spelling search): four calls, and the guard counts the calls that reached the CPA client."""

from __future__ import annotations

from test_entity_lookup import NEW, ROWS as GENDER_ROWS, Web
from test_entity_settle import ScriptCpa, clip
from test_noun_settle import ask_row, answers, final_texts, put
from fakes import FakeRemote  # noqa: F401

from src.autoslice.knowledge_graph import Graph
from src.autoslice.manual_lane import cost_summary as cost
from src.autoslice.manual_lane import entity_lookup as el
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import noun_settle as ns
from src.autoslice.manual_lane.runner import StepOutcome

NOUN_ROWS = [{"title": "【礼墨】直播切片", "url": "https://www.bilibili.com/video/BV1yy", "snippet": "UP主 礼墨 是一位虚拟主播"}]
GENDER = {"about": True, "gender": "F", "source": 1, "quote": "某某是一位女性虚拟主播", "why": "资料"}
SEARCH = {"same": True, "source": 1, "quote": "UP主 礼墨 是一位虚拟主播", "why": "资料"}


def model(prompt):
    if "查证：这个名字" in prompt:
        return GENDER
    if "查证：听到的这个词" in prompt:
        return SEARCH
    return answers(n001={"answer": "name", "name": "礼墨"}) if '"cite"' in prompt else NEW


def run_step3(tmp_path):
    rows = ["某某来了，他笑了", "李默来了"]
    cpa = ScriptCpa(model)
    ctx = clip(tmp_path, rows, cpa, speaker=False)
    ctx.adapters.lookup = Web(GENDER_ROWS + NOUN_ROWS)
    put(ctx, [ask_row(rows[1], "李默")])
    outcome = es.settle_step3(ctx, StepOutcome(True), imported=None, graph=Graph([], []), lookup=el.make(ctx))
    outcome = ns.settle_step3(ctx, outcome, graph=Graph([], []))
    return ctx, cpa, outcome


def test_the_lookups_of_both_settlements_are_in_outcome_cpa_with_their_purpose(tmp_path):
    ctx, cpa, outcome = run_step3(tmp_path)
    assert outcome.ok and final_texts(ctx) == ["某某来了，她笑了", "礼墨来了"]          # both lookups were used
    ids = [str(c["call_id"]) for c in outcome.cpa]
    assert any(i.startswith("entity-settle-lookup-") and "noun" not in i for i in ids), ids      # the gender lookup
    assert any(i.startswith("entity-settle-noun-lookup-") for i in ids), ids                      # the spelling search
    assert {c["purpose"] for c in outcome.cpa} == {es.PURPOSE}
    calls = [cost._call(cost.Evidence(c, "subtitles", "2010-06-09", f"subtitles/cpa/{n}", "subtitles"), "2010-06-09")
             for n, c in enumerate(outcome.cpa)]
    assert [c.purpose for c in calls] == [es.PURPOSE] * len(ids)                                  # the summary files each under its purpose


def test_guard_the_calls_that_reached_the_client_are_the_calls_in_outcome_cpa(tmp_path):
    ctx, cpa, outcome = run_step3(tmp_path)
    assert len(cpa.prompts) == len(outcome.cpa) == 4 and len({c["call_id"] for c in outcome.cpa}) == 4


def test_a_call_made_outside_a_recording_is_an_error_not_a_lost_record(tmp_path):
    import pytest

    ctx, _, _ = run_step3(tmp_path)
    with pytest.raises(RuntimeError, match="outside entity_settle.recording"):
        es.ask(ctx, "entity-settle-stray", "x")


def test_a_failed_call_leaves_the_records_of_the_calls_before_it_on_the_exception(tmp_path):
    import pytest

    ctx, _, _ = run_step3(tmp_path)
    with pytest.raises(es.EntitySettleFailed) as caught, es.recording():
        es.ask(ctx, "entity-settle-first", "p1", purpose=es.PURPOSE, json_object=True)
        raise es.EntitySettleFailed("second failed")
    assert [c["call_id"] for c in caught.value.cpa] == ["entity-settle-first"]
