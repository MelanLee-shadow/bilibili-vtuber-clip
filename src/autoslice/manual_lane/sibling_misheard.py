"""A mishearing settled in one sentence is settled, or raised, in every sentence that heard the same sound (行政 h1212).

Witness (the channel's request and the agent wrote 「不要吃panda」 from the text being read
out; the very next cue 40, whose recognisers heard 「就要吃就要吃胖啦」 / 「…胖的」, was adopted as heard, and the title
writer then quoted 「就要吃胖啦」.  Every writer of step 3 decides one sentence at a time (three agent passes, the vote,
entity_settle, name_consistency, noun_questions, read_aloud_copy, writing_canon, the review mend); name_consistency
looks at same-sound runs but only Han against Han, so a Latin reading never meets the Han mishearing it replaced.

Relation, from the clip's own evidence only (no word list):

- A settlement is a sentence whose decided text replaced a span of the recognisers' words: every nonempty reading of
  the sentence (BCUT, JianYing) has a replace at the same place of the decided text, the spans agree or are one
  syllable apart, and the span has a character that is not a function character (an ordinary 的/了 flips freely and
  proves nothing).
- A sibling is another sentence whose own readings carry that span (the same blurred sound, name_match.sound_key) and
  whose decided text, at that place, still has what a recogniser wrote (or a spelling one syllable off it) and does not
  carry the settled spelling.  It is adopted as heard, so the clip says one thing in one place and another in the next.
- The words are never changed here.  The sibling goes onto the ordinary doubt path as a spelling conflict (`vote_conflicts`
  -> `vote_pending`, the same one near_sound_terms uses): held, then the listening of step 9 decides the place by audio.
  Only the direction is recorded (维护者's standing rule: mishearings are decided per place, by the audio).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from . import doubt_policy, name_match, near_sound_terms
from .lane_rules import rules

if TYPE_CHECKING:
    from .doubt_policy import FinalDoubt

CueId = int | str | None
DOUBT_REASON = ("同片第{where}句把听到的「{heard}」定为「{written}」，本句同一个音的位置仍写「{kept}」，"
                "须复听裁决（不改字；每处按音频定，这里只记方向）")


@dataclass(frozen=True)
class Settlement:
    cue_id: CueId
    heard: tuple[str, ...]         # the recognisers' spans (keys), one per reading that has one
    written: str                   # what the decided text has there, as written (case kept)
    around: frozenset[tuple[str, str]] = frozenset()   # (the character before, the one after) each reading's span


@dataclass(frozen=True)
class Hit:
    cue_id: CueId                  # the sibling
    source: CueId                  # the sentence that settled the sound
    heard: str
    written: str                   # the settled spelling
    kept: str                      # what the sibling still writes at the place, as written

    def conflict(self) -> dict[str, object]:
        return {"candidates": [self.kept, self.written], "repeated": self.heard, "phonetic": "near"}


def _letters(text: str) -> tuple[str, list[int]]:
    """text_overlap.key(text) and, for each of its characters, the index it came from in `text`."""
    key, at = [], []
    for i, ch in enumerate(text):
        if ch.isalnum():
            for low in ch.lower():
                key.append(low)
                at.append(i)
    return "".join(key), at


def _han(text: str) -> bool:
    return bool(text) and all("一" <= c <= "鿿" for c in text)


def _near(a: str, b: str) -> bool:
    """The same sound, or the same length and one syllable off (two recognisers, one place)."""
    if a == b:
        return True
    if len(a) != len(b) or not (_han(a) and _han(b)):
        return False
    ka, kb = name_match.sound_key(a), name_match.sound_key(b)
    return ka is not None and kb is not None and sum(x != y for x, y in zip(ka, kb, strict=True)) <= 1


def _carries(span: str, window: str) -> bool:
    """`window` is `span` as a recogniser may write it: identical, or a Han run of the same blurred sound."""
    if span == window:
        return True
    if not (_han(span) and _han(window)) or len(span) != len(window):
        return False
    key = name_match.sound_key(span)
    return key is not None and key == name_match.sound_key(window)


def _table() -> set[str]:
    return near_sound_terms.table_terms()


def _same_place(s: Settlement, left: str, right: str, n: int) -> bool:
    """The sound recurs in the same place of speech: a span of three or more characters recurring is that by itself;
    a shorter one needs the word next to it (a character that is not a function character) to recur too, else two
    unrelated sentences sharing a two-character sound (没事了 / 小事了) would be one place."""
    return n >= 3 or any((left and left == a and left not in name_match.COMMON_CHARS)
                         or (right and right == b and right not in name_match.COMMON_CHARS) for a, b in s.around)


def _worth(span: str) -> bool:
    return any(c not in name_match.COMMON_CHARS for c in span)


def _decided(doubt: FinalDoubt) -> str:
    if doubt_policy.is_dropped(doubt) or doubt.get("state") not in {"KEEP", "ADOPT", "FIT_CONTEXT"}:
        return ""
    if doubt.get("state") != "KEEP" and str(doubt.get("final_text") or "").strip():
        return str(doubt["final_text"])
    return str(doubt.get("current") or "")


def _readings(doubt: FinalDoubt) -> list[str]:
    seen = {str(v) for v in (doubt.get("readings") or {}).values() if isinstance(v, str)}
    return [k for k in dict.fromkeys(_letters(v)[0] for v in sorted(seen)) if k]


def _replaces(reading: str, final: str) -> dict[tuple[int, int], tuple[str, int, int]]:
    """The replaces of `reading` into `final` whose span is word-sized: {(final lo, hi): (heard span, lo, hi)}."""
    cfg = rules("name_consistency")
    lo, hi = int(cfg["sibling_min_chars"]), int(cfg["sibling_max_chars"])
    out = {}
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, reading, final, autojunk=False).get_opcodes():
        if tag == "replace" and lo <= i2 - i1 <= hi and j2 - j1 <= hi and _worth(reading[i1:i2]):
            out[(j1, j2)] = (reading[i1:i2], i1, i2)
    return out


def settlements(doubts: Sequence[FinalDoubt]) -> list[Settlement]:
    """Every place where a sentence's decided text replaced what all its recognisers wrote."""
    found = []
    for d in doubts:
        if d.get("state") not in {"ADOPT", "FIT_CONTEXT"} or not str(d.get("final_text") or "").strip():
            continue
        text = _decided(d)
        final, at = _letters(text)
        readings = _readings(d)
        if not final or not readings:
            continue
        per = [_replaces(r, final) for r in readings]
        for place in per[0]:
            if all(place in p for p in per) and all(_near(per[0][place][0], p[place][0]) for p in per):
                lo, hi = place
                while hi - lo > 1 and final[lo] in name_match.COMMON_CHARS:      # a function character the diff took along
                    lo += 1
                while hi - lo > 1 and final[hi - 1] in name_match.COMMON_CHARS:
                    hi -= 1
                written = text[at[lo]:at[hi - 1] + 1]
                around = frozenset((r[i1 - 1:i1], r[i2:i2 + 1]) for r, p in zip(readings, per, strict=True)
                                   for _, i1, i2 in [p[place]])
                found.append(Settlement(d.get("cue_id"), tuple(dict.fromkeys(p[place][0] for p in per)), written, around))
    return found


def _kept(reading: str, final: str, lo: int, hi: int) -> tuple[int, int] | None:
    """The range of `final` that stands where reading[lo:hi] stood; None when the alignment has none."""
    pieces = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, reading, final, autojunk=False).get_opcodes():
        if tag != "insert" and i1 < hi and i2 > lo and j2 > j1:
            pieces.append((j1 + max(lo - i1, 0), j2 - max(i2 - hi, 0)) if tag == "equal" else (j1, j2))
    return (min(a for a, _ in pieces), max(b for _, b in pieces)) if pieces else None


def scan(doubts: Sequence[FinalDoubt]) -> list[Hit]:
    """The siblings of every settlement, one hit per (sentence, settlement).  Pure: no model, no network."""
    from .step3_evidence import REVIEWER_SOURCE

    if not rules("name_consistency")["sibling_enabled"]:
        return []
    sources = settlements(doubts)
    table = _table()
    hits = []
    for s in sources:
        written_key = _letters(s.written)[0]
        for d in doubts:
            if d.get("cue_id") == s.cue_id or d.get("source") == REVIEWER_SOURCE:
                continue
            text = _decided(d)
            final, at = _letters(text)
            if not final or written_key in final:
                continue
            where = _sibling_kept(d, s, final)
            if where:
                kept = text[at[where[0]]:at[where[1] - 1] + 1]
                if kept not in table:          # a spelling the proper-noun table writes is the table's, not a doubt
                    hits.append(Hit(d.get("cue_id"), s.cue_id, s.heard[0], s.written, kept))
    return hits


def _sibling_kept(doubt: FinalDoubt, s: Settlement, final: str) -> tuple[int, int] | None:
    """Where in `final` the sentence still writes the sound `s` settled elsewhere (the recogniser's own words or a
    spelling one syllable off them), or None."""
    for reading in _readings(doubt):
        for span in s.heard:
            n = len(span)
            for p in range(len(reading) - n + 1):
                if not _carries(span, reading[p:p + n]) or not _same_place(s, reading[p - 1:p], reading[p + n:p + n + 1], n):
                    continue
                where = _kept(reading, final, p, p + n)
                if where and any(_near(final[slice(*where)], w) for w in (span, reading[p:p + n])):
                    return where
    return None


def mark(doubts: Sequence[FinalDoubt]) -> list[Hit]:
    """Put each hit on its sentence's doubt as an ordinary spelling conflict and return the hits (see the module note).
    The doubts are changed in place and the words never are."""
    from .playbook_vote import mark_doubt

    by_cue = {d.get("cue_id"): d for d in doubts}
    hits = scan(doubts)
    for h in hits:
        doubt = by_cue[h.cue_id]
        doubt.setdefault("candidates", [])
        mark_doubt(doubt, {"vote_conflicts": [h.conflict()]},
                   why=DOUBT_REASON.format(where=h.source, heard=h.heard, written=h.written, kept=h.kept))
    return hits


__all__ = ["Hit", "Settlement", "mark", "scan", "settlements"]
