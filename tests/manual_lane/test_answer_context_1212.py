"""What the deciding stages are shown where a sentence answers someone else's line, and what the clip is about
(answer_context.py; h1212-context-debate FINAL §2.2, h1212-answer-context-impl).

Witnesses (one clip, the channel's request with 「就要吃，就要吃<word>」; the passes
split and step 9 kept a near-sound, the second whole-package review flipping it back after it had been put right.  Cue 5 was
said with a mouthful of bread: the recognisers wrote nonsense, the passes settled a common phrase, and the name it was is
written by the viewers just before the clip and by the clip itself later.

the channel's request (EST)  U756 (01:53 EST): what listening
cannot settle is decided by the same clip's context, and the context includes the SC, comment or other speaker a line answers.
the channel's request for the garbled words too; not done here (its paragraph and names material were taken out).

Synthetic words only.  Every test here fails on main (answer_context.py does not exist there)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fakes import FakeRemote, make_ctx
from test_near_sound_live_1211 import _Jy
from test_review_once import _package, _review, _srt

from src.autoslice.knowledge.knowledge_graph import Graph, Node
from src.autoslice.manual_lane import answer_context as ac
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane import channel, doubt_policy, knowledge_observe, listen, split_vote, stage_package as sp, step_io, wide_held

SC_TEXT = "松口松口疼死我了不要吃我呀不要吃Dingo"
SC = {"t_s": -70.0, "text": SC_TEXT, "type": "sc", "sender": "小鱼_Channel"}          # sent 108 s before it is read
OTHER_SC = {"t_s": 5.0, "text": "主播晚上好呀今天吃什么", "type": "sc", "sender": "路人甲"}
AFTER = {"t_s": 60.0, "text": "Dingo好可爱"}                                             # sent after the reply
NOISE = [{"t_s": 20.0 + i, "text": t} for i, t in enumerate(["哈哈哈", "问号", "代码是这样写的", "淑女"])]
CHAT = [SC, OTHER_SC, AFTER, *NOISE]
FRAGMENT = (channel.PROMPTS / "writing_answered_line.md").read_text(encoding="utf-8")


def _cues(lines):
    return [{"id": i, "start_s": a, "end_s": b, "text": t} for i, (a, b, t) in enumerate(lines, 1)]


# a read-out (two sentences the read-aloud check sees, a short tail it does not), then the reply
READ = [(0.0, 2.0, "今天先吃饭"), (36.0, 38.0, "松口松口疼死我了"), (38.0, 39.0, "不要吃我呀"), (39.0, 40.0, "吃Dingo"),
        (40.5, 42.0, "就要吃，就要吃丁果"), (42.5, 44.0, "吃掉了吃掉了")]
JY = ["今天先吃饭", "松口松口疼死我了", "不要吃我呀", "吃丁哥", "就要吃就要吃丁的", "吃掉了吃掉了"]


def _agent(ctx, lines, jianying, chat):
    """The playbook agent production runs for a single-speaker clip, with its chat given; its own `hints` computes."""
    from src.autoslice.manual_lane import playbook_step3 as ps

    agent = object.__new__(ps._Agent)
    agent.ctx, agent.calls, agent.clip, agent.work = ctx, [], {"start_ms": 0}, {}
    agent.bcut = [dict(c, text=c["text"].replace("，", "")) for c in _cues(lines)]
    agent.jy = _Jy({i: t for i, t in enumerate(jianying, 1)})
    agent.at_cue = {"jianying": agent.jy}
    agent.chat = lambda: (list(chat), [])
    return agent


def _hints(tmp_path, lines=READ, jianying=JY, chat=CHAT):
    ctx = make_ctx(tmp_path / "h", remote=FakeRemote(), cpa=None)
    return {h["id"]: h for h in _agent(ctx, lines, jianying, chat).hints()["hints"]}


def test_a_disagreeing_sentence_after_a_read_out_gets_the_answered_record_in_step3_hints(tmp_path):
    hint = _hints(tmp_path)[5]["possibly_answering"]
    assert hint == {"text": SC_TEXT, "type": "sc", "sender": "小鱼_Channel", "read_in": [2, 3, 4]}


def test_an_old_sc_and_its_short_tail_make_one_span_and_the_reply_after_them_still_gets_the_hint(tmp_path):
    ctx = ac.Context(_cues(READ), CHAT)
    assert [ks for _row, ks in ctx.spans] == [[1, 2, 3]]          # 不要吃我呀 and 吃Dingo are too short for the read-aloud check
    assert 4 in ctx.answered and ctx.answered[4]["read_in"] == [1, 2, 3]


def test_short_interjections_take_no_place_among_the_two_answering_sentences(tmp_path):
    lines = [*READ[:4], (40.2, 40.5, "哈哈"), (40.5, 40.8, "嗯嗯"), (41.0, 42.0, "就要吃，就要吃丁果"),
             (42.2, 43.0, "我就是要吃"), (43.2, 44.0, "吃掉丁果了")]
    jy = [*JY[:4], "哈哈", "嗯嗯", "就要吃就要吃丁的", "我就是要吃", "吃掉丁的了"]
    hints = _hints(tmp_path, lines, jy)
    assert "possibly_answering" in hints[7]
    assert "possibly_answering" not in hints.get(9, {})            # the third real sentence is past the two places


def test_sources_that_differ_only_in_marks_or_particles_give_no_hint_and_no_entry(tmp_path):
    jy = [*JY[:4], "就要吃，就要吃丁果啊", JY[5]]
    assert "possibly_answering" not in _hints(tmp_path, jianying=jy).get(5, {})
    assert not ac.disagree(["就要吃，就要吃丁果", "就要吃就要吃丁果啊"]) and ac.disagree(["就要吃就要吃丁果", "就要吃就要吃"])


def _doubt(n, line, readings, **kw):
    a, b, text = line
    return dict({"id": f"d{n:03d}", "cue_id": n, "current": readings["bcut"], "abs_start_ms": 10_000 + int(a * 1000),
                 "abs_end_ms": 10_000 + int(b * 1000), "readings": readings, "state": "ADOPT", "final_text": text,
                 "confidence": "高", "affects_meaning": False, "source": "CPA", "reason": "两家都听到句尾两音节",
                 "candidates": [{"text": readings["bcut"]}, {"text": readings["jianying"]}], "danmaku": []}, **kw)


def _clip(tmp_path, monkeypatch, *, reply_kw=None, chat=CHAT):
    doubts = [_doubt(n, line, {"bcut": line[2].replace("，", ""), "jianying": JY[n - 1]}, **(reply_kw if n == 5 else {}) or {})
              for n, line in enumerate(READ, 1)]
    ctx, _cpa, _ = _package(tmp_path / "pkg", monkeypatch, _review(verdict="PASS"), final=_srt(READ), doubts=doubts)
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(chat, ensure_ascii=False), encoding="utf-8")
    return ctx, doubts


def _section(prompt):
    return prompt.split(ac.SECTION_HEAD, 1)[1].split("\n## ", 1)[0]


def test_every_review_reads_the_answer_context_by_position_even_for_a_settled_high_confidence_sentence(tmp_path, monkeypatch):
    ctx, doubts = _clip(tmp_path, monkeypatch)
    assert not doubt_policy.is_hold(doubts[4])                    # settled, high confidence, not held
    for prompt in (sp.review_prompt(ctx), sp.review_held_prompt(ctx, ["d005"])):
        section = _section(prompt)
        entry = section.split("- 第5句「", 1)[1].split("\n- 第", 1)[0]
        assert SC_TEXT in entry and "小鱼_Channel" in entry and "第 2、3、4 句在念" in entry
        assert "句前没念的 SC" in entry and OTHER_SC["text"] in entry          # an unread SC is listed on its own line
        assert AFTER["text"] not in section                                      # nothing sent after the sentence
        table = prompt.split("## 字幕疑点（final_cues 是最终字幕里的序号）\n", 1)[1]
        rows = json.JSONDecoder().raw_decode(table)[0]
        reply = next(r for r in rows if r["id"] == "d005")
        assert not any("Dingo" in c.get("text", "") for c in reply.get("candidates", []))      # the answered word is never a candidate
        assert prompt.count(FRAGMENT) == 1


def test_only_the_focused_review_lists_the_other_pending_sentences(tmp_path, monkeypatch):
    """The whole-package review has not listened yet: it is shown the answering positions (a held one too) but not the
    pending sentences that are not answering anything; the focused review, after listening, is shown them all."""
    ctx, _doubts = _clip(tmp_path, monkeypatch, reply_kw={"vote_pending": True, "state": "UNRESOLVED", "confidence": "低"})
    held_elsewhere = next(d for d in _doubts if d["cue_id"] == 1)
    held_elsewhere.update(vote_pending=True)
    (ctx.clip_dir / "subs/doubts.json").write_text(json.dumps(_doubts, ensure_ascii=False), encoding="utf-8")
    whole, focused = (_section(p) for p in (sp.review_prompt(ctx), sp.review_held_prompt(ctx, ["d005"])))
    assert "- 第5句「" in whole and "- 第5句「" in focused and "（挂起待定）" in whole        # the answering position stays, held or not
    assert "- 第1句「" not in whole and "其他挂起待定" not in whole
    assert "- 第1句「" in focused and "其他挂起待定的句子给前后句和句前没念的 SC" in focused


def test_a_focused_review_of_a_no_majority_answering_doubt_without_its_context_stops(tmp_path, monkeypatch):
    split = {"vote_conflicts": [split_vote.conflict(["丁果", "丁的", ""], split=True)], "vote_pending": True}
    ctx, _doubts = _clip(tmp_path, monkeypatch, reply_kw=split)
    record = {"cpa": []}
    assert not isinstance(sp._prepare_focused_call(ctx, record, ["d005"], "review-held-ok"), sp.StepOutcome)
    monkeypatch.setattr(ac, "review_section", lambda *a, **k: "")
    out = sp._prepare_focused_call(ctx, {"cpa": []}, ["d005"], "review-held-missing")
    assert isinstance(out, sp.StepOutcome) and out.reason == "ANSWER_CONTEXT_MISSING"


OLD_SENTENCES = ("无有效听写或未明确裁决时继续 hold", "听写不足以判断时保持未定", "就是她自己在说，照她说的写，不套原记录",
                 "不凭任何一遍的自报把握或语境定字")


def test_the_five_prompts_carry_the_fragment_verbatim_none_of_the_old_sentences_and_their_brace_examples(tmp_path, monkeypatch):
    ctx, _doubts = _clip(tmp_path, monkeypatch)
    rendered = {
        "step 3": "\n".join(channel.prompt(n) for n in ("subtitle_agent.md", "subtitle_playbook.md", "subtitle_playbook_rules.md")),
        "adjudicate": step_io._render("subtitle_adjudicate.md"),
        "review": sp.review_prompt(ctx),
        "focused": sp.review_held_prompt(ctx, ["d005"]),
        "wide addition": wide_held.__loader__.get_source(wide_held.__name__) + split_vote.REASON,
    }
    for name, text in rendered.items():
        assert not any(old in text for old in OLD_SENTENCES), name
        if name != "wide addition":
            assert text.count(FRAGMENT) == 1, name
    assert '{"kind": "类别名"' in rendered["review"] and '{"fixes": {"subtitles": [{"cue_id": 序号' in rendered["focused"]
    assert "底稿的字只是占位" in rendered["review"] and "底稿的字只是占位" in rendered["focused"]
    assert "本片在说的名字" not in FRAGMENT and "不是回应的句子也一样" not in FRAGMENT       # U762's paragraph is out


def test_the_echo_mismatch_marks_a_near_sound_and_a_dropped_tail_but_not_a_reply_that_kept_the_word():
    assert ac.echo_mismatch("不要吃Dingo", "就要吃，就要吃丁果", ["就要吃就要吃丁果", "就要吃就要吃丁的"]) == ["Dingo"]
    assert ac.echo_mismatch("不要吃Dingo", "就要吃，就要吃顶", ["就要吃就要吃顶", "就要吃就要吃"]) == ["Dingo"]   # a source drops the tail
    assert ac.echo_mismatch("不要吃Dingo", "就要吃，就要吃Dingo", ["就要吃就要吃丁果", "就要吃就要吃"]) == []
    assert ac.echo_mismatch("不要吃Dingo", "就要吃，就要吃饭", ["就要吃就要吃饭", "就要吃就要吃面"]) == []


def test_a_doubt_reading_that_also_holds_the_neighbours_words_is_not_this_sentences_reading():
    assert not ac._covers("你说的那个东西其实没有啦", "没有啦！") and ac._covers("就要去就要去", "就要去，就要去丁果啦")
    assert ac._covers("就要去就要去丁的", "就要去，就要去丁果啦")


def test_the_title_cover_flag_catches_a_foreign_word_written_as_near_sound_characters_elsewhere():
    assert ac.title_cover_flags({"标题": "今天吃Pizza", "字幕第3句": "今天吃披萨"})              # synthetic
    shape = ac.title_cover_flags({"封面": "直播吃Dingo", "标题": "她说就要吃丁果", "字幕第5句": "就要吃，就要吃丁果"})
    assert any("封面「吃Dingo」与标题「吃丁果」" in f for f in shape) and any("字幕第5句「吃丁果」" in f for f in shape)
    assert not ac.title_cover_flags({"封面": "直播吃Dingo", "标题": "她说要喝丁果"})                  # another left neighbour


GRAPH = Graph([Node("community:zx", "community", {"display": "zmx"}, (), "", "accepted", (),
                    subtitle={"variants": ["早买熊", "zmx"], "profile_surface_rules": [{"surface": "zimo熊"}]}),
               Node("person:cand", "person", {"display": "丁小果"}, (), "", "candidate", ())], [])
GARBLED = [(0.0, 2.0, "我吃饼干可以吗"), (3.0, 6.0, "早卖样？早卖样？"), (10.0, 12.0, "zmx不是一团")]
GARBLED_JY = ["我吃饼干可以吗", "不知道嗯", "zmx不是一团"]
GARBLED_CHAT = [{"t_s": -24.0, "text": "zmx有点太爱动物塑自己了"}, {"t_s": 30.0, "text": "丁小果来了"},
                {"t_s": -5.0, "text": "晚上好", "type": "sc", "sender": "zmx_Channel"}]


def test_no_prompt_has_a_names_section_and_the_echo_check_gets_the_names_in_order(tmp_path, monkeypatch):
    """U762's paragraph and names material were taken out : no step 3 hint and no review section lists names; the
    names the echo check and the title/cover FLAG look at are the graph's, reviewed ones first."""
    monkeypatch.setattr(ac, "repo_graph", lambda: GRAPH)
    ctx = make_ctx(tmp_path / "n", remote=FakeRemote(), cpa=None)
    assert "names_in_clip" not in _agent(ctx, GARBLED, GARBLED_JY, GARBLED_CHAT).hints()
    view = ac.Clip(ac.Context(_cues(GARBLED), GARBLED_CHAT), [[t] for _a, _b, t in GARBLED], set(), set(), {})
    assert "本片在说的名字" not in ac.render(view, pending=True)
    assert ac.clip_names(GRAPH, [t for _a, _b, t in GARBLED], GARBLED_CHAT) == ["zmx", "丁小果"]    # accepted first


def test_clip_names_rank_reviewed_first_then_by_how_much_the_clip_says_them():
    more = Graph([Node("person:a", "person", {"display": "甲乙"}, (), "", "candidate", ()),
                  Node("person:b", "person", {"display": "丙丁"}, (), "", "candidate", ()),
                  Node("person:c", "person", {"display": "戊己"}, (), "", "accepted", ())], [])
    chat = [{"t_s": float(i), "text": "丙丁来了"} for i in range(5)]
    assert ac.clip_names(more, ["甲乙说话", "戊己说话"], chat) == ["戊己", "丙丁", "甲乙"]
    # every viewer line counts like a sentence: one sentence and five viewer lines (6) outrank five sentences
    assert ac.clip_names(more, ["甲乙说话"] * 5 + ["丙丁说话"], chat) == ["丙丁", "甲乙"]
    assert ac.clip_names(None, ["甲乙说话"], chat) == []


def test_every_key_of_the_answer_context_rules_is_read_and_every_key_read_is_there():
    src = Path(ac.__file__).read_text(encoding="utf-8")
    read = set(re.findall(r"""(?:cfg|_cfg\(\))\[["'](\w+)["']\]""", src))
    have = {k for k in rules("answer_context") if k not in ("_doc", "source")}
    assert read == have, f"read but not defined: {sorted(read - have)}; defined but never read: {sorted(have - read)}"


def test_knowledge_corroboration_reads_what_viewers_wrote_never_a_sender_name(tmp_path):
    ctx = ac.Context(_cues(GARBLED), GARBLED_CHAT)
    row = {"cue_id": 2, "readings": {"bcut": "怎么样怎么样"}, "danmaku": []}
    assert knowledge_observe._corroborated(row, "zmx", ctx)                       # 「zmx有点太爱…」 was written before it
    sender_only = {"cue_id": 2, "readings": {}, "danmaku": ["[sc] 发送者：zmx_Channel；正文：晚上好（句前 7 秒发送）"]}
    assert not knowledge_observe._corroborated(sender_only, "zmx", ctx)
    body = {"cue_id": 2, "readings": {}, "danmaku": ["[sc] 发送者：路人；正文：zmx晚上好（句前 7 秒发送）"]}
    assert knowledge_observe._corroborated(body, "zmx", ctx)


def test_the_listening_page_shows_a_doubts_context_chat_when_its_producer_attached_none():
    bcut = _cues(GARBLED)
    doubt = {"id": "d002", "cue_id": 2, "state": "UNRESOLVED", "affects_meaning": True, "current": "怎么样怎么样",
             "readings": {"bcut": "怎么样怎么样"}, "danmaku": []}
    items = listen.build_items(cid="c", doubts=[doubt], bcut_cues=bcut, final_cues=bcut, cut_len=20.0, chat=GARBLED_CHAT)
    assert items[0]["danmaku"] == ac.Context(bcut, GARBLED_CHAT).chat_lines(1) and items[0]["danmaku"]


@pytest.mark.parametrize("word,other,near", [("pan", "pang", True), ("din", "ding", True), ("pan", "ban", False),
                                             ("zi", "zhi", True), ("da", "la", False)])
def test_near_syllable(word, other, near):
    assert ac.near_syllable(word, other) is near
