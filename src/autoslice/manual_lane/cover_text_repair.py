"""Settle cover text before rendering, using the selected layout and existing rewrite budget."""
from __future__ import annotations

from collections.abc import Sequence
from . import cover_layout_feedback, cover_spoiler, judge_reuse, title_authority, title_understanding, writing_canon
from .runner import Ctx, StepOutcome
from .state import CpaEvent
from .step_io import _fail, _render, ask_json


@judge_reuse.scoped("process")
def accepted_cover_text(ctx: Ctx, names: Sequence[str], title: str, cover_lines: list[str],
                         verdict: title_authority.JudgeVerdict, cpa_calls: list[CpaEvent], process: list[str],
                         other_landing: Sequence[str] = (), read_spoiler: bool = True, exaggeration_support: str = ""
                         ) -> tuple[list[str], title_authority.JudgeVerdict, list[str]] | StepOutcome:
    """Settle the accepted title's cover words within the existing rewrite budget.  Once the checks and the fact
    judge pass, cover_spoiler.Reading reads the words once for a given-away ending (off for a published cover a
    revision keeps); a spoiling text goes back to the same rewrite with what it gave away, and is never a stop."""
    from .step6_title import (COVER_TEXT_FIXES, COVER_TEXT_NOT_ACCEPTED, _MISSING_COVER_REASON,
                              _cover_lines_shape_ok, _cover_words, _mend_problem, _written_problem,
                              cover_line, cover_line_limits, cover_text_problems, merge_judge_fallbacks,
                              title_inputs, title_judge)
    track, lines, srt_text = title_inputs(ctx, names)
    fb_models: list[str] = []
    write = [*other_landing, *([] if _cover_lines_shape_ok(cover_lines) else [_MISSING_COVER_REASON])]
    why = write or [*cover_text_problems(ctx, cover_lines, srt_text), *verdict["fail_reasons"]]
    base, found, spoil = list(cover_lines), [], cover_spoiler.Reading(ctx, title, lines, cpa_calls, process, read_spoiler)
    for attempt in range(1, COVER_TEXT_FIXES + 1):
        if not why and not (why := spoil.why(cover_lines)):      # the spoiler reading only once the rest pass
            return cover_lines, verdict, fb_models
        before = list(cover_lines)
        rules, _source = title_authority.cover_text_rules()
        found += [x for x in why if x not in found]
        caps = {"first_max": str(cover_line_limits()[0]), "punch_max": str(cover_line_limits()[1]),
                "pairing_line": title_understanding.clip_pairing_line(ctx)}
        intent = getattr(ctx, "_cover_layout_intent", None)
        template = cover_layout_feedback.current(intent) if intent else None
        target = template
        if write:
            prompt = _render("cover_text_write.md", title=title, lines=" / ".join(cover_lines) or "（没有）", context=lines,
                             reasons="\n".join(f"- {x}" for x in write), **caps)
            answer, reason = ask_json(ctx, f"cover-text-fix-{attempt}", (prompt + cover_layout_feedback.writer_instruction(ctx)).replace("{cover_text_rules}", rules),
                                      purpose="cover-text-fix", cpa_calls=cpa_calls, problem=_written_problem(),
                                      shape="COVER_TEXT_SHAPE", goes_on=False, json_object=True)
        elif template:
            rejected = []
            answer, invalid, unavailable = cover_layout_feedback.mend(
                ctx, f"cover-text-fix-{attempt}", title=title, base=base, context=lines, reasons=found,
                template=template, table=intent["table"], cpa_calls=cpa_calls, previous=before, rejected_out=rejected)
            reason = "CPA_CALL_FAILED" if unavailable else "COVER_TEXT_SHAPE: " + "；".join(invalid) if invalid else ""
            if invalid and attempt == COVER_TEXT_FIXES and rejected:
                alternate = cover_layout_feedback.alternative_for_rewrite(intent, rejected[-1], before)
                if alternate:
                    index, target = alternate
                    intent["no_rewrite_for"] = [item["template_id"] for item in intent["templates"][intent["index"]:index]]
                    answer, reason = rejected[-1], ""
                    process.append(f"构图 {template['template_id']} 改写预算用尽，保留候选并依次改试后续构图，"
                                   f"候选可用于 {target['template_id']}")
        else:
            prompt = _render("cover_text_fix.md", title=title, lines=" / ".join(base), context=lines,
                             reasons="\n".join(f"- {x}" for x in found), **caps)
            answer, reason = ask_json(ctx, f"cover-text-fix-{attempt}", prompt.replace("{cover_text_rules}", rules),
                                      purpose="cover-text-fix", cpa_calls=cpa_calls, problem=_mend_problem(base),
                                      shape="COVER_TEXT_SHAPE", goes_on=False, json_object=True)
        if reason.startswith("COVER_TEXT_SHAPE"):
            cpa_calls[-1]["tolerated"] = True
            if template is None:
                return _fail(COVER_TEXT_NOT_ACCEPTED, f"标题「{title}」的封面字第 {attempt} 次改写没有守住改写的规矩：{reason}",
                             cpa=cpa_calls, process=process)
            why = [reason]
            process.append(f"封面字第 {attempt} 次改写未通过：{reason}")
            continue
        if reason:
            return _fail("CPA_CALL_FAILED", reason, cpa=cpa_calls, process=process)
        cover_lines, canon_line = writing_canon.settle_cover(ctx, [cover_line(x) for x in answer["cover_lines"]], cpa_calls,
                                                             call_id=f"writing-canon-cover-fix-{attempt}")
        cover_lines = _cover_words(ctx, track, names, cover_lines)
        if template:
            cap = cover_layout_feedback.capacity(target, intent["table"])
            shape = (cover_layout_feedback.rewrite_problem(cap, cover_lines, before, answer.get("column_rows")) if before else
                     cover_layout_feedback.text_problem(cap, cover_lines, answer.get("column_rows")))
            if shape:
                why = [shape]
                process.append(f"封面字第 {attempt} 次改写未通过：{shape}")
                continue
            intent["column_rows"] = answer.get("column_rows")
        how = "按标题这一下重写" if write else "只改指出的一处"
        process += [f"封面文字{how}（第 {attempt} 次，标题不变）：{' / '.join(before)} → {' / '.join(cover_lines)}；"
                    f"原因：{'；'.join(write or found)[:300]}；{cover_layout_feedback.rewrite_lengths(before, cover_lines)}", canon_line]
        if write:
            base, write, found = list(cover_lines), [], []
        why = cover_text_problems(ctx, cover_lines, srt_text)
        if not why:
            judged = title_judge(ctx, f"title-judge-cover{attempt}", lines, title, cover_lines, cpa_calls, writing=False,
                                 exaggeration_support=exaggeration_support)
            if isinstance(judged, StepOutcome):
                return judged
            fb_models = merge_judge_fallbacks({"fallback_models": fb_models}, judged)
            verdict, why = judged["cover"], judged["cover"]["fail_reasons"]     # title_judge always judges the lines
    if why := spoil.soft(why or spoil.why(cover_lines), cover_lines):     # a spoiling text left: noted, never a stop
        return _fail(COVER_TEXT_NOT_ACCEPTED, f"标题「{title}」过了两位判官，封面字改了 {COVER_TEXT_FIXES} 次仍不过："
                     + "；".join(why)[:500], cpa=cpa_calls, process=process)
    return cover_lines, verdict, fb_models
