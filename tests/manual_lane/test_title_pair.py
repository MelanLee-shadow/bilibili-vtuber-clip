"""The title and the cover words are one pair (title_pair, title_understanding's pairing): a cover that repeats the title
word for word or hits an editor-narrator cliché / fake-bait mold is sent back for a rewrite under the title step's rounds and,
when the rounds are out, is not sealed; a redo under a pair contract the receipt was not written under writes the title again.
Fakes only: no model, no network."""

from __future__ import annotations

import json
import shutil

import pytest
from fakes import PAIRED, READING, FakeCpa, FakeRemote, make_ctx, srt
from test_title_keep import COVER_1, T1, T1_BODY, T2, T2_BODY, _answer, _receipt, _step6_ctx

from src.autoslice.manual_lane import step6_title, title_acceptance, title_pair, title_understanding
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.runner import StepOutcome

NAMES = ["李豆沙", "雾深Girimi"]
IDENTICAL = ["她半分钟后", "真的破防了"]         # the two lines are T1_BODY word for word
INSIDE = ["她半分钟", "破防了"]                 # both lines are T1_BODY with characters deleted: overlap, not a repeat (owner)
OTHER_HALF = ["半分钟能怎样", "破防了"]         # one line says what the title does not


# ----- the check ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("title,cover,repeats", [
    (T1, IDENTICAL, True),                                    # the lines read as the title body, word for word
    (T1, ["她半分钟后真的破防了"], True),                         # one line, the whole body
    (T1, INSIDE, False),                                      # the title with characters deleted: overlap is allowed
    (T1, ["破防了"], False),                                   # one line, inside the title: allowed
    (T1, ["她半分钟后真的崩溃了"], False),                        # a near copy with a word swapped: allowed
    (T1, ["真的破防了", "她半分钟后"], False),                    # the two beats the other way round: allowed
    (T1, OTHER_HALF, False),                                  # one line is not the title's: the cover has its own half
    (T1, ["她，半分钟后…", "真的破防了！"], True),                 # punctuation is not a word
    (T1, ["李豆沙：她半分钟后真的破防了"], True),                  # the attribution is not a word of the cover
    (T1, ["雾深Girimi：她半分钟后真的破防了"], True),
    (T1, ["我是谁：她半分钟后真的破防了"], False),                 # not a participant's name: it is part of the line
    (T1, ["防破了"], False),
    (T1, ["", "。"], False),                                  # nothing left to compare
    ("【李豆沙×雾深Girimi】雾深Girimi让她半分钟后破防了", ["雾深GIRIMI让她", "半分钟后破防了"], True),
    ("【李豆沙】她半分钟后真的破防了", ["GIRIMI"], False),
])
def test_the_cover_repeats_the_title_only_when_it_is_the_title_body_word_for_word(title, cover, repeats):
    assert title_pair.cover_repeats_title(title, cover, NAMES) is repeats


def test_two_writings_of_one_proper_name_are_the_same_name(monkeypatch):
    monkeypatch.setattr(title_pair.writing_canon, "canonical_form", lambda text: text.replace("girimi", "Girimi"))
    assert title_pair.cover_repeats_title("【李豆沙】雾深Girimi破防了", ["雾深girimi破防了"], NAMES)


def test_the_whole_cover_is_judged_not_a_single_line():
    cand = {"title": T1, "checks": {"ok": True, "failed": [], "reasons": [], "score": 14}}
    title_pair.apply(cand, OTHER_HALF, NAMES)                 # line two is inside, line one is not
    assert cand["checks"]["ok"] and not cand["checks"]["failed"]
    title_pair.apply(cand, INSIDE, NAMES)                     # every line inside the title still overlaps only
    assert cand["checks"]["ok"] and not cand["checks"]["failed"]
    title_pair.apply(cand, IDENTICAL, NAMES)
    assert not cand["checks"]["ok"] and cand["checks"]["failed"] == [title_pair.RULE] and cand["checks"]["score"] == 13


@pytest.mark.parametrize("bad_title,bad_cover", [
    ("【李豆沙】小李才说了三句爱，第四句就开始管鹰角要工商了？", ["鹰角我永远爱你", "请给我钱"]),
    ("【李豆沙】小李到底给安晚回馈了个啥，怎么还让弹幕说成渣男了？", ["我都是年度挚爱了", "回礼不可以吗"]),
    ("【李豆沙】我都是安晚的年度挚爱了，不就是给她上了个舰吗！", ["我都是awawa年度挚爱了", "那我这个回馈一下不可以吗？"]),
    ("【李豆沙】上完这堂化学课，小李最想学走的居然是怎么约人看星星？", ["多看一会星星吧", "就这句！"]),
    ("【李豆沙】弹幕想看豆沙搭话碰壁，怎么「我是女的」还成了好消息？", ["对不起李姐我是女的", "女的不是更好吗"]),
    ("【李豆沙】熊猫头非要把这张穿搭图存下来，怎么一问拿来干嘛就不让问了？", ["存图干嘛？", "你少管"]),
    ("【李豆沙】小李这身私服得有多像钓鱼老头啊，女大夜谈都给穿成男大夜谈了", ["表面双马尾偶像", "背地老头钓鱼服"]),
])
def test_editor_narrator_molds_and_fake_bait_fail_generated_candidates_but_spare_owner_titles(bad_title, bad_cover):
    assert title_pair.editor_mold_problem(bad_title, bad_cover) != ""
    cand = {"title": bad_title, "cover_lines": bad_cover, "checks": {"ok": True, "failed": [], "reasons": [], "score": 14}}
    title_pair.apply(cand, bad_cover, NAMES)
    assert not cand["checks"]["ok"] and title_pair.EDITOR_MOLD_RULE in cand["checks"]["failed"]
    owned_cand = {"title": bad_title, "cover_lines": bad_cover, "checks": {"ok": True, "failed": [], "reasons": [], "score": 14}}
    title_pair.apply(owned_cand, bad_cover, NAMES, owned=True)
    assert owned_cand["checks"]["ok"]


@pytest.mark.parametrize("live_title,live_cover", [
    ("【李豆沙】我妈说元旦要去深圳度假，我说妈你也要去电子厂打工吗？", ["深圳是个度假的地方吗？", "深圳不是个上班的地方吗！"]),
    ("【李豆沙】拿白色奶龙做舰礼真有人上舰吗？那我想做个纸巾盒，从我嘴里抽纸！", ["谁给白色奶龙精修的？！", "拿来做舰礼会有人上舰？"]),
    ("【李豆沙】小安娜老师，虚空上提是何意味啊？给我打钱比看我本人还有意思吗？", ["不看直播先上提督？", "打钱比看我还有意思吗！"]),
    ("【李豆沙】我这身哪里像社畜了，社畜哪有时间去钓鱼爬山……对不起对不起对不起对不起", ["社畜哪有时间去钓鱼爬山！", "（小声）对不起×4"]),
    ("【李豆沙】小李也是什么小众宝藏v吗？小李的目标是600个人的年度挚爱！才不像渣男！", ["得知成为awawa年度挚爱", "当场反手给她上了舰长！"]),
    ("【李豆沙】一块立牌放仨新娘，这叫仨人结婚照吗？", ["三个人都穿着婚纱", "美胡在旁边就是纯花童！"]),
    ("【李豆沙】“对不起，其实我也是男的”这个梗还要玩多久？什么？才5个月吗？", ["对不起李姐其实我是直的", "啊，我也是，好巧！"]),
    ("【李豆沙】我把年度最爱的那个回馈视频记错日子忘交了，现在给你现演一份！", ["你在找我吗？", "原来你的年度挚爱是小李！"]),
])
def test_first_person_live_questions_and_owner_style_titles_pass_mold_check(live_title, live_cover):
    assert title_pair.editor_mold_problem(live_title, live_cover) == ""


def test_a_title_the_owner_picked_or_an_earlier_acceptance_is_not_failed_for_it():
    for flags in ({"owned": True}, {}):
        cand = {"title": T1, "checks": {"ok": True, "failed": [], "reasons": [], "score": 14}, **({"prior_accepted": True} if not flags else {})}
        title_pair.apply(cand, IDENTICAL, NAMES, **flags)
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
    cpa = FakeCpa([_answer(T1_BODY, COVER_1)], readings=reading)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    merged = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["understanding"]["merged"]
    assert (merged["pairing"], merged["topic_cues"], merged["answer_cues"]) == ("各自成立", [2, 3], [5])
    assert "题封配合：各自成立（情境/实例：第 2、3 句；反差/笑点：第 5 句）" in " ".join(picked[2])
    assert PAIRED["pairing"] in title_understanding.PAIRINGS


# ----- a cover that repeats the title word for word goes back for a rewrite --------------------------------------------
def test_a_round_whose_cover_repeats_its_title_is_written_again_and_the_next_round_is_sealed(tmp_path):
    ctx, cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, IDENTICAL), _answer(T1_BODY, OTHER_HALF)])
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T1 and picked[1] == OTHER_HALF
    assert cpa.calls.count("title") == 1 and "title-regen-1" in cpa.calls                  # round 0 wrote it again
    regen = cpa.prompts[cpa.calls.index("title-regen-1")]
    assert title_pair.REASON in regen                                                       # and was told why
    record = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert title_pair.RULE in record["candidates"][0]["checks"]["failed"]


def test_a_cover_that_overlaps_its_title_without_repeating_it_is_sealed_at_the_first_round(tmp_path):
    ctx, cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, INSIDE)])
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T1 and picked[1] == INSIDE
    assert "title-regen-1" not in cpa.calls


def test_a_pair_still_repeating_the_title_after_three_rounds_is_not_sealed(tmp_path):
    ctx, _cpa, _ = _step6_ctx(tmp_path, [_answer(T1_BODY, IDENTICAL)] * 6)
    picked = step6_title._pick_title(ctx)
    assert isinstance(picked, StepOutcome) and not picked.ok and picked.reason == title_acceptance.NOT_ACCEPTED
    assert [e.get("call_id") for e in picked.cpa if e.get("call_id") in ("title", "title-regen-1", "title-regen-2")] == [
        "title", "title-regen-1", "title-regen-2"]
    assert title_pair.REASON in picked.note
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


def test_cover_fact_fail_does_not_prematurely_accept_or_ban_good_title_and_blocks_stage_lines_fit_diagonal(tmp_path):
    from fakes import JUDGE_PASS, cover_fail
    from src.autoslice.manual_lane import cover_layout_feedback, cover_rewind

    assert title_pair.forbid_prior_title(True, "user-fresh-1") is True
    assert title_pair.forbid_prior_title(True, "review-sent-back-1") is True
    assert title_pair.forbid_prior_title(True, "pair-sent-back-1") is False
    assert title_pair.forbid_prior_title(False, "") is False

    ap_diag = {"lines": 2, "max_punch_chars": 7}
    staged = title_pair.stage_lines_for_blocks(["大家！我们唱歌吧！", "有什么好看的", "百合同人作品吗？"], ap_diag)
    assert len(staged) == 2 and len(staged[-1]) <= 7
    assert cover_layout_feedback._capacity_tool().frame_cause("LAYOUT_INAPPLICABLE: bottom: HOST_PRESENCE_UNVERIFIED") == "HOST_PRESENCE_UNVERIFIED"

    # Candidate 0 in round 0 has a good title T1_BODY, but its cover asserts a hypothetical as fact -> cover_fail.
    # Round 0 must NOT accept candidate 0; round 1 keeps T1_BODY with a clean cover and succeeds without banning T1_BODY.
    ctx, _cpa_unused, _ = _step6_ctx(tmp_path, [])
    cpa = FakeCpa(
        [_answer(T1_BODY, ["假设写成既成事实", "对不起"]), _answer(T1_BODY, OTHER_HALF)],
        judge=[cover_fail("把假设写成既成事实", hit_rule="modality_shifted"), JUDGE_PASS],
    )
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=cpa, danmaku=ctx.adapters.danmaku)
    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == T1 and picked[1] == OTHER_HALF
    assert "title-regen-1" in cpa.calls
    regen_prompt = cpa.prompts[cpa.calls.index("title-regen-1")]
    assert "把假设写成既成事实" in regen_prompt and "可保留该标题正文" in regen_prompt

    # Even if a later cover rewind (`pair-sent-back-*`) triggers, the good title T1 is NOT vetoed by fresh_title_requested.
    cover_rewind.request(ctx, "封面字放不下", by="title_cover", words=["封面字放不下：改短封面"])
    ctx.state.data["cover_retry"].pop("pending_by", None)
    shutil.rmtree(tmp_path / "cache")
    ctx.adapters = Adapters(remote=ctx.adapters.remote, cpa=FakeCpa([_answer(T1_BODY, OTHER_HALF)]),
                            danmaku=ctx.adapters.danmaku)
    picked_after_rewind = step6_title._pick_title(ctx)
    assert not isinstance(picked_after_rewind, StepOutcome), picked_after_rewind
    assert picked_after_rewind[0] == T1
