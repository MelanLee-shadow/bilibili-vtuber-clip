"""A near-sound spelling of an established term is a doubt, not a rewrite (行政 2010-06-08 裁定；U328 抽象修复).

Witness: one clip wrote 「幽默小轴」 and 「唱25时」 many times and, in two other sentences, 「幽默小丑」 and 「25首」.  Nothing
raised them: the multi-run vote (playbook_vote._name_conflict) only looks where the runs disagree, name_consistency groups
by the exact blurred sound (小丑 chou and 小轴 zhou are two groups), and its 2-5 Chinese-character scan never sees a term
that starts with a digit run.  Each wrong word was an ordinary word, so no reader of the sentence alone would stop at it.

Relation: for every clip, when a term is established in it, every other sentence that writes a NEAR-sound different
spelling of it (same length, all but one syllable sound-equal under name_match.sound_key, the differing syllable close)
and that spelling is another ordinary word, is a spelling doubt of that sentence.  It rides the doubt path the multi-run
vote already uses (`vote_conflicts` -> `vote_pending` -> hold -> the wide listening round of step 9 decides, and only a
high-confidence audio decision lifts it).  The words are never changed here: 41-semantic-repair 第11条 (no global
replacement), a pun stays when the listening says so.

- Established: the proper-noun table lists it and the clip writes it (any other sentence), or the clip writes the same
  string in at least `near_sound_min_cues` sentences and it is not itself an ordinary word at the differing syllable.
  Only the longest such string counts (one holding another with the same sentences).
- Near: the blurred sounds differ in one syllable, and that syllable is close: same blurred final and initials of one
  family (zh/ch/sh/z/c/s, j/q/x, b/p, d/t, g/k, f/h), or the same blurred initial and the same medial (shi/shou).  An
  exact blurred-sound variant is not here: name_consistency already groups it.
- Another word, not another spelling (REQUIREMENTS §6: a near-sound spelling of the same off-table name is correct): the
  variant's differing syllable lies inside a multi-character word of the system's ICU Chinese segmentation (小丑; the
  segmenter splits a name-like 小轴 into single characters), or the term starts with a digit run and the differing
  character is a measure word (25首).  A run of name-like characters, a variant the clip itself writes in
  `near_sound_min_cues` sentences, a table name of another row, and a function character are never raised.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from . import name_match
from .lane_rules import rules
from .syllable_confusion import split_syllable

if TYPE_CHECKING:
    from .doubt_policy import FinalDoubt

CueId = int | str | None
_RUN = re.compile(r"([0-9A-Za-z]*)([一-鿿]+)")
_DIGITS = re.compile(r"[0-9]+")
DOUBT_REASON = "同片写成「{term}」的位置，本句写成近音的另一个词「{written}」，须复听裁决（不改字，近音普通词可能就是她说的）"


@dataclass(frozen=True)
class Hit:
    cue_id: CueId
    written: str          # the spelling in the sentence
    term: str             # the established spelling it is one syllable off
    start: int
    end: int
    source: str           # "table" | "clip"
    term_cues: int        # sentences that write the term

    def conflict(self) -> dict[str, object]:
        return {"candidates": [self.written, self.term], "repeated": self.term, "occurrences": self.term_cues,
                "phonetic": "near"}


@dataclass(frozen=True)
class _Window:
    cue_id: CueId
    start: int
    end: int
    lead: str            # the digit/Latin run in front of the Chinese characters, lower case ("" for a plain run)
    han: str
    text: str            # as written, lead included
    key: tuple[str, ...]


def _windows(cue_id: CueId, text: str, lo: int, hi: int) -> list[_Window]:
    """Every plain run of lo..hi Chinese characters, and every run of 1..hi characters right after a digit/Latin run."""
    out = []
    for m in _RUN.finditer(text):
        lead, han, base = m.group(1), m.group(2), m.start(2)
        spans = [("", n, i) for n in range(lo, min(hi, len(han)) + 1) for i in range(len(han) - n + 1)]
        if lead:
            spans += [(lead, n, 0) for n in range(1, min(hi, len(han)) + 1)]
        for ld, n, i in spans:
            piece = han[i:i + n]
            key = name_match.sound_key(piece)
            if key is None or len(key) != n:
                continue
            start = m.start(1) if ld else base + i
            out.append(_Window(cue_id, start, base + i + n, ld.lower(), piece, text[start:base + i + n], key))
    return out


def _families(cfg_rows: Sequence[str]) -> dict[str, int]:
    return {ini: k for k, row in enumerate(cfg_rows) for ini in row.split()}


def _close(a: str, b: str, family: Mapping[str, int], *, same_initial: bool) -> bool:
    """Two different blurred syllables a speaker or a recogniser may put for one another: the same blurred final and
    initials of one family (zhou/chou).  `same_initial`: also the same initial and medial with another final (shi/shou),
    which only a closed slot (a measure word after a number) may use; between free syllables it matches too much."""
    sa, sb = split_syllable(a), split_syllable(b)
    if sa is None or sb is None or sa == sb:
        return False
    if (sa.medial, sa.rime) == (sb.medial, sb.rime):
        return sa.initial in family and family.get(sa.initial) == family.get(sb.initial)
    return same_initial and bool(sa.initial) and sa.initial == sb.initial and sa.medial == sb.medial


@lru_cache(maxsize=512)
def _cuts(text: str) -> list[int]:
    from .subtitle_shape import word_boundaries

    return sorted({0, len(text), *word_boundaries(text)})


def _ordinary_word_in(text: str, pos: int, start: int, end: int) -> bool:
    """True when the system's ICU Chinese segmentation puts character `pos` of `text` inside a word of two or more
    characters that lies wholly within [start, end) (the segmenter keeps 小丑 whole and cuts a name-like 小轴 into
    characters; a word that runs on outside the window, 星期三 for 星期, is no spelling of the term)."""
    cuts = _cuts(text)
    return any(a <= pos < b and b - a >= 2 and start <= a and b <= end for a, b in zip(cuts, cuts[1:], strict=False))


def table_terms() -> set[str]:
    """The proper-noun table's spellings that carry Chinese characters (name and aliases; a row's canonical form is one
    of them)."""
    out = {s for row in name_match.table_rows() for s in (row["name"], *row["aliases"])}
    return {s for s in out if re.fullmatch(r"[0-9A-Za-z]*[一-鿿]+", s)}


def scan(texts: Mapping[CueId, str], *, table: Collection[str] = (), min_cues: int | None = None) -> list[Hit]:
    """The near-sound spellings of established terms in `texts` ({cue id: decided text}), one hit per place, the longest
    term first where two overlap.  Pure: no model, no network."""
    cfg = rules("name_consistency")
    if not cfg["near_sound_enabled"]:
        return []
    need = int(min_cues if min_cues is not None else cfg["near_sound_min_cues"])
    longest = max([int(cfg["max_syllables"]), *(len(re.sub(r"[0-9A-Za-z]", "", s)) for s in table)])
    wins = [w for cue, text in texts.items() for w in _windows(cue, str(text), int(cfg["min_syllables"]), longest)]
    family = _families(cfg["near_sound_initial_families"])
    classifiers = set(cfg["near_sound_classifier_chars"])
    ident = lambda w: (w.lead, w.han)
    cues_of: dict[tuple[str, str], set[CueId]] = defaultdict(set)
    written: dict[tuple[str, str], list[_Window]] = defaultdict(list)
    for w in wins:
        cues_of[ident(w)].add(w.cue_id)
        written[ident(w)].append(w)
    terms: dict[tuple[str, str], str] = {          # established (lead, han) -> "clip" | "table"
        k: "clip" for k, cues in cues_of.items()
        if len(cues) >= need and (k[0] or not (name_match._is_common_word_span(k[1]) or len(set(k[1])) == 1))}
    for spelling in table:
        m = _RUN.fullmatch(spelling)
        if m and (m.group(1).lower(), m.group(2)) in written:
            terms[(m.group(1).lower(), m.group(2))] = "table"
    for k in [k for k, src in terms.items() if src == "clip" and any(
            o != k and k[1] in o[1] and k[0] in ("", o[0]) and cues_of[o] == cues_of[k] for o in terms)]:
        del terms[k]          # only the longest string of one stretch: 幽默小轴, not 默小轴 or 幽默小
    index: dict[tuple[str, int, tuple[str | None, ...]], list[_Window]] = defaultdict(list)
    for w in wins:
        for i in range(len(w.key)):
            index[(w.lead, len(w.key), (*w.key[:i], None, *w.key[i + 1:]))].append(w)
    table_set = set(table)
    found: list[Hit] = []
    for (lead, han), source in terms.items():
        tkey = name_match.sound_key(han)
        term_text = written[(lead, han)][0].text
        for i in range(len(han)):
            if han[i] in name_match.COMMON_CHARS:
                continue
            term_is_word = source == "clip" and not lead and any(
                _ordinary_word_in(str(texts[o.cue_id]), o.end - len(han) + i, o.start, o.end) for o in written[(lead, han)])
            if term_is_word:
                continue            # the term is itself an ordinary word there: repetition proves nothing
            for w in index.get((lead, len(han), (*tkey[:i], None, *tkey[i + 1:])), ()):
                measure = bool(_DIGITS.fullmatch(lead)) and w.han[i] in classifiers
                if w.han == han or w.key[i] == tkey[i] or not _close(tkey[i], w.key[i], family, same_initial=measure):
                    continue
                if w.han[i] in name_match.COMMON_CHARS or w.text in table_set or len(cues_of[ident(w)]) >= need:
                    continue            # a function character, a name of another row, a spelling the clip keeps writing
                if any(o.cue_id == w.cue_id and not (w.end <= o.start or w.start >= o.end) for o in written[(lead, han)]):
                    continue
                if not (measure or _ordinary_word_in(str(texts[w.cue_id]), w.end - len(han) + i, w.start, w.end)):
                    continue
                found.append(Hit(w.cue_id, w.text, term_text, w.start, w.end, source, len(cues_of[(lead, han)])))
    found.sort(key=lambda h: (str(h.cue_id).zfill(8), h.start, -len(h.term)))
    kept: list[Hit] = []
    for h in found:
        if kept and kept[-1].cue_id == h.cue_id and h.start < kept[-1].end and h.end > kept[-1].start:
            continue
        kept.append(h)
    return kept


def mark(doubts: Sequence[FinalDoubt]) -> list[Hit]:
    """Put each hit on its sentence's doubt as an ordinary spelling conflict (see the module note) and return the hits.
    The doubts are changed in place and the words never are; a sentence 维护者 listened to is his final reading and is
    only ever a witness of the term."""
    from .name_consistency import decided_text
    from .playbook_vote import mark_doubt
    from .step3_evidence import REVIEWER_SOURCE

    texts = {d.get("cue_id"): decided_text(d) for d in doubts if decided_text(d)}
    by_cue = {d.get("cue_id"): d for d in doubts if d.get("source") != REVIEWER_SOURCE}
    hits = [h for h in scan(texts, table=table_terms()) if h.cue_id in by_cue]
    for h in hits:
        doubt = by_cue[h.cue_id]
        doubt.setdefault("candidates", [])
        mark_doubt(doubt, {"vote_conflicts": [h.conflict()]},
                   why=DOUBT_REASON.format(term=h.term, written=h.written))
    return hits
