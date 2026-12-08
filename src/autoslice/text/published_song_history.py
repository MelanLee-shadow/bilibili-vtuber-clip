"""搬自旧模块 autoslice.published_song_history：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/text.json)。"""

from __future__ import annotations
import unicodedata


def normalize_song_title(value: str) -> str:
    """Return a conservative exact-match key for one song title."""

    text = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    return "".join(
        char
        for char in text
        if not unicodedata.category(char).startswith(("P", "Z"))
    )
