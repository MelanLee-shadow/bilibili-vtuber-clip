"""搬自旧模块 autoslice.chat_read_aloud_match：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/text.json)。"""

from __future__ import annotations
from difflib import SequenceMatcher
from src.autoslice.text.text_scripts import character_script


# Preserve the former re.IGNORECASE ASCII range's four Unicode fold surfaces.
# This is normalization compatibility, not another script inventory.
_CHAT_CASEFOLD_SURFACES = frozenset("İıſK")





READ_ALOUD_MIN_DELAY_MS = 2_000


def normalize_chat_text(text: str) -> str:
    return "".join(char for char in str(text)
        if character_script(char) in {"latin", "kana", "han"}
        or "0" <= char <= "9" or char in _CHAT_CASEFOLD_SURFACES).lower()


def match_metrics(authority: str, candidate: str) -> tuple[float, float, float, float, int]:
    left, right = normalize_chat_text(authority), normalize_chat_text(candidate)
    if not left or not right:
        return 0.0, 0.0, 0.0, 0.0, 0
    matcher = SequenceMatcher(None, left, right)
    common = sum(block.size for block in matcher.get_matching_blocks())
    coverage = common / len(left)
    precision = common / len(right)
    ratio = matcher.ratio()
    score = 0.50 * ratio + 0.35 * coverage + 0.15 * precision
    return score, ratio, coverage, precision, common
