"""The review's word on the title and its cover words: an objection that sends the pair back to step 6, never new words.

Only step 6's writer writes the pair (60-title 14).  The review sends the pair back only for a named hard fault in its
words, one of KINDS (admin 12-12): a fact that the subtitles contradict, words put on the wrong person, a wrong character
or name.  It says so in `fixes.title_cover` {kind, why}; any title or cover lines it adds are a suggestion the writer is
shown.  Anything else is kept as a note and the clip goes on: the publish gates are checked by code, and how the title and
the cover split the beats is the calibrated pair judge's at step 6 (either order holds).  The first objection of a clip
sends the pair back (cover_rewind, `words`) and the review reads the new pair afresh; a second one stops the clip: the
review sends a clip back at most once.  review.md reads the kinds from here (`prompt_fields`).

Words that are not the writer's stand as they are: an owner's or a human reviewer's title, a title a revision keeps, an
owner-imported cover, a published cover a revision keeps; the objection is recorded beside them."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import cover_import, cover_rewind, title_acceptance
from .runner import Ctx, StepOutcome
from .step_io import _fail

KINDS = {"事实": "标题或封面字说的事与字幕不符", "归属": "话或事安在了错的人身上", "错字": "错字或错名"}
STOP = "REVIEW_PAIR_OBJECTION"


def prompt_fields() -> dict[str, str]:
    """review.md's two slots for the kinds: the list with what each means, and the names alone (the answer's shape)."""
    return {"pair_fault_kinds": "；".join(f"「{k}」{v}" for k, v in KINDS.items()), "pair_fault_names": "、".join(KINDS)}


def _objection(fixes: Mapping[str, Any]) -> tuple[str, str]:
    raw = fixes.get("title_cover")
    raw = raw if isinstance(raw, Mapping) else {}
    return str(raw.get("kind") or "").strip(), str(raw.get("why") or "").strip()


def _not_writers_words(ctx: Ctx) -> str:
    from .review_cover import kept_published_cover
    from .revise_run import keeps_title

    if cover_import.imported_cover(ctx) is not None:
        return "封面是频道主导入的定稿"
    receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt or {}
    if receipt.get("by") in ("owner", "reviewer"):
        return "标题是频道主或审稿人定的"
    if keeps_title(ctx.state):
        return "修订沿用已发布的标题"
    if kept_published_cover(ctx):
        return "修订沿用已发布的封面"
    return ""


def apply(ctx: Ctx, fixes: Mapping[str, Any], changed: dict[str, Any]) -> StepOutcome | None:
    """None when the review raised nothing against the pair (or only a note); else the outcome: the send-back, or the stop."""
    title = str(fixes.get("title") or "").strip()
    cover = fixes.get("cover")
    kind, why = _objection(fixes)
    if not (title or cover or why):
        return None
    suggested = "；".join(filter(None, [f"复审建议的标题：{title}" if title else "",
                                        f"复审建议的封面字：{' / '.join(map(str, cover))}" if isinstance(cover, list) and cover else ""]))
    said = f"复审对题封的异议（{kind or '未分类'}）：{why or '没写原因'}" + (f"；{suggested}" if suggested else "")
    if kind not in KINDS or not why:     # a suggestion without a hard fault named (or a kind off the list) is a note
        changed["skipped"].append(f"{said}；不是事实、归属、错字类硬伤或没写原因，只记异议、照常放行")
        return None
    if stands := _not_writers_words(ctx):
        changed["skipped"].append(f"{said}；{stands}，只记异议、不退回")
        return None
    retry = ctx.state.data.setdefault("cover_retry", {})
    if retry.get("review_sent_back"):
        return _fail(STOP, f"复审已退回过一次，重写后的题封仍有{kind}硬伤：{why}", cpa=changed["cpa"],
                     process=[said, "复审每条片只退回一次：第二次仍是事实、归属或错字类硬伤就停片"])
    with ctx.state.lock:
        retry["review_sent_back"] = True
        ctx.state.save()
    reasons = [f"复审退回（{kind or '未分类'}）：{why or '没写原因'}", *([suggested + "（只作参考，不照抄）"] if suggested else [])]
    note = f"复审退回题封，回第 6 步把标题和封面字作为一对重写：{said}"
    return cover_rewind.request(ctx, note, by="review", cpa=changed["cpa"], process=[note],
                                pending={"prior_changes": {k: changed.get(k, 0) for k in ("subtitles", "speakers")}}, words=reasons)
