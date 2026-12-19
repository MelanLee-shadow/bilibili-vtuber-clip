"""Only step 6 writes the title and its cover words (h1212-v3-finish, FABLE-ROUND2 item 1): review, layout and step 6's own
checks send the pair back through cover_rewind with why; the review sends a clip back at most once; a receipt with new words
carries a pair verdict judged on exactly those words (title_pair_judge.gate)."""
from __future__ import annotations

import json

import pytest

from fakes import FakeCpa, FakeRemote, make_ctx, pair_pass

from src.autoslice.manual_lane import (cover_layout_feedback, cover_rewind, cover_text_repair, review_pair_objection,
                                       title_acceptance, title_pair_judge)
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice.manual_lane.step6_cover import COVER_RETRIES
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

TITLE = "【李豆沙】她半分钟后真的破防了"
PASS = {"overall": "PASS", "fail_reasons": []}


def _ctx(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text(TITLE + "\n", encoding="utf-8")
    return ctx


def _changed():
    return {"skipped": [], "cpa": [], "subtitles": 0, "speakers": 0}


def test_a_pair_sent_back_is_written_again_by_step_6_told_why_and_the_old_words_are_not_kept(tmp_path):
    ctx = _ctx(tmp_path)
    out = cover_rewind.request(ctx, "封面字放不下", by="title_cover", words=["封面字放不下：笑点行最多约 6 字"])
    assert isinstance(out, StepOutcome) and out.ok and "title_cover" in out.rewind
    assert cover_rewind.words_sent_back(ctx) == ["封面字放不下：笑点行最多约 6 字"]
    assert ctx.state.data[title_acceptance.FRESH_TITLE_KEY]["previous_title"] == TITLE      # the old pair is no candidate
    assert cover_layout_feedback.rewind_title(ctx) is None        # a layout rewind would keep the words; this one does not
    cover_rewind.words_written(ctx)
    assert cover_rewind.words_sent_back(ctx) == [] and ctx.state.data["cover_retry"]["rewinds"] == 1


def test_the_send_backs_are_bounded_on_their_own_not_by_the_frame_budget(tmp_path):
    """Admin 12-12 (finish-4 finding 2): a pass that keeps the frame and only changes the words spends no frame-retry budget; the
    send-backs of a chain have their own bound."""
    ctx = _ctx(tmp_path)
    ctx.state.data["cover_retry"] = {"active": True, "used": COVER_RETRIES}       # every frame retry spent in the earlier pass
    assert cover_rewind.request(ctx, "x", by="title_cover", words=["x"]).ok
    assert ctx.state.data["cover_retry"]["used"] == COVER_RETRIES and ctx.state.data["cover_retry"]["sent_back"] == 1
    ctx.state.data["cover_retry"] = {"active": True, "used": 0, "sent_back": COVER_RETRIES}
    out = cover_rewind.request(ctx, "x", by="title_cover", words=["x"])
    assert not out.ok and out.reason == "PAIR_SENT_BACK_EXHAUSTED"


def test_the_review_objects_once_then_a_hard_fault_stops_and_anything_else_is_a_note(tmp_path):
    ctx = _ctx(tmp_path)
    fixes = {"title_cover": {"kind": "事实", "why": "第 3 句是嘉宾说的"}, "title": "【李豆沙】建议标题", "cover": ["建议"]}
    first = review_pair_objection.apply(ctx, fixes, _changed())
    assert isinstance(first, StepOutcome) and first.ok and "review" in first.rewind
    assert any("复审退回（事实）" in w for w in cover_rewind.words_sent_back(ctx))
    assert any("复审建议的标题" in w for w in cover_rewind.words_sent_back(ctx))       # shown to the writer, never adopted
    ctx.state.data["cover_retry"].pop("pending_by", None)
    second = review_pair_objection.apply(ctx, fixes, _changed())
    assert isinstance(second, StepOutcome) and not second.ok and second.reason == review_pair_objection.STOP
    changed = _changed()
    assert review_pair_objection.apply(ctx, {"title_cover": {"kind": "漏人", "why": "没点名"}}, changed) is None
    assert any("只记异议、照常放行" in s for s in changed["skipped"])


def test_the_review_leaves_words_that_are_not_the_writers_and_raises_nothing_without_an_objection(tmp_path):
    ctx = _ctx(tmp_path)
    assert review_pair_objection.apply(ctx, {"title": None, "cover": None}, _changed()) is None
    title_acceptance.write(ctx.clip_dir, TITLE, "owner", None)
    changed = _changed()
    assert review_pair_objection.apply(ctx, {"title_cover": {"kind": "错字", "why": "x"}}, changed) is None
    assert any("频道主或审稿人定的" in s for s in changed["skipped"]) and "cover_retry" not in ctx.state.data or \
        not ctx.state.data["cover_retry"].get("review_sent_back")


def test_step_6_sends_back_cover_words_that_fail_a_check_instead_of_rewriting_them(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    monkeypatch.setattr("src.autoslice.manual_lane.step6_title.title_inputs", lambda c, n: ([], "1 字幕", "1\n字幕"))
    monkeypatch.setattr("src.autoslice.manual_lane.step6_title.cover_text_problems", lambda c, lines, srt: ["封面字里的话字幕里没有"])
    out = cover_text_repair.accepted_cover_text(ctx, ["李豆沙"], TITLE, ["破防了", "半分钟就崩"], PASS, [], [])
    assert isinstance(out, StepOutcome) and out.ok and "title_cover" in out.rewind
    assert any("封面字里的话字幕里没有" in w for w in cover_rewind.words_sent_back(ctx))


def test_step_6_keeps_clean_cover_words_as_they_are(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    monkeypatch.setattr("src.autoslice.manual_lane.step6_title.title_inputs", lambda c, n: ([], "1 字幕", "1\n字幕"))
    monkeypatch.setattr("src.autoslice.manual_lane.step6_title.cover_text_problems", lambda c, lines, srt: [])
    monkeypatch.setattr("src.autoslice.manual_lane.cover_spoiler.Reading.why", lambda self, lines: [])
    assert cover_text_repair.accepted_cover_text(ctx, ["李豆沙"], TITLE, ["破防了", "半分钟就崩"], PASS, [], []) == \
        (["破防了", "半分钟就崩"], PASS, [])


def test_words_no_composition_holds_go_back_with_the_largest_capacity_and_are_never_rewritten(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    cap = {"template_id": "a", "zone_limits": {"punch_chars": 6, "rows": 2}, "fits": True}
    ctx._cover_layout_intent = {"templates": [{"template_id": "a", "text": "lines"}, {"template_id": "b", "text": "lines"}],
                                "fresh_count": 2, "tiers": {}, "index": 0, "table": {}}
    monkeypatch.setattr("src.autoslice.manual_lane.step6_title.title_inputs", lambda c, n: ([], "1 字幕", ""))
    monkeypatch.setattr(cover_layout_feedback, "paid_last", lambda *a, **k: None)
    real = cover_layout_feedback._capacity_tool()
    monkeypatch.setattr(cover_layout_feedback, "_capacity_tool", lambda: type("T", (), {
        "describe": staticmethod(lambda c: "笑点行 6 字"), "refused_by_frame": staticmethod(real.refused_by_frame)}))
    refused = CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23", note="LAYOUT_TEXT_REFUSED: 放不下", capacity=cap)
    seen = []
    cover, lines = cover_layout_feedback.settle(ctx, refused, ["这一行太长了放不下", "笑点"], lambda l: seen.append(list(l)) or refused,
                                                [], [], type("B", (), {"left": lambda s: 0})(), title=TITLE)
    assert cover.reason == cover_layout_feedback.WORDS_DO_NOT_FIT and lines == ["这一行太长了放不下", "笑点"]
    assert all(l == ["这一行太长了放不下", "笑点"] for l in seen) and "笑点行 6 字" in cover.note


def test_a_receipt_with_new_words_needs_a_pair_verdict_judged_on_exactly_those_words(tmp_path):
    judge = {"overall": "PASS", "fail_reasons": [], "runs": [PASS], "quality": [], "cover": PASS, "authorities": []}
    with pytest.raises(title_pair_judge.PairNotJudged):
        title_acceptance.write(tmp_path, TITLE, "step6", judge, cover_lines=["破防了", "半分钟就崩"])
    with pytest.raises(title_pair_judge.PairNotJudged):        # a verdict on other words is no verdict on these
        title_acceptance.write(tmp_path, TITLE, "step6", judge, cover_lines=["破防了", "半分钟就崩"],
                               pair=pair_pass(TITLE, ["别的字"]))
    title_acceptance.write(tmp_path, TITLE, "step6", {**judge, "pair": pair_pass(TITLE, ["破防了", "半分钟就崩"])},
                           cover_lines=["破防了", "半分钟就崩"])
    receipt = json.loads((tmp_path / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["pair"]["cover_lines"] == ["破防了", "半分钟就崩"] and "pair" not in receipt["judge"]
    title_acceptance.write(tmp_path / "x", TITLE, "step6", judge)      # no cover words: nothing to judge as a pair


def test_a_review_suggestion_without_a_hard_fault_named_is_a_note_and_sends_nothing_back(tmp_path):
    ctx = _ctx(tmp_path)
    for fixes in ({"title": "【李豆沙】更好玩的标题"}, {"title_cover": {"kind": "风格", "why": "不够好笑"}, "cover": ["别的"]}):
        changed = _changed()
        assert review_pair_objection.apply(ctx, fixes, changed) is None
        assert any("只记异议、照常放行" in s for s in changed["skipped"])
    assert not (ctx.state.data.get("cover_retry") or {}).get("review_sent_back")


def test_a_spoiler_reading_sends_the_pair_back_once_then_the_words_go_on(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    monkeypatch.setattr("src.autoslice.manual_lane.step6_title.title_inputs", lambda c, n: ([], "1 字幕", "1\n字幕"))
    monkeypatch.setattr("src.autoslice.manual_lane.step6_title.cover_text_problems", lambda c, lines, srt: [])
    monkeypatch.setattr("src.autoslice.manual_lane.cover_spoiler.Reading.why", lambda self, lines: ["说穿了结尾"])
    first = cover_text_repair.accepted_cover_text(ctx, ["李豆沙"], TITLE, ["破防了"], PASS, [], [])
    assert isinstance(first, StepOutcome) and first.ok and first.rewind
    ctx.state.data["cover_retry"].pop("pending_by", None)
    assert cover_text_repair.accepted_cover_text(ctx, ["李豆沙"], TITLE, ["破防了"], PASS, [], []) == (["破防了"], PASS, [])
