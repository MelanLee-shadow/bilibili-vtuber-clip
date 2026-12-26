"""The judges of a title (step6_title.title_judge) after the fact judge (skill 八.3) -- its verdict on the
cover lines apart from the title's -- and the pair judge (skill 「题封成对」), whose two runs that differ are settled by a
third.  The writing judge is gone.  Fakes only: no model, no network."""

from __future__ import annotations

import json

import pytest

from fakes import JUDGE_PASS, PAIR_PASS, FakeCpa, FakeRemote, accept_title, cover_fail, judge_fail, make_ctx, pair_fail, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step6_title, title_acceptance, title_writer
from src.autoslice.manual_lane.input_guard import InputUnreadable
from src.autoslice.manual_lane.runner import StepOutcome


def test_fact_judges_receive_only_this_manuscripts_owner_words(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import title_verdicts

    comment = "频道主认为这里是先被指责，再辩解；不要把甲的话说成乙说的"
    clips = [{"no": 1, "cid": "clip", "main_line": "概括不是频道主原话", "punchline": "概括笑点",
              "owner_comment": comment, "candidates": [{"letter": "A", "title_body": "候选", "grade": 1, "label": "好"}]},
             {"no": 2, "cid": "other", "main_line": "另一片", "punchline": "另一笑点",
              "owner_comment": "另一片的频道主原话", "candidates": [{"letter": "A", "title_body": "另一个", "grade": 1, "label": "好"}]}]
    path = tmp_path / "verdicts.json"
    path.write_text(json.dumps({"schema_version": title_verdicts.SCHEMA, "clips": clips}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_verdicts, "VERDICTS", path)

    for cid, expected, forbidden in [("clip", comment, "另一片的频道主原话"),
                                     ("clip_r2", comment, "另一片的频道主原话"),
                                     ("other", "另一片的频道主原话", comment),
                                     ("unrelated", "", comment)]:
        cpa = FakeCpa([], judge=[judge_fail("说话人写错")])
        ctx = make_ctx(tmp_path / cid, remote=FakeRemote(), cpa=cpa)
        ctx.state.data["clip"]["cid"] = cid
        judged = step6_title.title_judge(ctx, "title-judge-owner", "字幕里的话", "【李豆沙】标题", ["封面"], [])
        assert not isinstance(judged, StepOutcome)
        facts = cpa.prompts
        assert len(facts) == 3                                    # a failed first run asks two more; no pair judge after a FAIL
        assert all(expected in prompt and forbidden not in prompt for prompt in facts)
        assert judged["overall"] == "FAIL" and "说话人写错" in judged["fail_reasons"]

    # judged without the owner's reading when it could not be read; now the step stops before any request
    monkeypatch.setattr(title_verdicts, "load_verdicts", lambda: (_ for _ in ()).throw(OSError("verdict unreadable")))
    cpa = FakeCpa([])
    ctx = make_ctx(tmp_path / "unreadable", remote=FakeRemote(), cpa=cpa)
    with pytest.raises(InputUnreadable, match="verdict unreadable"):
        step6_title.title_judge(ctx, "title-judge-owner", "字幕里的话", "【李豆沙】标题", ["封面"], [])
    assert cpa.prompts == []


@pytest.mark.parametrize("failure", ["-1", "-pair1"])
def test_failed_judge_still_records_every_dispatched_call(tmp_path, monkeypatch, failure):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    observed = []

    def ask(_ctx, call_id, _prompt, **_kwargs):
        observed.append(call_id)
        bad = call_id.endswith(failure)
        return {"call_id": call_id, "rc": 1 if bad else 0, "stderr_tail": "offline failure" if bad else "",
                "response_text": "" if bad else PAIR_PASS if "-pair" in call_id else JUDGE_PASS}

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    from src.autoslice.manual_lane import step_io
    monkeypatch.setattr(step_io, "_ask_cpa", ask)      # the pair judge imports it when asked
    calls = []
    result = step6_title.title_judge(ctx, "example-title-judge", "一句", "【李豆沙】她笑了", ["封面"], calls, pair=True)
    assert isinstance(result, StepOutcome) and result.reason in {"CPA_CALL_FAILED", "PAIR_NOT_JUDGED"}
    assert {c["call_id"] for c in calls} == set(observed)
    assert failure.lstrip("-") in " ".join(observed)


def test_judge_exception_preserves_all_dispatched_call_records(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))

    def ask(_ctx, call_id, _prompt, **_kwargs):
        raise OSError("offline transport failed")

    monkeypatch.setattr(step6_title, "_ask_cpa", ask)
    calls = []
    with pytest.raises(OSError, match="offline transport failed"):
        step6_title.title_judge(ctx, "example-title-judge", "一句", "【李豆沙】她笑了", ["封面"], calls)
    assert [c["call_id"] for c in calls] == ["example-title-judge-1"]
    assert "offline transport failed" in calls[0]["stderr_tail"]


def _answer(body="她半分钟后真的破防了"):
    return json.dumps({"candidates": [{"sells": "事", "landing": 1, "pairing": "封面演、标题给第二样东西", "title_body": body,
                                       "cover_lines": ["破防了", "半分钟就崩"], "on_stage": ["李豆沙"], "involved": [],
                                       "support": "", "why": "fake"}], "order": [0]}, ensure_ascii=False)


class _PerPairRun(FakeCpa):
    """The pair judge's runs answer by their number (`-pair1`, `-pair2`, `-pair3`), not one verdict for the call."""

    def __init__(self, responses, runs, **options):
        super().__init__(responses, **options)
        self.runs = runs

    def _pair_answer(self, call_id):
        return self.runs[call_id.rsplit("-pair", 1)[1]]


def _pick(tmp_path, cpa):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    return ctx, si.pick_title(ctx)


def _receipt(ctx):
    return json.loads((ctx.clip_dir / "title/accepted.json").read_text(encoding="utf-8"))


# ----- the pair judge: two runs, a third when they differ -------------------------------------------------------------
def test_two_pair_runs_that_differ_are_settled_by_a_third(tmp_path):
    cpa = _PerPairRun([_answer()], {"1": pair_fail(), "2": PAIR_PASS, "3": PAIR_PASS})
    ctx, picked = _pick(tmp_path, cpa)
    assert not isinstance(picked, StepOutcome), picked
    assert [c for c in cpa.calls if "-pair" in c] == ["title-judge-r0-pair1", "title-judge-r0-pair2", "title-judge-r0-pair3"]
    receipt = _receipt(ctx)
    assert receipt["pair"]["overall"] == "PASS" and len(receipt["pair"]["runs"]) == 3
    assert "pairing" not in receipt["pair"]


def test_a_third_pair_run_that_fails_keeps_the_pair_out(tmp_path):
    cpa = _PerPairRun([_answer()] * 3, {"1": PAIR_PASS, "2": pair_fail(why="封面先说穿了"), "3": pair_fail(why="封面先说穿了")})
    _ctx, picked = _pick(tmp_path, cpa)
    assert isinstance(picked, StepOutcome) and picked.reason == "TITLE_NOT_ACCEPTED" and "题封成对" in picked.note


def test_two_pair_runs_that_agree_ask_no_third(tmp_path):
    cpa = FakeCpa([_answer()])
    _ctx, picked = _pick(tmp_path, cpa)
    assert not isinstance(picked, StepOutcome) and not any(c.endswith("-pair3") for c in cpa.calls)
    assert not any(c.endswith(("-q1", "-q2", "-q3")) for c in cpa.calls)       # no writing judge is asked


def test_the_pair_judge_reads_the_pair_rules_and_no_pairing(tmp_path):
    from src.autoslice.manual_lane import title_authority

    cpa = FakeCpa([_answer()])
    _ctx, picked = _pick(tmp_path, cpa)
    assert not isinstance(picked, StepOutcome), picked
    prompt = cpa.prompts[cpa.calls.index("title-judge-r0-pair1")]
    method = title_authority.load_title_editorial_method()
    assert method.pair_rules.strip() in prompt and "@@" not in prompt
    assert "破防了" in prompt and "她半分钟后真的破防了" in prompt
    assert "互相解释" not in prompt and "封面演、标题给第二样东西" not in prompt     # neither the reading's nor the writer's pairing


# ----- the cover text is judged apart from the title --------------------------------------------------------------------
def test_a_title_the_fact_judge_refuses_is_still_refused(tmp_path):
    cpa = FakeCpa([_answer()] * 3, judge=[judge_fail("说话人写错")] * 3)
    _ctx, picked = _pick(tmp_path, cpa)
    assert isinstance(picked, StepOutcome) and picked.reason == "TITLE_NOT_ACCEPTED" and "说话人写错" in picked.note
    assert not any(c.startswith("cover-text-fix") for c in cpa.calls)


def test_a_caller_that_cannot_rewrite_the_cover_needs_both_verdicts(tmp_path):
    """The review's rewrite and the re-judging before a package go out with the cover as it is."""
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([], judge=[cover_fail("合读有歧义")]))
    judged = step6_title.title_judge(ctx, "title-judge-x", "1 0:00.00 一句", "【李豆沙】她半分钟后真的破防了", ["甲", "乙"], [])
    assert judged["overall"] == "PASS" and judged["cover"] == {"overall": "FAIL", "fail_reasons": ["合读有歧义"]}
    assert step6_title.judged_whole(judged) == ["封面字：合读有歧义"]
    accept_title(ctx.clip_dir, "【李豆沙】她半分钟后真的破防了")
    receipt = _receipt(ctx)
    receipt["judge"]["cover"] = judged["cover"]
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】她半分钟后真的破防了\n", encoding="utf-8")
    (ctx.clip_dir / "title/accepted.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
    assert "封面字没过事实判官" in title_acceptance.problem(ctx.clip_dir)


def test_a_fact_answer_without_both_verdicts_is_no_verdict():
    """An answer without a PASS/FAIL and valid hit_rule for both title and cover gives no conclusion: `judge_verdict`
    does not turn it into a FAIL (step6_title.title_judge stops on it as on a judge call that gave no answer;
    tests/manual_lane/test_unparsable_answer.py holds that)."""
    from src.autoslice.manual_lane import title_authority

    for bad in ({"overall": "PASS", "fail_reasons": []}, ["x"], None):
        with pytest.raises(title_authority.UnreadableVerdict):
            title_authority.judge_verdict(bad)
    with pytest.raises(title_authority.UnreadableVerdict, match="title_overall"):
        title_authority.judge_verdict({"cover_overall": "PASS"})
    with pytest.raises(title_authority.UnreadableVerdict, match="title_hit_rule"):
        title_authority.judge_verdict({"title_overall": "PASS", "cover_overall": "PASS", "cover_hit_rule": "none"})
    with pytest.raises(title_authority.UnreadableVerdict, match="非法"):
        title_authority.judge_verdict({"title_overall": "FAIL", "title_hit_rule": "tone_exaggerated",
                                       "title_fail_reasons": ["太夸张"], "cover_overall": "PASS",
                                       "cover_hit_rule": "none", "cover_fail_reasons": []})
    with pytest.raises(title_authority.UnreadableVerdict, match="非法"):
        title_authority.judge_verdict({"title_overall": "FAIL", "title_hit_rule": "cover_wrong_speaker",
                                       "title_fail_reasons": ["x"], "cover_overall": "PASS",
                                       "cover_hit_rule": "none", "cover_fail_reasons": []})
    both = title_authority.judge_verdict(json.loads(cover_fail("x")))
    assert both == {"overall": "PASS", "hit_rule": "none", "fail_reasons": [],
                    "cover": {"overall": "FAIL", "hit_rule": "cover_wrong_speaker", "fail_reasons": ["x"]}}


def test_fact_judge_v2_forces_pass_when_hit_rule_is_none():
    """Fact Judge v2 contract: *_hit_rule == 'none' ALWAYS counts as PASS even if the model wrote FAIL."""
    from src.autoslice.manual_lane import title_authority

    contradictory = {
        "title_overall": "FAIL",
        "title_hit_rule": "none",
        "title_fail_reasons": ["语气稍微夸张了一点"],
        "cover_overall": "FAIL",
        "cover_hit_rule": "NONE",
        "cover_fail_reasons": ["两行并置可能引发联想"],
    }
    assert title_authority.judge_verdict(contradictory) == {
        "overall": "PASS",
        "hit_rule": "none",
        "fail_reasons": [],
        "cover": {"overall": "PASS", "hit_rule": "none", "fail_reasons": []},
    }


def test_fact_judge_v2_passes_participants_and_session_premise_without_needs_outside_info(tmp_path):
    """Fact Judge v2 receives participants, aliases, recording date, shared_path and background as known premises."""
    session = {
        "recording_date": "2026-11-24",
        "speaker_mode": "linked_v8",
        "enablement_evidence": None,
        "participants": [["李豆沙", "小李", "熊猫头"], ["礼墨Sumi", "礼墨"], ["安晚awa", "安晚"]],
        "shared_path": [["礼墨Sumi", "安晚awa"]],
        "topic": "女大三人组联动杂谈",
        "own_uploader_mids": [1],
    }
    cpa = FakeCpa([])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa, session=session)
    judged = step6_title.title_judge(ctx, "title-judge-premise", "1 0:00.00 [李豆沙] 句子",
                                     "【李豆沙×礼墨Sumi×安晚awa】标题", ["第一行", "第二行"], [])
    assert not isinstance(judged, StepOutcome) and judged["overall"] == "PASS"
    fact_prompts = [p for c, p in zip(cpa.calls, cpa.prompts, strict=True) if "-pair" not in c]
    assert len(fact_prompts) == 1
    prompt = fact_prompts[0]
    assert "李豆沙、礼墨Sumi、安晚awa" in prompt
    assert "录播日期：2026-11-24" in prompt
    assert "礼墨Sumi（别名：礼墨）" in prompt and "安晚awa（别名：安晚）" in prompt
    assert "礼墨Sumi与安晚awa" in prompt and "女大三人组联动杂谈" in prompt
    assert "NEEDS_OUTSIDE_INFO" not in prompt and "@@" not in prompt


class _PerFactRun(FakeCpa):
    """Scripts each fact-judge run (`-1`, `-2`, `-3`) independently."""

    def __init__(self, fact_runs):
        super().__init__([])
        self.fact_runs = fact_runs

    def _judge_answer(self, call_id):
        if "-pair" in call_id:
            return PAIR_PASS
        return self.fact_runs[call_id.rsplit("-", 1)[1]]


def test_fact_judge_v2_first_pass_pass_stops_after_one_run(tmp_path):
    cpa = _PerFactRun({"1": JUDGE_PASS})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    judged = step6_title.title_judge(ctx, "title-judge-fast", "1 0:00.00 [李豆沙] 句子",
                                     "【李豆沙】她半分钟后真的破防了", ["破防了", "半分钟就崩"], [])
    assert not isinstance(judged, StepOutcome) and judged["overall"] == "PASS"
    assert [c for c in cpa.calls if "-pair" not in c] == ["title-judge-fast-1"]
    assert len(judged["runs"]) == 1


@pytest.mark.parametrize("run2,run3,expected", [
    (JUDGE_PASS, JUDGE_PASS, "PASS"),
    (JUDGE_PASS, judge_fail("捏造了数字", hit_rule="invented_fact"), "FAIL"),
    (judge_fail("张冠李戴", hit_rule="wrong_speaker_or_target"), JUDGE_PASS, "FAIL"),
])
def test_fact_judge_v2_first_pass_title_fail_runs_review_majority(tmp_path, run2, run3, expected):
    cpa = _PerFactRun({"1": judge_fail("把甲说成乙", hit_rule="wrong_speaker_or_target"), "2": run2, "3": run3})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    judged = step6_title.title_judge(ctx, "title-judge-rev", "1 0:00.00 [李豆沙] 句子",
                                     "【李豆沙】她半分钟后真的破防了", ["破防了", "半分钟就崩"], [])
    assert not isinstance(judged, StepOutcome)
    assert [c for c in cpa.calls if "-pair" not in c] == ["title-judge-rev-1", "title-judge-rev-2", "title-judge-rev-3"]
    assert judged["overall"] == expected
    assert (judged["fail_reasons"] == []) == (expected == "PASS")


@pytest.mark.parametrize("run2,run3,expected_cover", [
    (JUDGE_PASS, JUDGE_PASS, "PASS"),
    (cover_fail("封面字署名错"), JUDGE_PASS, "FAIL"),
])
def test_fact_judge_v2_first_pass_cover_fail_runs_review_majority(tmp_path, run2, run3, expected_cover):
    cpa = _PerFactRun({"1": cover_fail("封面字署名错"), "2": run2, "3": run3})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    judged = step6_title.title_judge(ctx, "title-judge-cov", "1 0:00.00 [李豆沙] 句子",
                                     "【李豆沙】她半分钟后真的破防了", ["礼墨：原话"], [])
    assert not isinstance(judged, StepOutcome)
    assert [c for c in cpa.calls if "-pair" not in c] == ["title-judge-cov-1", "title-judge-cov-2", "title-judge-cov-3"]
    assert judged["overall"] == "PASS" and judged["cover"]["overall"] == expected_cover
    assert (judged["cover"]["fail_reasons"] == []) == (expected_cover == "PASS")


# ----- the landings of a round (landing_coverage): the selection's moment is written and judged first ---------------------
# fakes.LANDINGS: landing 1 is the one the selection pointed at (`picked`), landing 2 the readers' own.
def _on(*landings, order=None):
    """A writer answer with a pair on each landing; `order` is the writer's own order (the written order if None)."""
    bodies = ["她半分钟后真的破防了", "这一段她越讲越心虚了", "她嘴硬说顶多买一点", "她反问那你知道我在直播"]
    covers = [["破防了"], ["心虚了"], ["嘴硬"], ["反问"]]
    return json.dumps({"candidates": [{"sells": "事", "landing": n, "pairing": "x", "title_body": bodies[i],
                                       "cover_lines": covers[i], "on_stage": ["李豆沙"], "involved": [], "support": "",
                                       "why": "fake"} for i, n in enumerate(landings)],
                       "order": list(range(len(landings))) if order is None else order}, ensure_ascii=False)


def test_a_candidate_on_the_landing_the_selection_pointed_at_is_judged_before_the_writers_order(tmp_path):
    """11-24 1254550: the moment the selection pointed at was written but ranked below other landings and never judged."""
    cpa = FakeCpa([_on(2, 2, 1)])     # by the writer's order the landing-2 ones come first
    ctx, picked = _pick(tmp_path, cpa)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】她嘴硬说顶多买一点"                    # the only one on landing 1, judged first
    saved = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert saved["coverage"][0]["counts"] == [1, 2] and saved["coverage"][0]["picked"] == [1]
    assert any(line.startswith("落点覆盖（第 1 轮）：1〔选片点出〕×1、2×2") for line in picked[2])


def test_the_writers_order_decides_within_one_landing(tmp_path):
    cpa = FakeCpa([_on(1, 1, order=[1, 0])])
    ctx, picked = _pick(tmp_path, cpa)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】这一段她越讲越心虚了"
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["order"][0][:2] == [1, 0]     # one order per round


def test_landing_coverage_counts_each_landing_and_names_the_stray_ones():
    from fakes import LANDINGS

    cands = [{"landing": 2}, {"landing": 7}, {"landing": True}, {}]
    got = step6_title.landing_coverage(cands, LANDINGS)
    assert got["counts"] == [0, 1] and got["stray"] == [1, 2, 3] and got["picked"] == [1]
    assert title_writer.on_layer_first([0, 1, 2], [{"landing": 2}, {"landing": 1}, {"landing": 1}],
                                       step6_title.landing_coverage([], LANDINGS)) == [1, 2, 0]


# ----- a revision keeping the published title (online_title_breaks) ---------------------------------------------------
# The lines of the 625460 trio clip as the owner labelled them (a guest line carries the guest label only, as
# speaker.srt has it).
TRIO = ("李豆沙", "礼墨Sumi", "安晚awa")
CLIP_625460 = "\n\n".join(f"{i}\n00:00:{i:02d},000 --> 00:00:{i + 1:02d},000\n[{spk}] {text}" for i, (spk, text) in enumerate(
    (("连线", "我勾不到，我这个，快点帮我勾一下。"), ("李豆沙", "你要勾哪？"), ("连线", "哦，勾到了。我要笑。")), 1)) + "\n"


def test_a_revision_does_not_keep_a_published_title_its_subtitles_show_wrong(monkeypatch):
    """Step 6 of a revision re-reads the title online against the revision's subtitles and speakers (625460 kept a
    title quoting two people as one after his labels were imported): a quotation that is not one person's words breaks
    it.  No judge is asked about a kept published title any more (the writing judge was the only one,)."""
    monkeypatch.setattr(step6_title, "title_inputs", lambda ctx, names: ([], "", CLIP_625460))
    monkeypatch.setattr(step6_title, "title_judge", lambda *a, **k: pytest.fail("no judge for a kept published title"))
    from types import SimpleNamespace
    ctx = SimpleNamespace(session={"participants": [[name] for name in TRIO]})
    online = "【李豆沙×安晚awa×礼墨Sumi】队友嫌游戏石头没什么好抢的，却喊帮忙勾，“你要勾哪？哦，勾到了。我要笑。”"
    assert any("引号核对未过" in b for b in step6_title.online_title_breaks(ctx, TRIO, online))
    guessed = "【李豆沙×安晚awa×礼墨Sumi】礼墨喊“快点帮我勾一下”，勾到了又说“我要笑”"
    assert any("TITLE_QUOTE_SPEAKER_UNVERIFIED" in b for b in step6_title.online_title_breaks(ctx, TRIO, guessed))
    kept = "【李豆沙×安晚awa×礼墨Sumi】队友喊：“快点帮我勾一下”，勾到了又说“我要笑”"
    assert step6_title.online_title_breaks(ctx, TRIO, kept) == []


# ----- what the retired writing judge used to ask is the writer's own rule now --------------------------------------
def test_a_switch_from_her_voice_to_the_narration_is_the_writers_rule_and_no_judge_asks_it():
    """「李豆沙续费Oopz后，我那个高贵的会员标志…」 went online -- the narration names her and the same title says
    我.  From 11-24 the writing judge asked it (`person_switch`); that judge is retired and the rule is
    the writer's, in references/writer-prompt.md 「频道主不要的写法」, with her own words naming herself left as she says them."""
    from src.autoslice import title_editorial_method as tem

    method = tem.load_title_editorial_method()
    assert "一句标题里从她的嘴滑到旁白" in method.writer
    assert "她自己的话里怎么自称就照写" in method.writer and "话里照常用「我」" in method.writer
    assert "person_switch" not in method.pair_template and "person_switch" not in method.judge_template


def test_only_the_body_can_supply_a_writer_title():
    old = {"title": "【李豆沙】旧回包"}
    assert title_writer.read_answer({"candidates": [old, {"title": "旧正文"}]}) == []
    assert title_writer.read_answer({"candidates": [dict(old, title_body="新正文")]}) == [{"title_body": "新正文"}]


def test_at_most_three_candidates_of_a_round_are_judged_before_it_is_rewritten(tmp_path):
    rounds = []
    for r in range(3):
        answer = json.loads(_on(1, 1, 1, 1))
        for cand in answer["candidates"]:
            cand["title_body"] = f"第{r}轮的" + cand["title_body"]
        rounds.append(json.dumps(answer, ensure_ascii=False))
    cpa = FakeCpa(rounds, judge=[judge_fail("说话人写错")] * 9)
    _, picked = _pick(tmp_path, cpa)
    assert isinstance(picked, StepOutcome) and picked.reason == "TITLE_NOT_ACCEPTED"
    judged = {c.rsplit("-", 1)[0] for c in cpa.calls if c.startswith("title-judge")}
    assert judged == {f"title-judge-r{r}{suffix}" for r in range(3) for suffix in ("", "c2", "c3")}


def test_a_title_that_leaves_out_someone_the_story_involves_fails_the_self_check():
    srt_text = "1\n00:00:00,000 --> 00:00:01,000\n《APEX》是我的，有什么问题吗\n"
    cand = {"title": "【李豆沙】《APEX》是我的，有什么问题吗", "on_stage": ["李豆沙"],
            "involved": ["小室", "李豆沙", "另一位通话同伴"]}
    checks = step6_title.title_checks(cand, ["李豆沙"], srt_text, formal=["小室"])
    assert checks["failed"] == ["involved_named"] and checks["reasons"] == ["标题里没有这个人的名字，少了会读歪：小室"]
    # 11-24 178410: 「另一位通话同伴」 is no name the clip knows; three rounds died on it.  Only known names are checked
    assert step6_title.title_checks(cand, ["李豆沙"], srt_text)["ok"]
    cand["title"] = "【李豆沙】想暴露小室的游戏库，结果《APEX》是我的，有什么问题吗"
    assert step6_title.title_checks(cand, ["李豆沙"], srt_text, formal=["小室"])["ok"]


def test_no_candidate_on_the_picked_landing_is_recorded_without_forcing_a_rewrite(tmp_path):
    cpa = FakeCpa([_on(2)])
    ctx, picked = _pick(tmp_path, cpa)
    assert not isinstance(picked, StepOutcome), picked
    assert len(cpa.title_prompts) == 1 and any(c.startswith("title-judge-r0") for c in cpa.calls)
    saved = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert saved["coverage"][0]["counts"] == [0, 1] and saved["coverage"][0]["picked"] == [1]


def test_current_receipt_without_writing_advice_is_bound_to_the_accepted_title(tmp_path):
    cpa = FakeCpa([_on(1)])
    ctx, picked = _pick(tmp_path, cpa)
    assert not isinstance(picked, StepOutcome), picked
    assert "advice" not in _receipt(ctx)["judge"]
    assert title_acceptance.load_receipt(ctx.clip_dir).status == "ok"
    assert title_acceptance.problem(ctx.clip_dir, title=picked[0]) == ""
    assert title_acceptance.problem(ctx.clip_dir, title=picked[0] + "改")
    assert not any(c.startswith("title-pick") for c in cpa.calls)
