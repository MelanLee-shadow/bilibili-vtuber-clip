"""Keep checked title polishes as alternatives without erasing their drafts."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from src.autoslice.channel_envelope import talk_title_body
from src.autoslice.profile.channel_envelope import parse_talk_title

from . import channel

if TYPE_CHECKING:
    from .runner import StepOutcome
    from .step6_title import TitleCandidate


def polish_rules() -> str:
    """The polish principles of prompts/title_polish.md as they stand there: the lean chain's writer is given the same
    text to polish its own candidates, so there is one definition of what a polish is."""
    return channel.prompt_section("title_polish.md", "## 润色原则", "## 本片信息")


def offer(candidates: list[TitleCandidate], index: int, trial: TitleCandidate, *,
          old_body: str, notes: str, seen_titles: dict[str, int]) -> tuple[int, int]:
    """Return added/reverted counts. The caller has applied the ordinary deterministic checks."""
    draft = candidates[index]
    checks = trial["checks"]
    if not checks["ok"] or checks["score"] < draft["checks"]["score"]:
        # A broken draft is not permission to offer a different, still broken rewrite.
        draft["polish"] = {"changed": False, "notes": notes, "reverted": True,
                           "revert_reason": "；".join(checks["reasons"])[:200]}
        return 0, 1

    title = str(trial["title"])
    alternative = seen_titles.get(title)
    added = alternative is None
    if alternative is None:
        alternative = len(candidates)
        trial["raw_title_body"] = old_body
        trial["polish_of"] = index
        trial["polish"] = {"changed": True, "notes": notes, "reverted": False}
        candidates.append(trial)
        seen_titles[title] = alternative
    # An identical polish points to the existing candidate; it does not receive another vote.
    draft["polish"] = {"changed": False, "notes": notes, "reverted": False,
                       "alternative": alternative}
    return int(added), 0


def offer_polishes(candidates: list[TitleCandidate], gen_indices: Sequence[int], items: Mapping[int, Mapping[str, Any]], *,
                   evaluate: Callable[[TitleCandidate, int], StepOutcome | None]) -> tuple[int, int, StepOutcome | None]:
    """Put each draft's polish (`items[k]`: title_body, notes, for the k-th of `gen_indices`) beside it as a candidate of its
    own when it is a distinct, checked variant (offer); a polish that is the draft or empty keeps the draft.  The one
    place a polish becomes a candidate, whether a polish call wrote it (step6_title._polish_round) or the lean writer did
    (title_lean.polish_from_writer).  Returns (offered, reverted, the failed outcome of evaluating a variant, or None)."""
    changed = 0
    reverted = 0
    seen_titles = {str(c.get("title") or ""): i for i, c in enumerate(candidates)}
    for k, orig_i in enumerate(gen_indices):
        item = items[k]
        raw_text = str(item.get("title_body") if "title_body" in item else item.get("title") or "").strip()
        env = parse_talk_title(raw_text)
        new_body = env.body.strip() if env is not None else raw_text
        cand = candidates[orig_i]
        old_body = str(cand["title_body"]) if "title_body" in cand else talk_title_body(cand.get("title"))
        notes = str(item.get("notes") or "").strip()
        if not new_body or new_body == old_body:
            cand["polish"] = {"changed": False, "notes": notes or "保留原句", "reverted": False}
            continue
        trial = cast("TitleCandidate", dict(cand))
        if "title_body" in trial:
            trial["title_body"] = new_body
        else:
            old_env = parse_talk_title(str(cand.get("title") or ""))
            trial["title"] = (old_env.prefix + new_body) if old_env is not None else new_body
        err = evaluate(trial, len(candidates))
        if err is not None:
            return changed, reverted, err
        added, declined = offer(candidates, orig_i, trial, old_body=old_body, notes=notes, seen_titles=seen_titles)
        changed += added
        reverted += declined
    return changed, reverted, None
