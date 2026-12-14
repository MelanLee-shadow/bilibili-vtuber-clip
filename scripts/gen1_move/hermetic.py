"""被量的树只来自参数，不来自外层环境：这几样工具起子进程时的环境，只此一份定义。

规则: 量某棵树的工具(readback、compare_moved、move_table)起子进程或导入模块时，被量的树和被比较的源只能由
`--root`/`--repo` 这类参数给出。外层 shell 里的 PYTHONPATH、GIT_DIR、MANUAL_LANE_*、AUTOSLICE_*、
VTUBER_SLICE_* 等变量都能把子进程指到别处(别的树的同名模块、别的仓库、别的规则文件)，所以子进程环境
不继承外层，只放行启动解释器/git 必需的几项，再由调用方显式加上要用的。
放行名单里 HOME 是例外，保留: 解释器要靠它找用户 site-packages，没有它装了依赖的解释器会起不来。
"""
from __future__ import annotations

import os
from collections.abc import Mapping

PASSTHROUGH = ("PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "LANG")  # 另加所有 LC_*


def child_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """只含放行名单(及 LC_*)的子进程环境，再叠加调用方显式给的 extra。"""
    env = {k: v for k, v in os.environ.items() if k in PASSTHROUGH or k.startswith("LC_")}
    env.update(extra or {})
    return env


def git_env(*, isolate_config: bool = False) -> dict[str, str]:
    """git 子进程的环境: 不带任何 GIT_*(GIT_DIR 等会压过 `git -C`，把读写指到外层仓库)。

    isolate_config=True(测试造临时仓库时用)再屏蔽用户全局/系统 git 配置，免得 gpgsign 之类串进来。
    """
    return child_env({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"} if isolate_config else None)
