"""Interval-overlap judgement (`discover_overlap`) across `discover_select`, `clip_init` and `step_cut`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from src.autoslice.manual_lane import (
    clip_init,
    discover_select as ds,
    runner,
    step_cut,
)
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.state import ClipState

import test_discover as td
from test_discover import _no_core_draws  # noqa: F401


def _cand(
    cid: str,
    seg: str,
    start_ms: int,
    end_ms: int,
    *,
    level: int = 3,
    peaks: list[dict[str, Any]] | None = None,
    owner_mark: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row = td.entry(cid, seg, start_ms, end_ms, level=level)
    if peaks is not None:
        row["peaks"] = peaks
    if owner_mark is not None:
        row["owner_mark"] = owner_mark
    return row


def test_short_transition_clasp_with_independent_body_and_uncovered_lead_peak_is_seated() -> None:
    """13-00-46 (702580..789580 vs 778490..1021210, 11.09 s clasp) and
    22-38-24 (1520800..1795660 vs built 1353330..1580130, 59.33 s over-extension)."""
    intro_denial = _cand(
        "c_702580",
        "seg1300",
        702_580,
        789_580,
        level=3,
        peaks=[
            {"at_ms": 754_560, "quote": "不知道我什么时候说的这AI", "who": "李豆沙", "why": "AI辩解"},
            {"at_ms": 785_860, "quote": "这个片头是不是有点攻击性太强了", "who": "李豆沙", "why": "收尾"},
        ],
    )
    hike_drama = _cand(
        "c_778490",
        "seg1300",
        778_490,
        1_021_210,
        level=4,
        peaks=[{"at_ms": 966_910, "quote": "下次我们两个一起去嘛", "who": "李豆沙", "why": "落点"}],
    )
    seating = ds.seat_day(td.DATE, [hike_drama, intro_denial], built=[])
    by_cid = {e["cid"]: e for e in seating.seated}
    assert set(by_cid) == {"c_778490", "c_702580"}
    assert seating.rejected == []
    # Symmetric neighbour walls prevent step 1 from expanding deeper into the other story.
    assert by_cid["c_702580"]["seat_bounds"] == {"max_end_ms": 789_580}
    assert by_cid["c_778490"]["seat_bounds"] == {"min_start_ms": 778_490}

    built_1205 = [{"cid": "c_1353330_m", "segment": "seg2238", "start_ms": 1_353_330, "end_ms": 1_580_130}]
    author_talk = _cand(
        "c_1520800",
        "seg2238",
        1_520_800,
        1_795_660,
        level=4,
        peaks=[{"at_ms": 1_666_780, "quote": "吃到烟头我也不会去了", "who": "李豆沙", "why": "比喻"}],
    )
    seating_1205 = ds.seat_day(td.DATE, [author_talk], built=built_1205)
    assert [e["cid"] for e in seating_1205.seated] == ["c_1520800"]
    assert seating_1205.seated[0]["seat_bounds"] == {"min_start_ms": 1_520_800}


def test_true_duplicates_short_remainders_covered_lead_peaks_and_covered_marks_still_reject() -> None:
    """The four production rejection shapes stay OVERLAPS_SEATED / OWNER_MARK_ALREADY_BUILT."""
    # 1. >= 50% overlap of the shorter candidate (12-02 1268330..1497090 vs 1328720..1581170: 73.6%)
    built = [{"cid": "b_1328720", "segment": "seg1200", "start_ms": 1_328_720, "end_ms": 1_581_170}]
    dup = _cand("c_1268330", "seg1200", 1_268_330, 1_497_090, peaks=[{"at_ms": 1_280_000, "quote": "q", "who": "", "why": ""}])
    assert ds.seat_day(td.DATE, [dup], built=built).rejected[0]["reason"] == ds.OVERLAPS_SEATED

    # 2. Uncovered body < 60 s on a >= 60 s talk candidate (12-08 1468800..1530400 vs 1405840..1499040: 31.36 s free)
    built_short = [{"cid": "b_1405840", "segment": "seg1200b", "start_ms": 1_405_840, "end_ms": 1_499_040}]
    tail_stub = _cand("c_1468800", "seg1200b", 1_468_800, 1_530_400, peaks=[{"at_ms": 1_523_260, "quote": "q", "who": "", "why": ""}])
    assert ds.seat_day(td.DATE, [tail_stub], built=built_short).rejected[0]["reason"] == ds.OVERLAPS_SEATED

    # 3. Lead peak already inside taken (12-05 1257320..1416910 with peaks[0]=1412830 inside 1353330..1580130)
    built_peak = [{"cid": "b_1353330", "segment": "seg2238", "start_ms": 1_353_330, "end_ms": 1_580_130}]
    eaten_payoff = _cand(
        "c_1257320",
        "seg2238",
        1_257_320,
        1_416_910,
        peaks=[{"at_ms": 1_412_830, "quote": "我应该不会看", "who": "李豆沙", "why": "落点"}],
    )
    assert ds.seat_day(td.DATE, [eaten_payoff], built=built_peak).rejected[0]["reason"] == ds.OVERLAPS_SEATED

    # 4. Owner mark whose marked timestamp is already covered by a built clip, even if outer window is wide
    built_mark = [{"cid": "b_mark", "segment": "segM", "start_ms": 100_000, "end_ms": 160_000}]
    marked = _cand("c_mark", "segM", 130_000, 260_000, owner_mark={"at_ms": 150_000})
    assert ds.seat_day(td.DATE, [marked], built=built_mark).rejected[0]["reason"] == ds.OWNER_MARK_ALREADY_BUILT


def test_clip_init_and_step1_boundary_enforce_seat_bounds_walls(tmp_path: Path, monkeypatch: Any) -> None:
    srt = tmp_path / "bcut.srt"
    lines = []
    for idx in range(1, 36):
        t0, t1 = (idx - 1) * 10, idx * 10
        lines.append(f"{idx}\n00:{t0 // 60:02d}:{t0 % 60:02d},000 --> 00:{t1 // 60:02d}:{t1 % 60:02d},000\n第{idx}句测试台词\n")
    srt.write_text("\n".join(lines), encoding="utf-8")

    entry = _cand("c_mid", "22966160_20261202-13-00-46", 190_000, 280_000)
    entry["cue_ids"] = [str(i) for i in range(20, 29)]
    entry["selection_scorecard"]["start_cue"] = 20
    entry["selection_scorecard"]["end_cue"] = 28
    # Cues 1..4 (< 40 s) and cues 30..35 (> 290 s) belong to seated neighbours and must stay walled off.
    entry["seat_bounds"] = {"min_start_ms": 40_000, "max_end_ms": 290_000}

    sel_file = tmp_path / "entry.json"
    sel_file.write_text(json.dumps({"input_pool": [entry]}, ensure_ascii=False), encoding="utf-8")
    info = clip_init.clip_from_entry(
        cast(Any, entry),
        cid="c_mid",
        recording_date="2026-12-02",
        bcut_srt=srt,
        bcut_source_zero_ms=0,
        remote_root="/tmp/r",
        source_dir="/tmp/s",
        selection_file=sel_file,
    )
    assert info["seat_bounds"] == {"min_start_ms": 40_000, "max_end_ms": 290_000}

    state = ClipState.create(tmp_path / "state.json", clip=info, session={"recording_date": "2026-12-02"})
    clip_dir = tmp_path / "clips" / "c_mid"
    clip_dir.mkdir(parents=True)
    ctx = runner.Ctx(state=state, session=state.data["session"], clip_dir=clip_dir, remote_dir="/tmp/r/c_mid", adapters=cast(Adapters, None))

    prompts_seen: list[str] = []

    def fake_ask_cpa(_ctx: Any, call_id: str, prompt: str, **_kw: Any) -> dict[str, Any]:
        prompts_seen.append(prompt)
        if call_id == "boundary":
            # Tries to widen past max_end_ms (cue 31 is 300s..310s, outside seat_bounds 40s..290s -> cues 5..29)
            reply = {"verdict": "REJECT", "start_cue": 19, "end_cue": 31, "reason": "尝试越过右侧邻居边界"}
        else:
            reply = {"verdict": "REJECT", "start_cue": 6, "end_cue": 29, "reason": "在允许的邻居边界内扩窗收口"}
        return {"call_id": call_id, "rc": 0, "response_text": json.dumps(reply, ensure_ascii=False)}

    monkeypatch.setattr(step_cut, "_ask_cpa", fake_ask_cpa)
    outcome = step_cut.step1_boundary(ctx)
    assert outcome.ok
    assert len(prompts_seen) == 2
    for prompt in prompts_seen:
        assert "第4句测试台词" not in prompt
        assert "第30句测试台词" not in prompt
    assert "第5句测试台词" in prompts_seen[1] and "第29句测试台词" in prompts_seen[1]
    assert state.data["clip"]["start_cue"] == 6 and state.data["clip"]["end_cue"] == 29
