"""MAI 2.5 reports punctuation as an instant (duration 0).  The one rule for it, used by the word and phrase levels."""

from __future__ import annotations

from typing import Any, Mapping, MutableSequence, Sequence


def is_instant_punctuation(text: str, duration_ms: int) -> bool:
    """A zero-duration unit made only of punctuation; a spoken unit never is."""
    return duration_ms == 0 and bool(text.strip()) and not any(char.isalnum() for char in text)


def fold_instant_punctuation_phrase(
    raw: Mapping[str, Any],
    index: int,
    phrase_texts: MutableSequence[str],
    previous_rows: Sequence[Sequence[dict[str, Any]]],
    diagnostics: MutableSequence[dict[str, Any]] | None,
) -> bool:
    """True when `raw` is a phrase that is only an instant punctuation mark.  Such a phrase owns no segment: its text
    joins the previous row (dropped when there is none), still counts for the combinedPhrases check, and is recorded."""
    text, duration = raw.get("text"), raw.get("durationMilliseconds")
    if not (isinstance(text, str) and type(duration) is int and is_instant_punctuation(text, duration)):
        return False
    phrase_texts.append(text)
    for rows in previous_rows:
        if rows:
            rows[-1]["text"] += text
    if diagnostics is not None:
        diagnostics.append({"phrase_index": index, "reason_code": "MAI_INSTANT_PUNCTUATION_FOLDED"})
    return True
