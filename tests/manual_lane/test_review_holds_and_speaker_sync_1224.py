from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_review_once import _package, _srt

from src.autoslice.manual_lane import doubt_policy, subtitle_track
from src.autoslice.manual_lane import stage_package as sp


def test_p1_1_split_renumber_preserves_hold_and_doubt_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When cue 1 splits into 2 blocks in _write_edits, pre-write hold on cue 3 must stay bound to d003
    and must not hijack d002 or block d002's doubt_decision."""
    final = _srt([(0, 6, "今天真开心"), (7, 9, "去公园"), (10, 12, "明天再说吧")])
    speaker = _srt([(0, 6, "[李豆沙] 今天真开心"), (7, 9, "[李豆沙] 去公园"), (10, 12, "[李豆沙] 明天再说吧")])
    doubts = [
        {"id": "d001", "cue_id": 1, "start_s": 0.0, "end_s": 6.0, "state": "ADOPT",
         "final_text": "今天真开心", "current": "今天真开心", "confidence": "高", "affects_meaning": False,
         "basis": "合成", "source": "CPA"},
        {"id": "d002", "cue_id": 2, "start_s": 7.0, "end_s": 9.0, "state": "ADOPT",
         "final_text": "去公园", "current": "去公圆", "confidence": "低", "affects_meaning": True,
         "alternatives": ["去公园", "去公圆"], "basis": "同音疑点", "source": "CPA"},
        {"id": "d003", "cue_id": 3, "start_s": 10.0, "end_s": 12.0, "state": "ADOPT",
         "final_text": "明天再说吧", "current": "明天再说吧", "confidence": "高", "affects_meaning": False,
         "basis": "合成", "source": "CPA"},
    ]
    ctx, _, _ = _package(tmp_path, monkeypatch, "{}", final=final, doubts=doubts, speaker=speaker)
    review: sp.ReviewAnswer = {
        "fixes": {
            "subtitles": [
                {"cue_id": 1, "text": "今天我们聊了很多特别有意思的事情，后来大家又去海边散步，最后一起去吃了顿大餐"},
            ],
        },
        "doubt_decisions": [
            {"id": "d002", "confidence": "高", "affects_meaning": False, "reason": "语境明确是公园"},
        ],
        "holds": [
            {"cue_id": 3, "reason": "第三句听不清需要扣留"},
        ],
    }

    applied = sp.apply_fixes(ctx, review, audio_doubt_ids={"d002"})
    assert isinstance(applied, dict)
    post_track = subtitle_track.read_track(ctx.clip_dir)
    assert len(post_track) >= 4, f"expected cue 1 to split into 2+ blocks, got {len(post_track)}"
    assert applied["decisions"] == 1
    assert applied["holds"] == 1
    assert not any("d002" in s for s in applied["skipped"]), applied["skipped"]

    saved = {d["id"]: d for d in json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))}
    assert saved["d002"]["confidence"] == "高"
    assert saved["d002"]["affects_meaning"] is False
    assert not doubt_policy.is_hold(saved["d002"])

    assert saved["d003"]["confidence"] == "低"
    assert saved["d003"]["affects_meaning"] is True
    assert saved["d003"]["review_note"] == "复审：第三句听不清需要扣留"
    assert doubt_policy.is_hold(saved["d003"])
    assert [d["id"] for d in doubt_policy.holds(list(saved.values()))] == ["d003"]


def test_p1_1_split_renumber_maps_pure_new_hold_to_post_write_cue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a held cue had no pre-write doubt row and an earlier cue splits, the new rv doubt row must
    bind to the held cue's post-write span/text, not the shifted neighbour."""
    final = _srt([(0, 6, "今天真开心"), (7, 9, "去公园"), (10, 12, "明天再说吧")])
    speaker = _srt([(0, 6, "[李豆沙] 今天真开心"), (7, 9, "[李豆沙] 去公园"), (10, 12, "[李豆沙] 明天再说吧")])
    doubts = [
        {"id": "d001", "cue_id": 1, "start_s": 0.0, "end_s": 6.0, "state": "ADOPT",
         "final_text": "今天真开心", "current": "今天真开心", "confidence": "高", "affects_meaning": False,
         "basis": "合成", "source": "CPA"},
        {"id": "d002", "cue_id": 2, "start_s": 7.0, "end_s": 9.0, "state": "ADOPT",
         "final_text": "去公园", "current": "去公园", "confidence": "高", "affects_meaning": False,
         "basis": "合成", "source": "CPA"},
    ]
    ctx, _, _ = _package(tmp_path, monkeypatch, "{}", final=final, doubts=doubts, speaker=speaker)
    review: sp.ReviewAnswer = {
        "fixes": {
            "subtitles": [
                {"cue_id": 1, "text": "今天我们聊了很多特别有意思的事情，后来大家又去海边散步，最后一起去吃了顿大餐"},
            ],
        },
        "holds": [{"cue_id": 3, "reason": "第三句有新疑点"}],
    }

    applied = sp.apply_fixes(ctx, review)
    assert isinstance(applied, dict)
    assert applied["holds"] == 1
    post_track = subtitle_track.read_track(ctx.clip_dir)
    assert len(post_track) >= 4
    saved_list = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    rv_rows = [d for d in saved_list if str(d["id"]).startswith("rv")]
    assert len(rv_rows) == 1
    assert rv_rows[0]["start_s"] == pytest.approx(10.0)
    assert rv_rows[0]["end_s"] == pytest.approx(12.0)
    assert rv_rows[0]["final_text"] == "明天再说吧"
    nums = sp.doubt_numbers(ctx, saved_list)
    assert nums[rv_rows[0]["id"]] == [len(post_track)]
