"""Default native Gemini transport. CPA owns credential selection and retries.

The switch is read at dispatch, defaults on, and accepts an explicit ``0`` opt-out.
Callers retain their model/provider/cache identity; transport evidence is separate.
No Google key, OAuth file, management endpoint or attribution file is read here.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import mimetypes
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence, cast
import urllib.error
import urllib.parse
import urllib.request
import uuid

from src.autoslice import provider_failure_class as pfc
from src.autoslice.base_default import DEFAULT_BASE_ENV, PRODUCTION_BASE, default_base

from .base.cpa_gemini_client import JsonValue as JsonValue, JsonObject as JsonObject, JsonMap as JsonMap


ENABLE_ENV = "AUTOSLICE_CPA_GEMINI_ENABLED"
UNKNOWN = "UNKNOWN"
MAX_REQUEST_BYTES = 20_000_000
MAX_RESPONSE_BYTES = 8_000_000


def enabled(environment: Mapping[str, str] | None = None) -> bool:
    return (os.environ if environment is None else environment).get(ENABLE_ENV, "1") == "1"


def wire_model(model: str) -> str:
    """Translate spelling only. Never upgrade a different model generation.  A Flash or Hydrogen name with a thinking
    level is sent as the plain name plus thinkingLevel (model_thinking); a Carbon name with a level is a
    model id of its own at CPA and is sent as it is."""
    display = re.fullmatch(
        r"Gemini (\d+(?:\.\d+)?) (Flash|Hydrogen)(?: \((High|Medium|Low)\))?", model, re.IGNORECASE
    )
    value = (f"gemini-{display[1]}-{display[2].lower()}" if display else model)
    if re.fullmatch(r'gemini-[0-9.]+-(?:flash|hydrogen)(?:-(?:high|medium|low))?', value, re.IGNORECASE):
        value = value.lower()
    value = re.sub(r'^(gemini-[0-9.]+-(?:flash|hydrogen))-(?:high|medium|low)$', r'\1', value)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("CPA_GEMINI_MODEL_INVALID")
    return value


def model_thinking(model: str) -> dict[str, str]:
    match = re.fullmatch(r"Gemini \d+(?:\.\d+)? (?:Flash|Hydrogen) \((High|Medium|Low)\)", model, re.IGNORECASE)
    slug = re.fullmatch(r'gemini-[0-9.]+-(?:flash|hydrogen)-(high|medium|low)', model, re.IGNORECASE)
    if match is not None:
        return {"thinkingLevel": match[1].upper()}
    if slug is not None:
        return {"thinkingLevel": slug[1].upper()}
    return {}


def file_part(path: Path, mime_type: str | None = None) -> tuple[bytes, str]:
    """Read one bounded regular input, rejecting mutation during acquisition."""
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_REQUEST_BYTES * 3 // 4:
            raise ValueError("CPA_GEMINI_INLINE_INPUT_INVALID_OR_TOO_LARGE")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            data = handle.read(MAX_REQUEST_BYTES * 3 // 4 + 1)
        after = os.fstat(descriptor)
        current = path.stat(follow_symlinks=False)
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(before, key) != getattr(after, key) or
               getattr(after, key) != getattr(current, key) for key in fields):
            raise ValueError("CPA_GEMINI_INPUT_DRIFT")
    finally:
        os.close(descriptor)
    mime = mime_type or mimetypes.guess_type(path.name)[0]
    if not mime:
        raise ValueError("CPA_GEMINI_MIME_REQUIRED")
    return data, mime


@dataclass(frozen=True)
class Completion:
    text: str
    payload: JsonMap
    receipt: JsonMap


class CpaGeminiError(RuntimeError):
    def __init__(self, code: int | None, reason_code: str, retry_after_seconds: int | None = None,
                 said: str = "", receipt: JsonMap | None = None):
        super().__init__(reason_code + (f" ({said})" if said else ""))
        self.code = code
        self.reason_code = reason_code
        self.retry_after_seconds = retry_after_seconds
        self.said = said
        self.receipt = receipt      # the ledger row of a call that was answered but not taken (AUDIO_NOT_CONSUMED)


def _said(raw: bytes, key: str) -> str:
    """What the gateway said about a refusal ("model_unavailable: 暂无可用服务…"), so a caller can tell a model that is
    down from one that is slow.  The key and every long token-like string are masked: an upstream error may echo
    credential material, which is why the raw text itself is never kept."""
    text = raw.decode("utf-8", "replace")
    try:
        decoded = json.loads(text)
        error = decoded.get("error", decoded) if isinstance(decoded, dict) else decoded
        if isinstance(error, dict):
            text = " ".join(str(error[k]) for k in ("code", "type", "status", "message") if error.get(k))
    except ValueError:
        pass
    if key:
        text = text.replace(key, "***")
    text = re.sub(r"[A-Za-z0-9_\-+/=]{24,}", "***", text)
    return re.sub(r"\s+", " ", text).strip()[:240]


def _dir_writable_for_user(path: Path) -> bool:
    """Return True when `path` (or its nearest existing ancestor) is a writable directory for the current user."""
    cur = path
    while True:
        try:
            st = os.stat(cur)
        except OSError:
            parent = cur.parent
            if parent == cur:
                return False
            cur = parent
            continue
        return stat.S_ISDIR(st.st_mode) and os.access(cur, os.W_OK | os.X_OK)


def _private_temp_state_root(env: Mapping[str, str]) -> Path:
    base_tmp = Path(env.get("TMPDIR") or tempfile.gettempdir())
    root = base_tmp / f"autoslice-state-{os.geteuid()}"
    try:
        st = os.lstat(root)
    except FileNotFoundError:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        return root
    if (
        stat.S_ISLNK(st.st_mode)
        or not stat.S_ISDIR(st.st_mode)
        or st.st_uid != os.geteuid()
        or (stat.S_IMODE(st.st_mode) & 0o077) != 0
    ):
        raise PermissionError(f"CPA_GEMINI_TEMP_STATE_UNSAFE: {root}")
    return root


def _resolve_ledger_path(env: Mapping[str, str]) -> Path:
    """Resolve the Gemini ledger path.

    Explicit `AUTOSLICE_CPA_GEMINI_LEDGER`, `AUTOSLICE_BASE`, and `AUTOSLICE_DEFAULT_BASE` are always honored
    strictly (fail-closed if unwritable). Only when none of those are configured and the implicit `/opt/bilive`
    production base is unwritable for a non-root user does the ledger fall back to a writable user state directory.
    """
    explicit_ledger = env.get("AUTOSLICE_CPA_GEMINI_LEDGER", "").strip()
    if explicit_ledger:
        return Path(explicit_ledger)
    explicit_base = env.get("AUTOSLICE_BASE", "").strip()
    if explicit_base:
        return Path(explicit_base) / "state/cpa-gemini/requests.jsonl"
    explicit_default = env.get(DEFAULT_BASE_ENV, "").strip()
    if explicit_default:
        return Path(explicit_default) / "state/cpa-gemini/requests.jsonl"
    base_dir = default_base()
    candidate = Path(base_dir) / "state/cpa-gemini/requests.jsonl"
    if base_dir != PRODUCTION_BASE or os.geteuid() == 0 or _dir_writable_for_user(candidate.parent):
        return candidate
    xdg_state = env.get("XDG_STATE_HOME", "").strip()
    if xdg_state and Path(xdg_state).is_absolute():
        xdg_ledger = Path(xdg_state) / "autoslice/state/cpa-gemini/requests.jsonl"
        if _dir_writable_for_user(xdg_ledger.parent):
            return xdg_ledger
    home_raw = env.get("HOME", "").strip() or os.environ.get("HOME", "").strip()
    if home_raw and Path(home_raw).is_absolute():
        home_ledger = Path(home_raw) / ".local/state/autoslice/state/cpa-gemini/requests.jsonl"
        if _dir_writable_for_user(home_ledger.parent):
            return home_ledger
    return _private_temp_state_root(env) / "state/cpa-gemini/requests.jsonl"


def _append(path: Path, row: JsonMap) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("CPA_GEMINI_LEDGER_INVALID")
        data = (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode()
        if os.write(descriptor, data) != len(data):
            raise OSError("CPA_GEMINI_LEDGER_SHORT_WRITE")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _text(payload: JsonMap) -> str:
    candidates = payload.get("candidates") or []
    if not candidates or not isinstance(candidates, list) or not isinstance(candidates[0], dict):
        raise CpaGeminiError(200, "CPA_GEMINI_EMPTY_RESPONSE")
    content = candidates[0].get('content')
    if not isinstance(content, dict) or not isinstance(content.get('parts'), list):
        raise CpaGeminiError(200, 'CPA_GEMINI_EMPTY_RESPONSE')
    parts = cast(list[JsonValue], content['parts'])
    texts: list[str] = []
    for part in parts:
        if isinstance(part, dict):
            text = part.get('text')
            if isinstance(text, str) and not part.get('thought'):
                texts.append(text)
    result = ''.join(texts)
    if not result.strip():
        raise CpaGeminiError(200, "CPA_GEMINI_EMPTY_RESPONSE")
    return result


def _audio_sent(body: JsonMap) -> tuple[bool, str]:
    """Whether a request carries audio (an audio/ or video/ inline part), and its text parts joined."""
    sent, texts = False, []
    for content in cast(list[Any], body.get("contents") or []):
        for part in (content.get("parts") or []) if isinstance(content, dict) else []:
            if not isinstance(part, dict):
                continue
            if isinstance(part.get("text"), str):
                texts.append(part["text"])
            inline = part.get("inline_data") or part.get("inlineData")
            if isinstance(inline, dict) and str(inline.get("mime_type") or inline.get("mimeType") or "").startswith(
                    ("audio/", "video/")):
                sent = True
    return sent, "".join(texts)


def _audio_taken(row: JsonObject, body: JsonMap, usage: object, seconds: float | None) -> None:
    """A request with audio is answered only when the receipt shows the audio consumed (provider_failure_class
    gemini_audio_check; 12-12 the relay pool answered without it): else the row's status is AUDIO_NOT_CONSUMED."""
    sent, prompt_text = _audio_sent(body)
    if not sent:
        return
    modalities = pfc.prompt_modalities(usage)
    if modalities is not None:
        row["prompt_tokens_by_modality"] = cast(JsonObject, modalities)
    check = pfc.gemini_audio_check(usage, seconds=seconds, prompt_text=prompt_text, modalities=modalities)
    row["audio_check"] = cast(JsonObject, check)
    if check["verdict"] != pfc.CONSUMED:
        row["status"] = pfc.AUDIO_NOT_CONSUMED


def _attribute(row: JsonObject, headers: Any, tiers: Mapping[str, str], salt: str | None) -> None:
    """What the row records of the account that answered: its billing tier, and with a per-clip `salt` its pfc.route_tag.  The
    account segment and the trace id that holds it are read in process and written nowhere (44-models.md)."""
    tier = pfc.route_tier(headers, tiers)
    if tier is not None:
        row['key_tier'] = tier
    if salt is not None:
        row['route_tag'] = pfc.route_tag(salt, headers)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        raise CpaGeminiError(code, 'CPA_GEMINI_REDIRECT_REJECTED')


def _open(request: urllib.request.Request, *, timeout: float) -> Any:
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def generate_native(*, model: str, body: JsonMap, purpose: str,
                    timeout_seconds: float = 180,
                    environment: Mapping[str, str] | None = None,
                    opener: Callable[..., Any] | None = None,
                    audio_seconds: float | None = None, route_salt: str | None = None) -> Completion:
    """One CPA POST, with durable pre-dispatch and terminal cost records.

    Unknown accounting remains unknown, including failed/ambiguous requests.
    The answering account is recorded as `key_tier` and, when the caller gives the clip's `route_salt` (as the text path does),
    its salted `route_tag`; never the raw account segment or the trace id.  It is the final credential selected by CPA, not all
    its internal attempts. No client rotation, cooldown, paid gate or retry is performed.
    A request that carries audio (`audio_seconds` of it, when the caller knows) is answered only when the receipt shows
    the audio consumed; otherwise the row is AUDIO_NOT_CONSUMED and CpaGeminiError(200, AUDIO_NOT_CONSUMED) carries it.
    """
    env = os.environ if environment is None else environment
    if not enabled(env):
        raise ValueError("CPA_GEMINI_SWITCH_DISABLED")
    if pfc.is_cpa_key_missing(env):
        raise ValueError("CPA_GEMINI_KEY_MISSING")
    gem_base = env.get("GEMINI_BASE_URL", "").strip().rstrip("/")
    gem_key = env.get("GEMINI_API_KEY", "").strip()
    if gem_base or gem_key:
        base = gem_base or pfc.OFFICIAL_GOOGLE_GEMINI_BASE
        key = gem_key or env.get("CPA_API_KEY", "").strip()
    else:
        base, key, _cred_src = pfc.resolve_api_credentials(env)
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("CPA_GEMINI_BASE_URL_INVALID")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("CPA_GEMINI_TIMEOUT_INVALID")
    if not key:
        raise ValueError("CPA_GEMINI_KEY_MISSING")
    actual_model = wire_model(model)
    tiers = json.loads(env.get("AUTOSLICE_CPA_GEMINI_AUTH_TIERS", "{}"))
    if not isinstance(tiers, dict) or any(not isinstance(index, str) or
            tier not in {"subscription", "free", "paid"} for index, tier in tiers.items()):
        raise ValueError("CPA_GEMINI_AUTH_TIERS_INVALID")
    request_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if len(request_bytes) > MAX_REQUEST_BYTES:
        raise ValueError("CPA_GEMINI_REQUEST_TOO_LARGE")
    resolved = pfc.resolve_slot_endpoint(
        actual_model,
        "listening",
        base_url=base,
        api_key=key,
        environ={**env, "CPA_PROTOCOL": "gemini_native"},
        user_agent="Mozilla/5.0 autoslice-cpa-gemini",
    )
    request = urllib.request.Request(resolved.url, data=request_bytes, headers=resolved.headers)
    ledger = _resolve_ledger_path(env)
    row: JsonObject = {"schema_version": "cpa-gemini-attempt.v1", "request_id": uuid.uuid4().hex,
        "recorded_at": datetime.now(timezone.utc).isoformat(), "purpose": purpose,
        "identity_model": model, "wire_model": actual_model, "transport": "cpa_gemini_native",
        "request_sha256": hashlib.sha256(request_bytes).hexdigest(), "request_bytes": len(request_bytes),
        "key_tier": UNKNOWN, "cost_usd": UNKNOWN,
        "upstream_attempts": UNKNOWN, "status": "DISPATCH_RESERVED"}
    _append(ledger, row)  # Persistence failure must prevent unaccounted spend.
    started = time.monotonic()
    payload: JsonMap = {}
    result = ""
    try:
        with (opener or _open)(request, timeout=timeout_seconds) as response:
            row["http_status"] = getattr(response, "status", 200)
            _attribute(row, response.headers, tiers, route_salt)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("CPA_GEMINI_RESPONSE_TOO_LARGE")
            decoded = json.loads(raw)
            if not isinstance(decoded, dict):
                raise ValueError("CPA_GEMINI_RESPONSE_INVALID")
            payload = decoded
            row["response_sha256"] = hashlib.sha256(raw).hexdigest()
            usage = payload.get('usageMetadata')
            row["usage"] = {name: value for name, value in (usage if isinstance(usage, dict) else {}).items()
                            if isinstance(value, int) and not isinstance(value, bool)}
            row["response_model"] = payload.get("modelVersion", UNKNOWN)
            result = _text(payload)
            row['text_sha256'] = hashlib.sha256(result.encode('utf-8')).hexdigest()
            row["status"] = "RESPONDED"
            _audio_taken(row, body, usage, audio_seconds)
    except urllib.error.HTTPError as exc:
        _attribute(row, exc.headers or {}, tiers, route_salt)
        retry = exc.headers.get("Retry-After", "") if exc.headers else ""
        delay = int(retry) if retry.isdigit() else None
        try:
            said = _said(exc.read(4096), key)
        except Exception:      # noqa: BLE001 - an unreadable error body leaves only the status
            said = ""
        row.update(status="HTTP_ERROR", http_status=exc.code, retry_after_seconds=delay, said=said)
        # No raw error text (upstream errors may contain credential material): only _said's masked summary.
        raise CpaGeminiError(exc.code, "CPA_GEMINI_HTTP_ERROR", delay, said) from None
    except BaseException as exc:
        row.update(status="FAILED_OR_AMBIGUOUS", error_type=type(exc).__name__)
        raise
    finally:
        row["elapsed_seconds"] = round(time.monotonic() - started, 3)
        _append(ledger, row)
    if row["status"] == pfc.AUDIO_NOT_CONSUMED:
        check = cast(JsonMap, row["audio_check"])
        said = (f"{check.get('basis')} audio count {check.get('heard')} for {check.get('seconds')} s sent, at least "
                f"{check.get('need')} needed" if check["verdict"] == pfc.NOT_CONSUMED else
                "the receipt has no audio count (no promptTokensDetails) and the seconds sent were not given")
        raise CpaGeminiError(200, pfc.AUDIO_NOT_CONSUMED, said="answered without the audio: " + said, receipt=row)
    return Completion(result, payload, row)


def generate(*, prompt: str, model: str, purpose: str,
             inline_parts: Sequence[tuple[bytes, str]] = (),
             generation_config: JsonMap | None = None,
             timeout_seconds: float = 180, **kwargs: Any) -> Completion:
    return generate_native(model=model, purpose=purpose, body=inline_body(prompt=prompt, model=model,
        inline_parts=inline_parts, generation_config=generation_config), timeout_seconds=timeout_seconds, **kwargs)


def inline_body(*, prompt: str, model: str, inline_parts: Sequence[tuple[bytes, str]],
                generation_config: JsonMap | None = None) -> JsonObject:
    parts: list[JsonValue] = [{"text": prompt}]
    for data, mime in inline_parts:
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}})
    config: JsonObject = dict(generation_config or {})
    thinking = model_thinking(model)
    if thinking and "thinkingConfig" not in config:
        config["thinkingConfig"] = JsonObject(thinking)
    return {'contents': [{'parts': parts}], 'generationConfig': config}


def generate_files(*, prompt: str, model: str, purpose: str, files: Sequence[Path],
                   timeout_seconds: float = 180, response_mime_type: str | None = "application/json",
                   response_schema: JsonMap | None = None, audio_seconds: float | None = None,
                   route_salt: str | None = None) -> Completion:
    config: JsonObject = {"maxOutputTokens": 65536}
    if response_mime_type:
        config["responseMimeType"] = response_mime_type
    if response_schema:
        config["responseJsonSchema"] = dict(response_schema)
    body = files_body(prompt=prompt, model=model, files=files, generation_config=config)
    return generate_native(model=model, purpose=purpose, body=body, timeout_seconds=timeout_seconds,
                           audio_seconds=audio_seconds, route_salt=route_salt)


def files_body(*, prompt: str, model: str, files: Sequence[Path],
               generation_config: JsonMap | None = None) -> JsonObject:
    """Faithful file-tool rendering: content is attached, output is returned."""
    rendered = prompt + ('\n\nTransport instructions: all listed input files are supplied below in order. '
        'Use only these attached bytes. You have no file tools. Return the requested output file content '
        'directly in your response, without claiming to open or write local files.\n')
    parts: list[JsonValue] = [{'text': rendered}]
    for path in files:
        if path.suffix.lower() in {'.txt', '.srt', '.lrc', '.md', '.json', '.jsonl'}:
            data, _ = file_part(path, 'text/plain')
            parts.append({'text': data.decode('utf-8')})
        else:
            data, mime = file_part(path)
            parts.append({'inline_data': {'mime_type': mime, 'data': base64.b64encode(data).decode('ascii')}})
    config: JsonObject = dict(generation_config) if generation_config is not None else {
        'maxOutputTokens': 65536, 'responseMimeType': 'application/json'}
    thinking = model_thinking(model)
    if thinking and 'thinkingConfig' not in config:
        config['thinkingConfig'] = JsonObject(thinking)
    return {'contents': [{'parts': parts}], 'generationConfig': config}


