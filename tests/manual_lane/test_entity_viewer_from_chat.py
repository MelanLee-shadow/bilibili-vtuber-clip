"""Entity settlement: a name the clip's recorded chat file has is a viewer (维护者, ledger U718).

A new object the model makes, whose name is a sender of `danmaku/lines.json` (an SC, a gift or a guard record carries its
sender; an ordinary comment keeps none), gets class VIEWERS with the file as its class source and is settled like any
class-sourced object.  A name the file does not have keeps the model's class and no source: the glyph stays, `open`.

Synthetic names and rows only.
"""

from __future__ import annotations

import json

from test_entity_settle import ScriptCpa, clip

from src.autoslice.knowledge_graph import Graph
from src.autoslice.manual_lane import chat_window
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane.runner import StepOutcome

ROWS = ["谢谢某观众的礼物", "她今天一直在刷屏"]
CHAT = [{"t_s": 1.0, "type": "gift", "sender": "某观众", "text": "", "gift_name": "辣条", "count": 1},
        {"t_s": 1.5, "text": "晚上好呀"},
        {"t_s": 2.0, "type": "sc", "sender": "另 一位", "text": "加油"}]


def model(name, cls="ANON"):
    def answer(prompt):
        return {"objects": [{"id": "n1", "class": cls, "names": [name], "group": "single"}],
                "bindings": [{"id": "p001", "object": "n1", "why": "句1谢的某人"}]}
    return answer


def run(tmp_path, name, chat=CHAT, cls="ANON"):
    ctx = clip(tmp_path, ROWS, ScriptCpa(model(name, cls)), speaker=False)
    if chat is not None:
        (ctx.clip_dir / "danmaku").mkdir()
        (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(chat, ensure_ascii=False), encoding="utf-8")
    es.settle_step3(ctx, StepOutcome(True), imported=None, graph=Graph([], []))
    record = es.load(ctx.clip_dir)
    (b,) = record["bindings"]
    return next(o for o in record["objects"] if o["id"] == b["object"]), b


def test_a_new_object_whose_name_is_a_sender_of_the_chat_file_is_a_viewer_and_is_settled(tmp_path):
    obj, b = run(tmp_path, "某观众")      # the model called him an anonymous person: its class is only a guess
    assert obj["class"] == "VIEWERS" and obj["class_ref"] == "danmaku/lines.json:sender:某观众"
    assert (b["state"], b["before"], b["token"], b["changed"]) == (es.DEFAULT, "她", "他", True)


def test_control_a_name_the_chat_file_does_not_have_keeps_the_models_class_and_the_glyph(tmp_path):
    obj, b = run(tmp_path, "路人甲", cls="VIEWERS")      # even a model-called viewer: no source, kept
    assert obj["class"] == "VIEWERS" and "class_ref" not in obj
    assert (b["state"], b["kept"], b["token"], b["changed"]) == (es.OPEN, es.KEPT_GUESSED_CLASS, "她", False)


def test_control_a_missing_chat_file_and_an_ordinary_comment_make_nobody_a_viewer(tmp_path):
    obj, b = run(tmp_path / "none", "某观众", chat=None)
    assert obj["class"] == "ANON" and b["state"] == es.OPEN
    obj, b = run(tmp_path / "plain", "晚上好呀", chat=CHAT)      # a comment's text is no sender
    assert obj["class"] == "ANON" and b["state"] == es.OPEN


def test_the_match_is_exact_after_the_pipelines_own_normalisation_and_no_nearer(tmp_path):
    obj, _b = run(tmp_path / "space", "另  一位")      # whitespace written otherwise is the same name
    assert obj["class"] == "VIEWERS"
    obj, _b = run(tmp_path / "near", "某观众们")      # a near form is not a sender: no fuzzy match
    assert obj["class"] == "ANON" and "class_ref" not in obj


def test_a_person_who_already_has_a_class_source_is_not_re_classed(tmp_path):
    chat = [{"t_s": 1.0, "type": "sc", "sender": "李豆沙", "text": "加油"}]
    ctx = clip(tmp_path, ["谢谢李豆沙", "她笑了"], ScriptCpa(model("李豆沙", "NAMED")), speaker=False)
    (ctx.clip_dir / "danmaku").mkdir()
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(chat, ensure_ascii=False), encoding="utf-8")
    table = [es.Obj("o1", "HOST", ["李豆沙"], class_ref="session:host")]
    res = es.settle(ctx, ["谢谢李豆沙", "她笑了"], table, es.ep.load_class_defaults(es.PKG_ROOT), graph=Graph([], []),
                    senders=chat_window.senders(ctx.clip_dir))
    assert [o["class"] for o in res.record["objects"]] == ["HOST"]      # the model's duplicate was bound to the host by name


def test_senders_are_the_names_of_records_that_carry_one_each_once(tmp_path):
    clip_dir = tmp_path / "c"
    (clip_dir / "danmaku").mkdir(parents=True)
    (clip_dir / "danmaku/lines.json").write_text(json.dumps(CHAT + [CHAT[0]], ensure_ascii=False), encoding="utf-8")
    assert chat_window.senders(clip_dir) == ["某观众", "另 一位"] and chat_window.senders(tmp_path / "nothing") == []
