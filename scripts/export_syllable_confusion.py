#!/usr/bin/env python3
"""Export the learned syllable-slot confusion costs to assets/manual_lane/syllable_confusion.json.

The costs come from the pronunciation experiment's `SubSyllabicConfusionModel` (code/pron/confusion_model.py), fitted on the
`train` split of its reconciled disagreement rows only (no validation or test row, no tone).  Run it with the experiment's
own interpreter, from the experiment root:

    cd <experiment root> && .venv/bin/python <repo>/scripts/export_syllable_confusion.py \
        --max-cost <tau> --out <repo>/assets/manual_lane/syllable_confusion.json

`--max-cost` is the near-name threshold, chosen on the validation split by the caller (not here).  The script also checks
that the repo's own slot splitter (src/autoslice/manual_lane/syllable_confusion.py) agrees with the experiment's
`parse_syllable` on every pinyin syllable, so the exported costs mean the same thing in the repo.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SPLITTER = REPO / "src" / "autoslice" / "manual_lane" / "syllable_confusion.py"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_splitter():
    spec = importlib.util.spec_from_file_location("syllable_confusion_standalone", SPLITTER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod     # dataclasses resolves annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


def _table(costs: dict[tuple[str, str], float]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for (tar, obs), cost in sorted(costs.items()):
        if tar != obs:
            out.setdefault(tar, {})[obs] = round(float(cost), 3)
    return out


def _dump(doc: dict) -> str:
    """Readable JSON with one line per `tables[slot][name's slot]` row."""
    tables = doc["tables"]
    head = json.dumps({k: v for k, v in doc.items() if k != "tables"}, ensure_ascii=False, indent=1)
    slots = ",\n".join(
        f' "{slot}": {{\n' + ",\n".join(f'  {json.dumps(tar)}: {json.dumps(row, separators=(",", ":"))}'
                                         for tar, row in rows.items()) + "\n }"
        for slot, rows in tables.items())
    return head[:-2] + ',\n "tables": {\n' + slots + "\n }\n}\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="experiment root (default: cwd)")
    ap.add_argument("--max-cost", type=float, required=True, help="near-name threshold, chosen on the validation split")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    root = args.root.resolve()
    pron = root / "code" / "pron"
    sys.path.insert(0, str(pron))
    from confusion_model import SubSyllabicConfusionModel
    from data_prep import load_reconciled_disagreements
    from phonology import parse_syllable
    from pypinyin import __version__ as pypinyin_version
    from pypinyin.contrib.tone_convert import to_normal
    from pypinyin.pinyin_dict import pinyin_dict

    splitter = _load_splitter()
    syllables = sorted({to_normal(tok).strip().lower().replace("ü", "v")
                        for raw in pinyin_dict.values() for tok in raw.split(",")} - {""})
    syllables = [s for s in syllables if s.isascii() and s.isalpha()]
    for syl in syllables:
        ref = parse_syllable(syl)
        got = splitter.split_syllable(syl)
        want = None if ref is None else (ref.initial, ref.medial, ref.rime, ref.nucleus, ref.coda)
        if want != (tuple(got) if got else None):
            raise SystemExit(f"slot split of {syl!r} differs: experiment {want}, repo {got}")

    rows, _ = load_reconciled_disagreements(split="train", name_table_pre_val=True)
    cm = SubSyllabicConfusionModel()
    cm.fit(rows)
    doc = {
        "schema": "manual-lane.syllable-confusion.v1",
        "_doc": "Learned cost of hearing one Mandarin syllable slot (initial, medial, rime, nucleus, coda) for another, "
                "tables[slot][name's slot][heard slot]; read by src/autoslice/manual_lane/syllable_confusion.py for the "
                "near-name check (name_match: a name said with one syllable changed).  Slot costs and weights are the "
                "experiment model's, fitted on its training split only; max_cost is the validation-chosen near-name "
                "threshold.  Regenerate with scripts/export_syllable_confusion.py (command in its docstring).",
        "source": {
            "model": "SubSyllabicConfusionModel (code/pron/confusion_model.py), Viterbi EM, n_iters=4",
            "fit_split": "train",
            "train_rows": len(rows),
            "train_rows_fitted": sum(1 for r in rows if not r.get("merged")),
            "export_script": "scripts/export_syllable_confusion.py",
            "pypinyin": pypinyin_version,
            "sha256": {
                "code/pron/confusion_model.py": _sha256(pron / "confusion_model.py"),
                "code/pron/phonology.py": _sha256(pron / "phonology.py"),
                "code/pron/data_prep.py": _sha256(pron / "data_prep.py"),
                "eval/disagreements.jsonl": _sha256(root / "eval" / "disagreements.jsonl"),
            },
        },
        "max_cost": args.max_cost,
        "weights": {"medial": 0.45, "rime_exact": 0.55, "nucleus": 0.27, "coda": 0.18},
        "defaults": {"initial": 1.85, "medial": 0.85, "rime": 1.95, "nucleus": 1.50, "coda": 1.15},
        "tables": {"initial": _table(cm.ini_cost), "medial": _table(cm.med_cost), "rime": _table(cm.rime_cost),
                   "nucleus": _table(cm.nuc_cost), "coda": _table(cm.coda_cost)},
    }
    args.out.write_text(_dump(doc), encoding="utf-8")
    model = splitter.parse(doc)
    # the exported tables reproduce the experiment model's own substitution costs (rounded to 3 decimals per slot)
    worst = 0.0
    for tar in syllables[::7]:
        for obs in syllables[::11]:
            a, b = parse_syllable(tar), parse_syllable(obs)
            if a is None or b is None:
                continue
            worst = max(worst, abs(cm._raw_sub_cost(a, b, use_tone=False) - (model.cost(tar, obs) or 0.0)))
    if worst > 0.01:
        raise SystemExit(f"exported costs drift from the experiment model by {worst:.4f}")
    print(f"wrote {args.out}: train rows {len(rows)}, max drift {worst:.4f}")


if __name__ == "__main__":
    main()
