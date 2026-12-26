"""Step 6. Fold the accepted words once for all candidates, then once more on measured overflow."""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from src.autoslice.base.cpa_gemini_client import JsonValue
    from .runner import Ctx
    from .state import CpaEvent
    from .step6_cover_round import Cover
    from .step6_cover_types import CoverCandidate, CoverPlan, CoverRenderResult, FoldBlock, StackReview

from .step_io import _render, ask_json

MAX_ROWS = 6
CLOSING = "，。！？、；：…,.!?;:）)”」』～~—】》"
OPENING = "（(“「『【《"


def needed(lines: Sequence[str], *, owner: bool) -> bool:
    from .step6_cover import cover_lines_overflow

    return owner or bool(cover_lines_overflow(lines))


class LayoutIntent(TypedDict):
    templates: list[dict[str, str]]
    tiers: dict[str, int]
    fresh_count: int
    index: int


def prefer_side(intent: LayoutIntent) -> None:
    """The two side windows already crop for a stack. Keep their history order and freshness tier.
    A separate-portrait composition needs its own guest window even when its words are stacked."""
    sides = [t for t in intent["templates"] if t["text"] in ("left", "right") and t["rows"] == "lines"]
    if sides:
        intent["templates"] = sides
        intent["fresh_count"] = sum(intent["tiers"][t["template_id"]] == 1 for t in sides)
        intent["index"] = 0


def groups_of(lines: Sequence[str], *, owner: bool) -> list[str]:
    if not owner:
        return list(lines)
    # Keep closing quotes and repeated sentence marks on the sentence they close.
    return [s.strip() for line in lines for s in re.findall(r".+?(?:[。！？!?][。！？!?）)”」』]*|$)", line, re.S) if s.strip()]


def checked_blocks(groups: Sequence[str], value: object) -> list[FoldBlock]:
    """A row consumes a verbatim prefix of exactly one group. Only whitespace at the cut may disappear."""
    rows = value.get("rows") if isinstance(value, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError(f"rows 应为非空数组，最多 {MAX_ROWS} 行")
    blocks: list[FoldBlock] = []
    i = 0
    for group in groups:
        rest = group.strip()
        start = i
        while rest:
            if i == len(rows) or not isinstance(rows[i], str):
                raise ValueError("封面字未抄全，或有非文字的行")
            row = rows[i]
            if not row or row != row.strip() or not rest.startswith(row):
                raise ValueError(f"第 {i + 1} 行改了字、空格或标点，或跨组")
            if row[0] in CLOSING or row[-1] in OPENING or row.endswith(("：", ":")):
                raise ValueError(f"第 {i + 1} 行标点或说话人前缀落单")
            if len("".join(row.split())) <= 2 and row != group.strip():
                raise ValueError(f"第 {i + 1} 行只有一两个字")
            rest = rest[len(row):].lstrip()
            i += 1
        blocks.append({"rows": rows[start:i], "punch": len(blocks) == len(groups) - 1})
    if i != len(rows):
        raise ValueError("原文之后多出了行")
    return blocks


def displayed(blocks: Sequence[FoldBlock]) -> tuple[list[str], str]:
    return [row for block in blocks for row in block["rows"]], "".join(blocks[-1]["rows"])


@dataclass
class Fold:
    groups: list[str]
    owner: bool
    blocks: list[FoldBlock] = field(default_factory=list)
    retried: bool = False

    def ask(self, ctx: Ctx, calls: list[CpaEvent], process: list[str], refusal: dict[str, JsonValue] | None = None) -> str:
        feedback = ""
        if refusal:
            self.retried = True
            feedback = ("上一次没有排下，请按实测字区重新折行。太宽的行要折短，高度不足时减少行数。"
                        "原文和分组不变。上一次的行和实测结果如下。\n"
                        + json.dumps({"previous_rows": displayed(self.blocks)[0], **refusal}, ensure_ascii=False))
            process.append(feedback)
        prompt = _render("cover_fold.md", feedback=feedback, groups=json.dumps(self.groups, ensure_ascii=False),
                         max_rows=str(MAX_ROWS))

        def problem(value: object) -> str:
            try:
                checked_blocks(self.groups, value)
            except ValueError as exc:
                return str(exc)
            return ""

        answer, why = ask_json(ctx, f"cover-fold-{2 if refusal else 1}", prompt, purpose="cover-fold",
                               cpa_calls=calls, problem=problem, shape="COVER_FOLD_INVALID", goes_on=False, json_object=True)
        if answer is None:
            return why
        self.blocks = checked_blocks(self.groups, answer)
        process.append("封面字折行：" + " / ".join(displayed(self.blocks)[0]))
        return ""

    def render(self, ctx: Ctx, plan: CoverPlan, calls: list[CpaEvent], process: list[str],
               draw: Callable[[], CoverRenderResult]) -> CoverRenderResult:
        """Reuse this fold across templates and frame changes. Only a measured refusal asks for another."""
        from .step6_cover_types import CoverRenderResult

        refusal = None
        while True:
            if not self.blocks or refusal:
                if why := self.ask(ctx, calls, process, refusal):
                    return CoverRenderResult(False, reason="COVER_FOLD_INVALID", note=why)
            plan["stack"] = {"owner_words": self.owner, "blocks": self.blocks}
            result = draw()
            capacity = result.capacity or {}
            refusal = capacity.get("stack_refusal")
            if self.retried or not refusal or not capacity["fits"]:
                return result
            calls.extend(result.cpa)
            process.extend(result.process)


def awaiting_owner(row: CoverCandidate) -> StackReview | None:
    render = row.get("render")
    stack = render["style_selection"].get("stack") if render and "style_selection" in render else None
    return stack if stack and stack.get("status") == "AWAITING_OWNER" else None


def owner_review(cv: Cover, lines: Sequence[str], identity: str) -> CoverRenderResult:
    """Keep the original candidate and its blind reading for review, never shorten or promote it."""
    from .step6_cover_types import CoverRenderResult

    notes, refusals = [], []
    for row in cv.log.rows:
        if row["status"] != "RENDERED":
            continue
        pending: StackReview = awaiting_owner(row) or {}
        if pending.get("refusal"):
            refusals.append(pending["refusal"])
        below = "、".join(pending.get("below_floor") or [])
        verdict = (cv.thumbs[row["id"]] if row["id"] in getattr(cv.log, "superseded", ()) and row["id"] in cv.thumbs
                   else cv.thumb(row["id"], lines, identity))
        notes.append(f"{row['id']}.png：" + (f"低于字号下限「{below}」，" if below else "")
                     + str(verdict.get("reason") or verdict["status"]))
    note = "频道主原文不改，候选留在 cover/cand/。" + "；".join(notes)
    def width(record: dict[str, JsonValue]) -> int:
        room = record["room"]
        if not isinstance(room, dict) or not isinstance(room["width_px"], int):
            raise ValueError("invalid measured stack width")
        return room["width_px"]

    best = max(refusals, key=width, default=None)
    return CoverRenderResult(False, reason="COVER_OWNER_REVIEW" if notes else "COVER_LAYOUT_INAPPLICABLE",
                             capacity={"stack_refusal": best, "fits": True} if best else None,
                             note=note, cpa=cv.calls, process=cv.process)
