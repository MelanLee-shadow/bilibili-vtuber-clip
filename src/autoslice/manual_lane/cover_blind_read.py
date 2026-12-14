"""Isolated zero-context blind reads for a candidate `(title, cover)` pair (`cover_blind_read.md` + `title_blind_read.md`).

V4.6 invariants:
1. One candidate = one `(title, cover)` pair, written ONLY by step 6's writer.  No downstream helper locks a title and
   rewrites the cover words behind the writer's back (`mend_winner_cover` removed).
2. Zero sibling leakage: on the production `lean` chain, only the candidate pair at the head of `iter_round_tries` is
   blind-read, in two isolated 1-item calls dispatched in parallel before spending any judge calls:
   - `cover-blind-read-*`: sees ONLY `{host}` and this pair's cover words (standalone zero-context comprehension).
   - `title-blind-read-*`: sees ONLY `{host}` and this pair's whole card (`【前缀】标题 ‖ 封面`), checking comprehension
     and speaker-switch clarity (`换声可辨`).
   If either rejects, the pair is skipped unjudged and the exact reasons feed the next round's pair writer if needed.
"""
from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from typing import TYPE_CHECKING, Any

from . import parallel, title_blind_read, title_pair
from .step_io import _render, ask_json

if TYPE_CHECKING:
    from .runner import Ctx
    from .state import CpaEvent

SHAPE = "COVER_BLIND_READ_SHAPE"
FEEDBACK = "封面零上下文盲读：看不懂（淘汰）{why}"


def answer_problem(value: object, n: int = 1) -> str:
    """Validate `{"readings": [{"index": 0..n-1, "understandable": bool, "verdict": "PASS"|"REJECT", "why": str}]}`."""
    items = value.get("readings") if isinstance(value, dict) else None
    if not isinstance(items, list) or len(items) != n:
        return f"readings is not a list of {n}"
    seen: set[int] = set()
    for item in items:
        idx = item.get("index") if isinstance(item, dict) else None
        if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < n or idx in seen:
            return f"bad or repeated index {idx!r}"
        seen.add(idx)
        if not isinstance(item.get("understandable"), bool):
            return f"understandable must be bool (index {idx})"
        if str(item.get("verdict") or "").strip().upper() not in {"PASS", "REJECT"}:
            return f"invalid verdict {item.get('verdict')!r} (index {idx})"
        if not isinstance(item.get("why"), str):
            return f"why is not a string (index {idx})"
    return ""


def read_one(ctx: Ctx, call_id: str, lines: Sequence[str], cpa_calls: list[CpaEvent]) -> tuple[dict[str, Any] | None, str]:
    """Zero-context blind read of ONE cover (`lines` joined by ` / `).  Passes ONLY `{host}` and `0 <cover>`."""
    text = " / ".join(str(x).strip() for x in lines if str(x).strip())
    if not text:
        return None, ""
    prompt = _render("cover_blind_read.md", covers=f"0 {text}")
    answer, reason = ask_json(ctx, call_id, prompt, purpose=title_blind_read.PURPOSE, shape=SHAPE,
                              cpa_calls=cpa_calls, goes_on=True, problem=lambda v: answer_problem(v, 1),
                              unparseable="COVER_BLIND_READ_UNPARSEABLE")
    if reason or not isinstance(answer, dict):
        return None, f"封面零上下文盲读未做成（{reason or 'no answer'}），按原封面继续"
    item = answer["readings"][0]
    ok = bool(item["understandable"]) and str(item["verdict"]).strip().upper() != "REJECT"
    return {"understandable": ok, "verdict": "PASS" if ok else "REJECT", "why": str(item.get("why") or "").strip()}, ""


def read_candidate(ctx: Ctx, call_id: str, cand: MutableMapping[str, Any], fallback_cover: Sequence[str],
                   cpa_calls: list[CpaEvent], notes: list[str]) -> dict[str, Any] | None:
    """Isolated 1-cover blind read on `cand`'s cover words."""
    base_lines = title_pair.cand_cover_lines(cand, fallback_cover)
    res, warn = read_one(ctx, call_id, base_lines, cpa_calls)
    if warn:
        notes.append(warn)
        return None
    if res is not None:
        cand["cover_blind_read"] = res
    return res


def check_pair_lazy(
    ctx: Ctx,
    *,
    round_no: int,
    try_k: int,
    cand: MutableMapping[str, Any],
    fallback_cover: Sequence[str],
    check_card: bool,
    cpa_calls: list[CpaEvent],
    notes: list[str],
) -> bool:
    """Run isolated zero-context blind reads for ONE candidate pair BEFORE dispatching judges.
    When `check_card` is True (`lean` chain), dispatches isolated cover blind-read and isolated whole-card blind-read
    in parallel.  Returns True when readable (or blind read unavailable), False when rejected."""
    suffix = f"r{round_no}" + (f"c{try_k + 1}" if try_k else "")
    cov_lines = title_pair.cand_cover_lines(cand, fallback_cover)
    if not check_card:
        c_res = read_candidate(ctx, f"cover-blind-read-{suffix}", cand, fallback_cover, cpa_calls, notes)
        return c_res is None or c_res["verdict"] != "REJECT"

    tasks = [("cover", f"cover-blind-read-{suffix}"), ("card", f"title-blind-read-{suffix}")]
    sub_calls: dict[str, list[CpaEvent]] = {"cover": [], "card": []}
    sub_notes: dict[str, list[str]] = {"cover": [], "card": []}

    def run_one(item: tuple[str, str]) -> tuple[str, Any, str]:
        kind, cid = item
        if kind == "cover":
            r = read_candidate(ctx, cid, cand, fallback_cover, sub_calls[kind], sub_notes[kind])
            return kind, r, ""
        card_res, warn = title_blind_read.read_card_one(
            ctx, cid, title=str(cand["title"]), cover_lines=cov_lines, cpa_calls=sub_calls[kind]
        )
        return kind, card_res, warn

    results = parallel.run(tasks, run_one, provider="cpa")
    for kind in ("card", "cover"):
        cpa_calls.extend(sub_calls[kind])
        notes.extend(sub_notes[kind])
    for kind, res, warn in results:
        if warn:
            notes.append(warn)
        elif kind == "card" and res is not None:
            cand["blind_read"] = res
    return not title_pair.blind_rejected(cand)


def feedback_lines(cand: Any) -> list[str]:
    """Rewrite feedback line when a candidate failed cover blind read ([] otherwise)."""
    return [FEEDBACK.format(why=f" — {why}" if (why := title_pair.cover_blind_why(cand)) else "")] if title_pair.cover_unreadable(cand) else []
