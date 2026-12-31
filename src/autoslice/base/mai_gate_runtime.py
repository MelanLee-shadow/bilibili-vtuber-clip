"""Runtime orchestration helpers for the Azure MAI shared circuit breaker.

Kept separate from `mai_gate.py` so `mai_gate.py` stays a compact pure contracted module under
the 800-line size ratchet with 100% @require/@ensure coverage on every public function.
"""

from __future__ import annotations

import math
import os
import tempfile
import time
import urllib.error
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from src.autoslice.base import mai_gate as mg

DIAGNOSTIC_KEYS: tuple[str, ...] = (
    "http_status",
    "retry_after_s",
    "provider_error_code",
    "provider_inner_code",
    "provider_error_message",
    "response_headers",
    "failure_kind",
    "cooldown_until_utc",
)


def resolve_mai_gate_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    explicit = env.get(mg.MAI_GATE_ENV, "").strip()
    if explicit:
        return Path(explicit)
    for key in ("MANUAL_LANE_HOST_SHARED_ROOT", "MANUAL_LANE_WORK_ROOT"):
        root = env.get(key, "").strip()
        if root and Path(root).is_dir():
            return Path(root) / ".mai-gate"
    base = env.get("AUTOSLICE_BASE", "").strip()
    if base and Path(base).is_dir():
        return Path(base) / "state" / "mai-gate"
    pfc_dir = env.get("PROVIDER_FAILURE_WINDOW_DIR", "").strip()
    if pfc_dir:
        return Path(pfc_dir) / "mai-gate"
    return Path("/tmp" if os.name == "posix" else tempfile.gettempdir()) / "autoslice-mai-gate"


def peek_mai_gate_snapshot(
    *,
    gate_dir: Path | None = None,
    endpoint_host: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Read-only peek at the current host MAI gate snapshot (never acquires locks or writes)."""
    gdir = Path(gate_dir) if gate_dir is not None else resolve_mai_gate_dir(environ)
    if not gdir.is_dir():
        return None
    if endpoint_host:
        path = gdir / mg._endpoint_bucket_id(endpoint_host) / "mai-gate.json"
        if path.is_file():
            return mg._read_gate_file(path, endpoint_host)
    best: dict[str, Any] | None = None
    for path in sorted(gdir.glob("*/mai-gate.json")):
        snap = mg._read_gate_file(path, "")
        if snap["state"] == "QUOTA_EXHAUSTED":
            if best is None or snap["until_utc"] > best["until_utc"]:
                best = snap
        elif best is None:
            best = snap
    return best


def is_quota_cooldown_active(
    *,
    gate_dir: Path | None = None,
    endpoint_host: str | None = None,
    now_utc: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    now = float(now_utc) if (now_utc is not None and math.isfinite(now_utc)) else time.time()
    snap = peek_mai_gate_snapshot(gate_dir=gate_dir, endpoint_host=endpoint_host, environ=environ)
    return bool(snap and snap.get("state") == "QUOTA_EXHAUSTED" and float(snap.get("until_utc") or 0.0) > now)


def mirror_quota_snapshot_from_record(
    record: Mapping[str, Any],
    *,
    gate_dir: Path | None = None,
    endpoint_host: str = "mai-remote",
    environ: Mapping[str, str] | None = None,
) -> None:
    """Mirror a remote QUOTA_EXHAUSTED record's cooldown onto the controller's local gate view."""
    if not isinstance(record, Mapping):
        return
    reason = record.get("reason_code")
    until = record.get("cooldown_until_utc")
    if reason not in ("MAI_QUOTA_EXHAUSTED", "MAI_QUOTA_COOLDOWN_SKIPPED"):
        return
    if not isinstance(until, (int, float)) or isinstance(until, bool) or not math.isfinite(until):
        return
    now = time.time()
    if float(until) <= now:
        return
    gdir = Path(gate_dir) if gate_dir is not None else resolve_mai_gate_dir(environ)
    host = mg._canonical_endpoint_host(endpoint_host)
    bucket_dir = gdir / mg._endpoint_bucket_id(host)
    state_path = bucket_dir / "mai-gate.json"
    try:
        mg._ensure_shared_dir(gdir)
        with mg._StateFileLock(bucket_dir):
            snap = mg._read_gate_file(state_path, host)
            if snap["state"] == "QUOTA_EXHAUSTED" and snap["until_utc"] >= float(until):
                return
            snap.update(
                state="QUOTA_EXHAUSTED",
                epoch=max(1, int(snap["epoch"]) + (0 if snap["state"] == "QUOTA_EXHAUSTED" else 1)),
                until_utc=float(until),
                retry_at_utc=0.0,
                backoff_s=max(0.0, float(until) - now),
                last_http_status=record.get("http_status") or 429,
                last_reason_code="MAI_QUOTA_EXHAUSTED",
                provider_error_code=record.get("provider_error_code"),
                provider_error_message=record.get("provider_error_message"),
                updated_at_utc=now,
            )
            mg._write_gate_file(state_path, snap)
    except OSError:
        pass


def http_error_diagnostics(exc: urllib.error.HTTPError, api_key: str) -> tuple[int | None, dict[str, Any]]:
    """Bounded read and sanitized parse of urllib HTTPError without leaking secrets."""
    status = exc.code if type(exc.code) is int else None
    raw_headers = list(exc.headers.items()) if exc.headers else ()
    raw_body = b""
    if status is None or not (300 <= status < 400):
        try:
            read_fn = getattr(exc, "read", None)
            if callable(read_fn):
                chunk = read_fn(mg.MAX_ERROR_BODY_BYTES + 4096)
                if isinstance(chunk, bytes):
                    raw_body = chunk
        except Exception:  # noqa: BLE001
            raw_body = b""
    diag = mg.parse_mai_http_error(status, raw_headers, raw_body, secrets=(api_key,))
    return status, dict(diag)


def non2xx_response_metadata(status: int, response: Any, api_key: str) -> dict[str, Any]:
    """Build diagnostics metadata for non-2xx responses WITHOUT calling response.read()."""
    headers = getattr(response, "headers", None)
    raw_headers = list(headers.items()) if headers is not None and hasattr(headers, "items") else ()
    if not raw_headers:
        return {"http_status": status}
    return dict(mg.parse_mai_http_error(status, raw_headers, b"", secrets=(api_key,)))


def attach_diagnostics(target: dict[str, Any], meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """Copy non-None sanitized MAI diagnostic fields from exception metadata onto a witness record."""
    if not isinstance(meta, Mapping):
        return target
    for k in DIAGNOSTIC_KEYS:
        if k in meta and meta[k] is not None:
            target[k] = meta[k]
    return target


def run_mai_gated(
    invoke: Callable[[], dict[str, Any]],
    *,
    duration_s: float,
    endpoint_host: str,
    error_cls: type[Exception],
    audio_check: Callable[[Any, float], Mapping[str, Any]],
    not_consumed_verdict: str,
    local_handoff_reasons: set[str] | frozenset[str],
    gate_dir: Path | None = None,
    clock: Callable[[], float] | None = None,
    sleeper: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Run one MAI call under the host-wide circuit breaker with single-point bounded transient backoff."""
    gdir = Path(gate_dir) if gate_dir is not None else resolve_mai_gate_dir()
    now_fn = clock or time.time
    sleep_fn = sleeper or time.sleep
    attempts_sent = 0
    total_slept = 0.0

    for _iter in range(mg.TRANSIENT_MAX_WAIT_ITERS + mg.TRANSIENT_MAX_ATTEMPTS + 2):
        now = float(now_fn())
        ticket = mg.mai_gate_acquire(gdir, endpoint_host, now_utc=now)
        if ticket.decision == "SHORT_CIRCUIT_QUOTA":
            snap = ticket.snapshot
            until = float(snap.get("until_utc") or 0.0)
            raise error_cls(
                "MAI_QUOTA_COOLDOWN_SKIPPED",
                "MAI daily/account quota cooldown active",
                metadata={
                    "http_status": snap.get("last_http_status") or 429,
                    "retry_after_s": max(0.0, until - now) if until > now else 0.0,
                    "provider_error_code": snap.get("provider_error_code"),
                    "provider_inner_code": None,
                    "provider_error_message": snap.get("provider_error_message"),
                    "response_headers": {},
                    "failure_kind": "QUOTA_EXHAUSTED",
                    "cooldown_until_utc": until,
                },
            )
        if ticket.decision == "WAIT_TRANSIENT":
            wait_s = float(ticket.wait_s)
            if wait_s + total_slept > mg.T_TRANSIENT_MAX_S:
                raise error_cls(
                    "MAI_RATE_LIMITED",
                    "MAI transient rate-limit wait exceeded bound",
                    metadata={
                        "http_status": 429,
                        "retry_after_s": wait_s,
                        "provider_error_code": ticket.snapshot.get("provider_error_code"),
                        "provider_error_message": ticket.snapshot.get("provider_error_message"),
                        "response_headers": {},
                        "failure_kind": "TRANSIENT_THROTTLE",
                    },
                )
            if wait_s > 0.0:
                sleep_fn(wait_s)
                total_slept += wait_s
            continue

        attempts_sent += 1
        completed = False
        try:
            meta = invoke()
            check = audio_check(meta.get("raw_response"), duration_s)
            if check["verdict"] == not_consumed_verdict:
                mg.mai_gate_complete(ticket, "AUDIO_NOT_CONSUMED", now_utc=float(now_fn()))
                completed = True
                return {**meta, "_mai_audio_check": check}
            mg.mai_gate_complete(ticket, "OK_CONSUMED", now_utc=float(now_fn()))
            completed = True
            return meta
        except error_cls as exc:
            meta_exc = dict(getattr(exc, "metadata", None) or {})
            reason_code = getattr(exc, "reason_code", None)
            if reason_code in local_handoff_reasons or reason_code in (
                "MAI_API_KEY_MISSING", "MAI_ENDPOINT_INVALID",
            ):
                ticket._release_probe()
                completed = True
                raise
            fkind = meta_exc.get("failure_kind")
            if fkind == "QUOTA_EXHAUSTED":
                st_out = mg.mai_gate_complete(ticket, "QUOTA_EXHAUSTED", diagnostics=meta_exc, now_utc=float(now_fn()))
                completed = True
                meta_exc["cooldown_until_utc"] = float(st_out["until_utc"])
                raise error_cls(
                    "MAI_QUOTA_EXHAUSTED",
                    str(meta_exc.get("provider_error_message") or str(exc)),
                    metadata=meta_exc,
                ) from None
            if fkind == "TRANSIENT_THROTTLE":
                st_out = mg.mai_gate_complete(ticket, "TRANSIENT_THROTTLE", diagnostics=meta_exc, now_utc=float(now_fn()))
                completed = True
                if st_out["state"] == "QUOTA_EXHAUSTED":
                    meta_exc["cooldown_until_utc"] = float(st_out["until_utc"])
                    raise error_cls(
                        "MAI_QUOTA_COOLDOWN_SKIPPED",
                        str(st_out.get("provider_error_message") or "MAI quota cooldown active"),
                        metadata=meta_exc,
                    ) from None
                if ticket.decision == "ADMIT_PROBE" or attempts_sent >= mg.TRANSIENT_MAX_ATTEMPTS:
                    raise error_cls(
                        "MAI_RATE_LIMITED",
                        str(meta_exc.get("provider_error_message") or str(exc)),
                        metadata=meta_exc,
                    ) from None
                wait_s = max(0.0, float(st_out.get("retry_at_utc") or 0.0) - float(now_fn()))
                if wait_s + total_slept > mg.T_TRANSIENT_MAX_S:
                    raise error_cls(
                        "MAI_RATE_LIMITED",
                        str(meta_exc.get("provider_error_message") or str(exc)),
                        metadata=meta_exc,
                    ) from None
                if wait_s > 0.0:
                    sleep_fn(wait_s)
                    total_slept += wait_s
                continue
            outcome_name: mg.GateOutcomeName = "TRANSIENT_5XX" if fkind == "TRANSIENT_5XX" else "OTHER_ERROR"
            mg.mai_gate_complete(ticket, outcome_name, diagnostics=meta_exc, now_utc=float(now_fn()))
            completed = True
            raise
        finally:
            if not completed:
                ticket._release_probe()

    raise error_cls("MAI_RATE_LIMITED", "MAI transient retry budget exhausted")
