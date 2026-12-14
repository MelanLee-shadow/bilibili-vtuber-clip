"""The clips 维护者 corrected, replayed offline against their recorded outputs: which test is each one's answer key
(cleanup order L, class 7: proper names and CP names left to the model's care, a read-aloud comment copied across a
segment boundary wrongly, host speech cut that 维护者 wanted kept -- each fixed, each came back).

No test here calls a model: each replay below feeds the lane's own code the cues, answers and records that were captured from
the real clip, and asserts 维护者's answer.  This file only keeps the index honest: every case named here must still have its
replay in the suite (a renamed or deleted replay turns this red), and a case with no replay yet is listed with what is missing,
not left out.  When the missing recorded output exists, the case moves from MISSING to REPLAYS and gets its test."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent


REPLAYS = {
    "晚豆沙/礼豆沙 (12-02 semantictalk_1542160: 晚豆沙 written as 豌豆沙 in cues 14 and 18)": [
        ("test_cp_names.py", "test_only_the_sound_alike_food_word_is_a_place_to_judge_in_the_witness_subtitles"),
        ("test_cp_names.py", "test_the_witness_places_are_put_to_the_model_with_the_cp_condition_and_rewritten_when_it_is_the_cp"),
        ("test_cp_names.py", "test_every_cp_name_is_spelled_with_a_character_of_each_member"),
    ],
    "Mujica (母鸡卡 left in a published title and in subtitles)": [
        ("test_writing_canon.py", "test_step8_refuses_a_writing_that_was_canonical_and_went_back"),
        ("test_writing_canon.py", "test_step8_checks_the_title_and_the_cover_text_too"),
        ("test_writing_canon.py", "test_an_import_writes_the_same_word_canonically_and_keeps_another_name"),
    ],
    "kmx (kimo熊 left by a path that skipped the mechanical rewrite)": [
        ("test_writing_canon.py", "test_step3_applies_the_fixed_spellings_to_subtitles_of_any_path_without_a_question"),
    ],
    "念SC跨分段 (1086800_trim 11-18: 町 read as 酮; a read-aloud comment cut at a segment boundary)": [
        ("test_read_aloud_copy.py", "test_the_sc_she_reads_is_written_as_the_record_not_as_the_picture_read_it"),
        ("test_read_aloud_copy.py", "test_witness_the_comment_she_reads_and_her_answer_are_two_sentences"),
    ],
    "trim 删的话 (1529440: exactly the lines 维护者 deleted, and nothing he kept)": [
        ("test_trim.py", "test_real_clip_1529440_agreed_and_guarded_spans_are_exactly_what_reviewer_deleted_and_the_clock_stays_consistent"),
    ],
}
MISSING = {
    "绿茶片被删的主播话": "the clip's trim cues, the two model answers and the lines 维护者 restored were never kept as a fixture "
                       "(tests/fixtures hold none; the greentea-repair work directory is gone); with them the case is one more "
                       "test_trim.py replay like 1529440",
}


def _functions(path: Path) -> set[str]:
    return {n.name for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


@pytest.mark.parametrize("case", REPLAYS)
def test_every_replay_of_an_owner_edited_clip_still_exists(case):
    for filename, name in REPLAYS[case]:
        path = TESTS / filename
        assert path.is_file(), f"{case}: {filename} is gone"
        assert name in _functions(path), f"{case}: {filename}::{name} was renamed or deleted"


def test_a_case_without_a_replay_says_what_is_missing():
    assert MISSING and all(len(why) > 40 for why in MISSING.values())
    assert not set(MISSING) & set(REPLAYS)


def test_the_index_sees_a_deleted_replay(tmp_path):
    (tmp_path / "test_x.py").write_text("def test_other():\n    pass\n", encoding="utf-8")
    assert "test_the_replay" not in _functions(tmp_path / "test_x.py")
