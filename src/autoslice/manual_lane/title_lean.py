"""The parts of step 6's title chain that only the lean chain has (lane_rules title_pipeline.chain = "lean", admin
2010-06-10 after the owner's blind test): the writer's prompt with the subtitles first, its polish and its owner-taste
labels answered in the same call, the judges' 看点-layer order, and the count of model calls a chain made (both chains
record it)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from . import title_pick, title_polish
from .step_io import _render

if TYPE_CHECKING:
    from .runner import StepOutcome
    from .state import CpaEvent
    from .step6_title import LandingCoverage, PolishCall, TitleCandidate

SUBTITLES_POINTER = "（全片字幕见本提示最前面的「全片字幕」一节）"   # title.md's subtitles slot under the lean chain
WRITER_POLISH_NOTE = "写手同一次回答里的润色"
CHAIN_CALL_NAMES = (("读片", ("title-read", "title-merge")), ("圈内语境", ("title-context",)), ("写手", ("title",)),
                    ("润色", ("title-polish",)), ("盲读", ("title-blind-read",)), ("挑选", ("title-pick",)),
                    ("判官", ("title-judge",)))


def writer_prompt(body: str, lines: str) -> str:
    """The lean writer's prompt: the subtitles first, then title.md as rendered (`body`, its subtitles slot holding
    SUBTITLES_POINTER), then what the writer also answers: its polish, the landings' layers, the owner-taste pick."""
    return _render("title_lean_writer.md", polish_rules=title_polish.polish_rules(), pick_rules=title_pick.pick_rules(),
                   body=body, subtitles=lines)


def polish_from_writer(call_id: str, *, candidates: list[TitleCandidate], gen_indices: Sequence[int],
                       evaluate: Callable[[TitleCandidate, int], StepOutcome | None]) -> tuple[PolishCall, StepOutcome | None]:
    """The lean chain's polish: no call, each draft's `polished_title_body` from the writer's own answer, offered exactly as
    a polish call's (title_polish.offer_polishes; `call_id` is the writer's)."""
    items = {k: {"title_body": body if isinstance(body := candidates[i].get("polished_title_body"), str) else "",
                 "notes": WRITER_POLISH_NOTE} for k, i in enumerate(gen_indices)}
    changed, reverted, err = title_polish.offer_polishes(candidates, gen_indices, items, evaluate=evaluate)
    return ({"call_id": call_id, "fell_back": err is not None, "reason": err.note if err is not None else "",
             "changed": changed, "reverted": reverted}, err)


def writer_pick(call_id: str, answer: Mapping[str, Any], candidates: Sequence[TitleCandidate],
                draft_no: Mapping[int, int]) -> title_pick.WriterPick:
    """What the writer's answer says of the owner-taste pick (`pick_order`, `picks`), for title_pick.rank_round to rank
    the round by in place of a pick call."""
    picks = answer.get("picks")
    return title_pick.WriterPick(call_id=call_id, labels=writer_labels(candidates, draft_no),
                                 order=answer.get("pick_order"), picks=picks if isinstance(picks, dict) else {})


def writer_labels(candidates: Sequence[TitleCandidate], draft_no: Mapping[int, int]) -> dict[int, str]:
    """The labels the lean writer ranks by (prompts/title_lean_writer.md) for each candidate of the round: o<k> the draft
    that stood k-th in its answer, p<k> its polish (when one was offered beside it).  `draft_no`: candidate index -> k."""
    labels = {i: f"o{k}" for i, k in draft_no.items()}
    for j, cand in enumerate(candidates):
        if "polish_of" in cand and cand["polish_of"] in draft_no:
            labels[j] = f"p{draft_no[cand['polish_of']]}"
    return labels


def on_layer_first(order: Sequence[int], candidates: Sequence[Mapping[str, Any]], coverage: LandingCoverage) -> list[int]:
    """The lean chain's judges' order: candidates on a higher 看点 layer first (a smaller number), within a layer those on
    a landing the selection pointed at, then the taste order; a candidate on no landing of the reading goes after all of
    them.  A reading with a landing that names no layer gives no layer order: then only the selection's landings go
    first, as step6_title.on_picked_landing_first orders."""
    layers = coverage["layers"]
    ranked = bool(layers) and None not in layers
    picked = set(coverage["picked"])
    deepest = max(n for n in layers if n is not None) + 1 if ranked else 0

    def key(i: int) -> tuple[int, bool]:
        n = candidates[i].get("landing")
        on_landing = ranked and isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(layers)
        return (layers[n - 1] or 0 if on_landing else deepest, n not in picked)
    return sorted(order, key=key)


def chain_call_counts(calls: Sequence[CpaEvent]) -> dict[str, int]:
    """{purpose: number of model calls} of the title chain's records (a cached answer is no call)."""
    counts: dict[str, int] = {}
    for call in calls:
        purpose = call.get("purpose")
        if purpose and not call.get("cached"):
            counts[purpose] = counts.get(purpose, 0) + 1
    return counts


def chain_calls_line(chain: str, counts: Mapping[str, int]) -> str:
    """The PROCESS line of how many model calls the chain made, by what they were for (the lean chain's one judge is the
    fact judge)."""
    parts = [f"{'事实判官' if chain == 'lean' and purposes == ('title-judge',) else name} {n}"
             for name, purposes in CHAIN_CALL_NAMES if (n := sum(counts.get(p, 0) for p in purposes))]
    known = {p for _name, purposes in CHAIN_CALL_NAMES for p in purposes}
    parts += [f"{p} {n}" for p, n in counts.items() if p not in known]
    return f"标题链（{chain}）调用 {sum(counts.values())} 次：" + ("、".join(parts) or "无")
