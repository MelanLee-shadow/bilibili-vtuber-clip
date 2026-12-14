"""The step-9 review and the wide-window arbitration change a reading step 3 settled by context under the same rule as
step 3 (doubt_policy.SETTLE_RULE): the error is pointed out in context, and more recognisers agreeing is not one
(维护者 U59/U108/U698/U700, REQUIREMENTS §6).  The models' own verdicts are scripted; what is checked is the rule the
ordinary entrances put in front of them, the one definition it has, and that a pointed-out error still changes the text."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_review_doubt_authority import _answer, _runner
from test_wide_listen_level import _providers

from src.autoslice.manual_lane import doubt_policy
from src.autoslice.manual_lane.runner import run_clip

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = ROOT / "assets/manual_lane/prompts"
# Two members of the class: step 3 settled the reading by context (confidence high, meaning unchanged) while
# the other recognisers, who share one frequent-word bias, wrote the common word.  Neither is the d022 sentence.
MEMBERS = [("紫伞借给北风", "紫伞借给西风", "d493"), ("纸鹤落在窗台", "纸鹤落在窗外", "d982")]


def _settled(ctx, doubt_id, recogniser_text):
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(state="FIT_CONTEXT", confidence="高", affects_meaning=False, current=recogniser_text,
                   readings={"bcut": recogniser_text, "jianying": recogniser_text},
                   reason="全片语境里只有这个读法讲得通；各家识别器共有同一个高频词偏置")
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def _decision(did, confidence, affects, reason):
    return {"id": did, "confidence": confidence, "affects_meaning": affects, "reason": reason}


@pytest.mark.parametrize(("settled", "recogniser", "did"), MEMBERS)
def test_review_and_wide_arbitration_are_told_to_keep_a_context_settled_reading_without_a_pointed_out_error(
        tmp_path, monkeypatch, settled, recogniser, did):
    _providers(monkeypatch)
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, _answer([_decision(did, "低", True, "仅一家支持")]),
                                    text=settled, doubt_id=did)
    _settled(ctx, did, recogniser)
    cpa.responses.append(_answer([_decision(did, "高", False, "无新的语境错处，保持原字")]))
    assert run_clip(ctx, steps).stopped_at is None
    assert cpa.calls == ["review", "review-wide-held-1"]
    review = (ctx.clip_dir / "cpa/review.prompt.txt").read_text(encoding="utf-8")
    wide = (ctx.clip_dir / "cpa/review-wide-held-1.prompt.txt").read_text(encoding="utf-8")
    for prompt in (review, wide):
        assert doubt_policy.SETTLE_RULE in prompt and "必须指出它在语境里错在哪" in prompt
        assert "只有两家不同厂家的听音来源写法一致" not in prompt and "两家不同厂家一致即" not in prompt
    assert "没有指出原字在语境里错在哪就保持原字" in wide and "各路听写是证据不是票" in wide
    assert "要改或要降低把握，须在 reason 里指出原字在语境里错在哪" in review
    assert (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8").count(settled) == 1


def test_a_pointed_out_context_error_still_changes_the_reading(tmp_path, monkeypatch):
    _providers(monkeypatch)
    settled, recogniser, did = MEMBERS[0]
    reason = "前句已点明对象是西风，原字讲不通；听写两路都写作「西风」且语境成立"
    fixes = {"subtitles": [{"cue_id": 1, "text": recogniser, "reason": reason}]}
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, _answer([_decision(did, "低", True, "待裁")]),
                                    text=settled, doubt_id=did)
    _settled(ctx, did, recogniser)
    cpa.responses.append(_answer([_decision(did, "高", False, reason)], fixes=fixes))
    assert run_clip(ctx, steps).stopped_at is None
    assert recogniser in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    row = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))[0]
    assert row["final_text"] == recogniser and not doubt_policy.is_hold(row)


def test_one_vendor_however_many_runs_or_windows_cannot_release_and_undecidable_meaning_still_holds():
    note = "复审最终判断：定不下"
    one_vendor = {"id": "d493", "state": "FIT_CONTEXT", "confidence": "低", "affects_meaning": True, "runs_same": 4,
                  "final_text": "紫伞借给北风", "review_note": note,
                  "readings": {"audio:38m@w1": "紫伞借给北风", "audio:38m@w2": "紫伞借给北风"}}
    two_vendors = dict(one_vendor, id="d982", readings={"audio:38m@w1": "紫伞借给北风", "jianying": "紫伞借给北风"})
    other_reading = dict(one_vendor, id="d300", readings={"jianying": "紫伞借给西风", "bcut": "紫伞借给西风"})
    assert doubt_policy.holds([one_vendor, two_vendors, other_reading]) == [one_vendor, other_reading]
    # 定不下且影响意思 is still the one hold; a settled, meaning-neutral row is not
    assert doubt_policy.is_hold({"confidence": "低", "affects_meaning": None})
    assert not doubt_policy.is_hold({"state": "FIT_CONTEXT", "confidence": "高", "affects_meaning": False})


def test_the_rule_has_one_definition_shared_with_step_3_and_no_second_wording_survives():
    rules = (PROMPTS / "subtitle_playbook_rules.md").read_text(encoding="utf-8")
    assert "按全片上下文取最可能的读法" in rules and "取最可能的读法" in doubt_policy.SETTLE_RULE
    assert "有听音证据且通顺即定" in doubt_policy.SETTLE_RULE and "指出了错处" in doubt_policy.SETTLE_RULE
    assert doubt_policy.HOLD_RULE.count(doubt_policy.SETTLE_RULE) == 1
    for name in ("review.md", "review_held.md", "listen_wide.md", "subtitle_review.md"):
        text = (PROMPTS / name).read_text(encoding="utf-8")
        assert "两家不同厂家" not in text and "才放行" not in text, name
    for text in (doubt_policy.HOLD_RULE, doubt_policy.is_hold.__doc__ or ""):
        assert "两家不同厂家的听音来源写法一致" not in text and "不同厂家一致即" not in text
    assert "一致即定" not in "".join(doubt_policy.overruled_review_lines(
        [{"id": "d033", "review_note": "复审最终判断：x", "confidence": "低", "affects_meaning": True,
          "final_text": "甲", "readings": {"audio:38m@w1": "甲", "jianying": "甲"}}], []))
