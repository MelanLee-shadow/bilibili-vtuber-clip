#!/usr/bin/env python3
"""Run the real fact judge on the exaggeration cases (tests/manual_lane/exaggeration_judge_cases.json) and report how
often it gives the expected verdict, and how often its runs agree with each other.

The judge prompt is the deployed one (title_authority.judge_prompt: the projection's template, rules and exaggeration
boundary).  The call goes through scripts/llm_via_cpa.sh, the repo's one local text door: it asks Antigravity (the
subscription, no charge) first and only a failure there goes on to CPA with the same model, the same order as every other
text call.  This script opens no channel of its own; a call that fails on every channel counts as missing.
Not part of the test suite (it calls a model): `python3 scripts/eval_exaggeration_judge.py --runs 3 --out DIR`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.autoslice.manual_lane import title_authority
from src.autoslice.manual_lane.srt_text import _json_from_text

CASES = ROOT / "tests" / "manual_lane" / "exaggeration_judge_cases.json"
LLM_DOOR = ROOT / "scripts" / "llm_via_cpa.sh"


def load_cases() -> list[dict[str, str]]:
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def render(case: dict[str, str]) -> str:
    prompt, _ = title_authority.judge_prompt(
        case["subtitle"], case["title"], ["", ""], participants=case["participants"].split("、"),
        premise=case["premise"], exaggeration_support=case["exaggeration_support"])
    return prompt


def ask(prompt: str, model: str, effort: str, timeout: int) -> str:
    """The prompt's answer through the repo's one text door (Antigravity first, CPA with the same model after it)."""
    with tempfile.TemporaryDirectory() as tmp:
        prompt_file, answer_file = Path(tmp) / "prompt.txt", Path(tmp) / "answer.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        done = subprocess.run(["bash", str(LLM_DOOR), str(prompt_file), str(answer_file), model, effort, "1", "--exact-model"],
                              capture_output=True, text=True, timeout=timeout, check=False)
        if done.returncode != 0 or not answer_file.exists():
            raise RuntimeError(f"llm_via_cpa.sh rc={done.returncode}: {done.stderr.strip()[-200:]}")
        return answer_file.read_text(encoding="utf-8")


def one_run(case: dict[str, str], model: str, effort: str, timeout: int) -> dict[str, object]:
    try:
        text = ask(render(case), model, effort, timeout)
        verdict = title_authority.judge_verdict(_json_from_text(text))
    except Exception as exc:    # an unreadable or missing answer is no verdict: counted as missing, never as a FAIL
        return {"verdict": None, "error": f"{type(exc).__name__}: {exc}"[:300]}
    return {"verdict": verdict["overall"], "hit_rule": verdict["hit_rule"], "reasons": verdict["fail_reasons"]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--model", default="gemini-4-neon", help="the title-judge model of lane_rules.json")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    cases = load_cases()
    jobs = [(case, run) for case in cases for run in range(args.runs)]
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda j: one_run(j[0], args.model, args.effort, args.timeout), jobs))
    by_case: dict[str, list[dict[str, object]]] = {c["id"]: [] for c in cases}
    for (case, _), result in zip(jobs, results, strict=True):
        by_case[case["id"]].append(result)
    args.out.mkdir(parents=True, exist_ok=True)
    report = []
    for case in cases:
        runs = by_case[case["id"]]
        got = [r["verdict"] for r in runs]
        right = sum(1 for g in got if g == case["expect"])
        report.append({"id": case["id"], "group": case["group"], "title": case["title"], "expect": case["expect"],
                       "verdicts": got, "right": right, "of": len(got), "runs": runs})
    (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for group in ("supported", "invented", "guest_label"):
        rows = [r for r in report if r["group"] == group]
        right, total = sum(r["right"] for r in rows), sum(r["of"] for r in rows)
        agree = sum(1 for r in rows if len({v for v in r["verdicts"]}) == 1)
        print(f"{group}: 判对 {right}/{total} 次；{agree}/{len(rows)} 个判例三遍一致")
    for r in report:
        print(f"  {r['id']} 期望 {r['expect']} 实际 {r['verdicts']}  {r['title']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
