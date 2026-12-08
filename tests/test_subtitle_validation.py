from pathlib import Path

from src.autoslice.subtitle_validation import validate_srt_file, validate_srt_text


def test_release_srt_validator_rejects_every_malformed_block():
    text = """1
00:00:00,000 --> 00:00:01,000
正常字幕

this block used to be silently skipped
"""

    result = validate_srt_text(text)

    assert result["status"] == "FAIL"
    assert result["block_count"] == 2
    assert {row["code"] for row in result["errors"]} >= {
        "SRT_BLOCK_TOO_SHORT"
    }


def test_release_srt_validator_rejects_short_single_character_and_overlap():
    text = """1
00:00:00,000 --> 00:00:00,240
的

2
00:00:00,200 --> 00:00:01,000
下一句
"""

    result = validate_srt_text(text)
    codes = {row["code"] for row in result["errors"]}

    assert result["status"] == "FAIL"
    assert {"SRT_CUE_TOO_SHORT", "SRT_SINGLE_CJK_CHARACTER", "SRT_CUE_OVERLAP"} <= codes


def test_release_srt_validator_accepts_single_character_interjections():
    """哎/啊/呵 are a closed interjection class, including terminal punctuation."""

    text = """1
00:00:00,000 --> 00:00:01,000
哎

2
00:00:01,000 --> 00:00:02,000
啊！

3
00:00:02,000 --> 00:00:03,000
呵
"""

    result = validate_srt_text(text)
    codes = {row["code"] for row in result["errors"]}

    assert "SRT_SINGLE_CJK_CHARACTER" not in codes
    assert result["status"] == "PASS"


def test_terminal_punctuation_does_not_hide_single_content_character():
    text = """1
00:00:00,000 --> 00:00:01,000
切，

2
00:00:01,000 --> 00:00:03,000
那就差乙乙没吃了
"""

    result = validate_srt_text(text)
    codes = [
        (row["code"], row["block"])
        for row in result["errors"]
        if row["code"] == "SRT_SINGLE_CJK_CHARACTER"
    ]

    assert codes == [("SRT_SINGLE_CJK_CHARACTER", 1)]


def test_release_srt_validator_accepts_standalone_you_answer_only():
    """\u300c\u6709\u300d\u53ef\u4ee5\u662f\u5b8c\u6574\u80af\u5b9a\u56de\u7b54\uff1b\u5176\u4ed6\u5b9e\u8bcd\u5355\u5b57\u4ecd\u4e0d\u673a\u68b0\u653e\u884c\u3002"""

    text = """1
00:00:00,000 --> 00:00:01,000
\u6709

2
00:00:02,000 --> 00:00:03,000
\u884c
"""

    result = validate_srt_text(text)
    codes = [
        (row["code"], row["block"])
        for row in result["errors"]
        if row["code"] == "SRT_SINGLE_CJK_CHARACTER"
    ]

    assert ("SRT_SINGLE_CJK_CHARACTER", 1) not in codes
    assert ("SRT_SINGLE_CJK_CHARACTER", 2) in codes


def test_release_srt_validator_accepts_consecutive_non_overlapping_cues(tmp_path: Path):
    path = tmp_path / "ok.srt"
    path.write_text(
        """1
00:00:00,000 --> 00:00:00,800
正常字幕

2
00:00:00,800 --> 00:00:01,500
第二句话
""",
        encoding="utf-8",
    )

    assert validate_srt_file(path)["status"] == "PASS"


def test_single_cjk_name_echo_is_exempt_isolated_fragment_blocks():
    """秦秦/秦 呼名回声（2009-12-08 3573 案）：单字与紧邻 cue 的 ≥2 字词共字
    即真实回声放行；孤立实词碎片仍 fail-closed。"""

    from src.autoslice.subtitle_validation import validate_srt_text

    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\n秦秦\n\n"
        "2\n00:00:02,100 --> 00:00:03,000\n秦\n\n"
        "3\n00:00:03,100 --> 00:00:04,000\n她是一个非常闹腾的小朋友\n\n"
        "4\n00:00:05,000 --> 00:00:06,000\n狗\n"
    )
    result = validate_srt_text(srt)
    codes = [(error["code"], error["block"]) for error in result["errors"]]
    assert ("SRT_SINGLE_CJK_CHARACTER", 2) not in codes
    assert ("SRT_SINGLE_CJK_CHARACTER", 4) in codes


def test_merge_release_grade_cues_absorbs_slivers_and_single_chars():
    """1863 案（2009-12-09）：240ms「哦」与独立「行」是真实语音，发布校验
    拒得对——生产端贴邻合并后包直接达发布级；名回声豁免块不动。"""

    from src.autoslice.cue_split_hygiene import merge_release_grade_cues
    from src.autoslice.subtitle_validation import validate_srt_text

    srt = (
        "1\n00:00:25,190 --> 00:00:27,130\n是你在玩游戏我就走了\n\n"
        "2\n00:00:27,130 --> 00:00:27,370\n哦\n\n"
        "3\n00:00:27,370 --> 00:00:28,010\n这样吗\n\n"
        "4\n00:01:15,720 --> 00:01:17,200\n嘻，晓得吧\n\n"
        "5\n00:01:17,280 --> 00:01:18,280\n行\n\n"
        "6\n00:01:18,590 --> 00:01:22,660\n谢谢刚刚panoja的舰长\n\n"
        "7\n00:01:22,660 --> 00:01:23,380\n切，\n\n"
        "8\n00:01:23,380 --> 00:01:25,940\n那就差乙乙没吃了\n"
    )
    out, rows = merge_release_grade_cues(srt)
    assert "哦，这样吗" in out
    assert "嘻，晓得吧，行" in out
    assert "切，那就差乙乙没吃了" in out
    assert validate_srt_text(out)["status"] == "PASS"
    actions = {row["text"]: row["action"] for row in rows}
    assert actions == {
        "哦": "MERGED_INTO_NEXT",
        "行": "MERGED_INTO_PREV",
        "切，": "MERGED_INTO_NEXT",
    }

    # 名回声豁免（秦秦/秦）自动保留：校验不拒 → 合并器不动
    echo = (
        "1\n00:00:05,000 --> 00:00:07,000\n秦秦\n\n"
        "2\n00:00:07,000 --> 00:00:08,000\n秦\n"
    )
    out2, rows2 = merge_release_grade_cues(echo)
    assert rows2 == []
    assert "秦秦" in out2 and out2.count("秦") >= 3

    # 不贴邻（间隙>150ms）不并、披露
    gap = (
        "1\n00:00:05,000 --> 00:00:05,200\n呃\n\n"
        "2\n00:00:06,000 --> 00:00:08,000\n后面这句离得远\n"
    )
    out3, rows3 = merge_release_grade_cues(gap)
    assert rows3 and rows3[0]["action"] == "UNMERGEABLE_NOT_CONTIGUOUS"


def test_release_srt_preserves_standalone_puff_and_does_not_bridge_silence():
    """A one-second exhalation is not a shattered word or a missing sentence.

    Timing comes from auto_112028_0407_1703, cues 117-119.  This only tests
    release structure; existing semantic/audio evidence remains mandatory.
    """
    from src.autoslice.cue_split_hygiene import merge_release_grade_cues

    text = (
        "1\n00:04:40,880 --> 00:04:42,440\n谢谢大家\n\n"
        "2\n00:04:43,580 --> 00:04:44,580\n噗\n\n"
        "3\n00:04:45,260 --> 00:04:48,420\n还有黑发小女孩在\n"
    )
    for puff in ("噗", "噗！", "噗…"):
        case = text.replace("噗", puff)
        result = validate_srt_text(case)
        assert result["status"] == "PASS", result["errors"]
        merged, changes = merge_release_grade_cues(case)
        assert changes == []
        assert merged == case


def test_standalone_puff_still_requires_release_grade_timing():
    """Word classification never exempts duration, overlap or media bounds."""
    text = (
        "1\n00:00:00,000 --> 00:00:00,240\n噗\n\n"
        "2\n00:00:00,200 --> 00:00:01,200\n下一句话\n"
    )
    result = validate_srt_text(text, media_duration_ms=1000)
    codes = {item["code"] for item in result["errors"]}
    assert {"SRT_CUE_TOO_SHORT", "SRT_CUE_OVERLAP", "SRT_END_AFTER_MEDIA"} <= codes
    assert "SRT_SINGLE_CJK_CHARACTER" not in codes
    assert result["status"] == "FAIL"


def test_standalone_sound_exception_does_not_admit_content_fragments():
    """Keep arbitrary word fragments blocked, even with final punctuation."""
    for fragment in ("的", "切，", "行", "好", "她", "书！"):
        text = f"1\n00:00:00,000 --> 00:00:01,000\n{fragment}\n"
        result = validate_srt_text(text)
        assert result["status"] == "FAIL"
        assert {item["code"] for item in result["errors"]} == {"SRT_SINGLE_CJK_CHARACTER"}


def test_read_rate_counts_only_visible_text_and_uses_the_measured_threshold():
    at_limit = '1\n00:00:00,000 --> 00:00:00,500\n[李豆沙] 123456\n'
    above_limit = '1\n00:00:00,000 --> 00:00:00,500\n[李豆沙] 1234567\n'
    assert not any(e['code'] == 'SRT_CUE_READ_TOO_FAST' for e in validate_srt_text(at_limit)['errors'])
    errors = [e for e in validate_srt_text(above_limit, media_duration_ms=1500)['errors'] if e['code'] == 'SRT_CUE_READ_TOO_FAST']
    assert len(errors) == 1 and errors[0]['characters'] == 7 and errors[0]['characters_per_second'] == 14


def test_fast_cue_packed_gap_and_owner():
    packed = ('1\n00:00:00,000 --> 00:00:01,000\n前一句话\n\n'
              '2\n00:00:01,000 --> 00:00:01,405\n然后自己在那\n\n'
              '3\n00:00:01,405 --> 00:00:02,500\n后一句话\n')
    verdict = validate_srt_text(packed)
    assert verdict['status'] == 'PASS'
    assert verdict['warnings'][0]['code'] == 'SRT_CUE_READ_FAST_PACKED'
    gap = packed.replace('00:00:01,405 --> 00:00:02,500', '00:00:02,405 --> 00:00:03,500')
    assert any(e['code'] == 'SRT_CUE_READ_TOO_FAST' for e in validate_srt_text(gap)['errors'])
    owner = validate_srt_text(gap, owner_cue_numbers={2})
    assert owner['status'] == 'PASS'
    assert owner['warnings'][0]['code'] == 'SRT_CUE_READ_FAST_OWNER'
