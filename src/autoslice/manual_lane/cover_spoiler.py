"""Whether a cover text gives the clip's ending away, read once per cover text step 6 settles.

The title leaves the gap to the clip (频道的要求（skill section 四:）); the admin's reading of it for the cover text (U608 行政
2010-06-07, REQUIREMENTS §3): the cover text does not give away the ending's twist or answer either.  Skill
section 五 tells every cover writer so; this reading checks step 6's result against the subtitles
(prompts/cover_spoiler_read.md, a light reader like 6C's blind read) and sends a spoiling text back to the cover-text
rewrite with what it gave away.  It is a judgment, not a hard gate (§12 keeps five): when the rewrites run out, or the
reading does not come back, the lines go on and the step records it.

Witness 2010-06-04 (926880): title 「演绿茶约萱师傅？」, cover 「其实是拿下由菜！」, the clip's end reveals the very
same; only step 9's review caught it, and its fix did not reach the cover.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .step_io import _render, ask_json

if TYPE_CHECKING:
    from .runner import Ctx
    from .state import CpaEvent

PURPOSE = "cover-spoiler-read"
MARK = "封面字说穿了结尾"


def _problem(value: Any) -> str:
    if not isinstance(value, dict) or not isinstance(value.get("spoiled"), bool):
        return "spoiled must be bool"
    return "" if isinstance(value.get("reveals", ""), str) and isinstance(value.get("why", ""), str) else "reveals/why must be strings"


class Reading:
    """The spoiler reading of one step-6 cover-text settling.  `why(lines)` reads the lines once: [] when they leave
    the ending to the clip (or the reading is off), else the rewrite's reason, marked with MARK.  `soft(why)` is what is
    left of a final refusal once the reading's own reasons are taken out (they never stop the step), and records them."""

    def __init__(self, ctx: Ctx, title: str, context: str, cpa_calls: list[CpaEvent], process: list[str],
                 enabled: bool = True):
        self.ctx, self.title, self.context, self.cpa_calls, self.process = ctx, title, context, cpa_calls, process
        self.enabled, self.reads = enabled, 0      # off for a published cover a revision keeps

    def why(self, lines: Sequence[str]) -> list[str]:
        if not self.enabled or not lines:
            return []
        self.reads += 1
        prompt = _render("cover_spoiler_read.md", title=self.title, lines=" / ".join(lines), context=self.context)
        answer, reason = ask_json(self.ctx, f"cover-spoiler-read-{self.reads}", prompt, purpose=PURPOSE,
                                  problem=_problem, shape="COVER_SPOILER_SHAPE", cpa_calls=self.cpa_calls, goes_on=True)
        if reason:
            self.process.append(f"封面字剧透判读没做成（{reason[:160]}），封面字照常往下走")
            return []
        if not answer["spoiled"]:
            self.process.append(f"封面字剧透判读：没有说穿结尾（{' / '.join(lines)}）")
            return []
        said = f"「{answer['reveals']}」" if answer.get("reveals") else ""
        return [f"{MARK}{said}：{answer.get('why') or ''}。把缺口留给片子：可以交代前情、点出疑点或放不揭底的原话，"
                "不写出后面才揭晓的答案、真实目的或反转"]

    def soft(self, why: Sequence[str], lines: Sequence[str]) -> list[str]:
        left = [x for x in why if not x.startswith(MARK)]
        if len(left) < len(why):
            self.process.append(f"封面字改写用完仍被判说穿结尾，按判读扣分不拦片：{' / '.join(lines)}；"
                                f"{'；'.join(x for x in why if x.startswith(MARK))[:200]}")
        return left
