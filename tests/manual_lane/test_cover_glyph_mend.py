"""No font draws two characters of the cover text unlike each other: the renderer says so (render.json glyph), the cover that is
drawn stays, and the cover-text mend is told the reason once (70-cover-layout; skill glyph_twins.py).  Never a stop."""

from __future__ import annotations

import json

from fakes import FakeCpa, FakeRemote, make_ctx, srt, write_title
from test_cover_u608_flow import _intent

from src.autoslice.manual_lane import step6_title
from src.autoslice.manual_lane.cover_layout_feedback import GLYPH_AMBIGUOUS
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

REASON = "封面字里的「0」和「O」，现有字体都画成同一个样子，读的人分不出；请改写成不靠这几个字符区分的说法"
AMBIGUOUS = {"status": GLYPH_AMBIGUOUS, "pairs": [["0", "O"]], "reason": REASON}
ANSWER = json.dumps({"cover_lines": ["把字母O看成数字0", "笑点"]}, ensure_ascii=False)


def _clip(tmp_path, answers):
    cpa = FakeCpa(answers)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs" / "final.srt").write_text(srt(3), encoding="utf-8")
    ctx._cover_layout_intent = _intent("side-left")
    write_title(ctx.clip_dir, "【李豆沙】半分钟后她破防了")
    return ctx, cpa


def _settle(tmp_path, answers, renders, first, lines=("把O键看成0键", "笑点"), budget=None):
    ctx, cpa = _clip(tmp_path, answers)
    left, rendered = iter(renders), []

    def render(new):
        rendered.append(list(new))
        return next(left)

    process: list[str] = []
    cover, out = step6_title._shortened_cover(ctx, first, list(lines), render, [], process, budget)
    return cover, out, cpa, rendered, process


def test_the_writer_is_told_the_reason_once_and_the_new_text_is_drawn(tmp_path):
    first = CoverRenderResult(True, glyph=AMBIGUOUS)
    again = CoverRenderResult(True, glyph=AMBIGUOUS)                       # the new words still hold such a pair: told once, not twice
    cover, lines, cpa, rendered, process = _settle(tmp_path, [ANSWER, ANSWER], [again], first)
    assert cover is again and lines == ["把字母O看成数字0", "笑点"] and rendered == [lines]
    assert [c for c in cpa.calls if c.startswith("cover-glyph-mend")] == ["cover-glyph-mend-1"]
    assert REASON in cpa.prompts[cpa.calls.index("cover-glyph-mend-1")]
    assert any("字形相同" in line and "第 1 次改写" in line for line in process)


def test_a_mend_that_fails_keeps_the_drawn_cover(tmp_path):
    first = CoverRenderResult(True, glyph=AMBIGUOUS)
    unchanged = json.dumps({"cover_lines": ["把O键看成0键", "笑点"]}, ensure_ascii=False)     # not a rewrite: the mend does not take it
    cover, lines, cpa, rendered, process = _settle(tmp_path, [unchanged, unchanged], [], first)
    assert cover is first and lines == ["把O键看成0键", "笑点"] and rendered == []
    assert any("保留已出的封面" in line for line in process)


def test_a_rewrite_that_does_not_draw_keeps_the_first_cover_and_its_words(tmp_path):
    first = CoverRenderResult(True, glyph=AMBIGUOUS)
    failed = CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23", note="放不下")
    cover, lines, cpa, rendered, process = _settle(tmp_path, [ANSWER], [failed], first)
    assert cover is first and lines == ["把O键看成0键", "笑点"] and len(rendered) == 1
    assert any("保留已出的封面" in line for line in process)


def test_a_cover_with_nothing_ambiguous_is_not_touched(tmp_path):
    for n, glyph in enumerate((None, {"status": "OK", "words": []})):
        first = CoverRenderResult(True, glyph=glyph)
        (tmp_path / str(n)).mkdir()
        cover, lines, cpa, rendered, _ = _settle(tmp_path / str(n), [ANSWER], [], first)
        assert cover is first and lines == ["把O键看成0键", "笑点"] and rendered == [] and not cpa.calls


def test_no_retry_left_is_not_a_stop(tmp_path):
    class Spent:
        def left(self):
            return 0

        def spend(self):
            raise AssertionError("nothing left to spend")

    first = CoverRenderResult(True, glyph=AMBIGUOUS)
    cover, lines, cpa, rendered, _ = _settle(tmp_path, [ANSWER], [], first, budget=Spent())
    assert cover is first and rendered == [] and not cpa.calls
