"""Step 3 mishearing combinations and mishearing self-learning with its guards (维护者).

A literal reading that makes no sense is learned freely; an ordinary expression is learned only with evidence that does
not come from the lane's own output; a learned surface later kept as what she said leaves the table.

Synthetic names, dates and rows only.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.autoslice.knowledge.knowledge_graph import Graph, Node, Source
from src.autoslice.manual_lane import knowledge_observe as ko
from src.autoslice.manual_lane import noun_common
from src.autoslice.manual_lane import playbook_evidence as pe
from src.autoslice.manual_lane.layout import REPO_ROOT

NAME = "abc"
NODE = Node(id="community:abc", kind="community", names={"display": NAME, "subtitle": NAME}, aliases=(), summary="",
            status="accepted", sources=(Source("owner", "test", None),))


def sealed(tmp_path, rows, name="clip"):
    clip_dir = tmp_path / name
    (clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (clip_dir / "subs/doubts.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return SimpleNamespace(clip_dir=clip_dir)


@pytest.fixture
def sealed_ctx(tmp_path):
    return lambda rows: sealed(tmp_path, rows)


@pytest.fixture
def ordinary(monkeypatch):
    """`noun_common.is_common` answers from this set, so the test does not depend on the published corpus."""
    words: set[str] = set()
    monkeypatch.setattr(noun_common, "is_common", lambda w: w in words)
    return words


def row(final, readings, **extra):
    return {"id": "d001", "final_text": final, "readings": readings, **extra}


def test_combined_mishearings_detects_head_and_recurring_tail_recombination():
    pairs = [{"misheard": "给我修", "standard": NAME}, {"misheard": "提莫熊", "standard": NAME},
             {"misheard": "皮毛熊", "standard": NAME}]
    hits = pe.combined_mishearings(["这是什么给我熊打一拳", "这是什么给我宠打一拳"], pairs)
    assert {h["heard"]: h["standard"] for h in hits} == {"给我熊": NAME, "给我宠": NAME}
    assert pe.combined_mishearings(["今天给我修一下电脑", "随便聊聊天气"], pairs) == []


def test_both_prompts_give_high_confidence_only_when_the_literal_reading_does_not_make_sense():
    playbook = (REPO_ROOT / "assets/manual_lane/prompts/subtitle_playbook.md").read_text(encoding="utf-8")
    for text in (pe.HINTS_NOTE, playbook):
        assert 'confidence="高"' in text and "讲不通" in text and "通顺的普通说法" in text
        assert "near_names）与本" not in text and "近音候选）与本槽音节" not in text


def test_a_nonsense_surface_is_learned_without_any_other_evidence(sealed_ctx, ordinary):
    rows = [row("然后abc账号已封禁", {"bcut": "然后请问熊账号已封禁", "asr:mai": "然后请问熊账号已封禁"})]
    found = ko.harvest_mishearings(sealed_ctx(rows), Graph([NODE], []))
    assert [(h["name"], h["of"]) for h in found] == [("请问熊", NODE.id)]


def test_a_sentence_step3_wrote_with_low_confidence_is_not_learned_from(sealed_ctx, ordinary):
    rows = [row("然后abc账号已封禁", {"bcut": "然后请问熊账号已封禁"}, confidence="低")]
    assert ko.harvest_mishearings(sealed_ctx(rows), Graph([NODE], [])) == []


def test_an_ordinary_surface_needs_evidence_that_is_not_mai_or_an_emote(sealed_ctx, ordinary):
    ordinary.add("请问熊")
    g = Graph([NODE], [])
    plain = row("然后abc账号已封禁", {"bcut": "然后请问熊账号已封禁"})
    assert ko.harvest_mishearings(sealed_ctx([plain]), g) == []
    mai_only = row("然后abc账号已封禁", {"bcut": "然后请问熊账号已封禁", "asr:mai@win": "然后abc账号已封禁"},
                   danmaku=["[abc_大笑]（句前 3 秒发送）"])
    assert ko.harvest_mishearings(sealed_ctx([mai_only]), g) == []
    other = row("然后abc账号已封禁", {"bcut": "然后请问熊账号已封禁", "asr:moss": "然后abc账号已封禁"})
    assert [h["name"] for h in ko.harvest_mishearings(sealed_ctx([other]), g)] == ["请问熊"]
    chat = row("然后abc账号已封禁", {"bcut": "然后请问熊账号已封禁"}, danmaku=["abc怎么了（句前 5 秒发送）"])
    assert [h["name"] for h in ko.harvest_mishearings(sealed_ctx([chat]), g)] == ["请问熊"]


def test_a_learned_surface_kept_as_said_in_a_later_sealed_clip_leaves_the_table(tmp_path, ordinary):
    task = tmp_path / "task"
    g = Graph([NODE], [])
    for cid, day in (("one", "2010-05-01"), ("two", "2010-05-02")):
        ctx = sealed(tmp_path, [row("然后abc账号已封禁", {"bcut": "然后请问熊账号已封禁"})], cid)
        ko.add_observed(task, ko.harvest_mishearings(ctx, g), {"cid": cid, "recording_date": day})
    assert [p["misheard"] for p in ko.observed_mishearing_pairs(task)] == ["请问熊"]
    later = sealed(tmp_path, [row("我想请问熊猫馆在哪", {"bcut": "我想请问熊猫馆在哪"})], "three")
    witness = {"cid": "three", "recording_date": "2010-05-03"}
    assert ko.contradict_mishearings(task, later, witness) == ["请问熊"]
    assert ko.observed_mishearing_pairs(task) == []
    assert ko.contradict_mishearings(task, later, witness) == []          # the same clip is one contradiction


@pytest.mark.parametrize(("text", "slots"), [
    ("谢谢蹦蹦的小花花", ["蹦蹦"]),
    ("谢谢甲乙丙送的舰长！感谢丁戊的SC", ["甲乙丙", "丁戊"]),
    ("感谢大家的礼物，刚才abc说了什么", ["大家"]),
    ("谢谢你今天来陪我聊天", []),
])
def test_only_the_sender_slot_of_a_gift_thanks_is_a_viewer(text, slots):
    assert ko.thanked_senders(text) == slots


def test_low_conf_noun_questions_preserve_declared_affects_meaning_for_semantic_challenge():
    """Keyword-based gift-thanks exemptions in step3_doubts are retired so all unsettled meaning-flagged noun questions
    enter the unified pre-burn semantic_challenge loop regardless of phrasing (维护者)."""
    from src.autoslice.manual_lane import step3_doubts
    decided = {"state": "KEEP", "final_text": "感谢蹦蹦的辣条，刚才abc说要来", "affects_meaning": False,
               "source": "CPA", "maintained": False, "confidence": "低"}
    asked = [{"text": "蹦蹦", "kind": "person", "why": "不认识", "affects_meaning": True},
             {"text": "abc", "kind": "person", "why": "不确定是谁", "affects_meaning": False}]
    out = step3_doubts.decided_doubt({"id": "d001", "current": decided["final_text"]}, decided, {"noun_questions": asked})
    assert [q["affects_meaning"] for q in out["noun_questions"]] == [True, False]
    assert out["affects_meaning"] is True
