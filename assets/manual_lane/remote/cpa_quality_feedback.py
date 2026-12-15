"""Sanitized CPA route quality feedback emitter for vtuber-slice.

Completely separate from per-clip receipts/ledgers so existing per-clip privacy invariants
(test_cpa_receipt_account.py) remain untouched:
- Never modifies out.json, ledger.jsonl, or *.receipt.json.
- Never records raw X-CPA-TRACE-ID, raw 16-hex auth_index, API keys, transcripts, or prompts.
- Correlates events by 24-hex cpa-route-v1 route_tag and 8-hex trace_id suffix.
  Accepts work_ref for compatibility only. Clip identifiers stay out of feedback.
- Silent during pytest unless CPA_QUALITY_SPOOL / CPA_QUALITY_FEEDBACK_URL / CPA_QUALITY_ENABLED is set.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ENV_FILE = Path("~/.config/cpa-quality-feedback/feedback.env").expanduser()
FALLBACK_ENV_FILE = Path("/etc/autoslice/cpa-quality-feedback.env")
DEFAULT_SPOOL_FILE = Path("~/.local/state/cpa-quality-feedback/vtuber-slice.jsonl").expanduser()
POST_TIMEOUT_S = 2.0
ATEXIT_DRAIN_BUDGET_S = 2.0
BATCH_SIZE = 200
ERROR_CATEGORIES = {
    "provider_error", "truncated", "empty_response", "audio_not_delivered", "inflated_input",
    "incomplete", "NO_TERMINAL_EVENT", "TERMINAL", "STATUS", "INCOMPLETE_DETAILS",
    "ITEM_STATUS", "TEXT_MISMATCH", "EMPTY_ANSWER",
}

_LOCK = threading.Lock()
_INFLIGHT: list[threading.Thread] = []


def _drain_inflight() -> None:
    deadline = time.monotonic() + ATEXIT_DRAIN_BUDGET_S
    with _LOCK:
        pending = [t for t in _INFLIGHT if t.is_alive()]
        _INFLIGHT.clear()
    for t in pending:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        t.join(timeout=rem)


atexit.register(_drain_inflight)


def parse_cpa_trace(headers) -> tuple[str | None, str | None]:
    """Extract (8-hex request suffix, 24-hex cpa-route-v1 route_tag) without exposing raw account segment."""
    getter = getattr(headers, "get", None)
    value = getter("X-CPA-TRACE-ID") if callable(getter) else (headers.get("X-CPA-TRACE-ID") if isinstance(headers, dict) else "")
    trace = value.strip().lower() if isinstance(value, str) else ""
    account = request = ""
    parts = re.split(r"[-:._]", trace, maxsplit=2)
    if len(parts) == 3 and re.fullmatch(r"[a-z0-9]+", parts[0]):
        _, account, request = parts
    else:
        compact = re.fullmatch(r"(?:[a-z0-9]+[-:._]|[0-9a-f]{8})([0-9a-f]{16})[-:._]?([0-9a-f]{8})", trace)
        if compact:
            account, request = compact.groups()
    tag = suffix = None
    if re.fullmatch(r"[0-9a-f]{16}", account):
        tag = hashlib.sha256(("cpa-route-v1:" + account).encode("ascii")).hexdigest()[:24]
    if re.fullmatch(r"[0-9a-f]{8,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", request):
        suffix = request[-8:]
    return suffix, tag


def _read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            out[key.strip()] = val.strip().strip('"').strip("'")
    except OSError:
        return {}
    return out


def _load_settings() -> dict:
    in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
    explicit = any(os.environ.get(k) for k in ("CPA_QUALITY_SPOOL", "CPA_QUALITY_FEEDBACK_URL", "CPA_QUALITY_ENABLED"))
    if in_pytest and not explicit:
        return {"enabled": False, "spool": None, "url": "", "token": ""}
    if os.environ.get("CPA_QUALITY_ENABLED", "").strip().lower() in {"0", "false", "no", "off"}:
        return {"enabled": False, "spool": None, "url": "", "token": ""}
    file_cfg = {}
    if not in_pytest:
        file_cfg = _read_env_file(DEFAULT_ENV_FILE) or _read_env_file(FALLBACK_ENV_FILE)
    spool_raw = os.environ.get("CPA_QUALITY_SPOOL") or file_cfg.get("CPA_QUALITY_SPOOL")
    url = (os.environ.get("CPA_QUALITY_FEEDBACK_URL") or file_cfg.get("CPA_QUALITY_FEEDBACK_URL") or "").strip()
    token = (os.environ.get("CPA_QUALITY_FEEDBACK_TOKEN") or file_cfg.get("CPA_QUALITY_FEEDBACK_TOKEN") or "").strip()
    if not spool_raw and not url and not explicit and not file_cfg:
        # Only activate when configured on the host (feedback.env or explicit env).
        return {"enabled": False, "spool": None, "url": "", "token": ""}
    spool = Path(spool_raw).expanduser() if spool_raw else DEFAULT_SPOOL_FILE
    return {"enabled": True, "spool": spool, "url": url, "token": token}


def estimate_text_tokens(text: str | None = None, *, chars: int | None = None) -> int | None:
    if text:
        try:
            import tiktoken
            enc = tiktoken.get_encoding("o200k_base")
            return len(enc.encode_ordinary(text))
        except Exception:
            chars = len(text)
    if chars is not None and chars > 0:
        return max(1, round(chars * 0.72))
    return None


def _utc_iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts, timezone.utc) if ts else datetime.now(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _safe_event(raw: dict) -> dict:
    """Project both fresh events and untrusted legacy spool rows onto the same wire fields."""
    if not isinstance(raw, dict) or raw.get("schema") != "cpa_quality_event.v1" or raw.get("project") != "vtuber-slice":
        raise ValueError("Invalid quality event")
    timestamp = raw.get("recorded_at_utc")
    if not isinstance(timestamp, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", timestamp, re.ASCII
    ):
        raise ValueError("Invalid recorded_at_utc")
    event = {k: raw[k] for k in ("schema", "project", "recorded_at_utc")}
    for key, width in (("trace_id", 8), ("route_tag", 24)):
        value = raw.get(key, "")
        if not isinstance(value, str) or (value and (len(value) != width or not re.fullmatch(r"[0-9a-fA-F]+", value))):
            raise ValueError(f"{key} must be empty or {width} hex digits")
        event[key] = value.lower()
    for key in ("task_type", "stage", "model", "effort", "status", "human_error_kind", "audio_check_mode"):
        value = raw.get(key)
        if value is not None:
            if (not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{0,128}", value)
                    or re.search(r"[0-9a-f]{16}|^sk-", value, re.I)):
                raise ValueError(f"Invalid {key} label")
            event[key] = value
    # Completion reasons can contain arbitrary provider text after the category.
    code = raw.get("error_code")
    if isinstance(code, str):
        category = re.split(r"[ :]", code, maxsplit=1)[0]
        if category in ERROR_CATEGORIES or re.fullmatch(r"http_[0-9]{3}", category):
            event["error_code"] = category
    for key in ("http_status", "latency_ms", "audio_duration_s", "sent_chars", "expected_text_tokens",
                "input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens", "attempt_index"):
        if type(raw.get(key)) in (int, float):
            event[key] = raw[key]
    for key in ("audio_ok", "inflated_input"):
        if isinstance(raw.get(key), bool):
            event[key] = raw[key]
    return event


def _emit(event: dict) -> dict:
    event = _safe_event(event)
    cfg = _load_settings()
    if not cfg["enabled"] or cfg["spool"] is None:
        return event
    spool = cfg["spool"]
    assert isinstance(spool, Path)
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        with _LOCK:
            spool.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with spool.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError:
        return event
    url = str(cfg["url"] or "")
    token = str(cfg["token"] or "")
    if url and token:
        def _send() -> None:
            try:
                body = json.dumps({"events": [event]}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                req = urllib.request.Request(
                    url, data=body, method="POST",
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                )
                with urllib.request.urlopen(req, timeout=POST_TIMEOUT_S):
                    pass
            except Exception:
                pass
        worker = threading.Thread(target=_send, daemon=True)
        with _LOCK:
            _INFLIGHT[:] = [t for t in _INFLIGHT if t.is_alive()]
            _INFLIGHT.append(worker)
        worker.start()
    return event


def emit_listen_event(
    *,
    headers,
    model: str,
    effort: str,
    purpose: str,
    http_status: int | None,
    status: str,
    error_code: str | None,
    latency_ms: int | None,
    audio_duration_s: float | None,
    prompt_text: str,
    instructions_text: str,
    usage: dict | None,
    audio_ok: bool | None,
    audio_check_mode: str | None,
    inflated_input: bool,
    attempt_index: int,
    work_ref: str | None = None,
) -> None:
    try:
        trace_id, route_tag = parse_cpa_trace(headers)
        u = usage if isinstance(usage, dict) else {}
        in_details = u.get("input_tokens_details") if isinstance(u.get("input_tokens_details"), dict) else {}
        out_details = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
        exp_text = estimate_text_tokens(instructions_text + "\n" + prompt_text)
        ev = {
            "schema": "cpa_quality_event.v1",
            "recorded_at_utc": _utc_iso(time.time()),
            "project": "vtuber-slice",
            "task_type": "audio_listen",
            "stage": str(purpose or "listen")[:48],
            "model": str(model or ""),
            "effort": str(effort or ""),
            "trace_id": trace_id or "",
            "route_tag": route_tag or "",
            "http_status": http_status,
            "status": status,
            "error_code": error_code,
            "latency_ms": latency_ms,
            "audio_duration_s": round(float(audio_duration_s), 2) if audio_duration_s is not None else None,
            "sent_chars": len(prompt_text) + len(instructions_text),
            "expected_text_tokens": exp_text,
            "input_tokens": u.get("input_tokens"),
            "output_tokens": u.get("output_tokens"),
            "reasoning_tokens": out_details.get("reasoning_tokens"),
            "cached_tokens": in_details.get("cached_tokens"),
            "audio_ok": audio_ok,
            "audio_check_mode": audio_check_mode,
            "inflated_input": inflated_input,
            "attempt_index": attempt_index,
        }
        _emit(ev)
    except Exception:
        pass


def emit_text_event(
    *,
    headers,
    model: str,
    effort: str,
    http_status: int | None,
    complete: bool,
    error_code: str | None,
    latency_ms: int | None,
    sent_chars: int,
    has_images: bool,
    usage: dict | None,
    attempt_index: int,
    stage: str = "cpa_text",
    work_ref: str | None = None,
) -> None:
    try:
        trace_id, route_tag = parse_cpa_trace(headers)
        u = usage if isinstance(usage, dict) else {}
        in_details = u.get("input_tokens_details") if isinstance(u.get("input_tokens_details"), dict) else {}
        out_details = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
        task_type = "vision" if has_images else ("long_text" if sent_chars >= 12000 else "text")
        ev = {
            "schema": "cpa_quality_event.v1",
            "recorded_at_utc": _utc_iso(time.time()),
            "project": "vtuber-slice",
            "task_type": task_type,
            "stage": str(stage or "cpa_text")[:48],
            "model": str(model or ""),
            "effort": str(effort or ""),
            "trace_id": trace_id or "",
            "route_tag": route_tag or "",
            "http_status": http_status,
            "status": "completed" if complete else "failed",
            "error_code": None if complete else (error_code or "incomplete"),
            "latency_ms": latency_ms,
            "sent_chars": sent_chars,
            "expected_text_tokens": estimate_text_tokens(chars=sent_chars),
            "input_tokens": u.get("input_tokens"),
            "output_tokens": u.get("output_tokens"),
            "reasoning_tokens": out_details.get("reasoning_tokens"),
            "cached_tokens": in_details.get("cached_tokens"),
            "attempt_index": attempt_index,
        }
        _emit(ev)
    except Exception:
        pass


def _post_batch(events: list[dict], *, url: str, token: str, timeout: float = 15.0) -> dict:
    body = json.dumps({"events": events}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def flush_spool(*, spool_path: Path | None = None, url: str | None = None, token: str | None = None) -> dict[str, int]:
    cfg = _load_settings()
    spool = spool_path or (cfg["spool"] if isinstance(cfg.get("spool"), Path) else DEFAULT_SPOOL_FILE)
    target_url = str(url or cfg.get("url") or "").strip()
    target_token = str(token or cfg.get("token") or "").strip()
    if not target_url or not target_token:
        raise RuntimeError("CPA_QUALITY_FEEDBACK_URL and CPA_QUALITY_FEEDBACK_TOKEN must be configured")
    if not spool.is_file():
        return {"sent": 0, "inserted": 0, "rejected": 0}
    cursor_path = spool.with_suffix(spool.suffix + ".offset")
    offset = 0
    if cursor_path.is_file():
        try:
            offset = int(cursor_path.read_text(encoding="utf-8").strip())
        except ValueError:
            offset = 0
    if offset > spool.stat().st_size:
        offset = 0
    sent = inserted = rejected = 0
    with spool.open("rb") as fh:
        fh.seek(offset)
        batch: list[dict] = []
        batch_end = offset
        while True:
            raw = fh.readline()
            if not raw or not raw.endswith(b"\n"):
                break
            batch_end = fh.tell()
            try:
                batch.append(_safe_event(json.loads(raw.decode("utf-8"))))
            except ValueError:
                rejected += 1
                continue
            if len(batch) >= BATCH_SIZE:
                res = _post_batch(batch, url=target_url, token=target_token)
                sent += len(batch)
                inserted += int(res.get("inserted", 0))
                rejected += int(res.get("rejected", 0))
                cursor_path.write_text(str(batch_end), encoding="utf-8")
                offset = batch_end
                batch.clear()
        if batch:
            res = _post_batch(batch, url=target_url, token=target_token)
            sent += len(batch)
            inserted += int(res.get("inserted", 0))
            rejected += int(res.get("rejected", 0))
        if batch_end > offset:  # Also advance past trailing local rejections.
            cursor_path.write_text(str(batch_end), encoding="utf-8")
    return {"sent": sent, "inserted": inserted, "rejected": rejected}


def mark_human_error(*, kind: str, trace_id: str = "", route_tag: str = "", model: str = "",
                     effort: str = "", task_type: str = "audio_listen", work_ref: str = "") -> dict:
    ev = {
        "schema": "cpa_quality_event.v1",
        "recorded_at_utc": _utc_iso(time.time()),
        "project": "vtuber-slice",
        "task_type": task_type,
        "stage": "human_review",
        "model": model,
        "effort": effort,
        "trace_id": trace_id,
        "route_tag": route_tag,
        "status": "manual_error",
        "human_error_kind": kind,
    }
    event = _emit(ev)
    _drain_inflight()
    return event


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="vtuber-slice CPA quality feedback helper")
    sub = ap.add_subparsers(dest="command", required=True)
    fl = sub.add_parser("flush")
    fl.add_argument("--spool", type=Path, default=None)
    fl.add_argument("--url", default=None)
    fl.add_argument("--token", default=None)
    mk = sub.add_parser("mark-error")
    mk.add_argument("--kind", required=True)
    mk.add_argument("--trace-id", default="")
    mk.add_argument("--route-tag", default="")
    mk.add_argument("--model", default="")
    mk.add_argument("--effort", default="")
    mk.add_argument("--task-type", default="audio_listen")
    mk.add_argument("--work-ref", default="", help="Ignored for compatibility. Do not supply clip identifiers.")
    args = ap.parse_args(argv)
    if args.command == "flush":
        print(json.dumps(flush_spool(spool_path=args.spool, url=args.url, token=args.token), ensure_ascii=False))
        return 0
    try:
        event = mark_human_error(
            kind=args.kind, trace_id=args.trace_id, route_tag=args.route_tag,
            model=args.model, effort=args.effort, task_type=args.task_type, work_ref=args.work_ref,
        )
    except ValueError as exc:
        mk.error(str(exc))
    print(json.dumps(event, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
