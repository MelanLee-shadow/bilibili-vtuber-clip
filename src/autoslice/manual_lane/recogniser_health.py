"""What the cloud recognisers (MAI, MOSS) gave a clip, and whose fault it is when one gave nothing.

One relation: a configured recognition source that is missing from a clip is never silently "heard nothing".  If our own
code handed its client something it refuses, or raised an error that is neither the client's nor the network's, the pass
stops and says why (`ours`, `handoff_line`, `find_handoff`: the media-host tools print one marker line and exit non-zero, the
lane stops the step).  If the provider's side failed (error, timeout, 401, quota) the clip goes on, but a source that was asked
and gave no OK or NO_SPEECH at all is recorded where it can be seen (`tally`, `silent`, `process_line`) and reported by the
monitor (`monitor_problems`), which reads the production task directory's records.  A source without a key is not asked, so it is never counted.

This module imports only the standard library and provider_failure_class: the media-host tools import it from the deployed repo."""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
import math
from collections.abc import Iterable, Mapping
from typing import Any, NotRequired, TypedDict

from .. import provider_failure_class as pfc

HEALTH_DIR = "recogniser-health"          # <task dir>/recogniser-health/<provider>.json: the latest clip of that task that asked it
HEARD = ("OK", "NO_SPEECH")
NOT_ASKED = frozenset({"MAI_API_KEY_MISSING", "MOSS_API_KEY_MISSING", "EXCERPT_EMPTY", "MISSING", "NOT_USED"})   # no request left


class Record(TypedDict, total=False):
    """The fields of a media-host tool's record that this module reads."""
    win: str
    provider: str
    status: str
    reason_code: str | None
    message: str
    reused: bool
    local_fault: bool


class Handoff(TypedDict):
    reason_code: str
    message: str
    records: int
    wins: list[str]


class Health(TypedDict):
    requested: int
    ok: int
    reasons: dict[str, int]
    last_error_code: NotRequired[str]
    last_error_message: NotRequired[str]
    cooldown_until_utc: NotRequired[float]
    last_http_status: NotRequired[int]


class Entry(Health):
    cid: str
    at: NotRequired[str]


def ours(exc: BaseException) -> bool:
    """An error out of a recogniser client call that is our code's, not the provider's: neither the client's own error type
    (they carry `reason_code`; both clients wrap every request-time failure, whatever the network raised, in one) nor a network
    error (OSError and its subclasses, HTTP protocol errors).  TypeError, AttributeError, ImportError ... are ours."""
    return not hasattr(exc, "reason_code") and not isinstance(exc, (OSError, http.client.HTTPException))


def local_fault(rec: Record) -> bool:
    """A record of a call that never left because of our own hand-over (the client refused it) or our own error."""
    return bool(rec.get("local_fault")) or rec.get("reason_code") in pfc.LOCAL_HANDOFF_REASONS


def handoff_line(records: Iterable[Record]) -> str | None:
    """The one marker line a tool prints when this run's records hold a local fault, or None."""
    refused = [r for r in records if not r.get("reused") and local_fault(r)]
    if not refused:
        return None
    wins = list(dict.fromkeys(str(r.get("win") or r.get("provider")) for r in refused))[:5]
    first = refused[0]
    detail = Handoff(reason_code=str(first.get("reason_code")), message=str(first.get("message")), records=len(refused), wins=wins)
    return f"{pfc.LOCAL_HANDOFF_MARKER} {json.dumps(detail, ensure_ascii=False)}"


def find_handoff(stdout: str) -> Handoff | None:
    """The marker line in a tool's output, parsed."""
    prefix = pfc.LOCAL_HANDOFF_MARKER + " "
    line = next((ln for ln in stdout.splitlines() if ln.startswith(prefix)), "")
    if not line:
        return None
    found = json.loads(line[len(prefix):])
    return Handoff(reason_code=found["reason_code"], message=found["message"], records=found["records"], wins=found["wins"])


def tally(
    health: dict[str, Health],
    provider: str,
    status: str,
    reason: str | None,
    *,
    detail: Mapping[str, Any] | None = None,
) -> None:
    """Count one call into `health`: asked unless it never left (no key, empty cut), heard if OK or NO_SPEECH."""
    if status in NOT_ASKED or reason in NOT_ASKED:
        return
    row = health.setdefault(provider, Health(requested=0, ok=0, reasons={}))
    row["requested"] += 1
    if status in HEARD or str(reason).endswith("_NO_SPEECH"):
        row["ok"] += 1
    else:
        key = str(reason or status)
        row["reasons"][key] = row["reasons"].get(key, 0) + 1
        if isinstance(detail, Mapping):
            code = detail.get("provider_error_code")
            if isinstance(code, str) and code.strip():
                row["last_error_code"] = code.strip()[:128]
            msg = detail.get("provider_error_message")
            if isinstance(msg, str) and msg.strip():
                row["last_error_message"] = msg.strip()[:512]
            until = detail.get("cooldown_until_utc")
            if isinstance(until, (int, float)) and not isinstance(until, bool) and math.isfinite(until) and float(until) > 0.0:
                row["cooldown_until_utc"] = float(until)
            http_st = detail.get("http_status")
            if isinstance(http_st, int) and not isinstance(http_st, bool):
                row["last_http_status"] = http_st


def _format_detail_suffix(row: Mapping[str, Any]) -> str:
    parts: list[str] = []
    code = row.get("last_error_code")
    msg = row.get("last_error_message")
    if isinstance(code, str) and code:
        parts.append(f"错误码 {code}")
    if isinstance(msg, str) and msg:
        parts.append(f"详情「{msg[:180]}」")
    until = row.get("cooldown_until_utc")
    if isinstance(until, (int, float)) and not isinstance(until, bool) and math.isfinite(until) and float(until) > 0.0:
        iso = datetime.fromtimestamp(float(until), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        parts.append(f"冷却至 {iso}")
    return ("（" + "；".join(parts) + "）") if parts else ""


def silent(health: Mapping[str, Health]) -> dict[str, Health]:
    """The sources that were asked in this clip and never once heard."""
    return {name: row for name, row in health.items() if row["requested"] and not row["ok"]}


def process_line(health: Mapping[str, Health]) -> str | None:
    quiet = silent(health)
    if not quiet:
        return None
    return "识别来源整片没有一次成功（配置了 key、请求过、没有一次 OK 或 NO_SPEECH；这条片少了这一路证据）：" + "；".join(
        f"{name.upper()} 请求 {row['requested']} 次，原因码 {row['reasons']}{_format_detail_suffix(row)}"
        for name, row in sorted(quiet.items()))


def monitor_problems(reports: Mapping[str, Entry]) -> list[dict[str, str]]:
    """One DEGRADED problem for each source whose latest clip asked it and never heard it: which source, which clip, which codes."""
    return [{"id": f"recogniser_{name}_silent", "sev": "DEGRADED",
             "msg": f"识别来源 {name.upper()} 在最近一条请求过它的片 {row['cid']} 里请求 {row['requested']} 次、一次 OK 或 NO_SPEECH 都没有，原因码 {row['reasons']}{_format_detail_suffix(row)}。",
             "fix": f"看该片 clips/{row['cid']}/PROCESS.md 第 3 步与 subs/recogniser-health.json；原因码是服务端报错/超时/401/额度就查提供方与 key，"
                    "不是配置问题的话下一条片出现一次 OK 即自动转绿。"}
            for name, row in sorted(reports.items()) if row["requested"] and not row["ok"]]
