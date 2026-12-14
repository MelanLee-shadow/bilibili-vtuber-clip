"""Noun settlement, administrator's rulings of (second round, on top of test_noun_recheck_review.py).

1. an ALIAS that sounds like the heard word may be written, when three mechanical conditions hold: it is a registered alias (with
   sources) of the answered accepted node; heard and alias sound the same syllable for syllable; and, when the alias or the heard
   word is a common word, the object is independently confirmed in the clip like a blurred sound.
2. a `node` answer must cite one of that node's names or aliases (`cite`), checked against the graph; no cite or a cite that is
   not there is `not_noun`.  Regression: the real answers of the 12-05 live test (clip 690400, run r1) - 周一→轴伊 was settled,
   理解→李豆沙 and 道是→李豆沙的导师 were refused and must stay refused.
3. the step 9 review reports the names it wrote that are not graph names (`noun_questions`, step 3's one definition); they are
   settled by noun_review's mechanics, an open one blocks by the shared `affects_meaning`; a new stretch nobody reported is one
   recorded-only PROCESS line.

Every test fails on 76135c69b (the commit before this round) or is the control that must stay as it was.  Synthetic nodes except
the regression, whose node rows and sentences are the real ones.
"""

from __future__ import annotations

import dataclasses
import json

from test_noun_recheck_review import cues_of, graph_with, made, open_after_step3, person
from test_noun_settle import answers, ask_row, final_texts, put_json, run3

from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import noun_common, noun_review, review_owner
from src.autoslice.manual_lane import noun_settle as ns


def bindings(ctx):
    return es.load(ctx.clip_dir)[ns.KEY]["bindings"]


def run_one(tmp_path, rows, ask, graph, answer, sc=()):
    ctx, _ = made(tmp_path, rows, answer, doubts=[ask_row(rows[0], ask, affects=True)])
    if sc:
        put_json(ctx, "danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": t} for t in sc])
    run3(ctx, graph)
    return ctx


# ----- 1. alias homophones ------------------------------------------------------------------------------------------------
def test_a_registered_alias_that_sounds_like_the_heard_word_is_written(tmp_path):
    g = graph_with(tmp_path / "g", [person("李豆沙", ["李姐", "豆沙"])])
    ctx = run_one(tmp_path, ["李杰来了"], "李杰", g, answers(n001={"answer": "node", "node": "person:李豆沙", "cite": "李姐"}))
    b = bindings(ctx)[0]
    assert final_texts(ctx) == ["李姐来了"] and b["state"] == ns.SETTLED
    assert b["source"]["basis"] == "graph" and b["source"]["alias"] == "李姐" and b["source"]["node"] == "person:李豆沙" and "common" not in b["source"]


def test_the_alias_must_be_the_cited_one_registered_on_this_node_and_sound_alike(tmp_path):
    g = graph_with(tmp_path / "g1", [person("李豆沙", ["李姐"]), person("王五", ["老王"])])
    say = {"answer": "node", "node": "person:李豆沙", "cite": "李姐"}
    # a: not an alias of the answered node (it belongs to another one)
    ctx = run_one(tmp_path / "a", ["老汪来了"], "老汪", g, answers(n001={"answer": "node", "node": "person:王五", "cite": "李姐"}))
    assert final_texts(ctx) == ["老汪来了"] and bindings(ctx)[0]["state"] == ns.NOT_NOUN      # the cite is not one of the node's names
    # b: a registered alias, but not the same syllables as the heard word (n/l blurred only)
    ctx = run_one(tmp_path / "b", ["你姐来了"], "你姐", g, answers(n001=say))
    assert final_texts(ctx) == ["你姐来了"] and bindings(ctx)[0]["kept"] == ns.KEPT_SOUND
    # a, sources: the alias of a node that carries no sources is not an alias the graph vouches for
    node = g.nodes["person:李豆沙"]
    assert ns._by_alias("李杰", node, "李姐", None).spelling == "李姐"
    assert ns._by_alias("李杰", dataclasses.replace(node, sources=()), "李姐", None) is None
    assert ns._by_alias("李杰", dataclasses.replace(node, status="candidate"), "李姐", None) is None


def test_a_common_word_needs_the_cited_spelling_itself_in_the_clip(tmp_path):
    """Administrator (second ruling): over an ordinary word only the spelling itself standing in the clip (its subtitles,
    an SC, the chat) lets a graph name through; another name of the same object does not."""
    assert noun_common.is_common("理解") and noun_common.is_common("道是") and noun_common.is_common("应该")
    assert not noun_common.is_common("轴伊") and not noun_common.is_common("导师")
    g = graph_with(tmp_path / "g", [person("李豆沙", ["应该", "豆沙女王"]), person("王五")])
    say = answers(n001={"answer": "node", "node": "person:李豆沙", "cite": "应该"})
    ctx = run_one(tmp_path / "a", ["硬该来了"], "硬该", g, say)                      # nothing in the clip
    assert final_texts(ctx) == ["硬该来了"] and bindings(ctx)[0]["kept"] == ns.KEPT_COMMON
    ctx = run_one(tmp_path / "b", ["硬该来了"], "硬该", g, say, sc=["豆沙女王加油"])    # another alias of the object: not enough
    assert final_texts(ctx) == ["硬该来了"] and bindings(ctx)[0]["kept"] == ns.KEPT_COMMON
    ctx = run_one(tmp_path / "c", ["硬该来了"], "硬该", g, say, sc=["应该加油"])        # the cited spelling itself in an SC
    b = bindings(ctx)[0]
    assert final_texts(ctx) == ["应该来了"] and b["source"]["seen"] == "sc" and b["source"]["common"] == "spelling"
    g2 = graph_with(tmp_path / "g2", [person("李豆沙", ["客易"]), person("王五")])           # the heard word is the common one
    say2 = answers(n001={"answer": "node", "node": "person:李豆沙", "cite": "客易"})
    ctx = run_one(tmp_path / "d", ["可以来了"], "可以", g2, say2)
    assert final_texts(ctx) == ["可以来了"] and bindings(ctx)[0]["kept"] == ns.KEPT_COMMON
    ctx = run_one(tmp_path / "e", ["可以来了"], "可以", g2, say2, sc=["客易加油"])
    assert final_texts(ctx) == ["客易来了"]


# ----- 2. a node answer must cite -------------------------------------------------------------------------------------------
def test_a_node_answer_without_a_citation_or_with_one_not_in_the_graph_is_not_a_noun(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨", ["Sumi"])])
    rows = ["李默来了"]
    for i, cite in enumerate([None, "", "礼默", "Sumi, 礼墨"]):
        row = {"answer": "node", "node": "person:礼墨", **({} if cite is None else {"cite": cite})}
        ctx, _ = made(tmp_path / f"c{i}", rows, {"bindings": [{"id": "n001", "why": "测试", **row}]}, doubts=[ask_row(rows[0], "李默")])
        run3(ctx, g)
        b = bindings(ctx)[0]
        assert final_texts(ctx) == rows and b["state"] == ns.NOT_NOUN and "without a citation" in b["demoted"]
    ctx = run_one(tmp_path / "ok", rows, "李默", g, answers(n001={"answer": "node", "node": "person:礼墨", "cite": "礼墨"}))
    assert final_texts(ctx) == ["礼墨来了"]                                    # control: a cite that is one of its names


def test_the_prompt_asks_for_the_citation_and_for_not_noun_when_the_plain_word_explains_the_sentence(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, cpa = made(tmp_path / "c", ["李默来了"], answers(n001={"answer": "unknown"}), doubts=[ask_row("李默来了", "李默")])
    run3(ctx, g)
    prompt = cpa.prompts[0]
    assert '"cite"' in prompt and "逐字是上面该节点" in prompt and "普通词义已经能解释这一句的，答 `not_noun`" in prompt


# real answers of the live test (na-out r1, clip 690400, 2880dadbc): sentences, graph nodes and the model's answers verbatim
REAL = ["我不知道是什么，我不知道什么，反正我只知道叫吃鸡。", "上周五买了点传媒股，期待BLG周一给个红包，", "可以这样理解吗"]
REAL_NODES = [("轴伊", "person", ["轴伊Joi", "Joi"]), ("李豆沙的导师", "person", ["导师", "老师"]),
              ("李豆沙", "person", ["豆沙", "小李", "Shadow Lee", "lds", "shadow", "李李", "李姐"])]
REAL_ANSWERS = {                           # why strings as the model wrote them; no `cite` field existed then
    "n001": {"answer": "node", "node": "person:李豆沙的导师", "why": "字幕中的说法与知识图中该人物的称呼同音，且上下文是在说李豆沙所知道或提及的人。"},
    "n002": {"answer": "node", "node": "person:轴伊", "why": "缺口位于BLG相关人物之后，读音与知识图中的轴伊相同，属于同一位圈内人物。"},
    "n003": {"answer": "node", "node": "person:李豆沙", "why": "字幕中的称呼与知识图中李豆沙的别名同音，且整片一直围绕她的说法和观看体验展开。"}}


def real_clip(tmp_path, answer, sc=()):
    ctx, cpa = made(tmp_path / "c", REAL, {"bindings": [{"id": k, **v} for k, v in answer.items()]},
                    doubts=[{**ask_row(REAL[0], "道是"), "id": "d1"}, {**ask_row(REAL[1], "周一"), "id": "d2"}, {**ask_row(REAL[2], "理解"), "id": "d3"}])
    if sc:
        put_json(ctx, "danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": t} for t in sc])
    run3(ctx, graph_with(tmp_path / "g", REAL_NODES))
    return ctx


def test_regression_the_real_answers_of_the_live_test_settle_nothing(tmp_path):
    ctx = real_clip(tmp_path, REAL_ANSWERS)
    assert final_texts(ctx) == REAL                                            # 周一 was written 轴伊 by 2880dadbc / 76135c69b
    assert [(b["before"], b["state"]) for b in bindings(ctx)] == [("道是", ns.NOT_NOUN), ("周一", ns.NOT_NOUN), ("理解", ns.NOT_NOUN)]


def test_regression_the_wrong_answers_stay_blocked_even_when_the_model_cites(tmp_path):
    cited = {"n001": {**REAL_ANSWERS["n001"], "cite": "导师"}, "n002": {"answer": "not_noun", "why": "周一是普通词"},
             "n003": {**REAL_ANSWERS["n003"], "cite": "李姐"}}
    ctx = real_clip(tmp_path, cited)
    by = {b["before"]: b for b in bindings(ctx)}
    assert final_texts(ctx) == REAL
    assert by["道是"]["kept"] == ns.KEPT_COMMON and by["理解"]["kept"] == ns.KEPT_COMMON       # 导师 / 李姐 sound alike, but 道是 / 理解 are common words


def test_regression_the_host_confirmed_by_an_sc_releases_no_common_word_form(tmp_path):
    """The weakness of the first ruling: with the host's own name in an SC the object was 'independently confirmed' and 理解→李姐 passed."""
    cited = {"n001": {**REAL_ANSWERS["n001"], "cite": "导师"}, "n002": {"answer": "not_noun", "why": "周一是普通词"},
             "n003": {**REAL_ANSWERS["n003"], "cite": "李姐"}}
    ctx = real_clip(tmp_path, cited, sc=["李豆沙加油", "豆沙今天也很可爱"])
    by = {b["before"]: b for b in bindings(ctx)}
    assert final_texts(ctx) == REAL and [by[w]["kept"] for w in ("道是", "理解")] == [ns.KEPT_COMMON] * 2


# ----- 3. the review reports the names it wrote -------------------------------------------------------------------------------
def clean(tmp_path, rows):
    ctx, cpa = made(tmp_path, rows)
    run3(ctx, graph_with(tmp_path / "g0", [person("王五")]))
    return ctx, cpa


def review(ctx, graph, texts, reports=None, changed=None):
    track = cues_of(ctx)
    edited = {n: dict(track[n - 1], text=t, **({"noun_questions": reports[n]} if reports and n in reports else {})) for n, t in texts.items()}
    changed = changed if changed is not None else {"skipped": []}
    return noun_review.settle_edits(ctx, edited, track, changed, graph=graph), changed       # type: ignore[arg-type]


def q(text, affects, kind="person"):
    return {"text": text, "kind": kind, "why": "复核新写的人名", "affects_meaning": affects}


def review_rows(ctx):
    return es.load(ctx.clip_dir)[ns.KEY].get("review") or []


def test_a_name_the_review_reports_is_settled_and_an_open_one_blocks_by_the_shared_definition(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, cpa = clean(tmp_path / "a", ["他来了", "第二句"])
    out, _ = review(ctx, g, {1: "王小二来了"}, {1: [q("王小二", True)]})
    b = review_rows(ctx)[0]["bindings"][0]
    assert (b["before"], b["state"], b["kept"], b["affects_meaning"], b["reported"]) == ("王小二", ns.OPEN, ns.KEPT_NO_SOURCE, True, True)
    assert out[1]["text"] == "王小二来了" and "noun_questions" not in out[1] and "影响意思" in ns.unsettled(es.load(ctx.clip_dir)) and es.unsettled(ctx) == "" and cpa.prompts == []
    ctx, _ = clean(tmp_path / "b", ["他来了", "第二句"])
    review(ctx, g, {1: "王小二来了"}, {1: [q("王小二", False)]})
    assert review_rows(ctx)[0]["bindings"][0]["affects_meaning"] is False and es.unsettled(ctx) == ""        # listed, not blocking
    ctx, _ = clean(tmp_path / "c", ["他来了", "第二句"])
    put_json(ctx, "danmaku/lines.json", [{"type": "sc", "t_s": 5, "text": "王小二加油"}])
    review(ctx, g, {1: "王小二来了"}, {1: [q("王小二", True)]})
    b = review_rows(ctx)[0]["bindings"][0]
    assert b["state"] == ns.CONFIRMED and b["source"]["basis"] == "clip" and es.unsettled(ctx) == ""          # the clip's own text confirms it
    ctx, _ = clean(tmp_path / "d", ["他来了", "第二句"])
    out, _ = review(ctx, g, {1: "李默来了"}, {1: [q("李默", True)]})                                       # a homophone of one graph name
    b = review_rows(ctx)[0]["bindings"][0]
    assert out[1]["text"] == "礼墨来了" and (b["state"], b["after"], b["source"]["basis"]) == (ns.SETTLED, "礼墨", "graph")


def test_a_report_that_breaks_the_form_is_listed_not_dropped(tmp_path):
    ctx, _ = clean(tmp_path, ["他来了", "第二句"])
    review(ctx, graph_with(tmp_path / "g", [person("礼墨")]), {1: "王小二来了"},
           {1: [{"text": "张三", "kind": "person", "why": "x", "affects_meaning": True}, {**q("王小二", True), "affects_meaning": "yes"}]})
    rej = review_rows(ctx)[0]["rejected"]
    assert [r["why"] for r in rej] == ["the text is not a quote of the sentence it was asked on", "affects_meaning is not true or false"]


def test_a_review_rewrite_never_turns_a_word_into_a_name_by_an_alias_that_only_sounds_alike(tmp_path):
    g = graph_with(tmp_path / "g", [person("李豆沙", ["李姐"])])
    ctx, _ = clean(tmp_path, ["他来了", "可以这样说"])
    out, _ = review(ctx, g, {2: "可以这样理解吗"}, {2: [q("理解", True)]})              # 理解 sounds like the alias 李姐, not like the name 李豆沙
    b = review_rows(ctx)[0]["bindings"][0]
    assert out[2]["text"] == "可以这样理解吗" and b["state"] == ns.OPEN and b["kept"] == ns.KEPT_NO_SOURCE


def test_a_recorded_noun_the_review_rewrote_is_not_turned_into_a_name_by_an_alias_that_sounds_alike(tmp_path):
    g = graph_with(tmp_path / "g", [person("李豆沙", ["李姐"])])
    ctx, _ = open_after_step3(tmp_path / "c", ["李默来了", "第二句"], ask="李默", affects=False, graph=g)
    out, _ = review(ctx, g, {1: "理解来了"})                                                  # the recorded place now says 理解 (alias 李姐 sounds like it)
    b = review_rows(ctx)[0]["bindings"][0]
    assert out[1]["text"] == "理解来了" and (b["state"], b["kept"]) == (ns.OPEN, ns.KEPT_NO_SOURCE)


def test_the_owners_subtitle_fix_row_carries_the_reports_to_the_review_pass(tmp_path):
    ctx, _ = clean(tmp_path, ["他来了", "第二句"])
    track = cues_of(ctx)
    edited = review_owner.subtitle_edits([{"cue_id": 1, "text": "王小二来了", "noun_questions": [q("王小二", True)]}, {"cue_id": 2, "text": "第二句"}],
                                         track, [])
    assert list(edited) == [1] and edited[1]["noun_questions"] == [q("王小二", True)]


def test_a_new_word_nobody_reported_is_one_recorded_only_line_and_nothing_else_changes(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, _ = clean(tmp_path / "a", ["他来了，可以的", "第二句"])
    out, changed = review(ctx, g, {1: "他来了，可以的，赵钱孙李"})
    assert out[1]["text"] == "他来了，可以的，赵钱孙李" and len(changed["skipped"]) == 1 and "未自报新词" in changed["skipped"][0] and "赵钱孙李" in changed["skipped"][0]
    assert "只记不拦" in changed["skipped"][0] and es.unsettled(ctx) == ""                             # recorded, never blocks
    # reported, a common word, or a word the clip already had: no line
    for i, (text, reports) in enumerate([("他来了，可以的，赵钱孙李", {1: [q("赵钱孙李", False)]}), ("他来了，可以的，我们应该一起", None),
                                         ("他来了，可以的，第二句", None)]):
        ctx, _ = clean(tmp_path / f"b{i}", ["他来了，可以的", "第二句"])
        _, changed = review(ctx, g, {1: text}, reports)
        assert not any("未自报新词" in x for x in changed["skipped"]), text


def test_a_review_without_new_nouns_is_exactly_as_before(tmp_path):
    g = graph_with(tmp_path / "g", [person("礼墨")])
    ctx, _ = clean(tmp_path, ["他来了，可以的", "第二句"])
    before = json.dumps(es.load(ctx.clip_dir), sort_keys=True)
    out, changed = review(ctx, g, {1: "他来了，可以的。"})
    assert out[1]["text"] == "他来了，可以的。" and changed["skipped"] == [] and json.dumps(es.load(ctx.clip_dir), sort_keys=True) == before
    assert cues_of(ctx)[0]["text"] == "他来了，可以的"


def test_the_review_prompt_asks_for_noun_questions_in_step_3s_format_inside_the_json_it_already_returns():
    from src.autoslice.manual_lane.step_io import PKG_ROOT
    text = (PKG_ROOT / "assets/manual_lane/prompts/review.md").read_text(encoding="utf-8")
    adjudicate = (PKG_ROOT / "assets/manual_lane/prompts/subtitle_adjudicate.md").read_text(encoding="utf-8")
    fields = '"text"', '"kind"', '"why"', '"affects_meaning"'
    assert "同一套问题格式" in text and all(f in text and f in adjudicate for f in fields)
    schema = next(ln for ln in text.splitlines() if ln.startswith('{"fixes"'))
    assert '"noun_questions"' in schema.split('"speakers"')[0]                    # a field of the subtitle fix, in the json the call returns
