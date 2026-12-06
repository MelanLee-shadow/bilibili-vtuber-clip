"""搬自旧模块 autoslice.cover_profile_assets：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/profile.json)。"""

from __future__ import annotations
from pathlib import Path
from .channel_profile import load_channel_profile


ROOT = Path(__file__).resolve().parents[3]


CHANNEL_PROFILE = load_channel_profile(ROOT)


def profile_asset_text(key: str) -> str:
    try:
        return CHANNEL_PROFILE.asset_file(key, repo_root=ROOT).read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        return "(资产文件缺失)"
