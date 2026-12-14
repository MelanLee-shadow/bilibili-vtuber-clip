"""How far one heard Mandarin syllable is from another, slot by slot (initial, medial, rime, nucleus, coda).

The substitution costs are learned (assets/manual_lane/syllable_confusion.json, written by
scripts/export_syllable_confusion.py from the training split only); this module only splits a toneless pinyin syllable into
its slots and combines the learned slot costs.  Stdlib only: the export script loads this file on its own to check the
split against the one the costs were learned with.

`cost(tar, obs)`: the cost of hearing syllable `obs` where the name has syllable `tar`.  0 when the slots agree; an
unseen slot pair costs the table's default for that slot.  Tone is not used (the pinyin the name matcher reads has none).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

ASSET = Path(__file__).resolve().parents[3] / "assets" / "manual_lane" / "syllable_confusion.json"
SLOTS = ("initial", "medial", "rime", "nucleus", "coda")
_INITIALS = ("zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h", "j", "q", "x", "r", "z", "c", "s")
_APICAL = frozenset({"zh", "ch", "sh", "r", "z", "c", "s"})
_TOKEN = re.compile(r"[a-zv]+")


class Slots(NamedTuple):
    initial: str
    medial: str     # "", "i", "u", "v" (v = ü)
    rime: str       # the final without its medial (liu -> ou, zhi -> ih)
    nucleus: str
    coda: str


def _nucleus_coda(rime: str) -> tuple[str, str]:
    if not rime:
        return "", ""
    if rime in ("ih", "i", "u", "v", "er"):
        return rime, "r" if rime == "er" else ""
    if rime.endswith("ng"):
        return rime[:-2] or "e", "ng"
    if rime.endswith("n"):
        return rime[:-1] or "e", "n"
    if rime in ("ai", "ei"):
        return rime[0], "i"
    if rime in ("ao", "ou"):
        return rime[0], "u"
    if rime in ("ie", "ve"):
        return "e", ""
    return rime[0], rime[1:]


@lru_cache(maxsize=2048)
def split_syllable(token: str) -> Slots | None:
    """The slots of one toneless pinyin syllable (ü as ü or v), the spelling shortcuts restored (y/w, ju -> j+ü, liu ->
    l+i+ou, dui -> d+u+ei, lun -> l+u+en); None when the token is no pinyin syllable."""
    base = token.strip().lower().replace("ü", "v").replace("u:", "v")
    if not _TOKEN.fullmatch(base):
        return None
    if base in ("m", "n", "ng", "hm", "hng"):
        return Slots("", "", "en", "e", "n")
    if base == "er":
        return Slots("", "", "er", "er", "r")
    ini, rest = "", base
    if base.startswith("yu"):
        sub = base[2:]
        rest = {"": "v", "e": "ve", "an": "van", "n": "ven"}.get(sub, "v" + sub)
    elif base.startswith("y"):
        sub = base[1:]
        rest = sub if sub in ("i", "in", "ing") else "iou" if sub == "ou" else "v" if sub == "u" else "i" + sub
    elif base.startswith("w"):
        sub = base[1:]
        rest = "u" if sub == "u" else "u" + sub
    else:
        for cand in _INITIALS:
            if base.startswith(cand):
                ini, rest = cand, base[len(cand):]
                break
    if ini in ("j", "q", "x") and rest.startswith("u"):
        sub = rest[1:]
        rest = "v" if sub == "" else "ven" if sub == "n" else "v" + sub
    rest = {"iu": "iou", "ui": "uei", "un": "uen"}.get(rest, rest)
    med, rime = "", rest
    if rest == "i":
        med, rime = ("", "ih") if ini in _APICAL else ("i", "i")
    elif rest in ("u", "v"):
        med = rest
    elif rest.startswith("i") and len(rest) > 1:
        med, sub = "i", rest[1:]
        rime = "i" + sub if sub in ("n", "ng") else "ie" if sub == "e" else sub
    elif rest.startswith("u") and len(rest) > 1:
        med, sub = "u", rest[1:]
        rime = "uo" if sub == "o" else sub
    elif rest.startswith("v") and len(rest) > 1:
        med, sub = "v", rest[1:]
        rime = "ve" if sub == "e" else sub
    elif ini in ("b", "p", "m", "f") and rest == "o":
        med, rime = "u", "uo"
    nucleus, coda = _nucleus_coda(rime)
    return Slots(ini, med, rime, nucleus, coda)


@dataclass(frozen=True)
class SyllableConfusion:
    """`tables[slot][tar][obs]` = learned cost of hearing `obs` for `tar` in that slot (equal slots cost 0 and are not
    stored); `defaults[slot]` is the cost of a pair the training never saw; `weights` combine the slots (the learned
    model's formula: initial + medial_weight * medial + rime, a differing rime counting as
    rime_exact * rime + nucleus_weight * nucleus + coda_weight * coda); `max_cost` is the near-name threshold."""

    tables: dict[str, dict[str, dict[str, float]]]
    defaults: dict[str, float]
    weights: dict[str, float]
    max_cost: float

    def _slot(self, slot: str, tar: str, obs: str) -> float:
        if tar == obs:
            return 0.0
        return self.tables[slot].get(tar, {}).get(obs, self.defaults[slot])

    def cost(self, tar: str, obs: str) -> float | None:
        """None when either token is no pinyin syllable."""
        a, b = split_syllable(tar), split_syllable(obs)
        if a is None or b is None:
            return None
        w = self.weights
        total = self._slot("initial", a.initial, b.initial) + w["medial"] * self._slot("medial", a.medial, b.medial)
        if a.rime != b.rime:
            total += (w["rime_exact"] * self._slot("rime", a.rime, b.rime)
                      + w["nucleus"] * self._slot("nucleus", a.nucleus, b.nucleus)
                      + w["coda"] * self._slot("coda", a.coda, b.coda))
        return total

    def close(self, tar: str, obs: str) -> bool:
        cost = self.cost(tar, obs)
        return cost is not None and cost <= self.max_cost


def parse(doc: object) -> SyllableConfusion:
    if not isinstance(doc, dict):
        raise ValueError("syllable confusion asset: root must be an object")
    tables, defaults, weights = doc.get("tables"), doc.get("defaults"), doc.get("weights")
    if not isinstance(tables, dict) or not isinstance(defaults, dict) or not isinstance(weights, dict):
        raise ValueError("syllable confusion asset: tables, defaults and weights must be objects")
    missing = [s for s in SLOTS if s not in tables or s not in defaults]
    missing += [w for w in ("medial", "rime_exact", "nucleus", "coda") if w not in weights]
    max_cost = doc.get("max_cost")
    if missing or not isinstance(max_cost, int | float) or isinstance(max_cost, bool):
        raise ValueError(f"syllable confusion asset: missing or invalid {missing or ['max_cost']}")
    return SyllableConfusion(tables=tables, defaults=defaults, weights=weights, max_cost=float(max_cost))


@lru_cache(maxsize=2)
def _load(path: str) -> SyllableConfusion:
    return parse(json.loads(Path(path).read_text(encoding="utf-8")))


def model() -> SyllableConfusion:
    """The learned model of the asset, read once."""
    return _load(str(ASSET))


# ----- Cross-lingual stop/voicing neutralization & Mandarin phonotactic-gap degradation -----------------------------
# Used ONLY for foreign/romaji/mixed proper-noun spoken forms and shared-skeleton slots (never global CJK sound_key).
_FOREIGN_VOWELS = frozenset("aeiouüv")
_VALID_PINYIN_RIMES = frozenset({
    "a", "ai", "an", "ang", "ao", "e", "ei", "en", "eng", "er",
    "i", "ie", "ih", "in", "ing", "o", "ong", "ou", "u", "uo", "v", "ve",
})
_FOREIGN_ONSETS = (
    "kya", "kyu", "kyo", "gya", "gyu", "gyo", "sha", "shu", "sho", "cha", "chu", "cho",
    "jya", "jyu", "jyo", "nya", "nyu", "nyo", "hya", "hyu", "hyo", "mya", "myu", "myo",
    "rya", "ryu", "ryo", "bya", "byu", "byo", "pya", "pyu", "pyo", "tsu", "chi", "shi",
    "zh", "ch", "sh",
)
# Syllables absent from or acoustically mismatched in Mandarin pinyin (e.g. Japanese unaspirated [ki] sounds like
# Mandarin unaspirated 'g' [k], but Mandarin lacks 'gi'/'ki', forcing monolingual ASR into 'gei'/'ji'/'qi'/'kai').
_PHONOTACTIC_GAP_COSTS: dict[str, dict[str, float]] = {
    "ki": {"ki": 0.0, "gi": 0.05, "ji": 0.14, "qi": 0.16, "gei": 0.18, "kei": 0.22, "ti": 0.30, "xi": 0.30,
           "di": 0.34, "gai": 0.36, "kai": 0.36, "ge": 0.38, "ke": 0.38},
    "gi": {"gi": 0.0, "ki": 0.05, "ji": 0.14, "gei": 0.18, "qi": 0.22, "kei": 0.26, "di": 0.32, "gai": 0.36,
           "ge": 0.36},
    "ke": {"ke": 0.0, "ge": 0.12, "gei": 0.20, "kei": 0.20, "kai": 0.24, "gai": 0.26, "jie": 0.34, "qie": 0.36},
    "ge": {"ge": 0.0, "ke": 0.12, "gei": 0.18, "gai": 0.24, "kei": 0.24, "kai": 0.28, "jie": 0.36},
    "ti": {"ti": 0.0, "di": 0.14, "qi": 0.22, "ji": 0.24, "chi": 0.28},
    "di": {"di": 0.0, "ti": 0.14, "ji": 0.22, "qi": 0.26, "zhi": 0.30},
    "si": {"si": 0.0, "xi": 0.14, "zi": 0.16, "shi": 0.20, "ji": 0.28, "qi": 0.30},
    "zi": {"zi": 0.0, "ji": 0.16, "si": 0.16, "zhi": 0.20, "xi": 0.28},
    "tu": {"tu": 0.0, "du": 0.14, "cu": 0.22, "zu": 0.24, "chu": 0.28},
    "tsu": {"cu": 0.08, "zu": 0.14, "ci": 0.20, "zi": 0.22, "tu": 0.22, "chu": 0.26},
    "du": {"du": 0.0, "tu": 0.14, "zu": 0.22, "zhu": 0.28},
    "ra": {"la": 0.08, "na": 0.22}, "ri": {"li": 0.08, "ni": 0.20, "er": 0.26},
    "ru": {"lu": 0.08, "nu": 0.22, "ru": 0.0}, "re": {"le": 0.10, "re": 0.0, "lei": 0.22},
    "ro": {"luo": 0.08, "lo": 0.08, "nuo": 0.22, "rou": 0.26},
}
_HOMORGANIC_INITIAL_PAIRS: dict[tuple[str, str], float] = {
    ("b", "p"): 0.14, ("p", "b"): 0.14,
    ("d", "t"): 0.14, ("t", "d"): 0.14,
    ("g", "k"): 0.14, ("k", "g"): 0.14,
    ("n", "l"): 0.10, ("l", "n"): 0.10, ("r", "l"): 0.12, ("l", "r"): 0.12,
    ("z", "c"): 0.14, ("c", "z"): 0.14, ("zh", "ch"): 0.14, ("ch", "zh"): 0.14,
    ("j", "q"): 0.14, ("q", "j"): 0.14,
    ("z", "zh"): 0.10, ("zh", "z"): 0.10, ("c", "ch"): 0.10, ("ch", "c"): 0.10, ("s", "sh"): 0.10, ("sh", "s"): 0.10,
    ("f", "h"): 0.18, ("h", "f"): 0.18,
    ("b", "m"): 0.28, ("m", "b"): 0.28, ("p", "m"): 0.30, ("m", "p"): 0.30,
    # Palatal / retroflex / alveolar sibilant-affricate confusion under fast coarticulation (e.g. xiong -> chong/qiong)
    ("x", "q"): 0.18, ("q", "x"): 0.18, ("x", "j"): 0.22, ("j", "x"): 0.22,
    ("x", "sh"): 0.20, ("sh", "x"): 0.20, ("x", "ch"): 0.24, ("ch", "x"): 0.24, ("x", "s"): 0.22, ("s", "x"): 0.22,
    ("q", "ch"): 0.20, ("ch", "q"): 0.20, ("j", "zh"): 0.20, ("zh", "j"): 0.20,
    ("k", "j"): 0.24, ("k", "q"): 0.22, ("g", "j"): 0.22, ("g", "q"): 0.26,
}


@lru_cache(maxsize=1024)
def split_foreign_word(word: str) -> tuple[str, ...] | None:
    """Segment a Latin/romaji word (e.g. 'kimo', 'Girimi', 'Mujica', 'kimoxiong') into spoken CV/pinyin syllables.
    Returns None for vowel-less initialisms ('kmx', 'lds', 'xxsk') or unsegmentable consonant clusters."""
    s = word.strip().lower()
    if len(s) < 2 or not s.isascii() or not s.isalpha() or not any(ch in _FOREIGN_VOWELS for ch in s):
        return None
    # Normalize non-ch 'c' before a/o/u/e/i and post-consonantal vocalic 'y' in loanwords (Mujica -> mujika, Lily -> lili)
    norm: list[str] = []
    for idx, ch in enumerate(s):
        nxt = s[idx + 1:idx + 2]
        if ch == "c" and nxt != "h":
            norm.append("s" if nxt in ("e", "i", "y") else "k")
        elif ch == "y" and idx > 0 and s[idx - 1] not in _FOREIGN_VOWELS and (not nxt or nxt not in _FOREIGN_VOWELS):
            norm.append("i")
        else:
            norm.append(ch)
    text = "".join(norm)
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        # Doubled geminate consonant (e.g. kk, tt) is absorbed into the following onset
        if i + 1 < n and text[i] == text[i + 1] and text[i] not in _FOREIGN_VOWELS and text[i] != "n":
            i += 1
            continue
        # Greedy match of a valid Mandarin-like syllable with nasal coda (e.g. 'xiong', 'ling', 'san') inside mixed romaji
        best_py = ""
        for end in range(min(n, i + 6), i + 1, -1):
            cand = text[i:end]
            if (cand.endswith(("ng", "ao", "ou", "ai", "ei", "ia", "ie", "iu", "ua", "uo", "ui", "iao", "ian", "iang", "iong", "uan", "uang"))
                    or (cand.endswith("n") and (end == n or text[end] not in _FOREIGN_VOWELS))):
                sp_cand = split_syllable(cand)
                if sp_cand is not None and sp_cand.rime in _VALID_PINYIN_RIMES:
                    best_py = cand
                    break
        if best_py:
            out.append(best_py)
            i += len(best_py)
            continue
        matched_pre = next((p for p in _FOREIGN_ONSETS if text.startswith(p, i)), "")
        if matched_pre and any(ch in _FOREIGN_VOWELS for ch in matched_pre):
            out.append(matched_pre)
            i += len(matched_pre)
            continue
        onset = matched_pre
        j = i + len(onset)
        if not onset and j < n and text[j] not in _FOREIGN_VOWELS:
            if text[j] == "n" and (j + 1 == n or text[j + 1] not in _FOREIGN_VOWELS and text[j + 1] != "y"):
                if out:
                    out[-1] = out[-1] + "n"
                    i = j + 1
                    continue
                return None
            onset = text[j]
            j += 1
        if j < n and text[j] in _FOREIGN_VOWELS:
            v_end = j + 1
            if v_end < n and text[j:v_end + 1] in ("ai", "ei", "oi", "ui", "au", "ou", "ia", "ie", "io", "iu", "ua", "uo"):
                v_end += 1
            # Attach trailing 'n'/'ng' when not followed by a vowel
            if text[v_end:v_end + 2] == "ng" and (v_end + 2 == n or text[v_end + 2] not in _FOREIGN_VOWELS):
                v_end += 2
            elif v_end < n and text[v_end] == "n" and (v_end + 1 == n or text[v_end + 1] not in _FOREIGN_VOWELS):
                v_end += 1
            out.append(onset + text[j:v_end])
            i = v_end
            continue
        return None
    return tuple(out) if len(out) >= 2 else None


@lru_cache(maxsize=4096)
def cross_lingual_syllable_cost(target: str, heard: str) -> float | None:
    """Acoustic distance [0.0..1.0+] when spoken syllable `target` (foreign/romaji or pinyin) is transcribed by
    monolingual Mandarin ASR as toneless pinyin `heard`; None when unrelated."""
    t = target.strip().lower().replace("ü", "v")
    h = heard.strip().lower().replace("ü", "v")
    if not t or not h:
        return None
    if t == h:
        return 0.0
    best: float | None = None
    if t in _PHONOTACTIC_GAP_COSTS and h in _PHONOTACTIC_GAP_COSTS[t]:
        best = _PHONOTACTIC_GAP_COSTS[t][h]
    sa, sb = split_syllable(t), split_syllable(h)
    if sa is not None and sb is not None:
        # Labial nasal <-> rounded glide lenition in fast speech: mo <-> wo (m+u+uo vs ''+u+uo), mu <-> wu
        if ((sa.initial == "m" and sb.initial == "" and sb.medial == "u")
                or (sb.initial == "m" and sa.initial == "" and sa.medial == "u")):
            ini_cost: float | None = 0.22
        elif sa.initial == sb.initial:
            ini_cost = 0.0
        else:
            ini_cost = _HOMORGANIC_INITIAL_PAIRS.get((sa.initial, sb.initial))
        if ini_cost is not None:
            rime_a = sa.rime.replace("ing", "in").replace("eng", "en")
            rime_b = sb.rime.replace("ing", "in").replace("eng", "en")
            if rime_a == rime_b:
                med_pen = 0.0 if sa.medial == sb.medial else (0.04 if (sa.rime == "ong" or rime_a == "uo") else 0.14)
                cand = ini_cost + med_pen
                best = cand if best is None else min(best, cand)
            elif {rime_a, rime_b} in ({"o", "uo"}, {"e", "ei"}, {"a", "ai"}, {"an", "ang"}, {"in", "ian"}):
                cand = ini_cost + 0.18
                best = cand if best is None else min(best, cand)
        learned = model().cost(t, h)
        if learned is not None and learned <= model().max_cost:
            scaled = 0.48 * (learned / max(model().max_cost, 1e-6))
            best = scaled if best is None else min(best, scaled)
    return round(best, 4) if best is not None else None


def cross_lingual_sequence_cost(target_seq: Sequence[str], heard_seq: Sequence[str], *,
                                max_per_syllable: float = 0.50, max_mean: float = 0.36) -> float | None:
    """Mean cross-lingual acoustic cost when EVERY syllable of `target_seq` aligns compatibly with `heard_seq`.
    Allows at most +1 trailing lexical-completion syllable on `heard_seq` when `len(target_seq) >= 2` (e.g. ASR
    completing '宠' to disyllabic '宠物' after hearing 'ki-mo-xiong' as 'gei-wo-chong')."""
    m, n = len(target_seq), len(heard_seq)
    if m < 2 or n not in (m, m + 1):
        return None
    costs: list[float] = []
    for t_syl, h_syl in zip(target_seq, heard_seq[:m]):
        c = cross_lingual_syllable_cost(t_syl, h_syl)
        if c is None or c > max_per_syllable:
            return None
        costs.append(c)
    mean_cost = sum(costs) / m + (0.08 if n == m + 1 else 0.0)
    return round(mean_cost, 4) if mean_cost <= max_mean else None
