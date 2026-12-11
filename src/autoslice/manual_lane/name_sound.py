"""The sound check made at the moment a recogniser's word is turned into a graph name (维护者).

Whether a name is worth learning is decided from typed evidence (name_evidence).  Whether THIS line may be changed to it is
decided here, from what the line's ordinary recognisers wrote: a recogniser without the channel's hot words (the ones
that carry them lean toward writing exactly those names, so they prove nothing) must have written something that sounds
near the name.  Near, not the same: a recogniser's usual misses (a syllable that differs by a vowel or a nasal, a digit said as a numeral)
pass; a word that sounds like something else does not.  Chinese names are compared by the lane's blurred pinyin (name_match), kana and
Latin names by the shared skeleton's foreign-syllable cost (shared_skeleton), a name of letters without vowels (an
initialism) by the Mandarin names of its letters.  No channel words here.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from . import name_match, shared_skeleton, syllable_confusion, text_overlap

HOT_PREFIXES = ("asr:mai", "mai")          # recognisers that carry the channel's hot words
MODEL_PREFIX = "audio:"                    # a listening model, not a recogniser
_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")
_HAN = re.compile(r"[一-鿿]+")
# Mandarin names of the letters, as pinyin syllables (the way an initialism is said aloud)
LETTERS = {"a": ("ei",), "b": ("bi",), "c": ("xi",), "d": ("di",), "e": ("yi",), "f": ("ai", "fu"), "g": ("ji",),
           "h": ("ai", "chi"), "i": ("ai",), "j": ("jie",), "k": ("kai",), "l": ("ai", "le"), "m": ("ai", "mu"),
           "n": ("en",), "o": ("ou",), "p": ("pi",), "q": ("qiu",), "r": ("a", "er"), "s": ("ai", "si"), "t": ("ti",),
           "u": ("you",), "v": ("wei",), "w": ("da", "bu", "liu"), "x": ("ai", "ke", "si"), "y": ("wai",), "z": ("zei",)}
LETTER_COST = 0.38


def ordinary(readings: Mapping[str, Any]) -> list[str]:
    """The readings of the recognisers without the channel's hot words, in order."""
    return [raw for key, raw in readings.items() if isinstance(raw, str) and raw.strip()
            and not str(key).startswith(HOT_PREFIXES) and not str(key).startswith(MODEL_PREFIX)]


def letter_syllables(name: str) -> tuple[str, ...] | None:
    """The spoken syllables of a name of two to six Latin letters with no vowel to say it by (a name like "xyz"; one with a vowel is said by its syllables)."""
    low = name.strip().lower()
    if not (2 <= len(low) <= 6 and low.isascii() and low.isalpha()) or any(c in "aeiouy" for c in low):
        return None
    return tuple(s for c in low for s in LETTERS[c])


def _letters_heard(heard: str, name: str) -> bool:
    target = letter_syllables(name)
    if target is None:
        return False
    for run in _HAN.findall(heard):
        py = name_match.raw_pinyin(run)
        if py is None:
            continue
        for width in (len(target), len(target) + 1):
            for i in range(len(py) - width + 1):
                if syllable_confusion.cross_lingual_sequence_cost(target, py[i:i + width], max_mean=LETTER_COST) is not None:
                    return True
    return False


_INITIAL = re.compile(r"^(zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw]?)(.*)$")
_VOWELS = "aeiouü"


def _close(a: str, b: str) -> bool:
    """Two pinyin syllables a recogniser mixes up: the same blurred sound, or the same initial with finals that share a vowel
    (dou / du, jian / ji, shi / si)."""
    if name_match._blur(a) == name_match._blur(b):
        return True
    (ia, fa), (ib, fb) = (_INITIAL.match(x).groups() for x in (a, b))     # type: ignore[union-attr]
    return name_match._blur(ia) == name_match._blur(ib) and bool(set(fa) & set(fb) & set(_VOWELS))


def _chinese_near(heard: str, name: str) -> bool:
    """A window of the heard Han text as long as the name's sounds like it: every syllable is close, and no more than one in
    three (rounded down, none for a two-syllable name) is not the same blurred sound."""
    han = "".join(_HAN.findall(name))
    want = name_match.raw_pinyin(han)
    if want is None or len(han) < 2 or len(han) != len(name.translate(_DIGITS).replace(" ", "")):
        return False
    budget = len(han) // 3
    for run in _HAN.findall(text_overlap.key(heard)):
        got = name_match.raw_pinyin(run)
        for i in range(len(run) - len(han) + 1 if got is not None else 0):
            pairs = list(zip(want, got[i:i + len(han)], strict=True))      # type: ignore[index]
            if all(_close(a, b) for a, b in pairs) and sum(name_match._blur(a) != name_match._blur(b) for a, b in pairs) <= budget:
                return True
    return False


def near_sound(heard: str, name: str) -> bool:
    """Whether the text a recogniser wrote holds something that sounds near `name` (or `name` itself).  Digits in the name
    are said as numerals (a digit in a Chinese name is said as its numeral)."""
    if not heard.strip() or not name.strip():
        return False
    spoken = name.translate(_DIGITS)
    if text_overlap.key(name).casefold() in text_overlap.key(heard).casefold():
        return True
    if name_match.near_name_candidates(heard, [(spoken, ())]) or _chinese_near(heard, spoken):
        return True
    if any(m["name"] == spoken for m in shared_skeleton.cross_lingual_matches([heard], [(spoken, ())])):
        return True
    return _letters_heard(heard, name)


def line_near(readings: Iterable[str], name: str) -> bool:
    """Whether any ordinary reading of one line is a near sound of `name`.  No reading at all is no evidence: False."""
    return any(near_sound(r, name) for r in readings)


def ordinary_by_cue(doubts: Sequence[Mapping[str, Any]], texts: Sequence[str]) -> dict[int, list[str]]:
    """{index into `texts` (the final sentences): the ordinary readings of the doubt row that sentence came from}.  A row is
    matched to the sentence that holds its `final_text`; a row whose text stands in no sentence gives nothing."""
    keyed = [text_overlap.key(t) for t in texts]
    out: dict[int, list[str]] = {}
    for row in doubts:
        final = text_overlap.key(str(row.get("final_text") or row.get("current") or ""))
        readings = row.get("readings")
        if not final or not isinstance(readings, Mapping):
            continue
        for i, key in enumerate(keyed):
            if final in key or (key and key in final):
                out.setdefault(i, []).extend(r for r in ordinary(readings) if r not in out.get(i, []))
    return out
