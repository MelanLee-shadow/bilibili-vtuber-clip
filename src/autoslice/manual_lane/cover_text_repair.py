"""Check the accepted pair's cover words before rendering; what is wrong with them sends the pair back to step 6's writer.

Only step 6's writer writes the title and its cover words, as one pair (60-title 13).  After the pick nothing rewrites the
cover words alone: a cover that misses its lines, was written for another landing, fails the deterministic text checks or
the fact judge, or gives the ending away goes back to the writer through cover_rewind (`words`), with why.  A spoiler
reading never stops a clip: when the shared retry budget is spent it is noted and the words go on."""
from __future__ import annotations

from collections.abc import Sequence
from . import cover_rewind, cover_spoiler, judge_reuse, title_authority
from .runner import Ctx, StepOutcome
from .state import CpaEvent


@judge_reuse.scoped("process")
def accepted_cover_text(ctx: Ctx, names: Sequence[str], title: str, cover_lines: list[str],
                         verdict: title_authority.JudgeVerdict, cpa_calls: list[CpaEvent], process: list[str],
                         other_landing: Sequence[str] = (), read_spoiler: bool = True
                         ) -> tuple[list[str], title_authority.JudgeVerdict, list[str]] | StepOutcome:
    """The accepted title's cover words as they are, or the outcome that sends the pair back to step 6 (cover_rewind).
    The spoiler reading (cover_spoiler.Reading, off for a published cover a revision keeps) reads them once the rest pass."""
    from .step6_title import _MISSING_COVER_REASON, _cover_lines_shape_ok, cover_text_problems, title_inputs

    _track, lines, srt_text = title_inputs(ctx, names)
    why = [*other_landing, *([] if _cover_lines_shape_ok(cover_lines) else [_MISSING_COVER_REASON])]
    why = why or [*cover_text_problems(ctx, cover_lines, srt_text), *verdict["fail_reasons"]]
    spoiled: list[str] = []
    if not why:
        spoiled = cover_spoiler.Reading(ctx, title, lines, cpa_calls, process, read_spoiler).why(cover_lines)
    if not why and not spoiled:
        return cover_lines, verdict, []
    retry = ctx.state.data.setdefault("cover_retry", {})
    if not why and (retry.get("spoiler_sent_back") or cover_rewind.sendbacks_left(ctx) <= 0):
        # a spoiler reading sends the pair back once and never stops the clip
        process.append(f"封面字被判说穿结尾，本轮退回次数已用完，按判读扣分不拦片：{' / '.join(cover_lines)}；{'；'.join(spoiled)[:200]}")
        return cover_lines, verdict, []
    if not why:
        retry["spoiler_sent_back"] = True
    reasons = [f"标题「{title}」配的封面字「{' / '.join(cover_lines)}」：{x}" for x in (why or spoiled)]
    note = "第 6 步核对封面字没过，退回写手把标题和封面字作为一对重写：" + "；".join(why or spoiled)[:400]
    return cover_rewind.request(ctx, note, by="title_cover", cpa=cpa_calls, process=[*process, note], words=reasons)
