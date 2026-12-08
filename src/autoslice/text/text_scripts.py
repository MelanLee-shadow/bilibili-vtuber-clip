"""搬自旧模块 autoslice.text_scripts：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/text.json)。"""

from __future__ import annotations


def character_script(char: str) -> str:
    if "A" <= char <= "Z" or "a" <= char <= "z":
        return "latin"
    if "\u3040" <= char <= "\u30ff":
        return "kana"
    if "\uac00" <= char <= "\ud7af":
        return "hangul"
    if "\u3400" <= char <= "\u9fff":
        return "han"
    return "other"
