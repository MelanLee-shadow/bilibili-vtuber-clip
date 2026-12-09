"""One client for the whole ``AGY -> Gemini`` witness chain.

the channel's request。

Before this module seven call sites each re-derived "where is agy", "did the
call fail and how", and "which Gemini key may I use next".  Coverage was
wildly uneven: two sites (``agy_frame_witness``/``visual_song_discovery``) had
no Gemini leg at all and simply died wherever AGY was missing, while four
hardcoded an absolute ``agy``.

The second standing ruling this module encodes is 维护者's repeated instruction
not to install AGY on wsl (that host holds the Gemini keys instead).  **AGY
absence is therefore a supported deployment shape, not an incident**: every
leg here degrades to Gemini rather than raising, and the receipt says
``AGY_BINARY_ABSENT`` so operators do not go hunting for a broken AGY that was
never meant to exist on that box.

What is deliberately NOT unified: each call site keeps its own prompt, its own
answer schema, and its own key-ladder *policy knobs*.  Two different rulings
are live at once —

* 2009-11-29 (entity/LRC lanes): a pure-quota free-chain round may be repeated
  back-to-back inside one run until the >=3 strike policy is satisfiable.
* 2009-11-30 (foreign-span lane): a fully-429 free chain is deterministic
  exhaustion, so the paid backup fires in the SAME round.

Collapsing those into one shape would silently rewrite a production policy, so
``run_gemini_key_ladder`` takes them as parameters instead.  Key ORDER never
varies: AGY subscription -> free keys 1..3 -> policy-gated paid backup.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import numbers
import os
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from src.autoslice import cpa_gemini_client
from src.autoslice.structured_output import current_contract, gemini_format, format_retry_call, contract_receipt
from src.autoslice.provider_slots import provider_wait_for_call, runtime_provider_slot

# AGY CLI display names are a separate namespace from Gemini REST model IDs.
# Keep caller effort and explicit overrides; one default family serves every
# ordinary AGY lane instead of independent stale per-caller version strings.
DEFAULT_AGY_FLASH_HIGH = "Gemini 3.8 Flash (High)"
DEFAULT_AGY_FLASH_LOW = "Gemini 3.8 Flash (Low)"

# --------------------------------------------------------------------------
# 1. Binary resolution
# --------------------------------------------------------------------------

# Both historical names stay accepted so no deployment env has to change.
# ``AGY_BIN`` is the majority spelling; ``AUTOSLICE_AGY_BIN`` came from the
# visual-song lane.
LOCAL_AGY_ENV_ALIASES: tuple[str, ...] = ("AGY_BIN", "AUTOSLICE_AGY_BIN")
LOCAL_AGY_HOME_RELATIVE = ".local/bin/agy"

# The SSH lanes run agy on the free host, where the production install really
# does live under root's home.  It is a REMOTE path, so it never had anything
# to do with whether the local box (wsl/mac) has agy — but it still belongs
# behind one env-overridable name instead of four string literals.
REMOTE_AGY_ENV = "AGY_REMOTE_BIN"
REMOTE_AGY_DEFAULT = "agy"


def local_agy_default() -> str:
    """Best-guess local agy path. Never an absolute ``/root/...`` literal."""

    return str(Path.home() / LOCAL_AGY_HOME_RELATIVE)


def resolve_local_agy_binary(
    explicit: str | os.PathLike[str] | None = None,
    *,
    env_names: Sequence[str] = LOCAL_AGY_ENV_ALIASES,
) -> str:
    """Resolve the local agy binary: explicit -> env aliases -> home -> PATH.

    Always returns a string.  A path that does not exist is a perfectly normal
    answer (see the module docstring): the caller runs it, gets
    ``FileNotFoundError``, and ``classify_agy_launch_error`` turns that into
    ``AGY_BINARY_ABSENT`` so the Gemini leg takes over.
    """

    if explicit:
        return str(explicit)
    for name in env_names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    home_candidate = local_agy_default()
    if Path(home_candidate).is_file():
        return home_candidate
    return shutil.which("agy") or home_candidate


def resolve_local_agy_executable(
    explicit: str | os.PathLike[str] | None = None,
    *,
    env_names: Sequence[str] = LOCAL_AGY_ENV_ALIASES,
) -> str:
    """``resolve_local_agy_binary`` plus a PATH lookup for bare names."""

    binary = resolve_local_agy_binary(explicit, env_names=env_names)
    return shutil.which(binary) or binary


def local_agy_available(
    explicit: str | os.PathLike[str] | None = None,
    *,
    env_names: Sequence[str] = LOCAL_AGY_ENV_ALIASES,
    require_executable: bool = False,
) -> bool:
    """True when a local agy binary is present.

    Presence is ``is_file()`` by default — the same test every pre-existing
    call site used, and the one the suite's non-executable ``fake_agy``
    fixtures rely on.  Callers that genuinely need the exec bit opt in.
    """

    resolved = resolve_local_agy_executable(explicit, env_names=env_names)
    if not Path(resolved).is_file():
        return False
    return os.access(resolved, os.X_OK) if require_executable else True


def resolve_remote_agy_binary() -> str:
    """Remote (free-host) agy path, env-overridable via ``AGY_REMOTE_BIN``."""

    return os.environ.get(REMOTE_AGY_ENV, "").strip() or REMOTE_AGY_DEFAULT


# --------------------------------------------------------------------------
# 2. AGY failure classification
# --------------------------------------------------------------------------

AGY_BINARY_ABSENT = "AGY_BINARY_ABSENT"
AGY_SUBPROCESS_ERROR = "AGY_SUBPROCESS_ERROR"
AGY_TIMEOUT = "AGY_TIMEOUT"
AGY_QUOTA_EXHAUSTED = "AGY_QUOTA_EXHAUSTED"

# An explicit, account-wide quota sentence.  Deliberately narrow: a bare "429"
# in a log line is a transient rate limit, not an exhausted subscription.
EXPLICIT_AGY_QUOTA_RX = re.compile(
    r"\b(?:individual\s+)?quota\s+(?:(?:has\s+been|is)\s+)?"
    r"(?:reached|exhausted|exceeded)\b",
    re.IGNORECASE,
)


# POSIX shells report "command not found" as 127.  On the SSH lanes that is
# exactly the remote-side twin of a local FileNotFoundError: agy is not
# installed on that host, which is a supported shape, not an incident.
REMOTE_AGY_NOT_FOUND_RC = 127


def classify_remote_agy_rc(rc: int | None) -> str:
    """Classify the ``rc=N`` line an SSH agy job leaves behind."""

    if rc is None:
        return AGY_TIMEOUT
    if rc == REMOTE_AGY_NOT_FOUND_RC:
        return AGY_BINARY_ABSENT
    return f"AGY_FAILED_RC_{rc}"


def parse_remote_rc_line(rc_line: str) -> int | None:
    """``"rc=127"`` -> 127; anything unparseable -> None."""

    match = re.fullmatch(r"\s*rc=(-?\d+)\s*", str(rc_line or ""))
    return int(match.group(1)) if match else None


def classify_agy_failure(returncode: int, stdout: str, stderr: str) -> str:
    """Granular non-zero classification (entity-lane semantics)."""

    diagnostic = f"{stdout}\n{stderr}".casefold()
    if EXPLICIT_AGY_QUOTA_RX.search(diagnostic):
        return AGY_QUOTA_EXHAUSTED
    if any(marker in diagnostic for marker in ("timeout", "timed out")):
        return AGY_TIMEOUT
    if any(marker in diagnostic for marker in ("429", "rate limit", "too many requests")):
        return "AGY_RATE_LIMITED"
    if re.search(r"\b5[0-9]{2}\b", diagnostic):
        return "AGY_SERVER_ERROR"
    return f"AGY_FAILED_RC_{returncode}"


# --------------------------------------------------------------------------
# 3. Gemini keys, failure classes and the shared ladder
# --------------------------------------------------------------------------

FREE_KEY_ENV_NAMES: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GEMINI_API_KEY_2",
    "GEMINI_API_KEY_3",
)


def classify_gemini_failure(exc: BaseException) -> str:
    """Bounded structural category for one failed Gemini attempt."""

    if isinstance(exc, GeminiRequestConfigError):
        return "GEMINI_API_REQUEST_CONFIG_ERROR"
    status = getattr(exc, "code", None)
    if status == 429:
        return "GEMINI_API_QUOTA_EXHAUSTED"
    if isinstance(status, int) and 500 <= status <= 599:
        return "GEMINI_API_SERVER_ERROR"
    if status in {401, 403}:
        return "GEMINI_API_AUTH_FAILED"
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) or isinstance(
        getattr(exc, "reason", None), TimeoutError
    ):
        return "GEMINI_API_TIMEOUT"
    if isinstance(exc, (json.JSONDecodeError, ValueError)):
        return "GEMINI_API_INVALID_OUTPUT"
    return "GEMINI_API_REQUEST_FAILED"


@dataclass
class LadderOutcome:
    """What the ladder accepted (if anything) plus its accounting proof."""

    observed: Any = None
    accepted_key_tier: str | None = None
    accepted_key_ordinal: int | None = None
    configured_key_count: int = 0
    paid_policy_stamp: Mapping[str, Any] | None = None
    paid_gate_reason: str | None = None
    last_attempt_round: int = 1

    @property
    def accepted(self) -> bool:
        return self.accepted_key_tier is not None


# --------------------------------------------------------------------------
# 4. Direct Gemini generateContent (the leg AGY-less hosts actually run on)
# --------------------------------------------------------------------------

GEMINI_API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
GEMINI_REQUEST_MAX_BYTES = 20_000_000
GEMINI_VISION_MODEL_DEFAULT = "gemini-3.6-flash"

# These are exact REST model IDs.  Keep this table small and explicit: an
# unknown model may be a future provider addition with different generation
# controls, so optional knobs must fail closed instead of being guessed from a
# prefix such as ``gemini-3``.
GEMINI_THINKING_LEVELS: dict[str, frozenset[str]] = {
    "gemini-3-flash-preview": frozenset({"MINIMAL", "LOW", "MEDIUM", "HIGH"}),
    "gemini-3.5-flash": frozenset({"MINIMAL", "LOW", "MEDIUM", "HIGH"}),
    "gemini-3.6-flash": frozenset({"MINIMAL", "LOW", "MEDIUM", "HIGH"}),
    "gemini-3.7-flash": frozenset({"LOW", "MEDIUM", "HIGH"}),
    "gemini-3.8-flash": frozenset({"LOW", "MEDIUM", "HIGH"}),
    "gemini-3-pro-preview": frozenset({"LOW", "HIGH"}),
    "gemini-3.1-pro-preview": frozenset({"LOW", "MEDIUM", "HIGH"}),
}
GEMINI_LEGACY_THINKING_BUDGET_MODELS = frozenset(
    {"gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite"}
)
_GENERATION_CONFIG_KEYS = frozenset({"thinkingBudget", "thinkingLevel"})


class GeminiRequestConfigError(ValueError):
    """A request parameter combination rejected before contacting Gemini."""


def _validate_temperature(model: str, temperature: float | None) -> float | None:
    if temperature is None:
        return None
    if isinstance(temperature, bool) or not isinstance(temperature, numbers.Real):
        raise GeminiRequestConfigError(
            "temperature must be a finite number when explicitly configured"
        )
    value = float(temperature)
    if not math.isfinite(value):
        raise GeminiRequestConfigError(
            "temperature must be a finite number when explicitly configured"
        )
    model_name = model.strip() if isinstance(model, str) else model
    if model_name not in GEMINI_LEGACY_THINKING_BUDGET_MODELS:
        raise GeminiRequestConfigError(
            f"temperature is not permitted by the project Gemini generation "
            f"compatibility policy for model {model!r}; omit custom sampling for "
            "known Gemini 3 models and unknown models"
        )
    return value


def _build_thinking_config(
    model: str, thinking: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    if thinking is None:
        return None
    if not isinstance(thinking, Mapping):
        raise GeminiRequestConfigError("thinking must be a mapping of REST camelCase fields")
    if not thinking:
        return None

    keys = set(thinking)
    unknown = keys - _GENERATION_CONFIG_KEYS
    if unknown:
        rendered = ", ".join(sorted(map(str, unknown)))
        raise GeminiRequestConfigError(
            "unsupported thinking field(s): "
            f"{rendered}; use REST camelCase thinkingBudget/thinkingLevel"
        )
    if keys == _GENERATION_CONFIG_KEYS:
        raise GeminiRequestConfigError(
            "thinkingBudget and thinkingLevel are mutually exclusive"
        )

    model_name = model.strip() if isinstance(model, str) else model
    if "thinkingBudget" in keys:
        if model_name not in GEMINI_LEGACY_THINKING_BUDGET_MODELS:
            if model_name in GEMINI_THINKING_LEVELS:
                raise GeminiRequestConfigError(
                    f"thinkingBudget is not permitted by the project Gemini "
                    f"generation compatibility policy for level model {model!r}; "
                    "use SONG_GEMINI_API_THINKING_LEVEL or thinkingLevel"
                )
            raise GeminiRequestConfigError(
                f"thinkingBudget is unsupported for unknown model {model!r}"
            )
        value = thinking["thinkingBudget"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise GeminiRequestConfigError("thinkingBudget must be an integer, not bool")
        if value < -1:
            raise GeminiRequestConfigError("thinkingBudget must be -1 or a non-negative integer")
        return {"thinkingBudget": value}

    if model_name not in GEMINI_THINKING_LEVELS:
        if model_name in GEMINI_LEGACY_THINKING_BUDGET_MODELS:
            raise GeminiRequestConfigError(
                f"thinkingLevel is unsupported for legacy budget model {model!r}"
            )
        raise GeminiRequestConfigError(
            f"thinkingLevel is unsupported for unknown model {model!r}"
        )
    value = thinking["thinkingLevel"]
    if not isinstance(value, str):
        raise GeminiRequestConfigError("thinkingLevel must be a string enum value")
    canonical = value.strip().upper()
    if canonical not in GEMINI_THINKING_LEVELS[model_name]:
        allowed = ", ".join(sorted(GEMINI_THINKING_LEVELS[model_name]))
        raise GeminiRequestConfigError(
            f"thinkingLevel {value!r} is unsupported for model {model!r}; "
            f"allowed values: {allowed}"
        )
    return {"thinkingLevel": canonical}


def build_generation_config(
    *,
    model: str,
    temperature: float | None = None,
    max_output_tokens: int = 65_536,
    response_mime_type: str | None = "application/json",
    thinking: Mapping[str, Any] | None = None,
    response_schema: Mapping[str, Any] | None = None,
    json_mode: bool | None = None,
) -> dict[str, Any]:
    """Build a REST ``generationConfig`` with model-aware optional fields.

    The shared client deliberately accepts the existing ``thinking`` mapping
    seam, but validates its REST camelCase keys and emits no sampling field by
    default.  Validation runs before request construction/network I/O.
    """

    if not isinstance(model, str) or not model.strip():
        raise GeminiRequestConfigError("model must be a non-empty string")
    temperature_value = _validate_temperature(model, temperature)
    thinking_config = _build_thinking_config(model, thinking)
    generation_config: dict[str, Any] = {"maxOutputTokens": max_output_tokens}
    if temperature_value is not None:
        generation_config["temperature"] = temperature_value
    if response_mime_type:
        generation_config["responseMimeType"] = response_mime_type
    generation_config.update(gemini_format(response_schema,
        json_mode=response_mime_type == 'application/json' if json_mode is None else json_mode))
    if thinking_config is not None:
        generation_config["thinkingConfig"] = thinking_config
    return generation_config


def _response_text(payload: object) -> str:
    candidates = payload.get("candidates") if isinstance(payload, dict) else None
    candidate = candidates[0] if isinstance(candidates, list) and candidates else None
    content = candidate.get("content") if isinstance(candidate, dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ""
    return "".join(
        str(part.get("text") or "") for part in parts if isinstance(part, dict)
    )


def generate_content(
    *,
    prompt: str,
    key: str,
    model: str,
    inline_data: bytes | None = None,
    mime_type: str = "image/jpeg",
    inline_parts: Sequence[tuple[bytes, str]] | None = None,
    response_mime_type: str | None = "application/json",
    temperature: float | None = None,
    max_output_tokens: int = 65_536,
    thinking: Mapping[str, Any] | None = None,
    timeout_seconds: int = 180,
    max_request_bytes: int = GEMINI_REQUEST_MAX_BYTES,
    degrade_on_400: bool = False,
    response_schema: Mapping[str, Any] | None = None,
    json_mode: bool | None = None,
    response_validator: Callable[[str], object] | None = None,
) -> str:
    """One inline-payload Gemini request; the key lives only in the header.

    Handles audio (``audio/mpeg``) and vision (``image/jpeg``) identically —
    the only difference is the declared mime type.  ``degrade_on_400`` remains
    as a compatibility argument for callers, but HTTP 400 is always propagated
    after the single unchanged request; silently dropping thinking controls can
    change the evidence produced by a lane.
    """

    payloads: list[tuple[bytes, str]] = list(inline_parts or [])
    if inline_data is not None:
        payloads.insert(0, (inline_data, mime_type))
    parts: list[dict[str, Any]] = [{"text": prompt}]
    parts.extend(
        {
            "inline_data": {
                "mime_type": part_mime,
                "data": base64.b64encode(part_bytes).decode("ascii"),
            }
        }
        for part_bytes, part_mime in payloads
    )
    generation_config = build_generation_config(
        model=model,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        response_mime_type=response_mime_type,
        thinking=thinking,
        response_schema=response_schema,
        json_mode=json_mode,
    )
    body: dict[str, Any] = {
        "contents": [{"parts": parts}],
        "generationConfig": generation_config,
    }
    observation_input_sha256 = hashlib.sha256(json.dumps({
        'model': model, 'prompt': prompt,
        'parts': [(hashlib.sha256(data).hexdigest(), mime) for data, mime in payloads]},
        sort_keys=True).encode()).hexdigest()
    physical_attempt = 0

    def post(request_body: Mapping[str, Any]) -> object:
        nonlocal physical_attempt
        physical_attempt += 1
        request_bytes = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
        if len(request_bytes) > max_request_bytes:
            raise RuntimeError("GEMINI_API_REQUEST_TOO_LARGE")
        if cpa_gemini_client.enabled():
            import time
            started, cpa_status = time.monotonic(), 'TRANSPORT_ERROR'
            try:
                completion = cpa_gemini_client.generate_native(
                    model=model, body=request_body, purpose="generate_content",
                    timeout_seconds=timeout_seconds)
                cpa_status = completion.receipt['http_status']
                return completion.payload
            except Exception as exc:
                cpa_status = getattr(exc, 'code', cpa_status)
                raise
            finally:
                if any(part_mime.startswith('audio/') for _, part_mime in payloads):
                    from src.autoslice.cpa_runtime import record_cpa_event
                    fields = {'provider': 'gemini_api', 'model': model,
                        'transport': 'cpa_gemini_native', 'status': cpa_status,
                        'observation_input_sha256': observation_input_sha256,
                        'format_attempt': physical_attempt, 'elapsed_seconds': round(time.monotonic() - started, 3)}
                    record_cpa_event('audio_model_request', fields)
                    record_cpa_event('audio_http_attempt', fields)
        request = urllib.request.Request(
            GEMINI_API_URL.format(model=urllib.parse.quote(model, safe="")),
            data=request_bytes,
            headers={"content-type": "application/json", "x-goog-api-key": key},
        )
        transport_timeout = min(600, max(30, int(timeout_seconds)))
        with runtime_provider_slot(
            timeout_seconds=provider_wait_for_call(transport_timeout),
            provider='gemini', modality=('audio_video' if any(mime.startswith('video/') for _, mime in payloads)
                else 'audio' if any(mime.startswith('audio/') for _, mime in payloads)
                else 'vision' if payloads else 'text'),
        ):
            import time
            started, status = time.monotonic(), 'TRANSPORT_ERROR'
            try:
                with urllib.request.urlopen(request, timeout=transport_timeout) as response:
                    status = getattr(response,'status',200)
                    return json.load(response)
            except Exception as exc:
                status = getattr(exc,'code',status)
                raise
            finally:
                if any(part_mime.startswith('audio/') for _,part_mime in payloads):
                    from src.autoslice.cpa_runtime import record_cpa_event
                    fields = {'provider':'gemini_api','model':model,'status':status,
                              'observation_input_sha256': observation_input_sha256,
                              'format_attempt': physical_attempt,
                              'elapsed_seconds':round(time.monotonic()-started,3)}
                    record_cpa_event('audio_model_request',fields)
                    record_cpa_event('audio_http_attempt',fields)

    def send(actual_prompt):
        request_body = {**body, 'contents': [{'parts': [{'text': actual_prompt}, *parts[1:]]}]}
        return _response_text(post(request_body))
    from src.autoslice.cpa_runtime import record_cpa_event
    receipt = contract_receipt(current_contract(response_schema,
        json_mode=response_mime_type == 'application/json' if json_mode is None else json_mode))
    return format_retry_call(prompt, send, validate=response_validator,
        exhausted_error=True,
        record=lambda attempt_receipt: record_cpa_event('audio_format_attempt' if any(
            part_mime.startswith('audio/') for _, part_mime in payloads) else 'vision_format_attempt',
            {'provider': 'gemini_api', 'model': model, 'observation_input_sha256': observation_input_sha256,
             **attempt_receipt, **receipt}))
