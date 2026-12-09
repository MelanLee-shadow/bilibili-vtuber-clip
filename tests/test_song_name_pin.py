"""Deterministic talk-lane song-name pinning and its semantic admission gate."""

from __future__ import annotations

from src.autoslice.song_name_pin import fold_for_similarity, song_name_candidates_prompt_block


def _srt(text: str, *, start: str = "00:00:00,000", end: str = "00:00:03,000") -> str:
    return f"1\n{start} --> {end}\n{text}\n"


def test_fold_for_similarity_normalizes_common_asr_confusables():
    assert fold_for_similarity("爱啦啦") == fold_for_similarity("爱拉拉")


def test_prompt_block_wording_and_cap():
    block = song_name_candidates_prompt_block(["爱啦啦", "屑屑"])
    assert "当场歌单/点歌候选歌名" in block
    assert "不得听写生造歌名" in block
    assert "爱啦啦" in block and "屑屑" in block

    capped = song_name_candidates_prompt_block([f"曲{i}" for i in range(30)], max_items=5)
    listed_line = capped.strip().splitlines()[-1]
    assert len([name for name in listed_line.split("、") if name.strip()]) == 5


def test_prompt_block_empty_for_no_candidates():
    assert song_name_candidates_prompt_block([]) == ""
