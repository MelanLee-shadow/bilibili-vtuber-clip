"""Doubt voting and CPA's final word: the current text votes, readings group by exact original text,
ties are never settled by lexical order, and CPA's choice stands (no after-the-fact override).

U122: every Gemini listening (3.8 Low, and the legacy 3.6 / 3.7 records) is ONE family; a version number is
not another vendor.  ASR engines (jianying, mai, moss) are each their own family."""

from __future__ import annotations

from fakes import rules_with

from src.autoslice.manual_lane import doubt_policy as dp
from src.autoslice.manual_lane import suspicion

CUR = "有0.5那么多吗"
X = "有0.25那么多吗"


def test_gemini_3_8_windows_are_one_family_so_they_do_not_maintain_a_reading():
    m = dp.maintenance({"audio:38m@P0": X, "audio:38m@P1": X}, CUR)
    assert m["maintained"] is False and m["families"] == []


def test_any_audio_reading_is_the_gemini_family_whatever_its_slug_so_an_old_row_cannot_double_a_vote():
    assert dp.witness_family("audio:gone@P0") == dp.witness_family("audio:38m@P0") == "gemini"
    m = dp.maintenance({"audio:38m@P0": X, "audio:gone@P0": X}, CUR)      # a retired level's reading beside 3.8's: one family
    assert m["maintained"] is False and m["families"] == []


def test_legacy_3_6_and_3_7_records_are_the_same_gemini_family_as_3_8():
    assert dp.witness_family("audio:36h@P0") == dp.witness_family("audio:37m@P0") == dp.witness_family("audio:38m@P0")
    assert dp.witness_family("audio:38m@P2") == "gemini"
    m = dp.maintenance({"audio:36h@P0": X, "audio:37m@P0": X, "audio:38m@P0": X, "audio:38m@P1": X}, CUR)
    assert m["maintained"] is False and m["families"] == []


def test_gemini_3_8_agreeing_with_jianying_is_two_families_and_maintains_the_reading():
    m = dp.maintenance({"audio:38m@P0": X, "jianying": X}, CUR)
    assert m["maintained"] is True and m["reading"] == X
    assert m["families"] == ["asr:jianying", "gemini"]


def test_two_independent_families_with_the_same_non_current_reading_maintain_it():
    m = dp.maintenance({"audio:38m@P0": X, "asr:mai": X, "audio:38m@P1": "有一天"}, CUR)
    assert m["maintained"] is True and m["reading"] == X
    assert m["families"] == ["asr:mai", "gemini"]


def test_one_family_alone_does_not_maintain_even_over_many_rounds():
    m = dp.maintenance({"audio:38m@P0": X, "audio:38m@P1": X, "audio:38m@P2": X}, CUR)
    assert m["maintained"] is False and m["families"] == []


def test_an_asr_engine_is_its_own_family():
    m = dp.maintenance({"asr:mai": X, "audio:38m@P0": X}, CUR)
    assert m["maintained"] is True and m["families"] == ["asr:mai", "gemini"]
    j = dp.maintenance({"jianying": X, "asr:moss": X}, CUR)
    assert j["maintained"] is True


def test_bcut_danmaku_and_unknown_keys_never_vote():
    m = dp.maintenance({"bcut": X, "danmaku": X, "mystery": X, "audio:38m@P0": X}, CUR)
    assert m["maintained"] is False


def test_the_current_text_votes_and_can_be_held_by_itself_plus_one_family():
    m = dp.maintenance({"audio:38m@P0": CUR, "audio:38m@P1": X}, CUR)
    assert m["maintained"] is False and m["current_held"] is True


def test_a_tie_that_includes_the_current_text_keeps_the_current_text():
    # current + jianying agree (2 families); gemini + mai agree on another reading (2 families): current wins the tie
    m = dp.maintenance({"jianying": CUR, "asr:mai": X, "audio:38m@P0": X}, CUR)
    assert m["maintained"] is False and m["current_held"] is True and m["tie"] is True


def test_a_tie_without_the_current_text_maintains_nothing_and_is_not_settled_by_order(tmp_path, monkeypatch):
    rules_with(tmp_path, monkeypatch, candidates={"gemini_min_overlap": 0})   # synthetic texts share nothing
    # two readings, each held by two families, neither is the current text: CPA decides (no lexical tie-break)
    readings = {"audio:38m@P0": "甲甲甲", "asr:moss": "甲甲甲", "audio:38m@P1": "乙乙乙", "asr:mai": "乙乙乙"}
    m = dp.maintenance(readings, "丙丙丙")
    assert m["maintained"] is False and m["tie"] is True


def test_punctuation_and_filler_variants_keep_their_own_sources():
    m = dp.maintenance({"audio:38m@P0": "有 0.25，那么多吗", "asr:mai": "嗯有0.25那么多吗。"}, CUR)
    assert m["maintained"] is False
    assert m["candidates"]["有 0.25，那么多吗"]["families"] == ["gemini"]
    assert m["candidates"]["嗯有0.25那么多吗。"]["families"] == ["asr:mai"]


def test_different_numbers_are_never_merged_into_one_reading():
    # 0.5 and 0.25 differ in their digits, so they are two readings even though the letters are close
    m = dp.maintenance({"audio:38m@P0": "有0.25那么多吗", "asr:mai": "有0.5那么多吗"}, CUR)
    assert m["maintained"] is False


def test_candidates_put_the_current_text_first_and_merge_equal_readings():
    cands = dp.candidates({"bcut": CUR, "audio:38m@P0": X, "audio:38m@P1": X, "asr:mai": CUR}, CUR)
    assert cands[0]["text"] == CUR and cands[0]["source"] == "current"
    assert [c["source"] for c in cands][1:] == ["audio:38m@P0"]
    # two 3.8 windows give the same reading: one Gemini family, so supporters is 1 (not 2)
    assert cands[1]["supporters"] == 1 and cands[1]["families"] == ["gemini"]


def test_decide_adopts_cpa_choice_whether_or_not_maintained():
    row = {"state": "ADOPT", "final_text": X, "affects_meaning": True, "confidence": "高"}
    out = dp.decide(row, CUR, maintained=True)
    assert out["state"] == "ADOPT" and out["final_text"] == X and out["maintained"] is True


def test_decide_keep_stands_even_against_a_maintained_reading():
    # TASK-5 item 3 (d051): CPA's KEEP is not overwritten by the two-family reading
    out = dp.decide({"state": "KEEP", "final_text": "随便", "affects_meaning": False}, CUR, maintained=True)
    assert out["state"] == "KEEP" and out["final_text"] == CUR


def test_decide_fit_context_keeps_cpa_text():
    out = dp.decide({"state": "FIT_CONTEXT", "final_text": "有0.5那么多吗", "affects_meaning": True,
                     "confidence": "高"}, CUR, maintained=False)
    assert out["state"] == "FIT_CONTEXT" and out["final_text"] == "有0.5那么多吗" and out["confidence"] == "高"


def test_adopt_or_fit_without_a_text_cannot_be_applied_so_it_is_unresolved():
    assert dp.decide({"state": "ADOPT", "final_text": "", "affects_meaning": True}, CUR,
                     maintained=True)["state"] == "UNRESOLVED"
    assert dp.decide({"state": "FIT_CONTEXT", "final_text": " ", "affects_meaning": True}, CUR,
                     maintained=False)["state"] == "UNRESOLVED"


def test_unresolved_with_a_best_guess_becomes_a_low_confidence_fit_never_a_silent_keep():
    out = dp.decide({"state": "UNRESOLVED", "final_text": X, "confidence": "高"}, CUR, maintained=False)
    assert out["state"] == "FIT_CONTEXT" and out["final_text"] == X and out["confidence"] == "低"


def test_missing_or_unknown_cpa_answer_is_unresolved_never_a_silent_keep():
    assert dp.decide(None, CUR, maintained=False)["state"] == "UNRESOLVED"
    assert dp.decide({"state": "guess", "final_text": "x"}, CUR, maintained=True)["state"] == "UNRESOLVED"


def test_candidates_name_the_independent_sources_that_support_each_reading():
    readings = {"bcut": "现稿", "jianying": "圣母在上", "asr:mai": "圣母在上", "audio:38m@P0": "受在上"}
    cands = dp.candidates(readings, "现稿")
    by_text = {c["text"]: c for c in cands}
    assert by_text["圣母在上"]["supporters"] == 2 and by_text["圣母在上"]["families"] == ["asr:jianying", "asr:mai"]
    assert by_text["受在上"]["supporters"] == 1
    assert cands[0]["text"] == "现稿" and cands[0]["source"] == "current"


def test_escalation_plan_is_asr_then_3_8_only(monkeypatch):
    # U122: no 3.6 and no 3.7 level; a doubt still unsettled after 3.8 goes to CPA's choice, marked low.  TASK-11: the
    # production ladder asks the window ASR (MAI, MOSS) first, Gemini only for what it leaves unsettled
    monkeypatch.delenv("MANUAL_LANE_LADDER")
    assert suspicion.ladder() == suspicion.DEFAULT_LADDER == "asr_first"
    assert suspicion.escalation_levels() == (("L1", "asr", ("mai", "moss")), ("L2", "listen", ("38m",)))
    assert suspicion.LADDERS["gemini"] == (("L1", "listen", ("38m",)),)
    assert all(slugs == ("38m",) for _, kind, slugs in suspicion.escalation_levels() if kind == "listen")


def test_vote_schemes_change_only_who_is_counted_never_which_candidates_are_shown(monkeypatch):
    from src.autoslice.manual_lane import doubt_policy as dp

    readings = {"bcut": "现稿", "jianying": "读法甲", "asr:mai": "读法甲", "audio:38m@P0": "读法乙"}
    monkeypatch.setenv("MANUAL_LANE_VOTE_SCHEME", "u59")
    by = {c["text"]: c for c in dp.candidates(readings, "现稿")}
    assert by["读法甲"]["supporters"] == 2 and by["现稿"]["supporters"] == 1
    monkeypatch.setenv("MANUAL_LANE_VOTE_SCHEME", "no_asr")
    by = {c["text"]: c for c in dp.candidates(readings, "现稿")}
    assert by["读法甲"]["supporters"] == 0 and by["读法甲"]["sources"] == ["asr:mai", "jianying"]
    assert dp.maintenance(readings, "现稿")["maintained"] is False
    monkeypatch.setenv("MANUAL_LANE_VOTE_SCHEME", "no_current")
    by = {c["text"]: c for c in dp.candidates(readings, "现稿")}
    assert by["现稿"]["supporters"] == 0 and by["读法甲"]["supporters"] == 2
    monkeypatch.setenv("MANUAL_LANE_VOTE_SCHEME", "list_only")
    cands = dp.candidates(readings, "现稿")
    assert {c["text"] for c in cands} == {"现稿", "读法甲", "读法乙"} and all("supporters" not in c for c in cands)
    assert "不按家数计票" in dp.vote_prompt_fields()["vote_rule"]


def test_a_wording_two_runs_wrote_is_decided_and_a_sentence_without_a_count_is_held_as_before():
    low = {"state": "FIT_CONTEXT", "confidence": "低", "affects_meaning": True, "final_text": "甲"}
    assert dp.is_hold(low) and dp.is_hold(dict(low, runs_same=1))       # no count, or nobody else wrote it
    assert not dp.is_hold(dict(low, runs_same=2)) and not dp.is_hold(dict(low, runs_same=3))
    assert not dp.is_hold(dict(low, runs_same=1, affects_meaning=False))
    assert dp.is_hold({"state": "UNRESOLVED", "confidence": "低", "affects_meaning": True, "runs_same": 3})   # no wording at all
    decided = dp.decide({"state": "ADOPT", "final_text": "甲", "confidence": "低", "affects_meaning": True,
                                   "runs_same": 2}, "乙", maintained=False)
    assert decided["runs_same"] == 2 and not dp.is_hold(decided)



# 0_290910_trim d065 : the review, with the whole clip, judged 「到，到底是」 low confidence and meaning-changing;
# three runs had written it, every one from the same Gemini listening (38m, two windows), and is_hold released it.
REVIEW = "复审最终判断：“到，到底是”与“倒倒点水”有来源分歧，现有材料无法通过上下文裁定"
D065 = {"id": "trim-d065", "state": "FIT_CONTEXT", "current": "倒倒就是", "final_text": "到，到底是", "confidence": "低",
        "affects_meaning": True, "runs_same": 3, "review_note": REVIEW,
        "readings": {"audio:38m@w1": "到，到底是", "audio:38m@w2": "到，到底是", "jianying": "倒倒点水"}}


def test_review_verdict_undecided_and_meaning_changing_is_not_released_by_runs_of_one_vendor():
    assert dp.is_hold(D065) and dp.agreeing_vendors(D065) == {"gemini"}
    assert dp.is_hold({k: v for k, v in D065.items() if k != "readings"})          # no readings carried at all


def test_runs_and_windows_of_one_vendor_are_one_source():
    gemini = dict(D065, readings={"audio:38m@w1": "到，到底是", "audio:38m@w2": "到，到底是", "audio:38m@w3": "到，到底是"})
    mai = dict(D065, readings={"asr:mai": "到，到底是", "asr:mai@win": "到，到底是"})
    for row in (gemini, mai):
        assert dp.is_hold(row) and len(dp.agreeing_vendors(row)) == 1


def test_two_vendors_writing_the_chosen_wording_release_the_review_verdict():
    across = dict(D065, readings={"audio:38m@w1": "到，到底是", "asr:mai@win": "到，到底是"})
    assert not dp.is_hold(across) and dp.agreeing_vendors(across) == {"gemini", "asr:mai"}
    with_current = dict(D065, current="到，到底是", readings={"jianying": "到，到底是"})
    assert not dp.is_hold(with_current)
    unpunctuated = dict(D065, readings={"audio:38m@w1": "到，到底是", "asr:mai@win": "到到底是"})
    spaced = dict(D065, readings={"audio:38m@w1": "到, 到底是", "asr:mai@win": "到到底是啊"})      # half-width, a filler
    for row in (unpunctuated, spaced):      # 行政 12-06: vendors never agree on punctuation; the true-error score's rule
        assert not dp.is_hold(row) and dp.agreeing_vendors(row) == {"gemini", "asr:mai"}
    other_words = dict(D065, readings={"audio:38m@w1": "到，到底是", "asr:mai@win": "倒倒就是"})      # other characters
    assert dp.is_hold(other_words) and dp.agreeing_vendors(other_words) == {"gemini"}
    lines = dp.overruled_review_lines([across], dp.holds([across]))
    assert len(lines) == 1 and "asr:mai、gemini" in lines[0] and "不生效" in lines[0]


def test_review_verdicts_that_do_not_change_meaning_and_rows_the_review_did_not_judge_are_released_as_before():
    assert not dp.is_hold(dict(D065, affects_meaning=False))
    assert not dp.is_hold(dict(D065, confidence="高"))
    assert not dp.is_hold({k: v for k, v in D065.items() if k != "review_note"})    # calibrated runs_same rule
    assert not dp.is_hold(dict(D065, review_note="复审改写（原为「倒倒就是」）"))       # a rewrite is not a verdict
    assert dp.is_hold(dict(D065, review_note="复审：定不下且影响意思"))               # the review's own hold
    assert dp.overruled_review_lines([D065], dp.holds([D065])) == []
