"""Automatic talk title skill: real consumers with offline JSON fixtures."""

from __future__ import annotations
import pytest

from src.autoslice.title_cover_quotes import aligned_quote_subtitles, check_title_quotes, find_quote

SRT = (
    "1\n00:00:00,000 --> 00:00:02,000\n我讨厌你\n\n2\n00:00:02,100 --> 00:00:04,000\n你不许讨厌我\n"
)
TITLE = "【李豆沙】怎么“我讨厌你”还“不许讨厌我”？"


def candidates():
    other = "【李豆沙】“不许讨厌我”，这句话到底怎么接"
    return {
        "title": TITLE,
        "candidates": [
            {
                "title": TITLE,
                "quote": {"text": "不许讨厌我", "speaker": ""},
                "status": "SELECTED",
                "rationale": "OFFLINE fixture: one source-backed contrast",
            },
            {
                "title": other,
                "quote": {"text": "不许讨厌我", "speaker": ""},
                "status": "REJECTED",
                "rationale": "OFFLINE fixture: less complete contrast",
            },
        ],
        "editorial_choice": {"selected": TITLE, "reason": "OFFLINE candidate comparison"},
    }


def test_known_mixed_speakers_and_partly_unknown_attribution_fail():
    mixed = SRT.replace("我讨厌你", "[kmx] 我讨厌你", 1).replace(
        "你不许讨厌我", "[李豆沙] 你不许讨厌我"
    )
    assert find_quote("我讨厌你你不许讨厌我", mixed) is None
    partial = SRT.replace("我讨厌你", "[李豆沙] 我讨厌你", 1)
    assert find_quote("我讨厌你你不许讨厌我", partial, speaker="李豆沙") is None
    assert check_title_quotes("【李豆沙】李豆沙说“不许讨厌我”", SRT)["status"] == "FAIL"
    assert check_title_quotes(TITLE, SRT)["matches"][0]["speaker_status"] == "UNKNOWN"


def test_matching_same_quote_uses_verified_requested_speaker():
    srt = "1\n00:00:00,000 --> 00:00:01,000\n[kmx] 不许讨厌我\n\n2\n00:00:01,000 --> 00:00:02,000\n[李豆沙] 不许讨厌我\n"
    match = find_quote("不许讨厌我", srt, speaker="李豆沙")
    assert match["cues"] == ["2"]


def test_stutter_removal_does_not_delete_negation_or_legitimate_repetition():
    srt = "1\n00:00:00,000 --> 00:00:02,000\n我，我不，不喜欢，人人有份，好好学习\n"
    assert find_quote("我不喜欢", srt)
    assert find_quote("我喜欢", srt) is None
    assert find_quote("人有份好学习", srt) is None


def test_aligned_speaker_subtitles_cannot_add_or_move_words(tmp_path):
    path = tmp_path / "speaker.srt"
    path.write_text(SRT.replace("我讨厌你", "[李豆沙] 我讨厌你", 1))
    record = {"speaker_review_srt_path": str(path)}
    assert "[李豆沙]" in aligned_quote_subtitles(record, SRT)
    path.write_text(path.read_text().replace("我讨厌你", "我要暴富"))
    with pytest.raises(ValueError, match="NOT_ALIGNED"):
        aligned_quote_subtitles(record, SRT)


# Draft only (not in worktree): appended to tests/test_title_cover_title_policy.py




def test_title_without_quotation_marks_passes_without_subtitle_quote():
    result = check_title_quotes("【李豆沙】她这次真的破防了，连说了三遍", SRT)
    assert result["status"] == "PASS" and result["reason_codes"] == []
    assert result["matches"] == []


def test_quoted_phrase_not_in_final_subtitles_fails():
    result = check_title_quotes("【李豆沙】李豆沙说“我最喜欢你”", SRT)
    assert result["status"] == "FAIL"
    assert "TITLE_QUOTE_NOT_IN_FINAL_SUBTITLES" in result["reason_codes"]


@pytest.mark.parametrize(
    "title",
    [
        "【李豆沙】怎么“我讨厌你还不许讨厌我",
        "【李豆沙】怎么我讨厌你”还不许讨厌我",
        '【李豆沙】怎么"我讨厌你还不许讨厌我',
    ],
)
def test_unpaired_quotation_marks_fail(title):
    result = check_title_quotes(title, SRT)
    assert result["status"] == "FAIL"
    assert "TITLE_QUOTE_UNBALANCED" in result["reason_codes"]


def test_declared_quote_missing_from_title_uses_its_own_code():
    for declared in ("我讨厌你", {"text": "我讨厌你", "speaker": "李豆沙"}):
        result = check_title_quotes("【李豆沙】没有引号的标题", SRT, declared_quote=declared)
        assert result["status"] == "FAIL"
        assert result["reason_codes"] == ["TITLE_DECLARED_QUOTE_MISSING"]


def test_declared_quote_present_and_verbatim_passes():
    result = check_title_quotes(TITLE, SRT, declared_quote="我讨厌你")
    assert result["status"] == "PASS" and result["reason_codes"] == []
