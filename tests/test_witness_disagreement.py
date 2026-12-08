"""Independent-witness wording disagreements become exact-final nominations.

Fixtures are trimmed from the 闺蜜 package (BV1067137714): final cues in
delivery time, witness cues in media time (intro offset 2520 ms).
"""

import json

import pytest

from src.autoslice.witness_disagreement import assess_correspondence_text, find_witness_disagreements

OFFSET = 2520


def _ts(ms):
    s, m = divmod(ms, 1000)
    mi, s = divmod(s, 60)
    return f"00:{mi:02d}:{s:02d},{m:03d}"


def _srt(rows, shift=0):
    return "\n\n".join(
        f"{i}\n{_ts(a + shift)} --> {_ts(b + shift)}\n{t}"
        for i, (a, b, t) in enumerate(rows, 1)) + "\n"


def _pair(final_text, witness_text, *, offset=OFFSET):
    final = _srt([(1000, 4000, final_text)])
    witness = _srt([(1000, 4000, witness_text)], shift=offset)
    return final, witness


def _noms(final_text, witness_text):
    final, witness = _pair(final_text, witness_text)
    return find_witness_disagreements(final, witness, intro_offset_ms=OFFSET)


def test_wording_swap_is_nominated_with_both_spans_and_pinyin():
    nom, = _noms("你，你不觉得我跟别，别人说能发挥很不道德吗",
                 "你你不觉得我跟别别人说你坏话很不道德吗")
    assert (nom["final_span"], nom["witness_span"]) == ("能发挥", "你坏话")
    assert nom["final_pinyin"] == ["neng", "fa", "hui"]
    assert nom["witness_pinyin"] == ["ni", "huai", "hua"]
    assert nom["evidence_source"] == "witness" and nom["cue_index"] == 1
    assert nom["proposed_full_cue"] == "你，你不觉得我跟别，别人说你坏话很不道德吗"


def test_multi_char_swap_across_unchanged_char_is_one_span():
    nom, = _noms("看了不许跟别人说话", "看来我不去跟别人说话")
    assert (nom["final_span"], nom["witness_span"]) == ("了不许", "来我不去")
    assert nom["proposed_full_cue"] == "看来我不去跟别人说话"


def test_dropped_word_is_nominated():
    nom, = _noms("偷了你的金手镯去卖", "偷你的金手镯去卖")
    assert (nom["final_span"], nom["witness_span"]) == ("了", "")
    assert nom["repair_class"] == "spoken_unit"
    assert nom["proposed_full_cue"] == "偷你的金手镯去卖"


@pytest.mark.parametrize("final_text,witness_text", [
    ("她是直女啊", "她是侄女啊"),            # channel-fixed spelling (surface canon)
    ("她是侄女啊", "她是直女啊"),
    ("那她说是那个切片吗", "那他说是那个切片吗"),   # pronouns owned by another stage
    ("那TA说是那个切片吗", "那她说是那个切片吗"),
    ("那它说是那个切片吗", "那她说是那个切片吗"),
    ("你，你不觉得很不道德吗", "你你不觉得很不道德吗"),  # punctuation + stutter
    ("你不觉得很不道德吗", "你你不觉得很不道德吗"),
    ("我觉得，我觉得可以", "我觉得可以"),
    ("真的吗？", "真的吗"),
    ("同一句话", "同一句话"),
])
def test_normalized_equivalents_are_not_disagreements(final_text, witness_text):
    assert _noms(final_text, witness_text) == []


def test_homophone_with_identical_pinyin_is_not_nominated():
    assert _noms("他在做作业", "他在做作业") == []
    assert _noms("事实如此", "是实如此") == []


def test_intro_offset_is_applied_once_and_intro_speech_is_not_a_claim():
    final = _srt([(500, 3000, "不是给别人说")])
    witness = _srt([(0, 2000, "欢迎收看本期节目"), (500, 3000, "不是给别人说")], shift=0)
    witness = _srt([(0, 2400, "欢迎收看本期节目"), (500 + OFFSET, 3000 + OFFSET, "不是给别人说")])
    assert find_witness_disagreements(final, witness, intro_offset_ms=OFFSET) == []
    with pytest.raises(ValueError):
        find_witness_disagreements(final, witness, intro_offset_ms=-1)


def test_receipt_block_counts_nominations():
    final, witness = _pair("偷了你的金手镯去卖", "偷你的金手镯去卖")
    block = assess_correspondence_text(final, witness, intro_offset_ms=OFFSET)
    assert block["nomination_count"] == 1 and len(block["nomination_ids"]) == 1


def _equivalence():
    return {
        "status": "EQUIVALENT", "current_meaning": "感谢小明送来的灯牌。",
        "alternative_meaning": "名字写作晓明时仍是感谢同一人送来的灯牌。",
        "shared_meaning": "感谢刚送灯牌的同一名观众。", "uncertain_detail": "观众名字明前一字的写法。",
        "context_basis": "第2句将小明和晓明明确绑定为同一观众，且明确此人刚送灯牌。",
        "evidence_cue_ids": [1, 2],
    }


def _reviewer_with_noncritical_risk(prompt):
    if "本次只补齐" in prompt:
        return json.dumps({"findings": [{
            "cue": 1, "content_risk": "noncritical_uncertainty",
            "risk_basis": "邻句确认小明和晓明是同一送灯牌者，字形疑点不改变整句所指和谢礼含义。",
            "meaning_equivalence": _equivalence()}]})
    # A independently opens the wording question; I enriches it under R2.
    return json.dumps({"findings": [{"cue": 1, "kind": "context",
        "repair_class": "phonetic", "suspect": "明", "proposed_full_cue": "谢谢小红的灯牌",
        "why": "当前谢礼称呼需核对", "content_risk": "noncritical_uncertainty",
        "risk_basis": "邻句明确同一送灯牌观众，字形疑点不改变谢礼含义。",
        "meaning_equivalence": _equivalence()}]})


# ---- wiring: real post-burn entry, receipt, and release gate -------------
