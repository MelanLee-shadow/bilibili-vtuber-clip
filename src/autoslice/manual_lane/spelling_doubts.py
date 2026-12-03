"""Shared distinction between same-sounding spellings and audio questions."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from . import name_match, text_overlap


def same_pronunciation(texts: Sequence[str]) -> bool:
    """At least two distinct writings, with every syllable and available tone the same.

    Punctuation is immaterial; non-Han letters and digits must agree at the same
    positions. Unknown pinyin is not evidence of sameness. The pinyin library's
    phrase reading is a lexical estimate, not an observation of this utterance.
    """
    words = [text_overlap.key(t) for t in texts]
    if len(set(words)) < 2 or not words[0] or any(len(t) != len(words[0]) for t in words):
        return False
    for chars in zip(*words, strict=True):
        if not all("一" <= c <= "鿿" for c in chars) and len(set(chars)) != 1:
            return False
    raw = [name_match.raw_pinyin(t) for t in words]
    if not raw[0] or any(p != raw[0] for p in raw[1:]):
        return False
    from pypinyin import Style, lazy_pinyin

    tones = [tuple(lazy_pinyin("".join(c for c in word if "一" <= c <= "鿿"),
                               style=Style.TONE3, neutral_tone_with_five=True)) for word in words]
    return all(re.fullmatch(r"[a-züv]+[1-5]", token) for p in tones for token in p) and all(
        p == tones[0] for p in tones[1:])


def candidate_texts(row: Mapping[str, Any]) -> list[str]:
    values = [*(row.get("candidates") or []), *(row.get("alternatives") or [])]
    texts = [v.get("text") if isinstance(v, Mapping) else v for v in values]
    return [t for t in texts if isinstance(t, str) and t.strip()]


def vote_is_homophone(row: Mapping[str, Any]) -> bool:
    conflicts = row.get("vote_conflicts") or []
    if conflicts:
        return all(isinstance(c, Mapping) and same_pronunciation(c.get("candidates") or []) for c in conflicts)
    return same_pronunciation(candidate_texts(row))


def vote_needs_audio(row: Mapping[str, Any]) -> bool:
    return bool(row.get("vote_pending")) and not vote_is_homophone(row)


def is_homophone(row: Mapping[str, Any]) -> bool:
    """A pure spelling doubt, not a mixed doubt that also has a different sound."""
    conflicts = row.get("vote_conflicts") or []
    if conflicts:
        if not vote_is_homophone(row):
            return False
        # Vote fragments are shorter than sentence readings and must not be
        # treated as whole-sentence candidates. Other readings may add a real
        # independent sound difference, which must keep its ordinary hold.
        fragments = {t for c in conflicts for t in c.get("candidates") or []}
        ordinary = [c.get("text", "") for c in row.get("candidates") or []
                    if isinstance(c, Mapping) and c.get("source") != "multi_run" and c.get("text") not in fragments]
        ordinary += [t for t in (row.get("readings") or {}).values() if isinstance(t, str) and t]
        ordinary += [str(row.get("final_text") or row.get("current") or "")]
        ordinary = list(dict.fromkeys(text_overlap.key(t) for t in ordinary if t))
        return len(ordinary) < 2 or same_pronunciation(ordinary)
    texts = candidate_texts(row)
    texts.extend(t for t in (row.get("readings") or {}).values() if isinstance(t, str) and t)
    chosen = str(row.get("final_text") or row.get("current") or "")
    if chosen and chosen not in texts:
        texts.append(chosen)
    return same_pronunciation(texts)


def is_explicit_homophone(row: Mapping[str, Any]) -> bool:
    """An unsuspicious row is not promoted into a new doubt merely by a spelling difference."""
    explicit = (row.get("source") not in {"NOT_SUSPICIOUS", "FILLER_KEPT"} or bool(row.get("vote_conflicts"))
                or bool(row.get("vote_pending")) or row.get("confidence") == "低" or row.get("state") == "UNRESOLVED")
    return explicit and is_homophone(row)


def add_review_candidates(row: dict[str, Any], hold: Mapping[str, Any]) -> None:
    """Keep the reviewer's complete candidate sentences, when it supplied them."""
    texts = hold.get("candidates")
    if not isinstance(texts, list) or len(texts) < 2 or not all(isinstance(t, str) and t.strip() for t in texts):
        return
    row["candidates"] = [*row.get("candidates", []),
                         *({"text": t, "source": "review", "sources": ["review"]} for t in texts)]


def reviewed_cues(edited: Mapping[int, Mapping[str, Any]], track: Sequence[Mapping[str, Any]],
                  current: tuple[Sequence[Mapping[str, Any]], Mapping[str, Sequence[int]]]) -> set[int]:
    """Only a review's same-sound text change on an exclusively spelling doubt can reuse its verdict."""
    doubts, numbers = current
    out = set()
    for number, cue in edited.items():
        related = [d for d in doubts if number in numbers.get(str(d["id"]), ())]
        if (related and all(is_homophone(d) for d in related)
                and same_pronunciation([str(track[number - 1]["text"]), str(cue["text"])])):
            out.add(number)
    return out
