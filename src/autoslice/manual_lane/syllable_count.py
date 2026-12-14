"""How many syllables a written reading says: the one counter (moved here from the offline study h1213-syllable-count-reliability).

A source that heard the audio (an ASR engine, a listening answer) writes characters; how many it wrote is what it heard in
count even when it got the characters wrong (the channel's request).
`count` is the one definition for every reading of the heavy-curse rule (curse_rule.py): the four recognisers, the three
drafts and every listening answer.

  * a Han character is one syllable; a kana is one mora (small ya/yu/yo/vowels none, the sokuon and the long-vowel mark one);
  * a digit run is read as a Chinese number (up to 99 by its reading, longer or zero-led digit by digit);
  * a Latin word is its spoken syllables (letter names for a word with no vowel or a short all-caps one, else vowel groups);
  * a bare `?` is one syllable (the listening prompt writes it for a syllable that was not made out); a bracketed mark
    （?） counts none; every other punctuation counts none;
  * the sentence-final fillers (doubt_policy.FILLERS) and the erhua 儿 are taken off first, so 「你妈的」 and 「你妈的啊」 do not
    differ by one.
"""

from __future__ import annotations

import re

ERHUA = "儿"
FLAG = re.compile(r"[（(]\s*[?？]\s*[)）]|【[^】]{0,4}】")
_TOKEN = re.compile(r"[一-鿿]|[ぁ-ゖァ-ヺー]|[A-Za-z]+|[0-9]+|\?")
_SMALL_KANA = frozenset("ぁぃぅぇぉゃゅょゎァィゥェォャュョヮ")


def _latin(word: str) -> int:
    low = word.casefold()
    if not re.search(r"[aeiouy]", low) or (word.isupper() and len(word) <= 3):
        return len(word)
    return max(1, len(re.findall(r"[aeiouy]+", low)))


def _number(digits: str) -> int:
    if len(digits) >= 3 or (len(digits) == 2 and digits[0] == "0") or not digits:
        return len(digits)
    n = int(digits)
    if 10 <= n < 20:
        return 1 if n == 10 else 2
    if n < 10:
        return 1
    return 2 if n % 10 == 0 else 3


def count(text: str) -> int:
    """The syllables `text` says, by the rules in the module docstring."""
    from .doubt_policy import FILLERS

    kept = "".join(ch for ch in FLAG.sub("", text or "") if ch not in FILLERS and ch != ERHUA)
    n = 0
    for token in _TOKEN.findall(kept):
        if token == "?" or "一" <= token <= "鿿":
            n += 1
        elif token[0].isdigit():
            n += _number(token)
        elif token[0].isascii() and token[0].isalpha():
            n += _latin(token)
        elif token not in _SMALL_KANA:
            n += 1
    return n


def unsure(text: str) -> bool:
    """A listening answer that carries a doubt mark （?） or a bare ASCII ? (the mark for a syllable not made out): the listener
    did not make something out.  A full-width ？ is the ordinary question mark of a sentence and is not one."""
    return bool(FLAG.search(text or "")) or "?" in (text or "")
