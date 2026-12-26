"""The lookup of the circle references the subtitles and persona.md do not explain (circle_context.look_up, asked by
references.py for the subtitle lane).  Every case runs on fakes: no model, no network.  The title chain itself looks up
nothing; its last two cases here are the revision rules of step 6."""

from __future__ import annotations

import json

import pytest
from fakes import FakeCpa, FakeRemote, FakeSearch, context_answer, make_ctx, srt

from src.autoslice.manual_lane import circle_context as cc
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.lane_rules import RULES_FILE
from src.autoslice.manual_lane.runner import StepOutcome

TERM = "某某联盟"
URL = "https://wiki.example.org/union"
OTHER_URL = "https://news.example.net/post/1"
NOTE = "某某联盟是几位主播在近期组成的企划，花礼发起。"
ROWS = [{"title": "联盟简介", "url": URL, "snippet": "几位主播组成的企划"},
        {"title": "相关报道", "url": OTHER_URL, "snippet": "x" * 400}]
NUMBERED = {1: "1 句子1", 2: "2 某某联盟又开会了", 3: "3 句子3"}


def _cand(body, on_stage=("李豆沙",)):
    return {"title_body": body, "on_stage": list(on_stage), "punchline_person": "她越长大越讨厌看那种有规矩的",
            "swap_check": {"holds_with_other_host": False, "reason": "换主播不成立"}}


def _answer(*cands):
    return json.dumps({"candidates": list(cands), "recommended": 0, "cover_lines": ["破防了", "半分钟就崩"]},
                      ensure_ascii=False)


def _item(term=TERM, cue=2):
    return cc.TermContext(term=term, cues=[cue], why="笑点靠它才看得懂", queries=[], status="", note="", sources=[], reason="")


def _found(sources=(URL,)):
    return lambda prompt: context_answer(prompt, {TERM: (NOTE, sources)})


def _look(tmp_path, *, search=None, context=None, lookup=True, terms=None):
    """`look_up` of one reference (or `terms`) on the fake host: (ctx, cpa, the terms as looked up, the model calls)."""
    cpa = FakeCpa([], context=context)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    if lookup:
        ctx.adapters.lookup = search if search is not None else FakeSearch()
    items = terms if terms is not None else [_item()]
    calls: list = []
    cc.look_up(ctx, items, NUMBERED, calls)
    return ctx, cpa, items, calls


# ----- found: the notes, their sources and the sentences the model saw -------------------------------------------
def test_a_found_reference_is_recorded_with_its_sources_and_the_sentences_around_the_cue(tmp_path):
    search = FakeSearch(configured=True, default=ROWS)
    _ctx, cpa, [term], calls = _look(tmp_path, search=search, context=_found())

    assert search.calls == [(f"{TERM} 李豆沙", 8), (f"{TERM} 虚拟主播", 8), *[(f"{TERM} 别名 虚拟UP主", 8)] * 2]   # asked once more: no result shows its letters
    assert term["status"] == "FOUND" and term["note"] == NOTE and term["sources"] == [URL] and term["reason"] == ""
    assert (term["term"], term["cues"], term["why"]) == (TERM, [2], "笑点靠它才看得懂")
    assert [q["query"] for q in term["queries"] if "layer" not in q] == [f"{TERM} 李豆沙", f"{TERM} 虚拟主播", f"{TERM} 别名 虚拟UP主"]
    assert [q["query"] for q in term["queries"] if q.get("layer") == "bilibili"] == [TERM, f"{TERM} 李豆沙"]   # Bilibili's own search too
    assert [h["url"] for h in term["queries"][0]["results"]] == [URL, OTHER_URL]
    assert len(term["queries"][0]["results"][1]["snippet"]) == 300 and term["queries"][0]["error"] == ""

    asked = cpa.prompts[cpa.calls.index("title-context")]               # the model sees the sentences around the cue
    assert "句子1" in asked and "句子3" in asked and URL in asked
    assert [c["call_id"] for c in calls] == ["title-context"]


@pytest.mark.parametrize("route", ["default", "general", "pure-gemini"])
def test_the_model_is_asked_in_the_registered_tier_for_its_purpose(tmp_path, monkeypatch, route):
    monkeypatch.setenv("MANUAL_LANE_RULES", str(RULES_FILE))
    if route == "default":
        monkeypatch.delenv("MANUAL_LANE_TITLE_PURE_GEMINI", raising=False)
    else:
        monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1" if route == "pure-gemini" else "0")
    registered = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    pure_gemini = registered["title_pipeline"]["pure_gemini"] if route == "default" else route == "pure-gemini"
    if pure_gemini:
        expected_effort = registered["title_pipeline"]["gemini_models"][cc.PURPOSE]["effort"]
    else:
        expected_effort = registered["effort"]["purposes"][cc.PURPOSE]["effort"]
    _, _, _, calls = _look(tmp_path, search=FakeSearch(configured=True, default=ROWS), context=_found())
    event = next(c for c in calls if c["call_id"] == "title-context")
    assert event["purpose"] == cc.PURPOSE
    assert event["effort"] == expected_effort


# ----- the sources must be among the results ---------------------------------------------------------------------
def test_a_source_that_is_not_among_the_results_is_dropped_and_the_reference_is_not_found(tmp_path):
    _, _, [term], _ = _look(tmp_path, search=FakeSearch(configured=True, default=ROWS),
                            context=_found(("https://invented.example.com/x",)))
    assert term["status"] == "NOT_FOUND" and term["sources"] == [] and term["note"] == ""


def test_only_the_sources_among_the_results_are_kept(tmp_path):
    _, _, [term], _ = _look(tmp_path, search=FakeSearch(configured=True, default=ROWS),
                            context=_found((URL, "https://invented.example.com/x", URL)))
    assert term["status"] == "FOUND" and term["sources"] == [URL]


def test_a_model_that_finds_nothing_explains_why_not(tmp_path):
    _, _, [term], _ = _look(tmp_path, search=FakeSearch(configured=True, default=ROWS))
    assert term["status"] == "NOT_FOUND" and term["reason"] == "结果没有说到它"
    assert cc._outcome(term) == "未查清（结果没有说到它）"


def test_a_search_that_returns_nothing_is_not_found_and_asks_no_model(tmp_path):
    _, cpa, [term], calls = _look(tmp_path, search=FakeSearch(configured=True))
    assert term["status"] == "NOT_FOUND" and "title-context" not in cpa.calls and calls == []
    assert cc._outcome(term) == "未查清（检索没有返回结果）"


# ----- unconfigured, failed ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("lookup", [True, False], ids=["fake-unconfigured", "adapter-not-set"])
def test_an_unconfigured_search_is_recorded_on_the_term(tmp_path, lookup):
    search = FakeSearch()
    _, cpa, [term], _ = _look(tmp_path, search=search, lookup=lookup)
    assert term["status"] == "UNCONFIGURED"
    assert "title-context" not in cpa.calls and search.calls == []
    assert cc._outcome(term) == "未检索（未配置检索入口）"


def test_a_search_that_raises_is_recorded_on_the_term(tmp_path):
    search = FakeSearch(configured=True, raises=OSError("network down"))
    _, cpa, [term], _ = _look(tmp_path, search=search)
    assert term["status"] == "FAILED" and "OSError: network down" in term["reason"]
    assert [q["error"] for q in term["queries"] if "layer" not in q] == ["OSError: network down"] * 3
    assert "title-context" not in cpa.calls
    assert cc._outcome(term).startswith("检索失败（OSError: network down")


def test_one_failed_term_does_not_stop_the_others(tmp_path):
    class Flaky(FakeSearch):
        def web(self, query, *, limit=5):
            if query.startswith("坏"):
                raise OSError("boom")
            return super().web(query, limit=limit)

    _, _, terms, _ = _look(tmp_path, search=Flaky(configured=True, default=ROWS), context=_found(),
                           terms=[_item("坏词", 1), _item()])
    assert [t["status"] for t in terms] == ["FAILED", "FOUND"]


def test_a_failed_model_call_is_recorded_on_the_term(tmp_path):
    _, cpa, [term], _ = _look(tmp_path, search=FakeSearch(configured=True, default=ROWS), context=lambda prompt: None)
    assert term["status"] == "FAILED" and "CPA_HTTP_ERROR" in term["reason"]
    assert cc._outcome(term).startswith("检索失败（")


def test_an_answer_outside_the_contract_is_asked_again_then_failed(tmp_path):
    _, cpa, [term], _ = _look(tmp_path, search=FakeSearch(configured=True, default=ROWS),
                              context=json.dumps([{"term": "别的词", "found": False}]))
    assert term["status"] == "FAILED"
    assert len([c for c in cpa.calls if c.startswith("title-context")]) == 10        # CPA_TEXT_TRIES


# ----- step 6's revisions -----------------------------------------------------------------------------------------
def test_a_revision_of_a_published_clip_is_titled_as_it_is_online(tmp_path):
    """Step 6 of a successor made by `revise`: the rounds run (the cover lines come from them), the title stays."""
    cpa = FakeCpa([_answer(_cand("她半分钟后真的破防了")), _answer(_cand("她半分钟后真的破防了"))])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    before = tmp_path / "clips" / "published"
    (before / "upload").mkdir(parents=True)
    (before / "upload/online.json").write_text('{"bvid": "BV1", "title": "【李豆沙】线上的标题"}', encoding="utf-8")
    ctx.state.data["revised_from"] = {"cid": "published", "reason": "字幕", "at": "t"}
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    title, cover_lines, process, _calls, _path = picked
    assert title == "【李豆沙】线上的标题" and cover_lines == ["破防了", "半分钟就崩"]
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8") == "【李豆沙】线上的标题\n"
    assert any(line.startswith("修订沿用线上标题：【李豆沙】线上的标题") for line in process)


def test_a_revision_the_owner_asked_to_retitle_takes_the_new_pick(tmp_path, monkeypatch):
    """Owner (the 撒娇 was not in the title): his request to retitle lets the revision drop the online title."""
    from src.autoslice.manual_lane import title_verdicts

    cpa = FakeCpa([_answer(_cand("她半分钟后真的破防了")), _answer(_cand("她半分钟后真的破防了"))])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    before = tmp_path / "clips" / "published"
    (before / "upload").mkdir(parents=True)
    (before / "upload/online.json").write_text('{"bvid": "BV1", "title": "【李豆沙】线上的标题"}', encoding="utf-8")
    ctx.state.data["revised_from"] = {"cid": "published", "reason": "标题", "at": "t"}
    loaded = title_verdicts.load_verdicts()
    asked = {"evidence": "“标题没体现看点”", "main_line": "她讲改ID，后段撒娇", "punchline": "我可听kmx的啦"}
    monkeypatch.setattr(type(loaded), "retitle", lambda self, cid: asked)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    title, _lines, process, _calls, _path = picked
    assert title != "【李豆沙】线上的标题" and "破防" in title
    assert any(line.startswith(f"频道主要求换标题（原话：{asked['evidence']}）") for line in process)
    # the title rounds are written from what he says the draw is, not from the model's own reading of the clip
    assert all("我可听kmx的啦" in p and "她讲改ID，后段撒娇" in p for p in cpa.title_prompts)
    stored = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["understanding"]["merged"]
    assert (stored["main_line"], stored["punchline"]) == ("她讲改ID，后段撒娇", "我可听kmx的啦")
