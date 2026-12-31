"""Reading two texts against each other by sound: the one definition step 4's added lines (added_lines.py) and the
scoring of who says each line (scripts/speaker_score.py: judge_on's holds, subtitled, the per-track judge_window) both
use.  A text is sounded letter by letter (one sound per Han character, blurred pinyin so 禁止 and 镜子 read alike; one per
Latin word; a number written in digits as it is said, 0.2 as 零点二; a Han numeral as its digit); what is looked for is its content sounds (fillers out, a stutter
kept once, or as written); it is found in a run of sounds when its sounds turn up there in order, counting only runs of
two sounds or more (a lone sound found here and there is chance).  share: the part of its sounds so found."""

from __future__ import annotations

import re
from collections.abc import Sequence
from difflib import SequenceMatcher

from ..subtitle_validation import _CJK_SINGLE_STANDALONE_UTTERANCES
from . import content_compare, name_match
from .doubt_policy import FILLERS

NOTE = re.compile(r"[（(][^（）()]*[）)]")
_INTERJECTIONS = _CJK_SINGLE_STANDALONE_UTTERANCES - {"有"}  # 有 is an answer
_TOKEN = re.compile(r"[一-鿿]+|[A-Za-z]+|[0-9]")
_NUMBER = re.compile(r"([0-9]+)(?:\.([0-9]+))?(%?)")
_THOUSANDS = re.compile(r"(?<=[0-9]),(?=[0-9]{3}(?![0-9]))")     # 1,000: one number (一千), not 1 and 000
_HAN = "零一二三四五六七八九"
_UNITS = ((10**8, "亿"), (10**4, "万"), (1000, "千"), (100, "百"), (10, "十"))


def no_words(text: str) -> bool:
    """A standalone interjection, laughter or stage direction needs neither a new subtitle nor a score.
    Keep every meaningful answer even when surrounded by such sounds."""
    from .normalize import contentless

    return contentless("".join(ch for ch in NOTE.sub("", text) if ch not in _INTERJECTIONS))


def _integer(n: int, top: bool = True) -> str:
    """n said by place value: 十五, 一百一十, 一百零五, 十万 (2026 as 二千零二十六: 二 and 两 sound alike, content_compare)."""
    if n < 10:
        return _HAN[n]
    size, unit = next(u for u in _UNITS if n >= u[0])
    head, rest = divmod(n, size)
    said = ("" if size == 10 and head == 1 and top else _integer(head, top)) + unit
    return said + ("零" if 0 < rest < size // 10 else "") + (_integer(rest, False) if rest else "")


def _said(m: re.Match[str]) -> str:
    """A number written in digits as it is said: by place value (a leading zero, or longer than nine digits: digit by
    digit, 007, a phone number), the decimals after 点 digit by digit, a percent as 百分之."""
    whole, frac, pct = m.groups()
    said = "".join(_HAN[int(d)] for d in whole) if len(whole) > 1 and (whole[0] == "0" or len(whole) > 9) else _integer(int(whole))
    said += "点" + "".join(_HAN[int(d)] for d in frac) if frac is not None else ""
    return "百分之" + said if pct else said


def _sounded(text: str) -> list[tuple[str, str]]:
    """(letter, sound) of a text: one per Han character (name_match.sound_key: blurred pinyin, so 禁止 and 镜子 read
    alike), one per Latin word (lower-cased and blurred alike: 「zuan shi」 is 钻石); a number in digits as it is said
    (_said: 0.2 is 零点二, so the two compare; 1,000 is 一千); a Han numeral sounds as its digit (content_compare's one spelling: 一 and
    1 alike); bracketed notes （笑） and punctuation dropped."""
    out: list[tuple[str, str]] = []
    for tok in _TOKEN.findall(_NUMBER.sub(_said, _THOUSANDS.sub("", NOTE.sub("", text)))):
        if tok.isascii() and tok.isalpha():
            out.append((tok, name_match._blur(tok.lower())))
        elif tok.isdigit():
            out.append((tok, tok))
        else:
            key = name_match.sound_key(tok) or tuple(tok)
            out += [(ch, content_compare._DIGIT_OF.get(ch, s)) for ch, s in zip(tok, key, strict=True)]
    return out


def sounds(text: str) -> list[str]:
    return [s for _, s in _sounded(text)]


def _content(text: str) -> list[str]:
    """sounds without the fillers (FILLERS), as judge counts letters (a text of fillers only: all of them)."""
    both = _sounded(text)
    return [s for ch, s in both if ch not in FILLERS] or [s for _, s in both]


def content_sounds(text: str) -> list[str]:
    """_content with a run said several times in a row kept once (content_compare.collapse_repeats: 「因为，因为，因为，
    因为，确实」 is 因为确实; a subtitle writes a stutter once).  What is looked for; what it is looked for in keeps
    every sound."""
    kept = _content(text)
    code = {s: chr(0xE000 + i) for i, s in enumerate(dict.fromkeys(kept))}      # one letter per sound, to collapse on
    back = {c: s for s, c in code.items()}
    return [back[c] for c in content_compare.collapse_repeats("".join(code[s] for s in kept))]


def looked_for(text: str) -> list[list[str]]:
    """The ways a text is looked for, either of which counts: its content_sounds, and its content sounds as written
    when that differs (a doubled word is not always a stutter: 「就重、重过刚刚那一关吗」 kept once loses 刚刚 against a
    subtitle 「就重重过刚刚那一关了」, and half its sounds are then found, not more).  On the replay lines of
    the four collabs (scratchpad s20tracks/replay/lines) the second way changes no verdict of judge_window."""
    once, written = content_sounds(text), _content(text)
    return [once] if once == written else [once, written]


def matched(part: Sequence[str], whole: Sequence[str]) -> int:
    """Sounds of `part` found in `whole`, in order (difflib's matching blocks, as judge matches letters), counting only
    runs of two sounds or more (one, for a one-sound part): a lone sound found here and there is chance (禁止 is not in
    今天直播 though jin and zi are; text_overlap.shared's min_run)."""
    least = min(2, len(part))
    return sum(m.size for m in SequenceMatcher(None, list(part), list(whole), autojunk=False).get_matching_blocks() if m.size >= least)


def present(found: int, n: int) -> bool:
    """More than half the sounds found: one sound of a two-sound word is chance (虐恋 / 念念 share 恋 / 念 by sound)."""
    return 2 * found > n


def share(text: str, whole: Sequence[str]) -> float:
    """The part of `text`'s sounds (looked_for: the better of its ways) found in `whole` (matched); 0 for a text with no
    sound.  present(found, n) is share > 1/2."""
    return max((matched(mine, whole) / len(mine) for mine in looked_for(text) if mine), default=0.0)
