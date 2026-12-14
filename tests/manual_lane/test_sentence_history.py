"""Every owner-decided import records, beside each sentence, how its text was decided (sentence_history.py).

The history is read from what the clip directory already holds: the vote's and the drafts' traces, the doubt table, the
free recognisers' files and the later stages' own records.  It is stored with the copy `keep_step3_run` makes, so an import
that rewrites the clip's table does not take it away, and a successor reads the clip it descends from.  Nothing here changes
a subtitle: the pipeline's own tests are the proof of that.
"""

from __future__ import annotations

import json

from test_outcomes_signals import OWNER, WRITTEN, _ctx, _import, _push, _rows, _srt, _successor

from src.autoslice.manual_lane import outcomes, sentence_history
from src.autoslice.manual_lane import playbook_vote

DRAFTS = {"": WRITTEN, "b": ["谢谢你喜欢熊猫哥", *WRITTEN[1:]], "c": ["谢谢你喜欢熊老哥", *WRITTEN[1:]]}
MAI, MOSS, HYDROGEN, HYDROGEN2 = "谢谢你喜欢熊猫", "谢谢你喜欢熊猫哥", "谢谢，你喜欢熊猫", "谢谢你，喜欢熊猫哥"
ASKED = {"tool": "listen", "cue_ids": [1], "model": "38m", "reason": "核对这句的名词"}
WINDOW = {"win": "W1", "audio": [1.0, 4.0], "core": [1.0, 4.0], "cue_ids": [1, 2]}


def _hears(text: str) -> dict:
    return {"slug": "38m", "status": "OK", "lines": [{"start_s": 0.0, "text": text}], "audio": [1.0, 4.0]}


def _block(**more) -> dict:
    return {"cue_ids": [1, 2], "asked": [1], "window": WINDOW, **more}


def _trace(tag: str, texts: list[str], *, asks: bool) -> dict:
    """One draft's trace in the production (`mode = sol`) shape: its plan, its draft, and one listen request whose answer is
    one block of cues 1 and 2, heard by Hydrogen (38m) with MAI's reading beside it; run a's block also has the second
    sample its rule asked for."""
    plan = {"action": "plan", "doubts": [{"cue_ids": [1, 3] if asks else [3], "question": "?"}]}
    draft = {"action": "draft", "rows": [{"id": f"d00{i}", "final_text": t, "state": "KEEP", "confidence": "低"} for i, t in enumerate(texts, 1)]}
    events = [{"event": "cpa_result", "call_id": "x", "response": json.dumps(plan, ensure_ascii=False)},
              {"event": "cpa_result", "call_id": "y", "response": json.dumps(draft, ensure_ascii=False)}]
    if asks:
        second = {"window": {**WINDOW, "win": "W1b"}, "record": _hears(HYDROGEN2), "reason": "name_candidate", "differs": [HYDROGEN, HYDROGEN2]}
        entry = _block(record=_hears(HYDROGEN), other_recognisers=[{"recogniser": "mai", "status": "OK", "text": MAI}],
                       **({"second_sample": second} if tag == "" else {}))
        events.append({"event": "tool_result", "request": ASKED, "result": {"blocks": [entry]}})
    rows = [{"id": f"d00{i}", "final_text": t, "drop": False, "state": "ADOPT" if i == 1 else "KEEP", "confidence": "低" if i == 1 else "高",
             "affects_meaning": i == 1, "reason": f"{tag or 'a'} wrote {t}"} for i, t in enumerate(texts, 1)]
    return {"status": "COMPLETE", "events": events, "final_rows": rows}


def _step3_traces(ctx, *, doubts: bool = True) -> None:
    """What the playbook leaves on a clip: three traces, the vote, the free recognisers' files and the doubt table."""
    clip = ctx.clip_dir
    for tag, texts in DRAFTS.items():
        (clip / "subs").mkdir(parents=True, exist_ok=True)
        (clip / f"subs/agent-trace{'.' + tag if tag else ''}.json").write_text(
            json.dumps(_trace(tag, texts, asks=tag != "c"), ensure_ascii=False), encoding="utf-8")
    (clip / "subs/agent-vote.json").write_text(json.dumps({"samples": 3, "lead": "c", "applied": [], "runs": [
        {"tag": tag, "status": "COMPLETE"} for tag in DRAFTS]}), encoding="utf-8")
    (clip / "asr").mkdir(exist_ok=True)
    (clip / "asr/bcut.srt").write_text(_srt(["谢谢你喜欢熊老个", "今天吃了火锅", "明天去爬山"]), encoding="utf-8")
    (clip / "asr/jianying.srt").write_text(_srt(["谢谢你喜欢熊猫", "今天吃了火锅", "明天去爬山"]), encoding="utf-8")
    if doubts:
        rows = [{"id": f"d00{i}", "cue_id": i, "final_text": t, "current": t, "state": "KEEP", "confidence": "高", "runs_same": 3,
                 "affects_meaning": False} for i, t in enumerate(WRITTEN, 1)]
        (clip / "subs/doubts.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        (clip / "subs/final.srt").write_text(_srt(WRITTEN), encoding="utf-8")


def _history(rows: list[dict], n: int) -> dict:
    return next(r for r in rows if r["n"] == n)["history"]


def test_a_requested_block_carries_every_draft_and_every_listener_and_the_vote(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_traces(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    h = _history(_rows(tmp_path), 1)
    voted = sentence_history.read(ctx.clip_dir)["voted"][0]["final_text"]
    assert h["from"] == "kept" and h["free"] == {"bcut": "谢谢你喜欢熊老个", "jianying": "谢谢你喜欢熊猫"}
    assert {d["run"]: (d["text"], d["planned_doubtful"], d["confidence"]) for d in h["drafts"]} == {
        "a": (DRAFTS[""][0], True, "低"), "b": (DRAFTS["b"][0], True, "低"), "c": (DRAFTS["c"][0], False, "低")}
    assert h["drafts"][0]["first_draft"] == DRAFTS[""][0] and "wrote" in h["drafts"][0]["reason"]
    assert h["vote"] == {"text": voted, "lead": "c", "counted": ["a", "b", "c"]}
    assert [(b["run"], b["round"]) for b in h["blocks"]] == [("a", "heard"), ("b", "heard")]    # c asked for nothing
    a_block, b_block = h["blocks"]
    assert (a_block["cue_ids"], a_block["asked"], a_block["audio"], a_block["reason"]) == ([1, 2], [1], [1.0, 4.0], "核对这句的名词")
    assert [(x["listener"], x["sample"], x["ok"], x["text"]) for x in a_block["listeners"]] == [
        ("38m", 0, True, HYDROGEN), ("38m", 1, True, HYDROGEN2), ("mai", 0, True, MAI)]     # both samples and MAI's attached reading
    assert a_block["listeners"][1]["why"] == "name_candidate"
    assert [(x["listener"], x["sample"], x["text"]) for x in b_block["listeners"]] == [("38m", 0, HYDROGEN), ("mai", 0, MAI)]   # no second sample asked


def test_when_the_listener_failed_the_recognisers_that_stood_in_are_listed_with_it():
    entry = _block(record={"slug": "38m", "status": "QUOTA", "lines": []}, other_recognisers=[
        {"recogniser": "mai", "status": "OK", "text": MAI}, {"recogniser": "moss", "status": "OK", "text": MOSS}])
    blocks = sentence_history._blocks({"events": [{"event": "tool_result", "request": ASKED, "result": {"blocks": [entry]}}]}, "a")
    assert [(x["listener"], x["ok"], x["text"]) for x in blocks[0]["listeners"]] == [("38m", False, ""), ("mai", True, MAI), ("moss", True, MOSS)]


def test_the_hybrid_two_round_shape_is_read_as_legacy():
    """Hybrid mode (not production): a first round of MAI and MOSS alone (`stage: asr_first`), then the same request heard."""
    first = {"stage": "asr_first", "blocks": [_block(other_recognisers=[{"recogniser": "mai", "status": "OK", "text": MAI},
                                                                      {"recogniser": "moss", "status": "OK", "text": MOSS}])]}
    heard = {"blocks": [_block(record=_hears(HYDROGEN))]}
    events = [{"event": "tool_result", "request": ASKED, "result": first}, {"event": "tool_result", "request": ASKED, "result": heard}]
    blocks = sentence_history._blocks({"events": events}, "a")
    assert [(b["round"], b.get("second_request")) for b in blocks] == [("asr", True), ("heard", None)]
    assert [x["listener"] for x in blocks[0]["listeners"]] == ["mai", "moss"]
    only_first = sentence_history._blocks({"events": events[:1]}, "a")
    assert [(b["round"], b["second_request"]) for b in only_first] == [("asr", False)]


def test_the_first_hybrid_shape_one_window_per_answer_is_read_too():
    """The 12-05 hybrid runs answered a first-round request with one window (no `blocks` list) and heard it in a later request."""
    window = {**WINDOW, "triggers": [{"reason": "核对", "cue_ids": [1]}]}
    first = {"stage": "asr_first", "window": window, "other_recognisers": [{"recogniser": "mai", "status": "OK", "text": MAI}]}
    event = {"event": "listen_result", "result": {"window": window, "record": {"slug": "38m", "status": "OK", "lines": [{"text": HYDROGEN}]}}, "sample": 0}
    blocks = sentence_history._blocks({"events": [{"event": "tool_result", "request": ASKED, "result": first}, event]}, "a")
    assert [(b["round"], b["asked"], b.get("second_request")) for b in blocks] == [("asr", [1], True), ("heard", [1], None)]
    assert [x["listener"] for x in blocks[1]["listeners"]] == ["38m"]


def test_a_sentence_no_draft_asked_to_hear_has_an_empty_block_list(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_traces(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    h = _history(_rows(tmp_path), 3)
    assert h["blocks"] == [] and [d["text"] for d in h["drafts"]] == [WRITTEN[2]] * 3 and h["drafts"][0]["planned_doubtful"] is True


def test_the_import_that_overwrites_the_table_does_not_take_the_history_away(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_traces(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "hand", WRITTEN), decided_by=None)        # a hand push rewrites doubts.json
    assert json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8")) == []      # step 3's table is gone
    _import(tmp_path, "clip", _push(tmp_path / "owner", OWNER, baseline=WRITTEN))
    h = _history(_rows(tmp_path), 1)
    assert h["from"] == "kept" and len(h["blocks"]) == 2 and h["table_text"] == WRITTEN[0]
    assert json.loads((ctx.clip_dir / outcomes.RUN_FILE).read_text(encoding="utf-8"))["history"]["d001"]["blocks"] == h["blocks"]


def test_a_successor_reads_the_history_of_the_clip_it_descends_from(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_traces(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "first", WRITTEN, baseline=WRITTEN))
    _successor(tmp_path, ctx, "clip_r2")
    _import(tmp_path, "clip_r2", _push(tmp_path / "second", OWNER, baseline=WRITTEN))
    h = next(r for r in _rows(tmp_path) if r["cid"] == "clip_r2" and r["n"] == 1)["history"]
    assert h["from"] == "kept" and [d["text"] for d in h["drafts"]] == list(d[0] for d in DRAFTS.values()) and len(h["blocks"]) == 2


def test_a_copy_made_before_histories_existed_is_read_from_the_clip_on_the_fly(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_traces(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "first", WRITTEN, baseline=WRITTEN))
    path = ctx.clip_dir / outcomes.RUN_FILE
    old = json.loads(path.read_text(encoding="utf-8"))
    old.pop("history")
    old["doubts"] = [{k: v for k, v in d.items() if k not in ("id", "cue_id", "dropped")} for d in old["doubts"]]      # the 12-12 shape
    path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    (tmp_path / outcomes.FILE).unlink()
    _import(tmp_path, "clip", _push(tmp_path / "second", OWNER, baseline=WRITTEN))
    h = _history(_rows(tmp_path), 1)
    assert h["from"] == "clip" and len(h["blocks"]) == 2 and h["stages"] is None and "rewritten" in h["stages_missing"]


def test_without_traces_the_row_says_why_it_has_no_history(tmp_path):
    ctx = _ctx(tmp_path)
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text(_srt(WRITTEN), encoding="utf-8")
    (ctx.clip_dir / "subs/doubts.json").write_text(json.dumps([{"id": f"d00{i}", "final_text": t} for i, t in enumerate(WRITTEN, 1)]), encoding="utf-8")
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    assert {r["history"]["from"] for r in _rows(tmp_path)} == {"no-traces"}


def test_the_stages_after_the_vote_are_listed_with_what_each_changed(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_traces(ctx)
    (ctx.clip_dir / "subs/name_consistency.json").write_text(json.dumps({"changes": [{"from": "熊老", "to": "熊猫", "group": "g1", "cue_id": 1, "doubt_id": "d001"}]}), encoding="utf-8")
    (ctx.clip_dir / "subs/entity_settle.json").write_text(json.dumps({"changes": [{"cue": 2, "from": "他", "to": "她", "binding": "p1"}], "nouns": {"changes": []}}), encoding="utf-8")
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    rows = _rows(tmp_path)
    assert _history(rows, 1)["stages"] == [{"stage": "name_consistency", "before": "熊老", "after": "熊猫", "group": "g1"}]
    assert _history(rows, 2)["stages"] == [{"stage": "entity_pronoun", "before": "他", "after": "她", "binding": "p1"}]
    assert _history(rows, 3)["stages"] == []


def test_the_trace_run_takes_its_rows_from_the_one_reader_of_the_traces(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_traces(ctx, doubts=False)
    run = outcomes._trace_run(ctx.clip_dir)
    voted, _record = playbook_vote.merge([json.loads((ctx.clip_dir / f"subs/agent-trace{'.' + t if t else ''}.json").read_text(encoding="utf-8"))["final_rows"] for t in DRAFTS])
    assert [d["final_text"] for d in run["doubts"]] == [r["final_text"] for r in voted if not r["drop"]]
    assert [d["id"] for d in run["doubts"]] == ["d001", "d002", "d003"]


def test_the_judgements_are_computed_from_a_history_and_the_owner_s_text():
    h = {"free": {"bcut": "谢谢你喜欢熊老个", "jianying": "谢谢你喜欢熊猫"}, "drafts": [{"run": "a", "text": "谢谢你喜欢熊老哥"}], "hybrid_draft": None,
         "blocks": [{"run": "a", "round": "heard", "audio": [1, 4], "listeners": [{"listener": "38m", "ok": True, "text": "谢谢你喜欢熊猫"}]}]}
    assert sentence_history.followed(h, "谢谢你喜欢熊老哥") == ["draft:a"]
    assert sentence_history.error_stage(h, "谢谢你喜欢熊老哥", "谢谢你喜欢熊猫") == "context-some-sources-right"
    assert sentence_history.error_stage(h, "谢谢你喜欢熊老哥", "谢谢你喜欢熊猫", heard_truth=True) == "owner-heard-truth"
    assert sentence_history.error_stage(h, "谢谢你喜欢熊猫", "谢谢你喜欢熊猫") == "right"
    assert sentence_history.error_stage({**h, "blocks": []}, "谢谢你喜欢熊老哥", "谢谢你喜欢熊猫") == "never-doubted"
    assert sentence_history.error_stage({**h, "blocks": [{**h["blocks"][0], "round": "asr"}]}, "谢谢你喜欢熊老哥", "谢谢你喜欢熊猫") == "first-round"
    assert sentence_history.error_stage(h, "谢谢你喜欢熊老哥", "谢谢你喜欢熊猫哥哥哥") == "no-source-right"
    every = {**h, "free": {"bcut": "谢谢你喜欢熊猫"}}
    assert sentence_history.error_stage(every, "谢谢你喜欢熊老哥", "谢谢你喜欢熊猫") == "context-all-sources-right"
    assert sentence_history.error_stage(h, "两秒", "2秒") == "not-listening"
