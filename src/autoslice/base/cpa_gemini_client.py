"""搬自旧模块 autoslice.cpa_gemini_client：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/base.json)。"""

from __future__ import annotations
from typing import Mapping, TypeAlias


JsonValue: TypeAlias = "None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]"


JsonObject: TypeAlias = dict[str, JsonValue]


JsonMap: TypeAlias = Mapping[str, JsonValue]
