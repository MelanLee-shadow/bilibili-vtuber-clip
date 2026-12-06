"""搬自旧模块 autoslice.response_format：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/base.json)。"""

from __future__ import annotations


JSON_OBJECT = {'type': 'json_object'}


def guard_json_object(response_format, prompt):
    """Do not send OpenAI JSON-object mode without the required prompt word."""
    if response_format and response_format.get('type') == 'json_object' and 'json' not in prompt.lower():
        return None
    return response_format
