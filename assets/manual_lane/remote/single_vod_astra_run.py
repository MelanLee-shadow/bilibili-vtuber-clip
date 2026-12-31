#!/usr/bin/env python3
"""Media-host S3-Wide audio slicer and CPA /v1/responses runner for Single-VOD (N=1).

Pure Python stdlib only (no third-party or multi-VOD imports). Executed on the media host
inside ``adapters.root_script(..., env=["cpa"])`` so ``cut/cut.mp4`` is read locally on the
media host and ``CPA_BASE_URL`` / ``CPA_API_KEY`` stay inside the root subshell.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, NamedTuple

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MIN_WAV_BYTES = 1600  # >=50 ms of 16 kHz mono 16-bit PCM (rejects 44-78 B header-only EOF output)
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) autoslice-single-vod-astra"
_FFMPEG_FALLBACKS = ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse 3xx redirects so Authorization headers never cross hosts or turn POST into GET."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _default_open(req: urllib.request.Request, *, timeout: float) -> Any:
    return urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout)


def _ffmpeg_bin() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in _FFMPEG_FALLBACKS:
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _load_sibling_modules() -> tuple[Any, Any]:
    """Import provider_failure_class and responses_audio from beside this script or the repo."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        return importlib.import_module("provider_failure_class"), importlib.import_module("responses_audio")
    except ImportError:
        repo = os.environ.get("MANUAL_LANE_REMOTE_REPO") or str(Path(__file__).resolve().parents[3])
        if repo not in sys.path:
            sys.path.insert(0, repo)
        return (
            importlib.import_module("src.autoslice.provider_failure_class"),
            importlib.import_module("src.autoslice.manual_lane.responses_audio"),
        )


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _scrub(text: str, secret: str, *, pfc: Any = None, environment: dict[str, str] | None = None) -> str:
    if not text:
        return ""
    if pfc is not None and hasattr(pfc, "redact_secrets"):
        return str(pfc.redact_secrets(text, secret, environ=environment))
    return text.replace(secret, "[REDACTED]") if secret else text


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _cpa_config(environment: dict[str, str] | None = None, pfc: Any = None) -> tuple[str, str, dict[str, str]]:
    env = os.environ if environment is None else environment
    raw_url = (env.get("CPA_RESPONSES_URL") or "").strip()
    if raw_url:
        base_url = raw_url
        api_key = (env.get("CPA_API_KEY") or "").strip()
    elif pfc is not None:
        base_url, api_key, _src = pfc.resolve_api_credentials(env)
    else:
        base_url = (env.get("CPA_BASE_URL") or "").strip().rstrip("/")
        api_key = (env.get("CPA_API_KEY") or "").strip()
    if not base_url:
        raise ValueError("S3_WIDE_CPA_CONFIG_MISSING: CPA_BASE_URL / CPA_RESPONSES_URL / GEMINI_API_KEY / OPENAI_API_KEY are unset")
    parsed = urllib.parse.urlsplit(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("S3_WIDE_CPA_CONFIG_INVALID: endpoint URL is malformed")
    if not api_key:
        raise ValueError("S3_WIDE_CPA_CONFIG_MISSING: API key is unset")
    tiers_raw = env.get("AUTOSLICE_CPA_GPT_AUTH_TIERS") or env.get("AUTOSLICE_CPA_GEMINI_AUTH_TIERS") or "{}"
    try:
        parsed_tiers = json.loads(tiers_raw)
        tiers = {str(k): str(v) for k, v in parsed_tiers.items()} if isinstance(parsed_tiers, dict) else {}
    except ValueError:
        tiers = {}
    return base_url, api_key, tiers


def _slice_wav_b64(
    media_path: Path,
    start_ms: int,
    end_ms: int,
    pad_ms: int,
    cache: dict[tuple[int, int, int], tuple[str, str]],
) -> tuple[str, str]:
    key = (int(start_ms), int(end_ms), int(pad_ms))
    if key in cache:
        return cache[key]
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        out = ("", "S3_WIDE_SLICE_FAILED: ffmpeg executable not found")
        cache[key] = out
        return out
    s_s = max(0.0, (key[0] - key[2]) / 1000.0)
    dur_s = max(0.25, (key[1] - key[0] + 2 * key[2]) / 1000.0)
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-ss", f"{s_s:.3f}", "-t", f"{dur_s:.3f}", "-i", str(media_path),
        "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", "pipe:1",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, check=False)
    except OSError as exc:
        out = ("", f"S3_WIDE_SLICE_FAILED: {type(exc).__name__}: {str(exc)[:120]}")
    else:
        if res.returncode != 0 or len(res.stdout) < MIN_WAV_BYTES:
            detail = res.stderr.decode("utf-8", "replace").strip()[:160]
            if not detail and res.returncode == 0:
                detail = f"empty or truncated audio slice ({len(res.stdout)} bytes)"
            out = ("", f"S3_WIDE_SLICE_FAILED: rc={res.returncode} {detail}".strip())
        else:
            out = (base64.b64encode(res.stdout).decode("ascii"), "")
    cache[key] = out
    return out


def _normalize_usage(raw_usage: Any) -> dict[str, Any]:
    if not isinstance(raw_usage, dict):
        return {}
    out: dict[str, Any] = {}
    for k in ("input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens"):
        v = raw_usage.get(k)
        if type(v) is int and v >= 0:
            out[k] = v
    if "total_tokens" not in out and "input_tokens" in out and "output_tokens" in out:
        out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    for dk in ("input_tokens_details", "output_tokens_details", "prompt_tokens_details"):
        sub = raw_usage.get(dk)
        if isinstance(sub, dict):
            clean = {str(sk): sv for sk, sv in sub.items() if type(sv) is int and sv >= 0}
            if clean:
                out[dk] = clean
    return out


def _extract_output_items(raw_output: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_output, list):
        return []
    kept_items: list[dict[str, Any]] = []
    for item in raw_output:
        if not isinstance(item, dict):
            continue
        parts = [
            {"type": str(part["type"]), "text": part["text"]}
            for part in (item.get("content") or [])
            if isinstance(part, dict)
            and part.get("type") in ("output_text", "text")
            and isinstance(part.get("text"), str)
        ]
        if parts:
            kept_items.append({"content": parts})
    return kept_items


def _desensitize_reply(
    payload: dict[str, Any],
    usage: dict[str, Any],
    key_tier: str,
    request_id: str,
    response_model: str,
    route_tag: str,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(payload.get("output_text"), str):
        out["output_text"] = payload["output_text"]
    kept_items = _extract_output_items(payload.get("output"))
    if kept_items:
        out["output"] = kept_items
    for k in ("actual_heard", "match_status", "speaker", "split", "clause_speakers"):
        if k in payload:
            out[k] = payload[k]
    out.update({
        k: val
        for k, val in (
            ("usage", usage),
            ("id", request_id),
            ("_request_id", request_id),
            ("model", response_model),
            ("_response_model", response_model),
            ("_key_tier", key_tier),
            ("_route_tag", route_tag),
        )
        if val
    })
    return out


def _audio_seconds_and_prompt(req_record: dict[str, Any], instructions: str) -> tuple[float, str]:
    parts = [p for turn in (req_record.get("input") or []) for p in (turn.get("content") or [])]
    pcm_bytes = sum(max(0, int(p.get("bytes", 0)) - 44) for p in parts if p.get("type") == "input_audio")
    prompt = "\n".join([instructions, *(str(p.get("text") or "") for p in parts if p.get("type") == "input_text")])
    return pcm_bytes / 32000.0, prompt


def _resolve_item_parts(
    cut_media: Path,
    raw_content: list[dict[str, Any]],
    wav_cache: dict[tuple[int, int, int], tuple[str, str]],
) -> tuple[list[dict[str, str]], str]:
    resolved: list[dict[str, str]] = []
    for part in raw_content:
        ptype = str(part.get("type") or "")
        if ptype == "input_text":
            resolved.append({"type": "input_text", "text": str(part.get("text") or "")})
        elif ptype == "input_audio":
            resolved.append({"type": "input_audio", "audio_url": str(part.get("audio_url") or "")})
        elif ptype == "input_audio_span":
            b64, err = _slice_wav_b64(
                cut_media,
                int(part.get("start_ms", 0)),
                int(part.get("end_ms", 0)),
                int(part.get("pad_ms", 200)),
                wav_cache,
            )
            if not b64:
                if str(part.get("role") or "") == "target":
                    return [], err or "S3_WIDE_SLICE_FAILED: empty target audio"
                continue
            label = str(part.get("label") or "")
            if label:
                resolved.append({"type": "input_text", "text": label})
            resolved.append({"type": "input_audio", "audio_url": f"data:audio/wav;base64,{b64}"})
    return resolved, ""


def _has_reply_text(payload: dict[str, Any]) -> bool:
    if isinstance(payload.get("output_text"), str) and payload["output_text"].strip():
        return True
    if any(
        isinstance(part.get("text"), str) and part["text"].strip()
        for item in _extract_output_items(payload.get("output"))
        for part in item.get("content") or ()
    ):
        return True
    return "actual_heard" in payload and ("speaker" in payload or "clause_speakers" in payload)


class _PostError(RuntimeError):
    def __init__(self, message: str, meta: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.meta = meta or {}


def _build_ordered_openai_chat_body(
    *,
    model: str,
    instructions: str,
    max_tokens: int,
    resolved_parts: list[dict[str, str]],
) -> dict[str, Any]:
    """Build OpenAI chat-completions body preserving exact alternating order of text and `input_audio` parts."""
    messages: list[dict[str, Any]] = []
    if instructions.strip():
        messages.append({"role": "system", "content": instructions})
    content: list[dict[str, Any]] = []
    for part in resolved_parts:
        ptype = part.get("type")
        if ptype == "input_text":
            content.append({"type": "text", "text": str(part.get("text") or "")})
        elif ptype == "input_audio":
            url = str(part.get("audio_url") or "")
            if url.startswith("data:") and ";base64," in url:
                hdr, b64 = url.split(";base64,", 1)
                mime = hdr[5:] or "audio/wav"
                fmt = "mp3" if "mpeg" in mime or "mp3" in mime else "wav"
                content.append({"type": "input_audio", "input_audio": {"data": b64, "format": fmt}})
    messages.append({"role": "user", "content": content})
    return {"model": model, "messages": messages, "max_tokens": max_tokens}


def _build_ordered_gemini_body(
    *,
    instructions: str,
    max_tokens: int,
    resolved_parts: list[dict[str, str]],
) -> dict[str, Any]:
    """Build Gemini native body preserving exact alternating order of text and `inline_data` parts."""
    parts: list[dict[str, Any]] = []
    for part in resolved_parts:
        ptype = part.get("type")
        if ptype == "input_text":
            parts.append({"text": str(part.get("text") or "")})
        elif ptype == "input_audio":
            url = str(part.get("audio_url") or "")
            if url.startswith("data:") and ";base64," in url:
                hdr, b64 = url.split(";base64,", 1)
                mime = hdr[5:] or "audio/wav"
                parts.append({"inline_data": {"mime_type": mime, "data": b64}})
    body: dict[str, Any] = {
        "contents": [{"parts": parts}],
        "generationConfig": {"maxOutputTokens": max_tokens, "responseMimeType": "application/json"},
    }
    if instructions.strip():
        body["systemInstruction"] = {"parts": [{"text": instructions}]}
    return body


def _build_protocol_body(
    ep: Any,
    wire_body: dict[str, Any],
    *,
    instructions: str,
    max_tokens: int,
    resolved_parts: list[dict[str, str]] | None,
) -> dict[str, Any]:
    if ep.protocol == "openai_chat" and resolved_parts is not None:
        return _build_ordered_openai_chat_body(
            model=ep.wire_model,
            instructions=instructions,
            max_tokens=max_tokens,
            resolved_parts=resolved_parts,
        )
    if ep.protocol == "gemini_native" and resolved_parts is not None:
        return _build_ordered_gemini_body(
            instructions=instructions,
            max_tokens=max_tokens,
            resolved_parts=resolved_parts,
        )
    return wire_body


class _ParsedReply(NamedTuple):
    out_payload: dict[str, Any]
    usage: dict[str, Any]
    audio_usage: Any
    audio_checker: Any
    req_id: str
    resp_model: str
    transport: str
    err_prefix: str
    is_incomplete: bool
    incomplete_detail: Any
    has_text: bool


def _extract_protocol_reply(
    protocol: str,
    raw_payload: dict[str, Any],
    req_id_fallback: str,
    pfc: Any,
) -> _ParsedReply:
    if protocol in ("openai_chat", "gemini_native"):
        if protocol == "openai_chat":
            text, raw_usage, finish, resp_model = pfc.extract_openai_chat_reply(raw_payload)
            usage = _normalize_usage(raw_usage)
            audio_usage: Any = usage
            audio_checker = pfc.chat_completions_audio_check
            id_field, transport, err_prefix, ok_finish = "id", "openai_chat", "OPENAI_CHAT", "stop"
        else:
            text, raw_usage, finish, resp_model = pfc.extract_gemini_generate_reply(raw_payload)
            usage = dict(raw_usage)
            audio_usage = raw_usage
            audio_checker = pfc.gemini_audio_check
            id_field, transport, err_prefix, ok_finish = "responseId", "cpa_gemini_native", "GEMINI_NATIVE", "STOP"
        req_id = str(raw_payload.get(id_field) or req_id_fallback or "")
        return _ParsedReply(
            out_payload={"output_text": text, "model": resp_model, "id": req_id},
            usage=usage,
            audio_usage=audio_usage,
            audio_checker=audio_checker,
            req_id=req_id,
            resp_model=resp_model,
            transport=transport,
            err_prefix=err_prefix,
            is_incomplete=bool(finish and finish != ok_finish),
            incomplete_detail=finish,
            has_text=bool(text.strip()),
        )
    usage = _normalize_usage(raw_payload.get("usage"))
    req_id = str(raw_payload.get("id") or req_id_fallback or "")
    resp_model = str(raw_payload.get("model") or "")
    return _ParsedReply(
        out_payload=raw_payload,
        usage=usage,
        audio_usage=usage,
        audio_checker=pfc.responses_audio_check,
        req_id=req_id,
        resp_model=resp_model,
        transport="cpa_responses",
        err_prefix="CPA_RESPONSES",
        is_incomplete=raw_payload.get("status") == "incomplete",
        incomplete_detail=raw_payload.get("incomplete_details"),
        has_text=_has_reply_text(raw_payload),
    )


def _parse_protocol_reply(
    protocol: str,
    raw_payload: dict[str, Any],
    *,
    api_key: str,
    key_tier: str,
    req_id_fallback: str,
    route_tag: str,
    audio_seconds: float,
    prompt_text: str,
    pfc: Any,
    environment: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    parsed = _extract_protocol_reply(protocol, raw_payload, req_id_fallback, pfc)
    meta = {
        "usage": parsed.usage,
        "key_tier": key_tier,
        "request_id": parsed.req_id,
        "reported_model": parsed.resp_model,
        "route_tag": route_tag,
        "transport": parsed.transport,
    }
    if raw_payload.get("error"):
        raise _PostError(_scrub(f"{parsed.err_prefix}_PROVIDER_ERROR: {raw_payload['error']}", api_key, pfc=pfc, environment=environment), meta)
    if parsed.is_incomplete:
        raise _PostError(_scrub(f"{parsed.err_prefix}_INCOMPLETE: {parsed.incomplete_detail}", api_key, pfc=pfc, environment=environment), meta)
    if not parsed.has_text:
        raise _PostError(f"{parsed.err_prefix}_EMPTY_RESPONSE", meta)
    if audio_seconds > 0.0:
        check = parsed.audio_checker(parsed.audio_usage, seconds=audio_seconds, prompt_text=prompt_text)
        if not pfc.is_audio_receipt_acceptable(check, seconds=audio_seconds):
            raise _PostError(f"{pfc.AUDIO_NOT_CONSUMED}: {check}", meta)
    return _desensitize_reply(parsed.out_payload, parsed.usage, key_tier, parsed.req_id, parsed.resp_model, route_tag), meta


def _post_once(
    endpoint: str,
    api_key: str,
    tiers: dict[str, str],
    wire_body: dict[str, Any],
    *,
    audio_seconds: float,
    prompt_text: str,
    route_salt: str,
    timeout_s: float,
    pfc: Any,
    opener: Any,
    model: str = "",
    instructions: str = "",
    max_tokens: int = 900,
    resolved_parts: list[dict[str, str]] | None = None,
    environment: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    eff_model = model or str(wire_body.get("model") or "")
    ep = pfc.resolve_slot_endpoint(
        eff_model,
        "listening",
        base_url=endpoint,
        api_key=api_key,
        environ=environment,
        user_agent=USER_AGENT,
    )
    req_url = endpoint if (ep.protocol == "cpa_responses" and endpoint.endswith("/responses")) else ep.url
    send_body = _build_protocol_body(
        ep,
        wire_body,
        instructions=instructions,
        max_tokens=max_tokens,
        resolved_parts=resolved_parts,
    )
    req = urllib.request.Request(
        req_url,
        data=json.dumps(send_body, ensure_ascii=False).encode("utf-8"),
        headers=ep.headers,
        method="POST",
    )
    open_fn = opener if opener is not None else _default_open
    with open_fn(req, timeout=timeout_s) as resp:
        raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(raw_bytes) > MAX_RESPONSE_BYTES:
            raise ValueError("CPA_RESPONSES_TOO_LARGE")
        raw_payload = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(raw_payload, dict):
            raise ValueError("CPA_RESPONSES_INVALID")
        headers = getattr(resp, "headers", {})
        key_tier = str(pfc.route_tier(headers, tiers) or "")
        raw_tag = str(pfc.route_tag(route_salt, headers) or "") if route_salt else ""
        route_tag = "" if raw_tag in ("", "UNKNOWN") else raw_tag
        hdr_get = getattr(headers, "get", lambda _k, _d="": "")
        req_id_fallback = str(hdr_get("x-request-id", "") or "")
        return _parse_protocol_reply(
            ep.protocol,
            raw_payload,
            api_key=api_key,
            key_tier=key_tier,
            req_id_fallback=req_id_fallback,
            route_tag=route_tag,
            audio_seconds=audio_seconds,
            prompt_text=prompt_text,
            pfc=pfc,
            environment=environment,
        )


def _protocol_transport(protocol: str) -> str:
    if protocol == "gemini_native":
        return "cpa_gemini_native"
    if protocol == "openai_chat":
        return "openai_chat"
    return "cpa_responses"


def _build_event(
    call_seq: int,
    model: str,
    effort: str,
    recorded_at: str,
    elapsed_s: float,
    *,
    ok: bool,
    meta: dict[str, Any] | None = None,
    err: str = "",
    transport: str = "cpa_responses",
) -> dict[str, Any]:
    ev_transport = str((meta or {}).get("transport") or transport or "cpa_responses")
    ev: dict[str, Any] = {
        "call_id": f"single-vod-astra-{call_seq}",
        "model": model,
        "effort": effort,
        "kind": "single_vod_s3_wide",
        "transport": ev_transport,
        "recorded_at": recorded_at,
        "rc": 0 if ok else 1,
        "elapsed_s": elapsed_s,
        "complete": ok,
    }
    if not ok:
        ev["tolerated"] = True
        ev["reason"] = err[:200]
        ev["stderr_tail"] = err[:400]
    for mk in ("usage", "request_id", "key_tier", "reported_model", "route_tag"):
        if meta and meta.get(mk):
            ev[mk] = meta[mk]
    return ev


def _run_item(
    cut_media: Path,
    item: dict[str, Any],
    *,
    endpoint: str,
    api_key: str,
    tiers: dict[str, str],
    route_salt: str,
    timeout_s: float,
    wav_cache: dict[tuple[int, int, int], tuple[str, str]],
    pfc: Any,
    responses_audio: Any,
    opener: Any,
    call_seq: int,
    environment: dict[str, str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    runs = max(1, int(item.get("runs", 1)))
    model = str(item.get("model") or "")
    effort = str(item.get("effort") or "")
    instructions = str(item.get("instructions") or "")
    max_tokens = int(item.get("max_output_tokens", 900))
    try:
        resolved_ep = pfc.resolve_slot_endpoint(
            model,
            "listening",
            base_url=endpoint,
            api_key=api_key,
            environ=environment,
            user_agent=USER_AGENT,
        )
        default_transport = _protocol_transport(resolved_ep.protocol)
    except Exception:  # noqa: BLE001
        default_transport = "cpa_responses"
    events: list[dict[str, Any]] = []
    resolved_parts, slice_err = _resolve_item_parts(cut_media, list(item.get("content") or []), wav_cache)
    if slice_err:
        call_seq += 1
        events.append(_build_event(call_seq, model, effort, _utc_now(), 0.0, ok=False, err=slice_err, transport=default_transport))
        return {"replies": [], "error": slice_err}, events, call_seq

    wire_body = responses_audio.body(
        model=model,
        instructions=instructions,
        effort=effort,
        max_output_tokens=max_tokens,
        content=resolved_parts,
    )
    req_record = responses_audio.record(wire_body)
    audio_s, prompt_text = _audio_seconds_and_prompt(req_record, instructions)
    replies: list[dict[str, Any]] = []
    last_err = ""
    for _ in range(runs):
        call_seq += 1
        t0 = time.monotonic()
        recorded_at = _utc_now()
        try:
            reply, meta = _post_once(
                endpoint,
                api_key,
                tiers,
                wire_body,
                audio_seconds=audio_s,
                prompt_text=prompt_text,
                route_salt=route_salt,
                timeout_s=timeout_s,
                pfc=pfc,
                opener=opener,
                model=model,
                instructions=instructions,
                max_tokens=max_tokens,
                resolved_parts=resolved_parts,
                environment=environment,
            )
            replies.append(reply)
            events.append(_build_event(call_seq, model, effort, recorded_at, round(time.monotonic() - t0, 3), ok=True, meta=meta, transport=default_transport))
        except urllib.error.HTTPError as exc:
            try:
                detail = _scrub(exc.read(1024).decode("utf-8", "replace").strip(), api_key, pfc=pfc, environment=environment)
            except OSError:
                detail = ""
            last_err = _scrub(f"HTTPError {exc.code}: {detail}"[:240], api_key, pfc=pfc, environment=environment)
            events.append(_build_event(call_seq, model, effort, recorded_at, round(time.monotonic() - t0, 3), ok=False, err=last_err, transport=default_transport))
        except _PostError as exc:
            last_err = _scrub(str(exc)[:240], api_key, pfc=pfc, environment=environment)
            events.append(_build_event(call_seq, model, effort, recorded_at, round(time.monotonic() - t0, 3), ok=False, meta=exc.meta, err=last_err, transport=default_transport))
        except Exception as exc:  # noqa: BLE001 - per-attempt failure is recorded and disclosed in out.json
            last_err = _scrub(f"{type(exc).__name__}: {str(exc)[:200]}", api_key, pfc=pfc, environment=environment)
            events.append(_build_event(call_seq, model, effort, recorded_at, round(time.monotonic() - t0, 3), ok=False, err=last_err, transport=default_transport))

    entry: dict[str, Any] = {"replies": replies, "request_record": req_record}
    if last_err:
        entry["error"] = last_err
    return entry, events, call_seq


def _job_needs_media(items: list[dict[str, Any]]) -> bool:
    for item in items:
        for part in item.get("content") or []:
            if part.get("type") == "input_audio_span":
                return True
    return False


def run_job(
    cut_media: Path,
    job_doc: dict[str, Any],
    out_path: Path,
    *,
    route_salt: str = "",
    timeout_s: float = 90.0,
    environment: dict[str, str] | None = None,
    opener: Any = None,
) -> tuple[int, dict[str, Any]]:
    pfc, responses_audio = _load_sibling_modules()
    items = list(job_doc.get("items") or [])
    if _job_needs_media(items) and (not cut_media.is_file() or cut_media.stat().st_size <= 0):
        out = {
            "schema": "single-vod-astra-out.v1",
            "ok": False,
            "fatal_error": f"S3_WIDE_MEDIA_MISSING: {cut_media}",
            "items": {},
            "cpa_events": [],
        }
        _write_json_atomic(out_path, out)
        return 2, out

    try:
        endpoint, api_key, tiers = _cpa_config(environment, pfc=pfc)
    except ValueError as exc:
        out = {
            "schema": "single-vod-astra-out.v1",
            "ok": False,
            "fatal_error": str(exc),
            "items": {},
            "cpa_events": [],
        }
        _write_json_atomic(out_path, out)
        return 3, out

    wav_cache: dict[tuple[int, int, int], tuple[str, str]] = {}
    items_out: dict[str, dict[str, Any]] = {}
    cpa_events: list[dict[str, Any]] = []
    call_seq = 0

    for item in items:
        idx_key = str(int(item["idx"]))
        entry, evs, call_seq = _run_item(
            cut_media,
            item,
            endpoint=endpoint,
            api_key=api_key,
            tiers=tiers,
            route_salt=route_salt,
            timeout_s=timeout_s,
            wav_cache=wav_cache,
            pfc=pfc,
            responses_audio=responses_audio,
            opener=opener,
            call_seq=call_seq,
            environment=environment,
        )
        items_out[idx_key] = entry
        cpa_events.extend(evs)

    out_doc = {
        "schema": "single-vod-astra-out.v1",
        "ok": True,
        "items": items_out,
        "cpa_events": cpa_events,
    }
    _write_json_atomic(out_path, out_doc)
    return 0, out_doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Media-host S3-Wide Single-VOD Astra runner.")
    ap.add_argument("cut_media", type=Path)
    ap.add_argument("job_json", type=Path)
    ap.add_argument("out_json", type=Path)
    ap.add_argument("--route-salt", default="")
    ap.add_argument("--timeout-s", type=float, default=90.0)
    args = ap.parse_args(argv)
    job_doc = json.loads(args.job_json.read_text(encoding="utf-8"))
    rc, out_doc = run_job(args.cut_media, job_doc, args.out_json, route_salt=args.route_salt, timeout_s=args.timeout_s)
    if rc == 0:
        print("SINGLE_VOD_ASTRA_DONE")
    else:
        print(str(out_doc.get("fatal_error") or "S3_WIDE_REMOTE_FAILED"), file=sys.stderr)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
