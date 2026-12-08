"""Noun settlement: a noun the agents were unsure of is settled once at the end of step 3, by the pronouns' machinery.

What the tests pin: the questions are found by code (the agents' recorded ones, the open name groups, the vote conflicts) and
the same spelling asked twice is one object; the model sees the places masked and writes no spelling; the spelling is a
source's (graph > observed fact > a search quote with a link) and must sound like what was heard; a place with no source keeps
its words and is `open`; only the recorded places change (letter for letter elsewhere); a failed call suspends the clip and
the step 8 gate reads it.  Old code (before noun_settle) has none of this: the pronoun path never looked at a noun.

Synthetic names and rows only.
"""

from __future__ import annotations

import json
from pathlib import Path

from test_entity_lookup import Web
from test_entity_settle import ScriptCpa, clip

from src.autoslice.knowledge_graph import Graph, load_graph
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import playbook_vote
from src.autoslice.manual_lane import knowledge_observe
from src.autoslice.manual_lane import noun_settle as ns
from src.autoslice.manual_lane.runner import StepOutcome

SRC = [{"kind": "owner", "ref": "test", "at": None}]


def graph_of(tmp_path, *nodes) -> Graph:
    root = tmp_path / "g"
    (root / "knowledge").mkdir(parents=True)
    rows = [{"id": f"person:{n['d']}", "kind": n.get("kind", "person"), "names": {"display": n["d"], **({"subtitle": n["s"]} if "s" in n else {})},
             "aliases": n.get("a", []), "summary": "", "status": n.get("status", "accepted"), "sources": SRC} for n in nodes]
    (root / "knowledge/nodes.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (root / "knowledge/edges.jsonl").write_text("", encoding="utf-8")
    return load_graph(root)


def put(ctx, doubts=(), groups=None):
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/doubts.json").write_text(json.dumps(list(doubts), ensure_ascii=False), encoding="utf-8")
    if groups is not None:
        (ctx.clip_dir / "subs/name_consistency.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")


def ask_row(text, surface, final=None, why="听不清", affects=False):
    return {"id": "d001", "final_text": final or text,
            "noun_questions": [{"text": surface, "kind": "person", "why": why, "affects_meaning": affects}]}


def answers(**per_mark):
    """The model's answer: mark id -> the binding fields (answer, node, name)."""
    return {"bindings": [{"id": k, "why": "测试", **({"cite": v["node"].split(":", 1)[1]} if v["answer"] == "node" else {}), **v}
                         for k, v in per_mark.items()]}


def make(tmp_path, rows, answer, *, doubts=(), groups=None, web=None):
    cpa = ScriptCpa(answer)
    ctx = clip(tmp_path, rows, cpa, speaker=False)
    ctx.adapters.lookup = web or Web()
    put(ctx, doubts, groups)
    return ctx, cpa


def run3(ctx, graph):
    return ns.settle_step3(ctx, StepOutcome(True), graph=graph)


def final_texts(ctx):
    from src.autoslice.manual_lane import subtitle_track as st
    return [c["text"] for c in st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))]


# ----- the intake: found by code, merged by spelling --------------------------------------------------------------
def test_questions_come_from_the_agents_the_open_groups_and_the_votes_and_the_same_spelling_is_one_object(tmp_path):
    rows = ["李默来了，李默说话", "安晚回来了", "小轴很好玩"]
    ctx, _ = make(tmp_path, rows, None, doubts=[
        ask_row(rows[0], "李默"), {**ask_row(rows[0], "李默", why="后面也不确定"), "id": "d002"},
        {"id": "d003", "final_text": rows[2], "vote_conflicts": [{"candidates": ["小轴", "小丑"], "repeated": "x"}]}],
        groups={"groups": [{"group": "g01", "spellings": {"安晚": 1}, "table": ["安晚awa"], "reason": "定不下"}], "undecided": ["g01"]})
    nouns, rejected = ns.collect(ctx.clip_dir, rows)
    by = {n.surface: n for n in nouns}
    assert set(by) == {"李默", "安晚", "小轴"} and rejected == []
    assert len(by["李默"].asks) == 2 and [(p.cue, p.start) for p in by["李默"].places] == [(1, 0), (1, 5)]    # one object, two asks, two places
    assert by["安晚"].asks[0]["source"] == ns.NAME_GROUP and by["安晚"].candidates == ["安晚awa"]
    assert by["小轴"].asks[0]["source"] == ns.VOTE and [p.id for n in nouns for p in n.places] == ["n001", "n002", "n003", "n004"]


def test_a_recorded_question_that_breaks_the_form_is_listed_not_dropped_silently(tmp_path):
    rows = ["李默来了"]
    ctx, _ = make(tmp_path, rows, None, doubts=[
        {"id": "d001", "final_text": rows[0], "noun_questions": [{"text": "王五", "kind": "person", "why": "x", "affects_meaning": False},        # not in the sentence
                                                                  {"text": "李默", "kind": "dog", "why": "x", "affects_meaning": False},      # no such kind
                                                                  {"text": "李默", "kind": "person", "why": "x"}]}])      # no affects_meaning
    nouns, rejected = ns.collect(ctx.clip_dir, rows)
    assert nouns == [] and [r["why"] for r in rejected] == ["the text is not a quote of the sentence it was asked on",
                                                             "kind is not one of ('person', 'work', 'term', 'other')",
                                                             "affects_meaning is not true or false"]


def test_a_question_asked_on_a_sentence_only_places_in_that_sentence(tmp_path):
    rows = ["李默来了", "后来李默走了"]
    ctx, _ = make(tmp_path, rows, None, doubts=[ask_row("后来李默走了", "李默")])
    nouns, _ = ns.collect(ctx.clip_dir, rows)
    assert [(p.cue) for p in nouns[0].places] == [2]


def test_the_agents_other_door_is_the_questions_file(tmp_path):
    rows = ["李默来了"]
    ctx, _ = make(tmp_path, rows, None)
    ns.ask(ctx.clip_dir, text="李默", kind="person", why="复核也不确定", by="review", affects_meaning=False)
    nouns, _ = ns.collect(ctx.clip_dir, rows)
    assert nouns[0].asks[0]["by"] == "review"


# ----- the model sees marks and writes no spelling; code writes the source's spelling ---------------------------------
def test_a_graph_node_gives_the_spelling_the_model_never_writes_it(tmp_path):
    rows = ["李默来了，李默说话", "别的句子逐字不变"]
    graph = graph_of(tmp_path, {"d": "礼墨Sumi", "s": "礼墨", "a": ["李默"]})
    ctx, cpa = make(tmp_path / "c", rows, answers(n001={"answer": "node", "node": "person:礼墨Sumi"},
                                                   n002={"answer": "node", "node": "person:礼墨Sumi"}), doubts=[ask_row(rows[0], "李默")])
    # the spelling heard as 李默 sounds like the node's 礼墨 (blurred pinyin li-mo)
    out = run3(ctx, graph)
    assert out.ok and final_texts(ctx) == ["礼墨来了，礼墨说话", "别的句子逐字不变"]
    shown = cpa.prompts[0].split("## 整片字幕")[1].split("## 怎么答")[0]
    assert "〔n001〕来了，〔n002〕说话" in shown and "李默" not in shown
    rec = es.load(ctx.clip_dir)[ns.KEY]
    assert rec["status"] == "settled" and [c["to"] for c in rec["changes"]] == ["礼墨", "礼墨"]
    assert all(b["source"]["basis"] == "graph" and b["source"]["ref"] == "person:礼墨Sumi" for b in rec["bindings"])
    assert rec["questions"] == [] and ns.unsettled(es.load(ctx.clip_dir)) == ""


def test_a_spelling_that_does_not_sound_like_the_heard_one_is_not_written(tmp_path):
    rows = ["李默来了"]
    graph = graph_of(tmp_path, {"d": "王五", "a": ["李默"]})      # 李默 is a nickname of 王五: kept as spoken, not turned into 王五
    ctx, _ = make(tmp_path / "c", rows, answers(n001={"answer": "node", "node": "person:王五"}), doubts=[ask_row(rows[0], "李默")])
    run3(ctx, graph)
    rec = es.load(ctx.clip_dir)[ns.KEY]
    assert final_texts(ctx) == ["李默来了"] and rec["bindings"][0]["state"] == "open" and rec["bindings"][0]["kept"] == ns.KEPT_SOUND
    assert rec["questions"][0]["reasons"] == [ns.KEPT_SOUND]


def test_a_candidate_node_is_no_source_and_unknown_keeps_the_words_open(tmp_path):
    rows = ["李默来了，小轴来了"]
    graph = graph_of(tmp_path, {"d": "礼墨", "status": "candidate"})
    ctx, _ = make(tmp_path / "c", rows, answers(n001={"answer": "node", "node": "person:礼墨"}, n002={"answer": "unknown"}),
                  doubts=[{"id": "d001", "final_text": rows[0], "noun_questions": [
                      {"text": "李默", "kind": "person", "why": "x", "affects_meaning": False},
                      {"text": "小轴", "kind": "person", "why": "x", "affects_meaning": False}]}])
    run3(ctx, graph)
    rec = es.load(ctx.clip_dir)[ns.KEY]
    assert final_texts(ctx) == ["李默来了，小轴来了"] and {b["kept"] for b in rec["bindings"]} == {ns.KEPT_NO_SOURCE, ns.KEPT_UNKNOWN}
    assert any("名词定案待定（open）" in line for line in ns.process_lines(rec))


def test_not_a_noun_is_left_exactly_as_written(tmp_path):
    rows = ["小丑来了"]
    ctx, _ = make(tmp_path, rows, answers(n001={"answer": "not_noun"}), doubts=[ask_row(rows[0], "小丑")])
    run3(ctx, Graph([], []))
    assert final_texts(ctx) == ["小丑来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["state"] == "not_noun"


# ----- a name the graph does not have: observed fact, then a search quote with a link ---------------------------------
ROWS = [{"title": "【礼墨】直播切片", "url": "https://www.bilibili.com/video/BV1xx", "snippet": "UP主 礼墨 是一位虚拟主播"}]


def lookup_answer(prompt):
    return {"same": True, "source": 1, "quote": "UP主 礼墨 是一位虚拟主播", "why": "资料"} if "查证：听到的这个词" in prompt else answers(
        n001={"answer": "name", "name": "礼墨"})


def test_a_search_quote_with_a_link_gives_the_spelling_and_is_kept_as_an_observed_fact(tmp_path):
    rows = ["李默来了"]
    ctx, _ = make(tmp_path, rows, lookup_answer, doubts=[ask_row(rows[0], "李默")], web=Web(ROWS))
    run3(ctx, Graph([], []))
    rec = es.load(ctx.clip_dir)[ns.KEY]
    assert final_texts(ctx) == ["礼墨来了"] and rec["bindings"][0]["source"]["ref"] == "https://www.bilibili.com/video/BV1xx"
    fact = knowledge_observe.fact(ctx.clip_dir.parent.parent, "李默", ns.ATTR)
    assert fact["value"] == "礼墨" and fact["evidence"]["quote"] == "UP主 礼墨 是一位虚拟主播"


def test_a_quote_that_is_not_in_the_row_is_no_source(tmp_path):
    rows = ["李默来了"]
    bad = lambda p: ({"same": True, "source": 1, "quote": "礼墨是女孩", "why": ""} if "查证：听到的这个词" in p else answers(n001={"answer": "name", "name": "礼墨"}))
    ctx, _ = make(tmp_path, rows, bad, doubts=[ask_row(rows[0], "李默")], web=Web(ROWS))
    run3(ctx, Graph([], []))
    assert final_texts(ctx) == ["李默来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["kept"] == ns.KEPT_NO_SOURCE


def test_an_observed_fact_decides_without_searching(tmp_path):
    rows = ["李默来了"]
    ctx, _ = make(tmp_path, rows, answers(n001={"answer": "name", "name": "礼墨"}), doubts=[ask_row(rows[0], "李默")], web=Web(boom=True))
    knowledge_observe.add_fact(ctx.clip_dir.parent.parent, name="李默", attr=ns.ATTR, value="礼墨",
                               evidence={"kind": "search", "ref": "https://x.test/p", "quote": "礼墨"}, witness={"cid": "earlier"})
    run3(ctx, Graph([], []))
    assert final_texts(ctx) == ["礼墨来了"] and ctx.adapters.lookup.asked == []


def test_a_name_in_the_graph_is_bound_to_it_and_two_different_people_is_ambiguous(tmp_path):
    rows = ["李默来了"]
    graph = graph_of(tmp_path, {"d": "礼墨", "a": ["Sumi"]}, {"d": "李默默", "a": ["Sumi"], "status": "candidate"})
    ctx, _ = make(tmp_path / "c", rows, answers(n001={"answer": "name", "name": "Sumi"}), doubts=[ask_row(rows[0], "李默")])
    run3(ctx, graph)
    assert final_texts(ctx) == ["李默来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["kept"] == ns.KEPT_AMBIGUOUS


# ----- only the recorded places change; a failed call suspends; the gate ------------------------------------------------
def test_only_the_asked_places_change_other_equal_text_does_not(tmp_path):
    rows = ["李默来了", "后来李默走了，李默说话"]
    graph = graph_of(tmp_path, {"d": "礼墨"})
    ctx, _ = make(tmp_path / "c", rows, answers(n001={"answer": "node", "node": "person:礼墨"}), doubts=[ask_row(rows[0], "李默")])
    run3(ctx, graph)
    assert final_texts(ctx) == ["礼墨来了", "后来李默走了，李默说话"]      # the question was asked on sentence 1 only


def test_a_sentence_that_would_not_fit_its_lines_keeps_the_words_open(tmp_path):
    rows = ["李默来了"]
    graph = graph_of(tmp_path, {"d": "礼墨"})
    ctx, _ = make(tmp_path / "c", rows, answers(n001={"answer": "node", "node": "person:礼墨"}), doubts=[ask_row(rows[0], "李默")])
    nouns, _ = ns.collect(ctx.clip_dir, rows)
    res = ns.settle(ctx, rows, nouns, graph, fits=lambda cue, text: False)
    assert res.texts == rows and res.record["bindings"][0]["kept"] == ns.KEPT_NO_FIT


def test_no_questions_means_no_call_and_a_settled_record(tmp_path):
    ctx, cpa = make(tmp_path, ["没有问题的一句"], None)
    out = run3(ctx, Graph([], []))
    assert out.ok and cpa.prompts == [] and es.load(ctx.clip_dir)[ns.KEY]["status"] == "settled" and out.process == []


def test_a_failed_call_suspends_the_clip_and_the_gate_says_so(tmp_path):
    rows = ["李默来了"]
    ctx = clip(tmp_path, rows, ScriptCpa(down=True), speaker=False)
    put(ctx, [ask_row(rows[0], "李默")])
    es.save(ctx.clip_dir, {"schema": es.SCHEMA, "version": es.RECORD_VERSION, "status": "settled", "bindings": [], "objects": [], "changes": [], "questions": []})
    out = run3(ctx, Graph([], []))
    assert not out.ok and out.reason == es.SUSPENDED and final_texts(ctx) == ["李默来了"]
    assert es.load(ctx.clip_dir)["status"] == "settled"      # the pronoun record beside it is untouched
    assert "名词定案没有跑成" in es.unsettled(ctx)


def test_an_old_record_without_nouns_passes_the_gate_as_before():
    assert ns.unsettled({"status": "settled"}) == "" and ns.unsettled({"nouns": {"status": "settled"}}) == ""


def test_the_pronoun_record_survives_the_noun_record(tmp_path):
    rows = ["李默来了"]
    ctx, _ = make(tmp_path, rows, answers(n001={"answer": "not_noun"}), doubts=[ask_row(rows[0], "李默")])
    es.save(ctx.clip_dir, {"schema": es.SCHEMA, "status": "settled", "bindings": [{"id": "p001"}], "objects": [], "changes": [], "questions": []})
    run3(ctx, Graph([], []))
    rec = es.load(ctx.clip_dir)
    assert rec["bindings"] == [{"id": "p001"}] and rec[ns.KEY]["status"] == "settled"
    assert Path(ctx.clip_dir / "subs/entity_settle.json").is_file()


# ----- the wiring: the agents' questions reach the record, the hook sits after the pronouns and before the writing table ----
def test_a_decided_doubt_keeps_the_agents_noun_questions():
    from src.autoslice.manual_lane import step3_doubts
    asked = [{"text": "李默", "kind": "person", "why": "x"}]
    doubt = {"id": "d001", "current": "李默来了"}
    decided = {"state": "ADOPT", "final_text": "李默来了", "affects_meaning": False, "source": "CPA", "maintained": False,
               "confidence": "低"}
    assert step3_doubts.decided_doubt(doubt, decided, {"noun_questions": asked})["noun_questions"] == asked
    assert "noun_questions" not in step3_doubts.decided_doubt(doubt, decided, {})      # no question: the row is as it was


def test_step3_settles_nouns_between_the_pronouns_and_the_writing_table(monkeypatch):
    from src.autoslice.manual_lane import step3_subtitles as step
    order: list[str] = []
    monkeypatch.setattr(step, "_step3_decided", lambda ctx: StepOutcome(True))
    monkeypatch.setattr(step, "_chat_product", lambda *a: None)
    monkeypatch.setattr(step, "imported", lambda ctx: None)
    monkeypatch.setattr(step.read_aloud_copy, "settle", lambda *a: None)
    monkeypatch.setattr(step.game_sound, "settle", lambda *a: None)
    monkeypatch.setattr(step.knowledge_observe, "graph", lambda: Graph([], []))
    monkeypatch.setattr(step.entity_lookup, "make", lambda ctx: None)
    monkeypatch.setattr(step.entity_settle, "settle_step3", lambda ctx, o, **kw: order.append("pronouns") or o)
    monkeypatch.setattr(step.noun_settle, "settle_step3", lambda ctx, o, **kw: order.append("nouns") or o)
    monkeypatch.setattr(step.writing_canon, "settle_step3", lambda ctx, o, **kw: order.append("table") or o)
    monkeypatch.setattr(step, "transcript_cut_mismatch", lambda d: "")
    monkeypatch.setattr(step.sound_events, "settle", lambda *a: None)
    from types import SimpleNamespace
    step.step3_subtitles(SimpleNamespace(clip_dir=None))
    assert order == ["pronouns", "nouns", "table"]


# ----- administrator 2010-06-09, point 1: what can settle a spelling alone and what only corroborates --------------------
def put_json(ctx, rel, doc):
    path = ctx.clip_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def named_礼墨(answer_name="礼墨"):
    return answers(n001={"answer": "name", "name": answer_name})


def test_an_sc_reading_or_screen_text_settles_a_spelling_alone_and_the_name_is_observed_with_its_source(tmp_path):
    for rel, doc, basis_ref in (("danmaku/lines.json", [{"t_s": 12.5, "type": "sc", "text": "礼墨今天加油"}], "sc@12.5s"),
                                ("subs/prelisten-screen/receipt.json", {"evidence": [{"start": 3.0, "end": 4.0, "text": "礼墨来了"}]}, "screen@3.0s")):
        rows = ["李默来了"]
        ctx, _ = make(tmp_path / basis_ref, rows, named_礼墨(), doubts=[ask_row(rows[0], "李默")], web=Web(boom=True))
        put_json(ctx, rel, doc)
        run3(ctx, Graph([], []))
        b = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]
        assert final_texts(ctx) == ["礼墨来了"] and b["source"]["basis"] == "clip" and b["source"]["ref"] == basis_ref
        seen = [r for r in knowledge_observe.load(ctx.clip_dir.parent.parent) if r["type"] == "entity"]
        assert seen[0]["name"] == "礼墨" and seen[0]["evidence"]["ref"] == basis_ref      # new knowledge, with its source


def test_a_read_aloud_record_is_the_clips_own_text(tmp_path):
    rows = ["李默来了"]
    ctx, _ = make(tmp_path, rows, named_礼墨(), doubts=[{**ask_row(rows[0], "李默"), "read_aloud": "礼墨来了呀"}], web=Web(boom=True))
    run3(ctx, Graph([], []))
    assert final_texts(ctx) == ["礼墨来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["source"]["ref"] == "read_aloud:d001"


def test_the_recorded_chat_alone_settles_nothing_and_only_adds_weight_to_a_source(tmp_path):
    rows = ["李默来了"]
    chat = [{"t_s": 1.0, "text": "礼墨在吗"}]
    ctx, _ = make(tmp_path, rows, named_礼墨(), doubts=[ask_row(rows[0], "李默")], web=Web())
    put_json(ctx, "danmaku/lines.json", chat)
    run3(ctx, Graph([], []))
    b = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]
    assert final_texts(ctx) == ["李默来了"] and b["kept"] == ns.KEPT_DANMAKU
    graph = graph_of(tmp_path / "g", {"d": "礼墨"})
    ctx, _ = make(tmp_path / "c2", rows, answers(n001={"answer": "node", "node": "person:礼墨"}), doubts=[ask_row(rows[0], "李默")])
    put_json(ctx, "danmaku/lines.json", chat)
    run3(ctx, graph)
    src = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["source"]
    assert final_texts(ctx) == ["礼墨来了"] and src["basis"] == "graph" and src["corroborated"] == "礼墨在吗"


# ----- point 2: only an open item that leaves the OBJECT unclear blocks; one definition for nouns and pronouns -----------------
def test_an_open_noun_blocks_only_when_it_affects_the_meaning(tmp_path):
    rows = ["李默来了"]
    for affects, blocks in ((False, False), (True, True)):
        ctx, _ = make(tmp_path / str(affects), rows, named_礼墨(), doubts=[ask_row(rows[0], "李默", affects=affects)], web=Web())
        es.save(ctx.clip_dir, {"schema": es.SCHEMA, "version": es.RECORD_VERSION, "status": "settled", "bindings": [], "objects": [],
                               "changes": [], "questions": []})
        run3(ctx, Graph([], []))
        b = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]
        assert b["state"] == "open" and b["affects_meaning"] is affects
        assert bool(es.unsettled(ctx)) is blocks, affects


def test_a_noun_that_fits_two_objects_affects_the_meaning_by_the_code_itself_and_an_unknown_one_as_declared(tmp_path):
    """Two graph objects for one spelling is the code's own finding: it blocks whatever the asker declared.  A name nobody
    could identify is not: whether the sentence's object stays open is what its asker declared (noun measurement
    2010-06-10; test_noun_settle_measurement_1206 holds the witnesses)."""
    rows = ["李默来了"]
    graph = graph_of(tmp_path / "g", {"d": "李默"}, {"d": "李默默", "a": ["李默"], "status": "candidate"})
    ctx, _ = make(tmp_path / "two", rows, answers(n001={"answer": "name", "name": "李默"}), doubts=[ask_row(rows[0], "李默", affects=False)])
    es.save(ctx.clip_dir, {"schema": es.SCHEMA, "version": es.RECORD_VERSION, "status": "settled", "bindings": [], "objects": [],
                           "changes": [], "questions": []})
    run3(ctx, graph)
    b = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]
    assert b["kept"] == ns.KEPT_AMBIGUOUS and b["affects_meaning"] is True and "影响意思" in es.unsettled(ctx)
    ctx, _ = make(tmp_path / "unknown", rows, answers(n001={"answer": "unknown"}), doubts=[ask_row(rows[0], "李默", affects=False)])
    es.save(ctx.clip_dir, {"schema": es.SCHEMA, "version": es.RECORD_VERSION, "status": "settled", "bindings": [], "objects": [],
                           "changes": [], "questions": []})
    run3(ctx, Graph([], []))
    assert es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["affects_meaning"] is False and es.unsettled(ctx) == ""


def test_nouns_and_pronouns_share_the_one_definition():
    assert es.affects_meaning("ambiguous") and es.affects_meaning("group") and es.affects_meaning("unknown")
    assert not es.affects_meaning("unknown", declared=False)
    assert not any(es.affects_meaning(k) for k in ("generic", "conflict", "guessed_class", "no_gender", "no_source", "sound_mismatch",
                                                   "no_fit", "lookup_failed", "danmaku_only"))
    assert es.affects_meaning("no_source", declared=True)
    assert ns.KEPT_UNKNOWN is es.KEPT_UNKNOWN and ns.KEPT_AMBIGUOUS is es.KEPT_AMBIGUOUS


# ----- point 3: sound gate: exact pinyin by default, a blurred sound only for an entity confirmed in the clip --------------
def test_a_blurred_sound_is_refused_without_independent_confirmation_and_passes_with_it(tmp_path):
    rows = ["给泥摸摸耳朵"]
    graph = graph_of(tmp_path / "g", {"d": "礼墨"})
    say = answers(n001={"answer": "node", "node": "person:礼墨"})
    # 泥摸 / 礼墨: n/l are one blurred sound, two exact ones: refused (the plain-words case 摸摸 -> 礼墨)
    ctx, _ = make(tmp_path / "a", rows, say, doubts=[ask_row(rows[0], "泥摸")])
    run3(ctx, graph)
    b = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]
    assert final_texts(ctx) == rows and b["kept"] == ns.KEPT_SOUND
    # the same spelling seen on the screen is an independent confirmation
    ctx, _ = make(tmp_path / "b", rows, say, doubts=[ask_row(rows[0], "泥摸")])
    put_json(ctx, "subs/prelisten-screen/receipt.json", {"evidence": [{"start": 1.0, "end": 2.0, "text": "礼墨的直播间"}]})
    run3(ctx, graph)
    b = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]
    assert final_texts(ctx) == ["给礼墨摸耳朵"] and b["source"]["fuzzy"] == "screen"


def test_a_guest_of_the_session_confirms_a_blurred_sound_and_the_same_spelling_settled_exactly_elsewhere_does_too(tmp_path):
    graph = graph_of(tmp_path / "g", {"d": "雾深Girimi"}, {"d": "礼墨"})
    rows = ["物森Girimi来了"]      # 雾深 (wu shen) heard as 物森 (wu sen): blurred only; 雾深Girimi is a guest of the session
    ctx, _ = make(tmp_path / "a", rows, answers(n001={"answer": "node", "node": "person:雾深Girimi"}), doubts=[ask_row(rows[0], "物森Girimi")])
    run3(ctx, graph)
    assert final_texts(ctx) == ["雾深Girimi来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["source"]["fuzzy"] == "guest"
    rows = ["李默来了", "泥摸来了"]      # 李默 is exactly 礼墨 (li mo); 泥摸 only blurred, and 礼墨 is settled exactly at the other place
    ctx, _ = make(tmp_path / "b", rows, answers(n001={"answer": "node", "node": "person:礼墨"}, n002={"answer": "node", "node": "person:礼墨"}),
                  doubts=[ask_row(rows[0], "李默"), {**ask_row(rows[1], "泥摸"), "id": "d002"}])
    run3(ctx, graph)
    b = es.load(ctx.clip_dir)[ns.KEY]["bindings"]
    assert final_texts(ctx) == ["礼墨来了", "礼墨来了"] and b[1]["source"]["fuzzy"] == "elsewhere" and "fuzzy" not in b[0]["source"]


def test_tones_do_not_matter_for_the_exact_sound():
    assert ns._same_sound("李默", "礼墨") and ns._same_sound("安晚", "安晚awa") and not ns._same_sound("你摸", "礼墨")
    assert ns._same_sound("你摸", "礼墨", loose=True) and not ns._same_sound("王五", "礼墨", loose=True)


# ----- point 4: the runs' noun questions are unioned by place and spelling -------------------------------------------------
def _row(i, text, asked=()):
    return {"id": f"d{i:03d}", "final_text": text, "drop": False, "state": "ADOPT", "confidence": "高", "affects_meaning": False,
            **({"noun_questions": list(asked)} if asked else {})}


def test_every_runs_noun_questions_are_unioned_and_one_runs_wording_does_not_decide_them():
    q = lambda text, why: {"text": text, "kind": "person", "why": why, "affects_meaning": False}
    runs = [[_row(1, "李默来了", [q("李默", "第一遍")]), _row(2, "走了")],
            [_row(1, "李默来了", [q("李默", "第二遍同问")]), _row(2, "走了", [q("走了", "不在了")])],
            [_row(1, "李默来了"), _row(2, "走了")]]
    rows, _ = playbook_vote.merge(runs)
    got = {r["id"]: r.get("noun_questions") for r in rows}
    assert [x["text"] for x in got["d001"]] == ["李默"] and [x["text"] for x in got["d002"]] == ["走了"]      # same place and spelling: once
    rows, _ = playbook_vote.merge(runs[:2])      # fewer than three runs: still the union
    assert [x["text"] for x in rows[0]["noun_questions"]] == ["李默"]
    lead_less = [[_row(1, "李默来了")], [_row(1, "李默来了")], [_row(1, "李默来了", [q("李默", "只有一遍问了")])]]
    assert playbook_vote.merge(lead_less)[0][0]["noun_questions"][0]["why"] == "只有一遍问了"


# ----- point 5: a record of this version must hold the nouns key ---------------------------------------------------------
def test_a_current_record_without_the_nouns_key_is_an_error_and_an_older_one_is_exempt():
    base = {"status": "settled", "bindings": [], "review_failed": None}
    assert "nouns" in ns.unsettled({**base, "version": es.RECORD_VERSION})
    assert ns.unsettled({**base, "version": es.RECORD_VERSION, ns.KEY: {"status": "settled", "bindings": [], "questions": []}}) == ""
    assert ns.unsettled(base) == ""                      # no version: made before the nouns, exempt
    assert es.NOUNS_FROM <= es.RECORD_VERSION            # generator and check share the one constant


def test_step3_writes_the_nouns_key_even_when_nothing_was_asked_and_the_pronoun_record_carries_the_version(tmp_path):
    ctx, cpa = make(tmp_path, ["没有问题的一句"], None)
    (ctx.clip_dir / "subs/doubts.json").unlink()
    es.save(ctx.clip_dir, {"schema": es.SCHEMA, "version": es.RECORD_VERSION, "status": "settled", "bindings": [], "objects": [],
                           "changes": [], "questions": []})
    out = run3(ctx, Graph([], []))
    rec = es.load(ctx.clip_dir)
    assert out.ok and cpa.prompts == [] and rec[ns.KEY]["status"] == "settled" and rec[ns.KEY]["bindings"] == [] and es.unsettled(ctx) == ""
    del rec[ns.KEY]
    es.save(ctx.clip_dir, rec)
    assert "nouns" in es.unsettled(ctx)      # a record of this version without the key is an error, never skipped silently
