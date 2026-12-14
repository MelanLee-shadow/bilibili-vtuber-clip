"""Runs that disagree with no reading to trust go to audio (行政 h1212-split-vote-fix; split_vote.py).

Synthetic sentences only.  A place is open when no reading is written by more than half of the runs, or a reading has the
majority but a run that wrote another reading there stated high confidence; it must then carry the ordinary pending-audio
mark (`vote_conflicts` -> `vote_pending`), `is_hold` must hold it, and the review must not change it without audio.  A 2:1
place whose minority run was unsure, and a difference of small words only, stay as they were."""
from __future__ import annotations

import pytest

from src.autoslice.manual_lane import doubt_policy as dp, playbook_vote as pv, spelling_doubts as sd

HEAD = "后来大家一起准备"
TAIL = "然后继续往前走"


def _row(cue: int, text: str, conf: str = "高") -> dict:
    return {"id": f"d{cue:03d}", "final_text": text, "drop": False, "state": "ADOPT", "confidence": conf,
            "affects_meaning": True, "reason": "依据"}


def _run(middle: str, conf: str = "高") -> list[dict]:
    return [_row(1, HEAD), _row(2, f"他说{middle}", conf), _row(3, TAIL)]


def _doubt(merged: list[dict], index: int) -> dict:
    """The doubt row of one sentence as step 3 builds it: CPA's decision, then the vote's conflicts."""
    row = merged[index]
    decided = dp.decide(row, row["final_text"], maintained=False)
    return pv.mark_doubt({**decided, "id": row["id"], "current": row["final_text"], "candidates": [], "reasons": []}, row)


def _vote(*middles: str, conf: tuple[str, ...] = ("高", "高", "高")) -> tuple[list[dict], dict]:
    return pv.merge([_run(m, c) for m, c in zip(middles, conf, strict=True)])


@pytest.mark.parametrize("middles", [
    ("买苹果", "买香蕉", "买橘子"),                     # no majority: three different substitutions
    ("买苹果核", "买核", "买香蕉核"),                   # no majority: fewer characters beside two substitutions
    ("买apple", "买苹果", "买香蕉"),                    # no majority: a Latin word beside two Han words
    ("去学校", "来学校", "到学校"),                     # no majority in a plain common word
])
def test_no_majority_place_is_pending_audio_and_held(middles):
    merged, record = _vote(*middles)
    assert merged[1]["vote_conflicts"], "the open place must be a vote conflict on the sentence"
    assert record["open_places"] and record["open_places"][0]["ids"] == ["d002"]
    doubt = _doubt(merged, 1)
    assert doubt["vote_pending"] is True and sd.vote_needs_audio(doubt)
    assert dp.is_hold(doubt) is True and dp.audio_holds([doubt]) == [doubt]
    assert merged[1]["final_text"] == _run(middles[record["lead"]])[1]["final_text"]     # the words are never changed here


@pytest.mark.parametrize("majority,minority", [
    ("买苹果", "买香蕉"),                               # a substitution
    ("买苹果", "买"),                                   # the minority wrote fewer characters
    ("买苹果", "买apple"),                              # the minority wrote a Latin word
    ("去学校", "来学校"),                               # a common word
])
def test_majority_overruled_by_a_sure_run_is_pending_audio_and_held_when_the_rule_is_on(majority, minority, monkeypatch):
    from src.autoslice.manual_lane import split_vote

    real = split_vote.rules
    monkeypatch.setattr(split_vote, "rules", lambda section: {**real(section), "overruled": True})
    merged, record = _vote(majority, majority, minority, conf=("高", "高", "高"))
    assert record["open_places"], "a run that was sure and is overruled opens the place"
    doubt = _doubt(merged, 1)
    assert dp.is_hold(doubt) is True and doubt["vote_pending"] is True


@pytest.mark.parametrize("majority,minority", [("买苹果", "买香蕉"), ("买苹果", "买"), ("买苹果", "买apple")])
def test_by_default_a_sure_run_that_is_overruled_does_not_open_the_place(majority, minority):
    """`split_vote.overruled` is off (it did not pay on the 57 measured runs): only a place with no majority opens."""
    merged, record = _vote(majority, majority, minority)
    assert not record.get("open_places") and not merged[1].get("vote_conflicts")
    assert dp.is_hold(_doubt(merged, 1)) is False


@pytest.mark.parametrize("majority,minority", [("买苹果", "买香蕉"), ("买苹果", "买"), ("买苹果", "买apple")])
def test_majority_with_an_unsure_minority_is_not_held(majority, minority):
    merged, record = _vote(majority, majority, minority, conf=("高", "高", "低"))
    assert not record.get("open_places") and not merged[1].get("vote_conflicts")
    doubt = _doubt(merged, 1)
    assert merged[1]["runs_same"] == 2 and dp.is_hold(doubt) is False and not doubt.get("vote_pending")


def test_difference_of_small_words_only_is_not_held():
    merged, record = _vote("买了苹果啊", "买苹果", "买的苹果呢")
    assert not record.get("open_places") and not merged[1].get("vote_conflicts")
    assert dp.is_hold(_doubt(merged, 1)) is False


def test_readings_that_sound_the_same_are_a_spelling_doubt_not_an_audio_question():
    merged, record = _vote("看见他", "看见她", "看见它")           # audio cannot tell them apart (HOLD_RULE)
    assert not record.get("open_places") and dp.is_hold(_doubt(merged, 1)) is False


def test_two_runs_stay_as_they_were():
    """Out of scope on purpose: only three runs or more were measured (RESULT of h1212-split-vote-fix)."""
    merged, record = pv.merge([_run("买苹果"), _run("买香蕉")])
    assert not record.get("open_places") and not merged[1].get("vote_conflicts")


def test_every_flagged_place_carries_the_pending_mark_and_is_held():
    """The lock: a place the generator flags is held by the ordinary path, and a conflict that is not is never made."""
    from src.autoslice.manual_lane import split_vote

    for middles in [("买苹果", "买香蕉", "买橘子"), ("买苹果", "买苹果", "买香蕉")]:
        merged, record = _vote(*middles)
        for place in record["open_places"]:
            for did in place["ids"]:
                row = next(r for r in merged if r["id"] == did)
                assert row["vote_conflicts"] and all(split_vote.needs_audio(c) for c in row["vote_conflicts"])
                assert dp.is_hold(_doubt(merged, merged.index(row))) is True


def test_review_cannot_change_a_flagged_place_without_audio():
    merged, _record = _vote("买苹果", "买香蕉", "买橘子")
    doubt = {**_doubt(merged, 1), "id": "d002"}
    edited = {2: {"text": "他说买香蕉"}}
    skipped: list[str] = []
    pv.protect_review_edits(edited, ([doubt], {"d002": [2]}), set(), skipped)
    assert edited == {} and "awaits audio" in skipped[0]
    edited = {2: {"text": "他说买香蕉"}}
    pv.protect_review_edits(edited, ([doubt], {"d002": [2]}), {"d002"}, [])
    assert edited == {2: {"text": "他说买香蕉"}}


def test_split_vote_conflict_is_not_settled_from_text(tmp_path):
    """Only audio settles it: the noun settlement (a model reading the sentence in context) does not take it up."""
    import json

    from src.autoslice.manual_lane import noun_settle

    merged, _record = _vote("买苹果", "买香蕉", "买橘子")
    doubt = _doubt(merged, 1)
    assert all(c["split_vote"] for c in doubt["vote_conflicts"])
    (tmp_path / "subs").mkdir()
    (tmp_path / "subs/doubts.json").write_text(json.dumps([doubt], ensure_ascii=False), encoding="utf-8")
    nouns, rejected = noun_settle.collect(tmp_path, [doubt["final_text"]])
    assert nouns == [] and rejected == []


def test_a_same_sounding_conflict_already_on_the_sentence_does_not_swallow_the_open_place():
    """An earlier conflict audio cannot decide (the same pronunciation) must not hide a place audio can."""
    from src.autoslice.manual_lane import split_vote

    samples = [_run(m) for m in ("买苹果", "买香蕉", "买橘子")]
    rows = [dict(r) for r in samples[0]]
    rows[1]["vote_conflicts"] = [{"candidates": ["买苹果", "买平果"], "phonetic": "same"}]
    assert not split_vote.needs_audio(rows[1]["vote_conflicts"][0])
    flagged = split_vote.mark(rows, samples, 0)
    assert flagged and len(rows[1]["vote_conflicts"]) == 2 and rows[1]["vote_conflicts"][1]["split_vote"]
    assert dp.is_hold(_doubt(rows, 1)) is True
