"""Deterministic talk-lane song-name pinning (维护者 2009-11-16).

Verified 2009-11-12 delivery bug: a talk clip's first cue shipped as
``下一首歌是爱拉拉爱`` when she actually said 下一首歌是《爱啦啦》 — machine
evidence (the on-screen songlist panel + an earlier ``点歌 爱啦啦`` danmaku)
existed, but the talk-lane subtitle-correction path had zero song-name
context.  The correction lanes get ``song_name_candidates`` as advisory prompt
context, but this mutator accepts only a hash-bound
``song-name-semantic-verification.v1`` with a unique lyric-context winner.  A
song-intent cue must also have a strong surface match to some member of the
closed candidate set; this lets lyric semantics correct a franchise-like
mishearing without turning an unrelated tail into a song title.
"""

from __future__ import annotations

import re
from typing import Sequence


_FOLD_STRIP_RX = re.compile(r"[\s·・.]+")
# Small confusable fold table for common ASR homophone slips on stylized
# song-name syllables (啦/拉, etc).  pypinyin 已装（守卫/审片员
# 同用，可选依赖），作为副路：折叠表+字符 SequenceMatcher 不过阈时，去声调
# 音节序列相等即接受；折叠表保持第一优先，旧回归行为不变。
try:
    from pypinyin import lazy_pinyin as _lazy_pinyin
except Exception:  # pragma: no cover - 依赖缺失环境退回纯折叠表
    _lazy_pinyin = None
_CONFUSABLE_FOLD = {
    "啦": "拉",
    "咯": "喽",
    "呀": "鸦",
    "哦": "喔",
    "的": "得",
}


def fold_for_similarity(text: str) -> str:
    """Fold ASCII case, drop separator punctuation, and apply the confusable
    table so ``爱拉拉`` and ``爱啦啦`` compare equal."""

    stripped = _FOLD_STRIP_RX.sub("", str(text or "")).lower()
    return "".join(_CONFUSABLE_FOLD.get(ch, ch) for ch in stripped)


def song_name_candidates_prompt_block(candidates: Sequence[str], *, max_items: int = 20) -> str:
    """Short prompt context block shared by every LLM subtitle-correction lane
    (CPA reconcile/correct and the AGY jingting refine prompt) so a talk cue's
    heard song mention is pinned from screen-songlist/点歌 evidence instead of
    dictated/invented by the model."""

    names = [str(c).strip() for c in candidates if isinstance(c, str) and str(c).strip()]
    if not names:
        return ""
    shown = names[:max_items]
    return (
        "\n当场歌单/点歌候选歌名（谈话提到歌名时优先从此列表选定；不得听写生造歌名）：\n"
        + "、".join(shown)
        + "\n"
    )
