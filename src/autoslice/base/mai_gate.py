"""Azure MAI dual-mode 429 diagnostics and host-wide shared circuit breaker.

7-Line Math Spec Card:
1. Domain: HTTP error responses (status, headers, body), UTC clocks, host-bucketed gate dirs,
   whole-clip witness records, and window ASR records.
2. Unknowns: Sanitized MaiErrorDiagnostics, 5-way failure_kind, quota reset timestamp T_reset,
   host circuit-breaker ticket/state transitions, window_mai short-circuit, and ASR terminality.
3. Objective: Zero credential leakage, zero healthy concurrency suppression, bounded transient 429
   backoff recovery (K_max=3), zero network/sleep storm during daily/account quota exhaustion,
   single-flight flock probe recovery at t >= T_reset with 0s SIGKILL release, zero 1->12 cascade,
   and 2D non-terminal wide_held re-entry preserving terminal MOSS records.
4. Constraints: Redact strictly BEFORE truncate (zero 8-byte secret substrings); never alter
   window_mai_mode/max_s/plan_clip_window_mai; never let stale-epoch 200 OK or AUDIO_NOT_CONSUMED
   clear QUOTA_EXHAUSTED; never downgrade QUOTA_EXHAUSTED to TRANSIENT_THROTTLE.
5. Identifiability: Dual-mode parser handles top-level {code, message}, nested {error: {...}},
   APIM {statusCode, message}, and non-JSON; HTTP-date Retry-After uses response Date header.
6. Method: Pure stdlib module with @require/@ensure contracts, kernel flock(mai-probe.lock) +
   in-process mutex single-flight, atomic os.replace state file, and idempotent JSON normalization.
7. Complexity: O(1) bounded memory/disk (<=68KiB body, <=64 headers, <=512B msg); <0.2ms healthy path.
"""

from __future__ import annotations

import email.utils
import fcntl
import hashlib
import json
import math
import os
import random
import re
import threading
import time
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path
from typing import Any, Literal, TypedDict

from src.autoslice.base._contracts import ensure, require


FailureKind = Literal["QUOTA_EXHAUSTED", "TRANSIENT_THROTTLE", "AUTH_CONFIG_ERROR", "TRANSIENT_5XX", "HTTP_OTHER"]
GateStateName = Literal["HEALTHY", "TRANSIENT_THROTTLE", "QUOTA_EXHAUSTED"]
GateDecisionName = Literal["ADMIT_NORMAL", "ADMIT_PROBE", "SHORT_CIRCUIT_QUOTA", "WAIT_TRANSIENT"]
GateOutcomeName = Literal["OK_CONSUMED", "AUDIO_NOT_CONSUMED", "QUOTA_EXHAUSTED", "TRANSIENT_THROTTLE", "TRANSIENT_5XX", "OTHER_ERROR"]


class MaiErrorDiagnostics(TypedDict):
    http_status: int | None
    retry_after_s: float | None
    provider_error_code: str | None
    provider_inner_code: str | None
    provider_error_message: str | None
    response_headers: dict[str, str]
    failure_kind: FailureKind


MAI_GATE_ENV = "MANUAL_LANE_MAI_GATE_DIR"
MAX_ERROR_BODY_BYTES = 65536
MAX_CODE_LEN = 128
MAX_HEADER_VAL_LEN = 256
MAX_MESSAGE_LEN = 512
MAX_CAPTURED_HEADERS = 64
MAX_RETRY_AFTER_S = 8.0 * 86400.0
T_TRANSIENT_MAX_S = 300.0
MIN_COOLDOWN_S = 5.0
FALLBACK_BASE_S = 900.0
FALLBACK_MAX_S = 14400.0
PROBE_RETRY_DELAY_S = 30.0
TRANSIENT_MAX_ATTEMPTS = 3
TRANSIENT_MAX_WAIT_ITERS = 6

_SENSITIVE_HEADER_SUBSTRINGS: tuple[str, ...] = (
    "key", "token", "auth", "cookie", "secret", "signature", "password", "passwd",
    "credential", "location", "content-location", "x-original-url", "x-cpa-trace",
)
_QUOTA_ERROR_CODES = frozenset({
    "quotaexceeded", "quota_exceeded", "insufficient_quota", "insufficient_user_quota",
    "credit_balance_exhausted", "billing_hard_limit_reached", "organization_spend_limit_exceeded",
    "out_of_credit", "usagelimitreached", "usage_limit_reached", "dailyquotaexceeded", "callvolumequotaexceeded",
})
_QUOTA_MESSAGE_SUBSTRINGS: tuple[str, ...] = (
    "daily audio duration quota", "audio duration quota", "call volume quota", "out of call volume quota",
    "quota for this user has been reached", "quota has been reached", "quota reached", "quota exceeded",
    "exceeded your quota", "quota limit", "resets at 00:00 utc", "spending limit", "spending cap",
    "spend limit", "monthly spend", "out of credit", "credit balance", "insufficient quota",
)
_NON_TERMINAL_2XX_REASONS = frozenset({
    "AUDIO_NOT_CONSUMED", "MAI_RESPONSE_NOT_JSON", "MOSS_RESPONSE_NOT_JSON", "MAI_CREDENTIAL_ECHO",
})
_THROTTLE_OR_QUOTA_REASONS = frozenset({"MAI_QUOTA_EXHAUSTED", "MAI_QUOTA_COOLDOWN_SKIPPED", "MAI_RATE_LIMITED"})

_BEARER_RE = re.compile(r"(?i)\b(Bearer|Basic|SharedAccessSignature)\s+[^\s\"'<>]+")
_URL_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s\"'@]+@)")
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&;]|^|\b)(api[-_]?key|ocp[-_]apim[-_]subscription[-_]key|subscription[-_]?key|"
    r"access[-_]?token|id[-_]?token|refresh[-_]?token|token|sig|signature|secret|password|passwd|"
    r"client[-_]?secret)=([^&#\s\"'<>]*)"
)
_JSON_SECRET_RE = re.compile(
    r'(?i)("(?:[^"]*(?:api[-_]?key|subscription[-_]?key|authorization|secret|password|passwd|'
    r'cookie|signature|x-cpa-trace)[^"]*)"\s*:\s*)"[^"]*"'
)
_CTRL_SPACE_RE = re.compile(r"[\r\n\t]+")
_CTRL_DROP_RE = re.compile(r"[\x00-\x1f\x7f]")

_PROC_LOCKS_GUARD = threading.Lock()
_STATE_MUTEXES: dict[str, threading.Lock] = {}
_PROBE_MUTEXES: dict[str, threading.Lock] = {}


def _mutex_for(table: dict[str, threading.Lock], key: str) -> threading.Lock:
    with _PROC_LOCKS_GUARD:
        lk = table.get(key)
        if lk is None:
            lk = threading.Lock()
            table[key] = lk
        return lk


def _canonical_endpoint_host(endpoint_or_host: str) -> str:
    raw = endpoint_or_host.strip()
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").strip().lower()
        return f"{host}:{parsed.port}" if parsed.port is not None else host
    return raw.lower().rstrip("/")


def _endpoint_bucket_id(endpoint_host: str) -> str:
    return hashlib.sha256(_canonical_endpoint_host(endpoint_host).encode("utf-8")).hexdigest()[:16]


def _secret_variants(secrets: Sequence[str]) -> list[str]:
    variants: set[str] = set()
    for raw in secrets:
        if not isinstance(raw, str):
            continue
        for base in (raw, raw.strip()):
            if base:
                variants.update((base, urllib.parse.quote(base, safe=""), urllib.parse.quote_plus(base)))
    return sorted(variants, key=len, reverse=True)


@require(lambda text, max_len: isinstance(text, str) and isinstance(max_len, int) and max_len >= 0)
@ensure(lambda max_len, result: isinstance(result, str) and len(result) <= max_len)
def redact_mai_text(text: str, *, secrets: Sequence[str] = (), max_len: int = MAX_MESSAGE_LEN) -> str:
    """Redact credentials and protocol tokens BEFORE folding control characters and truncating."""
    s = text
    for variant in _secret_variants(secrets):
        s = re.sub(re.escape(variant), "[REDACTED]", s, flags=re.IGNORECASE if len(variant) >= 8 else 0)
    s = _BEARER_RE.sub(r"\1 [REDACTED]", s)
    s = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", s)
    s = _QUERY_SECRET_RE.sub(r"\1\2=[REDACTED]", s)
    s = _JSON_SECRET_RE.sub(r'\1"[REDACTED]"', s)
    s = _CTRL_DROP_RE.sub("", _CTRL_SPACE_RE.sub(" ", s)).strip()
    return s[:max_len]


def _assert_zero_secret_leak(payload: Any, secrets: Sequence[str]) -> None:
    if not secrets:
        return
    serialized = json.dumps(payload, ensure_ascii=False)
    low = serialized.lower()
    for variant in _secret_variants(secrets):
        if variant in serialized or (len(variant) >= 8 and variant.lower() in low):
            raise AssertionError("MAI diagnostics failed zero-secret-leak assertion")


def _parse_http_date_ts(raw: str) -> float | None:
    try:
        dt = email.utils.parsedate_to_datetime(raw.strip())
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = dt.timestamp()
    return ts if math.isfinite(ts) else None


def _parse_finite_float(raw: str) -> float | None:
    try:
        val = float(raw.strip())
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _clamp_retry_after(seconds: float) -> float:
    return max(0.0, min(MAX_RETRY_AFTER_S, float(seconds)))


def _extract_retry_after_s(raw_header_pairs: Sequence[tuple[str, str]], now_utc: float | None) -> float | None:
    low_map: dict[str, str] = {}
    for k, v in raw_header_pairs:
        lk = k.strip().lower()
        if lk and lk not in low_map:
            low_map[lk] = v.strip()
    for ms_key in ("x-ms-retry-after-ms", "retry-after-ms"):
        if ms_key in low_map and (val_ms := _parse_finite_float(low_map[ms_key])) is not None and val_ms >= 0.0:
            return _clamp_retry_after(val_ms / 1000.0)
    ra_raw = low_map.get("retry-after")
    if ra_raw is None:
        return None
    if (val_s := _parse_finite_float(ra_raw)) is not None:
        return _clamp_retry_after(val_s) if val_s >= 0.0 else None
    target_ts = _parse_http_date_ts(ra_raw)
    if target_ts is None:
        return None
    base_ts = _parse_http_date_ts(low_map["date"]) if "date" in low_map else None
    if base_ts is None:
        base_ts = float(now_utc) if (now_utc is not None and math.isfinite(now_utc)) else time.time()
    return _clamp_retry_after(target_ts - base_ts)


def _has_quota_exhausted_semantics(code: str | None, inner_code: str | None, message: str | None) -> bool:
    for c in (code, inner_code):
        if isinstance(c, str) and c.strip().lower() in _QUOTA_ERROR_CODES:
            return True
    if isinstance(message, str) and message:
        low = message.lower()
        return any(sub in low for sub in _QUOTA_MESSAGE_SUBSTRINGS)
    return False


@require(lambda http_status: http_status is None or (isinstance(http_status, int) and not isinstance(http_status, bool)))
@ensure(lambda result: result in ("QUOTA_EXHAUSTED", "TRANSIENT_THROTTLE", "AUTH_CONFIG_ERROR", "TRANSIENT_5XX", "HTTP_OTHER"))
def classify_mai_failure(
    http_status: int | None,
    retry_after_s: float | None,
    provider_error_code: str | None,
    provider_inner_code: str | None,
    provider_error_message: str | None,
) -> FailureKind:
    """Mutually exclusive 5-way classifier matching specs/MaiGateSpec.hs:classifyMaiFailure."""
    if http_status is None:
        return "HTTP_OTHER"
    has_quota_sem = _has_quota_exhausted_semantics(provider_error_code, provider_inner_code, provider_error_message)
    long_ra = retry_after_s is not None and math.isfinite(retry_after_s) and float(retry_after_s) > T_TRANSIENT_MAX_S
    if http_status in (429, 402, 403) and (http_status == 402 or has_quota_sem or long_ra):
        return "QUOTA_EXHAUSTED"
    if http_status == 429:
        return "TRANSIENT_THROTTLE"
    if http_status in (401, 403):
        return "AUTH_CONFIG_ERROR"
    if (500 <= http_status <= 599) or http_status == 408:
        return "TRANSIENT_5XX"
    return "HTTP_OTHER"


def _first_nonempty_str(*candidates: Any) -> str | None:
    return next((val for val in candidates if isinstance(val, str) and val.strip()), None)


def _extract_inner_code(doc: Mapping[str, Any], err: Mapping[str, Any]) -> str | None:
    cur = err.get("innererror") or err.get("innerError") or doc.get("innererror") or doc.get("innerError")
    for _ in range(8):
        if not isinstance(cur, Mapping):
            break
        code = cur.get("code")
        if isinstance(code, str) and code.strip():
            return code
        cur = cur.get("innererror") or cur.get("innerError")
    return None


@require(lambda http_status: http_status is None or (isinstance(http_status, int) and not isinstance(http_status, bool)))
@ensure(
    lambda result: isinstance(result, dict)
    and result["failure_kind"] in ("QUOTA_EXHAUSTED", "TRANSIENT_THROTTLE", "AUTH_CONFIG_ERROR", "TRANSIENT_5XX", "HTTP_OTHER")
    and isinstance(result["response_headers"], dict)
    and len(result["response_headers"]) <= MAX_CAPTURED_HEADERS
    and (result["provider_error_code"] is None or len(result["provider_error_code"]) <= MAX_CODE_LEN)
    and (result["provider_error_message"] is None or len(result["provider_error_message"]) <= MAX_MESSAGE_LEN)
    and (result["retry_after_s"] is None or (0.0 <= result["retry_after_s"] <= MAX_RETRY_AFTER_S))
)
def parse_mai_http_error(
    http_status: int | None,
    raw_headers: Mapping[str, str] | Sequence[tuple[str, str]] | None,
    raw_body: bytes | str | None,
    *,
    secrets: Sequence[str] = (),
    now_utc: float | None = None,
) -> MaiErrorDiagnostics:
    """Parse Azure MAI HTTP errors (top-level & nested JSON, APIM, non-JSON) with strict redaction."""
    if isinstance(raw_headers, Mapping):
        pairs = [(str(k), str(v)) for k, v in raw_headers.items()]
    elif raw_headers is not None:
        pairs = [(str(k), str(v)) for k, v in raw_headers]
    else:
        pairs = []
    retry_after_s = _extract_retry_after_s(pairs, now_utc)
    merged_headers: dict[str, tuple[str, list[str]]] = {}
    for k, v in pairs:
        name = k.strip()
        low = name.lower()
        if not low or any(sub in low for sub in _SENSITIVE_HEADER_SUBSTRINGS):
            continue
        if low in merged_headers:
            merged_headers[low][1].append(v)
        elif len(merged_headers) < MAX_CAPTURED_HEADERS:
            merged_headers[low] = (name, [v])
    safe_headers = {
        orig: redact_mai_text(", ".join(vals), secrets=secrets, max_len=MAX_HEADER_VAL_LEN)
        for orig, vals in merged_headers.values()
    }
    slack = max((len(s) * 3 for s in secrets if isinstance(s, str) and s), default=0)
    limit = MAX_ERROR_BODY_BYTES + slack
    if isinstance(raw_body, bytes):
        body_text = raw_body[:limit].decode("utf-8", "replace")
    elif isinstance(raw_body, str):
        body_text = raw_body[:limit]
    else:
        body_text = ""

    raw_code = raw_inner = raw_msg = None
    stripped_body = body_text.strip()
    if stripped_body:
        try:
            parsed_doc: Any = json.loads(stripped_body)
        except ValueError:
            parsed_doc = None
        if isinstance(parsed_doc, dict):
            err_raw = parsed_doc.get("error")
            err = err_raw if isinstance(err_raw, dict) else {}
            raw_inner = _extract_inner_code(parsed_doc, err)
            raw_code = _first_nonempty_str(err.get("code"), parsed_doc.get("code"), raw_inner)
            raw_msg = _first_nonempty_str(
                err.get("message"), err_raw if isinstance(err_raw, str) else None,
                parsed_doc.get("message"), parsed_doc.get("detail"), parsed_doc.get("title"),
            )
        else:
            raw_msg = stripped_body

    clean_code = redact_mai_text(raw_code, secrets=secrets, max_len=MAX_CODE_LEN) if raw_code else None
    clean_inner = redact_mai_text(raw_inner, secrets=secrets, max_len=MAX_CODE_LEN) if raw_inner else None
    clean_msg = redact_mai_text(raw_msg, secrets=secrets, max_len=MAX_MESSAGE_LEN) if raw_msg else None
    diag: MaiErrorDiagnostics = {
        "http_status": http_status,
        "retry_after_s": retry_after_s,
        "provider_error_code": clean_code or None,
        "provider_inner_code": clean_inner or None,
        "provider_error_message": clean_msg or None,
        "response_headers": safe_headers,
        "failure_kind": classify_mai_failure(http_status, retry_after_s, clean_code, clean_inner, clean_msg),
    }
    _assert_zero_secret_leak(diag, secrets)
    return diag


@require(
    lambda now_utc, prior_backoff_s: isinstance(now_utc, (int, float)) and not isinstance(now_utc, bool)
    and math.isfinite(now_utc) and isinstance(prior_backoff_s, (int, float))
    and not isinstance(prior_backoff_s, bool) and math.isfinite(prior_backoff_s) and float(prior_backoff_s) >= 0.0
)
@ensure(lambda now_utc, result: isinstance(result, float) and math.isfinite(result) and result >= float(now_utc) + MIN_COOLDOWN_S)
def compute_mai_quota_reset_utc(
    now_utc: float,
    retry_after_s: float | None,
    provider_error_message: str | None,
    *,
    prior_backoff_s: float = 0.0,
) -> float:
    """Compute UTC quota reset lower-bound envelope (correcting 23:59:59Z integer truncation)."""
    now = float(now_utc)
    ra = (
        min(MAX_RETRY_AFTER_S, float(retry_after_s))
        if (retry_after_s is not None and not isinstance(retry_after_s, bool) and math.isfinite(retry_after_s) and float(retry_after_s) > 0.0)
        else 0.0
    )
    has_midnight = "resets at 00:00 utc" in (provider_error_message or "").lower()
    if ra <= 0.0 and not has_midnight:
        prior = float(prior_backoff_s)
        fb = FALLBACK_BASE_S if prior <= 0.0 else min(FALLBACK_MAX_S, max(FALLBACK_BASE_S, prior * 2.0))
        return now + max(MIN_COOLDOWN_S, fb)
    if has_midnight:
        day_idx = math.floor(now / 86400.0)
        m0 = float(day_idx * 86400.0 + MIN_COOLDOWN_S)
        m1 = float((day_idx + 1) * 86400.0 + MIN_COOLDOWN_S)
        midnight_floor = m0 if (now < m0 and 0.0 < ra <= 60.0) else m1
    else:
        midnight_floor = 0.0
    return float(max(now + MIN_COOLDOWN_S, now + ra, midnight_floor))


def _default_gate_state(endpoint_host: str = "") -> dict[str, Any]:
    return {
        "schema_version": 1, "provider": "mai",
        "endpoint_host": _canonical_endpoint_host(endpoint_host) if endpoint_host else "",
        "state": "HEALTHY", "epoch": 0, "probe_seq": 0,
        "until_utc": 0.0, "retry_at_utc": 0.0, "backoff_s": 0.0,
        "last_http_status": None, "last_reason_code": None,
        "provider_error_code": None, "provider_error_message": None, "updated_at_utc": 0.0,
    }


def _safe_nonneg_float(val: Any) -> float:
    return float(val) if (isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and float(val) >= 0.0) else 0.0


def _safe_nonneg_int(val: Any) -> int:
    return int(val) if (isinstance(val, int) and not isinstance(val, bool) and val >= 0) else 0


def _normalize_gate_dict(doc: Any, *, endpoint_host: str = "") -> dict[str, Any]:
    base = _default_gate_state(endpoint_host)
    if not isinstance(doc, Mapping):
        return base
    raw_state = doc.get("state")
    state: GateStateName = raw_state if raw_state in ("HEALTHY", "TRANSIENT_THROTTLE", "QUOTA_EXHAUSTED") else "HEALTHY"
    host_str = _canonical_endpoint_host(str(doc.get("endpoint_host") or endpoint_host)) if (doc.get("endpoint_host") or endpoint_host) else ""
    http_raw = doc.get("last_http_status")
    last_http = int(http_raw) if (isinstance(http_raw, int) and not isinstance(http_raw, bool) and 100 <= http_raw <= 599) else None
    reason_raw, code_raw, msg_raw = doc.get("last_reason_code"), doc.get("provider_error_code"), doc.get("provider_error_message")
    return {
        "schema_version": 1, "provider": "mai", "endpoint_host": host_str, "state": state,
        "epoch": _safe_nonneg_int(doc.get("epoch")), "probe_seq": _safe_nonneg_int(doc.get("probe_seq")),
        "until_utc": _safe_nonneg_float(doc.get("until_utc")), "retry_at_utc": _safe_nonneg_float(doc.get("retry_at_utc")),
        "backoff_s": _safe_nonneg_float(doc.get("backoff_s")), "last_http_status": last_http,
        "last_reason_code": redact_mai_text(str(reason_raw), max_len=MAX_CODE_LEN) if isinstance(reason_raw, str) and reason_raw.strip() else None,
        "provider_error_code": redact_mai_text(str(code_raw), max_len=MAX_CODE_LEN) if isinstance(code_raw, str) and code_raw.strip() else None,
        "provider_error_message": redact_mai_text(str(msg_raw), max_len=MAX_MESSAGE_LEN) if isinstance(msg_raw, str) and msg_raw.strip() else None,
        "updated_at_utc": _safe_nonneg_float(doc.get("updated_at_utc")),
    }


@require(lambda raw_json: isinstance(raw_json, str))
@ensure(
    lambda result: isinstance(result, str)
    and json.loads(result)["schema_version"] == 1
    and json.loads(result)["provider"] == "mai"
    and json.loads(result)["state"] in ("HEALTHY", "TRANSIENT_THROTTLE", "QUOTA_EXHAUSTED")
)
def normalize_mai_gate_json(raw_json: str) -> str:
    """Idempotent normalization/serialization operator Pi(Pi(x)) == Pi(x) for mai-gate.json."""
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        parsed = None
    return json.dumps(_normalize_gate_dict(parsed), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _ensure_shared_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if path.resolve() != Path("/tmp").resolve():
        try:
            os.chmod(path, 0o777)
        except OSError:
            pass


def _open_lock_fd(path: Path) -> int:
    try:
        return os.open(str(path), os.O_RDWR)
    except FileNotFoundError:
        pass
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o666)
    except FileExistsError:
        return os.open(str(path), os.O_RDWR)
    try:
        os.chmod(path, 0o666)
    except OSError:
        pass
    return fd


class _StateFileLock:
    def __init__(self, bucket_dir: Path) -> None:
        self._bucket_dir = bucket_dir
        self._lock_path = bucket_dir / "mai-gate.lock"
        self._mutex = _mutex_for(_STATE_MUTEXES, str(self._lock_path.resolve()))
        self._fd: int | None = None

    def __enter__(self) -> _StateFileLock:
        _ensure_shared_dir(self._bucket_dir)
        self._mutex.acquire()
        try:
            self._fd = _open_lock_fd(self._lock_path)
            fcntl.flock(self._fd, fcntl.LOCK_EX)
        except Exception:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            self._mutex.release()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            if self._fd is not None:
                try:
                    fcntl.flock(self._fd, fcntl.LOCK_UN)
                finally:
                    os.close(self._fd)
                    self._fd = None
        finally:
            self._mutex.release()


class _ProbeLeaseHandle:
    def __init__(self, mutex: threading.Lock, fd: int) -> None:
        self._mutex, self._fd, self._released, self._guard = mutex, fd, False, threading.Lock()

    def _release(self) -> None:
        with self._guard:
            if self._released:
                return
            self._released = True
            try:
                if self._fd is not None:
                    try:
                        fcntl.flock(self._fd, fcntl.LOCK_UN)
                    finally:
                        os.close(self._fd)
                        self._fd = None
            finally:
                self._mutex.release()


def _try_acquire_probe_lock(bucket_dir: Path) -> _ProbeLeaseHandle | None:
    _ensure_shared_dir(bucket_dir)
    probe_path = bucket_dir / "mai-probe.lock"
    mutex = _mutex_for(_PROBE_MUTEXES, str(probe_path.resolve()))
    if not mutex.acquire(blocking=False):
        return None
    fd: int | None = None
    try:
        fd = _open_lock_fd(probe_path)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _ProbeLeaseHandle(mutex, fd)
    except OSError:
        if fd is not None:
            os.close(fd)
        mutex.release()
        return None


def _read_gate_file(state_path: Path, endpoint_host: str) -> dict[str, Any]:
    if not state_path.is_file():
        return _default_gate_state(endpoint_host)
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _default_gate_state(endpoint_host)
    return _normalize_gate_dict(raw, endpoint_host=endpoint_host)


def _write_gate_file(state_path: Path, doc: Mapping[str, Any], *, secrets: Sequence[str] = ()) -> dict[str, Any]:
    norm = _normalize_gate_dict(doc, endpoint_host=str(doc.get("endpoint_host") or ""))
    _assert_zero_secret_leak(norm, secrets)
    tmp = state_path.parent / f".mai-gate.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(norm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o644)
    except OSError:
        pass
    os.replace(tmp, state_path)
    return norm


@dataclass
class MaiGateTicket:
    decision: GateDecisionName
    wait_s: float
    epoch: int
    probe_seq: int
    snapshot: dict[str, Any]
    _gate_dir: Path
    _endpoint_host: str
    _probe_handle: _ProbeLeaseHandle | None = None

    def _release_probe(self) -> None:
        if self._probe_handle is not None:
            self._probe_handle._release()
            self._probe_handle = None


def _diag_get(diagnostics: Any, key: str) -> Any:
    if diagnostics is None:
        return None
    return diagnostics.get(key) if isinstance(diagnostics, Mapping) else getattr(diagnostics, key, None)


@require(lambda endpoint_host: isinstance(endpoint_host, str) and bool(endpoint_host.strip()))
@ensure(
    lambda result: isinstance(result, MaiGateTicket)
    and result.decision in ("ADMIT_NORMAL", "ADMIT_PROBE", "SHORT_CIRCUIT_QUOTA", "WAIT_TRANSIENT")
    and math.isfinite(result.wait_s) and result.wait_s >= 0.0
    and (result.decision != "SHORT_CIRCUIT_QUOTA" or result.wait_s == 0.0)
)
def mai_gate_acquire(gate_dir: Path, endpoint_host: str, *, now_utc: float | None = None) -> MaiGateTicket:
    """Acquire an admission decision on the host-wide shared MAI circuit breaker."""
    host = _canonical_endpoint_host(endpoint_host)
    now = float(now_utc) if (now_utc is not None and math.isfinite(now_utc)) else time.time()
    gdir = Path(gate_dir)
    _ensure_shared_dir(gdir)
    bucket_dir = gdir / _endpoint_bucket_id(host)
    state_path = bucket_dir / "mai-gate.json"
    with _StateFileLock(bucket_dir):
        snap = _read_gate_file(state_path, host)
        state = snap["state"]
        if state == "HEALTHY":
            return MaiGateTicket("ADMIT_NORMAL", 0.0, snap["epoch"], snap["probe_seq"], dict(snap), gdir, host)
        if state == "TRANSIENT_THROTTLE":
            if now < snap["retry_at_utc"]:
                return MaiGateTicket("WAIT_TRANSIENT", max(0.0, snap["retry_at_utc"] - now),
                                     snap["epoch"], snap["probe_seq"], dict(snap), gdir, host)
            return MaiGateTicket("ADMIT_NORMAL", 0.0, snap["epoch"], snap["probe_seq"], dict(snap), gdir, host)
        if now < snap["until_utc"]:
            return MaiGateTicket("SHORT_CIRCUIT_QUOTA", 0.0, snap["epoch"], snap["probe_seq"], dict(snap), gdir, host)
        handle = _try_acquire_probe_lock(bucket_dir)
        if handle is None:
            return MaiGateTicket("SHORT_CIRCUIT_QUOTA", 0.0, snap["epoch"], snap["probe_seq"], dict(snap), gdir, host)
        snap["probe_seq"] = int(snap["probe_seq"]) + 1
        snap["updated_at_utc"] = now
        try:
            saved = _write_gate_file(state_path, snap)
        except Exception:
            handle._release()
            raise
        return MaiGateTicket("ADMIT_PROBE", 0.0, saved["epoch"], saved["probe_seq"], dict(saved), gdir, host, handle)


@require(
    lambda ticket, outcome: isinstance(ticket, MaiGateTicket)
    and outcome in ("OK_CONSUMED", "AUDIO_NOT_CONSUMED", "QUOTA_EXHAUSTED", "TRANSIENT_THROTTLE", "TRANSIENT_5XX", "OTHER_ERROR")
)
@ensure(
    lambda result: isinstance(result, dict)
    and result["schema_version"] == 1 and result["provider"] == "mai"
    and result["state"] in ("HEALTHY", "TRANSIENT_THROTTLE", "QUOTA_EXHAUSTED")
)
def mai_gate_complete(
    ticket: MaiGateTicket, outcome: GateOutcomeName, *, diagnostics: Any = None, now_utc: float | None = None,
) -> dict[str, Any]:
    """Commit a completed MAI attempt to the host-wide shared circuit breaker and release probe lock."""
    now = float(now_utc) if (now_utc is not None and math.isfinite(now_utc)) else time.time()
    host = ticket._endpoint_host
    bucket_dir = ticket._gate_dir / _endpoint_bucket_id(host)
    state_path = bucket_dir / "mai-gate.json"
    try:
        with _StateFileLock(bucket_dir):
            snap = _read_gate_file(state_path, host)
            state = snap["state"]
            is_cur_probe = ticket.decision == "ADMIT_PROBE" and ticket.epoch == snap["epoch"] and ticket.probe_seq == snap["probe_seq"]
            ra_s, err_code = _diag_get(diagnostics, "retry_after_s"), _diag_get(diagnostics, "provider_error_code")
            err_msg, http_st = _diag_get(diagnostics, "provider_error_message"), _diag_get(diagnostics, "http_status")
            dirty = False
            if outcome == "OK_CONSUMED":
                if state == "QUOTA_EXHAUSTED" and is_cur_probe:
                    snap.update(state="HEALTHY", epoch=int(snap["epoch"]) + 1, probe_seq=0, until_utc=0.0, retry_at_utc=0.0,
                                backoff_s=0.0, last_http_status=200, last_reason_code=None,
                                provider_error_code=None, provider_error_message=None, updated_at_utc=now)
                    dirty = True
                elif state == "TRANSIENT_THROTTLE" and ticket.epoch == snap["epoch"]:
                    snap.update(state="HEALTHY", probe_seq=0, until_utc=0.0, retry_at_utc=0.0, backoff_s=0.0,
                                last_http_status=200, last_reason_code=None, provider_error_code=None,
                                provider_error_message=None, updated_at_utc=now)
                    dirty = True
            elif outcome == "AUDIO_NOT_CONSUMED":
                if state == "QUOTA_EXHAUSTED" and ticket.decision == "ADMIT_PROBE" and ticket.epoch == snap["epoch"]:
                    new_until = max(float(snap["until_utc"]), now + PROBE_RETRY_DELAY_S)
                    snap.update(until_utc=new_until, backoff_s=max(0.0, new_until - now),
                                last_reason_code="AUDIO_NOT_CONSUMED", updated_at_utc=now)
                    dirty = True
            elif outcome == "QUOTA_EXHAUSTED":
                prior_b = float(snap["backoff_s"]) if state == "QUOTA_EXHAUSTED" else 0.0
                next_reset = compute_mai_quota_reset_utc(now, ra_s, err_msg, prior_backoff_s=prior_b)
                if state != "QUOTA_EXHAUSTED":
                    snap["epoch"], snap["probe_seq"] = int(snap["epoch"]) + 1, 0
                new_until = max(float(snap["until_utc"]) if state == "QUOTA_EXHAUSTED" else 0.0, next_reset)
                snap.update(state="QUOTA_EXHAUSTED", until_utc=new_until, retry_at_utc=0.0, backoff_s=max(0.0, new_until - now),
                            last_http_status=http_st if isinstance(http_st, int) else (snap["last_http_status"] or 429),
                            last_reason_code="MAI_QUOTA_EXHAUSTED", provider_error_code=err_code or snap["provider_error_code"],
                            provider_error_message=err_msg or snap["provider_error_message"], updated_at_utc=now)
                dirty = True
            elif outcome == "TRANSIENT_THROTTLE":
                if state == "QUOTA_EXHAUSTED":
                    if ticket.decision == "ADMIT_PROBE" and ticket.epoch == snap["epoch"]:
                        ra_c = max(MIN_COOLDOWN_S, min(T_TRANSIENT_MAX_S, float(ra_s))) if (ra_s is not None and math.isfinite(ra_s) and float(ra_s) > 0.0) else MIN_COOLDOWN_S
                        new_until = max(float(snap["until_utc"]), now + ra_c)
                        snap.update(until_utc=new_until, backoff_s=max(0.0, new_until - now), updated_at_utc=now)
                        dirty = True
                else:
                    prev_b = float(snap["backoff_s"]) if (state == "TRANSIENT_THROTTLE" and snap["retry_at_utc"] <= now) else 0.0
                    delta = max(1.0, min(T_TRANSIENT_MAX_S, float(ra_s))) if (ra_s is not None and math.isfinite(ra_s) and float(ra_s) > 0.0) else (1.0 if prev_b <= 0.0 else min(30.0, prev_b * 2.0)) * random.uniform(0.8, 1.2)
                    snap.update(state="TRANSIENT_THROTTLE", retry_at_utc=max(float(snap["retry_at_utc"]), now + delta),
                                backoff_s=delta, last_http_status=http_st if isinstance(http_st, int) else 429,
                                last_reason_code="MAI_RATE_LIMITED", provider_error_code=err_code,
                                provider_error_message=err_msg, updated_at_utc=now)
                    dirty = True
            elif state == "QUOTA_EXHAUSTED" and ticket.decision == "ADMIT_PROBE" and ticket.epoch == snap["epoch"]:
                snap.update(until_utc=max(float(snap["until_utc"]), now + PROBE_RETRY_DELAY_S), updated_at_utc=now)
                dirty = True
            return _write_gate_file(state_path, snap) if dirty else snap
    finally:
        ticket._release_probe()


@require(lambda now_utc: isinstance(now_utc, (int, float)) and not isinstance(now_utc, bool) and math.isfinite(now_utc))
@ensure(lambda others, result: isinstance(result, bool) and (("mai" not in others) or (result is True)))
def should_short_circuit_window_mai(
    others: Mapping[str, Any],
    whole_mai_record: Mapping[str, Any] | None,
    gate_snapshot: Mapping[str, Any] | None,
    *,
    now_utc: float,
) -> bool:
    """Distinguish NOT_USED (solo/off) from whole-clip 429/quota UNAVAILABLE and active host cooldown."""
    if "mai" in others:
        return True
    if isinstance(whole_mai_record, Mapping) and whole_mai_record.get("status") == "UNAVAILABLE":
        if whole_mai_record.get("http_status") in (429, 402, 403) or whole_mai_record.get("reason_code") in _THROTTLE_OR_QUOTA_REASONS:
            return True
    if isinstance(gate_snapshot, Mapping) and gate_snapshot.get("state") == "QUOTA_EXHAUSTED":
        if _safe_nonneg_float(gate_snapshot.get("until_utc")) > float(now_utc):
            return True
    return False


@require(lambda record: isinstance(record, Mapping))
@ensure(
    lambda record, result: isinstance(result, bool)
    and (not bool(record.get("local_fault")) or result is False)
    and (record.get("status") not in ("AUDIO_NOT_CONSUMED", "MISSING") or result is False)
    and (record.get("reason_code") not in _NON_TERMINAL_2XX_REASONS or result is False)
)
def is_terminal_window_asr_record(record: Mapping[str, Any]) -> bool:
    """Terminality predicate preserving legacy OK/NO_SPEECH without http_status while rejecting 429/5xx."""
    if bool(record.get("local_fault")):
        return False
    status = record.get("status")
    if status in ("AUDIO_NOT_CONSUMED", "MISSING"):
        return False
    if record.get("reason_code") in _NON_TERMINAL_2XX_REASONS:
        return False
    if status in ("OK", "NO_SPEECH"):
        return True
    http_status = record.get("http_status")
    return type(http_status) is int and 200 <= http_status < 300
