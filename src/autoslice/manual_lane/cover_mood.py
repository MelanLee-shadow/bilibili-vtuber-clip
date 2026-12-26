"""The judge question of a cover job, with the mood clause its hook_fit line takes from the brief."""
from __future__ import annotations
import json
from collections.abc import Sequence
from . import channel
from .step6_cover_types import CoverPlan, FrameDocument
from .step_io import _render


def mood_clause(plan: CoverPlan) -> str:
    """What the judge's hook_fit line adds when the title and cover words sell a mood: a picture that makes this mood seen is the one that fits.  Empty when the brief
    has no mood, so the question stays what it was (the judge's cache key is the question text).  Written here, not in the
    prompt: `_render` fills the channel's names before the fields, so a field's own {host} would stay as it is."""
    mood = str((plan.get("brief") or {}).get("mood") or "").strip()
    return f"（这条题封要让人一眼看出{channel.HOST}的心情：{mood}；hook_fit 按画面是否让人看出这种心情打分）" if mood else ""


def judge_question(title: str, cover_lines: Sequence[str], names: Sequence[str], identity: str, plan: CoverPlan) -> str:
    return _render("cover_judge.md", title=title, lines=" / ".join(cover_lines),
                   participants=json.dumps(list(names), ensure_ascii=False), identity=identity, mood_clause=mood_clause(plan))


def frame_note(doc: FrameDocument) -> str:
    expression = doc["expression"]
    chosen = next((r for r in expression.get("seen", []) if r["t"] == doc.get("chosen")), None)
    why = chosen["what"] if chosen else expression.get("why") or "表情候选未选用，按常规选帧"
    return f"；按心情「{doc['mood']}」选帧：{why}"
