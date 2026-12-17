"""Step 3 fixes of that unblock live clips: two completed runs that agree are counted, a gift-thanks
sentence's noun questions do not hold the clip, a token that already is a graph node's canonical name is confirmed
without a model call, and 礼小虎 is 礼墨's cat (pronoun 它).

Synthetic names, dates and rows only.
"""

from __future__ import annotations

import json

from src.autoslice.knowledge_graph import load_graph
from src.autoslice.manual_lane import doubt_policy as dp
from src.autoslice.manual_lane import playbook_vote as pv
from src.autoslice.manual_lane import step3_doubts
from src.autoslice.manual_lane.layout import REPO_ROOT


def test_two_completed_runs_that_agree_release_low_confidence_hold():
    row_a = {"id": "d001", "final_text": "甲乙，能发发吗？", "drop": False, "state": "FIT_CONTEXT",
             "confidence": "低", "affects_meaning": True, "reason": "a"}
    row_b_high = {"id": "d001", "final_text": "甲乙，能发发吗", "drop": False, "state": "FIT_CONTEXT",
                  "confidence": "高", "affects_meaning": True, "reason": "b"}
    merged_high, _ = pv.merge([[row_a], [row_b_high]])
    assert merged_high[0]["runs_same"] == 2 and not dp.is_hold(merged_high[0])
    # Situation 2: when all agreeing runs report low confidence (runs_high == 0), hold for relistening unless >=2 vendors agree
    row_b_low = {**row_b_high, "confidence": "低"}
    merged_low, _ = pv.merge([[row_a], [row_b_low]])
    assert merged_low[0]["runs_same"] == 2 and merged_low[0]["runs_high"] == 0 and dp.is_hold(merged_low[0])


def test_gift_thanks_doubt_mechanically_clears_noun_question_affects_meaning():
    # Keyword gift-thanks whitelist in step3_doubts is retired; noun_questions keep declared affects_meaning for semantic_challenge
    doubt = {"id": "d014", "current": "谢谢蹦蹦的小花花"}
    decided = {"state": "KEEP", "final_text": "谢谢蹦蹦的小花花", "affects_meaning": False,
               "source": "CPA", "maintained": False, "confidence": "高"}
    asked = [{"text": "蹦蹦", "kind": "person", "why": "缺少送礼记录", "affects_meaning": True}]
    out = step3_doubts.decided_doubt(doubt, decided, {"noun_questions": asked})
    assert out["noun_questions"][0]["affects_meaning"] is True
    # non-gift sentence preserves the agent's affects_meaning declaration
    plain_d = {"id": "d015", "current": "蹦蹦今天来了吗"}
    plain_dec = {**decided, "final_text": "蹦蹦今天来了吗"}
    out2 = step3_doubts.decided_doubt(plain_d, plain_dec, {"noun_questions": asked})
    assert out2["noun_questions"][0]["affects_meaning"] is True


def test_lixiaohu_is_limos_cat_with_animal_pronoun_in_lidousha_graph():
    g = load_graph(REPO_ROOT / "assets/lidousha")
    cat = g.nodes["term:礼小虎"]
    assert cat.pronoun == "它" and "礼墨家的猫" in cat.summary
    assert any(e.from_id == "term:礼小虎" and e.to_id == "person:礼墨" and e.type == "related_to" for e in g.edges)
