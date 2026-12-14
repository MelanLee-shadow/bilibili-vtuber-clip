"""Step 6, after a round's candidates are checked: put them in the channel owner's order of taste.

The model's own `recommended` is often not the candidate the owner accepts.  So each round, once the deterministic checks
are done, one more call (purpose `title-pick`, the judge tier) is shown what he accepted and rejected clip by clip
(title_verdicts.corpus, the clip being written left out) and asked to put the passing candidates in his order, with the
grade he would give each and why (prompts/title_pick.md).  That order, not `recommended`, decides which candidate goes to
the fact judge first and which one is finally kept.

The complete ranking owns aesthetic tradeoffs. Research labels, a possible editor tail, and the blind reader's
spoiler warning remain evidence, not deterministic overrides of that order. In particular, a precise fan aside can
be good without quoting the transcript; word overlap cannot decide that.

The ranking is advice, not a gate on the step: when it cannot be had (the call fails, or the answer never fits the
contract) the round falls back to the model's own order, and says so.  A round with a single passing candidate has
nothing to rank and is not asked.

The lean chain does not ask: its writer ranks its own candidates in the answer that wrote them (`WriterPick`), and the
ranking below takes that order and those grades, the blind read's rejections and everything after it unchanged.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from . import channel, text_overlap
from .runner import Ctx
from .step_io import _render, ask_json

if TYPE_CHECKING:
    from .state import CpaEvent

PICK_PURPOSE = "title-pick"
MISSED_GRADE = "还可以"       # the grade of a candidate the lean writer left out of its ranking (rank_round)
# How the owner is called in the title skill's section 4 table of forms of address (the 称呼表): a title that ends on one
# of these followed by words of the editor's own is the failure the owner rejects.
EDITOR_NICKNAMES = tuple(str(n) for n in channel.text()["editor_nicknames"])   # what the editor, not she, calls her
CLAUSE_BREAKS = re.compile("[，？！]")
COVERAGE_MIN = 0.5            # below this share of the last clause's characters found in the subtitles, it is the editor's
BAD_GRADE = "差"              # predicted 差 exactly, or any grade containing 尤其差, is a rejection
WORST_GRADE = "尤其差"
# What the channel's title research measured to go with plays (cover-title research ; skill section 1): the
# ranking answers each per candidate. These observational labels are advice, not validated necessary conditions for
# a good title. Key -> what the rewrite feedback says about the concern.
RESEARCH = {"named": "认不出这句话是谁对谁说的", "voice": "语气是否贴合片内事实，是否有空泛评价或叙述视角跳变",
            "setup": "那句话字面读不懂，或会读错是谁的话"}


class PickItem(TypedDict):
    """What is recorded on one ranked candidate."""
    rank: int                 # 1 = first in the editor's overall order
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
    filtered: int             # legacy compatibility field; style labels no longer reorder candidates, always 0


@dataclass(frozen=True)
class PickBasis:
    """What the ranking prompt is written from: the clip's subtitles (for editor-tail diagnostics) and main line, and the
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


def pick_rules() -> str:
    """The ranking rules of prompts/title_pick.md (from 整体选择 up to the answer format) as they stand there: the lean
    chain's writer ranks by the same text, so there is one definition of the owner's taste."""
    return channel.prompt_section("title_pick.md", "## 整体选择", "只输出一个 JSON")


@dataclass(frozen=True)
class WriterPick:
    """The ranking the lean chain's writer gave in the answer that wrote the candidates (prompts/title_lean_writer.md):
    `order` is its `pick_order` and `picks` its `picks`, by label (o<k> the k-th draft of the answer, p<k> its polish);
    `labels` says which label each candidate of the round carries."""
    call_id: str                           # the writer's call
    labels: Mapping[int, str]              # candidate index -> label
    order: object                          # the answer's pick_order (a list of labels when it gave one)
    picks: Mapping[str, object]


def _writer_answer(writer: WriterPick, active_ids: Sequence[int]) -> tuple[dict[str, Any] | None, str]:
    """The writer's ranking of the candidates in `active_ids`, in the shape of the ranking call's answer (title_pick.md):
    (answer, "") or (None, why it gave none).  A candidate its pick_order does not list goes behind the listed ones in the
    round's order, graded MISSED_GRADE and said so; one listed without a grade is graded the same."""
    if not isinstance(writer.order, list):
        return None, "写手的答案没有 pick_order 列表"
    place: dict[str, int] = {}
    for label in writer.order:
        if isinstance(label, str) and label not in place:
            place[label] = len(place)
    labels = [writer.labels.get(i, "") for i in active_ids]
    ranked = sorted(range(len(active_ids)), key=lambda k: (place.get(labels[k], len(place)), k))
    predicted: list[dict[str, Any]] = []
    for k, label in enumerate(labels):
        item = writer.picks.get(label)
        item = item if isinstance(item, Mapping) else {}
        grade = str(item.get("grade") or "").strip()
        if label not in place:
            grade, why = MISSED_GRADE, "未被写手排到（它的 pick_order 没列这一条）"
        elif not grade:
            grade, why = MISSED_GRADE, "写手没有给这一条评级"
        else:
            why = str(item.get("why") or "")
        predicted.append({"index": k, "grade": grade, "why": why, "research": item.get("research")})
    return {"order": ranked, "predicted": predicted}, ""


def last_clause(body: str) -> str:
    parts = [p for p in CLAUSE_BREAKS.split(body.strip()) if p.strip()]
    return parts[-1] if parts else body


def editor_tail(body: str, subtitles: str) -> bool:
    """The title body's last clause names the owner by a nickname and is mostly not the clip's words: a character counts as
    the clip's when it lies in a pair of neighbouring characters found in the subtitles; under COVERAGE_MIN of the clause
    covered it is probably the editor's own remark. This is diagnostic only; a clause under two characters is not tagged."""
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
    """Use the editor's overall prediction, not one proxy label, to decide whether to rewrite a candidate."""
    if not item:
        return False
    return is_bad_grade(item["grade"])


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
    labels = {"PASS": "通过", "DOWNRANK": "悬念建议·可能说尽看点", "REJECT": "淘汰·路人看不懂"}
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
               landings: Sequence[object] | None = None, family_ids: Sequence[int] | None = None,
               writer_pick: WriterPick | None = None,
               covers: Sequence[Sequence[str]] | None = None) -> RoundPick:
    """Order one round's candidates.  `titles`/`bodies` are each candidate's whole title and its body (after the prefix),
    `passing` whether it passed the deterministic checks, `model_order` the model's own order (its recommendation first).
    When Step 6C blind-read verdicts are supplied, unreadable (`REJECT`) candidates are eliminated behind surviving ones
    (unless all are rejected). `DOWNRANK` is shown to the editor as advice, not imposed after the editor ranks.
    `landings` is
    each candidate's `landing` (the 1-based number of the clip's landing it is written on); the ranking sees it, so it
    can put the candidates on the clip's first (biggest) landing first.  `writer_pick`: the lean chain's writer already
    ranked its candidates (WriterPick); no ranking call is made and its order and grades stand in for the answer (an
    answer without a pick_order falls back to the model's own order like a failed call)."""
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
    n = len(active_ids)
    transcript_context = f"\n全片带说话人字幕（用于核对主看点、真实回应与情绪张力，不按句式淘汰）：\n{basis.transcript}" if basis.transcript else ""
    blind_read_context = _blind_read_block(active_ids, blind_read)
    if writer_pick is not None:
        call_id = writer_pick.call_id
        answer, reason = _writer_answer(writer_pick, active_ids)
    else:
        groups = {i: f"〔同稿组{family_ids[i] + 1}〕" if family_ids is not None else "" for i in active_ids}
        prompt = _render("title_pick.md", corpus=basis.corpus, main_line=basis.main_line, punchline=basis.punchline,
                         circle_context=f"\n{basis.circle}" if basis.circle else "",
                         transcript_context=transcript_context,
                         blind_read_context=blind_read_context,
                         candidates="\n".join(f"{k} {_landing_tag(landings, i)}{groups[i]}{titles[i]}"
                                              + (f" ‖ 封面：{' / '.join(covers[i])}" if covers and i < len(covers) and covers[i] else "")
                                              for k, i in enumerate(active_ids)))
        answer, reason = ask_json(ctx, call_id, prompt, purpose=PICK_PURPOSE, shape="TITLE_PICK_SHAPE", cpa_calls=cpa_calls,
                                  goes_on=True, json_object=True,
                                  problem=lambda value: answer_problem(value, n), unparseable="TITLE_PICK_UNPARSEABLE")
    if reason or not isinstance(answer, dict):
        return RoundPick(order=[*active_model, *([] if all_blind_rejected else rejected_ids), *rest],
                         call=PickCall(call_id=call_id, fell_back=True, reason=reason or "no answer", first="",
                                       first_grade="", filtered=0),
                         top_is_bad=all_blind_rejected)
    order = normalized_order(answer["order"], n)
    predicted = {p["index"]: p for p in answer["predicted"]}
    fails = {k: research_fail(predicted[k]) for k in range(n)}
    # The editor has seen the source and the blind-read concerns. Do not replace its overall choice with
    # lexicographic sorting on correlated style labels (or on subtitle overlap of a fan's closing remark).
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
                                   first_grade=items[first]["grade"], filtered=0),
                     top_is_bad=all_blind_rejected or is_bad_grade(items[first]["grade"]))


def process_line(call: PickCall, round_no: int) -> str:
    """The PROCESS line of one round that asked for a ranking."""
    if call["fell_back"]:
        return f"按口味排序未做成（{call['reason']}），本轮按模型自己的推荐（第 {round_no + 1} 轮）"
    return (f"按频道主口味排序：第一 {call['first']}（预测 {call['first_grade']}）；"
            f"保留整体排序，研究标签与悬念只作建议（第 {round_no + 1} 轮）")


def feedback_line(item: PickItem | None) -> str:
    """The line after a candidate in the rewrite feedback: what the owner is predicted to say of it."""
    if not item:
        return ""
    failed = "；排序参考（非否决）：" + "、".join(RESEARCH[k] for k in item["research_fail"]) if item.get("research_fail") else ""
    return f"按频道主的口味预测：{item['grade']} {item['why']}{failed}"
