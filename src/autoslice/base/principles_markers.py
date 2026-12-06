"""搬自旧模块 autoslice.principles_markers：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/base.json)。"""

from __future__ import annotations
import re


MARKER_RE = re.compile(r"〔([A-Z]+=[^〕\s]+(?: [A-Z]+=[^〕\s]+)*)〕")


def strip_markers(text: str) -> str:
    """`text` without the class markers."""
    return MARKER_RE.sub("", text)


def markers(text: str) -> list[str]:
    """The bodies (`CLASS=token CLASS=token`) of the markers in `text`, in order."""
    return MARKER_RE.findall(text)
