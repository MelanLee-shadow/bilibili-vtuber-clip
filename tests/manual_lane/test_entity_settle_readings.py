"""Entity settlement: the model that binds pronouns is told which sentences read a chat record aloud, and whose words they are.

12-05 u1542160 句110-114: she read a viewer's message (「我还是接着嗑我和三文鱼的CP吧」) and asked 「为什么是她和三文鱼的CP啊」
about its writer; the model, shown the sentences only, took the message's 我 for the host and bound the pronoun to her.
A reading is found the one way step 3 finds it (read_aloud_copy.reading over danmaku/lines.json) and marked on its row.

Synthetic names and rows only.
"""

from __future__ import annotations

import json
import re

from test_entity_settle import ScriptCpa, clip

from src.autoslice.knowledge_graph import Graph
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import read_aloud_copy as rac
from src.autoslice.manual_lane.runner import StepOutcome

ROWS = ["我念一下这条SC", "我还是接着嗑我和三文鱼的CP吧", "为什么是她和三文鱼的CP啊"]
SC = {"t_s": 1.2, "type": "sc", "sender": "某观众", "text": "我还是接着嗑我和三文鱼的CP吧"}
MARK = "念的是SC，发送者「某观众」"


def subs(prompt):
    return prompt.split("## 整片字幕", 1)[1].split("## 怎么答", 1)[0]


def known(prompt):
    block = prompt.split("## 本片已知的对象", 1)[1].split("\n## ", 1)[0]
    return json.loads(block[block.index("["):block.rindex("]") + 1])


def model(prompt):
    """Binds the mark the way the prompt lets it: to the sender when the reading is marked, else to the host."""
    marks = re.findall(r"(p\d{3})（", prompt)
    if MARK in prompt:
        return {"objects": [{"id": "n1", "class": "VIEWERS", "names": ["某观众"], "group": "single"}],
                "bindings": [{"id": m, "object": "n1", "why": "句2念的是某观众的SC"} for m in marks]}
    host = next(o["id"] for o in known(prompt) if o["class"] == "HOST")
    return {"bindings": [{"id": m, "object": host, "why": "句2说「我和三文鱼的CP」"} for m in marks]}


def run(tmp_path, chat, rows=ROWS):
    cpa = ScriptCpa(model)
    ctx = clip(tmp_path, rows, cpa, speaker=False)
    if chat is not None:
        (ctx.clip_dir / "danmaku").mkdir()
        (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(chat, ensure_ascii=False), encoding="utf-8")
    es.settle_step3(ctx, StepOutcome(True), imported=None, graph=Graph([], []))
    return cpa.prompts[0], es.load(ctx.clip_dir)


def test_a_sentence_that_reads_an_sc_is_marked_with_its_sender_and_its_writer_is_not_bound_to_the_host(tmp_path):
    prompt, record = run(tmp_path, [SC])
    assert f"2. 我还是接着嗑我和三文鱼的CP吧　〔{MARK}〕" in prompt
    assert subs(prompt).count("〔念的是") == 1 and "1. 我念一下这条SC\n" in subs(prompt)
    (b,) = record["bindings"]
    obj = next(o for o in record["objects"] if o["id"] == b["object"])
    # the sender is a name of the chat file, so the object is a viewer with the file as its class source (U718): his glyph is written
    assert obj["class"] == "VIEWERS" and obj["class_ref"].endswith("sender:某观众") and b["state"] == es.DEFAULT and b["token"] == "他"


def test_the_prompt_says_whose_words_a_reading_is():
    text = (es.PKG_ROOT / "assets/manual_lane/prompts/entity_settle.md").read_text(encoding="utf-8")
    assert "〔念的是SC，发送者「…」〕" in text and "「」括起来的话" in text and "不要绑到主播" in text
    assert "标记里的「原文」" in text and "【代词】" in text


def test_control_her_own_words_and_a_missing_chat_file_mark_nothing(tmp_path):
    other = dict(SC, text="今天的歌好好听啊大家晚安")
    prompt, _record = run(tmp_path / "own", [other])
    assert "〔念的是" not in subs(prompt)
    prompt, _record = run(tmp_path / "none", None)
    assert "〔念的是" not in subs(prompt)


def test_read_records_takes_a_record_sent_before_the_sentence_ends_and_not_one_sent_after():
    cues = [{"text": ROWS[1], "start_s": 2.0, "end_s": 2.9}]
    assert rac.read_records(cues, [SC]) == {1: SC}
    assert rac.read_records(cues, [dict(SC, t_s=5.0)]) == {}
    plain = dict(SC, type=None, sender=None)
    assert rac.read_records(cues, [plain]) == {1: plain}


def restart_row(prompt):
    return next(line for line in subs(prompt).splitlines() if "〔念的是" in line)


def test_a_reading_with_her_restart_shows_the_model_the_record_with_its_pronoun_blanked(tmp_path):
    """12-19 semantictalk_1578370_1685790_12081230_m 句47: 「安晚知道她，你是她老公吗」 over the comment 「安晚知道你是她老公吗」 was
    marked 念的是弹幕 only; the model, not seeing that the first 她 is no part of the comment, bound it to two objects."""
    comment = {"t_s": 0.5, "text": "三文鱼知道你是她搭档吗"}
    prompt, _record = run(tmp_path, [comment], ["好", "三文鱼知道她，你是她搭档吗？"])
    row = restart_row(prompt)
    assert row == "2. 三文鱼知道〔p001〕，你是〔p002〕搭档吗？　〔念的是弹幕，原文「三文鱼知道你是【代词】搭档吗」〕"
    assert not re.search("[他她它]|TA", re.sub(r"【代词】|念的是", "", row.split("　〔", 1)[1]))      # the glyph is not given back


def test_a_restart_at_the_start_of_an_sc_marks_its_sender_and_the_record(tmp_path):
    sc = dict(SC, t_s=0.5, text="三文鱼知道你是她搭档吗")
    prompt, _record = run(tmp_path, [sc], ["好", "三文鱼知道，三文鱼知道你是她搭档吗"])
    assert restart_row(prompt) == "2. 三文鱼知道，三文鱼知道你是〔p001〕搭档吗　〔念的是SC，发送者「某观众」，原文「三文鱼知道你是【代词】搭档吗」〕"


def test_a_word_for_word_reading_carries_no_record_and_her_own_sentence_nothing(tmp_path):
    comment = {"t_s": 0.5, "text": "三文鱼知道你是她搭档吗"}
    prompt, _record = run(tmp_path, [comment], ["好", "三文鱼知道你是她搭档吗？"])
    assert restart_row(prompt).endswith("　〔念的是弹幕〕")
    prompt, _record = run(tmp_path / "own", [comment], ["好", "今天的歌好好听啊大家晚安她也来了"])
    assert "〔念的是" not in subs(prompt)
