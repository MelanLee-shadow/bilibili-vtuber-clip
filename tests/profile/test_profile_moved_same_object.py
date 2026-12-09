"""profile 批搬走的每个名字: 旧路径和新家拿到的是同一个对象(搬迁表 scripts/gen1_move/tables/profile.json 是账)。

profile 是枢纽(标题规则、标签规则、出版登记、上传简介都读它)。旧模块只留一行转手 import；这里逐名核对
`旧模块.名字 is 新家.新名字`，免得读频道配置的旧代码和新代码各拿一份。改名的名字(去下划线)按表里的 new_name 找。
"""
from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path

import pytest

TABLE = Path(__file__).resolve().parents[2] / "scripts" / "gen1_move" / "tables" / "profile.json"
MOVES = json.loads(TABLE.read_text(encoding="utf-8"))["moves"]


def _module(new_file: str) -> str:
    return "src." + new_file[len("src/"):-len(".py")].replace("/", ".")


@pytest.mark.parametrize("row", MOVES, ids=lambda r: f"{r['old_module']}.{r['old_name']}")
def test_old_path_and_new_home_are_one_object(row):
    new = getattr(importlib.import_module(_module(row["new_file"])), row["new_name"])
    if row.get("old_removed"):  # 旧模块的名字全搬走、没人引用，整个文件已删: 只剩新家一份定义
        assert importlib.util.find_spec(f"src.autoslice.{row['old_module']}") is None
        return
    old = getattr(importlib.import_module(f"src.autoslice.{row['old_module']}"), row["old_name"])
    assert old is new


def test_the_readers_of_the_channel_config_see_one_profile():
    """标题规则/标签规则/出版登记/上传简介走的几个入口，旧路径和新家是同一个对象(同一份频道配置)。"""
    from src.autoslice import channel_envelope, channel_profile
    from src.autoslice.profile import channel_envelope as new_envelope
    from src.autoslice.profile import channel_profile as new_profile

    assert channel_profile.load_channel_profile is new_profile.load_channel_profile
    assert channel_profile.ChannelProfile is new_profile.ChannelProfile
    assert channel_envelope.CHANNEL_PROFILE is new_envelope.CHANNEL_PROFILE
