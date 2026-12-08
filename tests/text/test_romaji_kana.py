"""REQUIREMENTS §6 「罗马音也可不计错」: romaji_kana is the one mechanical definition of "clearly romaji"."""

import subprocess
import sys
from pathlib import Path

import pytest

from src.autoslice.text.romaji_kana import fold_romaji_words, romaji_to_hiragana

ROOT = Path(__file__).resolve().parents[2]


def test_contracted_sounds_are_there_for_a_process_that_imports_only_this_module():
    """2010-06-11: the rows for きょ/しゃ/ちゃ… were added by the old-location module's import; the pipeline imports only
    this module, so on production `kyou` and `matcha` were not romaji.  A fresh interpreter, as the pipeline starts."""
    code = "from src.autoslice.text.romaji_kana import romaji_to_hiragana as f; print(f('kyou'), f('matcha'), f('nyan'), f('jyanai'))"
    out = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert out.split() == ["きょう", "まっちゃ", "にゃん", "じゃない"]


@pytest.mark.parametrize(
    ("word", "kana"),
    [
        ("kimo", "きも"), ("kawaii", "かわいい"), ("sugoi", "すごい"), ("Arigatou", "ありがとう"),
        ("gakkou", "がっこう"), ("matcha", "まっちゃ"), ("shinbun", "しんぶん"), ("shimbun", "しんぶん"),
        ("kyou", "きょう"), ("nyan", "にゃん"), ("tonkatsu", "とんかつ"), ("konnichiwa", "こんにちわ"),
        ("ore", "おれ"), ("wakuwaku", "わくわく"), ("ki", None),  # one kana is below the two-kana floor
    ],
)
def test_clear_romaji_becomes_hiragana(word, kana):
    assert romaji_to_hiragana(word) == kana


@pytest.mark.parametrize("word", ["nice", "hello", "xqzt", "father", "say", "ok", "no", "a", "bug", "cosplay", ""])
def test_english_words_and_letter_strings_are_not_romaji(word):
    assert romaji_to_hiragana(word) is None


# The most frequent English words that also parse as Hepburn syllables are English, not romaji: in a Chinese
# talk cue 「我可以唱you are」 is an English phrase and must keep counting as Latin words.
@pytest.mark.parametrize("word", ["you", "are", "You", "ARE", "in", "on", "one", "same", "time", "make", "here"])
def test_common_english_words_that_parse_as_hepburn_are_not_romaji(word):
    assert romaji_to_hiragana(word) is None


def test_an_english_phrase_is_not_folded_but_romaji_beside_it_is():
    assert fold_romaji_words("I think you are right") == "I think you are right"
    assert fold_romaji_words("我可以唱you are") == "我可以唱you are"
    assert fold_romaji_words("你们 kimo 啊 you are") == "你们 きも 啊 you are"


def test_the_common_english_exclusion_is_the_hepburn_subset_of_the_frequency_list():
    """No hand-copied word list: the frozen set is exactly the words of the BSD frequency-ranked list of the 150 most
    frequent English words (tests/fixtures/romaji/english_connectives.txt, with its provenance) that parse as romaji."""
    from pathlib import Path

    from src.autoslice.text import romaji_kana

    source = Path(__file__).parent.parent / "fixtures/romaji/english_connectives.txt"
    lines = [line.strip() for line in source.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    words = {line.lower() for line in lines if line}
    assert len(words) == 150 and all(w.isalpha() for w in words)
    parse = romaji_kana._hepburn_to_hiragana
    assert romaji_kana._COMMON_ENGLISH == frozenset(w for w in words if parse(w))


def test_fold_changes_only_the_romaji_words():
    assert fold_romaji_words("这个 kimo 好 nice 啊 xqzt") == "这个 きも 好 nice 啊 xqzt"


def test_katakana_is_written_as_hiragana():
    from src.autoslice.text.romaji_kana import kana_as_hiragana

    assert kana_as_hiragana("キモ ワクワク ー ab 感じ") == "きも わくわく ー ab 感じ"
