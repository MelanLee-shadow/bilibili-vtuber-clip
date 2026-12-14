"""Tests for shared syntactic frames (bilateral, prefix-only, suffix-only), cross-lingual voicing/phonotactic-gap
matching, unmasked step-3 name_consistency, and retirement of masked noun ENTITY_UNSETTLED deadlocks."""
from __future__ import annotations

import json
from types import SimpleNamespace

from src.autoslice.manual_lane import (
    doubt_policy,
    entity_settle,
    name_consistency,
    name_match,
    playbook_evidence as pe,
    playbook_vote,
    shared_skeleton,
    stages,
    syllable_confusion,
)


def test_cross_lingual_voicing_and_mandarin_phonotactic_gap_matches_foreign_proper_nouns_without_hardcoding():
    assert name_match.spoken_syllables_of_surface("kimo熊") == ("ki", "mo", "xiong")
    assert name_match.spoken_syllables_of_surface("Girimi") == ("gi", "ri", "mi")
    assert name_match.spoken_syllables_of_surface("Mujica") == ("mu", "ji", "ka")
    assert name_match.spoken_syllables_of_surface("kmx") is None
    assert syllable_confusion.split_foreign_word("Lily") == ("li", "li")
    assert syllable_confusion.split_foreign_word("nightin") is None

    c3 = syllable_confusion.cross_lingual_sequence_cost(("ki", "mo", "xiong"), ("gei", "wo", "chong"))
    c4 = syllable_confusion.cross_lingual_sequence_cost(("ki", "mo", "xiong"), ("gei", "wo", "chong", "wu"))
    assert c3 is not None and c3 < 0.30
    assert c4 is not None and c4 < 0.36

    assert syllable_confusion.cross_lingual_sequence_cost(("ki", "mo", "xiong"), ("gei", "wo", "yi")) is None
    assert syllable_confusion.cross_lingual_sequence_cost(("ki", "mo", "xiong"), ("zhe", "shi", "shen", "me")) is None

    cg = syllable_confusion.cross_lingual_sequence_cost(("gi", "ri", "mi"), ("gei", "li", "mi"))
    assert cg is not None and cg < 0.20


def test_shared_skeleton_supports_bilateral_prefix_only_and_suffix_only_frames():
    b = shared_skeleton.extract_skeleton("这是什么猪打一拳", "这是什么给我宠物打一拳")
    assert b == ("both_sides", "这是什么", "打一拳", "猪", "给我宠物")

    b_drop = shared_skeleton.extract_skeleton("这什么猪打一拳", "这是什么给我宠打一拳")
    assert b_drop == ("both_sides", "这是什么", "打一拳", "猪", "给我宠")

    p = shared_skeleton.extract_skeleton("到底爱不爱李豆沙", "到底爱不爱给我宠")
    assert p == ("prefix_only", "到底爱不爱", "", "李豆沙", "给我宠")

    s = shared_skeleton.extract_skeleton("李豆沙怎么怎么样", "给我宠怎么怎么样")
    assert s == ("suffix_only", "", "怎么怎么样", "李豆沙", "给我宠")

    s_short = shared_skeleton.extract_skeleton("温柔美女打一拳", "给我宠物打一拳")
    assert s_short == ("suffix_only", "", "打一拳", "温柔美女", "给我宠物")

    cands = shared_skeleton.extract_skeleton_candidates("李豆沙怎么这样", "李默怎么这样")
    assert ("suffix_only", "", "怎么这样", "李豆沙", "李默") in cands
    assert shared_skeleton.shared_skeleton_slots(
        {1: ["给我宠物打一拳"]}, [1, 2], [{"text": "温柔美女打一拳"}], [], cues=[{"id": 1, "start_s": 1.0, "end_s": 2.0}],
    ) is not None


def test_shared_skeleton_merges_adjacent_short_cues_and_surfaces_phonetic_candidates():
    cues = [
        {"id": 40, "start_s": 81.98, "end_s": 83.58, "text": "这什么猪打一拳"},
        {"id": 41, "start_s": 83.58, "end_s": 84.10, "text": "这是什么"},
        {"id": 42, "start_s": 84.10, "end_s": 85.46, "text": "给我宠物打一拳"},
    ]
    by_cue = {
        40: ["这什么猪打一拳", "这是什么猪打一拳"],
        41: ["这是什么"],
        42: ["给我宠物打一拳", "给我宠打一拳"],
    }
    rows = [
        {"t_s": 75.07, "text": "这是什么，猪，打一拳"},
        {"t_s": 77.64, "text": "李豆沙到底爱不爱kmx"},
        {"t_s": 82.86, "text": "温柔美女 打一拳"},
        {"t_s": 84.57, "text": "又在狗塑kmx！"},
    ]
    names = name_match.entries([])
    hints = pe.extra_echo_hints(by_cue, [40, 41, 42], rows, names, {}, cues=cues)
    assert 42 in hints and "shared_skeleton" in hints[42]
    skels = hints[42]["shared_skeleton"]
    kinds = {s["kind"] for s in skels}
    assert "both_sides" in kinds and "suffix_only" in kinds
    top_cands = [c["name"] for s in skels for c in (s.get("phonetic_candidates") or ())]
    assert "kmx" in top_cands


def test_masked_noun_records_no_longer_block_step8_while_pronoun_ambiguity_still_blocks(tmp_path):
    step4 = next(s for s in stages.STEPS if s.key == "speaker").run
    assert "noun_recheck" not in getattr(step4, "__qualname__", "")

    clip_dir = tmp_path / "clip"
    (clip_dir / "subs").mkdir(parents=True)
    entity_settle.save(clip_dir, {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "bindings": [],
        "objects": [],
        "changes": [],
        "questions": [],
        "nouns": {
            "status": "settled",
            "bindings": [{"id": "n004", "cue": 39, "before": "我宠物", "state": "open",
                          "kept": "unknown", "affects_meaning": True}],
        },
    })
    ctx = SimpleNamespace(clip_dir=clip_dir)
    assert entity_settle.unsettled(ctx) == ""

    entity_settle.save(clip_dir, {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "bindings": [{"id": "p001", "cue": 47, "before": "她", "state": "open",
                      "kept": "ambiguous", "affects_meaning": True}],
        "objects": [],
        "changes": [],
        "questions": [],
    })
    assert "句47「她」" in entity_settle.unsettled(ctx)


def test_vote_split_clause_low_confidence_is_not_masked_by_high_prefix():
    run_a = [{"id": "d001", "final_text": "这是什么，给我重打一拳", "drop": False, "state": "ADOPT",
              "confidence": "低", "affects_meaning": True, "reason": "a"}]
    run_b = [
        {"id": "d001", "final_text": "这是什么？", "drop": False, "state": "KEEP",
         "confidence": "高", "affects_meaning": False, "reason": "b1"},
        {"id": "d002", "final_text": "给我宠物打一拳？", "drop": False, "state": "KEEP",
         "confidence": "低", "affects_meaning": True, "reason": "b2"},
    ]
    run_c = [
        {"id": "d001", "final_text": "这是什么？给我宠物打一拳？", "drop": False, "state": "ADOPT",
         "confidence": "低", "affects_meaning": True, "reason": "c"},
        {"id": "d002", "final_text": "", "drop": True, "state": "ADOPT",
         "confidence": "高", "affects_meaning": False, "reason": "merged"},
    ]
    # Case 1: merged run_c is lead -> single merged row must have runs_same=2, runs_high=0, held=True
    merged_c_lead, _ = playbook_vote.merge([run_c, run_a, run_b])
    assert merged_c_lead[0]["runs_same"] == 2
    assert merged_c_lead[0]["runs_high"] == 0
    assert merged_c_lead[0]["confidence"] == "低"
    assert doubt_policy.is_hold(merged_c_lead[0]) is True
    # Case 2: split run_b is lead -> second sub-cue ('给我宠物打一拳？') has runs_same=2, runs_high=0, held=True
    merged_b_lead, _ = playbook_vote.merge([run_a, run_b, run_c])
    assert merged_b_lead[1]["runs_same"] == 2 and merged_b_lead[1]["runs_high"] == 0
    assert doubt_policy.is_hold(merged_b_lead[1]) is True


def test_playbook_step3_unmasked_name_consistency_unifies_cross_run_candidates(tmp_path):
    clip_dir = tmp_path / "clip"
    (clip_dir / "danmaku").mkdir(parents=True)
    (clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 5.0, "text": "礼墨今天来玩啦"}], ensure_ascii=False), encoding="utf-8",
    )
    bcut = [{"id": 1, "start_s": 1.0, "end_s": 3.0, "text": "李默今天来玩啦"}]
    answers = [{
        "id": "d001", "state": "KEEP", "final_text": "李默今天来玩啦", "drop": False,
        "confidence": "高", "affects_meaning": False, "reason": "keep",
        "noun_questions": [{"text": "李默", "kind": "person", "why": "写法待定", "affects_meaning": False,
                            "candidates": ["礼墨"]}],
    }]

    class _FakeCpa:
        def ask(self, _ctx, call_id, prompt, **_kw):
            assert "李默今天来玩啦" in prompt and "〔n" not in prompt
            resp = json.dumps([{"group": "g01", "is_name": True, "spelling": "礼墨", "places": ["p001"], "reason": "弹幕与专名表"}])
            return {"call_id": call_id, "rc": 0, "response_text": resp, "requests": 1, "usage": {"total_tokens": 50}}

    fake_cpa = _FakeCpa()
    ctx = SimpleNamespace(
        clip_dir=clip_dir,
        state=SimpleNamespace(data={"clip": {"start_ms": 0, "end_ms": 10000, "hook": ""}}),
        adapters=SimpleNamespace(cpa=fake_cpa),
    )

    class _FakeAgent:
        def __init__(self):
            self.ctx = ctx
            self.bcut = bcut
            self.calls = []

        def decisions(self, ans):
            return {"d001": ans[0]}, [{
                "id": "d001", "cue_id": 1, "current": "李默今天来玩啦", "state": "KEEP",
                "final_text": ans[0]["final_text"], "readings": {"bcut": "李默今天来玩啦"}, "danmaku": [],
            }]

        def unreleasable(self, _ans):
            return []

    import src.autoslice.manual_lane.step_io as step_io
    orig_ask = step_io._ask_cpa
    step_io._ask_cpa = fake_cpa.ask
    try:
        agent = _FakeAgent()
        settled_rows, note = name_consistency.settle_playbook_rows(agent, answers)
        # Verify rollback keeps subs/name_consistency.json and summary_line consistent with reverted rows
        agent_rb = _FakeAgent()
        agent_rb.unreleasable = lambda _ans: [{"id": "d001"}]
        rb_rows, rb_note = name_consistency.settle_playbook_rows(agent_rb, answers)
        rb_doc = json.loads((clip_dir / "subs/name_consistency.json").read_text(encoding="utf-8"))
    finally:
        step_io._ask_cpa = orig_ask

    assert answers[0]["final_text"] == "李默今天来玩啦"
    assert settled_rows[0]["final_text"] == "礼墨今天来玩啦"
    assert settled_rows[0]["state"] == "ADOPT"
    assert "礼墨" in note
    assert rb_rows[0]["final_text"] == "李默今天来玩啦"
    assert rb_doc["changes"] == [] and "改名 0 处" in rb_note
