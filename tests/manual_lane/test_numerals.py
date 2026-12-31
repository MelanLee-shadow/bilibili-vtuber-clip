"""TASK-10 problem 4 (U136, 维护者): Arabic digits for the yuri 0/1 roles, a 0-1 score and a quantity with a
time or measure unit; characters for classifiers and fixed phrases.  One definition (normalize.numerals), used by
every writer of the subtitles: step 3's assembly, the import, a review fix.  The examples are generic sentences."""

from __future__ import annotations

import pytest

from fakes import make_ctx
from fakes import push_dir as _push

from src.autoslice.manual_lane import normalize
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane import subtitle_track as st
from src.autoslice.manual_lane import writing_canon as wc

ROLE_TALK = [(0.0, 1.5, "李豆沙", "我们来聊聊攻受"), (1.6, 3.0, "雾深Girimi", "那你是一吗"),
             (3.1, 4.5, "李豆沙", "我当一还是零都行"), (4.6, 6.0, "李豆沙", "再等五分钟"),
             (6.1, 7.5, "李豆沙", "打分零点五"), (7.6, 9.0, "李豆沙", "这是一种感觉，下一题")]


def _texts(ctx):
    return [c["text"] for c in st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))]


def test_the_import_writes_the_numbers_by_reviewers_rule(tmp_path):
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    si.record_import(ctx.state, ctx.clip_dir, _push(tmp_path, ctx.state.data["clip"], ROLE_TALK), source="push-test",
                     authority="U130")
    assert si.step3_subtitles(ctx).ok
    assert _texts(ctx) == ["我们来聊聊攻受", "那你是1吗", "我当1还是0都行", "再等5分钟", "打分0.5", "这是一种感觉，下一题"]


def test_step_3_assembly_writes_the_numbers_by_the_same_rule():
    bcut = [{"id": i, "start_s": a, "end_s": b, "text": t} for i, (a, b, _, t) in enumerate(ROLE_TALK, 1)]
    doubts = [{"id": f"d{i}", "cue_id": i, "state": "KEEP", "final_text": t} for i, (_, _, _, t) in enumerate(ROLE_TALK, 1)]
    cues, log = si._final_cues(bcut, doubts)
    assert [c["text"] for c in cues][1:5] == ["那你是1吗", "我当1还是0都行", "再等5分钟", "打分0.5"]
    assert {h["kind"] for h in log["numerals"]} == {"role", "quantity", "score"}


def test_a_review_fix_is_written_by_the_same_rule_with_the_whole_track_as_context(tmp_path):
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    track = [{"start_s": 0.0, "end_s": 1.5, "text": "我们来聊聊攻受", "speaker": "李豆沙"},
             {"start_s": 1.6, "end_s": 3.0, "text": "你是哪个", "speaker": "连线"}]
    st.write_track(ctx.clip_dir, track, speakers=True)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】标题\n", encoding="utf-8")
    sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 2, "text": "你是零吗，等三秒"}]}})
    assert _texts(ctx)[1] == "你是0吗，等3秒"


def test_without_a_role_topic_and_for_fixed_phrases_the_characters_stay():
    plain = ["她是一个好人", "有一天下雨", "两位来了", "对半折", "一下子就懂了", "第一天", "《一千零一夜》"]
    out, hits = normalize.numeral_cues([{"text": t} for t in plain + ["你是一吗"]])
    assert [c["text"] for c in out] == plain + ["你是一吗"] and hits == []      # no 0/1 topic in these lines
    assert normalize.numerals("买了一千克，跑了一点五小时，十二岁")[0] == "买了1千克，跑了1.5小时，12岁"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("芝麻酱万岁", "芝麻酱万岁"),
        ("百岁老人", "百岁老人"),
        ("千岁", "千岁"),
        ("万元户", "万元户"),
        ("万年", "万年"),
        ("一百十岁", "一百十岁"),
        ("一万十岁", "一万十岁"),
        ("一万岁", "10000岁"),
        ("三万元", "30000元"),
        ("十万块钱", "100000块钱"),
        ("一百岁", "100岁"),
        ("十岁", "10岁"),
        ("十二岁", "12岁"),
        ("两千五百元", "2500元"),
    ],
)
def test_only_valid_chinese_quantities_change_in_all_subtitle_writers(tmp_path, text, expected):
    result, hits = normalize.numerals(text)
    assert result == expected and bool(hits) == (text != expected)

    bcut = [{"id": 1, "start_s": 0.0, "end_s": 2.0, "text": text}]
    doubts = [{"id": "d1", "cue_id": 1, "state": "KEEP", "final_text": text}]
    cues, _ = si._final_cues(bcut, doubts)
    assert [cue["text"] for cue in cues] == [expected]

    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    st.write_track(ctx.clip_dir, [{"start_s": 0.0, "end_s": 2.0, "text": "原句"}], speakers=False)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    applied = sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 1, "text": text}]}})
    assert applied["subtitles"] == 1
    assert _texts(ctx) == [expected]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("周六周一纸鸢在窗边", "周六周一纸鸢在窗边"),
        ("星期五星期日一起看云", "星期五星期日一起看云"),
        ("礼拜四周二都有雨", "礼拜四周二都有雨"),
        ("周五两周后再出发", "周五2周后再出发"),
        ("星期二三周后再见", "星期二3周后再见"),
        ("三周五天，四星期后", "3周5天，4星期后"),
        ("三周五天和周五礼拜天", "3周5天和周五礼拜天"),
        ("《周二周三》再等五分钟", "《周二周三》再等5分钟"),
    ],
)
def test_weekday_atoms_do_not_cross_quantity_boundaries(text, expected):
    assert normalize.numerals(text)[0] == expected


def test_review_writer_keeps_adjacent_weekdays(tmp_path):
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    st.write_track(ctx.clip_dir, [{"start_s": 0.0, "end_s": 2.0, "text": "旧句子", "speaker": "李豆沙"}],
                   speakers=True)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】标题\n", encoding="utf-8")
    applied = sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 1, "text": "星期五周日纸舟起航"}]}})
    assert applied["subtitles"] == 1
    assert _texts(ctx) == ["星期五周日纸舟起航"]
    assert "星期五周日纸舟起航" in (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8")


def test_the_scorer_still_treats_both_spellings_alike():
    from src.autoslice.manual_lane import score

    assert score.normalize("你是1吗，打分0.5") == score.normalize("你是一吗，打分零.五")


def test_a_run_longer_than_a_line_is_broken_rather_than_stopping_the_clip():
    # a viewer's hyphenated Latin name of 18 letters after two characters : no break kept the name whole
    # when a line was counted in characters; by display width  it fits one line, the run of 41 still does not
    from src.autoslice import subtitle_display_limits as audit
    from src.autoslice.manual_lane import normalize as nz

    longest = audit.DEFAULT_MAX_VISUAL_LINE_CHARS
    for text in ("谢谢SAVIOR-IN-THE-DARK的灯牌", "谢谢" + "A" * (2 * longest + 5) + "的灯牌"):
        pieces = nz.split_cue(text, 0.0, 3.5, audit)
        lines = [line for piece in pieces for line in piece["text"].split("\n")]
        assert "".join(lines) == text and all(audit.display_width(line) <= longest for line in lines)
        assert all(len(piece["text"].split("\n")) <= audit.DEFAULT_MAX_VISUAL_LINES for piece in pieces)
    assert [p["text"] for p in nz.split_cue("谢谢SAVIOR-IN-THE-DARK的灯牌", 0.0, 3.5, audit)] == ["谢谢SAVIOR-IN-THE-DARK\n的灯牌"]
    # a text that has a break under full protection keeps it: the name stays whole
    assert [p["text"] for p in nz.split_cue("今天谢谢小A同学送的大灯牌真的非常感谢", 0.0, 3.5, audit)][0].count("小A") == 1


def _read_aloud_track(ctx):
    track = [{"start_s": 0.0, "end_s": 1.5, "text": "开始有点嗑鸦豆沙了。嗑在哪呀？", "speaker": "李豆沙"},
             {"start_s": 1.6, "end_s": 3.0, "text": "这之间的关联在哪", "speaker": "李豆沙"}]
    st.write_track(ctx.clip_dir, track, speakers=True)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】标题\n", encoding="utf-8")
    (ctx.clip_dir / "title/candidates.json").write_text('{"cover_lines": []}', encoding="utf-8")
    wc.save(ctx.clip_dir, [{"where": wc.SUBTITLE, "cue": 1, "row": "嗑", "written": "磕", "canonical": "嗑",
                            "verdict": "rewritten", "basis": "model", "why": "同一个词",
                            "sentence": "开始有点嗑鸦豆沙了。嗑在哪呀？"}])


def test_a_review_fix_that_copies_the_chat_record_keeps_the_tables_writing(tmp_path):
    """The review copies a read-aloud line from the chat record, which wrote the word another way; step 3 already
    decided that writing for this clip, so the fix is written canonically without a call and is no change, and
    step 8's check finds nothing left (a clip stopped at WRITING_NOT_CANONICAL after its review)."""
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    _read_aloud_track(ctx)
    applied = sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 1, "text": "开始有点磕鸦豆沙了。嗑在哪呀？"}]}})
    assert applied["subtitles"] == 0 and applied["cpa"] == []
    assert _texts(ctx)[0] == "开始有点嗑鸦豆沙了。嗑在哪呀？"
    assert wc.not_canonical(ctx) == ""


def test_a_review_fix_with_other_changes_is_applied_in_the_tables_writing(tmp_path):
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    _read_aloud_track(ctx)
    applied = sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 1, "text": "开始有点磕鸦豆沙了，嗑在哪呀？"}]}})
    assert applied["subtitles"] == 1
    assert _texts(ctx)[0] == "开始有点嗑鸦豆沙了，嗑在哪呀？"
    assert wc.not_canonical(ctx) == ""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("不，我就要四十几。", "不，我就要四十几。"),
        ("十几", "十几"),
        ("二十几", "二十几"),
        ("四十几", "四十几"),
        ("九十几", "九十几"),
        ("两百几", "两百几"),
        ("三千几", "三千几"),
        ("四十几岁", "四十几岁"),
        ("二十几分钟", "二十几分钟"),
        ("三十几块钱", "三十几块钱"),
        ("四十几天", "四十几天"),
        ("两百几十块钱", "两百几十块钱"),
        ("四十几万块钱", "四十几万块钱"),
        ("不，我就要40几。", "不，我就要40几。"),
        ("茶几三米宽", "茶几3米宽"),
        ("四十分钟", "40分钟"),
        ("四十岁", "40岁"),
    ],
)
def test_colloquial_ji_approximations_keep_chinese_and_exact_units_still_convert(text, expected):
    out, hits = normalize.numerals(text)
    assert out == expected and bool(hits) == (text != expected)
    assert normalize.numerals(out)[0] == out
