"""The title and the cover words are one pair (design, 标题和封面字成对写).

A cover whose every line can be had by deleting characters from the title says nothing the title does not: the cover is
the title cut down, and the pair has no second half.  `cover_is_subset` is the deterministic check of that, made on the
whole cover (a clip whose two sides are each complete shares a core phrase between them, so one line inside the title is
no fault; every line inside it is).  After the attribution (「名字：」), the title's 【】 prefix and all punctuation are taken
off, and the writings of one proper name are brought to its canonical writing (writing_canon.canonical_form), the cover's
lines are compared with the title as subsequences.

A candidate that fails it is rewritten under the title step's existing rounds (`TITLE_MAX_REGEN`); a pair still inside
the title when the rounds are out is not sealed (`PAIR_COVER_SUBSET`, the same stop as a title no judge passed)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from src.autoslice.channel_envelope import parse_talk_title

from . import writing_canon

RULE = "cover_subset"
STOP = "PAIR_COVER_SUBSET"
REASON = ("封面字每一行都能从标题删字得到，封面没有说标题没说的那一半：标题和封面字是一对，各担一半"
          "（封面立话题、标题接回答，或各自把同一件事从两个角度说完整），最响的那句只放一边")
_ATTRIBUTION = re.compile(r"^\s*([^：:]{1,24})[：:]")


def _bare(text: str) -> str:
    """The characters that carry words: canonical writings, no punctuation, symbols or space, case folded."""
    return "".join(ch for ch in writing_canon.canonical_form(text).casefold()
                   if unicodedata.category(ch)[0] not in "PSZC")


def _without_attribution(line: str, names: Sequence[str]) -> str:
    found = _ATTRIBUTION.match(line)
    return line[found.end():] if found and found.group(1).strip() in names else line


def _inside(line: str, title: str) -> bool:
    rest = iter(title)
    return all(ch in rest for ch in line)      # `in` on an iterator consumes it up to the match: a subsequence test


def cover_is_subset(title: str, cover_lines: Sequence[str], names: Sequence[str]) -> bool:
    """Whether every cover line (after its speaker's name, punctuation and the spelling of proper names) is the title (after
    its 【】 prefix) with characters deleted.  A cover with nothing left to compare is not a subset."""
    envelope = parse_talk_title(title)
    body = _bare(envelope.body if envelope is not None else title)
    lines = [bare for line in cover_lines if (bare := _bare(_without_attribution(line, names)))]
    return bool(lines) and all(_inside(line, body) for line in lines)


def apply(cand: dict, cover_lines: Sequence[str], names: Sequence[str], *, owned: bool = False) -> None:
    """Fail the candidate's checks (title_checks' record) when the round's cover is inside its title.  A title that is
    not the writer's to rewrite (the owner picked the body: `owned`; an earlier acceptance carried into the round) is not
    failed for it."""
    if not (owned or cand.get("prior_accepted")) and cover_is_subset(str(cand["title"]), cover_lines, names):
        checks = cand["checks"]
        checks["ok"] = False
        checks["failed"].append(RULE)
        checks["reasons"].append(REASON)
        checks["score"] -= 1
