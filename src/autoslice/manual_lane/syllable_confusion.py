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
