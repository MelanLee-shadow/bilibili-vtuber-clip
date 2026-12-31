"""Per-step budgets for the model calls of one clip: measure the outcome (how many calls a step made), not the size of the code.

The count is the lane's one record of retained physical replies (`cost_summary.summarize_clip`, the same rows the cost table in
PROCESS.md is made of): no second ledger.  Each call carries the pipeline step that made it.  A budget is the nearest-rank P90 of
the recent finished clips' per-step counts, written with its basis into `assets/manual_lane/step_call_budgets.v1.json` by
`pipeline_metrics budgets --write`.  A step over its budget is reported in the clip's PROCESS.md (the cost section) and in
REVIEW.md, the material step 9 seals; it never stops a clip.  Local OCR makes no provider call and is not counted.
"""
from __future__ import annotations

import json
import logging
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import cast

from src.autoslice.base.cpa_gemini_client import JsonMap, JsonObject

from . import cost_summary
from .cost_summary import Call
from .state import ClipData

LOG = logging.getLogger(__name__)

BUDGET_FILE = Path(__file__).resolve().parents[3] / "assets/manual_lane/step_call_budgets.v1.json"
SCHEMA = "manual-lane-step-call-budgets.v1"
QUANTILE = 0.9
DOC = ("Per-step call budgets of the manual lane (call_budget.py). budget = nearest-rank P90 of the per-clip physical call counts "
       "(cost_summary.summarize_clip, local OCR excluded) of the clips named in basis. Rebuild with `python -m "
       "src.autoslice.manual_lane.pipeline_metrics budgets --task-dir <task> --write`; an over-budget step is reported, never stopped.")


@dataclass(frozen=True)
class Over:
    step: str
    calls: int
    budget: int


@dataclass(frozen=True)
class Budgets:
    steps: Mapping[str, int]
    basis: str      # one line: which clips and which rule the numbers come from


def step_counts(calls: Iterable[Call]) -> dict[str, int]:
    """Physical provider calls per pipeline step; a call without a step is not counted."""
    return dict(Counter(c.step for c in calls if c.step and c.channel not in ("local_ocr", "azure_mai")))


def nearest_rank(values: Sequence[int], quantile: float = QUANTILE) -> int:
    if not values:
        raise ValueError("a percentile needs at least one value")
    ordered = sorted(values)
    return ordered[max(math.ceil(quantile * len(ordered)), 1) - 1]


def build_doc(per_clip: Mapping[str, Mapping[str, int]], built_at: str) -> JsonObject:
    """The budget file for these clips (cid -> step counts): per step the P90, with the median and maximum beside it."""
    if not per_clip:
        raise ValueError("no clips to build a budget from")
    steps: JsonObject = {}
    for step in sorted({s for counts in per_clip.values() for s in counts}):
        values = [counts.get(step, 0) for counts in per_clip.values()]
        steps[step] = {"budget": max(nearest_rank(values), 1), "median": nearest_rank(values, 0.5), "max": max(values)}
    basis: JsonObject = {
        "rule": f"nearest-rank P{round(QUANTILE * 100)} of per-clip call counts, zero where a clip made none in the step",
        "clips": list(per_clip), "built_at": built_at}
    return {"schema_version": SCHEMA, "_doc": DOC, "basis": basis, "steps": steps}


def _parse(doc: object, source: Path) -> Budgets:
    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA:
        raise ValueError(f"{source}: schema_version must be {SCHEMA}")
    raw, basis = doc.get("steps"), doc.get("basis")
    if not isinstance(raw, dict) or not isinstance(basis, dict) or not isinstance(basis.get("clips"), list):
        raise ValueError(f"{source}: needs steps and a basis naming its clips")
    steps: dict[str, int] = {}
    for step, row in raw.items():
        budget = row.get("budget") if isinstance(row, dict) else None
        if type(budget) is not int or budget < 1:
            raise ValueError(f"{source}: step {step} needs an integer budget of at least 1")
        steps[step] = budget
    return Budgets(steps, f"近 {len(basis['clips'])} 条正片 P{round(QUANTILE * 100)}，{basis.get('built_at', '')} 生成")


@lru_cache(maxsize=1)
def budgets() -> Budgets:
    """The budget file, checked once where it enters."""
    return _parse(json.loads(BUDGET_FILE.read_text(encoding="utf-8")), BUDGET_FILE)


def over_counts(counts: Mapping[str, int], table: Budgets | None = None) -> list[Over]:
    table = table or budgets()
    return [Over(step, n, table.steps[step]) for step, n in sorted(counts.items()) if step in table.steps and n > table.steps[step]]


def over_budget(calls: Iterable[Call], table: Budgets | None = None) -> list[Over]:
    return over_counts(step_counts(calls), table)


def process_lines(calls: Sequence[Call], table: Budgets | None = None) -> list[str]:
    """The budget block of PROCESS.md's cost section: every step's count against its budget, then each overrun."""
    table = table or budgets()
    counts = step_counts(calls)
    shown = "；".join(f"{step} {n}/{table.steps[step]}" if step in table.steps else f"{step} {n}/无预算"
                      for step, n in sorted(counts.items()))
    lines = [f"调用次数预算（{table.basis}），各步实际/预算：{shown or '无调用'}。"]
    lines += [f"**调用次数超预算**：{o.step} 步 {o.calls} 次，预算 {o.budget}（多 {o.calls - o.budget}）。超额只报告，不停片。"
              for o in over_budget(calls, table)]
    return lines


def review_lines(calls: Sequence[Call], table: Budgets | None = None) -> list[str]:
    """What REVIEW.md says: only the overruns, so a clip within budget leaves the sealed material unchanged."""
    table = table or budgets()
    return [f"调用次数超预算：{o.step} 步 {o.calls} 次，预算 {o.budget}（{table.basis}）；只报告，未停片，明细见 PROCESS.md 花费汇总。"
            for o in over_budget(calls, table)]


def review_note(state: ClipData | JsonMap, record: object, clip_dir: Path) -> list[str]:
    """`review_lines` for the review step 9 is making: the clip's retained calls plus `record`, the review's own calls, which are
    not in the state yet.  Optional reporting: a failure here is logged and never stops the review."""
    try:
        return review_lines(cost_summary.summarize_clip(cast(JsonMap, {**state, "review": record}), clip_dir, text_receipts={}))
    except Exception as exc:  # noqa: BLE001 - the budget report is not a gate on the recorded review
        LOG.warning("调用次数预算未能写入 REVIEW.md %s (%s)", clip_dir.name, type(exc).__name__)
        return []
