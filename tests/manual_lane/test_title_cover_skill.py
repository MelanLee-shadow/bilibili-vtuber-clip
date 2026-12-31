"""Step 6 per the lidousha-title-cover skill: the title names the participants on stage, the deterministic checks veto
only what a machine can decide (the writing method belongs to the writer), the cover frame is chosen away from
unrelated pages, and the danmaku strip is blurred."""

from __future__ import annotations

import json

from fakes import FakeCpa, FakeRemote, fake_cover, make_ctx, srt

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult

RD = "/r/clip"
NAMES = ["李豆沙", "雾深Girimi"]


def _cand(title, on_stage, *, person="她越长大越讨厌看那种有规矩的", holds=False):
    return {"title": title, "on_stage": on_stage, "punchline_person": person,
            "swap_check": {"holds_with_other_host": holds, "reason": "换人就不成立" if not holds else "换人也成立"}}


def test_a_title_that_leaves_out_a_participant_on_stage_is_rejected():
    chk = si.title_checks(_cand("【李豆沙】她和弹幕吵起来了", ["李豆沙", "雾深Girimi"]), NAMES, srt(3))
    assert not chk["ok"] and any("未点名出场者：雾深Girimi" in r for r in chk["reasons"])
    assert any("前缀未写出场者" in r for r in chk["reasons"])


def test_a_named_guest_must_also_be_in_the_prefix():
    ok = si.title_checks(_cand("【李豆沙×雾深Girimi】她和雾深Girimi抢着看切片", ["李豆沙", "雾深Girimi"]), NAMES, srt(3))
    assert ok["ok"], ok["reasons"]
    no_prefix = si.title_checks(_cand("【李豆沙】她和雾深Girimi抢着看切片", ["李豆沙", "雾深Girimi"]), NAMES, srt(3))
    assert any("前缀未写出场者" in r for r in no_prefix["reasons"])


def test_how_a_title_is_written_is_the_judges_and_no_check_vetoes_it():
    """11-23/24: of 440 candidates 113 fell on the writer's own swap test and 37 on a first person.  What the writer
    says of its candidate, her name beside 我, and a guest's 我 are for the writer to weigh."""
    assert si.title_checks(_cand("【李豆沙】她半分钟后真的破防了", ["李豆沙"], holds=True, person=""), NAMES, srt(3))["ok"]
    hers = "【李豆沙×雾深Girimi】不可以在跟李豆沙说话的时候走神，我会生气的"          # her own words: her name and 我
    assert si.title_checks(_cand(hers, ["李豆沙", "雾深Girimi"]), NAMES, srt(3))["ok"]
    assert set(si.TITLE_RULES) == {"banned", "prefix", "on_stage_known", "named", "involved_named", "prefix_names",
                                   "quotes", "canonical_names", "publish_gate", "published_duplicate", "batch_opener",
                                   "label_as_name", "name_quote_frame", "owner_refused_moment"}   # the last: the owner's


def test_two_clips_of_a_batch_may_open_with_a_name_but_not_with_the_same_scene_words():
    """11-24 1621740: both candidates on 「我有多难过吗」 opened 「礼墨Sumi，……」 like another clip's title and were
    thrown out before any ranking; 11-23: eight of ten titles opened 「游戏里」."""
    batch = ["【李豆沙×雾深Girimi】雾深Girimi为什么是李豆沙的宠物", "【李豆沙×雾深Girimi】游戏里抢到一块石头"]
    named = _cand("【李豆沙×雾深Girimi】雾深Girimi，你知道我有多难过吗", ["李豆沙", "雾深Girimi"])
    short = _cand("【李豆沙×雾深Girimi】雾深，你知道我有多难过吗", ["李豆沙", "雾深Girimi"])
    assert si.title_checks(named, NAMES, srt(3), batch=batch)["ok"] and si.title_checks(short, NAMES, srt(3), batch=batch)["ok"]
    scene = si.title_checks(_cand("【李豆沙×雾深Girimi】游戏里她半分钟后真的破防了", ["李豆沙", "雾深Girimi"]), NAMES, srt(3),
                            batch=batch)
    assert scene["failed"] == ["batch_opener"]


def test_a_quotation_may_be_cut_down_from_one_speakers_lines_but_not_added_to_or_mixed():
    """the channel's request; a quoted line is still what that person said."""
    from src.autoslice.title_quote_check import check_title_quotes, find_condensed

    text = "\n\n".join(f"{n}\n00:00:0{n},000 --> 00:00:0{n},900\n[{who}] {line}" for n, (who, line) in enumerate([
        ("李豆沙", "呃，都可以"), ("李豆沙", "哦，不对"), ("连线", "啊？"), ("李豆沙", "你不能每天都来"),
        ("李豆沙", "我也要跟礼墨单独播")], 1)) + "\n"
    cut = check_title_quotes("【李豆沙】她说“不对，你不能每天来，我也要跟礼墨单独播”", text)
    assert cut["status"] == "PASS" and cut["matches"][0]["match"] == "CONDENSED" and cut["matches"][0]["cues"] == ["2", "4", "5"]
    assert cut["matches"][0]["speaker"] == "李豆沙"
    assert check_title_quotes("【李豆沙】“你不能每天都来”", text)["matches"][0]["match"] == "VERBATIM"      # verbatim stays verbatim
    for changed in ("你不能每天都来，我也想跟礼墨单独播", "啊？你不能每天都来", "你绝对不能每天都来"):     # a word swapped, two speakers, a word added
        assert check_title_quotes(f"【李豆沙】“{changed}”", text)["reason_codes"] == ["TITLE_QUOTE_NOT_IN_FINAL_SUBTITLES"], changed
    assert find_condensed("都可以，我也要跟礼墨单独播", text + "\n".join([]), speaker="连线") is None        # not that speaker's words


def test_a_cut_may_not_leave_out_a_negation_the_kept_words_depend_on():
    """Review 「我不是说你是猪啊」 passed as 李豆沙“我是猪” -- a cut that says the opposite."""
    from src.autoslice.title_quote_check import check_title_quotes

    text = "\n\n".join(f"{n}\n00:00:0{n},000 --> 00:00:0{n},900\n[{who}] {line}" for n, (who, line) in enumerate([
        ("李豆沙", "我不是说你是猪啊"), ("李豆沙", "我没有把自己变绿"), ("李豆沙", "不是，这关这么难吗"),
        ("李豆沙", "非常好吃，不过有点贵")], 1)) + "\n"
    for flipped in ("我是猪", "说你是猪", "把自己变绿"):            # condensed, and a verbatim cut after the negation
        assert check_title_quotes(f"【李豆沙】李豆沙“{flipped}”", text)["status"] == "FAIL", flipped
    for kept in ("我不是说你是猪", "我没有变绿", "这关这么难吗", "好吃有点贵"):   # a clause left out whole; 非常 negates nothing
        assert check_title_quotes(f"【李豆沙】李豆沙“{kept}”", text)["status"] == "PASS", kept


def test_the_name_before_a_quotation_is_the_speaker_of_its_line():
    """Short names (礼墨 for 礼墨Sumi, skill section 4) were not checked at all: 礼墨“我是猪” passed on anyone's words.
    One name over a line nobody could tell whose (连线) is a guess; two names or 队友 are what section 4 asks for then."""
    from src.autoslice.title_quote_check import check_title_quotes

    text = "\n\n".join(f"{n}\n00:00:0{n},000 --> 00:00:0{n},900\n[{who}] {line}" for n, (who, line) in enumerate([
        ("安晚awa", "这个不是竞争模式吗"), ("连线", "李豆沙变成绿豆沙了"), ("李豆沙", "我是团队")], 1)) + "\n"
    trio, unknown = ("李豆沙", "礼墨Sumi", "安晚awa"), ("连线", "未具名嘉宾")

    def status(body):
        return check_title_quotes("【李豆沙×礼墨Sumi×安晚awa】" + body, text, unidentified=unknown, people=trio)["status"]

    assert status("安晚“这个不是竞争模式吗”") == status("安晚awa“这个不是竞争模式吗”") == "PASS"
    assert status("礼墨“这个不是竞争模式吗”") == status("礼墨“我是团队”") == "FAIL"
    assert status("礼墨“李豆沙变成绿豆沙了”") == "FAIL"                                  # one name on 连线: a guess
    assert status("礼墨安晚“李豆沙变成绿豆沙了”") == status("队友“李豆沙变成绿豆沙了”") == "PASS"
    assert status("队友“我是团队”") == "FAIL"                                           # the host is no 队友


def test_on_stage_names_must_come_from_the_participant_list():
    chk = si.title_checks(_cand("【李豆沙×路人甲】她和路人甲聊天", ["李豆沙", "路人甲"]), NAMES, srt(3))
    assert not chk["ok"] and any("不在参与者名单" in r for r in chk["reasons"])


def test_a_banned_word_still_fails_the_candidate():
    chk = si.title_checks(_cand("【李豆沙】这段直接把人笑哭", ["李豆沙"]), NAMES, srt(3))
    assert not chk["ok"] and any("禁词" in r for r in chk["reasons"])


def _title_ctx(tmp_path, candidates, *, frames=None, render_script=None):
    def script(name, body, remote):
        if name == "s6-frame":
            if frames is not None:
                remote.files[f"{RD}/cover/frames.json"] = json.dumps(frames).encode()
            return RemoteResult(0, "", "")
        if name.startswith("s6-cover-job"):
            fake_cover(remote, "/r/clip")
            return RemoteResult(0, "", "")
        return RemoteResult(0, "", "")
    remote = FakeRemote(on_script=script)
    cpa = FakeCpa([json.dumps({"candidates": candidates, "recommended": 0, "cover_lines": ["甲", "乙"]},
                              ensure_ascii=False)])
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa, session={
        "recording_date": "2026-10-24", "speaker_mode": "uniform_host", "enablement_evidence": None,
        "participants": [["李豆沙", "小李"], ["雾深Girimi", "雾深"]], "own_uploader_mids": [1]})
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs" / "final.srt").write_text(srt(3), encoding="utf-8")
    return ctx, cpa, remote


def test_the_title_prompt_carries_the_participant_list(tmp_path):
    ctx, cpa, _ = _title_ctx(tmp_path, [_cand("【李豆沙】她半分钟后真的破防了", ["李豆沙"])])
    si.step6_title_cover(ctx)
    assert "本场参与者名单（正式名）：李豆沙、雾深Girimi" in cpa.title_prompts[0]


def test_the_first_candidate_that_fails_a_check_is_skipped_and_the_reasons_are_recorded(tmp_path):
    ctx, _, _ = _title_ctx(tmp_path, [
        {**_cand("【李豆沙】她和弹幕吵起来了", ["李豆沙"]), "involved": ["雾深Girimi"]},     # leaves out who it needs
        _cand("【李豆沙×雾深Girimi】越长大越讨厌看有规矩的，她说雾深Girimi也一样", ["李豆沙", "雾深Girimi"]),
    ])
    out = si.step6_title_cover(ctx)
    assert out.ok, out.note
    cands = json.loads((ctx.clip_dir / "title" / "candidates.json").read_text(encoding="utf-8"))
    assert cands["chosen"]["title"].startswith("【李豆沙×雾深Girimi】")
    assert cands["candidates"][0]["checks"]["ok"] is False and cands["candidates"][1]["checks"]["ok"] is True


def test_cover_spec_does_not_auto_blur_fallback_danmaku_strip(tmp_path):
    ctx, _, remote = _title_ctx(tmp_path, [_cand("【李豆沙×雾深Girimi】她和雾深Girimi抢着看切片",
                                                    ["李豆沙", "雾深Girimi"])], frames={"chosen": 12.0, "checked": []})
    assert si.step6_title_cover(ctx).ok
    spec = json.loads(remote.files[f"{RD}/cover/spec.json"].decode("utf-8"))
    assert spec["blur_src"] == [] and "blur" not in spec


def test_the_cover_frame_chosen_by_cpa_vision_is_the_one_rendered(tmp_path):
    ctx, _, remote = _title_ctx(tmp_path, [_cand("【李豆沙×雾深Girimi】她和雾深Girimi抢着看切片",
                                                    ["李豆沙", "雾深Girimi"])], frames={"chosen": 12.0, "checked": []})
    out = si.step6_title_cover(ctx)
    assert out.ok and any("CPA 看图选帧 12.00s" in line for line in out.process)
    cover_script = next(body for name, body in remote.scripts if name == "s6-cover-frame")
    assert "-ss 12.000" in cover_script


def test_without_a_clean_frame_the_default_moment_is_kept_and_recorded(tmp_path):
    ctx, _, remote = _title_ctx(tmp_path, [_cand("【李豆沙×雾深Girimi】她和雾深Girimi抢着看切片",
                                                    ["李豆沙", "雾深Girimi"])],
                                frames={"chosen": None, "checked": [{"t": 1.0, "verdict": "NOT_CLEAN"}]})
    out = si.step6_title_cover(ctx)
    assert out.ok and any("保持" in line and "记录" in line for line in out.process)


def test_involved_accepts_a_registered_nickname_but_the_prefix_still_needs_a_full_name():
    cand = dict(_cand("【李豆沙】今天跟瓜咪一起玩", ["李豆沙"]), involved=["礼墨Sumi"])
    names = ["李豆沙", "礼墨Sumi"]
    assert "involved_named" not in si.title_checks(cand, names, srt(3))["failed"]
    assert "prefix_names" in si.title_checks(dict(cand, on_stage=names), names, srt(3))["failed"]


def test_title_names_graph_cache_does_not_leak_across_channel_profile_changes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.autoslice.manual_lane import graph_context, title_names

    monkeypatch.setattr(graph_context, "load_channel_profile", lambda _root: SimpleNamespace(asset_root=tmp_path / "empty"))
    assert title_names.spellings("礼墨Sumi") == ("礼墨Sumi",)
    monkeypatch.undo()
    assert "瓜咪" in title_names.spellings("礼墨Sumi")
