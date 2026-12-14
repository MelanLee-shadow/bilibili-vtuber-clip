"""搬自旧模块 autoslice.chat_read_aloud_match：只含新流水线在用的名字，并统一发送时钟与画面可见时钟窗口。"""

from __future__ import annotations

from collections.abc import Mapping
from difflib import SequenceMatcher
from src.autoslice.text.text_scripts import character_script

_CHAT_CASEFOLD_SURFACES = frozenset("İıſK")

READ_ALOUD_MIN_DELAY_MS = 2_000
SCREEN_CHAT_LOOKBACK_S = 30.0
SCREEN_CHAT_AFTER_S = 15.0


def is_screen_clock(row: Mapping[str, object]) -> bool:
    return row.get("clock") == "screen" or row.get("source") == "screen_ocr"


def chat_end_s(row: Mapping[str, object]) -> float:
    t = float(str(row["t_s"]))
    end = row.get("end_t_s")
    return max(t, float(str(end))) if isinstance(end, int | float) else t


def in_chat_time_window(
    row: Mapping[str, object],
    cue_start_s: float,
    cue_end_s: float,
    *,
    lookback_s: float = 90.0,
    after_s: float = 0.0,
    min_delay_s: float = 0.0,
    screen_before_s: float = SCREEN_CHAT_LOOKBACK_S,
    screen_after_s: float = SCREEN_CHAT_AFTER_S,
) -> bool:
    if is_screen_clock(row):
        t0, t1 = float(str(row["t_s"])), chat_end_s(row)
        before = lookback_s if lookback_s > 90.0 else screen_before_s
        return t1 >= cue_start_s - before and t0 <= cue_end_s + max(after_s, screen_after_s)
    t = float(str(row["t_s"]))
    upper = cue_end_s + after_s if after_s > 0.0 else cue_end_s - min_delay_s
    return cue_start_s - lookback_s <= t <= upper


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
