"""Runs that disagree and no reading can be trusted: the spot goes to audio (行政 h1212-split-vote-fix).

Witness (the channel's request / 「…胖达」 / 「…胖啦」, the vote kept
the lead's text, nothing held the sentence, and the review then flipped it twice without hearing it.  Several independent runs
writing different words at one place is the one fact that says "heard differently"; a run's own stated confidence does not
settle it.  The place is listened to again first; what listening cannot settle is decided from the clip's context, with the
reason written (维护者 U756: the line a reply answers is context); only what context cannot settle either stays held.  The vote
itself never changes a word.  A place is open for listening when

- no reading is written by more than half of the runs, or
- a reading has the majority but a run that wrote another reading there stated high confidence - only when the rule
  `split_vote.overruled` is on.  It is off: on the sentence ledger's 57 training runs (h1212-split-vote-fix, three
  repetitions) the listening it triggers corrected none of the 40 wrong sentences per repetition and broke two right ones.

The place becomes an ordinary spelling conflict (`vote_conflicts`, the path near_sound_terms and sibling_misheard use):
mark_doubt makes it `vote_pending`, doubt_policy.is_hold holds it, the post-review wide-window listening decides it and the
review cannot change it without audio (playbook_vote.protect_review_edits).  The words are never changed here: the
conflict is tagged `split_vote`, so the checks that settle a spelling from text (noun_settle, name_consistency) leave it alone.

Places are found on the runs' letters as the vote sees them (letters and digits only) with the lane's particles, case,
numerals and kana script set aside, as the sentence ledger counts true errors: a difference only in 了/的/啊 is not a place.
A spot whose readings sound the same is a spelling doubt that audio cannot decide (HOLD_RULE) and is not flagged.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any

from .lane_rules import rules

Row = dict[str, Any]
REASON = "多遍对同一处写法各执一词（{why}），不凭任何一遍的自报把握定字：先复听，复听定不出按语境定（写明依据），投票处不改字"
_NUMERALS = str.maketrans("〇零一二三四五六七八九", "00123456789")


def _kept(ch: str, particles: str) -> list[str]:
    """The letters one written character counts as (none for a mark, a space or a particle)."""
    from src.autoslice.text.romaji_kana import kana_as_hiragana

    return [c for c in kana_as_hiragana(unicodedata.normalize("NFKC", ch).casefold().translate(_NUMERALS))
            if unicodedata.category(c)[0] in "LN" and c not in particles]


def normalized(text: str) -> str:
    """A writing as the places compare it: letters and digits only, the lane's particles, case, numerals and kana script set
    aside.  The one definition of "the same reading" for whoever compares readings (answer_context's disagreement)."""
    particles = str(rules("split_vote")["particles"])
    return "".join(c for ch in text for c in _kept(ch, particles))


def _stream(rows: Sequence[Row], particles: str) -> tuple[str, list[int], list[tuple[int, int]], str]:
    """(normalised letters, where each sits in `raw`, each kept sentence's [start, end) in the letters, raw text)."""
    out: list[str] = []
    at: list[int] = []
    spans: list[tuple[int, int]] = []
    raw = ""
    for row in rows:
        if row["drop"]:
            continue
        text = str(row["final_text"])
        start = len(out)
        for i, ch in enumerate(text):
            for c in _kept(ch, particles):
                out.append(c)
                at.append(len(raw) + i)
        spans.append((start, len(out)))
        raw += text
    return "".join(out), at, spans, raw


def _mapper(ops: Sequence[tuple[str, int, int, int, int]]):
    def lo(p: int) -> int:
        for tag, i1, i2, j1, j2 in ops:
            if i1 <= p <= i2:
                return j1 + (p - i1) if tag == "equal" else (j1 if p == i1 else j2)
        return ops[-1][4] if ops else 0

    def hi(p: int) -> int:
        for tag, i1, i2, j1, j2 in reversed(ops):
            if i1 <= p <= i2:
                return j1 + (p - i1) if tag == "equal" else (j2 if p == i2 else j1)
        return ops[-1][4] if ops else 0
    return lo, hi


def _touched(spans: Sequence[tuple[int, int]], lo: int, hi: int) -> list[int]:
    """The sentences a place touches, as playbook_vote._count_agreement counts it (a place on a border counts for both)."""
    return [k for k, (a, b) in enumerate(spans) if a != b and ((a <= lo <= b) if lo == hi else (a < hi and lo < b))]


def _candidate(raw: str, at: Sequence[int], lo: int, hi: int) -> str:
    """The writing of letters [lo, hi) as the run wrote it, with the set-aside letters (particles) that follow it."""
    if hi <= lo:
        return ""
    end, kept = at[hi - 1] + 1, set(at)
    while end < len(raw) and end not in kept and unicodedata.category(raw[end])[0] in "LN":
        end += 1
    return raw[at[lo]:end]


def places(samples: Sequence[Sequence[Row]], lead: int) -> list[dict[str, Any]]:
    """Every place where the runs' letters differ, in the lead's coordinates, with the verdict:
    {lo, hi, owners (lead's kept-sentence indexes), candidates (one writing per distinct reading, lead's first),
     split (no majority), overruled (a majority exists but a run that was sure is in the minority)}."""
    particles = str(rules("split_vote")["particles"])
    cooked = [_stream(rows, particles) for rows in samples]
    text_l, _at, spans_l, _raw = cooked[lead]
    others = [n for n in range(len(samples)) if n != lead]
    ops = {n: SequenceMatcher(None, text_l, cooked[n][0], autojunk=False).get_opcodes() for n in others}
    diffs = sorted((i1, i2) for n in others for tag, i1, i2, _j1, _j2 in ops[n] if tag != "equal")
    merged: list[list[int]] = []
    for a, b in diffs:                         # spans that share a letter (or one insertion point) are one place
        if merged and (a < merged[-1][1] or (a == merged[-1][1] and merged[-1][0] == merged[-1][1])):
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    kept = [[r for r in rows if not r["drop"]] for rows in samples]
    out = []
    for lo, hi in merged:
        spot = {lead: (text_l[lo:hi], lo, hi)}
        for n in others:
            m_lo, m_hi = _mapper(ops[n])
            j1, j2 = m_lo(lo), m_hi(hi)
            spot[n] = (cooked[n][0][j1:j2], j1, j2)
        counts = Counter(v[0] for v in spot.values())
        top, top_n = counts.most_common(1)[0]
        majority = top if top_n * 2 > len(samples) else None
        overruled = bool(rules("split_vote")["overruled"]) and majority is not None and any(
            text != majority and (own := _touched(cooked[n][2], j1, j2))
            and all(str(kept[n][k].get("confidence") or "高") != "低" for k in own)
            for n, (text, j1, j2) in spot.items())
        if majority is not None and not overruled:
            continue
        pad = any(not text for text, _j1, _j2 in spot.values())    # a writing must not be empty: one letter of context
        shown: dict[str, str] = {}
        for n in [lead, *sorted(others, key=lambda n: -counts[spot[n][0]])]:
            text, j1, j2 = spot[n]
            if pad:
                j1, j2 = (j1 - 1, j2) if j1 else (j1, min(j2 + 1, len(cooked[n][0])))
            shown.setdefault(text, _candidate(cooked[n][3], cooked[n][1], j1, j2))
        out.append({"lo": lo, "hi": hi, "owners": _touched(spans_l, lo, hi), "candidates": [c for c in shown.values() if c],
                    "split": majority is None, "overruled": overruled, "runs": dict(counts)})
    return out


def conflict(candidates: Sequence[str], *, split: bool) -> dict[str, Any]:
    why = "无多数写法" if split else "多数写法与一遍高把握写法相左"
    return {"candidates": list(candidates), "phonetic": "near", "reason": REASON.format(why=why), "split_vote": True}


def needs_audio(c: Mapping[str, Any]) -> bool:
    """The one test of a flagged place: the ordinary doubt path holds it for listening (is_hold) - not a spelling doubt."""
    from .doubt_policy import is_hold

    return len(set(c["candidates"])) >= 2 and is_hold({"vote_pending": True, "vote_conflicts": [c]})   # type: ignore[arg-type]


def mark(rows: Sequence[Row], samples: Sequence[Sequence[Row]], lead: int) -> list[dict[str, Any]]:
    """Put each open place on the kept sentences of `rows` (the lead's, after the vote) as a vote conflict; returns the
    places flagged.  Only for three runs or more: that is what was measured (the sentence ledger has no two-run result), and
    with two completed runs "no majority" is every difference, a rule nobody has counted.  A place a name check already
    raised there (and that audio can decide) is not raised twice."""
    if not rules("split_vote")["enabled"] or len(samples) < 3:
        return []
    kept = [r for r in rows if not r["drop"]]
    flagged = []
    for spot in places(samples, lead):
        c = conflict(spot["candidates"], split=spot["split"])
        if not needs_audio(c):
            continue
        for k in spot["owners"]:
            known = kept[k].get("vote_conflicts") or []
            if not any(a in b or b in a for old in known if needs_audio(old) for a in old["candidates"] for b in c["candidates"]):
                kept[k].setdefault("vote_conflicts", []).append(dict(c))
        flagged.append({**{k: v for k, v in spot.items() if k != "owners"}, "ids": [kept[k]["id"] for k in spot["owners"]]})
    return flagged
