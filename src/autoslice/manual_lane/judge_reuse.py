"""Compare actual judge inputs within one rewrite loop, preserving independent votes."""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
from inspect import signature
from threading import Lock

from .step_io import _cpa_ok, _cpa_settings_of, _json_from_text


def changed(before, after):
    """Whether the complete input supplied by the caller has actually changed."""
    return before != after


class JudgeInputs:
    def __init__(self):
        self.last = {}
        self.notes = []
        self.lock = Lock()

    def request(self, ctx, call, ask):
        call_id, prompt, run, parser = call
        role = "事实判官"          # the one judge that goes through here (the pair judge asks on its own)
        inputs = (prompt, _cpa_settings_of("title-judge"))
        with self.lock:
            previous = self.last.get(role)
            if previous is None or changed(previous[0], inputs):
                previous = (inputs, {})
                self.last[role] = previous
            if run in previous[1]:
                note = f"输入未变，不重判（{role}）"
                if note not in self.notes:
                    self.notes.append(note)
                return {**previous[1][run], "_judge_input_reused": True}
        record = ask(ctx, call_id, prompt, run=run, purpose="title-judge")
        if _cpa_ok(record):
            try:
                parser(_json_from_text(record["response_text"]))
            except ValueError:
                pass  # The normal reader reports an unreadable verdict; it is not reusable.
            else:
                with self.lock:
                    if self.last.get(role) is previous:
                        previous[1][run] = record.copy()
        return record


def request(ctx, call, ask):
    cache = getattr(ctx, "_judge_inputs", None)
    if cache is None:
        return ask(ctx, call[0], call[1], run=call[2], purpose="title-judge")
    return cache.request(ctx, call, ask)


@contextmanager
def session(ctx):
    existing = getattr(ctx, "_judge_inputs", None)
    if existing is not None:
        yield existing
        return
    cache = JudgeInputs()
    ctx._judge_inputs = cache
    try:
        yield cache
    finally:
        del ctx._judge_inputs


def scoped(process=None, *, review=False):
    """Keep reuse local to an ordinary title, cover, or review loop."""
    def decorate(fn):
        params = signature(fn)

        @wraps(fn)
        def wrapped(*args, **kwargs):
            from .runner import StepOutcome

            bound = params.bind(*args, **kwargs)
            ctx = bound.arguments["ctx"]
            outer = getattr(ctx, "_judge_inputs", None)
            with session(ctx) as cache:
                result = fn(*args, **kwargs)
            if outer is None and cache.notes:
                if isinstance(result, StepOutcome):
                    result.process.extend(cache.notes)
                elif review:
                    bound.arguments["changed"].setdefault("cover_notes", []).extend(cache.notes)
                elif process:
                    bound.arguments[process].extend(cache.notes)
                else:
                    result[2].extend(cache.notes)  # pick_title's process list
            return result
        return wrapped
    return decorate


def title_failures(judged):
    return (judged.get("fail_reasons") or ["标题未通过判官"]) if judged["overall"] != "PASS" else []


def cover_failures(judged):
    cover = judged.get("cover")
    if not cover or cover["overall"] == "PASS":
        return []
    return ["封面字：" + reason for reason in (cover.get("fail_reasons") or ["未通过判官"])]
