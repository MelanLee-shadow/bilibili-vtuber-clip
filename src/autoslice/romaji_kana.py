"""Romaji to hiragana, mechanically: the one definition of "clearly a Japanese word written in Latin letters".

REQUIREMENTS §6 「中日混杂各写原文,日语按最常用写法,罗马音也可不计错」.  A Latin-letter word counts as romaji only when
the whole word parses as Hepburn (or kunrei/nihon-shiki) syllables and gives at least two kana; anything else (an
English word, a letter string that is no syllable sequence) returns None and stays what it was.  The scorer compares
the kana, the checks skip such a word.  No dictionary and no model: a word whose kana has no counterpart on the other
side (the truth is written in kanji) is simply not equal, as before.

Only Japanese is romaji: the most frequent English words that happen to parse as syllables (you, are, same, time)
are English and stay Latin, so 「我可以唱you are」 is still an English phrase to the Latin checks.
"""

from __future__ import annotations

import re

_PLAIN = {
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お",
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "sa": "さ", "shi": "し", "si": "し", "su": "す", "se": "せ", "so": "そ",
    "ta": "た", "chi": "ち", "ti": "ち", "tsu": "つ", "tu": "つ", "te": "て", "to": "と",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "fu": "ふ", "hu": "ふ", "he": "へ", "ho": "ほ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yu": "ゆ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wo": "を",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "za": "ざ", "ji": "じ", "zi": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "da": "だ", "de": "で", "do": "ど",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
}
_YOON_ROWS = {  # onset -> kana of the row; the vowel picks ゃ/ゅ/ょ
    "ky": "き", "gy": "ぎ", "ny": "に", "hy": "ひ", "my": "み", "ry": "り", "by": "び", "py": "ぴ",
    "sh": "し", "sy": "し", "ch": "ち", "ty": "ち", "j": "じ", "zy": "じ", "dy": "ぢ",
}
_SMALL = {"a": "ゃ", "u": "ゅ", "o": "ょ"}
_SYLLABLES = dict(_PLAIN)
for _onset, _kana in _YOON_ROWS.items():
    for _vowel, _small in _SMALL.items():
        _SYLLABLES.setdefault(_onset + _vowel, _kana + _small)
_SYLLABLES.update({"jya": "じゃ", "jyu": "じゅ", "jyo": "じょ"})
_MAX_SYLLABLE = max(map(len, _SYLLABLES))
_DOUBLED = set("kstpgzdbfj")  # a repeated one of these is っ (tch too)
_LATIN_WORD_RX = re.compile(r"(?<![A-Za-z])[A-Za-z]+(?![A-Za-z])")
_MIN_KANA = 2
# The words of tests/fixtures/romaji/english_connectives.txt (BSD share/dict "connectives": the 150 most frequent
# English words, provenance in the file) that parse as Hepburn syllables; test_romaji_kana re-derives this set.
_COMMON_ENGLISH = frozenset({
    "an", "are", "been", "here", "in", "into", "made", "make", "man", "men",
    "more", "on", "one", "same", "see", "some", "take", "time", "too", "you",
})


def romaji_to_hiragana(word: str) -> str | None:
    """The hiragana of a word that is wholly romaji and gives at least two kana; None otherwise (a common English
    word is never romaji)."""
    return None if word.lower() in _COMMON_ENGLISH else _hepburn_to_hiragana(word)


def _hepburn_to_hiragana(word: str) -> str | None:
    """The syllable parse alone: hiragana when the whole word is Hepburn/kunrei syllables giving >= two kana."""
    text, out, i = word.lower(), [], 0
    while i < len(text):
        char, nxt = text[i], text[i + 1:i + 2]
        if char == "n" and not (nxt and nxt in "aiueoy"):
            out.append("ん")  # n before a consonant or at the end; "nn" is ん then na/ni/..., "n'" is cut off by the word
            i += 1
        elif char == "m" and nxt and nxt in "bpm":
            out.append("ん")  # shimbun
            i += 1
        elif (char in _DOUBLED and nxt == char) or text[i:i + 3] == "tch":
            out.append("っ")
            i += 1
        else:
            for size in range(min(_MAX_SYLLABLE, len(text) - i), 0, -1):
                kana = _SYLLABLES.get(text[i:i + size])
                if kana:
                    out.append(kana)
                    i += size
                    break
            else:
                return None
    result = "".join(out)
    return result if len(result) >= _MIN_KANA else None


def fold_romaji_words(text: str) -> str:
    """`text` with every word that is clearly romaji written as hiragana (the rest untouched)."""
    return _LATIN_WORD_RX.sub(lambda m: romaji_to_hiragana(m.group()) or m.group(), text)


def kana_as_hiragana(text: str) -> str:
    """`text` with katakana written as hiragana (ァ-ヶ shifted by 0x60), so one Japanese word compares equal in either."""
    return "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in text)
