"""Read the manual lane's retained call evidence and price it. Nothing here notifies or blocks."""
from __future__ import annotations

import functools
import importlib
import inspect
import json
import logging
import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeVar, cast

_F = TypeVar("_F", bound=Callable[..., object])
require: Callable[..., Callable[[_F], _F]]
ensure: Callable[..., Callable[[_F], _F]]
try:
    _icontract = importlib.import_module("icontract")
    ensure, require = cast("Callable[..., Callable[[_F], _F]]", _icontract.ensure), cast("Callable[..., Callable[[_F], _F]]", _icontract.require)
except ImportError:
    def _mk_contract(pred: Callable[..., bool], check_result: bool) -> Callable[[_F], _F]:
        def _dec(fn: _F) -> _F:
            sig, pnames = inspect.signature(fn), set(inspect.signature(pred).parameters)
            @functools.wraps(fn)
            def _wrap(*a: object, **k: object) -> object:
                bound = sig.bind(*a, **k)
                bound.apply_defaults()
                if not check_result and not pred(**{x: bound.arguments[x] for x in pnames if x in bound.arguments}):
                    raise AssertionError(f"precondition failed in {fn.__name__}")
                res = fn(*a, **k)
                if check_result and not pred(**{x: {**bound.arguments, "result": res}[x] for x in pnames if x in bound.arguments or x == "result"}):
                    raise AssertionError(f"postcondition failed in {fn.__name__}")
                return res
            return cast(_F, _wrap)
        return _dec

    def require(pred: Callable[..., bool], *_a: object, **_k: object) -> Callable[[_F], _F]:
        return _mk_contract(pred, False)

    def ensure(pred: Callable[..., bool], *_a: object, **_k: object) -> Callable[[_F], _F]:
        return _mk_contract(pred, True)

from src.autoslice.base.cpa_gemini_client import JsonMap, JsonObject, JsonValue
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
RELAY = {"paid_relay", "relay", "moeai", "moeai_plus", "moeai_enterprise", "sudocode", "sudocode_plus", "sudocode_pro"}
SUDOCODE_FROM = "2026-12-08"  # U738: CPA switched Sol fallback from moeai back to sudocode codex (Codex-Plus)
PAID_KEY = {"paid", "paid_backup", "paid_key"}
SOL = ("gpt-6.2-sol", "gpt-6.1-sol")
ASTRA = ("gpt-6.3-astra", "gpt-6.2-astra")
TABLE_FILE = Path(__file__).resolve().parents[3] / "assets/manual_lane/price_table.v1.json"
TABLE_SCHEMA = "manual-lane-price-table.v1"
MICRO = Decimal("0.000001")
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
        if relay and "moeai_plus" in tiers and "moeai_enterprise" not in tiers:
            return "cpa_sol_plus", True
        if relay and "sudocode_pro" in tiers:
            return "cpa_sol_sudocode_pro", True
        if relay and ("moeai" in tiers or "moeai_enterprise" in tiers):
            return "cpa_sol_moeai", True
        if paid_key and not relay:
            return "cpa_sol_paid_key", True
        if relay or (day and day > cutoff):
            if not (tiers & {"sudocode", "sudocode_plus"}) and day and day < SUDOCODE_FROM:
                return "cpa_sol_moeai", True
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


@dataclass(frozen=True)
class Rate:
    currency: str
    input: Decimal
    cached: Decimal
    output: Decimal


@dataclass(frozen=True)
class PriceTable:
    usd_cny: Decimal
    routes: dict[str, dict[str, Rate]]
    channels: dict[str, str]
    list_route: str
    mai_usd_per_hour: Decimal = Decimal("0.10")


@lru_cache(maxsize=1)
def price_table() -> PriceTable:
    """The lane's one price table (assets/manual_lane/price_table.v1.json), checked once where it enters."""
    doc = _obj(json.loads(TABLE_FILE.read_text(encoding="utf-8")))
    if doc.get("schema_version") != TABLE_SCHEMA:
        raise ValueError(f"{TABLE_FILE}: schema_version must be {TABLE_SCHEMA}")
    routes: dict[str, dict[str, Rate]] = {}
    for name, block in _obj(doc.get("routes")).items():
        currency = _obj(block).get("currency")
        if currency not in ("CNY", "USD"):
            raise ValueError(f"{TABLE_FILE}: route {name} needs currency CNY or USD")
        rows = {family: row for family, row in _obj(block).items() if isinstance(row, list)}
        routes[name] = {family: Rate(currency, *(Decimal(str(v)) for v in row)) for family, row in rows.items()}
        if any(len(row) != 3 or min(map(Decimal, map(str, row))) < 0 for row in rows.values()):
            raise ValueError(f"{TABLE_FILE}: route {name} rows are [input, cached, output], not negative")
    channels = {str(k): str(v) for k, v in _obj(doc.get("channels")).items()}
    list_route = str(doc.get("list_route"))
    if not set(channels.values()) | {list_route} <= set(routes) or {r.currency for r in routes[list_route].values()} != {"USD"}:
        raise ValueError(f"{TABLE_FILE}: every channel needs a known route and list_route must be priced in USD")
    mai_raw = _obj(_obj(doc.get("audio_asr")).get("mai")).get("usd_per_hour", "0.10")
    mai_rate = Decimal(str(mai_raw))
    if not mai_rate.is_finite() or mai_rate < ZERO:
        raise ValueError(f"{TABLE_FILE}: audio_asr.mai.usd_per_hour must be finite and >= 0")
    return PriceTable(Decimal(str(_obj(doc.get("fx")).get("usd_cny"))), routes, channels, list_route, mai_rate)


def mai_usd_per_hour() -> Decimal:
    """Active MAI USD/hour rate (MANUAL_LANE_MAI_USD_PER_HOUR overrides price_table.v1.json)."""
    raw = os.environ.get("MANUAL_LANE_MAI_USD_PER_HOUR")
    if raw is not None and raw.strip():
        try:
            val = Decimal(raw.strip())
        except InvalidOperation as exc:
            raise ValueError(f"MANUAL_LANE_MAI_USD_PER_HOUR must be a decimal number, got {raw!r}") from exc
        if not val.is_finite() or val < ZERO:
            raise ValueError(f"MANUAL_LANE_MAI_USD_PER_HOUR must be finite and >= 0, got {raw!r}")
        return val
    return price_table().mai_usd_per_hour


@require(lambda duration_ms, usd_per_hour, usd_cny: (
    type(duration_ms) is int and duration_ms >= 0
    and isinstance(usd_per_hour, Decimal) and usd_per_hour.is_finite() and usd_per_hour >= ZERO
    and isinstance(usd_cny, Decimal) and usd_cny.is_finite() and usd_cny > ZERO
))
@ensure(lambda duration_ms, usd_per_hour, result: (
    result >= ZERO and ((duration_ms == 0 or usd_per_hour == ZERO) == (result == ZERO))
))
def mai_audio_charge_cny(duration_ms: int, usd_per_hour: Decimal, usd_cny: Decimal) -> Decimal:
    """1-homogeneous cash charge in CNY for a billed MAI audio duration in milliseconds."""
    return (Decimal(duration_ms) * usd_per_hour * usd_cny) / Decimal(3_600_000)


def _family(model: str) -> str:
    if model.startswith(SOL):
        return "sol"
    if model.startswith(ASTRA):
        return "astra"
    return next((f for f in ("hydrogen", "neon") if model.startswith("gemini-4-" + f)), "")


def _rate(route: str, model: str) -> Rate | None:
    rows = price_table().routes[route]
    return rows.get(_family(model)) or rows.get("*")


def _charge(rate: Rate, tokens: Tokens) -> Decimal | None:
    """Amount in the rate's currency. Cached input is a part of input and has its own price."""
    if tokens.input is None or tokens.output is None:
        return None
    cached = _valid_cached(tokens)
    return ((tokens.input - cached) * rate.input + cached * rate.cached + tokens.output * rate.output) / MILLION


def _valid_cached(tokens: Tokens) -> int:
    # A counter above the input it belongs to is not trusted.
    return tokens.cached if tokens.input is not None and tokens.cached <= tokens.input else 0


def _price(model: str, tokens: Tokens, channel: str) -> Decimal | None:
    """List price in USD, kept beside the cash for comparison."""
    if channel == "local_ocr":
        return ZERO
    rate = _rate(price_table().list_route, model)
    return _charge(rate, tokens) if rate else None


def _cash(model: str, tokens: Tokens, channel: str) -> tuple[Decimal, Decimal] | None:
    """(CNY, USD) the channel's route charges for these tokens; None without a route, a price or usage."""
    table = price_table()
    route = table.channels.get(channel)
    rate = _rate(route, model) if route else None
    amount = _charge(rate, tokens) if rate else None
    if rate is None or amount is None:
        return None
    if rate.currency == "USD":
        return amount * table.usd_cny, amount
    return amount, (amount / table.usd_cny).quantize(MICRO)


def list_rate(model: str) -> tuple[Decimal, Decimal] | None:
    """(input, output) list price in USD per 1M tokens of the model (its wire name or a prefix of it), None unknown.

    Read from the lane's one price table; the fallback rule (tests/test_fallback_never_dearer.py) compares with it."""
    rate = _rate(price_table().list_route, model)
    return (rate.input, rate.output) if rate else None


def cash_rate(model: str) -> tuple[Decimal, Decimal] | None:
    """(input, output) in CNY per 1M tokens of the route the model's paid calls really take once the free and
    subscription channels are used up (维护者: the real channel's cash price is the yardstick). That is the
    route of its unrecorded-pool channel in the table (cpa_gpt_unknown, cpa_gemini_unknown): the dearer pool when the
    pool is not recorded. None for a model the table does not price this way."""
    table = price_table()
    channel = "cpa_gpt_unknown" if model.startswith("gpt-") else "cpa_gemini_unknown" if model.startswith("gemini") else ""
    rate = _rate(table.channels[channel], model) if channel else None
    if rate is None:
        return None
    scale = table.usd_cny if rate.currency == "USD" else Decimal(1)
    return rate.input * scale, rate.output * scale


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
    cash_cny: Decimal | None    # cash in CNY by the price table; for payment "unknown" the cap if its channel is priced
    request_id: str             # only provider-issued identities are shared across clips
    step: str = ""              # the pipeline step (a state `steps` key) that made the call; call_budget counts per step
    audio_ms: int = 0           # billed audio milliseconds for timed ASR calls (azure_mai)


@dataclass(frozen=True)
class Evidence:
    row: JsonObject
    purpose: str
    day: str
    origin: str
    scope: str = ""
    step: str = ""


def _events(block: JsonMap, purpose: str, origin: str, field: str = "cpa", day: str = "",
            step: str = "") -> Iterator[Evidence]:
    for index, row in enumerate(_rows(block.get(field))):
        yield Evidence(row, purpose, _day(block) or day, f"{origin}/{field}/{index}", purpose, step or purpose)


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
            for event in _events(block, "retitle", origin, field, step="title_cover"):
                if event.row not in active.get(_name(event.row, "call_id"), ()):
                    yield event


# The agent's traces under subs/: one per run (`agent-trace[.b].json`), and the ones of conversations that were not gone on from
# (`.stale-N`, step3_refused.archive).  Their payments are real and counted.  The copy taken when a run is taken up again
# (`.pre-resume`) is the same events the run's own file carries on with: it only changes where they are kept, so it is not read.
TRACE_FILE = re.compile(r"agent-trace(?:\.[a-z])?(?:\.(stale-\d+))?\.json")


def _usage_key(row: JsonMap) -> str:
    return json.dumps(row.get("usage"), sort_keys=True)


def _trace_events(clip_dir: Path, step_day: str, in_state: dict[str, list[str]]) -> Iterator[Evidence]:
    """The trace events the state does not already hold (`in_state`: the clip's state calls by call id -> their usage).  An
    archived conversation reuses the call ids of the one after it, so its events count unless the state holds that very call."""
    for path in sorted((clip_dir / "subs").glob("agent-trace*.json")):
        if not (named := TRACE_FILE.fullmatch(path.name)):
            continue
        for e in _events_of_trace(path, step_day):
            call = _name(e.row, "call_id")
            if call in in_state and (not named.group(1) or _usage_key(e.row) in in_state[call]):
                continue
            yield replace(e, scope=f"{e.scope}@{path.name}") if named.group(1) else e


def _events_of_trace(path: Path, step_day: str) -> Iterator[Evidence]:
    for index, event in enumerate(_rows(_read(path).get("events"))):
        if _reused(event) or _reused(_obj(event.get("result"))):
            continue
        day = _day(event) or step_day
        origin = f"{path.name}/{index}"
        if event.get("event") == "cpa_result":
            yield Evidence(event, "subtitle-agent", day, origin, "subtitles", "subtitles")
        elif event.get("event") == "tool_result" and _obj(event.get("request")).get("tool") == "frame":
            yield from _events(_obj(event.get("result")), "subtitle-frame", origin, day=day, step="subtitles")
        elif event.get("event") == "work_context":
            yield from _events(event, "work-context", origin, day=day, step="subtitles")
        elif event.get("event") == "listen_result":
            result = _obj(event.get("result"))
            if result.get("usage") and not result.get("shared_cache"):
                yield Evidence({**_obj(result.get("record")), **result}, "subtitle-listen", day, origin, step="subtitles")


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
                               else "speaker-screen", day, f"{path.name}/{index}", step=step)
    banner = clip_dir / "work/banner.json"
    if banner.is_file():
        doc = _read(banner)
        if doc.get("source") == "local_ocr":
            yield Evidence(doc, "work-banner", _day(_obj(steps.get("subtitles"))), "work/banner.json", step="subtitles")


_HEX64, _HEX_SHORT = re.compile(r"^[0-9a-f]{64}$"), re.compile(r"^[0-9a-f]{12,64}$")


def _parse_mai_cache_name(stem: str) -> tuple[str, str, str]:
    head, sep, tail = (stem[4:] if stem.startswith("mai-") else stem).rpartition("-")
    if not sep or not _HEX64.fullmatch(tail):
        return (stem[4:] if stem.startswith("mai-") else stem), "", ""
    head2, sep2, mid = head.rpartition("-")
    return (head2, mid, tail) if (sep2 and _HEX_SHORT.fullmatch(mid)) else (head, "", tail)


def _mai_ev(model: str, hw: str, sha: str, dur: int, purpose: str, day: str, origin: str, step: str) -> Evidence:
    key: list[JsonValue] = ["mai_audio", model or "mai-transcribe-2.5", hw, sha or origin]
    return Evidence({"channel": "azure_mai", "model": str(key[1]), "audio_ms": dur, "_mai_key": key}, purpose, day, origin, step=step)


def _mai_asr_events(clip_dir: Path, steps: JsonMap) -> Iterator[Evidence]:
    """Deduplicated physical MAI-Transcribe audio calls across whole-clip, window result, and win/cache receipts."""
    witness_dir = clip_dir / "witness"
    if not witness_dir.is_dir():
        return
    sub_day = _day(_obj(steps.get("subtitles")))
    if (whole := witness_dir / "mai.json").is_file():
        doc = _read(whole)
        if dur := _n(_obj(doc.get("billed")), "duration_ms"):
            yield _mai_ev(_name(doc, "model"), _name(doc, "hotwords_sha256"), _name(doc, "input_sha256", "audio_sha256"),
                          dur, "subtitle-witness-mai", _day(doc) or sub_day, "witness/mai.json", "subtitles")
    for path in sorted(witness_dir.glob("result-windows-*.json")):
        try:
            raw = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        purpose, step = ("wide-held-mai", "review") if "wide-held" in path.name else ("window-mai", "subtitles")
        step_day = _day(_obj(steps.get(step))) or sub_day
        for idx, row in enumerate(_rows(raw)):
            if row.get("provider") != "mai" or row.get("status") == "MISSING" or not (sha := _name(row, "audio_sha256")):
                continue
            dur = _n(_obj(row.get("billed")), "duration_ms")
            if dur is None and row.get("status") == "OK":
                dur = _n(row, "excerpt_ms")
            if dur and dur > 0:
                yield _mai_ev(_name(row, "model"), _name(row, "hotwords_sha256"), sha,
                              dur, purpose, _day(row) or step_day, f"{path.name}/{idx}", step)
    if (cache_dir := witness_dir / "win" / "cache").is_dir():
        for path in sorted(cache_dir.glob("mai-*.json")):
            doc = _read(path)
            if dur := _n(_obj(doc.get("billed")), "duration_ms"):
                fm, fh, fs = _parse_mai_cache_name(path.stem)
                yield _mai_ev(_name(doc, "model") or fm, _name(doc, "hotwords_sha256") or fh, _name(doc, "audio_sha256") or fs,
                              dur, "window-mai", _day(doc) or sub_day, f"witness/win/cache/{path.name}", "subtitles")


def _receipt_name(row: JsonMap) -> str:
    path = _name(row, "receipt", "receipt_path")
    if not path and "/listen/receipts/" in "/" + _name(row, "file"):
        path = _name(row, "file")
    return Path(path).name if path else ""


def _ident(row: JsonMap) -> str:
    return _name(row, "request_id", "agy_conversation_id")


def _identity(e: Evidence) -> tuple[str, ...]:
    row = e.row
    if isinstance(mai_key := row.get("_mai_key"), list):
        return tuple(str(x) for x in mai_key)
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
        # a reply the model the call fell back from spent names that model (step_io._ask_cpa)
        before = f"@{reply['model']}" if reply.get("model") else ""
        key = repr(_identity(e)) + f"/rejected/{attempt}{before}"
        retry: JsonObject = {**row, **reply, "call_id": key, "usage": reply.get("usage")}
        for field in ("request_id", "agy_conversation_id", "cost_usd", "billing_tier", "key_tier",
                      "transport", "agy_model", "route_tag", "reported_model", "recorded_at", "timestamp_utc", "at", "timestamp", "completed_at",
                      *(("wire_model", "identity_model", "requested_model", "response_model", "fallback_from") if before else ())):
            if field not in reply:
                retry.pop(field, None)
        yield Evidence(retry, e.purpose, e.day, key, e.scope, e.step)


def _call(e: Evidence, cutoff: str) -> Call:
    row = e.row
    day = _day(row) or e.day
    model = _model(row)
    if row.get("channel") == "azure_mai":
        audio_ms = _n(row, "audio_ms") or 0
        rate_h, fx = mai_usd_per_hour(), price_table().usd_cny
        mai_usd = (Decimal(audio_ms) * rate_h) / Decimal(3_600_000)
        cny = mai_audio_charge_cny(audio_ms, rate_h, fx)
        return Call(_name(row, "purpose") or e.purpose, "azure_mai", model, day, Tokens(0, 0, 0, 0, 0),
                    mai_usd, mai_usd, "estimated", cny, _ident(row), e.step or e.purpose, audio_ms=audio_ms)
    slug = model.lower().replace(" ", "-")
    channel, paid = _billing(row, slug, day, cutoff)
    tokens = Tokens(0, 0, 0, 0, 0) if channel == "local_ocr" else _tokens(row)
    price = _price(slug, tokens, channel)
    cash = _cash(slug, tokens, channel)
    recorded = cost_receipts.usd(row.get("cost_usd"))
    payment: Payment
    if recorded is not None:
        # A billing amount remains evidence even when an older receipt omits the upstream tier.
        paid_usd, payment, cny = recorded, "recorded", recorded * price_table().usd_cny
        if recorded > ZERO and paid is False and channel not in ("agy", "local_ocr"):
            channel = "cpa_gpt_unknown" if slug.startswith("gpt-") else "cpa_gemini_unknown"
    elif paid is False:
        paid_usd, payment, cny = ZERO, "zero", ZERO
    elif paid and cash:
        paid_usd, payment, cny = cash[1], "estimated", cash[0]
    else:
        # Unknown evidence is not cash, but a priced channel shows the most it could have cost.
        paid_usd, payment, cny = None, "unknown", cash[0] if cash and paid is None else None
    return Call(_name(row, "purpose") or e.purpose, channel, model, day, tokens, price, paid_usd, payment, cny, _ident(row),
                e.step or e.purpose)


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
    return Evidence(merged, "subtitle-listen", item.day, item.origin, item.scope, item.step)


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
    in_state: dict[str, list[str]] = {}

    def add(e: Evidence) -> None:
        if _reused(e.row):
            return
        matched = cost_receipts.match_receipt(e.row, text_receipts)
        event = Evidence(matched, e.purpose, e.day, e.origin, e.scope, e.step)
        for item in _physical_replies(_with_receipt(event, receipts, by_id)):
            key = _identity(item)
            if prior := retained.get(key):
                # Duplicates can be partial projections (e.g. review gained a tier or a timestamp).
                fields = {**item.row, **{k: v for k, v in prior.row.items() if v not in (None, "", "UNKNOWN")}}
                item = Evidence(fields, prior.purpose, prior.day or item.day, prior.origin, prior.scope, prior.step or item.step)
            retained[key] = item

    for event in _state_events(state):
        add(event)
        if event.row.get("call_id") and not _reused(event.row):
            in_state.setdefault(_name(event.row, "call_id"), []).append(_usage_key(event.row))
    for event in _trace_events(clip_dir, sub_day, in_state):
        add(event)
    for name, row in receipts.items():
        add(Evidence({**row, "receipt": name}, "subtitle-listen", sub_day if name.startswith("AG") else "", name, step="subtitles"))
    for event in _ocr_events(clip_dir, _obj(state.get("steps"))):
        add(event)
    for event in _mai_asr_events(clip_dir, _obj(state.get("steps"))):
        add(event)
    return tuple(_call(e, cutoff) for e in retained.values())


def _amount(values: Iterable[Decimal | int | None], *, money: bool = False, cny: bool = False) -> str:
    items = list(values)
    known = [v for v in items if v is not None]
    if not known and items:
        return "unknown"
    total = sum(known)
    if money or cny:
        whole, _, fraction = format(Decimal(total).quantize(MICRO), "f").partition(".")
        text = f"{'¥' if cny else '$'}{whole}.{fraction.rstrip('0').ljust(2, '0')}"
    else:
        text = f"{total:,}"
    return text + (" + unknown" if len(known) != len(items) else "")


def _list_price(calls: Iterable[Call]) -> str:
    return _amount((c.cost_usd for c in calls), money=True)


def _cash_totals(calls: Iterable[Call]) -> tuple[Decimal, Decimal, int]:
    """CNY (the per-clip table's currency) of recorded amounts and of estimates at the cash price table, plus the calls of unknown payment."""
    recorded, estimated, unknown = ZERO, ZERO, 0
    for call in calls:
        if call.payment == "recorded" and call.cash_cny is not None:
            recorded += call.cash_cny
        elif call.payment == "estimated" and call.cash_cny is not None:
            estimated += call.cash_cny
        elif call.payment == "unknown":
            unknown += 1
    return recorded, estimated, unknown


def _cny(calls: Iterable[Call], *payments: Payment) -> list[Decimal | None]:
    return [c.cash_cny for c in calls if c.payment in payments]


def _hit_rate(calls: Iterable[Call]) -> str:
    rows = [c.tokens for c in calls if c.tokens.input]
    total = sum(t.input or 0 for t in rows)
    return f"{100 * sum(_valid_cached(t) for t in rows) / total:.1f}%" if total else "-"


def _by_channel(calls: Sequence[Call]) -> str:
    parts = []
    for channel in sorted({c.channel for c in calls}):
        rows = [c for c in calls if c.channel == channel]
        known, cap = _cny(rows, "recorded", "estimated", "zero"), _cny(rows, "unknown")
        cash = _amount(known or [ZERO], cny=True)
        parts.append(f"{channel} {len(rows)} 次 {cash}" + (f"（未知档上限 {_amount(cap, cny=True)}）" if cap else ""))
    return "；".join(parts)


def render_process_cost_section(calls: Sequence[Call]) -> str:
    groups: defaultdict[tuple[str, str, str], list[Call]] = defaultdict(list)
    for c in calls:
        groups[c.purpose, c.channel, c.model].append(c)
    agy = [c for c in calls if c.channel == "agy"]
    gemini = [c for c in calls if c.channel == "cpa_gemini_unknown"]
    unknown_route = [c for c in calls if c.channel == "gemini_unknown_channel"]
    fx = price_table().usd_cny
    lines = [HEADING, "",
             f"共 {len(calls)} 次，{_amount(c.tokens.total for c in calls)} tokens。"
             f"现金 {_amount(_cny(calls, 'recorded', 'estimated', 'zero'), cny=True)}"
             f"（回执实付 {_amount(_cny(calls, 'recorded'), cny=True)}，付费估算 {_amount(_cny(calls, 'estimated'), cny=True)}），"
             f"未知档按通道上限另计 {_amount(_cny(calls, 'unknown'), cny=True)}，"
             f"缓存命中率 {_hit_rate(calls)}；美元牌价对照 {_list_price(calls)}（美元按 {fx} 折人民币，价表 price_table.v1）。", "",
             f"按通道：{_by_channel(calls)}。", "",
             f"agy 配额 {len(agy)} 次（牌价 {_list_price(agy)}），"
             f"CPA Gemini 未知档 {len(gemini)} 次（牌价 {_list_price(gemini)}），"
             f"Gemini 通道未知 {len(unknown_route)} 次（牌价 {_list_price(unknown_route)}）。"
             f"本地 OCR {sum(c.channel == 'local_ocr' for c in calls)} 次。", "",
             "| 用途 | 通道 | 模型 | 调用 | 输入 | 缓存读 | 输出 | 缓存命中率 | 现金 CNY | 其中回执实付 CNY | 其中付费估算 CNY"
             " | 未知档上限 CNY | 现金未知次数 | 牌价 USD |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for key, rows in sorted(groups.items()):
        cells = [s.replace("|", r"\|").replace("\n", " ") for s in key]
        cells.extend((str(len(rows)), _amount(c.tokens.input for c in rows), _amount(c.tokens.cached for c in rows),
                      _amount(c.tokens.output for c in rows), _hit_rate(rows),
                      _amount(_cny(rows, "recorded", "estimated", "zero") or [ZERO], cny=True),
                      _amount(_cny(rows, "recorded") or [ZERO], cny=True),
                      _amount(_cny(rows, "estimated") or [ZERO], cny=True),
                      _amount(_cny(rows, "unknown") or [ZERO], cny=True),
                      str(sum(c.payment == "unknown" for c in rows)), _list_price(rows)))
        lines.append("| " + " | ".join(cells) + " |")
    from . import call_budget    # call_budget reads Call from here

    return "\n".join([*lines, "", *call_budget.process_lines(calls), END, ""])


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


def daily_paid_line(task_dir: Path, *, today_utc: str | None = None, remote: Remote | None = None) -> str:
    """One plain log line of a UTC day's recorded and estimated paid amount. It records; it never blocks or notifies."""
    day = date.fromisoformat(today_utc).isoformat() if today_utc else datetime.now(timezone.utc).date().isoformat()
    recorded, estimated, unknown = _cash_totals(_daily_calls(task_dir, day, remote))
    return (f"{day} UTC 付费合计 {_amount([recorded + estimated], cny=True)}"
            f"（回执实付 {_amount([recorded], cny=True)}，付费估算 {_amount([estimated], cny=True)}，"
            f"现金未知 {unknown} 次；按现金价表，美元按 {price_table().usd_cny} 折算）。")
