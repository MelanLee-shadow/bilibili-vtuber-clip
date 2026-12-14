"""The review sends the pair back only for a named hard fault in its words (admin 12-12, h1212-v3-finish-2): a fact error,
an attribution error, a wrong word or name. The catch-all 「硬门」 is no send-back (the publish gates are checked by code),
and an opinion on how the title and the cover split the beats is recorded while the clip goes on: that division is the
calibrated pair judge's at step 6 and either order holds (the channel owner). The kinds have one definition
(review_pair_objection.KINDS) that both the code and review.md read.

12-12 replay: four of nine send-backs were 「硬门」 carrying an opinion on the division ("题封没有各担一拍").

Offline fakes only: no network, no SSH, no paid API calls."""
from __future__ import annotations

import json
import re
from pathlib import Path

from fakes import FakeCpa, FakeRemote, make_ctx
from test_pipeline_fake_e2e import ScriptedCpa, _fake_fmr, _remote
from test_review_once import BOUNDARY, TITLE

from src.autoslice.manual_lane import review_pair_objection
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.runner import run_clip
from src.autoslice.manual_lane.stages import STEPS

PROMPT = Path(__file__).resolve().parents[2] / "assets/manual_lane/prompts/review.md"
DIVISION = {"kind": "硬门", "why": "题封没有各担一拍：封面立的靶标题又说了一遍，标题应接封面的答"}


def _review(objection):
    return json.dumps({"verdict": "FAIL", "findings": [], "holds": [], "doubt_decisions": [], "rechoose": [],
                       "review_md": "复审", "fixes": {"subtitles": [], "title": "【李豆沙】建议标题", "tags": None,
                                                     "title_cover": objection}}, ensure_ascii=False)


def test_a_publish_gate_or_a_division_opinion_is_recorded_and_the_clip_reaches_step_9_without_a_send_back(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "_fmr", _fake_fmr)
    monkeypatch.setattr(sp, "description_text", lambda t, p=None: "简介")
    cpa = ScriptedCpa({"boundary": BOUNDARY, "title": [TITLE], "review": [_review(DIVISION)]})
    ctx = make_ctx(tmp_path, remote=_remote(), cpa=cpa)
    report = run_clip(ctx, STEPS)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert "title_cover" not in report.rewinds and cpa.calls.count("review") == 1
    assert not (ctx.state.data.get("cover_retry") or {}).get("review_sent_back")
    assert "题封没有各担一拍" in (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")       # recorded
    asked = next(prompt for call, prompt in cpa._rows if call == "review")          # the prompt the reviewer was given
    assert "{pair_fault_" not in asked and "「错字」错字或错名" in asked and "事实、归属、错字 之一" in asked


def test_only_a_fact_an_attribution_or_a_wrong_word_or_name_sends_back_and_review_md_reads_that_one_list(tmp_path):
    assert list(review_pair_objection.KINDS) == ["事实", "归属", "错字"]
    text = PROMPT.read_text(encoding="utf-8")
    assert "{pair_fault_kinds}" in text and "{pair_fault_names}" in text and "硬门 之一" not in text
    fields = review_pair_objection.prompt_fields()
    assert all(k in fields["pair_fault_kinds"] and k in fields["pair_fault_names"] for k in review_pair_objection.KINDS)
    assert re.search(r"发布硬门由代码检查，不是退回理由", text) and "两种顺序都行" in text
    for kind in ("硬门", "漏人", "分工"):
        ctx = make_ctx(tmp_path / kind, remote=FakeRemote(), cpa=FakeCpa([]))
        changed = {"skipped": [], "cpa": [], "subtitles": 0, "speakers": 0}
        assert review_pair_objection.apply(ctx, {"title_cover": {"kind": kind, "why": "x"}}, changed) is None
        assert any("照常放行" in s for s in changed["skipped"])
