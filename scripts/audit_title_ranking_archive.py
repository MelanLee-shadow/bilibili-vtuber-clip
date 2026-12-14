#!/usr/bin/env python3
"""Audit saved title decisions without a model request or changing their labels.

Usage: python scripts/audit_title_ranking_archive.py ARCHIVE --output REPORT.json
ARCHIVE contains */cases/*/task/clips/*/title/candidates.json (the Dec 2 comparison).
Counts explain selection mechanics, not human preference or quality improvement.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.autoslice.manual_lane.srt_text import _json_from_text
from src.autoslice.manual_lane.title_pick import is_bad_grade, normalized_order


def audit(root: Path) -> dict:
    counts: Counter = Counter()
    changed = []
    proxy_exclusions = []
    overwritten = []
    unreadable = []
    sources = []
    for path in sorted(root.glob("*/cases/*/task/clips/*/title/candidates.json")):
        raw = path.read_bytes()
        record = json.loads(raw)
        counts["clip_runs"] += 1
        sources.append({"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()})
        candidates = record["candidates"]
        for cand in candidates:
            counts["candidate_rows"] += 1
            if cand.get("polish", {}).get("changed") and cand.get("raw_title_body") != cand.get("title_body"):
                overwritten.append({"archive": str(path.relative_to(root)), "round": cand["round"],
                                    "draft": cand["raw_title_body"], "polished": cand["title_body"],
                                    "chosen": record.get("chosen", {}).get("title") == cand.get("title")})
        for number in sorted({cand["round"] for cand in candidates}):
            items = [cand for cand in candidates if cand["round"] == number]
            eligible = [i for i, cand in enumerate(items) if cand["checks"]["ok"] and not cand.get("prior_accepted")]
            survivors = [i for i in eligible if items[i].get("blind_read", {}).get("verdict") != "REJECT"]
            active = survivors or eligible
            completion = path.parent.parent / "cpa" / f"title-pick-r{number}.completion.txt"
            if not completion.exists():
                counts["rounds_without_saved_pick"] += 1
                continue
            try:
                answer = _json_from_text(completion.read_text())
                predicted = {p["index"]: p for p in answer["predicted"]}
                if set(predicted) != set(range(len(active))):
                    raise ValueError("saved response does not match the active candidate indices")
                order = normalized_order(answer["order"], len(active))
                observed = sorted(active, key=lambda i: items[i]["pick"]["rank"])
                if len(observed) != len(active):
                    raise ValueError("incomplete recorded ranking")
            except (KeyError, TypeError, ValueError) as exc:
                unreadable.append({"path": str(completion), "error": str(exc)})
                continue
            counts["replayed_pick_rounds"] += 1
            raw_order = [active[k] for k in order]
            if raw_order != observed:
                counts["rounds_with_proxy_reordering"] += 1
            if raw_order and raw_order[0] != observed[0]:
                counts["rounds_with_top_changed_by_proxy"] += 1
                changed.append({
                    "archive": str(path.relative_to(root)), "round": number,
                    "model_first": items[raw_order[0]]["title"],
                    "recorded_first": items[observed[0]]["title"],
                    "model_first_grade": predicted[order[0]]["grade"],
                    "model_reason": predicted[order[0]]["why"],
                })
            for local, original in enumerate(active):
                row = predicted[local]
                fails = [key for key in ("named", "voice", "setup")
                         if row.get("research", {}).get(key) is False]
                if fails and not is_bad_grade(row["grade"]):
                    proxy_exclusions.append({
                        "archive": str(path.relative_to(root)), "round": number,
                        "title": items[original]["title"], "grade": row["grade"],
                        "proxy_labels": fails, "overall_reason": row["why"],
                    })
    counts["drafts_replaced_without_a_style_comparison"] = len(overwritten)
    counts["otherwise_rankable_candidates_excluded_by_proxy"] = len(proxy_exclusions)
    counts["unreadable_saved_rounds"] = len(unreadable)
    return {
        "scope": "mechanical replay of saved decisions; no model calls; no new human ratings",
        "counts": dict(counts), "top_changes": changed,
        "proxy_exclusions": proxy_exclusions, "overwritten_drafts": overwritten,
        "unreadable": unreadable, "sources": sources,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = audit(args.archive)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["counts"], ensure_ascii=False))
    return 1 if result["unreadable"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
