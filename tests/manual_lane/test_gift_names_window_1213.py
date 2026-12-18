"""A thank-you line matched to this stream's gift record takes the record's gift name (h1213-context-decide 补记六).

Witness: clip 1016460 (stream 12-09 23:01 file) wrote 「谢谢夏色新春，谢谢夏色新春的温柔听雪」 (25.45 s) and 「谢谢维维内托的温柔听雪」
(28.93 s) where the recorder's gift rows say 「温炉听雪」.  `REAL_XML` is those rows of N100's recorder xml (`<gift>` lines of
22966160_20261209-23-01-01.xml, ts on the file's clock, the clip starts at ts 1012.144): the same eight records the clip's
danmaku/lines.json carries after step 3 (recorder_events + the clip offset).  Rows marked SYNTHETIC are not from the stream.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice.manual_lane import gift_names, name_consistency
from src.autoslice.manual_lane.recorder_events import recorder_events

CLIP_START_TS = 1012.144
REAL_XML = """<?xml version="1.0" encoding="utf-8"?>
<i>
<gift ts="599.306" user="中野四叶单推人OwO" giftname="小花花" giftcount="10" />
<gift ts="928.192" user="辰夜晨风" giftname="你真好看" giftcount="1" />
<gift ts="991.934" user="夏色星川" giftname="温炉听雪" giftcount="1" />
<gift ts="1017.914" user="-维维内托-" giftname="温炉听雪" giftcount="1" />
<gift ts="1060.773" user="袖手花" giftname="爱心抱枕" giftcount="1" />
<gift ts="1076.39" user="中野四叶单推人OwO" giftname="星光铃铛" giftcount="1" />
<gift ts="1082.888" user="十麻乃orient" giftname="热可可" giftcount="1" />
<gift ts="1088.098" user="-利安-" giftname="好运柚叶" giftcount="1" />
</i>"""
LINE_1, LINE_2 = "谢谢夏色新春，谢谢夏色新春的温柔听雪", "谢谢维维内托的温柔听雪"
START_1, START_2 = 25.45, 28.93


def _rows(*extra: dict) -> list[dict]:
    rows = [{**r, "t_s": round(r["t_s"] - CLIP_START_TS, 3)} for r in recorder_events(REAL_XML.encode("utf-8"))]
    return [*rows, *extra]


def _clip(tmp_path: Path, *extra: dict, rows: list[dict] | None = None) -> SimpleNamespace:
    (tmp_path / "danmaku").mkdir(exist_ok=True)
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(_rows(*extra) if rows is None else rows, ensure_ascii=False), encoding="utf-8")
    return SimpleNamespace(clip_dir=tmp_path, state=SimpleNamespace(data={"clip": {"start_ms": 0, "end_ms": 60000, "hook": ""}}),
                           adapters=SimpleNamespace(cpa=None))


def _doubt(text: str, start_s: float, cue_id: int = 1) -> dict:
    return {"id": f"d{cue_id:03d}", "cue_id": cue_id, "current": text, "state": "KEEP", "final_text": text, "readings": {},
            "abs_start_ms": round(start_s * 1000), "abs_end_ms": round((start_s + 2.0) * 1000)}


def _synthetic(t_s: float, sender: str, name: str) -> dict:
    return {"t_s": t_s, "type": "gift", "sender": sender, "text": "", "gift_name": name, "count": 1}


def _fixed(text: str, start_s: float, ctx, *, tiers: bool = True) -> str:
    """The text after `scan`; `tiers=False` leaves the two sound tiers (record names, channel table) empty: the window rule alone."""
    evidence = gift_names.tiers(ctx.clip_dir) if tiers else [("gift_record", ()), ("gift_table", ())]
    found = gift_names.scan(text, evidence, start_s=start_s, recs=gift_names.records(ctx.clip_dir))
    assert not found.holds
    return gift_names.rewritten(text, found.fixes)


def test_the_real_records_of_the_stream_are_read_with_their_time_and_sender(tmp_path):
    recs = gift_names.records(_clip(tmp_path).clip_dir)
    assert [r for r in recs if r.name == "温炉听雪"] == [gift_names.Record(-20.21, "夏色星川", "温炉听雪"),
                                                          gift_names.Record(5.77, "-维维内托-", "温炉听雪")]
    assert len(recs) == 8


@pytest.mark.parametrize(("text", "start", "expected_text", "expected_fixes"), [
    (LINE_1, START_1, "谢谢夏色星川，谢谢夏色星川的温炉听雪",
     [("夏色新春", "夏色星川", "gift_record"), ("夏色新春", "夏色星川", "gift_record"), ("温柔听雪", "温炉听雪", "gift_record")]),
    (LINE_2, START_2, "谢谢维维内托的温炉听雪", [("温柔听雪", "温炉听雪", "gift_record")]),
], ids=["natsuiro", "weiweineto"])
def test_both_published_lines_of_1016460_take_the_records_name(tmp_path, text, start, expected_text, expected_fixes):
    ctx = _clip(tmp_path)
    assert _fixed(text, start, ctx) == expected_text
    found = gift_names.scan(text, gift_names.tiers(ctx.clip_dir), start_s=start, recs=gift_names.records(ctx.clip_dir))
    assert [(p.written, p.name, p.source) for p in found.fixes] == expected_fixes


def test_the_step3_pass_writes_the_records_name_and_records_it(tmp_path):
    ctx = _clip(tmp_path)
    doubts = [_doubt(LINE_1, START_1), _doubt(LINE_2, START_2, 2), _doubt("今天也要加油", 40.0, 3)]
    record = name_consistency.resolve(ctx, doubts, [1, 2, 3])
    assert [d["final_text"] for d in doubts] == ["谢谢夏色星川，谢谢夏色星川的温炉听雪", LINE_2.replace("柔", "炉"), "今天也要加油"]
    assert [(c["from"], c["to"], c["spelling_source"]) for c in record["changes"]] == [
        ("夏色新春", "夏色星川", "gift_record"),
        ("夏色新春", "夏色星川", "gift_record"),
        ("温柔听雪", "温炉听雪", "gift_record"),
        ("温柔听雪", "温炉听雪", "gift_record"),
    ]
    assert gift_names.mark(ctx, doubts) == []                          # the backstop finds nothing left to hold


def test_the_backstop_holds_a_line_whose_rewrite_did_not_stand(tmp_path):
    ctx = _clip(tmp_path)
    doubts = [_doubt(LINE_2, START_2)]
    assert gift_names.mark(ctx, doubts) == [(1, "温柔听雪", ["温炉听雪"])]


def test_a_review_rewrite_gets_the_records_name(tmp_path):
    ctx = _clip(tmp_path)
    track = [{"start_s": START_2, "end_s": 31.0, "text": "谢谢维维内托的温炉听雪"}]
    out = gift_names.settle_edits(ctx, {1: {**track[0], "text": LINE_2}}, track, [])
    assert out[1]["text"] == "谢谢维维内托的温炉听雪"


@pytest.mark.parametrize("text", ["谢谢大家的真心陪伴", "谢谢大家的感动时刻"], ids=["heart-felt", "moved"])
def test_a_sender_that_matches_no_user_leaves_the_line_alone_even_when_a_record_is_one_character_off(tmp_path, text):
    # SYNTHETIC records 「暖心陪伴」 and 「心动时刻」 from users who are not the line's sender, within the window.  The sound tiers are
    # left empty: this is the window rule alone (the sound tiers read 「真心陪伴」 as 「暖心陪伴」 on their own, today: see RESULT).
    ctx = _clip(tmp_path, _synthetic(20.0, "十麻乃orient", "暖心陪伴"), _synthetic(21.0, "辰夜晨风", "心动时刻"))
    assert _fixed(text, 30.0, ctx, tiers=False) == text


def test_the_same_record_rewrites_the_line_once_its_sender_is_the_lines(tmp_path):
    ctx = _clip(tmp_path, _synthetic(20.0, "十麻乃orient", "暖心陪伴"))                # SYNTHETIC
    assert _fixed("谢谢十麻乃的真心陪伴", 30.0, ctx, tiers=False) == "谢谢十麻乃的暖心陪伴"
    assert _fixed("谢谢大家的真心陪伴", 30.0, ctx, tiers=False) == "谢谢大家的真心陪伴"


def test_an_ordinary_phrase_is_untouched_where_the_sender_does_match_but_the_gift_is_not_one_character_off(tmp_path):
    ctx = _clip(tmp_path)
    for text in ("谢谢夏色星川的温炉听雪", "谢谢夏色星川的温暖听学啊", "谢谢夏色星川的温炉听雨雪", "谢谢夏色星川的炉听雪", "谢谢夏色星川的真好看"):
        assert _fixed(text, START_1, ctx, tiers=False) == text, text


def test_the_window_is_six_minutes_before_the_line_and_not_after(tmp_path):
    ctx = _clip(tmp_path, _synthetic(100.0, "甲乙丙", "月下低语"))                       # SYNTHETIC; not a table name
    line = "谢谢甲乙丙的月下低雨"
    assert _fixed(line, 100.0 + gift_names.WINDOW_S, ctx, tiers=False) == "谢谢甲乙丙的月下低语"
    assert _fixed(line, 100.0 + gift_names.WINDOW_S + 0.5, ctx, tiers=False) == line
    assert _fixed(line, 99.0, ctx, tiers=False) == line                              # the record is sent after the line starts


def test_a_line_whose_start_is_unknown_is_read_by_the_sound_tiers_only(tmp_path):
    ctx = _clip(tmp_path)
    found = gift_names.scan(LINE_2, gift_names.tiers(ctx.clip_dir), recs=gift_names.records(ctx.clip_dir))
    assert not found.fixes and not found.holds


def test_two_matching_records_of_different_names_hold_the_line(tmp_path):
    ctx = _clip(tmp_path, _synthetic(10.0, "-维维内托-", "温暖听雪"))          # SYNTHETIC: the same user sent a second gift one character off
    found = gift_names.scan(LINE_2, gift_names.tiers(ctx.clip_dir), start_s=START_2, recs=gift_names.records(ctx.clip_dir))
    assert not found.fixes and found.holds == [("温柔听雪", ["温炉听雪", "温暖听雪"])]
    doubts = [_doubt(LINE_2, START_2)]
    assert [m[2] for m in gift_names.mark(ctx, doubts)] == [["温炉听雪", "温暖听雪"]]
    assert doubts[0]["final_text"] == LINE_2                              # held, the words are untouched


def test_two_matching_records_of_one_name_still_write_it(tmp_path):
    ctx = _clip(tmp_path, _synthetic(10.0, "-维维内托-", "温炉听雪"))
    assert _fixed(LINE_2, START_2, ctx) == "谢谢维维内托的温炉听雪"


def test_a_window_that_is_itself_a_gift_name_is_right_as_written(tmp_path):
    ctx = _clip(tmp_path, _synthetic(10.0, "甲乙丙", "星语水晶球"), _synthetic(11.0, "甲乙丙", "星愿水晶球"))      # SYNTHETIC
    for text in ("谢谢甲乙丙的星语水晶球", "谢谢甲乙丙的星愿水晶球"):
        assert _fixed(text, 30.0, ctx) == text


def test_a_record_without_time_or_sender_is_no_record_for_the_window(tmp_path):
    ctx = _clip(tmp_path, rows=[{"type": "gift", "sender": "", "text": "", "gift_name": "温炉听雪", "t_s": 1.0},
                                {"type": "gift", "sender": "夏色星川", "text": "", "gift_name": "温炉听雪"},
                                {"type": "guard", "sender": "夏色星川", "text": "", "gift_name": "温炉听雪", "t_s": 1.0}])
    assert gift_names.records(ctx.clip_dir) == ()


def test_a_row_that_cannot_be_placed_among_the_records_is_an_error(tmp_path):
    ctx = _clip(tmp_path)
    with pytest.raises(ValueError, match="gift records"):
        gift_names.settle(ctx, [{"id": "d001", "cue_id": 1, "current": LINE_2, "state": "KEEP"}], lambda d: d["current"], lambda *_: None)
