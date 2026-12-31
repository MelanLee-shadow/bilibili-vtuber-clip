"""Several independent runs of the subtitle agent, one text (维护者).

Measured on the deployed lane: the same version on the same clip writes 3-16 different characters from run to run, and
of 75 places some run got wrong 55 were right in another run - a single run is partly luck.  The runs cut the clip
into sentences differently, so they are compared as whole texts, letter by letter (punctuation and spaces aside).
The lead keeps its sentences and times. Patches preserve paired fragments; supported name conflicts go to review,
with different-sounding alternatives held for listening. Local name tables and pinyin supply the evidence.
"""

from __future__ import annotations

import copy
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence, Set
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .doubt_policy import DecisionView

Row = dict[str, Any]
MAX_PATCH = 12      # a longer difference is a sentence one run kept and another dropped, not a wording: left to the lead
PAIRS = {"“": "”", "‘": "’", "「": "」", "『": "』", "《": "》", "〈": "〉", "（": "）", "【": "】",
         "〔": "〕", "〖": "〗", "〘": "〙", "〚": "〛", "(": ")", "[": "]", "{": "}", "｛": "｝", '"': '"', "'": "'"}


def letters(text: str) -> tuple[str, list[int]]:
    """The letters and digits of `text` (what is said) and where each sits in `text`."""
    keep = [(ch, i) for i, ch in enumerate(text) if unicodedata.category(ch)[0] in "LN"]
    return "".join(ch for ch, _i in keep), [i for _ch, i in keep]


def spoken(rows: Sequence[Row]) -> str:
    return "".join(letters(str(r["final_text"]))[0] for r in rows if not r["drop"])


def _replace(text: str, start: int, end: int, new: str) -> str | None:
    """`text` with its letters [start, end) replaced by `new` (punctuation inside the stretch goes with it).  Letters
    taken off the start of the sentence take the punctuation after them too: 「嗯，怎么样」 less 「嗯」 is 「怎么样」, not
    「，怎么样」 (a line opening with punctuation is refused on release)."""
    said, where = letters(text)
    if not 0 <= start <= end <= len(said):
        return None
    a = where[start] if start < len(said) else len(text)
    b = where[end - 1] + 1 if end > start else a
    if start == 0 and end > 0 and not new and end < len(said):
        a, b = 0, where[end]
    return text[:a] + new + text[b:]


def _paired_fragments(text: str) -> list[str] | None:
    """The complete nested paired fragments, in order, or None for mismatched punctuation."""
    stack: list[tuple[str, int]] = []
    fragments: list[tuple[int, str]] = []
    closes = set(PAIRS.values())
    for i, ch in enumerate(text):
        if ch == "'" and i and text[i - 1].isascii() and text[i - 1].isalnum():
            if (i + 1 < len(text) and text[i + 1].isascii() and text[i + 1].isalnum()) or not (stack and stack[-1][0] == "'"):
                continue  # English contractions and possessives are apostrophes, not paired quotes
        if stack and ch == stack[-1][0]:
            _close, start = stack.pop()
            fragments.append((start, text[start:i + 1]))
        elif ch in PAIRS:
            stack.append((PAIRS[ch], i))
        elif ch in closes:
            return None
    return [fragment for _start, fragment in sorted(fragments)] if not stack else None


def _near_name(a: str, b: str) -> bool:
    """Compare equal-length names with the lane's sound keys or one same-rime syllable."""
    from . import name_match
    from .syllable_confusion import split_syllable

    first, second = name_match.raw_pinyin(a), name_match.raw_pinyin(b)
    if not first or not second or len(first) != len(second) or any(split_syllable(s) is None for s in (*first, *second)):
        return False
    if name_match.sound_key(a) == name_match.sound_key(b):
        return True
    different = [(x, y) for x, y in zip(first, second, strict=True) if x != y]
    if len(different) != 1:
        return False
    left, right = (split_syllable(s) for s in different[0])
    return bool(left and right and (left.medial, left.rime) == (right.medial, right.rime))


def _known_names() -> set[str]:
    """Existing person, roster, shared-name and canonical spelling surfaces, including CP names."""
    from . import name_match, step3_text_classes

    return {surface for name, aliases in name_match.entries() for surface in (name, *aliases)} | {
        row["canonical"] for row in step3_text_classes.spelling_rows()}


def _ordinary_variants(a: str, b: str, start: int, end: int) -> bool:
    """A common-word subspan containing the disagreement prevents padded phrases hiding dictionary words."""
    from .name_match import phrase_words

    words = phrase_words()
    return any(a[left:right] in words and b[left:right] in words
               for left in range(start + 1) for right in range(max(end, left + 2), len(a) + 1))


def _name_conflict(texts: Sequence[str], contexts: Sequence[Sequence[str]], starts: Sequence[int],
                   start: int, end: int, new: str, witnesses: Sequence[tuple[str, list[int], int, int]], names: set[str]
                   ) -> tuple[Row, set[int], tuple[int, int]] | None:
    """Find a near-name replacement repeated in other cues; unknown names need stronger clip recurrence."""
    from . import doubt_policy, name_match, spelling_doubts

    text = "".join(texts)
    said, where = letters(text)
    old = said[start:end]
    if not old or len(old) != len(new) or old == new:
        return None  # no insertion/deletion, including a dropped syllable
    common_chars = name_match.COMMON_CHARS | frozenset(doubt_policy.FILLERS + "嘛")
    changed = [(a, b) for a, b in zip(old, new, strict=True) if a != b]
    if not changed or all(a in common_chars and b in common_chars for a, b in changed):
        return None
    for width in range(5, 1, -1):
        for left in range(max(0, end - width), min(start, len(said) - width) + 1):
            right = left + width
            original = said[left:right]
            if not all("\u3400" <= ch <= "\u9fff" for ch in original + new):
                continue
            if text[where[left]:where[right - 1] + 1] != original:
                continue                 # not a contiguous phrase in the source text
            alternative = said[left:start] + new + said[end:right]
            if (original not in names and alternative not in names
                    and ((left < start and original[0] in common_chars)
                         or (end < right and original[-1] in common_chars))):
                continue  # don't extend a word with adjacent common particles to make it look like a name
            if _ordinary_variants(original, alternative, start - left, end - left):
                continue
            # The full alternative must occur at this alignment in a run, not be a splice of two disagreements.
            if not any(a >= 0 and b <= len(positions) and a < b and raw[positions[a]:positions[b - 1] + 1] == alternative
                       for raw, positions, j1, j2 in witnesses
                       for a, b in [(j1 - (start - left), j2 + (right - end))]):
                continue
            owners = {i for i, pos in enumerate(starts) if pos < right and left < pos + len(letters(texts[i])[0])}
            for source in contexts:
                counts = [sum(other.count(term) for i, other in enumerate(source) if i not in owners)
                          for term in (original, alternative)]
                for repeated, count in zip((original, alternative), counts, strict=True):
                    other_cues = sum(repeated in other for i, other in enumerate(source) if i not in owners)
                    known = repeated in names
                    if (count < (2 if known else 5) or (not known and other_cues < 3)
                            or (not known and name_match._is_common_word_span(repeated))):
                        continue
                    if _near_name(original, alternative):
                        conflict = {"candidates": [original, alternative], "repeated": repeated, "occurrences": count,
                                    "phonetic": "same" if spelling_doubts.same_pronunciation([original, alternative]) else "near"}
                        return conflict, owners, (left, right)
    return None


def _high_prior_noun_tie(texts: Sequence[str], starts: Sequence[int], start: int, end: int, new: str,
                         witnesses: Sequence[tuple[str, list[int], int, int]], names: set[str]
                         ) -> tuple[Row, set[int], tuple[int, int]] | None:
    """In a 1:1:1 tie, when a single high-confidence run wrote an established multi-char proper noun from `names`
    (Latin/mixed or non-common CJK) while the lead wrote non-noun words, flag it as a high-prior vote conflict so
    listening & review verify it instead of silently discarding it."""
    from . import name_match, spelling_doubts

    text = "".join(texts)
    said, where = letters(text)
    if not new or start >= len(said):
        return None
    norm_names = {letters(n)[0]: n for n in names if len(letters(n)[0]) >= 2}
    for pad_l in range(0, 4):
        for pad_r in range(0, 4):
            left, right = start - pad_l, end + pad_r
            if left < 0 or right > len(said) or right <= left:
                continue
            original = said[left:right]
            alternative = said[left:start] + new + said[end:right]
            if len(alternative) < 2 or len(alternative) > 8 or alternative == original:
                continue
            if alternative not in norm_names or original in norm_names:
                continue
            canon_alt = norm_names[alternative]
            if all("\u3400" <= ch <= "\u9fff" for ch in canon_alt) and name_match._is_common_word_span(canon_alt):
                continue
            if not any(a >= 0 and b <= len(positions) and a < b and letters(raw[positions[a]:positions[b - 1] + 1])[0] == alternative
                       for raw, positions, j1, j2 in witnesses
                       for a, b in [(j1 - pad_l, j2 + pad_r)]):
                continue
            owners = {i for i, pos in enumerate(starts) if pos < right and left < pos + len(letters(texts[i])[0])}
            if not owners:
                continue
            orig_raw = text[where[left]:where[min(right - 1, len(where) - 1)] + 1] if left < len(where) else original
            phon = "same" if spelling_doubts.same_pronunciation([orig_raw, canon_alt]) else "near"
            return ({"candidates": [orig_raw, canon_alt], "high_prior": canon_alt, "phonetic": phon},
                    owners, (left, right))
    return None


def union_noun_questions(rows: list[Row], samples: Sequence[Sequence[Row]]) -> None:
    """Every run's `noun_questions` on the rows of the result, unioned (deduplicated by place - the row id - and the
    spelling).  The questions are not votes: a run whose wording lost the vote may still have heard a noun the others
    did not, and the settlement at the end of step 3 decides.  A question whose spelling does not stand in the row's final
    text is that run's hearing of a place the final text spells otherwise (154540: 小琳琳 and 小何琳娜 beside the final
    小琳; noun measurement): it is never dropped silently.  With exactly one standing question of its kind on
    the row it is that question's place - its spelling joins `candidates` and its `affects_meaning` counts; otherwise it
    stays as it was, and noun_settle.collect lists it among the rejected questions (not a quote of the sentence)."""
    for row in rows:
        final = str(row.get("final_text"))
        merged: dict[str, Any] = {}
        for q in [*(row.get("noun_questions") or []), *(q for sample in samples for other in sample
                                                        if other.get("id") == row.get("id") for q in other.get("noun_questions") or [])]:
            merged.setdefault(str(q.get("text") if isinstance(q, dict) else q), q)
        standing = {t: dict(q) for t, q in merged.items() if isinstance(q, dict) and t in final}
        loose = []
        for text, q in merged.items():
            if text in standing:
                continue
            hosts = [h for h in standing.values() if isinstance(q, dict) and h.get("kind") == q.get("kind")]
            if len(hosts) != 1:
                loose.append(q)
                continue
            hosts[0]["candidates"] = list(dict.fromkeys([*(hosts[0].get("candidates") or []), text]))
            hosts[0]["affects_meaning"] = hosts[0].get("affects_meaning") is True or q.get("affects_meaning") is True
        if merged:
            row["noun_questions"] = [*standing.values(), *loose]
            if row.get("drop"):
                continue



            from . import spelling_doubts
            for sq in standing.values():
                qtxt = str(sq.get("text") or "").strip()
                if not qtxt:
                    continue
                cands = [str(c).strip() for c in (sq.get("candidates") or ()) if str(c).strip() and str(c).strip() != qtxt]
                if cands:
                    all_forms = [qtxt, *cands]
                    phon = "same" if spelling_doubts.same_pronunciation(all_forms) else "near"
                    conflict = {"candidates": all_forms, "phonetic": phon, "from_noun_question": True}
                    if conflict not in (row.get("vote_conflicts") or ()):
                        row.setdefault("vote_conflicts", []).append(conflict)
                if sq.get("affects_meaning") is True and cands:
                    if not row.get("affects_meaning") or row.get("confidence") != "低":
                        row["noun_forced_meaning"] = True
                    row["confidence"] = "低"
                    row["affects_meaning"] = True


def mark_doubt(doubt: Row, row: Mapping[str, Any], *, why: str = "") -> Row:
    """Carry vote conflicts into the existing doubt, without turning repetitions into independent votes.  A conflict the
    doubt already has is not added twice; `why` is the reason line of a conflict that did not come from the runs' votes
    (near_sound_terms)."""
    from . import spelling_doubts

    known = doubt.get("vote_conflicts") or []
    fresh = [c for c in row.get("vote_conflicts") or [] if c not in known]
    if not fresh:
        return doubt
    doubt["vote_conflicts"] = copy.deepcopy([*known, *fresh])
    pending = not spelling_doubts.vote_is_homophone(doubt)
    if pending:
        doubt["vote_pending"] = True
    else:
        doubt.pop("vote_pending", None)
    for term in dict.fromkeys(term for conflict in fresh for term in conflict["candidates"]):
        doubt["candidates"].append({"text": term, "source": "multi_run", "sources": ["multi_run"]})
    priors = [str(c["high_prior"]) for c in fresh if c.get("high_prior")]
    prior_note = f"（其中高把握专名候选：「{'、'.join(dict.fromkeys(priors))}」，须结合重听核实）" if priors else ""
    own = "；".join(dict.fromkeys(str(c["reason"]) for c in fresh if c.get("reason")))   # a conflict that says why (split_vote)
    doubt["reasons"] = [*doubt.get("reasons", []), (why or own or ("多遍写法与专名近音分歧，须复听裁决" if pending
                        else "多遍同音写法分歧，按规范写法、念读原文和全片上下文裁决")) + prior_note]
    return doubt


def carry_conflicts(lead: Sequence[Row], merged: Sequence[Row]) -> list[Row]:
    """The layout fallback restores the lead's words, but must not discard newly discovered doubts."""
    conflicts = {r["id"]: r["vote_conflicts"] for r in merged if r.get("vote_conflicts")}
    result = copy.deepcopy(list(lead))
    for row in result:
        if row["id"] in conflicts:
            row["vote_conflicts"] = copy.deepcopy(conflicts[row["id"]])
    return result


def protect_review_edits(edited: dict, current: tuple, audio_ids: Set[str], skipped: list[str],
                         decisions: object = None, heard: Set[str] = frozenset()) -> set[str]:
    """Protect different-sounding conflicts and ambiguous legacy IDs from unbound review edits; and the words of a doubt
    the review closes with high confidence before it was heard (`unheard_closings`): the decision and the words go
    together, so neither is written (the doubt stays held for the wide window).  Returns the doubt IDs whose subtitle
    edits were blocked."""
    from .spelling_doubts import vote_needs_audio

    doubts, numbers = current
    unheard_closing = unheard_closings(decisions, doubts, heard)
    blocked: set[str] = set()
    for doubt in doubts:
        did = str(doubt["id"])
        ambiguous = bool(doubt.get("vote_pending")) and sum(str(d["id"]) == did for d in doubts) != 1
        unheard = did in unheard_closing
        if ambiguous or unheard or (vote_needs_audio(doubt) and did not in audio_ids):
            for number in numbers.get(str(doubt["id"]), []):
                if edited.pop(number, None) is not None:
                    blocked.add(did)
                    skipped.append(f"subtitle fix {number} " + (
                        "has an ambiguous vote conflict ID " if ambiguous else
                        "awaits wide-window listening, the review closes it with high confidence unheard " if unheard
                        else "awaits audio for vote conflict ") + did)
    return blocked


def audio_decisions(review: Mapping[str, Any], audio_ids: Set[str]) -> set[str]:
    """A text edit needs both a window with audio evidence and an unambiguous high-confidence decision."""
    decisions = review.get("doubt_decisions")
    if not isinstance(decisions, list):
        return set()
    ids = [d.get("id") for d in decisions if isinstance(d, dict)]
    return {d["id"] for d in decisions if isinstance(d, dict) and isinstance(d.get("id"), str) and d["id"] in audio_ids
            and ids.count(d["id"]) == 1 and d.get("confidence") == "高"
            and type(d.get("affects_meaning")) is bool and isinstance(d.get("reason"), str) and d["reason"].strip()}


def closes_unheard(row: Row, did: str, confidence: str, audio_ids: Set[str]) -> bool:
    """The review closes with high confidence a doubt that step 3 left held, that is not a pure spelling doubt, before the
    wide window has heard it (not in `audio_ids`).  The one predicate of the decision and of the words that go with it."""
    from .doubt_policy import needs_listening

    return confidence == "高" and did not in audio_ids and needs_listening(row)


def unheard_closings(decisions: object, doubts: Sequence[Row], audio_ids: Set[str]) -> set[str]:
    """The doubt ids the review's answer closes with high confidence unheard (`closes_unheard`), for `protect_review_edits`."""
    if not isinstance(decisions, list):
        return set()
    high = {d["id"] for d in decisions if isinstance(d, dict) and isinstance(d.get("id"), str) and d.get("confidence") == "高"}
    return {str(d["id"]) for d in doubts if str(d["id"]) in high and closes_unheard(d, str(d["id"]), "高", audio_ids)}


def review_decision_allowed(row: Row, did: str, confidence: str, audio_ids: Set[str], skipped: list[str],
                            *, affects_meaning: bool | None = None, edit_blocked: bool = False,
                            selected_text: str | None = None) -> bool:
    from .doubt_policy import is_dropped
    from .spelling_doubts import vote_needs_audio

    if vote_needs_audio(row) and did not in audio_ids:
        skipped.append(f"doubt decision {did} awaits audio for vote conflict")
        return False
    if closes_unheard(row, did, confidence, audio_ids):
        skipped.append(f"doubt decision {did} awaits wide-window listening: no high-confidence close before it is heard")
        return False
    if edit_blocked:
        skipped.append(f"doubt decision {did} not applied: proposed subtitle edit was blocked")
        return False
    effective_text = row.get("final_text") if selected_text is None else selected_text
    if row.get("state") == "UNRESOLVED" and affects_meaning is False:
        if confidence != "高":
            skipped.append(f"doubt decision {did} not applied: UNRESOLVED doubt cannot clear via low-confidence non-meaning")
            return False
        if not str(effective_text or "").strip() and not is_dropped(cast("DecisionView", row)):
            skipped.append(f"doubt decision {did} not applied: UNRESOLVED doubt without final subtitle text cannot clear")
            return False
    # After wide-window listening (`did in audio_ids` when `vote_needs_audio(row)`), an explicit
    # `affects_meaning is False` verdict with a settled standing wording (or an intentionally dropped cue via
    # `is_dropped(row)`, never `state == "UNRESOLVED"`) and no blocked text rewrite releases `vote_pending`
    # per HOLD_RULE (e.g. gift-thanks nickname differences that do not change sentence meaning).
    has_standing_text = bool(str(row.get("final_text") or "").strip()) or is_dropped(cast("DecisionView", row))
    clear_non_meaning = (
        affects_meaning is False
        and row.get("state") != "UNRESOLVED"
        and has_standing_text
    )
    if row.get("vote_pending") and (confidence == "高" or clear_non_meaning or not vote_needs_audio(row)):
        row["vote_pending"] = False
    return True


def _overlaps(a: int, b: int, c: int, d: int) -> bool:
    if a == b:
        return c <= a <= d
    if c == d:
        return a <= c <= b
    return a < d and c < b


def _patch(row: Row, start: int, end: int, new: str, *, donor_reasons: Sequence[str] = (), donor_high: bool = False) -> str:
    """Write `new` over the row's letters [start, end); returns '' or why it cannot be done."""
    text = _replace(str(row["final_text"]), start, end, new)
    if text is None or not letters(text)[0]:
        return "would leave the sentence empty"
    before = _paired_fragments(str(row["final_text"]))
    if before is None or _paired_fragments(text) != before:
        return "would change or break a paired punctuation fragment"
    parts = row.get("parts")
    if parts:
        offset = 0
        for part in parts:
            size = len(letters(str(part["text"]))[0])
            inside = offset <= start and end <= offset + size and (start < offset + size or part is parts[-1])
            if inside:
                piece = _replace(str(part["text"]), start - offset, end - offset, new)
                if piece is None or not letters(piece)[0]:
                    return "would leave a part of the sentence empty"
                before_part = _paired_fragments(str(part["text"]))
                if before_part is None or _paired_fragments(piece) != before_part:
                    return "would change or break a paired punctuation fragment in a part"
                part["text"] = piece
                break
            offset += size
        else:
            return "crosses two parts of the sentence"
    old = letters(str(row["final_text"]))[0][start:end]
    row["final_text"] = text
    if row.get("state") == "KEEP":
        row["state"] = "ADOPT"                 # KEEP promises the input text; this row no longer is it
    extra_reason = next((r for r in donor_reasons if r and r != row.get("reason")), "")
    suffix = f"（多数遍依据：{extra_reason}）" if extra_reason else ""
    row["reason"] = f"{row.get('reason', '')}；多遍取多数：「{old}」→「{new}」{suffix}"
    if donor_high and row.get("confidence") == "低":
        row["confidence"] = "高"
    elif not donor_high:
        row["confidence"] = "低"
    return ""


def merge(samples: Sequence[Sequence[Row]]) -> tuple[list[Row], dict[str, Any]]:
    """The lead run's rows with the majority wording written in, and a record of every place.  With fewer than three
    runs there is no majority: the lead's wording comes back unchanged.  With exactly two completed runs (the third
    failed or timed out) each kept sentence still gets its `runs_same` count, so two runs that wrote the same letters
    settle it as `doubt_policy.is_hold` settles two of three (维护者: two agreeing runs release the hold)."""
    return _merge(samples, check_names=True)


def _merge(samples: Sequence[Sequence[Row]], *, check_names: bool) -> tuple[list[Row], dict[str, Any]]:
    said = [spoken(rows) for rows in samples]
    closeness = [sum(SequenceMatcher(None, mine, other, autojunk=False).ratio()
                     for k, other in enumerate(said) if k != n) for n, mine in enumerate(said)]
    lead = max(range(len(samples)), key=lambda n: (closeness[n], -n))
    rows = copy.deepcopy(list(samples[lead]))
    record: dict[str, Any] = {"samples": len(samples), "lead": lead, "closeness": [round(c, 4) for c in closeness],
                              "applied": [], "unapplied": []}
    if len(samples) < 3:
        if len(samples) >= 2:
            _count_agreement(rows, said, samples)
        union_noun_questions(rows, samples)
        _open_places(rows, samples, lead, record, check_names)
        return rows, record
    votes: dict[tuple[int, int], Counter[str]] = {}
    witnesses: dict[tuple[int, int, str], list[tuple[str, list[int], int, int]]] = {}
    donor_meta: dict[tuple[int, int, str], list[tuple[str, str]]] = {}
    for n, other in enumerate(said):
        if n == lead:
            continue
        kept_n = [r for r in samples[n] if not r["drop"]]
        raw = "".join(str(r["final_text"]) for r in kept_n)
        positions = letters(raw)[1]
        starts_n, cur_n = [], 0
        for r in kept_n:
            starts_n.append(cur_n)
            cur_n += len(letters(str(r["final_text"]))[0])
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, said[lead], other, autojunk=False).get_opcodes():
            if tag != "equal":
                cand_s = other[j1:j2]
                votes.setdefault((i1, i2), Counter())[cand_s] += 1
                witnesses.setdefault((i1, i2, cand_s), []).append((raw, positions, j1, j2))
                if kept_n:
                    span_end = max(j1 + 1, j2)
                    owners_n = [k for k, s in enumerate(starts_n)
                                if s < span_end and j1 < (starts_n[k + 1] if k + 1 < len(starts_n) else cur_n)]
                    if not owners_n:
                        owners_n = [max((k for k, s in enumerate(starts_n) if s <= j1), default=0)]
                    all_high = all(str(kept_n[k].get("confidence") or "高") != "低" for k in owners_n)
                    donor_meta.setdefault((i1, i2, cand_s), []).append(
                        ("高" if all_high else "低", str(kept_n[owners_n[0]].get("reason") or "")))
    starts, at = [], 0                         # where each kept row's letters begin in the lead's text
    kept = [r for r in rows if not r["drop"]]
    for r in kept:
        starts.append(at)
        at += len(letters(str(r["final_text"]))[0])
    original = [str(r["final_text"]) for r in kept]
    protected: set[tuple[int, int]] = set()
    audio_protected: set[tuple[int, int]] = set()
    if check_names and votes:
        preview, _ = _merge(samples, check_names=False)
        preview_text = [str(r["final_text"]) for r in preview if not r["drop"]]
        names = _known_names()
        for (i1, i2), counter in votes.items():
            for candidate in counter:
                found = _name_conflict(original, (original, preview_text), starts, i1, i2, candidate,
                                       witnesses[(i1, i2, candidate)], names)
                if found:
                    conflict, owners, span = found
                    protected.add(span)
                    if conflict["phonetic"] == "near":
                        audio_protected.add(span)
                    for index in owners:
                        kept[index].setdefault("vote_conflicts", []).append(conflict)
                elif counter[candidate] == 1 and len(counter) >= 2:
                    # 1:1:1 tie where one run wrote a known proper noun with high confidence: hold for listening & verification
                    high_donors = [rsn for conf, rsn in donor_meta.get((i1, i2, candidate), ()) if conf != "低"]
                    if high_donors:
                        tie_found = _high_prior_noun_tie(original, starts, i1, i2, candidate,
                                                         witnesses[(i1, i2, candidate)], names)
                        if tie_found:
                            conflict, owners, span = tie_found
                            protected.add(span)
                            if conflict["phonetic"] == "near":
                                audio_protected.add(span)
                            for index in owners:
                                kept[index].setdefault("vote_conflicts", []).append(conflict)
    done = len(said[lead]) + 1
    for (i1, i2), counter in sorted(votes.items(), reverse=True):       # right to left: earlier offsets stay valid
        new, count = counter.most_common(1)[0]
        if count * 2 <= len(samples) or i2 > done:
            continue
        done = i1
        place = {"from": said[lead][i1:i2], "to": new, "runs": count}
        index = max((k for k, s in enumerate(starts) if s <= i1), default=0)
        if i1 == i2 and index + 1 < len(starts) and starts[index + 1] == i1:
            index += 1                         # an insertion on a sentence border goes to the sentence it precedes
        row = kept[index] if kept else None
        size = len(letters(str(row["final_text"]))[0]) if row else 0
        if any(_overlaps(i1, i2, a, b) for a, b in protected):
            why = ("repeated clip spelling conflicts with a near-sounding variant; requires listening"
                   if any(_overlaps(i1, i2, a, b) for a, b in audio_protected)
                   else "same-sounding spellings require contextual review")
        elif row is None:
            why = "no sentence to write into"
        elif max(len(new), i2 - i1) > MAX_PATCH:
            why = "longer than a wording"
        elif i2 - starts[index] > size:
            why = "crosses two sentences"
        else:
            donors = donor_meta.get((i1, i2, new), ())
            why = _patch(row, i1 - starts[index], i2 - starts[index], new,
                         donor_reasons=[rsn for _c, rsn in donors if rsn],
                         donor_high=any(c != "低" for c, _r in donors))
        (record["unapplied"] if why else record["applied"]).append(dict(place, **({"why": why} if why else {"id": row["id"]})))
    union_noun_questions(rows, samples)
    _count_agreement(rows, said, samples)
    _open_places(rows, samples, lead, record, check_names)
    return rows, record


def _open_places(rows: Sequence[Row], samples: Sequence[Sequence[Row]], lead: int, record: dict[str, Any], on: bool) -> None:
    """Places where the runs disagree and no reading may be trusted go to audio (split_vote); `on` is False for the
    name-check preview, which only needs the words."""
    if on:
        from . import split_vote

        record["open_places"] = split_vote.mark(rows, samples, lead)


def _count_agreement(rows: Sequence[Row], said: Sequence[str], samples: Sequence[Sequence[Row]] = ()) -> None:
    """Write into every kept sentence how many of the runs wrote exactly its final letters (`runs_same`) and how many
    of those agreeing runs stated high confidence (`runs_high`, when confidence is present).  A difference on a sentence
    border counts against both sentences."""
    kept = [r for r in rows if not r["drop"]]
    spans, at = [], 0
    for r in kept:
        size = len(letters(str(r["final_text"]))[0])
        spans.append((at, at + size))
        at += size
    final = spoken(rows)
    same = [0] * len(kept)
    high = [0] * len(kept)
    has_conf = any("confidence" in r for s in samples for r in s if not r.get("drop"))
    for idx, other in enumerate(said):
        touched = set()
        other_spans: list[tuple[int, int, bool]] = []
        if has_conf and idx < len(samples):
            pos_o = 0
            for orow in samples[idx]:
                if orow.get("drop"):
                    continue
                sz = len(letters(str(orow.get("final_text") or ""))[0])
                other_spans.append((pos_o, pos_o + sz, orow.get("confidence") != "低"))
                pos_o += sz
        f2o_start = [0] * (len(final) + 1)
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, final, other, autojunk=False).get_opcodes():
            for off in range(i2 - i1):
                f2o_start[i1 + off] = j1 + min(off, max(0, j2 - j1 - 1))
            f2o_start[i2] = j2
            if tag != "equal":
                touched.update(k for k, (a, b) in enumerate(spans) if a <= i2 and i1 <= b and (i1 < b or i1 == i2) and (a < i2 or i1 == i2))
        for k, (a, b) in enumerate(spans):
            if k not in touched:
                same[k] += 1
                if has_conf and other_spans:
                    oa, ob = f2o_start[a], f2o_start[b]
                    overlapping = [is_h for sa, sb, is_h in other_spans if sa < ob and oa < sb]
                    if overlapping and all(overlapping):
                        high[k] += 1
    for k, (r, count) in enumerate(zip(kept, same, strict=True)):
        r["runs_same"] = count
        if has_conf:
            r["runs_high"] = high[k]


# How likely a sentence is to hold a real error, from what is known when it is written.  Measured on 3321
# sentences of clips with the owner's final text (11 rounds; calib.py of the subtitle-accuracy tools): the share of
# sentences with a real error is 1% at score 0, 9% at 1, 24% at 2, 25% at 3, 39% at 4 and 71% at 5; the sentences
# scoring 2 or more are 14% of all and hold 62% of the wrong letters.
def risk(row: Mapping[str, Any]) -> int:
    """Low stated confidence 2, each run that wrote something else 1 (at most 2), a changed draft 1."""
    others = max(0, min(2, 3 - int(row.get("runs_same", 3))))
    return 2 * (row.get("confidence") == "低") + others + (row.get("state") != "KEEP")


def risk_lines(rows: Sequence[Row], most: int = 5, least: int = 3) -> list[str]:
    """For the step's record: the sentences most likely to be wrong, for whoever looks at the clip."""
    worst = sorted((r for r in rows if not r["drop"] and risk(r) >= least), key=lambda r: -risk(r))[:most]
    if not worst:
        return []
    return ["最可能有错的句子（按历史对错校准的风险分，满分 5）：" + "；".join(
        f"{r['id']}「{str(r['final_text'])[:24]}」{risk(r)} 分" for r in worst)]
