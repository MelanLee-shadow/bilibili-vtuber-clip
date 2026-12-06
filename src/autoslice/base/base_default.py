"""搬自旧模块 autoslice.base_default：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/base.json)。"""

from __future__ import annotations
import os


DEFAULT_BASE_ENV = "AUTOSLICE_DEFAULT_BASE"


PRODUCTION_BASE = "/opt/bilive/autoslice"


def default_base() -> str:
    return os.environ.get(DEFAULT_BASE_ENV) or PRODUCTION_BASE
