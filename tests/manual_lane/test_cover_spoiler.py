"""The cover text leaves the clip's ending to the clip (U608 行政 the channel's request, hold for the cover text too).  Witness 926880: title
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
