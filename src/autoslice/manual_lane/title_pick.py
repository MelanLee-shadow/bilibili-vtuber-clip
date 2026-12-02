"""Step 6, after a round's candidates are checked: put them in the channel owner's order of taste.

The model's own `recommended` is often not the candidate the owner accepts.  So each round, once the deterministic checks
are done, one more call (purpose `title-pick`, the judge tier) is shown what he accepted and rejected clip by clip
(title_verdicts.corpus, the clip being written left out) and asked to put the passing candidates in his order, with the
grade he would give each and why (prompts/title_pick.md).  That order, not `recommended`, decides which candidate goes to
the fact judge first and which one is finally kept.

Before the order is used, candidates that end on the editor's own remark (an owner nickname plus words the clip never
said) go to the back (`editor_tail`): the owner rejects that tail however the rest reads.  The filter is deterministic.

The ranking is advice, not a gate on the step: when it cannot be had (the call fails, or the answer never fits the
contract) the round falls back to the model's own order, and says so.  A round with a single passing candidate has
nothing to rank and is not asked.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NotRequired, TypedDict

from . import channel, text_overlap
from .runner import Ctx
from .step_io import _render, ask_json

if TYPE_CHECKING:
    from .state import CpaEvent

PICK_PURPOSE = "title-pick"
# How the owner is called in the title skill's section 4 table of forms of address (the 称呼表): a title that ends on one
# of these followed by words of the editor's own is the failure the owner rejects.
EDITOR_NICKNAMES = tuple(str(n) for n in channel.text()["editor_nicknames"])   # what the editor, not she, calls her
CLAUSE_BREAKS = re.compile("[，？！]")
COVERAGE_MIN = 0.5            # below this share of the last clause's characters found in the subtitles, it is the editor's
BAD_GRADE = "差"              # predicted 差 exactly, or any grade containing 尤其差, is a rejection
WORST_GRADE = "尤其差"
# What the channel's title research measured to go with plays (cover-title research ; skill section 1): the
# ranking answers each per candidate, and a candidate that fails one goes behind those that fail none (the channel's request).  Key -> what the rewrite feedback says of a failure.
RESEARCH = {"named": "认不出这句话是谁对谁说的", "voice": "有编辑的评语、抬杠式反问，或半路换成第三人称；落点要是片里的话",
            "setup": "那句话字面读不懂，或会读错是谁的话"}


class PickItem(TypedDict):
    """What is recorded on one ranked candidate."""
    rank: int                 # 1 = first of the round's ranked candidates (the filtered ones after the others)
    grade: str                # the grade the owner is predicted to give
    why: str
    editor_tail: bool
    research_fail: NotRequired[list[str]]     # the RESEARCH items it fails (absent when none)


class PickCall(TypedDict):
    """What is recorded on a round that asked for a ranking."""
    call_id: str
    fell_back: bool           # True: the ranking could not be had and the round used the model's own order
    reason: str               # why it fell back ("" when it did not)
    first: str                # the title ranked first ("" on a fall back)
    first_grade: str
    filtered: int             # how many candidates were put at the back as editor_tail


@dataclass(frozen=True)
class PickBasis:
    """What the ranking prompt is written from: the clip's subtitles (for the editor-tail filter) and main line, and the
    owner's verdicts on the other clips."""
    subtitles: str
    main_line: str
    punchline: str
    corpus: str
    circle: str = ""          # circle_context.block: background of the references the main line needs ("" when none)
    transcript: str = ""      # numbered speaker lines so Top-1 picker can verify tone/emotion and avoid flat excuses


@dataclass(frozen=True)
class RoundPick:
    order: list[int]          # every candidate of the round: ranked passing ones, then the others in the model's order
    items: dict[int, PickItem] = field(default_factory=dict)
    call: PickCall | None = None        # None: no ranking was asked (fewer than two passing candidates)
    top_is_bad: bool = False            # the first-ranked candidate is predicted to be rejected


def last_clause(body: str) -> str:
    parts = [p for p in CLAUSE_BREAKS.split(body.strip()) if p.strip()]
    return parts[-1] if parts else body


def editor_tail(body: str, subtitles: str) -> bool:
    """The title body's last clause names the owner by a nickname and is mostly not the clip's words: a character counts as
    the clip's when it lies in a pair of neighbouring characters found in the subtitles; under COVERAGE_MIN of the clause
    covered it is the editor's own remark.  A clause under two characters is never filtered."""
    clause = last_clause(body)
    if not any(n in clause for n in EDITOR_NICKNAMES):
        return False
    chars, said = text_overlap.key(clause), text_overlap.key(subtitles)
    if len(chars) < 2:
        return False
    pairs = {said[i:i + 2] for i in range(len(said) - 1)}
    covered = sum(1 for i in range(len(chars))
                  if (i >= 1 and chars[i - 1:i + 1] in pairs) or (i + 1 < len(chars) and chars[i:i + 2] in pairs))
    return covered / len(chars) < COVERAGE_MIN


def research_fail(predicted: object) -> list[str]:
    """The RESEARCH items a ranking answer says a candidate fails (an answer without `research` fails none)."""
    got = predicted.get("research") if isinstance(predicted, dict) else None
    return [key for key in RESEARCH if isinstance(got, dict) and got.get(key) is False]


def is_bad_grade(grade: str) -> bool:
    text = grade.strip()
    return WORST_GRADE in text or text == BAD_GRADE


def predicted_bad(item: PickItem | None) -> bool:
    """The ranking predicts the owner rejects this candidate (差, 尤其差) or that it fails what the research measured; a
    candidate without a ranking (a round with one passing candidate, the owner's own body) is not."""
    if not item:
        return False
    return is_bad_grade(item["grade"]) or bool(item.get("research_fail"))


def answer_problem(value: object, n: int) -> str:
    """Why the ranking answer is not usable, or "": an object with `order` (a list; what is missing, repeated or out of
    range in it is mended by `normalized_order`) and `predicted`, one object per candidate with its whole `index`, a
    `grade` and a `why`."""
    if not isinstance(value, dict):
        return "not an object"
    if not isinstance(value.get("order"), list):
        return "order is not a list"
    predicted = value.get("predicted")
    if not isinstance(predicted, list) or len(predicted) != n:
        return f"predicted is not a list of {n}"
    seen: set[int] = set()
    for item in predicted:
        if not isinstance(item, dict):
            return "a predicted item is not an object"
        index = item.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < n or index in seen:
            return f"bad or repeated index {index!r}"
        seen.add(index)
        if not isinstance(item.get("grade"), str) or not item["grade"].strip():
            return f"grade missing (index {index})"
        if not isinstance(item.get("why"), str):
            return f"why is not a string (index {index})"
    return ""


def normalized_order(order: Sequence[object], n: int) -> list[int]:
    """The order with repeats and out-of-range entries dropped and what is missing put at the end."""
    out: list[int] = []
    for x in order:
        if isinstance(x, int) and not isinstance(x, bool) and 0 <= x < n and x not in out:
            out.append(x)
    return out + [i for i in range(n) if i not in out]


def _blind_verdict(reading: Mapping[str, object] | None) -> str:
    if not isinstance(reading, Mapping):
        return "PASS"
    if reading.get("understandable") is False:
        return "REJECT"
    verdict = str(reading.get("verdict") or "").strip().upper()
    if verdict == "REJECT":
        return "REJECT"
    if reading.get("spoiled") is True or verdict == "DOWNRANK":
        return "DOWNRANK"
    return "PASS"


def _blind_read_block(ids: Sequence[int], blind_read: Mapping[int, Mapping[str, object]] | None) -> str:
    if not blind_read:
        return ""
    labels = {"PASS": "通过", "DOWNRANK": "降权·全剧透无悬念", "REJECT": "淘汰·路人看不懂"}
    lines: list[str] = []
    for k, orig in enumerate(ids):
        reading = blind_read.get(orig)
        if not isinstance(reading, Mapping):
            continue
        verdict = _blind_verdict(reading)
        why = str(reading.get("why") or "").strip()
        lines.append(f"- 候选 #{k}：[{labels[verdict]}]{' ' + why if why else ''}")
    return ("\n零上下文路人盲读结果（仅看前缀与标题，不看字幕）：\n" + "\n".join(lines)) if lines else ""


def _landing_tag(landings: Sequence[object] | None, i: int) -> str:
    """`〔第N下〕` before a candidate in the ranking prompt: which landing it is written on ('' when not named)."""
    n = landings[i] if landings is not None and i < len(landings) else None
    return f"〔第{n}下〕" if isinstance(n, int) and not isinstance(n, bool) and n >= 1 else ""


def rank_round(ctx: Ctx, call_id: str, basis: PickBasis, *, titles: Sequence[str], bodies: Sequence[str],
               passing: Sequence[bool], model_order: Sequence[int], cpa_calls: list[CpaEvent],
               blind_read: Mapping[int, Mapping[str, object]] | None = None,
               landings: Sequence[object] | None = None) -> RoundPick:
    """Order one round's candidates.  `titles`/`bodies` are each candidate's whole title and its body (after the prefix),
    `passing` whether it passed the deterministic checks, `model_order` the model's own order (its recommendation first).
    When Step 6C blind-read verdicts are supplied, unreadable (`REJECT`) candidates are eliminated behind surviving ones
    (unless all are rejected) and `DOWNRANK` (spoiled) candidates are demoted behind `PASS` candidates.  `landings` is
    each candidate's `landing` (the 1-based number of the clip's landing it is written on); the ranking sees it, so it
    can put the candidates on the clip's first (biggest) landing first."""
    ranked_ids = [i for i in range(len(titles)) if passing[i]]
    model_ranked = [i for i in model_order if passing[i]]
    rest = [i for i in model_order if not passing[i]]
    if len(ranked_ids) < 2:
        return RoundPick(order=[*model_ranked, *rest])
    rejected_ids = [i for i in ranked_ids if blind_read and _blind_verdict(blind_read.get(i)) == "REJECT"]
    surviving_ids = [i for i in ranked_ids if i not in rejected_ids]
    all_blind_rejected = bool(rejected_ids) and not surviving_ids
    if surviving_ids and len(surviving_ids) == 1:
        return RoundPick(order=[*surviving_ids, *rejected_ids, *rest])
    active_ids = surviving_ids if surviving_ids else ranked_ids
    active_model = [i for i in model_ranked if i in active_ids]
    tails = [editor_tail(bodies[i], basis.subtitles) for i in active_ids]
    if all(tails):
        tails = [False] * len(active_ids)          # nothing left to choose from: none is filtered
    downranked = [bool(blind_read) and _blind_verdict(blind_read.get(i)) == "DOWNRANK" for i in active_ids]
    if all(downranked):
        downranked = [False] * len(active_ids)
    n = len(active_ids)
    transcript_context = f"\n全片带说话人字幕（用于核对情绪张力、荒诞画面并剔除讲道理辩解句）：\n{basis.transcript}" if basis.transcript else ""
    blind_read_context = _blind_read_block(active_ids, blind_read)
    prompt = _render("title_pick.md", corpus=basis.corpus, main_line=basis.main_line, punchline=basis.punchline,
                     circle_context=f"\n{basis.circle}" if basis.circle else "",
                     transcript_context=transcript_context,
                     blind_read_context=blind_read_context,
                     candidates="\n".join(f"{k} {_landing_tag(landings, i)}{titles[i]}" for k, i in enumerate(active_ids)))
    answer, reason = ask_json(ctx, call_id, prompt, purpose=PICK_PURPOSE, shape="TITLE_PICK_SHAPE", cpa_calls=cpa_calls,
                              goes_on=True,
                              problem=lambda value: answer_problem(value, n), unparseable="TITLE_PICK_UNPARSEABLE")
    if reason or not isinstance(answer, dict):
        return RoundPick(order=[*active_model, *([] if all_blind_rejected else rejected_ids), *rest],
                         call=PickCall(call_id=call_id, fell_back=True, reason=reason or "no answer", first="",
                                       first_grade="", filtered=0),
                         top_is_bad=all_blind_rejected)
    order = normalized_order(answer["order"], n)
    predicted = {p["index"]: p for p in answer["predicted"]}
    fails = {k: research_fail(predicted[k]) for k in range(n)}
    order = [k for k in order if not downranked[k]] + [k for k in order if downranked[k]]
    order = [k for k in order if not fails[k]] + [k for k in order if fails[k]]      # what the research measured first
    order = [k for k in order if not tails[k]] + [k for k in order if tails[k]]
    items = {active_ids[k]: PickItem(rank=place, grade=str(predicted[k]["grade"]).strip(), why=str(predicted[k]["why"]),
                                     editor_tail=tails[k])
             for place, k in enumerate(order, 1)}
    for k, failed in fails.items():
        if failed:
            items[active_ids[k]]["research_fail"] = failed
    first = active_ids[order[0]]
    return RoundPick(order=[*(active_ids[k] for k in order), *([] if all_blind_rejected else rejected_ids), *rest],
                     items=items,
                     call=PickCall(call_id=call_id, fell_back=False, reason="", first=titles[first],
                                   first_grade=items[first]["grade"], filtered=sum(tails)),
                     top_is_bad=all_blind_rejected or is_bad_grade(items[first]["grade"]) or bool(fails[order[0]]))


def process_line(call: PickCall, round_no: int) -> str:
    """The PROCESS line of one round that asked for a ranking."""
    if call["fell_back"]:
        return f"按口味排序未做成（{call['reason']}），本轮按模型自己的推荐（第 {round_no + 1} 轮）"
    return (f"按频道主口味排序：第一 {call['first']}（预测 {call['first_grade']}）；"
            f"筛掉自拟评语收尾 {call['filtered']} 条（第 {round_no + 1} 轮）")


def feedback_line(item: PickItem | None) -> str:
    """The line after a candidate in the rewrite feedback: what the owner is predicted to say of it."""
    if not item:
        return ""
    failed = "；调研量过的几项没过：" + "、".join(RESEARCH[k] for k in item["research_fail"]) if item.get("research_fail") else ""
    return f"按频道主的口味预测：{item['grade']} {item['why']}{failed}"
