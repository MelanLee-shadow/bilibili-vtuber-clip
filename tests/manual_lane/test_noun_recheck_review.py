"""Noun settlement, administrator's three additions of (on top of test_noun_settle.py).

(a) step 4's frame readings are a source for nouns still open after step 3: read-only, RESOLVED frames only, no model;
(b) "confirmed elsewhere in the clip" is by OBJECT (the nodes tied by alias_of, an SC, a record read aloud, the screen), not by
    spelling;
(c) the nouns the step 9 review writes are verified like the rest, for the changed cues only, with no model.

Each point has the case code of 7231edd7d got wrong (that code has no noun_recheck / noun_review, and its `confirmed` set held
spellings) and the control that must stay as it was.  Synthetic names and rows only.
"""

from __future__ import annotations

import json
from typing import Any

from test_entity_settle import ScriptCpa, clip
from test_noun_settle import SRC, answers, ask_row, final_texts, put, put_json, run3

from src.autoslice.knowledge_graph import Graph, load_graph
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import noun_recheck, noun_review, settle_review, stages
from src.autoslice.manual_lane import noun_settle as ns
from src.autoslice.manual_lane import stage_impl, subtitle_track as st
from src.autoslice.manual_lane.runner import StepOutcome


def graph_with(tmp_path, nodes, edges=()) -> Graph:
    """nodes: (name, kind, aliases); edges: (from name, to name) accepted alias_of."""
    root = tmp_path / "g"
    (root / "knowledge").mkdir(parents=True, exist_ok=True)
    rows = [{"id": f"{k}:{d}", "kind": k, "names": {"display": d}, "aliases": a, "summary": "", "status": (rest or ["accepted"])[0], "sources": SRC}
            for d, k, a, *rest in sorted(nodes, key=lambda n: f"{n[1]}:{n[0]}")]
    (root / "knowledge/nodes.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    erows = [{"id": f"person:{a}|alias_of|person:{b}", "type": "alias_of", "from": f"person:{a}", "to": f"person:{b}",
              "status": "accepted", "sources": SRC} for a, b in edges]
    (root / "knowledge/edges.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sorted(erows, key=lambda r: r["id"])),
                                                encoding="utf-8")
    return load_graph(root)


def person(name, aliases=(), status="accepted"):
    return (name, "person", list(aliases), status)


def made(tmp_path, rows, answer=None, *, doubts=()):
    cpa = ScriptCpa(answer if answer is not None else {"bindings": []})
    ctx = clip(tmp_path, rows, cpa, speaker=True)
    put(ctx, doubts)
    es.save(ctx.clip_dir, {"version": es.RECORD_VERSION, "status": "settled", "bindings": [], "review": []})      # step 3's pronoun record
    return ctx, cpa


def frames(ctx, name, rows, **extra):
    """speaker/<name> as step4_other_voices.read_frames writes it: frames with id, t, ok, source, error, the texts."""
    put_json(ctx, f"speaker/{name}", {"question": "q", "model": "m", "frames": [
        {"id": f"f{i}", "t": 1.0 + i, "ok": True, "video_playing": True, "source": "local_ocr", "error": "", **row} for i, row in enumerate(rows)],
        "calls": [], "stamp": "x", **extra})


def open_after_step3(tmp_path, rows, *, ask="李默", affects=True, answer=None, graph=None, doubts=None):
    """A real step 3 run in which the model cannot say what the noun is: an open place."""
    ctx, cpa = made(tmp_path, rows, answer or answers(n001={"answer": "unknown"}),
                    doubts=doubts if doubts is not None else [ask_row(rows[0], ask, affects=affects)])
    run3(ctx, graph or graph_with(tmp_path / "g0", [person("王五")]))
    return ctx, cpa


def speaker_texts(ctx):
    return [c["text"] for c in st.parse_blocks((ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8"))]


def gate(ctx):
    assert es.unsettled(ctx) == ""  # step 8 gate no longer blocks on nouns
    return ns.unsettled(es.load(ctx.clip_dir))


# ----- (a) the frame readings -------------------------------------------------------------------------------------
def test_a_resolved_frame_settles_an_open_noun_and_the_gate_reads_the_final_record(tmp_path):
    ctx, cpa = open_after_step3(tmp_path, ["李默来了"])
    assert "影响意思" in gate(ctx)                       # step 3 alone: open, affects the meaning, blocks (the 7231edd7d end state)
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    lines = noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")]))
    assert final_texts(ctx) == ["礼墨来了"] and speaker_texts(ctx) == ["礼墨来了"]
    b = es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]
    assert b["state"] == ns.SETTLED and b["after"] == "礼墨" and b["rechecked"] == "frame" and "kept" not in b and not b["affects_meaning"]
    assert b["source"]["basis"] == "clip" and b["source"]["ref"].startswith("speaker/screen-readings.json#f0@") and "礼墨" in b["source"]["quote"]
    rec = es.load(ctx.clip_dir)[ns.KEY]
    assert rec["questions"] == [] and rec["changes"][-1]["to"] == "礼墨" and rec["recheck"]["settled"] == [b["id"]]
    assert gate(ctx) == "" and lines and "画面" in lines[0]
    assert len(cpa.prompts) == 1                             # step 3's one call; the recheck made none


def test_the_cue_readings_file_is_read_too_and_the_regions_texts_count(tmp_path):
    ctx, _ = open_after_step3(tmp_path, ["李默来了"])
    frames(ctx, "cue-readings.json", [{"video_subtitle": "", "subtitle_regions": [{"text": "礼墨来了", "box": [0, 0, 1, 1]}]}])
    noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")]))
    assert final_texts(ctx) == ["礼墨来了"] and "cue-readings.json" in es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["source"]["ref"]


def test_an_unresolved_or_failed_frame_is_no_evidence(tmp_path):
    ctx, _ = open_after_step3(tmp_path, ["李默来了"])
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了", "ok": False, "source": "unresolved", "error": "spatial_unresolved"},
                                         {"video_subtitle": "礼墨来了", "ok": False, "source": "vision", "error": "timeout"},
                                         {"video_subtitle": "礼墨来了", "ok": True, "source": "unresolved", "error": "spatial_unresolved"}])
    assert noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")])) == []
    assert final_texts(ctx) == ["李默来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["state"] == ns.OPEN and "影响意思" in gate(ctx)
    assert noun_recheck.frame_texts(ctx.clip_dir)[1] == {"speaker/screen-readings.json": 0}


def test_the_heard_spelling_on_the_screen_confirms_it_and_two_different_writings_settle_nothing(tmp_path):
    ctx, _ = open_after_step3(tmp_path / "a", ["李默来了"])
    frames(ctx, "screen-readings.json", [{"video_subtitle": "李默来了"}])
    noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")]))
    assert final_texts(ctx) == ["李默来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["state"] == ns.CONFIRMED and gate(ctx) == ""
    ctx, _ = open_after_step3(tmp_path / "b", ["李默来了"])
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}, {"video_subtitle": "李墨来了"}])
    noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")]))
    assert final_texts(ctx) == ["李默来了"] and "影响意思" in gate(ctx)


def test_a_heard_spelling_the_graph_knows_is_not_replaced_by_a_frame(tmp_path):
    ctx, _ = open_after_step3(tmp_path, ["李默来了"])
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("李默")]))          # 李默 is a name of the graph: a conflict, no source
    assert final_texts(ctx) == ["李默来了"] and "影响意思" in gate(ctx)


def test_a_blurred_frame_sound_needs_another_source_for_the_object(tmp_path):
    rows = ["泥墨来了"]      # 泥墨 (ni mo) against 礼墨 (li mo): blurred only
    g = graph_with(tmp_path / "g1", [person("王五")])
    ctx, _ = open_after_step3(tmp_path / "a", rows, ask="泥墨")
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    noun_recheck.recheck(ctx, graph=g)
    assert final_texts(ctx) == rows and "影响意思" in gate(ctx)          # the frame alone is the source, not its own confirmation
    ctx, _ = open_after_step3(tmp_path / "b", rows, ask="泥墨")
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    put_json(ctx, "danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": "礼墨加油"}])        # an SC writes the same name: a second source
    noun_recheck.recheck(ctx, graph=g)
    assert final_texts(ctx) == ["礼墨来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["source"]["fuzzy"] == "sc"


def test_only_the_recorded_place_changes_and_a_moved_place_is_found_again_by_its_words(tmp_path):
    rows = ["李默来了，别的句子不变", "第二句也不变"]
    ctx, _ = open_after_step3(tmp_path, rows)
    # the writing table rewrote words in front of the noun after step 3: the recorded offset is no longer where it stands
    new = ["哦，李默来了，别的句子不变", "第二句也不变"]
    from test_entity_settle import srt
    (ctx.clip_dir / "subs/final.srt").write_text(srt(new), encoding="utf-8")
    (ctx.clip_dir / "speaker/speaker.srt").write_text(srt([f"[甲] {t}" for t in new]), encoding="utf-8")
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")]))
    assert final_texts(ctx) == ["哦，礼墨来了，别的句子不变", "第二句也不变"] and speaker_texts(ctx) == final_texts(ctx)
    assert [c["speaker"] for c in st.parse_blocks((ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8"))] == ["甲", "甲"]


def test_the_persons_table_and_the_writing_tables_sentence_follow_the_new_text(tmp_path):
    ctx, _ = open_after_step3(tmp_path, ["李默来了"])
    put_json(ctx, "speaker/persons.json", [{"start_s": 1.0, "end_s": 1.9, "text": "李默来了", "speaker": "甲", "person": None}])
    put_json(ctx, "subs/writing_canon.json", {"schema": "x", "conclusions": [
        {"where": "subtitle", "cue": 1, "row": "r", "written": "w", "canonical": "c", "verdict": "kept", "basis": "model", "why": "",
         "sentence": "李默来了"}]})
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")]))
    assert json.loads((ctx.clip_dir / "speaker/persons.json").read_text(encoding="utf-8"))[0]["text"] == "礼墨来了"
    assert json.loads((ctx.clip_dir / "subs/writing_canon.json").read_text(encoding="utf-8"))["conclusions"][0]["sentence"] == "礼墨来了"


def test_a_name_a_frame_gives_is_added_to_the_observed_names_with_its_source(tmp_path, monkeypatch):
    seen: list[Any] = []
    monkeypatch.setattr(ns.knowledge_observe, "add_observed", lambda task, items, witness: seen.append(items))
    monkeypatch.setattr(ns.knowledge_observe, "add_fact", lambda *a, **k: None)
    ctx, _ = open_after_step3(tmp_path, ["李默来了"])
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")]))
    assert seen and seen[0][0]["name"] == "礼墨" and seen[0][0]["evidence"]["ref"].startswith("speaker/screen-readings.json#")


def test_a_clip_without_open_nouns_or_without_a_record_is_not_touched(tmp_path):
    ctx, _ = made(tmp_path, ["李默来了"])
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    assert noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")])) == [] and final_texts(ctx) == ["李默来了"]
    assert ns.KEY not in es.load(ctx.clip_dir) and noun_recheck.READINGS            # no noun record: nothing written
    ctx, _ = open_after_step3(tmp_path / "b", ["李默来了"])             # an open noun but no frame files at all
    assert noun_recheck.recheck(ctx, graph=graph_with(tmp_path / "g1", [person("王五")])) == [] and final_texts(ctx) == ["李默来了"]


def test_the_recheck_follows_step_4_and_only_when_it_succeeded(tmp_path):
    ran: list[int] = []
    ctx, _ = open_after_step3(tmp_path, ["李默来了"])
    frames(ctx, "screen-readings.json", [{"video_subtitle": "礼墨来了"}])
    assert [s.number for s in stages.STEPS if s.key == "speaker"] == [4] and [s.number for s in stages.STEPS].index(3) < [s.number for s in stages.STEPS].index(4)
    step4 = next(s for s in stages.STEPS if s.key == "speaker").run
    assert step4.__name__ == "with_who" or "noun_recheck" not in getattr(step4, "__qualname__", "")
    failed = noun_recheck.with_recheck(lambda c: (ran.append(1), StepOutcome(False, reason="X"))[1])(ctx)
    assert not failed.ok and final_texts(ctx) == ["李默来了"]
    done = noun_recheck.with_recheck(lambda c: StepOutcome(True))(ctx)
    assert done.ok and final_texts(ctx) == ["礼墨来了"] and done.process and "名词复核" in done.process[0]


# ----- (b) confirmed by object, not by spelling ----------------------------------------------------------------------
TIED = ([person("李墨"), person("礼墨")], [("礼墨", "李墨")])        # two spellings, one object (accepted alias_of)


def test_the_same_object_under_another_spelling_confirms_a_blurred_sound(tmp_path):
    g = graph_with(tmp_path / "g", *TIED)
    rows = ["李默来了", "泥墨来了"]       # 李默 -> 李墨 exactly; 泥墨 -> 礼墨 only blurred: the same object, spelled the other way
    ctx, _ = made(tmp_path / "a", rows, answers(n001={"answer": "node", "node": "person:李墨"}, n002={"answer": "node", "node": "person:礼墨"}),
                  doubts=[ask_row(rows[0], "李默"), {**ask_row(rows[1], "泥墨"), "id": "d002"}])
    run3(ctx, g)
    b = es.load(ctx.clip_dir)[ns.KEY]["bindings"]
    assert final_texts(ctx) == ["李墨来了", "礼墨来了"] and b[1]["source"]["fuzzy"] == "elsewhere"
    # control: two DIFFERENT objects are not each other's confirmation
    g2 = graph_with(tmp_path / "g2", [person("李墨"), person("礼墨")])
    ctx, _ = made(tmp_path / "b", rows, answers(n001={"answer": "node", "node": "person:李墨"}, n002={"answer": "node", "node": "person:礼墨"}),
                  doubts=[ask_row(rows[0], "李默"), {**ask_row(rows[1], "泥墨"), "id": "d002"}])
    run3(ctx, g2)
    assert final_texts(ctx) == ["李墨来了", "泥墨来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][1]["kept"] == ns.KEPT_SOUND


def test_an_sc_or_a_read_aloud_record_or_the_screen_that_writes_the_object_confirm_it_in_either_spelling(tmp_path):
    g = graph_with(tmp_path / "g", *TIED)
    rows = ["泥墨来了"]
    say = answers(n001={"answer": "node", "node": "person:礼墨"})
    for i, (rel, doc, kind) in enumerate([("danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": "李墨加油"}], "sc"),
                                          ("subs/doubts.json", None, "read_aloud"),
                                          ("subs/prelisten-screen/receipt.json", {"evidence": [{"start": 1.0, "end": 2.0, "text": "李墨的直播间"}]}, "screen")]):
        ctx, _ = made(tmp_path / f"c{i}", rows, say, doubts=[ask_row(rows[0], "泥墨")])
        if doc is None:
            put(ctx, [{**ask_row(rows[0], "泥墨"), "read_aloud": "念的是李墨"}])
        else:
            put_json(ctx, rel, doc)
        run3(ctx, g)
        assert final_texts(ctx) == ["礼墨来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["source"]["fuzzy"] == kind


def test_a_graph_name_of_the_object_spelled_where_nobody_asked_confirms_it(tmp_path):
    g = graph_with(tmp_path / "g", *TIED)
    rows = ["李墨来了", "泥墨来了"]      # only the second is asked; the first already carries a name of the same object
    ctx, _ = made(tmp_path, rows, answers(n001={"answer": "node", "node": "person:礼墨"}), doubts=[{**ask_row(rows[1], "泥墨"), "id": "d002"}])
    run3(ctx, g)
    assert final_texts(ctx) == ["李墨来了", "礼墨来了"] and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["source"]["fuzzy"] == "graph_text"


def test_the_source_that_gave_the_spelling_is_not_its_own_confirmation(tmp_path):
    rows = ["泥墨来了"]
    ctx, _ = made(tmp_path, rows, answers(n001={"answer": "name", "name": "礼墨"}), doubts=[ask_row(rows[0], "泥墨")])
    put_json(ctx, "danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": "礼墨加油"}])        # the SC gives 礼墨; it cannot also confirm it
    run3(ctx, graph_with(tmp_path / "g", [person("王五")]))
    assert final_texts(ctx) == rows and es.load(ctx.clip_dir)[ns.KEY]["bindings"][0]["kept"] == ns.KEPT_SOUND


# ----- (c) the review's nouns ------------------------------------------------------------------------------------
def cues_of(ctx):
    return st.read_track(ctx.clip_dir)


def review(ctx, texts: dict[int, str], graph):
    track = cues_of(ctx)
    edited = {n: dict(track[n - 1], text=t) for n, t in texts.items()}
    return noun_review.settle_edits(ctx, edited, track, {"skipped": []}, graph=graph)      # type: ignore[arg-type]


def clean_clip(tmp_path, rows, answer=None):
    ctx, cpa = made(tmp_path, rows)
    run3(ctx, graph_with(tmp_path / "g0", [person("王五")]))               # nothing asked: an empty but current record
    return ctx, cpa


def test_a_review_name_that_fits_two_objects_blocks_the_clip(tmp_path):
    g = graph_with(tmp_path / "g", [person("小李墨", ["小李"]), person("小李明", ["小李"], "candidate")])
    ctx, cpa = clean_clip(tmp_path, ["他来了", "第二句"])
    assert gate(ctx) == ""
    out = review(ctx, {1: "小李来了"}, g)
    assert out[1]["text"] == "小李来了"                                    # recorded, never rewritten
    rv = es.load(ctx.clip_dir)[ns.KEY]["review"][0]["bindings"]
    assert rv[0]["state"] == ns.OPEN and rv[0]["kept"] == ns.KEPT_AMBIGUOUS and rv[0]["affects_meaning"]
    assert "影响意思" in gate(ctx) and cpa.prompts == []


def test_a_review_name_that_is_a_graph_name_or_in_the_clips_own_text_passes_and_is_recorded(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, cpa = clean_clip(tmp_path / "a", ["他来了", "第二句"])
    review(ctx, {1: "礼墨来了"}, g)
    rv = es.load(ctx.clip_dir)[ns.KEY]["review"][0]["bindings"]
    assert [(b["state"], b["source"]["basis"], b["after"]) for b in rv] == [(ns.CONFIRMED, "graph", "礼墨")] and gate(ctx) == ""
    ctx, _ = clean_clip(tmp_path / "b", ["他来了", "第二句"])
    put_json(ctx, "danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": "王小二加油"}])
    review(ctx, {1: "王小二来了"}, graph_with(tmp_path / "g2", [person("王五")]))                # not a graph name, but the clip writes it
    assert es.load(ctx.clip_dir)[ns.KEY].get("review") is None            # nothing to check against: not recorded at all (see the docs)


def test_a_review_spelling_that_sounds_like_a_graph_name_but_is_written_otherwise_is_open_and_blocks(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, _ = clean_clip(tmp_path, ["他来了", "第二句"])
    review(ctx, {1: "李默来了"}, g)                                        # li mo, not the graph's writing, no source
    b = es.load(ctx.clip_dir)[ns.KEY]["review"][0]["bindings"][0]
    assert b["state"] == ns.OPEN and b["kept"] == ns.KEPT_UNKNOWN and "影响意思" in gate(ctx)
    ctx, _ = clean_clip(tmp_path / "b", ["他来了", "第二句"])
    put_json(ctx, "danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": "李默加油"}])          # the clip itself writes 李默: confirmed
    review(ctx, {1: "李默来了"}, g)
    assert es.load(ctx.clip_dir)[ns.KEY]["review"][0]["bindings"][0]["state"] == ns.CONFIRMED and gate(ctx) == ""


def test_a_review_rewrite_of_a_recorded_noun_into_a_homophone_of_one_graph_name_is_written_as_that_name(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, cpa = open_after_step3(tmp_path, ["李默来了", "第二句"], ask="李默", affects=True)
    assert "影响意思" in gate(ctx)
    out = review(ctx, {1: "李莫来了"}, g)                                  # the review chose another homophone of the same unclear noun
    assert out[1]["text"] == "礼墨来了"
    rec = es.load(ctx.clip_dir)[ns.KEY]
    b = rec["review"][0]["bindings"][0]
    assert (b["state"], b["was"], b["before"], b["after"], b["source"]["basis"]) == (ns.SETTLED, "李默", "李莫", "礼墨", "graph")
    assert rec["bindings"][0]["superseded"] == b["id"] and gate(ctx) == ""      # the review answered the old question
    assert len(cpa.prompts) == 1


def test_a_review_rewrite_of_a_recorded_noun_with_no_source_keeps_the_askers_declaration(tmp_path):
    g = graph_with(tmp_path / "g", [person("王五")])
    ctx, _ = open_after_step3(tmp_path / "a", ["李默来了", "第二句"], affects=True)
    review(ctx, {1: "王小二来了"}, g)
    b = es.load(ctx.clip_dir)[ns.KEY]["review"][0]["bindings"][0]
    assert b["state"] == ns.OPEN and b["kept"] == ns.KEPT_NO_SOURCE and b["affects_meaning"] and "影响意思" in gate(ctx)
    ctx, _ = open_after_step3(tmp_path / "b", ["李默来了", "第二句"], affects=False, answer=answers(n001={"answer": "unknown"}))
    review(ctx, {1: "王小二来了"}, g)
    b = es.load(ctx.clip_dir)[ns.KEY]["review"][0]["bindings"][0]
    assert b["state"] == ns.OPEN and not b["affects_meaning"] and gate(ctx) == ""          # open, listed, not blocking


def test_only_the_changed_cues_are_looked_at_and_nothing_is_asked_of_a_model(tmp_path):
    g = graph_with(tmp_path / "g", [person("小李墨", ["小李"]), person("小李明", ["小李"], "candidate")])
    ctx, cpa = clean_clip(tmp_path, ["小李来了", "第二句"])                   # an ambiguous name already stands in cue 1, unchanged
    track = cues_of(ctx)
    edited = {2: dict(track[1], text="第二句改了")}
    assert noun_review.settle_edits(ctx, edited, track, {"skipped": []}, graph=g) == edited       # type: ignore[arg-type]
    assert es.load(ctx.clip_dir)[ns.KEY].get("review") is None and gate(ctx) == "" and cpa.prompts == []


def test_a_clip_whose_record_has_no_nouns_or_never_settled_is_left_to_the_gate(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, _ = made(tmp_path, ["他来了"])
    track = cues_of(ctx)
    edited = {1: dict(track[0], text="礼墨来了")}
    assert noun_review.settle_edits(ctx, edited, track, {"skipped": []}, graph=g) == edited          # type: ignore[arg-type]


def test_the_review_settlement_is_called_after_the_pronouns_by_the_one_review_door(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(settle_review.writing_canon, "settle_edits", lambda ctx, e, t, c, **k: (calls.append("canon"), e)[1])
    monkeypatch.setattr(settle_review.entity_settle, "settle_edits", lambda ctx, e, t, c, **k: (calls.append("pronouns"), e)[1])
    monkeypatch.setattr(settle_review.gift_names, "settle_edits", lambda ctx, e, t, s: (calls.append("gifts"), e)[1])
    monkeypatch.setattr(settle_review.knowledge_observe, "graph", lambda: None)
    monkeypatch.setattr(settle_review.entity_lookup, "make", lambda ctx: None)
    track = [{"start_s": 0.0, "end_s": 1.0, "text": "y"}]      # the last step (an edit with no layout is refused) reads the track and `skipped`
    out = settle_review.settle_edits(None, {1: {"start_s": 0.0, "end_s": 1.0, "text": "x", "noun_questions": []}}, track, {"skipped": []}, reviewed_cues=frozenset())  # type: ignore[arg-type]
    assert calls == ["canon", "pronouns", "gifts"] and "noun_questions" not in out[1]
