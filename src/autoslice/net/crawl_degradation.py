"""搬自旧模块 autoslice.crawl_degradation：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/net.json)。"""

from __future__ import annotations
import datetime as dt
from collections.abc import Iterable


EXIT_DEGRADED = 3


def stamp(now: dt.datetime | None = None) -> str:
    """The log timestamp: UTC, to the second, read from the clock when the line is written."""
    moment = now if now is not None else dt.datetime.now(dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def exit_code(*, adapter_errors: bool, degraded: Iterable[object]) -> int:
    """1 when an adapter failed outright, EXIT_DEGRADED when only part of a source failed, else 0."""
    if adapter_errors:
        return 1
    return EXIT_DEGRADED if any(True for _ in degraded) else 0
