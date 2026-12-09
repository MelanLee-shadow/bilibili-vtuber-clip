"""knowledge 批搬走的每个名字: 旧路径和新家拿到的是同一个对象(搬迁表 scripts/gen1_move/tables/knowledge.json 是账)。

旧模块只留一行转手 import；这里逐名核对 `旧模块.名字 is 新家.新名字`，免得出现两份定义。
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

TABLE = Path(__file__).resolve().parents[2] / "scripts" / "gen1_move" / "tables" / "knowledge.json"
MOVES = json.loads(TABLE.read_text(encoding="utf-8"))["moves"]


def _module(new_file: str) -> str:
    return "src." + new_file[len("src/"):-len(".py")].replace("/", ".")


@pytest.mark.parametrize("row", MOVES, ids=lambda r: f"{r['old_module']}.{r['old_name']}")
def test_old_path_and_new_home_are_one_object(row):
    old = getattr(importlib.import_module(f"src.autoslice.{row['old_module']}"), row["old_name"])
    new = getattr(importlib.import_module(_module(row["new_file"])), row["new_name"])
    assert old is new
