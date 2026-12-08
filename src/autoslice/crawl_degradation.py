"""One definition of a crawler's degraded run: what the snapshot says, what the log line carries, which exit code the
systemd unit ends with, and what the slice monitor says about it.

A crawler that lost a source (an adapter failed, or a source answered only part of its queries) still writes what it
got, but the run is marked: snapshot `degraded` (source, kind, reason), the summary line's `ts` (UTC) and
`degraded_sources`, and exit code EXIT_DEGRADED, so the monitor that reads the unit result sees it (it could not see
a partial failure when the unit exited 0).  Exit 1/2 keep their meaning (all adapters / the run itself failed)."""

from __future__ import annotations

from collections.abc import Mapping

from .net.crawl_degradation import EXIT_DEGRADED as EXIT_DEGRADED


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


def monitor_text(result: str, status: str) -> str | None:
    """The monitor's wording for a degraded exit status, None for any other status."""
    if result == 'exit-code' and status == str(EXIT_DEGRADED):
        return (f'Result={result} ExitStatus={status}：降级运行，部分来源失败，快照已写出并带 degraded 标记'
                '（原因见日志末行 degraded_sources）')
    return None
