"""The cover text leaves the clip's ending to the clip (U608 行政 2010-06-07: the channel's request, hold for the cover text too).  Witness 926880: title
「演绿茶约萱师傅？」, cover 「其实是拿下由菜！」; the review's de-spoiled cover was dropped, and a rewrite told only
「字太多」 could give the ending away again."""
from __future__ import annotations

import json

from fakes import FakeCpa, FakeRemote, make_ctx, spoiler_answer, srt

from src.autoslice.manual_lane import review_cover, step6_title
from src.autoslice.manual_lane.cover_spoiler import MARK
from src.autoslice.manual_lane.runner import StepOutcome

TITLE = "【李豆沙】演绿茶约萱师傅？"
PASS = {"overall": "PASS", "fail_reasons": []}


def _ctx(tmp_path, cpa):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    return ctx


def _lines(*lines):
    return json.dumps({"cover_lines": list(lines)}, ensure_ascii=False)


def test_a_cover_text_that_gives_the_ending_away_goes_back_to_the_rewrite_with_what_it_gave_away(tmp_path):
    cpa = FakeCpa([_lines("绿茶好友小剧场", "萱师傅只是幌子")],
                  spoiler=[spoiler_answer("拿下由菜", "结尾才揭晓真正的目标是由菜")])
    ctx, process = _ctx(tmp_path, cpa), []
    got = step6_title._accepted_cover_text(ctx, ["李豆沙"], TITLE, ["演绿茶约萱师傅", "其实是拿下由菜"], PASS, [], process)
    assert not isinstance(got, StepOutcome), got
    assert got[0] == ["绿茶好友小剧场", "萱师傅只是幌子"]
    asked = [c for c, _prompt in cpa._rows if c.startswith(("cover-spoiler", "cover-text-fix"))]     # as asked
    assert asked == ["cover-spoiler-read-1", "cover-text-fix-1", "cover-spoiler-read-2"]
    mend = cpa.prompts[cpa.calls.index("cover-text-fix-1")]
    assert MARK in mend and "「拿下由菜」" in mend and "结尾才揭晓真正的目标是由菜" in mend
    read = cpa.prompts[cpa.calls.index("cover-spoiler-read-1")]
    assert "演绿茶约萱师傅 / 其实是拿下由菜" in read and TITLE in read       # the reader sees the title, lines and subtitles
    assert any("没有说穿结尾（绿茶好友小剧场 / 萱师傅只是幌子）" in line for line in process)


def test_a_cover_text_still_read_as_spoiling_after_the_rewrites_goes_on_and_is_noted_never_a_stop(tmp_path):
    """A judgment, not a hard gate: §12 keeps five; the rewrites run out, the lines go on, the step records it."""
    cpa = FakeCpa([_lines("其实是拿下由菜", "目标是由菜")] * 2, spoiler=[spoiler_answer()] * 5)
    ctx, process = _ctx(tmp_path, cpa), []
    got = step6_title._accepted_cover_text(ctx, ["李豆沙"], TITLE, ["演绿茶约萱师傅", "其实是拿下由菜"], PASS, [], process)
    assert not isinstance(got, StepOutcome), got
    assert got[0] == ["其实是拿下由菜", "目标是由菜"]
    assert any(line.startswith("封面字改写用完仍被判说穿结尾") for line in process)


def test_a_reading_that_does_not_come_back_lets_the_lines_go_on(tmp_path):
    cpa = FakeCpa([], spoiler=[None])
    ctx, process = _ctx(tmp_path, cpa), []
    got = step6_title._accepted_cover_text(ctx, ["李豆沙"], TITLE, ["演绿茶约萱师傅", "萱师傅只是幌子"], PASS, [], process)
    assert not isinstance(got, StepOutcome) and got[0] == ["演绿茶约萱师傅", "萱师傅只是幌子"]
    assert not any(c.startswith("cover-text-fix") for c in cpa.calls)
    assert any("剧透判读没做成" in line for line in process)


def test_a_published_cover_a_revision_keeps_is_not_read_again(tmp_path):
    cpa = FakeCpa([], spoiler=[spoiler_answer()])
    ctx = _ctx(tmp_path, cpa)
    got = step6_title._accepted_cover_text(ctx, ["李豆沙"], TITLE, ["演绿茶约萱师傅", "其实是拿下由菜"], PASS, [], [],
                                           read_spoiler=False)
    assert got[0] == ["演绿茶约萱师傅", "其实是拿下由菜"] and not any(c.startswith("cover-spoiler") for c in cpa.calls)


def test_the_review_rewrite_carries_why_the_review_changed_the_cover():
    review = {"fixes": {"cover": ["绿茶好友小剧场", "萱师傅只是一个幌子"]},
              "review_md": "原题缺少本场材料支持，原题和封面还提前揭晓了目标。新标题用两拍反差。\n"
                           "封面笑点行取自第163条，交代这是幌子，把第164条的揭晓留给正片。标签有依据。"}
    pending = {"review_call": {"response_text": "```json\n" + json.dumps(review, ensure_ascii=False) + "\n```"}}
    asked = review_cover.review_asked(pending)
    assert asked == "原题缺少本场材料支持，原题和封面还提前揭晓了目标。封面笑点行取自第163条，交代这是幌子，把第164条的揭晓留给正片。"
    assert review_cover.review_asked({"review_call": {"response_text": "not json"}}) == ""
    assert review_cover.review_asked(None) == ""
