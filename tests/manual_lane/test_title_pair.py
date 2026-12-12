"""The title and the cover words are one pair (title_pair, title_understanding's pairing): a cover that is the title cut
down is sent back for a rewrite under the title step's rounds and, when the rounds are out, is not sealed; a redo under
a pair contract the receipt was not written under writes the title again.  Fakes only: no model, no network."""

from __future__ import annotations

import json
import shutil

import pytest
from fakes import MERGE, PAIRED, READING, FakeCpa, FakeRemote, make_ctx, srt
from test_title_keep import COVER_1, T1, T1_BODY, T2, T2_BODY, _answer, _receipt, _step6_ctx

from src.autoslice.manual_lane import step6_title, title_acceptance, title_pair, title_understanding
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.runner import StepOutcome

NAMES = ["李豆沙", "雾深Girimi"]
INSIDE = ["她半分钟", "破防了"]                 # both lines are T1_BODY with characters deleted
OTHER_HALF = ["半分钟能怎样", "破防了"]         # one line says what the title does not


# ----- the check ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,cover,subset", [
    (T1, INSIDE, True),                                       # every line is the title cut down
    (T1, OTHER_HALF, False),                                  # one line is not: the cover has its own half
    (T1, ["破防了"], True),                                    # one line, inside
    (T1, ["破防了！", "她，半分钟…"], True),                     # punctuation is not a word
    (T1, ["李豆沙：破防了"], True),                              # the attribution is not a word of the cover
    (T1, ["雾深Girimi：破防了"], True),
    (T1, ["我是谁：破防了"], False),                             # not a participant's name: it is part of the line
    (T1, ["防破了"], False),                                   # the order of the title's characters is kept
    (T1, ["", "。"], False),                                  # nothing left to compare
    ("【李豆沙×雾深Girimi】雾深Girimi让她半分钟后破防了", ["Girimi 破防了", "半分钟"], True),
    ("【李豆沙】她半分钟后真的破防了", ["GIRIMI"], False),
])
def test_the_cover_is_a_subset_when_every_line_is_the_title_with_characters_deleted(title, cover, subset):
    assert title_pair.cover_is_subset(title, cover, NAMES) is subset


def test_two_writings_of_one_proper_name_are_the_same_name(monkeypatch):
    monkeypatch.setattr(title_pair.writing_canon, "canonical_form", lambda text: text.replace("girimi", "Girimi"))
    assert title_pair.cover_is_subset("【李豆沙】雾深Girimi破防了", ["雾深girimi破防"], NAMES)


def test_the_whole_cover_is_judged_not_a_single_line():
    cand = {"title": T1, "checks": {"ok": True, "failed": [], "reasons": [], "score": 14}}
    title_pair.apply(cand, OTHER_HALF, NAMES)                 # line two is inside, line one is not
    assert cand["checks"]["ok"] and not cand["checks"]["failed"]
    title_pair.apply(cand, INSIDE, NAMES)
    assert not cand["checks"]["ok"] and cand["checks"]["failed"] == [title_pair.RULE] and cand["checks"]["score"] == 13


def test_a_title_the_owner_picked_or_an_earlier_acceptance_is_not_failed_for_it():
    for flags in ({"owned": True}, {}):
        cand = {"title": T1, "checks": {"ok": True, "failed": [], "reasons": [], "score": 14}, **({"prior_accepted": True} if not flags else {})}
        title_pair.apply(cand, INSIDE, NAMES, **flags)
        assert cand["checks"]["ok"]


# ----- the reading records how the clip pairs --------------------------------------------------------------------
@pytest.mark.parametrize("change", [
    {"pairing": "随便"}, {"pairing": ""}, {"topic_cues": []}, {"answer_cues": ["3"]}, {"topic_cues": [True]},
    {"answer_cues": "5"}])
def test_a_reading_without_a_known_pairing_or_the_lines_of_its_halves_is_not_usable(change):
    assert not title_understanding.reading_problem(dict(json.loads(READING), **change)) == ""


@pytest.mark.parametrize("missing", ["pairing", "topic_cues", "answer_cues"])
def test_a_reading_missing_a_pairing_field_is_not_usable(missing):
    reading = json.loads(READING)
    del reading[missing]
    assert title_understanding.reading_problem(reading)


def test_the_pairing_and_its_two_halves_are_recorded_for_the_title_step(tmp_path):
    reading = json.dumps(dict(json.loads(READING), pairing="各自成立", topic_cues=[2, 3], answer_cues=[5]), ensure_ascii=False)
    merge = json.dumps(dict(json.loads(MERGE), pairing="各自成立", topic_cues=[2, 3], answer_cues=[5]), ensure_ascii=False)
    cpa = FakeCpa([_answer(T1_BODY, COVER_1)], readings=reading, merges=[merge])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    merged = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["understanding"]["merged"]
    assert (merged["pairing"], merged["topic_cues"], merged["answer_cues"]) == ("各自成立", [2, 3], [5])
    assert "题封配合：各自成立（话题或情境：第 2、3 句；回答或笑点：第 5 句）" in " ".join(picked[2])
    assert PAIRED["pairing"] in title_understanding.PAIRINGS


# ----- a cover that is the title cut down goes back for a rewrite -------------------------------------------------
def test_a_round_whose_cover_is_inside_its_title_is_written_again_and_the_next_round_is_sealed(tmp_path):
    ctx, cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, INSIDE), _answer(T1_BODY, OTHER_HALF)])
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T1 and picked[1] == OTHER_HALF
    assert cpa.calls.count("title") == 1 and "title-regen-1" in cpa.calls                  # round 0 wrote it again
    regen = cpa.prompts[cpa.calls.index("title-regen-1")]
    assert title_pair.REASON in regen                                                       # and was told why
    record = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert title_pair.RULE in record["candidates"][0]["checks"]["failed"]


def test_a_pair_still_inside_the_title_after_three_rounds_is_not_sealed(tmp_path):
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, INSIDE)] * 6)
    picked = step6_title._pick_title(ctx)
    assert isinstance(picked, StepOutcome) and not picked.ok and picked.reason == title_acceptance.NOT_ACCEPTED
    assert [e.get("call_id") for e in picked.cpa if e.get("call_id") in ("title", "title-regen-1", "title-regen-2")] == [
        "title", "title-regen-1", "title-regen-2"]
    assert title_pair.REASON in picked.note
    assert not (ctx.clip_dir / "title/title.txt").exists() and not (ctx.clip_dir / title_acceptance.RECEIPT).exists()


def test_a_cover_mended_into_the_title_at_the_end_is_not_sealed(tmp_path, monkeypatch):
    ctx, _cpa, _ = _step6_ctx(tmp_path, [])
    monkeypatch.setattr(step6_title, "_settled_cover_text", lambda *a, **k: (list(INSIDE), {}))
    chosen = {"title": T1, "round": 0}
    out = step6_title._title_goes_out(ctx, ["李豆沙"], T1, list(OTHER_HALF), chosen, {}, ctx.clip_dir / "c.json", [], [],
                                      forced=False, online_judge=None, kept=False, objections=())
    assert isinstance(out, StepOutcome) and out.reason == title_pair.STOP
    assert not (ctx.clip_dir / "title/title.txt").exists() and not (ctx.clip_dir / title_acceptance.RECEIPT).exists()


# ----- a redo under a pair contract the receipt was not written under writes the title again ---------------------
def _sealed_receipt(tmp_path, *, pair_rules):
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, OTHER_HALF)])
    first = step6_title._pick_title(ctx)
    assert not isinstance(first, StepOutcome), first
    path = ctx.clip_dir / title_acceptance.RECEIPT
    receipt = json.loads(path.read_text(encoding="utf-8"))
    assert receipt["pair_rules"] == title_acceptance.PAIR_RULES                      # the receipt records the contract
    if pair_rules is None:
        del receipt["pair_rules"]
    else:
        receipt["pair_rules"] = pair_rules
    path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
    return ctx


@pytest.mark.parametrize("pair_rules", [None, title_acceptance.PAIR_RULES - 1])
def test_a_title_written_under_another_pair_contract_is_not_carried_into_a_redo(tmp_path, pair_rules):
    ctx = _sealed_receipt(tmp_path, pair_rules=pair_rules)
    shutil.rmtree(tmp_path / "cache")                       # the writer answers again: its first answer is not replayed
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T2_BODY, ["越讲越心虚", "她怂了吧"])]),
                            danmaku=ctx.adapters.danmaku)
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T2 and "不是按现行题封成对规则写的，连标题一起重写" in " ".join(picked[2])
    assert not any(c.get("prior_accepted") for c in json.loads(
        (ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["candidates"])
    assert _receipt(ctx)["pair_rules"] == title_acceptance.PAIR_RULES


def test_a_title_written_under_the_current_pair_contract_is_still_carried(tmp_path):
    ctx = _sealed_receipt(tmp_path, pair_rules=title_acceptance.PAIR_RULES)
    shutil.rmtree(tmp_path / "cache")                       # the writer answers again: its first answer is not replayed
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T2_BODY, ["越讲越心虚", "她怂了吧"])]),
                            danmaku=ctx.adapters.danmaku)
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T1
