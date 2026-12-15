"""Entity settlement: the model says who each pronoun points at, code decides and writes the glyph.

What the tests pin: the model sees no pronoun glyph (they are masked) and never writes one; the glyph of an object is
decided by evidence in a fixed priority and, failing that, by the channel's own class default (read from its section,
not from code); a group the model calls mixed or of unknown gender gets the channel's glyph for such a group (他们 / 她们 in
§六 today), and open items reach PROCESS; a
failed call suspends the whole clip (not a terminal failure, not packaged); only recorded spans are ever touched.

Synthetic texts only.
"""

from __future__ import annotations

import json

import pytest
from fakes import FakeRemote, make_ctx

from src.autoslice.knowledge_graph import Graph, load_graph
from src.autoslice.manual_lane import entity_pronoun as ep
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import step_io
from src.autoslice.manual_lane.runner import StepOutcome

DEFAULTS = ep.load_class_defaults(step_io.PKG_ROOT)


class ScriptCpa:
    """Answers the entity-settle call with `answer(prompt)` (a dict) or fails (`down`)."""

    def __init__(self, answer=None, *, down=False, raw=None):
        self.answer, self.down, self.raw = answer, down, raw
        self.prompts: list[str] = []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None):
        self.prompts.append(prompt_text)
        base = {"call_id": call_id, "model": model, "effort": effort, "elapsed_s": 0.1}
        if self.down:
            return {**base, "rc": 1, "response_text": "", "stderr_tail": "CPA_HTTP_ERROR (fake)"}
        text = self.raw if self.raw is not None else json.dumps(self.answer(prompt_text) if callable(self.answer)
                                                                else self.answer, ensure_ascii=False)
        return {**base, "rc": 0, "response_text": text, "stderr_tail": ""}


def srt(rows):
    return "\n".join(f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\n{t}\n" for i, t in enumerate(rows, 1))


def clip(tmp_path, rows, cpa, *, speaker=True):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(rows), encoding="utf-8")
    if speaker:
        (ctx.clip_dir / "speaker").mkdir()
        (ctx.clip_dir / "speaker/speaker.srt").write_text(srt([f"[甲] {t}" for t in rows]), encoding="utf-8")
    return ctx


def bind(**objects):
    """An answer binding each mark to the object `objects` names for it (p001=...), the rest p-ids as NOT_PRONOUN."""
    return {"bindings": [{"id": k, "object": v, "why": "测试"} for k, v in objects.items()]}


def table():
    return [es.Obj("o1", "HOST", ["李豆沙"], class_ref="session:host"),
            es.Obj("o2", "COLLAB", ["雾深Girimi"], class_ref="session:guest:雾深Girimi")]


def run_rows(rows, answer, **kw):
    """`run` on a throw-away clip directory with the standard table."""
    import tempfile
    from pathlib import Path

    return run(Path(tempfile.mkdtemp(prefix="es-")), rows, answer, None, **kw)


def run(tmp_path, rows, answer, tbl=None, **kw):
    ctx = clip(tmp_path, rows, ScriptCpa(answer))
    texts = list(rows)
    return ctx, es.settle(ctx, texts, tbl if tbl is not None else table(), DEFAULTS, **kw)


# ----- what the model sees and what code writes -----------------------------------------------------------------
def test_the_model_sees_no_pronoun_glyph_and_the_code_picks_the_glyph(tmp_path):
    rows = ["他今天来了，他说想你", "雾深说她在路上"]
    ctx, res = run(tmp_path, rows, bind(p001="o1", p002="o1", p003="o2"))
    prompt = ctx.adapters.cpa.prompts[0]
    shown = prompt.split("## 整片字幕")[1].split("## 怎么答")[0]
    assert "〔p001〕今天来了，〔p002〕说想你" in shown and not ep.PRONOUN_RE.search(shown)
    # the draft wrote 他 for the host; the channel default for the host is 她, and code writes it
    assert res.texts == ["她今天来了，她说想你", "雾深说她在路上"]
    assert [c["to"] for c in res.record["changes"]] == ["她", "她"]
    assert all(b["state"] == "default" for b in res.record["bindings"])


def test_only_the_recorded_spans_change(tmp_path):
    rows = ["他说其他人都来了，他人不算，TA们走了"]
    _ctx, res = run(tmp_path, rows, {"bindings": [{"id": "p001", "object": "o1", "why": ""},
                                                    {"id": "p002", "object": "NOT_PRONOUN", "why": "他人是一个词"},
                                                    {"id": "p003", "object": "o2", "why": ""}]})
    assert res.texts == ["她说其他人都来了，他人不算，她们走了"]
    assert {b["id"]: b["state"] for b in res.record["bindings"]}["p002"] == "not_pronoun"
    assert ep.mask(res.texts, ep.enumerate_pronouns(res.texts)) == ["〔p001〕说其他人都来了，〔p002〕人不算，〔p003〕走了"]


def test_no_pronoun_means_no_call_and_an_empty_record(tmp_path):
    ctx, res = run(tmp_path, ["没有代词的一句"], None)
    assert ctx.adapters.cpa.prompts == [] and res.texts == ["没有代词的一句"]
    assert res.record["bindings"] == [] and res.record["status"] == "settled"


# ----- the decision ---------------------------------------------------------------------------------------------
def obj(cls, *evidence):
    o = es.Obj("o9", cls, evidence=list(evidence))
    es.decide(o, DEFAULTS)
    return o


def ev(kind, gender):
    return es.Evidence(kind, gender, ref="x")


def test_evidence_priority_is_graph_observed_search_clip_then_class_default():
    best_first = [("graph", "M"), ("observed", "O"), ("search", "F"), ("clip", "U")]
    for n in range(len(best_first)):
        o = obj("NAMED", *(ev(k, g) for k, g in reversed(best_first[n:])))     # given worst first, to show order is not input order
        assert (o.basis, o.gender) == best_first[n]
    assert (obj("NAMED").basis, obj("NAMED").gender) == ("no_gender", "")      # named, nothing found: no gender, not TA


def test_defaults_per_class_come_from_the_channel_section():
    assert [obj(c).gender for c in ("THING", "HOST", "COLLAB", "VIEWERS", "FRIEND", "ANON", "FICTIVE", "NAMED")] == \
        ["O", "F", "F", "M", "F", "U", "U", ""]      # NAMED: the channel says "look it up", it has no glyph of its own
    flipped = {**DEFAULTS, "HOST": "M"}
    o = es.Obj("o1", "HOST")
    es.decide(o, flipped)
    assert o.gender == "M"      # another channel's section decides otherwise; no glyph is fixed in the code


def test_conflicting_evidence_at_one_level_leaves_the_glyph_and_is_open(tmp_path):
    o = obj("NAMED", ev("graph", "F"), ev("graph", "M"))
    assert o.basis == "conflict"
    _ctx, res = run(tmp_path, ["他来了"], bind(p001="o9"), [o])
    assert res.texts == ["他来了"] and res.record["bindings"][0]["state"] == "open"


def test_clip_claim_needs_a_real_quote_and_then_decides(tmp_path):
    rows = ["小室说她是女生", "他们一起去"]
    good = {"objects": [{"id": "n1", "class": "NAMED", "names": ["小室"], "group": "single",
                         "gender_claim": {"value": "F", "cue": 1, "quote": "是女生"}}],
            "bindings": [{"id": "p001", "object": "n1", "why": ""}, {"id": "p002", "object": "n1", "why": ""}]}
    _ctx, res = run(tmp_path, ["小室说他是女生", "小室走了"], {**good, "bindings": good["bindings"][:1]}, [])
    assert res.texts[0] == "小室说她是女生" and res.record["objects"][0]["basis"] == "clip"
    bad = json.loads(json.dumps(good))
    bad["objects"][0]["gender_claim"]["quote"] = "是个姑娘"
    ctx = clip(tmp_path / "bad", rows, ScriptCpa(bad))
    with pytest.raises(es.EntitySettleFailed):
        es.settle(ctx, rows, [], DEFAULTS)


def test_search_evidence_comes_through_the_lookup_seam_only_for_a_named_person(tmp_path):
    answer = {"objects": [{"id": "n1", "class": "NAMED", "names": ["某某"], "group": "single", "needs_lookup": True}],
              "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
    asked: list[str] = []

    def lookup(o, _masked):
        asked.append(o.names[0])
        return [es.Evidence("search", "M", ref="https://example.test/p", quote="他是男演员")]

    _c, with_lookup = run(tmp_path / "a", ["某某来了，他笑了"], answer, [], lookup=lookup)
    _c, without = run(tmp_path / "b", ["某某来了，他笑了"], answer, [])
    assert asked == ["某某"] and with_lookup.texts == ["某某来了，他笑了"] and with_lookup.record["objects"][0]["basis"] == "search"
    # no lookup found a gender: the channel gives a named person no glyph of its own, so the draft stays and is open
    assert without.texts == ["某某来了，他笑了"] and without.record["objects"][0]["basis"] == "no_gender"
    assert without.record["bindings"][0]["state"] == "open" and without.record["bindings"][0]["kept"] == "no_gender"


# ----- groups: the channel says what a mixed group and a group of unknown gender are called --------------------------
PARENTS = {"kind": "common", "text": "家长"}
NOBODY = {"kind": "common", "text": "某个组合"}      # a reason that names no common-sense mixed kind


def _group(tmp_path, rows, group, cls="ANON", table_=None, reason=PARENTS):
    """A new group object the model calls `group` (mixed carries `reason` unless None), every pronoun bound to it."""
    marks = sum(len(ep.enumerate_pronouns([r])) for r in rows)
    answer = {"objects": [{"id": "n1", "class": cls, "names": [], "group": group, **({"group_reason": reason} if reason else {})}],
              "bindings": [{"id": f"p{i:03d}", "object": "n1", "why": ""} for i in range(1, marks + 1)]}
    return run(tmp_path, rows, answer, table_)[1]


def test_a_mixed_group_is_written_as_the_channels_mixed_glyph_whatever_the_draft_wrote(tmp_path):
    res = _group(tmp_path, ["她们来了", "TA们走了", "他们笑了"], "mixed")
    assert res.texts == ["他们来了", "他们走了", "他们笑了"]
    assert [(c["from"], c["to"]) for c in res.record["changes"]] == [("她们", "他们"), ("TA们", "他们")]
    assert [b["state"] for b in res.record["bindings"]] == ["default"] * 3
    assert res.record["objects"][0]["basis"] == "group_rule" and "群体规则 MIXED" in res.record["bindings"][0]["source"]
    assert res.record["questions"][0]["state"] == "default"


def test_a_group_of_unknown_gender_is_written_as_the_channels_unknown_glyph_not_ta(tmp_path):
    res = _group(tmp_path, ["他们来了", "TA们走了", "她们笑了"], "unknown", reason=NOBODY)
    assert res.texts == ["她们来了", "她们走了", "她们笑了"]
    assert [(c["from"], c["to"]) for c in res.record["changes"]] == [("他们", "她们"), ("TA们", "她们")]
    assert "群体规则 UNKNOWN" in res.record["bindings"][0]["source"]
    assert any("群体规则 1" in ln for ln in es.process_lines(res.record))


def test_a_group_glyph_follows_the_channels_section_not_the_code(tmp_path):
    flipped = {**DEFAULTS, "MIXED": "F", "UNKNOWN": "M"}
    for group, rows, want, reason in (("mixed", ["他们来了"], ["她们来了"], PARENTS), ("unknown", ["她们来了"], ["他们来了"], NOBODY)):
        ctx = clip(tmp_path / group, rows, ScriptCpa({"objects": [{"id": "n1", "class": "ANON", "names": [], "group": group,
                                                                    "group_reason": reason}],
                                                      "bindings": [{"id": "p001", "object": "n1", "why": ""}]}))
        assert es.settle(ctx, rows, table(), flipped).texts == want


def test_a_class_that_has_its_own_glyph_keeps_it_except_that_a_mixed_group_is_mixed(tmp_path):
    for cls, group, rows, want in (("VIEWERS", "unknown", ["她们刷了弹幕"], ["他们刷了弹幕"]),
                                   ("FRIEND", "unknown", ["他们是朋友"], ["她们是朋友"]),
                                   ("FRIEND", "mixed", ["她们是朋友"], ["他们是朋友"]),
                                   ("THING", "mixed", ["他们在叫"], ["它们在叫"]),
                                   ("COLLAB", "unknown", ["TA们是联动的"], ["她们是联动的"])):
        tbl = [es.Obj("o1", cls, ["某"], group=group, class_ref="graph:x", group_reason=PARENTS if group == "mixed" else {})]
        _ctx, res = run(tmp_path / f"{cls}-{group}", rows, bind(p001="o1"), tbl)
        assert res.texts == want, (cls, group)


def test_a_singular_pronoun_is_still_ta_and_a_group_rule_does_not_reach_it(tmp_path):
    # singular and unchanged: an anonymous person whose class has a source is TA, as before the group rule
    anon = es.Obj("o1", "ANON", ["那个人"], class_ref="graph:z")
    _ctx, res = run(tmp_path, ["他来了", "她们走了"], bind(p001="o1", p002="o1"), [anon])
    # §六 never writes TA们: a plural pronoun for a single unknown person is not settled, it stays as written and is open
    assert res.texts == ["TA来了", "她们走了"] and [b["state"] for b in res.record["bindings"]] == ["default", "open"]
    # a singular pronoun bound to a group object is not the group's glyph: kept and open
    res = _group(tmp_path / "g", ["他们种菜，他说这个根可以种"], "mixed", "FRIEND")
    assert res.texts == ["他们种菜，他说这个根可以种"]
    assert [b["state"] for b in res.record["bindings"]] == ["default", "open"] and res.record["bindings"][1]["kept"] == "group"


# ----- the reason a group is called mixed (admin ruling): a quote of the clip or a common-sense category -----
def test_a_mixed_group_with_a_common_sense_reason_is_mixed_and_the_reason_is_on_record(tmp_path):
    res = _group(tmp_path, ["她们来了"], "mixed")
    obj = res.record["objects"][0]
    assert res.texts == ["他们来了"] and obj["group"] == "mixed" and obj["group_reason"] == PARENTS and "group_note" not in obj
    assert "常识类别「家长」" in res.record["bindings"][0]["source"]


def test_a_mixed_group_with_a_clip_quote_for_reason_is_mixed_and_the_quote_is_on_record(tmp_path):
    reason = {"kind": "clip", "cue": 1, "quote": "一男一女"}
    res = _group(tmp_path, ["一男一女，她们来了"], "mixed", reason=reason)
    assert res.texts == ["一男一女，他们来了"] and res.record["objects"][0]["group_reason"] == reason
    assert "片内句1「一男一女」" in res.record["bindings"][0]["source"]


def test_a_group_without_a_reason_keeps_the_draft_and_is_open_and_says_so(tmp_path):
    # mixed without a reason is not claimed mixed (unknown), and unknown without a reason has no source: nothing is written
    for group in ("mixed", "unknown"):
        res = _group(tmp_path / group, ["他们来了", "TA们走了"], group, reason=None)
        obj = res.record["objects"][0]
        assert res.texts == ["他们来了", "TA们走了"] and res.record["changes"] == []
        assert obj["basis"] == "no_source" and "没有给理由" in obj["group_note"] and "group_reason" not in obj
        assert [(b["state"], b["kept"]) for b in res.record["bindings"]] == [("open", "no_source")] * 2
        assert [q["kind"] for q in res.record["questions"]][:1] == ["group"] and res.record["questions"][0]["note"] == obj["group_note"]
        assert any("没有给理由" in ln for ln in es.process_lines(res.record)) and any("群体的性别构成没有能核对的出处" in ln for ln in es.process_lines(res.record))


def test_a_group_of_unknown_gender_needs_a_reason_and_its_reason_is_checked_against_the_common_sense_mixed_kinds(tmp_path):
    res = _group(tmp_path / "n", ["他们来了"], "unknown", reason=NOBODY)      # a reason that proves nothing mixed: the unknown glyph
    assert res.texts == ["她们来了"] and "群体规则 UNKNOWN" in res.record["bindings"][0]["source"]
    res = _group(tmp_path / "p", ["她们来了"], "unknown", reason=PARENTS)      # the reason itself says parents: mixed after all
    obj = res.record["objects"][0]
    assert res.texts == ["他们来了"] and obj["group"] == "mixed" and "常识类别「家长」" in obj["group_note"]
    assert "群体规则 MIXED" in res.record["bindings"][0]["source"]


def test_a_mixed_collab_group_is_他们_only_when_its_reason_proves_it_mixed(tmp_path):
    for reason, want in ((PARENTS, "他们来了"), (None, "她们来了")):
        tbl = [es.Obj("o1", "COLLAB", ["嘉宾们"], group="mixed", class_ref="session:guest:嘉宾们",
                      group_reason=reason or {})]
        _ctx, res = run(tmp_path / str(bool(reason)), ["她们来了"], bind(p001="o1"), tbl)
        assert res.texts == [want], reason      # no reason: unknown, and a collab keeps its own class glyph (一律她们)


@pytest.mark.parametrize("reason, why", [
    ({"kind": "guess", "text": "感觉"}, "kind clip or common"), ("家长", "kind clip or common"),
    ({"kind": "common", "text": " "}, "needs its text"),
    ({"kind": "clip", "cue": 1, "quote": "不在句子里"}, "not a quote of the sentence"),
    ({"kind": "clip", "cue": 9, "quote": "一男一女"}, "not a quote of the sentence"),
    ({"kind": "clip", "cue": 1, "quote": "一"}, "not a quote of the sentence"),
])
def test_a_badly_formed_reason_is_a_broken_answer_not_a_silent_one(reason, why):
    texts = ["一男一女，他们来了"]
    occs = ep.enumerate_pronouns(texts)
    value = {"objects": [{"id": "n1", "class": "ANON", "names": [], "group": "mixed", "group_reason": reason}],
             "bindings": [{"id": "p001", "object": "n1"}]}
    assert why in es._problem(value, occs, ep.mask(texts, occs), set())
    value["objects"][0]["group_reason"] = {"kind": "clip", "cue": 1, "quote": "一男一女"}
    assert es._problem(value, occs, ep.mask(texts, occs), set()) == ""
    del value["objects"][0]["group_reason"]      # absent is no form error: the group is then treated as unknown
    assert es._problem(value, occs, ep.mask(texts, occs), set()) == ""


def test_a_plural_pronoun_for_one_unknown_person_keeps_its_glyph_and_is_open(tmp_path):
    anon = es.Obj("o1", "ANON", ["那个人"], class_ref="graph:z")
    _ctx, res = run(tmp_path, ["她们走了"], bind(p001="o1"), [anon])
    b = res.record["bindings"][0]
    assert res.texts == ["她们走了"] and (b["state"], b["kept"]) == ("open", "group")


def test_a_generic_or_ambiguous_group_pronoun_is_still_not_written(tmp_path):
    answer = {"objects": [{"id": "n1", "class": "ANON", "names": [], "group": "mixed", "group_reason": PARENTS}],
              "bindings": [{"id": "p001", "object": "n1", "why": "", "generic": True},
                           {"id": "p002", "object": "n1", "why": "", "also": ["o1"]}]}
    _ctx, res = run(tmp_path, ["她们说什么", "TA们来了"], answer)
    assert res.texts == ["她们说什么", "TA们来了"] and [b["kept"] for b in res.record["bindings"]] == ["generic", "ambiguous"]


def test_groups_with_a_class_default_the_channel_gives_are_written(tmp_path):
    rows = ["他们刷了弹幕", "她们是联动的", "它们在叫"]
    tbl = [es.Obj("o1", "VIEWERS", ["观众"], class_ref="graph:x"), es.Obj("o2", "COLLAB", ["嘉宾"], class_ref="session:guest:嘉宾"),
           es.Obj("o3", "THING", ["猫"], class_ref="graph:y")]
    _ctx, res = run(tmp_path, ["TA们刷了弹幕", "他们是联动的", "她们在叫"], bind(p001="o1", p002="o2", p003="o3"), tbl)
    assert res.texts == rows and [b["state"] for b in res.record["bindings"]] == ["default"] * 3


# ----- the ruling: a glyph is written only for one specific object whose gender has a source ----------
def test_a_class_that_is_only_the_models_guess_keeps_the_draft_and_is_open(tmp_path):
    answer = {"objects": [{"id": "n1", "class": "VIEWERS", "names": ["观众"], "group": "single"}],
              "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
    _ctx, res = run(tmp_path, ["她发了一条弹幕"], answer, [])
    b = res.record["bindings"][0]
    assert res.texts == ["她发了一条弹幕"] and b["state"] == "open" and b["kept"] == "guessed_class" and "source" not in b
    assert res.record["changes"] == [] and [q["kind"] for q in res.record["questions"]] == ["gender", "binding"]
    assert any("类别只是模型的猜测" in ln and "保留原字形" in ln for ln in es.process_lines(res.record))


def test_a_class_with_its_own_source_is_written_and_says_where_from(tmp_path):
    _ctx, res = run(tmp_path, ["他今天来了"], bind(p001="o1"))
    b = res.record["bindings"][0]
    assert res.texts == ["她今天来了"] and b["state"] == "default" and "session:host" in b["source"]


def test_a_graph_person_without_a_recorded_gender_is_not_turned_into_TA(tmp_path):
    """R1 : xxsk, kmx, 奈奈莉娅 are graph nodes with no pronoun; the class NAMED is evidenced but the channel's
    rule for it is "look it up", so with nothing found there is no gender and the draft stays (it was TA before)."""
    named = es.Obj("o1", "NAMED", ["某某"], class_ref="graph:person:某某")
    _ctx, res = run(tmp_path, ["她来了，他们走了"], bind(p001="o1", p002="o1"), [named])
    assert res.texts == ["她来了，他们走了"] and res.record["changes"] == []
    assert [(b["state"], b["kept"]) for b in res.record["bindings"]] == [("open", "no_gender")] * 2
    assert any("没有查到性别" in ln or "有名有姓但没有查到性别" in ln for ln in es.process_lines(res.record))


def test_a_pronoun_the_model_calls_ambiguous_or_generic_is_never_rewritten(tmp_path):
    rows = ["他说好", "他们说好", "他笑了"]
    answer = {"bindings": [{"id": "p001", "object": "o1", "also": ["o2"], "why": "两个人都说得通"},
                           {"id": "p002", "object": "o1", "generic": True, "why": "泛指"},
                           {"id": "p003", "object": "o1", "why": ""}]}
    _ctx, res = run(tmp_path, rows, answer)
    got = {b["id"]: b for b in res.record["bindings"]}
    assert res.texts == ["他说好", "他们说好", "她笑了"]
    assert (got["p001"]["state"], got["p001"]["kept"]) == ("open", "ambiguous") and got["p001"]["also"] == ["o2"]
    assert (got["p002"]["state"], got["p002"]["kept"]) == ("open", "generic")
    assert [q["reason"] for q in res.record["questions"] if q["kind"] == "binding"] == ["ambiguous", "generic"]
    assert len([ln for ln in es.process_lines(res.record) if ln.startswith("实体定案待定（open）")]) == 2


def test_every_change_carries_its_source_and_every_kept_pronoun_its_reason(tmp_path):
    rows = ["小室说他是女生，他来了", "某某来了，她笑了，他们走了"]
    answer = {"objects": [{"id": "n1", "class": "NAMED", "names": ["小室"], "group": "single",
                           "gender_claim": {"value": "F", "cue": 1, "quote": "是女生"}},
                          {"id": "n2", "class": "FRIEND", "names": ["某某"], "group": "single"}],
              "bindings": [{"id": "p001", "object": "n1", "why": ""}, {"id": "p002", "object": "o1", "why": ""},
                           {"id": "p003", "object": "n2", "why": ""}, {"id": "p004", "object": "n2", "why": ""}]}
    _ctx, res = run(tmp_path, rows, answer)
    for b in res.record["bindings"]:
        assert bool(b.get("source")) != bool(b.get("kept")), b      # a source for what is written, a reason for what is not
    assert [b["source"] for b in res.record["bindings"] if b["changed"]] == ["clip:句1「是女生」", "类默认 HOST（类别出处 session:host）"]


def test_an_also_that_names_nothing_is_refused():
    texts = ["他来了"]
    occs = ep.enumerate_pronouns(texts)
    bad = {"bindings": [{"id": "p001", "object": "o1", "also": ["o9"]}]}
    assert "`also`" in es._problem(bad, occs, ep.mask(texts, occs), {"o1"})
    assert "`generic`" in es._problem({"bindings": [{"id": "p001", "object": "o1", "generic": "yes"}]}, occs, ep.mask(texts, occs), {"o1"})


# ----- the answer's contract ------------------------------------------------------------------------------------
@pytest.mark.parametrize("answer, why", [
    ({"bindings": [{"id": "p001", "object": "o1"}]}, "answered marks"),                                  # p002 missing
    ({"bindings": [{"id": "p001", "object": "o1"}, {"id": "p002", "object": "o1"}, {"id": "p003", "object": "o1"}]}, "answered marks"),
    ({"bindings": [{"id": "p001", "object": "o1"}, {"id": "p001", "object": "o1"}]}, "answered marks"),
    ({"bindings": [{"id": "p001", "object": "o1"}, {"id": "p002", "object": "o7"}]}, "does not exist"),
    ({"bindings": [{"id": "p001", "object": "o1"}, {"id": "p002", "object": "o1"}],
      "objects": [{"id": "o1", "class": "HOST"}]}, "used twice"),
    ({"bindings": [{"id": "p001", "object": "n1"}, {"id": "p002", "object": "n1"}],
      "objects": [{"id": "n1", "class": "WIZARD"}]}, "unknown class"),
    ({"bindings": "no"}, "no bindings"),
])
def test_an_answer_that_breaks_the_contract_is_refused(answer, why):
    texts = ["他来了，她走了"]
    assert why in es._problem(answer, ep.enumerate_pronouns(texts), ep.mask(texts, ep.enumerate_pronouns(texts)), {"o1", "o2"})


# ----- the step: record, PROCESS, suspension --------------------------------------------------------------------
def step(tmp_path, rows, cpa, **kw):
    ctx = clip(tmp_path, rows, cpa, speaker=kw.get("speaker", True))
    outcome = es.settle_step3(ctx, StepOutcome(True), imported=kw.get("imported"), graph=Graph([], []),
                              lookup=kw.get("lookup"))
    return ctx, outcome


def test_the_step_rewrites_final_srt_and_records(tmp_path):
    rows = ["他今天来了", "没有代词", "你们看他们"]
    ctx, out = step(tmp_path, rows, ScriptCpa(bind(p001="o1", p002="o2")))
    assert out.ok and out.process[0].startswith("实体定案：代词 2 处，改 2 处（他→她、他们→她们）")
    final = (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert "她今天来了" in final and "没有代词" in final and "你们看她们" in final and "他" not in final
    rec = es.load(ctx.clip_dir)
    assert rec["status"] == "settled" and out.products["entity_settle"].endswith("subs/entity_settle.json")
    assert [(b["before"], b["token"], b["object"]) for b in rec["bindings"]] == [("他", "她", "o1"), ("他们", "她们", "o2")]


OWNER_IMPORT = {"source": "push", "from": "x", "authority": "human", "files": {}, "at": "t", "decided_by": "owner"}


def test_an_owner_decided_import_keeps_its_pronouns_and_asks_nobody(tmp_path):
    ctx, out = step(tmp_path, ["他来了", "没有代词"], ScriptCpa(down=True), imported=OWNER_IMPORT)
    assert out.ok and ctx.adapters.cpa.prompts == []
    rec = es.load(ctx.clip_dir)
    assert rec["status"] == "settled" and rec["human"] == [1] and rec["bindings"] == []
    assert (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8") == srt(["他来了", "没有代词"])
    assert es.unsettled(ctx) == ""      # what the owner decided is not asked about again


def test_a_machine_made_import_is_settled_like_any_clip(tmp_path):
    machine = {k: v for k, v in OWNER_IMPORT.items() if k != "decided_by"}
    ctx, out = step(tmp_path, ["他来了"], ScriptCpa(bind(p001="o1")), imported=machine)
    assert out.ok and es.load(ctx.clip_dir)["human"] == []
    assert "她来了" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


def test_a_failed_call_suspends_the_whole_clip_and_changes_nothing(tmp_path):
    rows = ["他来了"]
    ctx, out = step(tmp_path, rows, ScriptCpa(down=True))
    assert not out.ok and out.reason == es.SUSPENDED == "ENTITY_SETTLE_SUSPENDED"
    assert (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8") == srt(rows)
    rec = es.load(ctx.clip_dir)
    assert rec["status"] == "suspended" and rec["error"]
    # what the auto round reads: a stop that carries a failed call is waiting for the provider, not stuck.  The step is
    # recorded in the clip's state as the runner records it (runner: state.record), and the round reads that state.
    from src.autoslice.manual_lane import auto_run
    ctx.state.record("subtitles", ok=out.ok, reason=out.reason, products=out.products, cpa=out.cpa, note=out.note)
    assert auto_run.provider_failed(ctx.state, "subtitles")
    # and the check before packaging sees an unsettled clip
    assert es.unsettled(ctx)


def test_an_answer_that_never_fits_also_suspends(tmp_path):
    ctx, out = step(tmp_path, ["他来了"], ScriptCpa(raw='{"bindings": []}'))
    assert not out.ok and out.reason == es.SUSPENDED


def test_a_glyph_that_does_not_fit_its_lines_holds_the_clip_and_nothing_is_cut(tmp_path):
    """A full two-line sentence (2 x 18 columns): 他 -> TA is one column more than the display allows."""
    full = "我就一直在那看着他在楼下和别人说话说了很久很久都没有回来，后来才发现啊呀"       # 36 characters, one pronoun
    assert len(full) == 36 and full.count("他") == 1
    answer = {"objects": [{"id": "n1", "class": "NAMED", "names": ["某人"], "group": "single", "needs_lookup": True}],
              "bindings": [{"id": "p001", "object": "n1", "why": ""}]}

    def unknown(_o, _masked):      # a found person whose gender the source does not give -> TA
        return [es.Evidence("search", "U", ref="https://example.test/p", quote="性别不详")]

    ctx, out = step(tmp_path, [full], ScriptCpa(answer), lookup=unknown)
    assert not out.ok and out.reason == es.FAILED == "ENTITY_SETTLE_FAILED"
    assert "放不进" in out.note
    assert (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8") == srt([full])      # nothing written, nothing cut
    rec = es.load(ctx.clip_dir)
    assert rec["status"] == "suspended" and "放不进" in rec["error"]
    assert es.unsettled(ctx)      # and the package check still refuses the clip
    # the same sentence with a glyph of the same width fits and is settled
    host = {"bindings": [{"id": "p001", "object": "o1", "why": ""}]}
    ctx2, ok = step(tmp_path / "fits", [full], ScriptCpa(host))
    assert ok.ok and "她" in (ctx2.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


def test_an_open_pronoun_that_leaves_the_object_unclear_blocks_and_an_old_record_does_not(tmp_path):
    ctx, out = step(tmp_path / "amb", ["他今天来了"], ScriptCpa({"bindings": [{"id": "p001", "object": "o1", "also": ["o2"], "why": ""}]}))
    assert out.ok and es.load(ctx.clip_dir)["bindings"][0]["affects_meaning"] is True
    assert "影响意思" in es.unsettled(ctx)
    old = {k: v for k, v in es.load(ctx.clip_dir).items() if k != "version"}      # a record of an older version: exempt
    es.save(ctx.clip_dir, old)
    assert es.unsettled(ctx) == ""


def test_an_open_plural_pronoun_never_blocks_the_clip_even_when_ambiguous_or_legacy_flagged(tmp_path):
    ctx, out = step(
        tmp_path / "plural",
        ["她们以为我要把抽奖挪到明天", "TA们走了"],
        ScriptCpa({"bindings": [
            {"id": "p001", "object": "o1", "also": ["o2"], "why": "观众或工作人员都说得通"},
            {"id": "p002", "object": "o1", "also": ["o2"], "why": "两组人都可能"},
        ]}),
    )
    assert out.ok
    rec = es.load(ctx.clip_dir)
    assert [(b["state"], b["kept"], b["affects_meaning"]) for b in rec["bindings"]] == [
        ("open", "ambiguous", False),
        ("open", "ambiguous", False),
    ]
    assert es.unsettled(ctx) == ""
    assert not any("ENTITY_UNSETTLED" in ln for ln in es.process_lines(rec))
    # A pre-fix v2 record on disk that still stored affects_meaning=True on a plural pronoun is also let through.
    rec["bindings"][0]["affects_meaning"] = True
    es.save(ctx.clip_dir, rec)
    assert es.unsettled(ctx) == ""
    assert not any("ENTITY_UNSETTLED" in ln for ln in es.process_lines(es.load(ctx.clip_dir)))


def test_the_package_check_blocks_only_a_settlement_that_did_not_run(tmp_path):
    # open items that do not change WHICH object is meant (a generic word, a gender nobody found): the settlement ran, the
    # check passes; one that does (bound to two possible people) blocks (admin, es.affects_meaning)
    ctx, out = step(tmp_path / "open", ["他今天来了，他们说话"],
                    ScriptCpa({"bindings": [{"id": "p001", "object": "o1", "generic": True, "why": ""},
                                            {"id": "p002", "object": "o2", "generic": True, "why": ""}]}))
    assert out.ok
    rec = es.load(ctx.clip_dir)
    assert [b["state"] for b in rec["bindings"]] == ["open", "open"] and rec["questions"]
    assert [b["affects_meaning"] for b in rec["bindings"]] == [False, False]
    assert es.unsettled(ctx) == ""
    # a later edit of a sentence is not this check's business any more (the review settles what it edits itself)
    final = ctx.clip_dir / "subs/final.srt"
    final.write_text(final.read_text(encoding="utf-8").replace("他今天", "她今天"), encoding="utf-8")
    assert es.unsettled(ctx) == ""
    # the call failed: the record says suspended, the check blocks
    down, out = step(tmp_path / "down", ["他今天来了"], ScriptCpa(down=True))
    assert not out.ok and "suspended" in es.unsettled(down)
    # the step never ran on a clip that holds a pronoun: no record, the check blocks; without a pronoun nothing to settle
    (ctx.clip_dir / es.FILE).unlink()
    assert "没有执行" in es.unsettled(ctx)
    final.write_text(srt(["没有代词"]), encoding="utf-8")
    (ctx.clip_dir / "speaker/speaker.srt").unlink(missing_ok=True)
    assert es.unsettled(ctx) == ""


# ----- step 9: what the review rewrote ---------------------------------------------------------------------------
def review_edit(tmp_path, new_text, cpa):
    from src.autoslice.manual_lane import subtitle_track

    ctx, out = step(tmp_path, ["他今天来了", "第二句"], ScriptCpa(bind(p001="o1")))
    assert out.ok
    track = subtitle_track.read_track(ctx.clip_dir)
    ctx.adapters.cpa = cpa
    changed = {"cpa": [], "skipped": []}
    return ctx, track, changed, es.settle_edits(ctx, {1: dict(track[0], text=new_text)}, track, changed, graph=Graph([], []))


def test_a_sentence_the_review_rewrote_is_settled_again_and_recorded(tmp_path):
    ctx, _track, changed, edited = review_edit(tmp_path, "他今天又来了", ScriptCpa(bind(p001="o1")))
    assert edited[1]["text"] == "她今天又来了" and changed["skipped"] == [] and len(changed["cpa"]) == 1
    rec = es.load(ctx.clip_dir)
    assert rec["review"][0]["cues"] == [1] and rec["review"][0]["bindings"][0]["token"] == "她"
    # the clip written as the review leaves it is settled for the package check
    (ctx.clip_dir / "subs/final.srt").write_text(srt(["她今天又来了", "第二句"]), encoding="utf-8")
    (ctx.clip_dir / "speaker/speaker.srt").write_text(srt(["[甲] 她今天又来了", "[甲] 第二句"]), encoding="utf-8")
    assert es.unsettled(ctx) == ""


def test_a_review_rewrite_that_cannot_be_settled_stays_as_written_and_the_package_check_refuses_it(tmp_path):
    ctx, _track, changed, edited = review_edit(tmp_path, "他今天又来了", ScriptCpa(down=True))
    assert edited[1]["text"] == "他今天又来了" and "not settled for pronouns" in changed["skipped"][0]
    assert es.load(ctx.clip_dir)["review_failed"] and "复核后的实体定案没有跑成" in es.unsettled(ctx)


def test_a_review_rewrite_without_a_pronoun_asks_nobody(tmp_path):
    cpa = ScriptCpa(down=True)
    _ctx, _track, changed, edited = review_edit(tmp_path, "第二句改了", cpa)
    assert edited[1]["text"] == "第二句改了" and cpa.prompts == [] and changed["skipped"] == []


# ----- the objects the clip is known to have --------------------------------------------------------------------
def test_the_object_table_has_host_guests_and_graph_people(tmp_path):
    root = tmp_path / "g"
    (root / "knowledge").mkdir(parents=True)
    src = [{"kind": "owner", "ref": "test", "at": None}]
    nodes = [{"id": "person:甲乙", "kind": "person", "names": {"display": "甲乙"}, "aliases": [], "summary": "测试人物",
              "status": "accepted", "sources": src, "pronoun": "他"},
             {"id": "person:丙丁", "kind": "person", "names": {"display": "丙丁"}, "aliases": [], "summary": "",
              "status": "candidate", "sources": src, "pronoun": "他"}]
    (root / "knowledge/nodes.jsonl").write_text("".join(json.dumps(n, ensure_ascii=False) + "\n" for n in nodes), encoding="utf-8")
    (root / "knowledge/edges.jsonl").write_text("", encoding="utf-8")
    ctx = clip(tmp_path / "c", ["甲乙和丙丁来了"], ScriptCpa())
    got = es.object_table(ctx, ["甲乙和丙丁来了"], load_graph(root))
    assert [(o.id, o.cls, o.names) for o in got] == [("o1", "HOST", ["李豆沙"]), ("o2", "COLLAB", ["雾深Girimi"]),
                                                      ("o3", "NAMED", ["丙丁"]), ("o4", "NAMED", ["甲乙"])]      # graph id order
    assert got[2].evidence == [] and [e.gender for e in got[3].evidence] == ["M"]      # a candidate node decides nothing
    es.decide(got[3], DEFAULTS)
    assert got[3].basis == "graph" and got[3].summary == "测试人物"


def test_the_purpose_is_registered_so_no_unregistered_note_is_written():
    from src.autoslice.manual_lane.lane_rules import rules

    entry = rules("effort")["purposes"][es.PURPOSE]
    assert entry.get("model", rules("cpa")["model"]) == rules("cpa")["model"] and entry["effort"] == "medium" and entry["reason"] and entry["source"]
    assert es.PURPOSE in rules("veto")["purposes"]
    assert step_io._cpa_settings_of(es.PURPOSE)[3] == ""      # the PROCESS line for an unregistered purpose is empty


def test_a_graph_person_with_a_pronoun_is_a_known_object_even_when_it_is_no_detection_name(tmp_path):
    """R1 on a published clip : 小室 carries detection_name=false in the graph (a plain-word risk for the
    spelling detector), so the object table lacked her and the model made a new object that defaulted to TA."""
    root = tmp_path / "g"
    (root / "knowledge").mkdir(parents=True)
    src = [{"kind": "owner", "ref": "test", "at": None}]
    node = {"id": "term:某词", "kind": "term", "names": {"display": "某词"}, "aliases": [], "summary": "测试人物", "status": "accepted",
            "sources": src, "pronoun": "她", "subtitle": {"detection_name": False, "role": "词形", "variants": ["某词"]}}
    (root / "knowledge/nodes.jsonl").write_text(json.dumps(node, ensure_ascii=False) + "\n", encoding="utf-8")
    (root / "knowledge/edges.jsonl").write_text("", encoding="utf-8")
    ctx = clip(tmp_path / "c", ["某词来了"], ScriptCpa())
    got = es.object_table(ctx, ["某词来了"], load_graph(root))
    graph_person = next(o for o in got if o.names == ["某词"])
    es.decide(graph_person, DEFAULTS)
    assert (graph_person.basis, graph_person.gender) == ("graph", "F")


def test_a_single_member_of_a_mixed_group_is_open(tmp_path):
    """R1: 他们种菜…他说 (the grandparents, mixed): the singular follows the group object, whose gender is unknown."""
    answer = {"objects": [{"id": "n1", "class": "FRIEND", "names": ["爷爷奶奶"], "group": "mixed", "group_reason": PARENTS}],
              "bindings": [{"id": "p001", "object": "n1", "why": ""}, {"id": "p002", "object": "n1", "why": ""}]}
    _ctx, res = run(tmp_path, ["他们种菜，他说这个根可以种"], answer, [])
    assert res.texts == ["他们种菜，他说这个根可以种"] and [b["state"] for b in res.record["bindings"]] == ["default", "open"]


# ----- a person the graph knows is never made new (bind_known) ---------------------------------------------------
def _new(names, cls="ANON", group="single"):
    return {"id": "n1", "class": cls, "names": names, "group": group}


def _graph():
    from src.autoslice.manual_lane import knowledge_observe

    return knowledge_observe.graph()


def test_a_new_object_named_like_a_graph_person_is_that_person_not_a_new_one():
    """R1 (aug210739): the model made a new object "142" for the person the graph has as person:142 / person:伊索尔 (one person
    by an accepted alias_of edge) and the pronouns were `guessed_class`, never looked up."""
    asked = []

    def lookup(obj, _masked):
        asked.append((obj.node, obj.names))
        return []

    answer = {"objects": [_new(["142"])], "bindings": [{"id": "p001", "object": "n1", "why": ""}, {"id": "p002", "object": "n1", "why": ""}]}
    _ctx, res = run_rows(["但是他就是不肯跟我抱", "我想，我想跟他说"], answer, graph=_graph(), lookup=lookup)
    obj = res.record["objects"][0]
    assert (obj["class"], obj["id"]) == ("NAMED", "n1") and obj["names"] == ["142"]
    assert asked == [("person:142", ["142"])]      # asked about the graph's person: nothing known of the gender -> looked up
    assert [(b["state"], b["kept"]) for b in res.record["bindings"]] == [("open", "no_gender")] * 2      # not guessed_class
    assert res.texts == ["但是他就是不肯跟我抱", "我想，我想跟他说"]


def test_every_spelling_of_a_graph_person_binds_to_the_node_alias_and_canonical_forms_included():
    for name, node in [("尾幼", "person:尾幼"), ("阿尾", "person:尾幼"), ("萱师傅", "person:萱萱卡娅"),      # name, alias, another alias
                       ("一四二", "person:142"), ("伊索尔", "person:142")]:      # written differently: the canonical form is 142
        seen = []
        answer = {"objects": [_new([name])], "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
        _ctx, res = run_rows(["他来了"], answer, graph=_graph(), lookup=lambda o, _m, seen=seen: seen.append(o.node) or [])
        assert seen == [node] and res.record["objects"][0]["class"] == "NAMED", name


def test_a_name_that_fits_no_one_or_two_different_people_stays_a_new_object(tmp_path):
    root = tmp_path / "g"
    (root / "knowledge").mkdir(parents=True)
    src = [{"kind": "owner", "ref": "test", "at": None}]
    nodes = [{"id": f"person:{who}", "kind": "person", "names": {"display": who}, "aliases": ["小乙"], "summary": "",
              "status": "accepted" if who == "甲" else "candidate", "sources": src}
             for who in ("甲", "乙")]      # 小乙 is the alias of two different people (the graph allows it for a candidate)
    (root / "knowledge/nodes.jsonl").write_text("".join(json.dumps(n, ensure_ascii=False) + "\n" for n in nodes), encoding="utf-8")
    (root / "knowledge/edges.jsonl").write_text("", encoding="utf-8")
    for name in ("某个路人", "小乙"):
        answer = {"objects": [_new([name])], "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
        _ctx, res = run_rows(["他来了"], answer, graph=load_graph(root), lookup=lambda o, _m: [])
        assert res.record["objects"][0]["class"] == "ANON" and res.record["bindings"][0]["kept"] == "guessed_class", name
    answer = {"objects": [_new(["甲"])], "bindings": [{"id": "p001", "object": "n1", "why": ""}]}      # one person: bound
    assert run_rows(["他来了"], answer, graph=load_graph(root), lookup=lambda o, _m: [])[1].record["objects"][0]["class"] == "NAMED"


def test_a_new_object_that_is_a_guest_or_a_listed_graph_person_is_the_tables_own_object():
    answer = {"objects": [_new(["雾深Girimi"])], "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
    _ctx, res = run_rows(["他来了"], answer, graph=_graph())
    assert res.record["bindings"][0]["object"] == "o2" and [o["id"] for o in res.record["objects"]] == ["o2"]
    # two new objects for the same graph person (142 and 伊索尔) are one object
    answer = {"objects": [_new(["142"]), {**_new(["伊索尔"]), "id": "n2"}],
              "bindings": [{"id": "p001", "object": "n1", "why": ""}, {"id": "p002", "object": "n2", "why": ""}]}
    _ctx, res = run_rows(["他来了", "他走了"], answer, graph=_graph(), lookup=lambda o, _m: [])
    assert [b["object"] for b in res.record["bindings"]] == ["n1", "n1"] and [o["id"] for o in res.record["objects"]] == ["n1"]
