#!/usr/bin/env python3
"""listen_windows.py WINDOWS.json CUT.mp4 OUTDIR PROMPT.md MODELS.json [--reuse-only]

Blind audio dictation for subtitle doubts.  Each window may carry
  "win"    name, used in the output file name,
  "audio"  [start, end] seconds in the cut,
  "core"   [start, end] seconds of the BCUT utterances the window is built from,
  "tempo"  playback tempo for the excerpt (1.0 = normal).

KEY: each (window, model) call is keyed by sha256 of (excerpt start/end, tempo, model, prompt text), stored in the
record.  An OK record is reused only when its key equals the key of the call about to be made.  A record written before
keys existed is accepted when its own stored fields give the same key with the current prompt.

QUOTA: a 429 means the model's quota is exhausted.  The model is then marked exhausted for the rest of this run and
is not asked again in it.  The window records status=QUOTA with retry_at (now + Retry-After, or a default when the
header is missing).  On a later run a QUOTA record is retried only after retry_at has passed.  Other failures are
ERROR records, retried with a short backoff in the same run.

LEVELS: a model entry may carry "then": further model names of the same level (the slug).  They are asked in order and
the first answer is the level's record, with the name of the model that gave it.  A model that refuses for the account
or the route (not routed, no balance, no credential: see _refused) is not asked again for UNAVAILABLE_S, in this run and
in later ones; when no model of the level answers the record is QUOTA if one of them only asked to wait, else UNAVAILABLE
or ERROR, with what each model said under "tried".  An entry without "then" is asked exactly as before.

PROBE: the first failure of a model in a run (other than a 429, which says itself what it is, and a stall) also sends a
one-line request to that model and, when it does not answer either, to the gateway's cheapest model; see probe().

STALL / PENDING (admin rulings 2026-12-05, 维护者: no answer is never heard by a dearer model): an attempt that gives no
answer within its bounded time (call_seconds: the whole call, both channels: AGY, then CPA, whose own order is free
keys, relays, paid) is a STALL: what was said and how long it took, no HTTP status.  A level with one model asks it once
more at once; a probe that hears the route refuse it (a 503, PROBE) without saying the quota or the balance is used up
(_balance_refused) is the same.  When a round fails so (every attempt of a round lies within window_budget, a few
minutes) the window is PENDING (待听): `retry_at` after PENDING_BACKOFF_S[n] (n = rounds so far), the same model only, and
the run's later windows of that model are PENDING at once without a call.  A later run asks a PENDING window again only
after its retry_at; after len(PENDING_BACKOFF_S) such rounds, or PENDING_TOTAL_S after it first went pending, the window
is STALL with `listen_missing` (听音缺失: the final review settles it from the whole clip).  The caller decides when it
needs the window (step3_evidence._listen_pass waits for it; the subtitle agent only at its final).  A real 429 and an
exhausted balance are QUOTA as before (2026-12-05: Gemini 4 Hydrogen gave no answer on every route for hours, the old
tool wrote each stall as a 429 with a ten-minute wait and every 8 s window waited four times ten minutes).

AUDIO (2026-12-12): an answer whose receipt shows the audio was not consumed (provider_failure_class AUDIO_NOT_CONSUMED: the
relay pool behind CPA answered 19 windows from the prompt alone and each was recorded OK) is a STALL as above, its receipt kept;
an OK record whose kept receipt says so is not reused.

--reuse-only: never call a model.  Only OK records with a matching key are read; everything else is left missing.

Run on OCI3 as root with cpa.env loaded by the caller; the repo is read-only.
"""
import base64
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ENV = "MANUAL_LANE_REMOTE_REPO"   # the deployed repo, set by the lane (adapters.remote_python)


def _failure_class():
    """provider_failure_class: the one definition of a call outcome (kind, channel windows) shared with cpa_text.py,
    pick_frame.py and agy_cli.py."""
    repo = os.environ.get(REPO_ENV) or str(Path(__file__).resolve().parents[3])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    from src.autoslice import provider_failure_class
    return provider_failure_class


pfc = _failure_class()
from src.autoslice import window_excerpt
DEFAULT_QUOTA_WAIT_S = 1800   # a 429 without Retry-After: the longest wait before asking that model again
FIRST_QUOTA_WAIT_S = 60       # ... the first such wait; each further refusal within the hour waits five times longer
UNAVAILABLE_S = 1800          # a level's model that refused for the account or the route is skipped for this long
STALL_AFTER_S = pfc.STALL_AFTER_S   # an attempt that fails after this long gave no answer at all (an empty reply, a timeout)
STALLED_S = 600               # ... and that model is not asked again for this long: each such attempt costs minutes
WAIT_DOWN_S = 600             # a model the probe found down (PROBE) is not asked again for this long
CALL_BASE_S, CALL_MAX_S = 60, 240     # one call of a window: 60 s plus the excerpt's length, at most 240 s (STALL)
MIN_CALL_S = 15                # less time than this left in the window's budget: no further call
WINDOW_CAP_S = 600             # one round of a window's attempts: three calls' time, at most this
PENDING_BACKOFF_S = (120, 240, 480, 600, 1200, 1800, 3600)   # a PENDING window is asked again after these waits (one per round, the last repeats) ...
PENDING_TOTAL_S = pfc.WAIT_LIMIT_S   # ... until a live day after it first went pending (the step is suspended meanwhile, suspend.py): then it is 听音缺失
LISTEN_PENDING = "待听：这一窗的听音模型暂时没有答出，系统会过一会儿用同一模型再听；你可以先做别的，终审前会把结果交给你。"
LISTEN_MISSING = ("听音缺失：这一窗的听音模型多次重试都没有给出答案。按全片上下文定字；上下文也定不了、且影响意思的，"
                  "作为疑点交终审，不拦下其余部分。")
PROBE_TIMEOUT_S = 90
PROBE_PROMPT = "Reply with the single word OK."
PROBE_LOG = ".probe.log"       # the probes' answers (JSON); not a *.json name: all.json holds listening records only


def _load_agy_cli():
    return pfc.load_agy_cli()


class WindowOpen(RuntimeError):
    """The CPA channel of the model refused earlier and its window (provider_failure_class.open_window) is still open: no
    request was made."""

    def __init__(self, window):
        super().__init__(f"channel window open ({window.get('kind')} {window.get('code') or '-'}) until {window['until']:.0f}")
        self.window = window


RESPONSES_MAX_OUTPUT_TOKENS = 16000
RESPONSES_AUDIO_INSTRUCTIONS = (
    "You are an audio transcription assistant. Answer strictly from what you hear in the attached audio; "
    "never run tools or inspect workspaces."
)
_NO_AUDIO_POOL_HINTS = ("暂不支持音频", "不支持音频", "上游拒绝了本次请求")


class CpaResponsesAudioError(RuntimeError):
    def __init__(self, code, reason_code, retry_after_seconds=None, said="", receipt=None):
        super().__init__(reason_code + (f" ({said})" if said else ""))
        self.code = code
        self.reason_code = reason_code
        self.retry_after_seconds = retry_after_seconds
        self.said = said
        self.receipt = receipt


def _is_gemini_model(model_name: str) -> bool:
    low = model_name.strip().lower()
    return low.startswith(("gemini-", "gemma-", "gemini "))


def _responses_wire_and_effort(model_name: str) -> tuple[str, str]:
    """Translate a GPT/Responses listening model name into (wire_model, reasoning_effort); defaults to low."""
    raw = model_name.strip()
    disp = re.fullmatch(r"GPT[\s-]+([0-9.]+)[\s-]+([A-Za-z0-9.-]+?)(?:\s*\((Low|Medium|High|XHigh)\))?", raw, re.IGNORECASE)
    if disp:
        return f"gpt-{disp[1]}-{disp[2].lower()}", (disp[3] or "low").lower()
    paren = re.fullmatch(r"([A-Za-z0-9_.:/-]+?)\s*\((Low|Medium|High|XHigh)\)", raw, re.IGNORECASE)
    if paren:
        return paren[1], paren[2].lower()
    suff = re.fullmatch(r"(gpt-[0-9.]+-astra)-(low|medium|high|xhigh)", raw, re.IGNORECASE)
    if suff:
        return suff[1].lower(), suff[2].lower()
    return raw, "low"


def _responses_endpoint_and_key(environment=None) -> tuple[str, str, dict[str, str]]:
    env = os.environ if environment is None else environment
    base = env.get("CPA_BASE_URL", "").rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("CPA_RESPONSES_BASE_URL_INVALID")
    key = env.get("CPA_API_KEY", "").strip()
    if not key:
        raise ValueError("CPA_RESPONSES_KEY_MISSING")
    raw_tiers = env.get("AUTOSLICE_CPA_GPT_AUTH_TIERS") or env.get("AUTOSLICE_CPA_GEMINI_AUTH_TIERS") or "{}"
    tiers = json.loads(raw_tiers)
    if not isinstance(tiers, dict):
        raise ValueError("CPA_AUTH_TIERS_INVALID")
    endpoint = f"{base}/responses" if base.endswith("/v1") else f"{base}/v1/responses"
    return endpoint, key, tiers


def _responses_open(request: urllib.request.Request, *, timeout: float):
    from src.autoslice import cpa_gemini_client as cg
    return cg._open(request, timeout=timeout)


def _extract_responses_text(payload: dict) -> str:
    text = payload.get("output_text")
    if isinstance(text, str) and text.strip():
        return text
    chunks = []
    for item in payload.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    chunks.append(part["text"])
    return "".join(chunks)


def _normalize_responses_usage(raw_usage: object) -> dict:
    if not isinstance(raw_usage, dict):
        return {}
    out = {}
    for k in ("input_tokens", "output_tokens", "total_tokens"):
        v = raw_usage.get(k)
        if type(v) is int and v >= 0:
            out[k] = v
    if "total_tokens" not in out and "input_tokens" in out and "output_tokens" in out:
        out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    for dk in ("input_tokens_details", "output_tokens_details"):
        sub = raw_usage.get(dk)
        if isinstance(sub, dict):
            clean = {sk: sv for sk, sv in sub.items() if type(sv) is int and sv >= 0}
            if clean:
                out[dk] = clean
    return out


def _load_quality_feedback():
    import importlib.util
    try:
        import cpa_quality_feedback
        return cpa_quality_feedback
    except ImportError:
        pass
    for cand in (
        Path(__file__).with_name("cpa_quality_feedback.py"),
        Path(os.environ.get("MANUAL_LANE_REMOTE_REPO") or Path(__file__).resolve().parents[3]) / "assets/manual_lane/remote/cpa_quality_feedback.py",
    ):
        if cand.is_file():
            try:
                spec = importlib.util.spec_from_file_location("cpa_quality_feedback", cand)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:
                return None
    return None


def _cpa_responses_audio(*, prompt: str, model: str, audio_path: Path, purpose: str, timeout_seconds: float,
                         audio_seconds: float | None = None, route_salt: str | None = None,
                         environment=None, opener=None) -> tuple[str, dict, dict]:
    """Send one blind audio dictation request over CPA `/v1/responses` (`input_audio` data URL, e.g. gpt-6.3-astra)."""
    from src.autoslice import cpa_gemini_client as cg
    qf = _load_quality_feedback()
    endpoint, key, tiers = _responses_endpoint_and_key(environment)
    wire, effort = _responses_wire_and_effort(model)
    data, mime = cg.file_part(audio_path, "audio/mpeg" if audio_path.suffix.lower() == ".mp3" else mimetypes.guess_type(audio_path.name)[0])
    b64 = base64.b64encode(data).decode("ascii")
    wire_body = {
        "model": wire,
        "instructions": RESPONSES_AUDIO_INSTRUCTIONS,
        "reasoning": {"effort": effort},
        "max_output_tokens": RESPONSES_MAX_OUTPUT_TOKENS,
        "store": False,
        "input": [{
            "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_audio", "audio_url": f"data:{mime};base64,{b64}"},
            ],
        }],
    }
    request_record = {
        "model": wire,
        "reasoning": {"effort": effort},
        "max_output_tokens": RESPONSES_MAX_OUTPUT_TOKENS,
        "input": [{
            "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_audio", "mime_type": mime, "bytes": len(data)},
            ],
        }],
    }
    request_bytes = json.dumps(wire_body, ensure_ascii=False).encode("utf-8")
    req_sha = hashlib.sha256(request_bytes).hexdigest()
    deadline = time.monotonic() + timeout_seconds
    open_fn = opener or _responses_open
    for pool_try in range(1, 5):
        started = time.monotonic()
        rem = max(5.0, deadline - started)
        req = urllib.request.Request(
            endpoint,
            data=request_bytes,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key,
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) autoslice-cpa-listen",
            },
        )
        row = {
            "schema_version": "cpa-responses-listen.v1",
            "request_id": uuid.uuid4().hex,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "purpose": purpose,
            "identity_model": model,
            "wire_model": wire,
            "effort": effort,
            "transport": "cpa_responses",
            "request_sha256": req_sha,
            "request_bytes": len(request_bytes),
            "key_tier": "UNKNOWN",
            "status": "DISPATCH_RESERVED",
        }
        try:
            with open_fn(req, timeout=rem) as resp:
                row["http_status"] = getattr(resp, "status", 200)
                tier = pfc.route_tier(resp.headers, tiers)
                if tier is not None:
                    row["key_tier"] = tier
                if route_salt is not None:
                    row["route_tag"] = pfc.route_tag(route_salt, resp.headers)
                raw = resp.read(cg.MAX_RESPONSE_BYTES + 1)
                if len(raw) > cg.MAX_RESPONSE_BYTES:
                    raise ValueError("CPA_RESPONSES_TOO_LARGE")
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError("CPA_RESPONSES_INVALID")
                row["response_sha256"] = hashlib.sha256(raw).hexdigest()
                row["response_model"] = payload.get("model") if isinstance(payload.get("model"), str) else "UNKNOWN"
                usage = _normalize_responses_usage(payload.get("usage"))
                row["usage"] = usage
                row["elapsed_seconds"] = round(time.monotonic() - started, 3)
                def _emit_qf(st, err=None, audio_ok=None, mode=None, inflated=False):
                    if qf is not None:
                        qf.emit_listen_event(
                            headers=resp.headers, model=wire, effort=effort, purpose=purpose,
                            http_status=row.get("http_status"), status=st, error_code=err,
                            latency_ms=round(row.get("elapsed_seconds", 0.0) * 1000),
                            audio_duration_s=audio_seconds, prompt_text=prompt,
                            instructions_text=RESPONSES_AUDIO_INSTRUCTIONS, usage=usage,
                            audio_ok=audio_ok, audio_check_mode=mode, inflated_input=inflated,
                            attempt_index=pool_try, work_ref=route_salt,
                        )
                if payload.get("error"):
                    said = cg._said(json.dumps(payload["error"], ensure_ascii=False).encode("utf-8"), key)
                    row["status"] = "PROVIDER_ERROR"
                    _emit_qf("failed", "provider_error")
                    raise CpaResponsesAudioError(503, "CPA_RESPONSES_PROVIDER_ERROR", said=said, receipt=row)
                if payload.get("status") == "incomplete":
                    said = cg._said(json.dumps(payload.get("incomplete_details") or {}, ensure_ascii=False).encode("utf-8"), key)
                    row["status"] = "INCOMPLETE"
                    _emit_qf("failed", "truncated")
                    raise CpaResponsesAudioError(200, "CPA_RESPONSES_INCOMPLETE", said=said, receipt=row)
                text = _extract_responses_text(payload)
                if not text.strip():
                    row["status"] = "EMPTY_RESPONSE"
                    _emit_qf("failed", "empty_response")
                    raise CpaResponsesAudioError(200, "CPA_RESPONSES_EMPTY_RESPONSE", receipt=row)
                row["text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
                row["status"] = "RESPONDED"
                check = pfc.responses_audio_check(usage, seconds=audio_seconds, prompt_text=prompt)
                row["audio_check"] = check
                if not pfc.is_audio_receipt_acceptable(check, seconds=audio_seconds):
                    row["status"] = pfc.AUDIO_NOT_CONSUMED
                    _emit_qf("failed", "audio_not_delivered", audio_ok=False, mode=str(check.get("basis") or "unverified"))
                    said = (f"{check.get('basis')} audio count {check.get('heard')} for {check.get('seconds')} s sent, "
                            f"at least {check.get('need')} needed")
                    raise CpaResponsesAudioError(200, pfc.AUDIO_NOT_CONSUMED, said="answered without the audio: " + said, receipt=row)
                in_tok = usage.get("input_tokens")
                if audio_seconds is not None and type(in_tok) is int and prompt:
                    max_expected = len(prompt) + 1024 + 100.0 * max(1.0, float(audio_seconds))
                    if in_tok > max_expected:
                        row["status"] = "TOKEN_INFLATED"
                        _emit_qf("failed", "inflated_input", audio_ok=True, mode=str(check.get("basis") or "surplus"), inflated=True)
                        said = f"input_tokens {in_tok} > max_expected {int(max_expected)} for {audio_seconds}s"
                        if pool_try < 4 and deadline - time.monotonic() > MIN_CALL_S + 2.0:
                            time.sleep(min(4.0 * pool_try, deadline - time.monotonic() - MIN_CALL_S))
                            continue
                        raise CpaResponsesAudioError(502, "CPA_RESPONSES_TOKEN_INFLATED", said=said, receipt=row)
                _emit_qf("completed", audio_ok=True, mode=str(check.get("basis") or "surplus"))
                return text, row, request_record
        except urllib.error.HTTPError as exc:
            if qf is not None:
                qf.emit_listen_event(
                    headers=exc.headers or {}, model=wire, effort=effort, purpose=purpose,
                    http_status=exc.code, status="failed", error_code=f"http_{exc.code}",
                    latency_ms=round((time.monotonic() - started) * 1000),
                    audio_duration_s=audio_seconds, prompt_text=prompt,
                    instructions_text=RESPONSES_AUDIO_INSTRUCTIONS, usage=None,
                    audio_ok=None, audio_check_mode=None, inflated_input=False,
                    attempt_index=pool_try, work_ref=route_salt,
                )
            retry_hdr = exc.headers.get("Retry-After", "") if exc.headers else ""
            delay = int(retry_hdr) if retry_hdr.isdigit() else None
            try:
                said = pfc.redact_secrets(cg._said(exc.read(4096), key), key)
            except Exception:  # noqa: BLE001
                said = ""
            if exc.code == 400 and any(h in said for h in _NO_AUDIO_POOL_HINTS) and pool_try < 4:
                left = deadline - time.monotonic()
                if left > MIN_CALL_S + 2.0:
                    time.sleep(min(6.0 * pool_try, left - MIN_CALL_S))
                    continue
            raise CpaResponsesAudioError(exc.code, "CPA_RESPONSES_HTTP_ERROR", delay, said) from None


def _openai_chat_audio(*, prompt: str, model: str, audio_path: Path, purpose: str, timeout_seconds: float,
                       audio_seconds: float | None = None, route_salt: str | None = None,
                       environment=None, opener=None) -> tuple[str, dict, dict]:
    """Send one blind audio dictation request over standard OpenAI chat-completions (`input_audio`)."""
    from src.autoslice import cpa_gemini_client as cg
    env = os.environ if environment is None else environment
    base, key, _src = pfc.resolve_api_credentials(env)
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("OPENAI_CHAT_BASE_URL_INVALID")
    if not key:
        raise ValueError("OPENAI_CHAT_KEY_MISSING")
    ep = pfc.resolve_slot_endpoint(
        model,
        "listening",
        base_url=base,
        api_key=key,
        environ=env,
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) autoslice-chat-listen",
    )
    fmt = "mp3" if audio_path.suffix.lower() == ".mp3" else "wav"
    mime = "audio/mpeg" if fmt == "mp3" else (mimetypes.guess_type(audio_path.name)[0] or "audio/wav")
    data, _ = cg.file_part(audio_path, mime)
    b64 = base64.b64encode(data).decode("ascii")
    wire_body = pfc.build_openai_chat_body(
        model=ep.wire_model,
        prompt=prompt,
        max_tokens=RESPONSES_MAX_OUTPUT_TOKENS,
        instructions=RESPONSES_AUDIO_INSTRUCTIONS,
        audio_parts=((b64, fmt),),
    )
    request_record = {
        "model": ep.wire_model,
        "max_tokens": RESPONSES_MAX_OUTPUT_TOKENS,
        "messages": [
            {"role": "system", "content": RESPONSES_AUDIO_INSTRUCTIONS},
            {"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "input_audio", "format": fmt, "bytes": len(data)},
            ]},
        ],
    }
    request_bytes = json.dumps(wire_body, ensure_ascii=False).encode("utf-8")
    req_sha = hashlib.sha256(request_bytes).hexdigest()
    started = time.monotonic()
    req = urllib.request.Request(ep.url, data=request_bytes, method="POST", headers=ep.headers)
    open_fn = opener or _responses_open
    row = {
        "schema_version": "openai-chat-listen.v1",
        "request_id": uuid.uuid4().hex,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "purpose": purpose,
        "identity_model": model,
        "wire_model": ep.wire_model,
        "transport": "openai_chat",
        "request_sha256": req_sha,
        "request_bytes": len(request_bytes),
        "key_tier": "UNKNOWN",
        "status": "DISPATCH_RESERVED",
    }
    try:
        with open_fn(req, timeout=timeout_seconds) as resp:
            row["http_status"] = getattr(resp, "status", 200)
            if route_salt is not None:
                row["route_tag"] = pfc.route_tag(route_salt, getattr(resp, "headers", {}))
            raw = resp.read(cg.MAX_RESPONSE_BYTES + 1)
            if len(raw) > cg.MAX_RESPONSE_BYTES:
                raise ValueError("OPENAI_CHAT_TOO_LARGE")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("OPENAI_CHAT_INVALID")
            row["response_sha256"] = hashlib.sha256(raw).hexdigest()
            text, usage, finish, reported = pfc.extract_openai_chat_reply(payload)
            row["response_model"] = reported
            row["usage"] = usage
            row["elapsed_seconds"] = round(time.monotonic() - started, 3)
            if payload.get("error"):
                said = cg._said(json.dumps(payload["error"], ensure_ascii=False).encode("utf-8"), key)
                row["status"] = "PROVIDER_ERROR"
                raise CpaResponsesAudioError(503, "OPENAI_CHAT_PROVIDER_ERROR", said=said, receipt=row)
            if finish and finish not in ("stop",):
                row["status"] = "INCOMPLETE"
                raise CpaResponsesAudioError(200, "OPENAI_CHAT_INCOMPLETE", said=f"finish_reason={finish}", receipt=row)
            if not text.strip():
                row["status"] = "EMPTY_RESPONSE"
                raise CpaResponsesAudioError(200, "OPENAI_CHAT_EMPTY_RESPONSE", receipt=row)
            row["text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
            row["status"] = "RESPONDED"
            check = pfc.chat_completions_audio_check(usage, seconds=audio_seconds, prompt_text=prompt)
            row["audio_check"] = check
            if not pfc.is_audio_receipt_acceptable(check, seconds=audio_seconds):
                row["status"] = pfc.AUDIO_NOT_CONSUMED
                said = (f"{check.get('basis')} audio count {check.get('heard')} for {check.get('seconds')} s sent, "
                        f"at least {check.get('need')} needed")
                raise CpaResponsesAudioError(200, pfc.AUDIO_NOT_CONSUMED, said="answered without the audio: " + said, receipt=row)
            return text, row, request_record
    except urllib.error.HTTPError as exc:
        retry_hdr = exc.headers.get("Retry-After", "") if exc.headers else ""
        delay = int(retry_hdr) if retry_hdr.isdigit() else None
        try:
            said = pfc.redact_secrets(cg._said(exc.read(4096), key), key, environ=env)
        except Exception:  # noqa: BLE001
            said = ""
        raise CpaResponsesAudioError(exc.code, "OPENAI_CHAT_HTTP_ERROR", delay, said) from None


def _cpa_generate(prompt, model_name, mp3, timeout=CALL_MAX_S, audio_seconds=None, route_salt=None):
    """Official `agy` CLI first (when enabled and model supported) -> API fallback across Gemini native,
    standard OpenAI chat-completions `input_audio`, and CPA `/v1/responses` `input_audio`."""
    deadline = time.monotonic() + timeout
    prefix = Path(mp3).with_suffix('')
    suffix = hashlib.sha256(model_name.encode()).hexdigest()[:12]
    receipt_path = prefix.with_name(prefix.name + f'.{suffix}.receipt.json')
    agy = _load_agy_cli()

    def agy_leg():
        if not pfc.agy_usable(agy, model_name):
            return None
        text, agy_receipt = agy.listen_audio(prompt, model_name, Path(mp3), timeout=pfc.agy_within(timeout))
        receipt_path.write_text(json.dumps(agy_receipt, ensure_ascii=False), encoding='utf-8')
        return text

    def cpa_leg():
        window = pfc.window_until(pfc.channel_key("cpa", model_name))
        if window:      # this model's CPA channel refused for a window (BALANCE): not asked again until it ends
            raise WindowOpen(window)
        request_path = prefix.with_name(prefix.name + f'.{suffix}.request.json')
        base, key, _ = pfc.resolve_api_credentials()
        ep = pfc.resolve_slot_endpoint(model_name, "listening", base_url=base, api_key=key)
        if ep.protocol in ("cpa_responses", "openai_chat"):
            audio_fn = _openai_chat_audio if ep.protocol == "openai_chat" else _cpa_responses_audio
            try:
                text, receipt, req_rec = audio_fn(
                    prompt=prompt, model=model_name, audio_path=Path(mp3), purpose="manual_lane_subtitle_listen",
                    timeout_seconds=max(MIN_CALL_S, deadline - time.monotonic()),
                    audio_seconds=audio_seconds, route_salt=route_salt,
                )
            except Exception as exc:
                if getattr(exc, "receipt", None) is not None:
                    receipt_path.write_text(json.dumps(dict(exc.receipt), ensure_ascii=False), encoding='utf-8')
                raise
            request_path.write_text(json.dumps(req_rec, ensure_ascii=False), encoding='utf-8')
            receipt_path.write_text(json.dumps(dict(receipt), ensure_ascii=False), encoding='utf-8')
            return text
        from src.autoslice import cpa_gemini_client as cg      # the repo went on the path once, at import (_failure_class)
        body = cg.files_body(prompt=prompt, model=model_name, files=[Path(mp3)],
                             generation_config={'maxOutputTokens': 65536, 'responseMimeType': 'application/json'})
        request_path.write_text(json.dumps(body, ensure_ascii=False), encoding='utf-8')
        try:
            result = cg.generate_files(prompt=prompt, model=model_name, purpose="manual_lane_subtitle_listen",
                                       files=[Path(mp3)], timeout_seconds=max(MIN_CALL_S, deadline - time.monotonic()),
                                       audio_seconds=audio_seconds, route_salt=route_salt)
        except Exception as exc:
            if getattr(exc, "receipt", None) is not None:     # answered without the audio (AUDIO): spend and reason kept
                receipt_path.write_text(json.dumps(dict(exc.receipt), ensure_ascii=False), encoding='utf-8')
            raise
        receipt_path.write_text(json.dumps(dict(result.receipt), ensure_ascii=False), encoding='utf-8')
        return result.text

    return pfc.agy_first(agy_leg, cpa_leg, label=model_name, tag="AGY_LISTEN_FALLBACK_TO_CPA")


def _probe_generate(model_name):
    """One one-line text request (the probe, see PROBE)."""
    from src.autoslice import cpa_gemini_client as cg      # the repo went on the path once, at import (_failure_class)
    base, key, _ = pfc.resolve_api_credentials()
    ep = pfc.resolve_slot_endpoint(
        model_name,
        "text",
        base_url=base,
        api_key=key,
        user_agent="Mozilla/5.0 autoslice-cpa-listen-probe",
    )
    if ep.protocol == "gemini_native":
        return cg.generate(prompt=PROBE_PROMPT, model=model_name, purpose="manual_lane_listen_probe",
                           generation_config={"maxOutputTokens": 16}, timeout_seconds=PROBE_TIMEOUT_S).text
    if ep.protocol == "openai_chat":
        body = json.dumps(pfc.build_openai_chat_body(model=ep.wire_model, prompt=PROBE_PROMPT, max_tokens=32)).encode("utf-8")
        req = urllib.request.Request(ep.url, data=body, method="POST", headers=ep.headers)
        try:
            with _responses_open(req, timeout=PROBE_TIMEOUT_S) as resp:
                payload = json.loads(resp.read(cg.MAX_RESPONSE_BYTES))
            text, _u, _f, _r = pfc.extract_openai_chat_reply(payload) if isinstance(payload, dict) else ("", {}, "", "UNKNOWN")
            if not text.strip():
                raise CpaResponsesAudioError(200, "OPENAI_CHAT_EMPTY_RESPONSE")
            return text
        except urllib.error.HTTPError as exc:
            try:
                said = pfc.redact_secrets(cg._said(exc.read(4096), key), key)
            except Exception:  # noqa: BLE001
                said = ""
            raise CpaResponsesAudioError(exc.code, "OPENAI_CHAT_HTTP_ERROR", said=said) from None
    wire, _effort = _responses_wire_and_effort(model_name)
    body = json.dumps({"model": wire, "input": PROBE_PROMPT, "reasoning": {"effort": "low"},
                       "max_output_tokens": 32, "store": False}).encode("utf-8")
    req = urllib.request.Request(ep.url, data=body, method="POST", headers=ep.headers)
    try:
        with _responses_open(req, timeout=PROBE_TIMEOUT_S) as resp:
            payload = json.loads(resp.read(cg.MAX_RESPONSE_BYTES))
        text = _extract_responses_text(payload) if isinstance(payload, dict) else ""
        if not text.strip():
            raise CpaResponsesAudioError(200, "CPA_RESPONSES_EMPTY_RESPONSE")
        return text
    except urllib.error.HTTPError as exc:
        try:
            said = pfc.redact_secrets(cg._said(exc.read(4096), key), key)
        except Exception:  # noqa: BLE001
            said = ""
        raise CpaResponsesAudioError(exc.code, "CPA_RESPONSES_HTTP_ERROR", said=said) from None


def probe_model_name():
    """The cheapest model of the gateway (lane_rules listening.probe_model, overlaid with config/models.json)."""
    try:
        rp = Path(os.environ[REPO_ENV]) / "assets/manual_lane/lane_rules.json"
        raw = json.loads(rp.read_text(encoding="utf-8"))
        rules = pfc.apply_models_override(raw, rp) if isinstance(raw, dict) else raw
        return rules["listening"].get("probe_model") or None
    except (KeyError, OSError, ValueError):
        return None


def _within(seconds, ask, name):
    """ask(name) with a deadline on the whole call: the client's timeout bounds each read, and a gateway that trickles
    kept a one-word probe open 128-363 s (2026-11-14 18:4xZ) while the failed window waited for it."""
    box = {}

    def go():
        try:
            box["ok"] = ask(name)
        except Exception as exc:  # noqa: BLE001 - handed to the caller
            box["exc"] = exc

    worker = threading.Thread(target=go, daemon=True)     # a call past the deadline is left behind, not waited for
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise TimeoutError(f"no answer within {seconds} s")
    if "exc" in box:
        raise box["exc"]


class Stalled(TimeoutError):
    """A call that gave no answer within its bounded time (STALL)."""


def _bounded(seconds, call):
    """call() with a deadline on the whole call (see _within); past it the call is left behind and Stalled is raised."""
    box = {}

    def go():
        try:
            box["ok"] = call()
        except Exception as exc:  # noqa: BLE001 - handed to the caller
            box["exc"] = exc

    worker = threading.Thread(target=go, daemon=True)
    worker.start()
    worker.join(max(0.1, seconds))
    if worker.is_alive():
        raise Stalled(f"no answer within {int(seconds)} s")
    if "exc" in box:
        raise box["exc"]
    return box["ok"]


def call_seconds(win):
    a, b = win["audio"]
    return min(CALL_MAX_S, CALL_BASE_S + (b - a) / float(win.get("tempo", 1.0)))


def window_budget(win):
    return min(WINDOW_CAP_S, 3 * call_seconds(win))


def _probe_one(name, ask, clock):
    started = clock()
    try:
        _within(PROBE_TIMEOUT_S + 10, ask, name)
        return {"model": name, "answered": True, "said": "", "seconds": round(clock() - started, 1)}
    except Exception as exc:  # noqa: BLE001 - what the gateway said is the evidence
        said = getattr(exc, "said", "") or f"{type(exc).__name__}: {str(exc)[:160]}"
        code = getattr(exc, "code", None)
        # Only a refusal the gateway states (an HTTP error) says the model is down.  A one-line request that times out
        # says the gateway is slow (2026-11-14 16:41Z: 72-333 s for one word, 1-28 s thirteen minutes later): that is
        # the stall rule's business, not a reason to stop asking.
        refused = isinstance(code, int) and code >= 400
        return {"model": name, "answered": not refused, "http_status": code if isinstance(code, int) else None,
                "said": said, "seconds": round(clock() - started, 1)}


def probe(state, name, *, outdir, cheapest=None, ask=_probe_generate, clock=time.time):
    """PROBE: the first time a model fails in a run, one one-line request to it and one to the gateway's cheapest model
    (the channel's request (a relay says why a model is down), and then asking again and again
    is no use).  Asked once per model per run; the other windows wait for the same answer.  Returns
      {"down": False}            the model answers a one-line request (or is only slow): retried as before;
      {"down": True, "said": …}  the gateway refuses it: not asked again until the wait (WAIT_DOWN_S) is over;
      {"gateway_down": True}     it refuses the cheapest model too: no model of the gateway is asked until then.
    Both answers are written to OUTDIR/PROBE_LOG (what the gateway said, masked by the client)."""
    with state["lock"]:
        probes = state.setdefault("probes", {})
        entry = probes.get(name)
        if entry is None:
            entry = probes[name] = {"done": threading.Event()}
            mine = True
        else:
            mine = False
    if not mine:
        entry["done"].wait(4 * PROBE_TIMEOUT_S)
        return entry.get("verdict", {"down": False})
    try:
        target = _probe_one(name, ask, clock)
        verdict = {"down": not target["answered"], "said": target["said"], "asked": [target]}
        if not target["answered"] and cheapest and cheapest != name:
            gateway = _probe_one(cheapest, ask, clock)
            verdict["asked"].append(gateway)
            verdict["gateway_down"] = not gateway["answered"]
            if verdict["gateway_down"] and gateway["said"]:
                verdict["said"] = f"{target['said']}; {cheapest}: {gateway['said']}"
        verdict["at"] = clock()
        with state["lock"]:
            seen = _read(outdir / PROBE_LOG) or []
            (outdir / PROBE_LOG).write_text(json.dumps([*seen, verdict], ensure_ascii=False, indent=1),
                                               encoding="utf-8")
            if verdict["down"]:
                until = clock() + WAIT_DOWN_S
                state["exhausted"][name] = max(state["exhausted"].get(name, 0.0), until)
                if verdict.get("gateway_down"):
                    state["gateway_down"] = max(state.get("gateway_down", 0.0), until)
        entry["verdict"] = verdict
        return verdict
    finally:
        entry["done"].set()


def excerpt(win, cut, audio_dir):
    """The window's audio, cut atomically (window_excerpt.py: a reader never meets a half-written file); an empty cut
    raises EmptyExcerpt."""
    return window_excerpt.excerpt(win, cut, audio_dir, tempo=float(win.get("tempo", 1.0)))


def prompt_for(win, prompt_tpl):
    tempo = float(win.get("tempo", 1.0))
    lead = (win["core"][0] - win["audio"][0]) / tempo
    tail = (win["audio"][1] - win["core"][1]) / tempo
    prompt = prompt_tpl.replace("{lead}", f"{lead:.1f}").replace("{tail}", f"{tail:.1f}")
    # a window that carries its subtitle (game_sound.py: who said this line) hands it to the prompt; no other window
    # has `text`, so their prompts (and the keys of their stored records) are what they were
    return prompt.replace("{text}", win["text"]) if "text" in win else prompt


def key_for(audio, tempo, model_name, slug, prompt):
    payload = {"audio": [round(float(x), 3) for x in audio], "tempo": float(tempo), "model": model_name,
               "slug": slug, "prompt": prompt}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _read(dest):
    return json.loads(dest.read_text(encoding="utf-8")) if dest.exists() else None


def excerpt_seconds(win):
    a, b = win["audio"]
    return (b - a) / float(win.get("tempo", 1.0))


def reusable(dest, win, model, prompt):
    """True only for an OK record of the same call (see the module docstring) whose receipt does not say the audio was
    not consumed (AUDIO)."""
    prev = _read(dest)
    if prev is None or prev.get("status") != "OK":
        return False
    want = key_for(win["audio"], win.get("tempo", 1.0), model["name"], model["slug"], prompt)
    if prev.get("key") is not None:
        return prev["key"] == want and heard(dest, prev)
    legacy = key_for(prev["audio"], prev["tempo"], prev["model"], prev["slug"], prompt)
    return legacy == want and heard(dest, prev)


def _request_prompt_text(request: dict) -> str:
    texts = [part["text"] for content in request.get("contents") or [] if isinstance(content, dict)
             for part in content.get("parts") or [] if isinstance(part, dict) and isinstance(part.get("text"), str)]
    if texts:
        return "".join(texts)
    inp = request.get("input")
    if isinstance(inp, str):
        return inp
    if isinstance(inp, list):
        return "".join(part["text"] for item in inp if isinstance(item, dict)
                       for part in item.get("content") or []
                       if isinstance(part, dict) and part.get("type") in ("input_text", "text") and isinstance(part.get("text"), str))
    msgs = request.get("messages")
    if isinstance(msgs, list):
        parts: list[str] = []
        for msg in msgs:
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                parts.extend(
                    item["text"]
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
                )
        if parts:
            return "".join(parts)
    return ""


def heard(dest, rec):
    """Whether the kept receipt of a record's call leaves it heard: not when it shows the audio not consumed (a record
    without a receipt, or with an agy one that has no audio count, stays as it was)."""
    stem = dest.parent / "audio" / f"{rec['win']}.{hashlib.sha256(str(rec['model']).encode()).hexdigest()[:12]}"
    receipt = _read(stem.with_name(stem.name + ".receipt.json"))
    if receipt is None:
        return True
    request = _read(stem.with_name(stem.name + ".request.json")) or {}
    text = _request_prompt_text(request) if isinstance(request, dict) else ""
    return pfc.receipt_audio_check(receipt, seconds=excerpt_seconds(rec), prompt_text=text)["verdict"] != pfc.NOT_CONSUMED


def model_wait_until(outdir, model, now):
    """Latest retry_at of this model's QUOTA records that is still in the future (0 when none)."""
    latest = 0.0
    for p in outdir.glob(f"*.{model['slug']}.json"):
        rec = _read(p)
        if (rec and rec.get("status") == "QUOTA" and rec.get("model") == model["name"]
                and float(rec.get("retry_at", 0)) > now):
            latest = max(latest, float(rec["retry_at"]))
    return latest


def recent_refusals(outdir, model, now):
    """How many times in a row this model answered 429 within the last hour (the longest such chain on record)."""
    longest = 0
    for p in outdir.glob(f"*.{model['slug']}.json"):
        rec = _read(p)
        if (rec and rec.get("status") == "QUOTA" and str(rec.get("error", "")).startswith("429")
                and rec.get("model") == model["name"] and now - 3600 <= float(rec.get("refused_at", 0)) <= now):
            longest = max(longest, int(rec.get("refusals", 1)))
    return longest


def quota_wait_s(refusals):
    """How long to wait after a 429 that names no Retry-After.  A rate limit clears within a minute, an exhausted
    daily quota does not, and the reply does not say which: the first refusal waits FIRST_QUOTA_WAIT_S and every
    further one in a row multiplies the wait by five, up to DEFAULT_QUOTA_WAIT_S."""
    return min(DEFAULT_QUOTA_WAIT_S, FIRST_QUOTA_WAIT_S * 5 ** min(refusals, 6))


def _kind(exc, seconds=None, stall_after_s=None):
    """The kind (provider_failure_class) of a failed call: its status, how long it ran, and what it said."""
    if isinstance(exc, WindowOpen):
        return exc.window["kind"]
    http = getattr(exc, "code", None) if isinstance(getattr(exc, "code", None), int) else getattr(exc, "http_status", None)
    extra = {} if stall_after_s is None else {"stall_after_s": stall_after_s}
    return pfc.classify_failure(http if isinstance(http, int) else None, seconds, False, (),
                                f"{type(exc).__name__}: {exc} {getattr(exc, 'said', '')}", **extra)


def _is_quota(exc):
    return _kind(exc) == pfc.QUOTA


class _MissingAudioError(RuntimeError):
    """HTTP 200 payload that reports an error (e.g. a relay stripped inline audio/mpeg): never accept as empty lines."""

    def __init__(self, detail):
        super().__init__(f"missing-audio error payload: {detail}")
        self.code = 503


def _refused(exc):
    """The account or the route refuses this model (not routed, no balance, no credential): asking again cannot help."""
    code = getattr(exc, "code", None)
    kind = _kind(exc)
    return isinstance(code, int) and (kind in (pfc.BALANCE, pfc.OTHER) or (kind == pfc.UPSTREAM_BUSY and code == 503))


def _balance_refused(text):
    """The gateway says the account refuses (provider_failure_class BALANCE: spent balance, spend limit, no permission): that
    rule (record the window, wait) stands; anything else a probe hears is a route that does not serve the model now."""
    return pfc.classify_text(text) == pfc.BALANCE


def one(job, *, outdir, prompt_tpl, state, clock=time.time, **how):
    """One window heard by one level.  A level with one model is asked as `_ask` asks; see LEVELS for several."""
    win, model = job
    names = [model["name"], *model.get("then", [])]
    if len(names) == 1:
        return _ask(job, outdir=outdir, prompt_tpl=prompt_tpl, state=state, clock=clock, **how)
    slug = model["slug"]
    dest, down = outdir / f"{win['win']}.{slug}.json", outdir / ".unavailable"
    prompt = prompt_for(win, prompt_tpl)
    if any(reusable(dest, win, {"name": name, "slug": slug}, prompt) for name in names):
        return dest.name, "reused"
    tried, waiting, last = [], None, None
    for name in names:
        with state["lock"]:
            until = float((_read(down) or {}).get(name, 0))
        if until > clock():
            tried.append({"model": name, "status": "UNAVAILABLE", "error": "refused earlier, not asked"})
            continue
        status = _ask((win, {"name": name, "slug": slug}), outdir=outdir, prompt_tpl=prompt_tpl, state=state,
                      clock=clock, refusable=True, **how)[1]
        if status not in ("ERROR", "UNAVAILABLE", "QUOTA", "quota_wait", "STALL"):
            return dest.name, status        # answered, or not to be asked at all (reuse only, dispatch unknown)
        last = _read(dest)
        if last["status"] == "OK":          # an older good answer of this window was kept (_write_quota): it stays
            return dest.name, status
        tried.append({k: last[k] for k in ("model", "status", "error", "http_status") if k in last})
        if last["status"] == "QUOTA" and (waiting is None or last["retry_at"] < waiting["retry_at"]):
            waiting = last
        if last["status"] == "UNAVAILABLE":
            with state["lock"]:
                down.write_text(json.dumps({**(_read(down) or {}), name: clock() + UNAVAILABLE_S}), encoding="utf-8")
    record = waiting or last or {
        "win": win["win"], "model": names[0], "slug": slug, "tempo": float(win.get("tempo", 1.0)),
        "audio": win["audio"], "core": win["core"], "status": "UNAVAILABLE", "lines": [], "error": ""}
    if waiting is None:
        record["status"] = "UNAVAILABLE" if all(t["status"] == "UNAVAILABLE" for t in tried) else "ERROR"
    dest.write_text(json.dumps({**record, "tried": tried}, ensure_ascii=False, indent=1), encoding="utf-8")
    return dest.name, record["status"]


def _ask(job, *, outdir, prompt_tpl, state, generate=_cpa_generate, clock=time.time, reuse_only=False, max_attempts=3,
         refusable=False, probe_ask=None, cheapest=None):
    """state: {"exhausted": {model name: retry_at}, "lock": Lock}, shared by the jobs of one run.  `refusable`: the
    level has other models, so a refusal (_refused) is recorded as UNAVAILABLE at once instead of being asked again.
    `probe_ask` (one-line request) and `cheapest` (model name): PROBE; without `probe_ask` nothing is probed."""
    win, model = job
    slug = model["slug"]
    dest = outdir / f"{win['win']}.{slug}.json"
    prompt = prompt_for(win, prompt_tpl)
    if reusable(dest, win, model, prompt):
        return dest.name, "reused"
    if reuse_only:
        return dest.name, "missing"
    now = clock()
    pend = not refusable and max_attempts != 1        # a one-model level waits (PENDING) for its own model
    tempo = float(win.get("tempo", 1.0))
    key = key_for(win["audio"], tempo, model["name"], slug, prompt)
    prev = _read(dest)
    pending = prev if pend and prev and prev.get("status") == "PENDING" and prev.get("key") == key else None
    if pending and float(pending.get("retry_at", 0)) > now:
        return dest.name, "pending_wait"
    with state["lock"]:
        exhausted_until = max(state["exhausted"].get(model["name"], 0.0), state.get("gateway_down", 0.0))
        down_until = float(state.get("down", {}).get(model["name"], 0.0)) if pend else 0.0
    skip = down_until > now           # PENDING for this run: an earlier window of it got no answer from the model
    if exhausted_until <= now:
        exhausted_until = model_wait_until(outdir, model, now)
    if exhausted_until > now and not skip:
        if prev is None or prev.get("status") != "OK":
            _write_quota(dest, win, model, prompt, retry_at=exhausted_until, retry_after=None, note="skipped: waiting")
        return dest.name, "quota_wait"
    record = {"win": win["win"], "model": model["name"], "slug": slug, "tempo": tempo, "audio": win["audio"],
              "core": win["core"], "key": key, "status": "ERROR", "lines": [], "error": ""}
    marker = None
    if max_attempts == 1:
        # SSH can disconnect after dispatch. A repeated script must not buy an
        # unaccounted second observation while the first outcome is unknown.
        member = "." + hashlib.sha256(model["name"].encode()).hexdigest()[:8] if refusable else ""
        marker = outdir / f".{win['win']}.{slug}{member}.dispatched"
        try:
            with marker.open('x', encoding='utf-8') as stream:
                stream.write(key)
        except FileExistsError:
            return dest.name, "dispatch_unknown"
    deadline, tried, stalls, bound = clock() + window_budget(win), [], 0, {"s": STALL_AFTER_S}

    def hear(name):
        """One bounded call of `name`; parsed lines, or the exception."""
        seconds = bound["s"] = min(call_seconds(win), deadline - clock())
        timed = ({"timeout": seconds, "audio_seconds": excerpt_seconds(win), "route_salt": state.get("route_salt")}
                 if generate is _cpa_generate else {})
        text = _bounded(seconds, lambda: generate(prompt, name, win["mp3"], **timed))
        # Keep even a malformed provider response for the agent and its receipt (the last try's).
        (outdir / f"{win['win']}.{slug}.raw.txt").write_text(text, encoding="utf-8")
        start = text.find("{")
        if start < 0:
            raise ValueError("LISTEN_JSON_MISSING")
        parsed = json.loads(text[start:text.rfind("}") + 1])
        if not isinstance(parsed, dict):
            raise ValueError("LISTEN_JSON_NOT_OBJECT")
        if parsed.get("error"):
            raise _MissingAudioError(str(parsed["error"])[:200])
        if not isinstance(parsed.get("lines"), list):
            raise ValueError("LISTEN_LINES_MISSING")
        return parsed["lines"]

    def failed(name, exc, started):
        seconds = clock() - started
        # no answer: cut off by us, or a failure only when the call's bound ran out (the client's own timeout)
        stalled = isinstance(exc, Stalled) or _kind(exc, seconds, min(STALL_AFTER_S, 0.9 * bound["s"])) == pfc.STALL
        error = f"{type(exc).__name__}: {str(exc)[:300]}"
        tried.append({"model": name, "status": "STALL" if stalled else "ERROR", "error": error,
                      "seconds": round(seconds, 1)})
        return stalled, error

    if skip:
        tried.append({"model": model["name"], "status": "STALL", "seconds": 0,
                      "error": "not asked: the model gave no answer to an earlier window of this run"})
        record.update(status="STALL", error=tried[-1]["error"], attempts=0)
    for attempt in range(1, (0 if skip else max_attempts) + 1):
        if attempt > 1 and deadline - clock() < MIN_CALL_S:
            break
        started = clock()
        try:
            record.update(status="OK", lines=hear(model["name"]), attempts=attempt)
            break
        except Exception as exc:  # noqa: BLE001 - recorded as evidence
            if _is_quota(exc):
                retry_after = getattr(exc, "retry_after_seconds", None)
                refused = recent_refusals(outdir, model, clock())
                retry_at = clock() + (int(retry_after) if retry_after else quota_wait_s(refused))
                with state["lock"]:
                    state["exhausted"][model["name"]] = max(state["exhausted"].get(model["name"], 0.0), retry_at)
                _write_quota(dest, win, model, prompt, retry_at=retry_at, retry_after=retry_after,
                             note=f"429 on attempt {attempt}", refused_at=clock(), refusals=refused + 1)
                return _refusal_settled(marker, dest.name)
            stalled, error = failed(model["name"], exc, started)
            record.update(error=error, attempts=attempt)
            code = "" if isinstance(exc, WindowOpen) else pfc.definite_refusal_code((), f"{error} {getattr(exc, 'said', '')}")
            if _kind(exc) == pfc.BALANCE and (isinstance(exc, WindowOpen) or code):
                # The gateway says the account refuses (insufficient_user_quota, spend limit, no permission): asking again
                # cannot help.  The channel's window is recorded for every later call on the host (2026-12-05: 444 repeats
                # of a 403 in one hour), and the window waits for it (QUOTA) without a probe or another call.  A bare 403
                # that names no refusal is not known to be one: it is asked again and ends 待听 (test_reuse_cache).
                until = exc.window["until"] if isinstance(exc, WindowOpen) else pfc.open_window(
                    pfc.channel_key("cpa", model["name"]), pfc.BALANCE, code=code)
                with state["lock"]:
                    state["exhausted"][model["name"]] = max(state["exhausted"].get(model["name"], 0.0), until)
                if refusable:
                    record.update(status="UNAVAILABLE", http_status=getattr(exc, "code", None))
                    break
                _write_quota(dest, win, model, prompt, retry_at=until, retry_after=None,
                             note=f"balance refused on attempt {attempt}: {error[:120]} {str(getattr(exc, 'said', ''))[:160]}".rstrip(),
                             http_status=getattr(exc, "code", 403))
                return _refusal_settled(marker, dest.name)
            if refusable and _refused(exc):
                record.update(status="UNAVAILABLE", http_status=exc.code)
                break
            if stalled:
                # STALL (2026-11-14: empty replies after six minutes; 2026-12-05: a gateway retried upstream errors for
                # minutes and answered nothing).  A level with other models asks the next one (as a refusal); a level
                # with one model asks once more at once, then the window is PENDING.
                record.update(status="STALL")
                if refusable:
                    with state["lock"]:
                        state["exhausted"][model["name"]] = max(state["exhausted"].get(model["name"], 0.0),
                                                                clock() + STALLED_S)
                    record.update(status="UNAVAILABLE", error=error + f" (no answer in {int(clock() - started)} s)")
                    break
                stalls += 1
                if stalls >= 2 or max_attempts == 1:
                    break
                continue
            record.update(status="ERROR")
            verdict = (probe(state, model["name"], outdir=outdir, cheapest=cheapest, ask=probe_ask, clock=clock)
                       if probe_ask is not None else {"down": False})
            if verdict["down"]:
                # a one-line request to the model fails too (PROBE): not asked again for a while
                until = clock() + WAIT_DOWN_S
                why = f"gateway said: {verdict.get('said') or 'no answer to a one-line request'}"
                if pend and not _balance_refused(f"{why} {error} {getattr(exc, 'said', '')}"):
                    # not a quota or an exhausted balance (a 503 overload, empty answers): PENDING on the same model,
                    # asked again after its backoff, not a QUOTA wait (the probe's wait is lifted for this model)
                    with state["lock"]:
                        state["exhausted"].pop(model["name"], None)
                    record.update(error=error + f" ({why})")
                    break
                with state["lock"]:
                    state["exhausted"][model["name"]] = max(state["exhausted"].get(model["name"], 0.0), until)
                if refusable:
                    record.update(status="UNAVAILABLE", error=error + f" ({why})")
                    break
                _write_quota(dest, win, model, prompt, retry_at=until, retry_after=None,
                             note=f"{why} on attempt {attempt}")
                return dest.name, "QUOTA"
            if max_attempts != 1:
                time.sleep(max(0.0, min(45 * attempt, deadline - clock() - MIN_CALL_S)))  # transient errors: short backoff
    _unheard_settled(marker, record, tried)
    if pending:
        tried = [*pending.get("tried", []), *tried]
    if tried:
        record["tried"] = tried
    if pend and record["status"] in ("STALL", "ERROR"):
        rounds = int((pending or {}).get("pending_rounds", 0)) + (not skip)
        since = float((pending or {}).get("pending_since", now))
        if pending:           # kept on the final record too: how long this window waited, for the report
            record.update(pending_since=since, pending_rounds=rounds)
        if clock() - since < PENDING_TOTAL_S:
            wait = down_until if skip else max(clock() + PENDING_BACKOFF_S[min(rounds, len(PENDING_BACKOFF_S)) - 1],
                                               state.get("gateway_down", 0.0))
            retry_at = min(wait, since + PENDING_TOTAL_S)
            record.update(status="PENDING", retry_at=retry_at, pending_since=since, pending_rounds=rounds,
                          listen_pending=LISTEN_PENDING)
            if not skip:      # the run's later windows of this model are PENDING without a call
                with state["lock"]:
                    state.setdefault("down", {})[model["name"]] = max(state.setdefault("down", {}).get(
                        model["name"], 0.0), retry_at)
    if record["status"] in ("STALL", "ERROR"):
        record["listen_missing"] = LISTEN_MISSING
    dest.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return dest.name, record["status"]


def _unheard_settled(marker, record, tried):
    """An answer without the audio (AUDIO) is a known outcome, not an unknown dispatch: a one-attempt call's marker is
    released, so a later run asks again."""
    if marker is not None and record["status"] != "OK" and any(pfc.AUDIO_NOT_CONSUMED in t["error"] for t in tried):
        marker.unlink(missing_ok=True)


def _refusal_settled(marker, name):
    """A refusal by quota (429) or a spent balance is a definite answer, not an unknown dispatch: a one-attempt call's
    marker is released, so a later run asks again once the window (retry_at) has passed (step3_refused.py is the agent's side)."""
    if marker is not None:
        marker.unlink(missing_ok=True)
    return name, "QUOTA"


def _write_quota(dest, win, model, prompt, *, retry_at, retry_after, note, refused_at=None, refusals=None, http_status=429):
    prev = _read(dest)
    if prev is not None and prev.get("status") == "OK":
        return   # never overwrite a good answer with a quota note
    record = {"win": win["win"], "model": model["name"], "slug": model["slug"],
              "tempo": float(win.get("tempo", 1.0)), "audio": win["audio"], "core": win["core"],
              "key": key_for(win["audio"], win.get("tempo", 1.0), model["name"], model["slug"], prompt),
              "status": "QUOTA", "http_status": http_status, "retry_after_seconds": retry_after,
              "retry_at": retry_at, "lines": [], "error": note}
    if refusals is not None:       # a real refusal (not a skipped window): when, and the how-many-th in a row
        record.update(refused_at=refused_at, refusals=refusals)
    dest.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")


def _write_empty_excerpt(outdir, win, model, prompt, exc):
    """The window's audio cut came out empty: an ERROR record for this model, no call (a good record of the same call stays)."""
    dest = outdir / f"{win['win']}.{model['slug']}.json"
    if reusable(dest, win, model, prompt):
        return dest.name, "reused"
    record = {"win": win["win"], "model": model["name"], "slug": model["slug"], "tempo": float(win.get("tempo", 1.0)),
              "audio": win["audio"], "core": win["core"],
              "key": key_for(win["audio"], win.get("tempo", 1.0), model["name"], model["slug"], prompt),
              "status": "ERROR", "reason_code": exc.reason_code, "lines": [], "error": f"{exc.reason_code}: {exc}",
              "listen_missing": LISTEN_MISSING}
    dest.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return dest.name, "ERROR"


def run(windows, models, cut, outdir, prompt_tpl, *, excerpt_fn=excerpt, generate=_cpa_generate,
        clock=time.time, reuse_only=False, workers=16, max_attempts=3, probe_ask=None, cheapest=None, route_salt=None):
    if probe_ask is None and generate is _cpa_generate:     # the production call is probed through the same gateway
        probe_ask, cheapest = _probe_generate, cheapest or probe_model_name()
    audio_dir = outdir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    outdir.mkdir(parents=True, exist_ok=True)
    jobs, no_audio = [], []
    for win in windows:
        if not reuse_only:
            try:
                win["mp3"] = str(excerpt_fn(win, cut, audio_dir))
            except window_excerpt.EmptyExcerpt as exc:     # this window is an ERROR for every model; the pass goes on
                no_audio += [_write_empty_excerpt(outdir, win, model, prompt_for(win, prompt_tpl), exc) for model in models]
                continue
        for model in models:
            jobs.append((win, model))
    state = {"exhausted": {}, "lock": threading.Lock(), "route_salt": route_salt}    # no salt, no route recorded (cpa_text.py --route-salt)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(jobs)))) as pool:
        results = list(pool.map(lambda job: one(job, outdir=outdir, prompt_tpl=prompt_tpl, state=state,
                                                generate=generate, clock=clock, reuse_only=reuse_only,
                                                max_attempts=max_attempts, probe_ask=probe_ask,
                                                cheapest=cheapest), jobs))
    results = no_audio + results
    for name, status in results:
        print(name, status, flush=True)
    # every <win>.<slug>.json the clip's passes wrote (all.json holds the clip's records; the caller picks its own)
    paths = [p for p in sorted(outdir.glob("*.json")) if p.name != "all.json" and not p.name.startswith(".")]
    collected = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    strays = [p.name for p, r in zip(paths, collected) if not isinstance(r, dict)]
    if strays:      # not a listening record: the caller would read it as one
        raise SystemExit(f"LISTEN_STRAY_FILES: {', '.join(strays)} in {outdir} are not listening records")
    (outdir / "all.json").write_text(json.dumps(collected, ensure_ascii=False, indent=1), encoding="utf-8")
    counts: dict[str, int] = {}
    for _, status in results:
        counts[status] = counts.get(status, 0) + 1
    print("LISTEN_DONE", len(jobs), "records", len(collected), json.dumps(counts, ensure_ascii=False), flush=True)
    return results


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    salts = [a.split("=", 1)[1] for a in argv[1:] if a.startswith("--route-salt=")]
    if salts and not salts[0]:
        raise SystemExit("--route-salt must not be empty")
    reuse_only = "--reuse-only" in argv
    max_attempts = 1 if "--one-attempt" in argv else 3
    windows_path, cut, outdir, prompt_path, models_path = (Path(a) for a in args[:5])
    windows = json.loads(windows_path.read_text(encoding="utf-8"))
    models = json.loads(models_path.read_text(encoding="utf-8"))
    prompt_tpl = prompt_path.read_text(encoding="utf-8")
    run(windows, models, cut, outdir, prompt_tpl, reuse_only=reuse_only, max_attempts=max_attempts,
        route_salt=salts[0] if salts else None)
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main(sys.argv))
