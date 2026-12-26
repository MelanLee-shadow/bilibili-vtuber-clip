"""Step 6C: the zero-context blind read of one candidate card (`title_blind_read.md`): the title chain's isolated 1-card
pair read (`read_card_one`, asked by cover_blind_read)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypedDict

from .step_io import _render, ask_json

if TYPE_CHECKING:
    from .runner import Ctx
    from .state import CpaEvent

PURPOSE = "title-blind-read"


class BlindReadItem(TypedDict):
    understandable: bool
    spoiled: bool
    verdict: str                               # PASS | DOWNRANK | REJECT
    why: str


def blind_read_answer_problem(value: object, n: int) -> str:
    """Validate Step 6C `title_blind_read.md` JSON output: {"readings": [{"index", "understandable", "spoiled", ...}]}."""
    if not isinstance(value, dict):
        return "not an object"
    items = value.get("readings")
    if not isinstance(items, list) or len(items) != n:
        return f"readings is not a list of {n}"
    seen: set[int] = set()
    for item in items:
        if not isinstance(item, dict):
            return "a reading item is not an object"
        idx = item.get("index")
        if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < n or idx in seen:
            return f"bad or repeated index {idx!r}"
        seen.add(idx)
        if not isinstance(item.get("understandable"), bool):
            return f"understandable must be bool (index {idx})"
        if not isinstance(item.get("spoiled"), bool):
            return f"spoiled must be bool (index {idx})"
        verdict = str(item.get("verdict") or "").strip().upper()
        if verdict not in {"PASS", "DOWNRANK", "REJECT"}:
            return f"invalid verdict {item.get('verdict')!r} (index {idx})"
        if not isinstance(item.get("why"), str):
            return f"why is not a string (index {idx})"
    return ""


def _normalize_blind_reading(item: Mapping[str, object]) -> BlindReadItem:
    understandable = bool(item["understandable"])
    spoiled = bool(item["spoiled"])
    raw_verdict = str(item.get("verdict") or "").strip().upper()
    if not understandable or raw_verdict == "REJECT":
        verdict = "REJECT"
        understandable = False
    elif spoiled or raw_verdict == "DOWNRANK":
        verdict = "DOWNRANK"
        spoiled = True
    else:
        verdict = "PASS"
    return {"understandable": understandable, "spoiled": spoiled, "verdict": verdict,
            "why": str(item.get("why") or "").strip()}


def _ask_blind(ctx: Ctx, call_id: str, numbered: str, n: int, cpa_calls: list[CpaEvent]) -> tuple[Any, str]:
    prompt = _render("title_blind_read.md", candidates=numbered)
    return ask_json(ctx, call_id, prompt, purpose=PURPOSE, shape="TITLE_BLIND_READ_SHAPE",
                    cpa_calls=cpa_calls, goes_on=True,
                    problem=lambda v: blind_read_answer_problem(v, n),
                    unparseable="TITLE_BLIND_READ_UNPARSEABLE")


def read_card_one(
    ctx: Ctx,
    call_id: str,
    *,
    title: str,
    cover_lines: Sequence[str],
    cpa_calls: list[CpaEvent],
) -> tuple[BlindReadItem | None, str]:
    """Isolated zero-context blind read of ONE candidate card (`【前缀】标题 ‖ 封面：...`), zero sibling leakage."""
    cov = " / ".join(str(x).strip() for x in cover_lines if str(x).strip())
    card = f"0 {title}" + (f" ‖ 封面：{cov}" if cov else "")
    answer, reason = _ask_blind(ctx, call_id, card, 1, cpa_calls)
    if reason or not isinstance(answer, dict):
        return None, f"卡片零上下文盲读未做成（{reason or 'no answer'}），按原候选继续"
    return _normalize_blind_reading(answer["readings"][0]), ""
