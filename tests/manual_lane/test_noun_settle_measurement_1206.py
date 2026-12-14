"""The four defects the real-model measurement of the noun settlement found (pinned 7231edd7d; administrator's
assignment).  Each test is built from its witness clip's own words and fails on the code before the repair:

1. 0_290910: 「谢谢叹七的SC」 thanks an SC sent as 叹十七 - the sender's name is the clip's own text, and a short form written in
   that name's glyphs is confirmed as heard (not rewritten, not left without a source).
2. 0_290910: 「小绿」 is the host calling herself 小李 (the sentence before: 「小李不想努力了」), bound to the host's node by the
   alias 小李.  lü/li is a blurred sound; a cited alias that only sounds blurred alike goes to the same gate as the node's own
   name - written only when the clip confirms the object independently.  Her presence in her own session is no such
   confirmation (the measurement report blamed that exclusion; it was not what refused 小绿, and lifting it would write 李姐
   over 你姐 - the 12-05 alias ruling's test).
3. 154540: the runs heard one place as 小琳琳 / 小何琳娜 / 小琳; the final text spells 小琳 and the other two were dropped without
   a trace - now they are that question's candidates.
4. 1024780, 1529440, 0_290910: a name nobody could identify (`unknown`) blocked the clip although its asker declared it does
   not affect the meaning.  The asker's declaration decides (ruling: 「按 §6 只有影响意思才拦，修判据不加白名单」).
"""

from __future__ import annotations

from test_entity_lookup import Web
from test_noun_settle import answers, ask_row, final_texts, graph_of, make, put_json, run3

from src.autoslice.knowledge_graph import Graph
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import noun_settle as ns
from src.autoslice.manual_lane import playbook_vote

SC_SENDER = [{"t_s": 186.21, "text": "姐姐钱不多，但是姐姐愿意把身上的钱先掏给你", "type": "sc", "sender": "叹十七"}]


def bindings(ctx):
    return es.load(ctx.clip_dir)[ns.KEY]["bindings"]


def settled_pronouns(ctx):
    es.save(ctx.clip_dir, {"schema": es.SCHEMA, "version": es.RECORD_VERSION, "status": "settled", "bindings": [], "objects": [],
                           "changes": [], "questions": []})


# ----- 1. the SC sender's name ----------------------------------------------------------------------------------------
def test_the_sc_senders_name_is_the_clips_own_text_and_confirms_a_short_form_in_its_glyphs(tmp_path):
    rows = ["谢谢叹七的SC。", "姐姐钱不多，但是姐姐愿意把身上的钱先掏给你"]
    ctx, _ = make(tmp_path, rows, answers(n001={"answer": "name", "name": "叹十七"}),
                  doubts=[ask_row(rows[0], "叹七", why="正文锁定叹十七的SC，但两音节口播简称的字形未独立核实。")], web=Web())
    put_json(ctx, "danmaku/lines.json", SC_SENDER)
    run3(ctx, Graph([], []))
    b = bindings(ctx)[0]
    assert final_texts(ctx) == rows                                     # what was said keeps its length: nothing rewritten
    assert b["state"] == ns.CONFIRMED and b["after"] == "叹七" and not b["changed"]
    assert b["source"]["ref"] == "sc@186.21s:sender" and b["source"]["short_of"] == "叹十七" and b["source"]["basis"] == "clip"
    assert ns.clip_texts(ctx.clip_dir).holding("叹十七")[0] == "sc_sender"


def test_the_sender_spelled_exactly_as_heard_confirms_and_other_glyphs_are_still_refused(tmp_path):
    rows = ["谢谢叹十七的SC。"]
    ctx, _ = make(tmp_path / "same", rows, answers(n001={"answer": "name", "name": "叹十七"}), doubts=[ask_row(rows[0], "叹十七")], web=Web())
    put_json(ctx, "danmaku/lines.json", SC_SENDER)
    run3(ctx, Graph([], []))
    assert bindings(ctx)[0]["state"] == ns.CONFIRMED and bindings(ctx)[0]["source"]["ref"] == "sc@186.21s:sender"
    rows = ["谢谢炭七的SC。"]      # other glyphs: not the name's own, and the syllables differ - the sound gate refuses
    ctx, _ = make(tmp_path / "other", rows, answers(n001={"answer": "name", "name": "叹十七"}), doubts=[ask_row(rows[0], "炭七")], web=Web())
    put_json(ctx, "danmaku/lines.json", SC_SENDER)
    run3(ctx, Graph([], []))
    assert final_texts(ctx) == rows and bindings(ctx)[0]["state"] == ns.OPEN and bindings(ctx)[0]["kept"] == ns.KEPT_SOUND


def test_a_short_form_is_the_names_first_glyph_and_the_rest_in_order_and_no_ordinary_word():
    assert ns._short_form("叹七", "叹十七") and ns._short_form("小何娜", "小何琳娜")
    assert not ns._short_form("十七", "叹十七") and not ns._short_form("七叹", "叹十七") and not ns._short_form("叹十七", "叹十七")
    assert not ns._short_form("叹", "叹十七")


# ----- 2. the host's own name, heard blurred -------------------------------------------------------------------------
HOST = {"d": "李豆沙", "a": ["小李", "李姐"]}
SELF = ["姐姐，小李不想努力了", "姐姐，小绿不想努力了。"]


def _self_name(tmp_path, rows, participants=None):
    ctx, _ = make(tmp_path, rows, answers(n001={"answer": "node", "node": "person:李豆沙", "cite": "小李"}),
                  doubts=[ask_row(rows[-1], "小绿", why="语境仍是主播自称，但撒娇音近lü，未查到这个变体的独立写法。")])
    if participants is not None:
        ctx.session["participants"] = participants
    run3(ctx, graph_of(tmp_path / "g", HOST))
    return ctx


def test_a_blurred_hearing_of_the_hosts_alias_is_written_as_the_alias_when_the_clip_confirms_her(tmp_path):
    ctx = _self_name(tmp_path, SELF)
    b = bindings(ctx)[0]
    assert final_texts(ctx) == ["姐姐，小李不想努力了", "姐姐，小李不想努力了。"]
    assert b["state"] == ns.SETTLED and b["source"]["alias"] == "小李" and b["source"]["fuzzy"]


def test_the_hosts_presence_alone_confirms_no_blurred_hearing_of_her_name(tmp_path):
    """She is in every session of her own; the confirmation must come from the clip (here 小李 written elsewhere, as in the
    witness, or an SC that names her).  Without one the blur is refused - 你姐 is not 李姐 (12-05 alias ruling)."""
    rows = ["姐姐，小绿不想努力了。"]      # no other 小李 in the clip; the host is a participant of the session
    ctx = _self_name(tmp_path / "alone", rows)
    assert final_texts(ctx) == rows and bindings(ctx)[0]["kept"] == ns.KEPT_SOUND
    ctx = _self_name(tmp_path / "sc", rows)
    put_json(ctx, "danmaku/lines.json", [{"t_s": -2691.46, "text": "小李好聪明~但是抱抱李", "type": "sc", "sender": "某观众"}])
    run3(ctx, graph_of(tmp_path / "g2", HOST))
    assert final_texts(ctx) == ["姐姐，小李不想努力了。"] and bindings(ctx)[0]["source"]["fuzzy"] == "sc"


def test_lv_and_li_are_one_blurred_sound_and_two_exact_ones():
    assert ns._same_sound("小绿", "小李", loose=True) and not ns._same_sound("小绿", "小李")


# ----- 3. every run's hearing of a place reaches the settlement ------------------------------------------------------
def _q(text, why, affects=False):
    return {"text": text, "kind": "person", "why": why, "affects_meaning": affects}


def _r(text, *asked):
    return {"id": "d049", "final_text": text, "drop": False, "state": "ADOPT", "confidence": "高", "affects_meaning": False,
            "noun_questions": list(asked)}


def test_another_runs_spelling_of_the_same_place_becomes_a_candidate_not_a_silent_drop():
    runs = [[_r("谢谢小琳琳的灯牌。", _q("小琳琳", "a"))], [_r("谢谢小何琳娜的灯牌", _q("小何琳娜", "b"))], [_r("谢谢小琳的灯牌", _q("小琳", "c"))]]
    rows = [dict(runs[2][0])]
    playbook_vote.union_noun_questions(rows, runs)
    assert rows[0]["noun_questions"] == [{**_q("小琳", "c"), "candidates": ["小琳琳", "小何琳娜"]}]
    runs[0][0]["noun_questions"] = [_q("小琳琳", "a", affects=True)]        # another run's declaration counts for the place
    rows = [dict(runs[2][0])]
    playbook_vote.union_noun_questions(rows, runs)
    assert rows[0]["noun_questions"][0]["affects_meaning"] is True


def test_a_spelling_with_no_single_place_to_join_is_kept_and_listed_by_the_settlement(tmp_path):
    runs = [[_r("小琳和大笨蛋来了", _q("小琳琳", "a"))], [_r("小琳和大笨蛋来了", _q("小琳", "b"), _q("大笨蛋", "b"))]]
    rows = [dict(runs[1][0])]
    playbook_vote.union_noun_questions(rows, runs)
    assert [q["text"] for q in rows[0]["noun_questions"]] == ["小琳", "大笨蛋", "小琳琳"]
    ctx, _ = make(tmp_path, ["小琳和大笨蛋来了"], None, doubts=[rows[0]])
    nouns, rejected = ns.collect(ctx.clip_dir, ["小琳和大笨蛋来了"])
    assert {n.surface for n in nouns} == {"小琳", "大笨蛋"}
    assert [(r["question"]["text"], r["why"]) for r in rejected] == [("小琳琳", "the text is not a quote of the sentence it was asked on")]


def test_the_candidates_reach_the_noun_and_the_graph_nodes_shown_to_the_model(tmp_path):
    rows = ["谢谢小琳的灯牌"]
    ctx, _ = make(tmp_path, rows, None, doubts=[{**ask_row(rows[0], "小琳"), "noun_questions": [
        {**_q("小琳", "c"), "candidates": ["小琳琳", "小何琳娜"]}]}])
    nouns, _ = ns.collect(ctx.clip_dir, rows)
    assert nouns[0].candidates == ["小琳琳", "小何琳娜"]
    graph = graph_of(tmp_path / "g", {"d": "小何琳娜"})
    assert [n.id for n in ns.candidates_of(graph, rows, nouns)] == ["person:小何琳娜"]


# ----- 4. an unidentified name blocks only as its asker declared ------------------------------------------------------
def test_a_name_nobody_could_identify_blocks_only_when_its_asker_declared_it_affects_the_meaning(tmp_path):
    rows = ["谢谢瑞克的灯牌", "谢谢中野三男团人的十个小花花，谢谢你。"]
    ctx, _ = make(tmp_path, rows, answers(n001={"answer": "unknown"}, n002={"answer": "unknown"}), doubts=[
        ask_row(rows[0], "瑞克", why="未取得对应灯牌显示名，不能区分汉字或英文写法。", affects=False),
        {**ask_row(rows[1], "中野三男团人", why="送礼事件和画面未核到对应显示名，各家姓名音节有分歧。", affects=True), "id": "d002"}])
    settled_pronouns(ctx)
    run3(ctx, Graph([], []))
    got = {b["before"]: (b["kept"], b["affects_meaning"]) for b in bindings(ctx)}
    assert got == {"瑞克": (ns.KEPT_UNKNOWN, False), "中野三男团人": (ns.KEPT_UNKNOWN, True)}
    assert "中野三男团人" in ns.unsettled(es.load(ctx.clip_dir)) and es.unsettled(ctx) == ""
    ctx, _ = make(tmp_path / "one", rows[:1], answers(n001={"answer": "unknown"}), doubts=[ask_row(rows[0], "瑞克", affects=False)])
    settled_pronouns(ctx)
    run3(ctx, Graph([], []))
    assert bindings(ctx)[0]["state"] == ns.OPEN and es.unsettled(ctx) == ""


def test_unknown_where_nobody_asked_still_leaves_the_object_open():
    assert es.affects_meaning(es.KEPT_UNKNOWN) and es.affects_meaning(es.KEPT_UNKNOWN, None)
    assert not es.affects_meaning(es.KEPT_UNKNOWN, False) and es.affects_meaning(es.KEPT_UNKNOWN, True)
    assert es.affects_meaning(es.KEPT_AMBIGUOUS, False) and es.affects_meaning(es.KEPT_GROUP)
