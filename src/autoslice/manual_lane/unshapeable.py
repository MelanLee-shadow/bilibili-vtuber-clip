"""A text no layout can show within the lane's visual limits, and the words that say why.

The shapers (normalize.split_cue and what calls it) raise `UnshapeableText` for such a text; the step that produced the
text refuses it with `unshapeable_why` (a review edit is not applied, an import is refused, a joined lone character stays
as it is) instead of letting the clip run stop."""

from __future__ import annotations

import re

from src.autoslice.subtitle_display_limits import display_width

from .subtitle_shape import _PAIRS

_TITLE_RE = re.compile("|".join(f"{re.escape(a)}[^{re.escape(b)}]*{re.escape(b)}" for a, b in _PAIRS.items()))
_PUNCT_RUN_RE = re.compile(r"[，。！？、,.!?…]+")


class UnshapeableText(ValueError):
    """At most two lines of 18 full-width characters' width, no line starting with punctuation, a bracketed title never cut: no layout
    within these keeps the words (a run of punctuation or a title longer than a line)."""


def unshapeable_why(text: str) -> str | None:
    """None when `text` can be laid out (what `split_cue` would do with it, whatever its time), else the reason in plain
    words: the one place that says why a text has no shape."""
    from . import normalize

    audit = normalize._audit()
    plain = " ".join(text.split())
    if not plain:
        return None
    try:
        normalize.split_cue(plain, 0.0, 1.0, audit)
        return None
    except UnshapeableText:
        pass
    limit = audit.DEFAULT_MAX_VISUAL_LINE_CHARS
    long_titles = [t for t in _TITLE_RE.findall(plain) if display_width(t) > limit]
    if long_titles:
        return f"标题{'、'.join(long_titles)}比一行长（每行最多 {limit} 字），标题不拆"
    run = max((m.group() for m in _PUNCT_RUN_RE.finditer(plain)), key=display_width, default="")
    if display_width(run) >= limit:
        return f"连续 {len(run)} 个标点比一行长（每行最多 {limit} 字），标点不能放在行首，排不下"
    return f"每条最多 {audit.DEFAULT_MAX_VISUAL_LINES} 行、每行最多 {limit} 字、行首不能是标点，这一行排不下"
