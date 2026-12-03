"""Keep checked title polishes as alternatives without erasing their drafts."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .step6_title import TitleCandidate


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
