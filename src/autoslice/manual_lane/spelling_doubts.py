"""Shared distinction between same-sounding spellings and audio questions."""

from __future__ import annotations

import re
import json
from collections.abc import Mapping, Sequence, Set as AbstractSet
from pathlib import Path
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


_PRONOUN_EQUIV = frozenset({"他", "她", "它"})
_DE_EQUIV = frozenset({"的", "地", "得"})


def _char_pinyins(ch: str) -> set[str]:
    from pypinyin import Style, pinyin
    res = pinyin(ch, style=Style.TONE3, heteronym=True, neutral_tone_with_five=True)
    return {s for s in (res[0] if res else ()) if re.fullmatch(r"[a-züv]+[1-5]", s)}


_STANDALONE_TA_RE = re.compile(r"(?<![A-Za-z])ta(?![A-Za-z])", re.IGNORECASE)


def review_same_sound(old_text: str, new_text: str) -> bool:
    """Whether a review edit preserves the spoken pronunciation (allowing punctuation/spacing/case/sticker/numeral
    changes, surface/writing-canon variants, 他/她/它/TA, 的/地/得, and any polyphone-aware homophone character replacement)."""
    from . import normalize, writing_canon
    old_n = _STANDALONE_TA_RE.sub("他", old_text)
    new_n = _STANDALONE_TA_RE.sub("他", new_text)
    a = text_overlap.key(writing_canon.canonical_form(normalize.numerals(normalize.canon_text(old_n)[0])[0])).casefold()
    b = text_overlap.key(writing_canon.canonical_form(normalize.numerals(normalize.canon_text(new_n)[0])[0])).casefold()
    if a == b or same_pronunciation([old_n, new_n]) or same_pronunciation([a, b]):
        return True
    if len(a) != len(b) or not a:
        return False
    for ca, cb in zip(a, b, strict=True):
        if ca == cb:
            continue
        if {ca, cb} <= _PRONOUN_EQUIV or {ca, cb} <= _DE_EQUIV:
            continue
        if not ("一" <= ca <= "鿿" and "一" <= cb <= "鿿"):
            return False
        pa, pb = _char_pinyins(ca), _char_pinyins(cb)
        if not pa or not pb or not (pa & pb):
            return False
    return True


def _attested_in_doubt(new_text: str, old_text: str, doubt: Mapping[str, Any]) -> bool:
    """Whether every changed character span in `new_text` (vs `old_text`) is attested by sound or surface in the doubt's
    existing recogniser `readings` or `candidates`."""
    from difflib import SequenceMatcher
    a, b = text_overlap.key(old_text), text_overlap.key(new_text)
    pool_texts = [str(v) for v in (doubt.get("readings") or {}).values() if isinstance(v, str) and v]
    pool_texts += candidate_texts(doubt)
    if doubt.get("current"):
        pool_texts.append(str(doubt["current"]))
    pool_keys = [text_overlap.key(t) for t in pool_texts if t]
    pool_sounds = [name_match.sound_key(k) for k in pool_keys if k]
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        frag = b[j1:j2]
        if not frag:
            continue  # pure deletion of a filler/stutter is not an unattested new sound
        if any(frag in pk for pk in pool_keys):
            continue
        fs = name_match.sound_key(frag)
        if fs and any(any(ps[k:k + len(fs)] == fs for k in range(len(ps) - len(fs) + 1)) for ps in pool_sounds if ps):
            continue
        return False
    return True


def _has_audio_witness(doubt: Mapping[str, Any]) -> bool:
    if doubt.get("settled_at_level"):
        return True
    readings = doubt.get("readings")
    if not isinstance(readings, Mapping):
        return False
    return any(str(k).startswith(("audio:", "asr:", "38m", "mai", "moss")) for k in readings)


def guard_unheard_review_edits(edited: dict[int, Any], track: Sequence[Mapping[str, Any]],
                               current: tuple[Sequence[Mapping[str, Any]], Mapping[str, Sequence[int]]],
                               audio_ids: AbstractSet[str], skipped: list[str]) -> list[str]:
    """Block a text-only review from overturning a multi-run majority pronunciation vote or inventing a sound against an
    existing audio witness without wide-window audio; return doubt IDs to escalate for wide-window verification."""
    doubts, numbers = current
    escalate: list[str] = []
    for number in sorted(list(edited)):
        old_t = str(track[number - 1]["text"])
        new_t = str(edited[number]["text"])
        if review_same_sound(old_t, new_t):
            continue
        related = [d for d in doubts if number in numbers.get(str(d["id"]), ()) and str(d["id"]) not in audio_ids]
        blocked = [
            d for d in related
            if "多遍取多数：" in str(d.get("reason") or d.get("basis") or "")
            or (_has_audio_witness(d) and not _attested_in_doubt(new_t, old_t, d))
        ]
        if not blocked:
            continue
        edited.pop(number, None)
        ids_str = ",".join(str(d["id"]) for d in blocked)
        skipped.append(f"subtitle fix {number} changes pronunciation without audio witness ({ids_str}): {old_t!r} -> {new_t!r}"[:200])
        for d in blocked:
            did = str(d["id"])
            if did not in escalate:
                escalate.append(did)
    return escalate


def escalate_unheard_holds(clip_dir: Path, doubt_ids: Sequence[str]) -> int:
    """Mark doubts where a text-only review proposed an unattested pronunciation change as held for wide-window listening."""
    from .step_io import _write_atomic

    path = clip_dir / "subs/doubts.json"
    if not doubt_ids or not path.is_file():
        return 0
    rows = json.loads(path.read_text(encoding="utf-8"))
    wanted = set(doubt_ids)
    count = 0
    for row in rows:
        if str(row.get("id")) in wanted:
            row["confidence"] = "低"
            row["affects_meaning"] = True
            row["review_note"] = "复审：提议改音但无识别器或新音频见证，转宽窗复听核实"
            count += 1
    if count:
        _write_atomic(path, json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    return count
