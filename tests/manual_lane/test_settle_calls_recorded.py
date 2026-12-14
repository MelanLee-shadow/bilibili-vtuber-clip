"""Every model call step 3's end-of-clip pronoun settlement makes is in `outcome.cpa`, so the cost summary sees it
(acceptance finding the pronoun gender lookup was in the journal and cpa/*.txt only)."""

from __future__ import annotations

from test_entity_lookup import NEW, ROWS as GENDER_ROWS, Web
from test_entity_settle import ScriptCpa, clip
from fakes import FakeRemote  # noqa: F401

from src.autoslice.knowledge_graph import Graph
from src.autoslice.manual_lane import cost_summary as cost
from src.autoslice.manual_lane import entity_lookup as el
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import subtitle_track as st
from src.autoslice.manual_lane import writing_canon
from src.autoslice.manual_lane.runner import StepOutcome

GENDER = {"about": True, "gender": "F", "source": 1, "quote": "某某是一位女性虚拟主播", "why": "资料"}


def model(prompt):
    if "查证：这个名字" in prompt:
        return GENDER
    return NEW


def run_step3(tmp_path):
    rows = ["某某来了，他笑了", "今天天气真不错"]
    cpa = ScriptCpa(model)
    ctx = clip(tmp_path, rows, cpa, speaker=False)
    ctx.adapters.lookup = Web(GENDER_ROWS)
    outcome = es.settle_step3(ctx, StepOutcome(True), imported=None, graph=Graph([], []), lookup=el.make(ctx))
    return ctx, cpa, outcome


def _final_texts(ctx):
    raw = (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    return [writing_canon.join_lines(str(c["text"])) for c in st.parse_blocks(raw)]


def test_the_lookups_of_pronoun_settlement_are_in_outcome_cpa_with_their_purpose(tmp_path):
    ctx, _cpa, outcome = run_step3(tmp_path)
    assert outcome.ok and _final_texts(ctx) == ["某某来了，她笑了", "今天天气真不错"]
    ids = [str(c["call_id"]) for c in outcome.cpa]
    assert any(i.startswith("entity-settle-lookup-") for i in ids), ids
    assert {c["purpose"] for c in outcome.cpa} == {es.PURPOSE}
    calls = [cost._call(cost.Evidence(c, "subtitles", "2026-12-05", f"subtitles/cpa/{n}", "subtitles"), "2026-12-05")
             for n, c in enumerate(outcome.cpa)]
    assert [c.purpose for c in calls] == [es.PURPOSE] * len(ids)


def test_guard_the_calls_that_reached_the_client_are_the_calls_in_outcome_cpa(tmp_path):
    _ctx, cpa, outcome = run_step3(tmp_path)
    assert len(cpa.prompts) == len(outcome.cpa) == 2 and len({c["call_id"] for c in outcome.cpa}) == 2


def test_a_call_made_outside_a_recording_is_an_error_not_a_lost_record(tmp_path):
    import pytest

    ctx = clip(tmp_path, ["他来了"], ScriptCpa(NEW), speaker=False)
    with pytest.raises(RuntimeError, match="outside entity_settle.recording"):
        es.ask(ctx, "entity-settle", "prompt")
