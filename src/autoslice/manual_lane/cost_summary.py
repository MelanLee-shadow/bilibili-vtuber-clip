"""Read the manual lane's retained call evidence. Only alert delivery gets a receipt."""
from __future__ import annotations

import fcntl
import json
import logging
import os
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from src.autoslice import runner_alerts
from src.autoslice.cpa_gemini_client import JsonMap, JsonObject, JsonValue
from . import cost_receipts
from .layout import layout
from .state import ClipData

if TYPE_CHECKING:
    from .adapters import Remote

LOG = logging.getLogger(__name__)
HEADING = "## 花费汇总（按用途 × 通道 × 模型）"
END = "<!-- /manual-lane-cost-summary -->"
ZERO = Decimal(0)
MILLION = 1_000_000
RELAY = {"paid_relay", "relay", "moeai"}
PAID_KEY = {"paid", "paid_backup", "paid_key"}
SOL = ("gpt-6.2-sol", "gpt-6.1-sol")
Payment = Literal["unknown", "zero", "estimated", "recorded"]
PAYMENT_EVIDENCE: tuple[Payment, ...] = ("unknown", "zero", "estimated", "recorded")


def _obj(value: object) -> JsonObject:
    return cast(JsonObject, value) if isinstance(value, dict) else {}


def _rows(value: JsonValue) -> Iterator[JsonObject]:
    if isinstance(value, list):
        yield from (row for row in value if isinstance(row, dict))


def _read(path: Path) -> JsonObject:
    try:
        return _obj(json.loads(path.read_bytes()))
    except (OSError, ValueError) as exc:
        # A broken optional receipt cannot hide the spend in other clips.
        LOG.warning("花费记录无法读取 %s (%s)", path, type(exc).__name__)
        return {}


def _name(row: JsonMap, *fields: str) -> str:
    return next((v for key in fields if isinstance(v := row.get(key), str) and v.strip()), "")


def _day(row: JsonMap) -> str:
    value = _name(row, "recorded_at", "timestamp_utc", "at", "timestamp", "completed_at")
    if not value:
        return ""
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).astimezone(timezone.utc).date().isoformat()
    except (ValueError, OverflowError):
        return ""


def _n(row: JsonMap, *fields: str) -> int | None:
    return next((n for field in fields if type(n := row.get(field)) is int and n >= 0), None)


@dataclass(frozen=True)
class Tokens:
    input: int | None
    cached: int
    output: int | None
    reasoning: int
    total: int | None


def _tokens(row: JsonMap) -> Tokens:
    usage = _obj(row.get("usage") or row.get("usageMetadata"))
    inp = _n(usage, "input_tokens", "promptTokenCount")
    cached = (_n(_obj(usage.get("input_tokens_details")), "cached_tokens")
              or _n(usage, "cache_read_tokens", "cachedContentTokenCount") or 0)
    reasoning = (_n(_obj(usage.get("output_tokens_details")), "reasoning_tokens")
                 or _n(usage, "thinking_tokens", "thoughtsTokenCount") or 0)
    out = _n(usage, "output_tokens")
    candidates = _n(usage, "candidatesTokenCount")
    if out is None and candidates is not None:
        # Native Gemini reports candidates and thoughts separately. Responses/agy output already includes thoughts.
        out = candidates + reasoning
    total = _n(usage, "total_tokens", "totalTokenCount")
    if total is None and inp is not None and out is not None:
        total = inp + out
    return Tokens(inp, cached, out, reasoning, total)


def _model(row: JsonMap) -> str:
    value = _name(row, "agy_model", "wire_model", "model", "identity_model", "requested_model", "response_model")
    return value or _name(row, "ocr_model") or "unknown"


def _billing(row: JsonMap, model: str, day: str, cutoff: str) -> tuple[str, bool | None]:
    if "local_ocr" in (row.get("transport"), row.get("source"), row.get("kind"), row.get("channel"), model):
        return "local_ocr", False
    if row.get("transport") == "agy_cli":
        return "agy", False
    tiers = {_name(row, key).lower() for key in ("billing_tier", "key_tier")}
    relay, paid_key = bool(tiers & RELAY), bool(tiers & PAID_KEY)
    free, subscription = "free" in tiers, "subscription" in tiers
    if model.startswith("gpt-"):
        if (relay or paid_key) and (free or subscription):
            return "cpa_gpt_unknown", None
        if free or subscription:
            return ("cpa_gpt_free" if free else "cpa_gpt_sub"), False
        if relay or paid_key or (day and day > cutoff):
            return "cpa_sol_paid", True
        return "cpa_gpt_unknown", None
    if model.startswith("gemini") or row.get("transport") == "cpa_gemini_native":
        if (relay or paid_key) and (free or subscription):
            return "cpa_gemini_unknown", None
        if relay:
            return "cpa_gemini_relay", True
        if paid_key:
            return "cpa_gemini_paid_key", True
        if free or subscription:
            return ("cpa_gemini_free" if free else "cpa_gemini_sub"), False
        if row.get("transport") in ("cpa_responses", "cpa_gemini_native"):
            return "cpa_gemini_unknown", None
        return "gemini_unknown_channel", None
    return "unknown", None


def _price(model: str, tokens: Tokens, channel: str, usage: JsonObject) -> Decimal | None:
    if channel == "local_ocr":
        return ZERO
    if tokens.input is None or tokens.output is None:
        return None
    if model.startswith(SOL):
        cache_read = _n(_obj(usage.get("input_tokens_details")), "cached_tokens") or 0
        cached = cache_read if channel != "agy" and cache_read <= tokens.input else 0
        return (2 * (tokens.input - cached) + Decimal("0.10") * cached + 10 * tokens.output) / MILLION
    for prefix, rate in (("gemini-4-hydrogen", Decimal("1.50")), ("gemini-4-neon", Decimal(3))):
        if model.startswith(prefix):
            return rate * (tokens.input + 5 * tokens.output) / MILLION
    return None


@dataclass(frozen=True)
class Call:
    purpose: str
    channel: str
    model: str
    day: str
    tokens: Tokens
    cost_usd: Decimal | None    # list-price equivalent
    paid_usd: Decimal | None    # recorded amount, estimated paid amount, or known zero
    payment: Payment
    request_id: str             # only provider-issued identities are shared across clips


@dataclass(frozen=True)
class Evidence:
    row: JsonObject
    purpose: str
    day: str
    origin: str
    scope: str = ""


def _events(block: JsonMap, purpose: str, origin: str, field: str = "cpa", day: str = "") -> Iterator[Evidence]:
    for index, row in enumerate(_rows(block.get(field))):
        yield Evidence(row, purpose, _day(block) or day, f"{origin}/{field}/{index}", purpose)


def _state_events(state: JsonObject) -> Iterator[Evidence]:
    steps = _obj(state.get("steps"))
    active: defaultdict[str, list[JsonObject]] = defaultdict(list)
    for step, block in steps.items():
        for event in _events(_obj(block), step, step):
            active[_name(event.row, "call_id")].append(event.row)
            yield event
    for event in _events(_obj(state.get("review")), "review", "review", day=_day(_obj(steps.get("review")))):
        active[_name(event.row, "call_id")].append(event.row)
        yield event
    for index, attempt in enumerate(_rows(state.get("retitle_attempts"))):
        origin = f"retitle/{_name(attempt, 'id') or index}"
        for field in ("cpa", "archived_cpa"):
            # The archive copies original rows verbatim. Archiving does not redetermine their billing date.
            block = attempt if field == "cpa" else {field: attempt.get(field)}
            for event in _events(block, "retitle", origin, field):
                if event.row not in active.get(_name(event.row, "call_id"), ()):
                    yield event


def _trace_events(clip_dir: Path, step_day: str) -> Iterator[Evidence]:
    for path in sorted((clip_dir / "subs").glob("agent-trace*.json")):
        for index, event in enumerate(_rows(_read(path).get("events"))):
            if _reused(event) or _reused(_obj(event.get("result"))):
                continue
            day = _day(event) or step_day
            origin = f"{path.name}/{index}"
            if event.get("event") == "cpa_result":
                yield Evidence(event, "subtitle-agent", day, origin, "subtitles")
            elif event.get("event") == "tool_result" and _obj(event.get("request")).get("tool") == "frame":
                yield from _events(_obj(event.get("result")), "subtitle-frame", origin, day=day)
            elif event.get("event") == "work_context":
                yield from _events(event, "work-context", origin, day=day)
            elif event.get("event") == "listen_result":
                result = _obj(event.get("result"))
                if result.get("usage") and not result.get("shared_cache"):
                    yield Evidence({**_obj(result.get("record")), **result}, "subtitle-listen", day, origin)


def _ocr_events(clip_dir: Path, steps: JsonMap) -> Iterator[Evidence]:
    """Local resolutions bypass CPA, so they live in the original frame/banner readings."""
    for path in sorted((clip_dir / "speaker").glob("*-readings.json")):
        doc = _read(path)
        mode = path.name.removesuffix("-readings.json")
        step = "subtitles" if mode.startswith("look") else "speaker"
        day = _day(doc) or _day(_obj(steps.get(step)))
        for index, frame in enumerate(_rows(doc.get("frames"))):
            if frame.get("source") == "local_ocr":
                yield Evidence({"model": doc.get("ocr_model"), **frame}, "subtitle-frame" if step == "subtitles"
                               else "speaker-screen", day, f"{path.name}/{index}")
    banner = clip_dir / "work/banner.json"
    if banner.is_file():
        doc = _read(banner)
        if doc.get("source") == "local_ocr":
            yield Evidence(doc, "work-banner", _day(_obj(steps.get("subtitles"))), "work/banner.json")


def _receipt_name(row: JsonMap) -> str:
    path = _name(row, "receipt", "receipt_path")
    if not path and "/listen/receipts/" in "/" + _name(row, "file"):
        path = _name(row, "file")
    return Path(path).name if path else ""


def _ident(row: JsonMap) -> str:
    return _name(row, "request_id", "agy_conversation_id")


def _identity(e: Evidence) -> tuple[str, ...]:
    row = e.row
    if physical := _ident(row):
        return ("request", physical)
    if receipt := _receipt_name(row):
        return ("receipt", receipt)
    # File-backed calls have clip-wide identities (also when archived by retitle).
    # Bare logical IDs can be reused by two unrelated steps.
    call = _name(row, "call_id") or Path(_name(row, "file")).name or e.origin
    location = _name(row, "file") or e.scope
    prompt, response = _name(row, "prompt_sha256"), _name(row, "response_sha256")
    usage = json.dumps(row.get("usage"), sort_keys=True) if prompt and response else ""
    return ("call", location, call, _model(row), _name(row, "fallback_from"), prompt, response, usage)


def _reused(row: JsonMap) -> bool:
    return row.get("cached") is True or row.get("shared_cache") is True


def _physical_replies(e: Evidence) -> Iterator[Evidence]:
    row = e.row
    if _reused(row) or row.get("status") == "DISPATCH_RESERVED":
        return
    rejected = list(_rows(row.get("rejected_answers")))
    # When all replies were rejected the final record is a synthetic failure, with no further call.
    if not rejected or row.get("usage") or row.get("complete") or cost_receipts.usd(row.get("cost_usd")) is not None:
        yield e
    for index, reply in enumerate(rejected, 1):
        if _reused(reply):
            continue
        # Re-asks by the same model are separate physical replies, even with the same call_id.
        attempt = reply.get("attempt") or index
        key = repr(_identity(e)) + f"/rejected/{attempt}"
        retry: JsonObject = {**row, **reply, "call_id": key, "usage": reply.get("usage")}
        for field in ("request_id", "agy_conversation_id", "cost_usd", "billing_tier", "key_tier",
                      "transport", "agy_model", "recorded_at", "timestamp_utc", "at", "timestamp", "completed_at"):
            if field not in reply:
                retry.pop(field, None)
        yield Evidence(retry, e.purpose, e.day, key, e.scope)


def _call(e: Evidence, cutoff: str) -> Call:
    row = e.row
    day = _day(row) or e.day
    model = _model(row)
    slug = model.lower().replace(" ", "-")
    channel, paid = _billing(row, slug, day, cutoff)
    tokens = Tokens(0, 0, 0, 0, 0) if channel == "local_ocr" else _tokens(row)
    price = _price(slug, tokens, channel, _obj(row.get("usage")))
    recorded = cost_receipts.usd(row.get("cost_usd"))
    payment: Payment
    if recorded is not None:
        # A billing amount remains evidence even when an older receipt omits the upstream tier.
        cash, payment = recorded, "recorded"
        if recorded > ZERO and paid is False and channel not in ("agy", "local_ocr"):
            channel = "cpa_gpt_unknown" if slug.startswith("gpt-") else "cpa_gemini_unknown"
    elif paid is False:
        cash, payment = ZERO, "zero"
    elif paid and price is not None:
        cash, payment = price, "estimated"
    else:
        cash, payment = None, "unknown"
    return Call(_name(row, "purpose") or e.purpose, channel, model, day, tokens, price, cash, payment, _ident(row))


def _receipt_ids(receipts: dict[str, JsonObject]) -> dict[str, str]:
    names: defaultdict[str, set[str]] = defaultdict(set)
    for name, row in receipts.items():
        for key in (_ident(row), _name(row, "call_id"), Path(name).stem, name.partition(".")[0]):
            if key:
                names[key].add(name)
    return {key: next(iter(matches)) for key, matches in names.items() if len(matches) == 1}


def _with_receipt(item: Evidence, receipts: dict[str, JsonObject], ids: dict[str, str]) -> Evidence:
    row = item.row
    name = _receipt_name(row) or ids.get(_ident(row)) or ids.get(_name(row, "call_id"))
    if not name or name not in receipts:
        return item
    raw = receipts[name]
    if _ident(raw) and _ident(row) and _ident(raw) != _ident(row):
        return item
    merged: JsonObject = {**row, **{k: v for k, v in raw.items() if v not in (None, "", "UNKNOWN")}, "receipt": name}
    if recorded := _day(raw):
        merged["recorded_at"] = recorded
    return Evidence(merged, "subtitle-listen", item.day, item.origin, item.scope)


def _text_receipt_request(state: JsonObject, clip_dir: Path, root: Path, day: str = "") -> tuple[str, list[str]]:
    key = cost_receipts.clip_key(state, clip_dir, root)
    if not key:
        return "", []
    # A step recorded after UTC midnight can own an earlier receipt. A finished earlier step cannot own a later reply.
    calls = {cost_receipts.receipt_call(e.row) for e in _state_events(state)
             if not _reused(e.row) and (not day or not e.day or max(_day(e.row), e.day) >= day)}
    return key, sorted(calls - {""})


def _read_text_receipts(root: Path, wanted: dict[str, list[str]],
                        remote: Remote | None) -> dict[str, dict[str, list[JsonObject]]]:
    from subprocess import TimeoutExpired

    try:
        return cost_receipts.read_receipts(root, wanted, remote)
    except (OSError, ValueError, TimeoutExpired) as exc:
        LOG.warning("文字调用归属回执无法读取 (%s)", type(exc).__name__)
        return {}


def summarize_clip(state_data: ClipData | JsonMap, clip_dir: Path, *, remote: Remote | None = None,
                   text_receipts: dict[str, list[JsonObject]] | None = None) -> tuple[Call, ...]:
    """One row per retained physical reply. Receipt paths in evidence are identifiers, never paths to open."""
    state = _obj(state_data)
    if text_receipts is None:
        root = Path(layout().work_root)
        key, names = _text_receipt_request(state, clip_dir, root)
        text_receipts = _read_text_receipts(root, {key: names} if names else {}, remote).get(key, {})
    sub_day = _day(_obj(_obj(state.get("steps")).get("subtitles")))
    receipts = {p.name: row for p in sorted((clip_dir / "listen/receipts").glob("*.json")) if (row := _read(p))}
    by_id = _receipt_ids(receipts)
    cutoff = date.fromisoformat(os.environ.get("MANUAL_LANE_SOL_PAID_AFTER", "2026-12-04")).isoformat()
    retained: dict[tuple[str, ...], Evidence] = {}
    # The trace drops some physical identity fields. Its text/frame results supplement missing state calls only.
    in_state: set[str] = set()

    def add(e: Evidence) -> None:
        if _reused(e.row):
            return
        matched = cost_receipts.match_receipt(e.row, text_receipts)
        event = Evidence(matched, e.purpose, e.day, e.origin, e.scope)
        for item in _physical_replies(_with_receipt(event, receipts, by_id)):
            key = _identity(item)
            if prior := retained.get(key):
                # Duplicates can be partial projections (e.g. review gained a tier or a timestamp).
                fields = {**item.row, **{k: v for k, v in prior.row.items() if v not in (None, "", "UNKNOWN")}}
                item = Evidence(fields, prior.purpose, prior.day or item.day, prior.origin, prior.scope)
            retained[key] = item

    for event in _state_events(state):
        add(event)
        if event.row.get("call_id") and not _reused(event.row):
            in_state.add(_name(event.row, "call_id"))
    for event in _trace_events(clip_dir, sub_day):
        if _name(event.row, "call_id") not in in_state:
            add(event)
    for name, row in receipts.items():
        add(Evidence({**row, "receipt": name}, "subtitle-listen", sub_day if name.startswith("AG") else "", name))
    for event in _ocr_events(clip_dir, _obj(state.get("steps"))):
        add(event)
    return tuple(_call(e, cutoff) for e in retained.values())


def _amount(values: Iterable[Decimal | int | None], *, money: bool = False) -> str:
    items = list(values)
    known = [v for v in items if v is not None]
    if not known and items:
        return "unknown"
    total = sum(known)
    if money:
        whole, _, fraction = format(Decimal(total), "f").partition(".")
        text = f"${whole}.{fraction.rstrip('0').ljust(2, '0')}"
    else:
        text = f"{total:,}"
    return text + (" + unknown" if len(known) != len(items) else "")


def _list_price(calls: Iterable[Call]) -> str:
    return _amount((c.cost_usd for c in calls), money=True)


def _cash_totals(calls: Iterable[Call]) -> tuple[Decimal, Decimal, int]:
    recorded, estimated, unknown = ZERO, ZERO, 0
    for call in calls:
        if call.payment == "recorded" and call.paid_usd is not None:
            recorded += call.paid_usd
        elif call.payment == "estimated" and call.paid_usd is not None:
            estimated += call.paid_usd
        elif call.payment == "unknown":
            unknown += 1
    return recorded, estimated, unknown


def render_process_cost_section(calls: Sequence[Call]) -> str:
    groups: defaultdict[tuple[str, str, str], list[Call]] = defaultdict(list)
    for c in calls:
        groups[c.purpose, c.channel, c.model].append(c)
    agy = [c for c in calls if c.channel == "agy"]
    gemini = [c for c in calls if c.channel == "cpa_gemini_unknown"]
    unknown_route = [c for c in calls if c.channel == "gemini_unknown_channel"]
    recorded, estimated, unknown = _cash_totals(calls)
    lines = [HEADING, "",
             f"共 {len(calls)} 次，{_amount(c.tokens.total for c in calls)} tokens。"
             f"回执实付 {_amount([recorded], money=True)}，付费估算 {_amount([estimated], money=True)}，"
             f"现金未知 {unknown} 次。agy 配额 {len(agy)} 次（牌价 {_list_price(agy)}），"
             f"CPA Gemini 未知档 {len(gemini)} 次（牌价 {_list_price(gemini)}），"
             f"Gemini 通道未知 {len(unknown_route)} 次（牌价 {_list_price(unknown_route)}）。"
             f"本地 OCR {sum(c.channel == 'local_ocr' for c in calls)} 次。", "",
             "| 用途 | 通道 | 模型 | 调用 | 输入 | 缓存读 | 输出 | 牌价 USD | 回执实付 USD | 付费估算 USD | 现金未知次数 |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for key, rows in sorted(groups.items()):
        recorded, estimated, unknown = _cash_totals(rows)
        cells = [s.replace("|", r"\|").replace("\n", " ") for s in key]
        cells.extend((str(len(rows)), _amount(c.tokens.input for c in rows), _amount(c.tokens.cached for c in rows),
                      _amount(c.tokens.output for c in rows), _list_price(rows),
                      _amount([recorded], money=True), _amount([estimated], money=True), str(unknown)))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join([*lines, END, ""])


def refresh_process(state_path: Path, clip_dir: Path, *, remote: Remote | None = None) -> None:
    """Append changed usage at the run or retitle boundary, preserving existing PROCESS bytes."""
    path = clip_dir / "PROCESS.md"
    if not path.is_file():
        return
    try:
        # A direct write_process caller (retitle) can hold an older in-memory ClipState.
        state = _obj(json.loads(state_path.read_bytes()))
        section = render_process_cost_section(summarize_clip(state, clip_dir, remote=remote)).encode()
        history = b"\n" + path.read_bytes()
        end_marker = f"\n{END}\n".encode()
        end = history.rfind(end_marker)
        if end >= 0:
            start = history.rfind(f"\n{HEADING}\n".encode(), 0, end)
            if start >= 0 and history[start + 1:end + len(end_marker)] == section:
                return
        with path.open("ab") as sink:
            sink.write((b"\n" if history.endswith(b"\n") else b"\n\n") + section)
    except Exception as exc:  # noqa: BLE001 - optional reporting cannot interrupt the recorded production step
        LOG.warning("本片花费汇总未刷新 %s (%s)", clip_dir.name, type(exc).__name__)


def _day_receipt(task: Path, day: str) -> Path:
    return task / "auto" / f"paid-alert-{day}.json"


def _daily_calls(task: Path, day: str, remote: Remote | None = None) -> Iterator[Call]:
    # A retained receipt copied between clips still represents one provider request.
    identified: dict[str, Call] = {}
    root = Path(layout().work_root)
    states = [(_read(path), task / "clips" / path.stem) for path in sorted((task / "state").glob("*.json"))]
    requests = [_text_receipt_request(state, clip, root, day) for state, clip in states]
    media = _read_text_receipts(root, {key: names for key, names in requests if names}, remote)
    for (state, clip), (key, _) in zip(states, requests, strict=True):
        for call in summarize_clip(state, clip, text_receipts=media.get(key, {})):
            if call.day != day:
                continue
            if not call.request_id:
                yield call
            elif (call.request_id not in identified or PAYMENT_EVIDENCE.index(call.payment)
                  > PAYMENT_EVIDENCE.index(identified[call.request_id].payment)):
                identified[call.request_id] = call
    yield from identified.values()


def _deliver(receipt: Path, base: Path, day: str, recorded: Decimal, estimated: Decimal,
             limit: Decimal, message: str) -> str | None:
    from .step_io import _write_atomic

    receipt.parent.mkdir(parents=True, exist_ok=True)
    with (receipt.parent / ".paid-alert.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        if receipt.exists():
            return None
        name = f"paid-{day}"
        report = base / "reports" / f"ALERT_{name}.txt"
        # Repair a crash between the append-only sink and the atomic acknowledgement without appending twice.
        if not report.is_file() or not any(f" {day} UTC " in line and line.endswith("生产继续。")
                                           for line in report.read_text(encoding="utf-8").splitlines()):
            runner_alerts.write_alert(base, name, message)
        _write_atomic(receipt, json.dumps({"day_utc": day, "paid_usd": float(recorded + estimated),
                                           "recorded_paid_usd": float(recorded), "estimated_paid_usd": float(estimated),
                                           "threshold_usd": float(limit),
                                           "message": message}, ensure_ascii=False) + "\n")
    return message


def check_daily_paid_alert(task_dir: Path, *, today_utc: str | None = None, threshold_usd: float = 2.0,
                           alert_dir: Path | None = None, remote: Remote | None = None) -> str | None:
    """First strictly over-threshold observation per UTC day; delivery failures are retryable warnings."""
    try:
        day = date.fromisoformat(today_utc).isoformat() if today_utc else datetime.now(timezone.utc).date().isoformat()
        receipt = _day_receipt(task_dir, day)
        if receipt.exists():
            return None
        calls = list(_daily_calls(task_dir, day, remote))
        recorded, estimated, unknown = _cash_totals(calls)
        paid = recorded + estimated
        limit = Decimal(str(threshold_usd))
        if paid <= limit:
            return None
        gemini = _list_price(c for c in calls if c.channel == "cpa_gemini_unknown")
        message = (f"{day} UTC 付费合计 {_amount([paid], money=True)}，超过 {_amount([limit], money=True)}。"
                   f"回执实付 {_amount([recorded], money=True)}，付费估算 {_amount([estimated], money=True)}，"
                   f"现金未知 {unknown} 次，CPA Gemini 未知档牌价 {gemini}。生产继续。")
        try:
            return _deliver(receipt, alert_dir or task_dir / "auto/alerts", day, recorded, estimated, limit, message)
        except OSError as exc:
            return f"{message} 告警投递未完成（{type(exc).__name__}），下次重试。"
    except Exception as exc:  # noqa: BLE001 - no accounting/notification failure may stop production
        return f"每日付费告警检查未完成（{type(exc).__name__}），下次重试，生产继续。"


def round_paid_warning(task: Path, remote: Remote | None = None) -> dict[str, str]:
    day = datetime.now(timezone.utc).date().isoformat()
    warning = check_daily_paid_alert(task, today_utc=day, remote=remote)
    receipt = _day_receipt(task, day)
    if not warning:
        try:
            warning = _name(_read(receipt), "message") if receipt.is_file() else None
        except OSError as exc:
            warning = f"当日付费告警回执无法读取（{type(exc).__name__}），生产继续。"
    return {"paid_warning": warning} if warning else {}
