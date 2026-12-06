"""One definition of a crawler's degraded run: what the snapshot says, what the log line carries, which exit code the
systemd unit ends with, and what the slice monitor says about it.

A crawler that lost a source (an adapter failed, or a source answered only part of its queries) still writes what it
got, but the run is marked: snapshot `degraded` (source, kind, reason), the summary line's `ts` (UTC) and
`degraded_sources`, and exit code EXIT_DEGRADED, so the monitor that reads the unit result sees it (it could not see
a partial failure when the unit exited 0).  Exit 1/2 keep their meaning (all adapters / the run itself failed)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping

EXIT_DEGRADED = 3
KINDS = ('failed', 'partial')
MAX_ENTRIES = 16
MAX_TEXT = 400


def entry(source: str, kind: str, reason: str) -> dict[str, str]:
    if kind not in KINDS:
        raise ValueError(f'degradation kind must be one of {KINDS}')
    return {'source': source.strip()[:64], 'kind': kind, 'reason': ' '.join(reason.split())[:MAX_TEXT]}


def validate(value: object, *, error: type[Exception] = ValueError) -> list[dict[str, str]]:
    """The `degraded` list of a snapshot, exactly as `entry` builds it; absent means none."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ENTRIES:
        raise error(f'degraded must be a list of at most {MAX_ENTRIES} entries')
    checked: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) != {'source', 'kind', 'reason'}:
            raise error('degraded entries need exactly source, kind and reason')
        source, kind, reason = item['source'], item['kind'], item['reason']
        if not (isinstance(source, str) and source and isinstance(reason, str) and reason and kind in KINDS):
            raise error('degraded entry has an invalid source, kind or reason')
        checked.append({'source': source, 'kind': str(kind), 'reason': reason})
    return checked


def stamp(now: dt.datetime | None = None) -> str:
    """The log timestamp: UTC, to the second, read from the clock when the line is written."""
    moment = now if now is not None else dt.datetime.now(dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def exit_code(*, adapter_errors: bool, degraded: Iterable[object]) -> int:
    """1 when an adapter failed outright, EXIT_DEGRADED when only part of a source failed, else 0."""
    if adapter_errors:
        return 1
    return EXIT_DEGRADED if any(True for _ in degraded) else 0


def monitor_text(result: str, status: str) -> str | None:
    """The monitor's wording for a degraded exit status, None for any other status."""
    if result == 'exit-code' and status == str(EXIT_DEGRADED):
        return (f'Result={result} ExitStatus={status}：降级运行，部分来源失败，快照已写出并带 degraded 标记'
                '（原因见日志末行 degraded_sources）')
    return None
