"""搬自旧模块 autoslice.contract_rejection：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/base.json)。"""

from __future__ import annotations


class ContractRejection(ValueError):
    """A deliberate refusal by a local input/evidence contract."""

    def __init__(self, reason_code: str, detail: str = "", *,
                 material_recovery: object = None) -> None:
        super().__init__(detail or reason_code)
        self.reason_code = reason_code
        self.detail = detail
        self.material_recovery = material_recovery
