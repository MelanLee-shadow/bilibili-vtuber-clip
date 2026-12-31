"""Which kind a provider failure is, from its preserved text: quota, service, rejected or unknown.

Split out of provider_failure so the lane classifies a failed call the same way without loading the LLM client;
provider_failure re-exports the names for its existing importers.

Also the one definition of a call outcome for the model-calling clients (cpa_text, listen_windows, pick_frame, agy_cli):
`classify_failure` / `classify_text` give OK, STALL, QUOTA, BALANCE, UPSTREAM_BUSY, FILTERED or OTHER, and a refusal that
will not lift at once (BALANCE, a definite QUOTA) is recorded as a channel WINDOW on disk (`open_window`) that every later
call on the host reads (`window_until`) instead of asking again (02:00: one hour, 444 repeats of a 403).  Whether a
call consumed the audio it was sent is decided here too, from the provider's receipt (`gemini_audio_check`, `asr_audio_check`;
AUDIO_NOT_CONSUMED is a STALL).  This module imports only the standard library: the media-host tools upload it next to themselves."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import urllib.parse
import weakref
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, cast

if TYPE_CHECKING:
    from typing import Literal, TypeAlias

# The bridge (scripts/llm_via_cpa.sh) emits one of these per attempt; the legacy
# curl surface (`curl: (22) The requested URL returned error: 503`) is still
# produced by older deployments and by curl itself, so both are parsed.
_BRIDGE_STATUS_RX = re.compile(r"\bhttp=(\d{3})\b")

_CURL_STATUS_RX = re.compile(r"returned error:\s*(\d{3})\b")

_GENERIC_STATUS_RX = re.compile(r"\bHTTP(?:\s+Error)?[ =:]+(\d{3})\b")

# a CLI's diagnostic names a refusal by its bare number ("403 Forbidden", "error 429"): only the three that mean "the account
# or its quota", never a number that may be a count or a port
_BARE_STATUS_RX = re.compile(r"(?<![\d.:])\b(402|403|429)\b(?![\d.])")

_QUOTA_MARKERS = (
    "usage_limit_reached",
    "usage limit has been reached",
    "resource_exhausted",
    "insufficient_quota",
    "insufficient_user_quota",
    "credit_balance_exhausted",
    "organization_spend_limit_exceeded",
    "billing_hard_limit_reached",
    "quota exceeded",
    "individual quota reached",
    "too many requests",
    "rate limit",
)

_SERVICE_MARKERS = (
    "timed out",
    "timeout",
    "empty completion",
    "connection reset",
    "connection refused",
    "could not resolve host",
    "auth_unavailable",
    "no auth available",







    "group_capability_unavailable",
    "当前分组不支持",
    "current group does not support",
)

# A definite quota or balance refusal by its upstream error code (cpa_model_ladder re-exports it).
QUOTA_REFUSAL_CODES = frozenset({
    "organization_spend_limit_exceeded",
    "insufficient_quota",
    "insufficient_user_quota",
    "credit_balance_exhausted",
    "billing_hard_limit_reached",
    "usage_limit_reached",
})

QUOTA = "quota"

SERVICE = "service"

REJECTED = "rejected"

UNKNOWN = "unknown"


def provider_failure_status_codes(text: str) -> list[int]:
    """Every HTTP status observed in a preserved provider-failure text."""

    if not text:
        return []
    codes: set[int] = set()
    for pattern in (_BRIDGE_STATUS_RX, _CURL_STATUS_RX, _GENERIC_STATUS_RX):
        for match in pattern.finditer(text):
            code = int(match.group(1))
            if 100 <= code <= 599:
                codes.add(code)
    return sorted(codes)


def classify_provider_failure(text: str) -> str:
    """Label a preserved provider-failure text as quota / service / rejected.

 Precedence is quota > service > rejected: a cascade that hit even one
 quota signal must read as "wait for the window / rotate the key" rather
 than "the request itself is wrong", because the later 4xx in such a
 cascade is usually the fallback leg refusing what the exhausted primary
 would have served. That is exactly the shape (all ChatGPT
 OAuth credentials ``usage_limit_reached`` → traffic falls through to the
 secondary leg → ``group_capability_unavailable`` 400).

 补测（free 直打 CPA）修正了那条级联里 400 的读法：
 ``group_capability_unavailable`` **不是**次级 leg 的拒绝，而是上游 sudocode
 的分组路由抽签（频道主裁定 #8：一组带 gpt-image 能力、一组带 gpt-5.6-sol
 能力）。同一个请求原样重发就可能落到对的分组：单次失败率 ~15–17%，与
 payload 大小无关（0B 失败而 2000B 成功）、与模型无关。所以它现在归
 **service**（等/重试）而不是 ``rejected``——桥接脚本已按瞬时故障退避重试，
 分类必须一致，否则上层看到 ``class=rejected`` 会把一次抽签失败读成"请求本
 身写错了"。precedence 不变：级联里只要出现配额信号仍然是 quota。
 """

    if not text:
        return UNKNOWN
    lowered = text.lower()
    codes = set(provider_failure_status_codes(text))
    if 429 in codes or any(marker in lowered for marker in _QUOTA_MARKERS):
        return QUOTA
    if (
        any(500 <= code <= 599 for code in codes)
        or 408 in codes
        or any(marker in lowered for marker in _SERVICE_MARKERS)
    ):
        return SERVICE
    if any(400 <= code <= 499 for code in codes):
        return REJECTED
    return UNKNOWN


# ----- one call outcome, one definition  ---------------------------------------------------------------------
# The kind of a finished call, whatever client made it.  QUOTA ("quota", above) is the kind of a limit that lifts by itself;
# BALANCE is an account that refuses (spent balance or spend limit, no permission): asking again cannot help until it is
# put right or its window ends.  STALL is no answer within the bounded time, UPSTREAM_BUSY a gateway or upstream that
# is overloaded or down, FILTERED an answer the provider held back (empty or content_filter), OTHER the request's own fault.
OK = "ok"
STALL = "stall"
BALANCE = "balance"
UPSTREAM_BUSY = "upstream_busy"
FILTERED = "filtered"
OTHER = "other"
KINDS = (OK, STALL, QUOTA, BALANCE, UPSTREAM_BUSY, FILTERED, OTHER)
# kinds that mean "the channel gives nothing now, later it may": a step that ends on one of them waits (suspend.py)
WAITING_KINDS = (STALL, QUOTA, BALANCE, UPSTREAM_BUSY)

STALL_AFTER_S = 120.0          # no text after this long is no answer, whatever status the gateway ended with
WAIT_LIMIT_S = 86400.0         # one live day: how long a channel's silence is waited out (a clip suspended, a window 待听) before the gap is recorded
DURATION_EDGES_S = (10.0, STALL_AFTER_S)

BALANCE_CODES = frozenset({
    "organization_spend_limit_exceeded", "insufficient_quota", "insufficient_user_quota", "credit_balance_exhausted",
    "billing_hard_limit_reached", "out_of_credit", "permission_denied", "permission_error",
})
QUOTA_CODES = frozenset({
    "usage_limit_reached", "resource_exhausted", "rate_limit_error", "rate_limit_exceeded", "too_many_requests",
})
BUSY_CODES = frozenset({
    "unavailable", "server_is_overloaded", "service_unavailable_error", "upstream_overloaded", "overloaded_error",
    "group_capability_unavailable", "auth_unavailable", "model_error", "server_error", "deadline_exceeded",
})
FILTER_CODES = frozenset({"content_filter", "prohibited_content"})
# what a failure says in words when it carries no code: the quota phrases are the ones _QUOTA_MARKERS holds
_BALANCE_PHRASES = ("额度不足", "余额不足", "monthly spend", "spending cap", "spend limit", "not logged in", "authentication failed", "authentication required",
                    "unauthorized", "oauth token expired", "antigravity-oauth-token")
_BUSY_PHRASES = ("当前分组不支持", "current group does not support", "no auth available", "connection reset",
                 "connection refused", "could not resolve host", "empty completion")
_TIMEOUT_PHRASES = ("timed out", "timeout", "no answer within", "deadline exceeded")


def duration_bucket(seconds: float | None) -> str:
    """lt10s / lt120s / ge120s: the three durations a gateway's outcomes fall into (a quick refusal, a normal call, a call
    that ran past STALL_AFTER_S)."""
    if seconds is None:
        return "lt10s"
    return "lt10s" if seconds < DURATION_EDGES_S[0] else "lt120s" if seconds < DURATION_EDGES_S[1] else "ge120s"


def _has(codes: set[str], low: str, wanted: frozenset[str]) -> bool:
    return bool(codes & wanted) or any(token in low for token in wanted)


def definite_refusal_code(codes: Iterable[str], text: str = "") -> str | None:
    """The upstream code of a definite quota or balance refusal (QUOTA_REFUSAL_CODES) among `codes` or in `text`, else None:
    the refusals that are not asked again and cost no try."""
    low = text.lower()
    for code in (str(c).lower() for c in codes if c):
        if code in QUOTA_REFUSAL_CODES:
            return code
    return next((code for code in sorted(QUOTA_REFUSAL_CODES) if code in low), None)


def classify_failure(http: int | None, seconds: float | None, has_text: bool, codes: Iterable[str] = (), text: str = "",
                     *, stall_after_s: float = STALL_AFTER_S, cut: bool = False) -> str:
    """The kind of one finished call: its HTTP status (None: no response), how long it ran, whether a whole answer text
    arrived, the upstream error-code strings it carried, and any other words it said.  `cut`: some text arrived but the
    answer ended short (a token cap, a stream that stopped): that is neither silence nor a held-back answer.  Precedence: a whole answer is OK
    whatever went wrong on the way; then BALANCE > QUOTA (an exhausted account is the cause the later errors of a cascade
    follow from); then no text after stall_after_s or a timeout is STALL; then UPSTREAM_BUSY; then a held-back answer."""
    low = text.lower()
    codes_l = {str(c).lower() for c in codes if c}
    served = http is None or 200 <= http < 300
    if has_text and served:
        return OK
    if AUDIO_NOT_CONSUMED.lower() in low:     # an answer without the audio it was asked about: no hearing (see below)
        return STALL
    if http in (402, 403) or _has(codes_l, low, BALANCE_CODES) or any(p in low for p in _BALANCE_PHRASES):
        return BALANCE
    if http == 429 or _has(codes_l, low, QUOTA_CODES) or any(m in low for m in _QUOTA_MARKERS):
        return QUOTA
    if _has(codes_l, low, FILTER_CODES):
        return FILTERED
    silent = not cut and ((seconds is not None and seconds >= stall_after_s) or any(p in low for p in _TIMEOUT_PHRASES))
    if silent and (served or http in (408, 499) or http >= 500):
        return STALL
    if (http is not None and (http >= 500 or http == 408)) or _has(codes_l, low, BUSY_CODES) or any(
            p in low for p in (*_SERVICE_MARKERS, *_BUSY_PHRASES)):
        return UPSTREAM_BUSY
    if served:
        return OTHER if codes_l or cut else FILTERED
    return OTHER


def _telling_status(statuses: list[int]) -> int | None:
    for wanted in (402, 403, 429):
        if wanted in statuses:
            return wanted
    return statuses[0] if statuses else None


def classify_text(text: str, *, seconds: float | None = None, has_text: bool = False,
                  stall_after_s: float = STALL_AFTER_S) -> str:
    """classify_failure for a failure only known by what it said (a CLI's diagnostic, an exception's text): the status and
    the codes are read out of the words."""
    statuses = provider_failure_status_codes(text) or [int(n) for n in _BARE_STATUS_RX.findall(text)]
    return classify_failure(_telling_status(statuses), seconds, has_text, (), text, stall_after_s=stall_after_s)


# ----- whether a call consumed the audio it was sent (Gemini /v1beta, OpenAI /chat/completions & /responses) ---------------------
# Relays can drop inline audio and still return 200. Check intake via Gemini AUDIO (~30 tok/s), /responses or /chat/completions
# input/prompt tokens (~20 tok/s), or ASR duration.
AUDIO_NOT_CONSUMED = "AUDIO_NOT_CONSUMED"
CONSUMED, NOT_CONSUMED, UNDETERMINED = "consumed", "not_consumed", "undetermined"
GEMINI_AUDIO_TOKENS_PER_S, RESPONSES_AUDIO_TOKENS_PER_S = 32.0, 20.0
CHAT_AUDIO_TOKENS_PER_S = 20.0
MIN_HEARD_FRACTION, TOTAL_MIN_SECONDS = 0.25, 3.0

if TYPE_CHECKING:
    ProtocolId: TypeAlias = Literal["gemini_native", "openai_chat", "cpa_responses"]
    SlotKind: TypeAlias = Literal["text", "vision", "listening"]
    AuthMode: TypeAlias = Literal["x_goog_api_key", "bearer"]
    JsonScalar: TypeAlias = str | int | float | bool | None
    JsonVal: TypeAlias = JsonScalar | list["JsonVal"] | dict[str, "JsonVal"]
    JsonDict: TypeAlias = dict[str, JsonVal]

OFFICIAL_GOOGLE_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
OFFICIAL_GOOGLE_HOST = "generativelanguage.googleapis.com"
OFFICIAL_OPENAI_BASE = "https://api.openai.com/v1"
RESPONSES_FALLBACK_STATUSES: frozenset[int] = frozenset({404, 405, 501})
_SECRET_ENV_KEYS = ("CPA_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "MAI_API_KEY", "MOSS_API_KEY")
_BEARER_TOKEN_RX = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}")
_GOOG_KEY_RX = re.compile(r"(?i)(x-goog-api-key\s*[:=]\s*|\bkey=)[A-Za-z0-9._\-+/=]{8,}")
_KEY_PREFIX_TOKEN_RX = re.compile(r"\b(?:sk-[A-Za-z0-9._\-]{8,}|AIza[A-Za-z0-9_\-]{12,})")


def redact_secrets(
    text: str,
    *secrets: str,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Scrub explicit secrets, configured API key env vars, and header/key tokens from diagnostic text."""
    if not text:
        return ""
    out = str(text)
    env = os.environ if environ is None else environ
    candidates: set[str] = {s.strip() for s in secrets if isinstance(s, str) and s.strip()}
    for env_k in _SECRET_ENV_KEYS:
        val = str(env.get(env_k) or "").strip()
        if val:
            candidates.add(val)
    for sec in sorted(candidates, key=len, reverse=True):
        out = out.replace(sec, "[REDACTED]")
    out = _BEARER_TOKEN_RX.sub("Bearer [REDACTED]", out)
    out = _GOOG_KEY_RX.sub(r"\1[REDACTED]", out)
    out = _KEY_PREFIX_TOKEN_RX.sub("[REDACTED]", out)
    return out


@dataclass(frozen=True)
class ResolvedEndpoint:
    protocol: ProtocolId
    url: str
    headers: dict[str, str]
    wire_model: str
    auth_mode: AuthMode


def is_official_google_host(base_url: str) -> bool:
    """True when `base_url` points to Google's official `googleapis.com` API host or subdomain."""
    parsed = urllib.parse.urlsplit((base_url or "").strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    return host == "googleapis.com" or host.endswith(".googleapis.com")


def is_gemini_model(model: str) -> bool:
    """True for Gemini/Gemma model names (display or slug form)."""
    return (model or "").strip().lower().startswith(("gemini-", "gemma-", "gemini "))


def is_cpa_proprietary_model(model: str) -> bool:
    """True for CPA-gateway proprietary /v1/responses models (e.g. gpt-6.2-sol, gpt-6.3-astra, gpt-6.1-terra)."""
    low = (model or "").strip().lower()
    return bool(re.search(r"(?:^gpt-6\.|[-_](?:sol|astra|terra)(?:$|[-_ (]))", low))


def _is_cpa_internal_gemini_alias(model: str) -> bool:
    """True for author CPA-internal Gemini proxy aliases routed over `/v1/responses` on CPA `/v1`."""
    low = (model or "").strip().lower()
    return bool(re.match(r"^gemini-4-(?:neon|hydrogen|carbon|helium)(?:$|[-_ (])", low))


def gemini_wire_model(model: str) -> str:
    """Translate Gemini display name to wire slug without changing model generation."""
    display = re.fullmatch(
        r"Gemini (\d+(?:\.\d+)?) (Flash|Hydrogen)(?: \((High|Medium|Low)\))?", model, re.IGNORECASE
    )
    value = f"gemini-{display[1]}-{display[2].lower()}" if display else model.strip()
    if re.fullmatch(r"gemini-[0-9.]+-(?:flash|hydrogen)(?:-(?:high|medium|low))?", value, re.IGNORECASE):
        value = value.lower()
    value = re.sub(r"^(gemini-[0-9.]+-(?:flash|hydrogen))-(?:high|medium|low)$", r"\1", value)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError("CPA_GEMINI_MODEL_INVALID")
    return value


def gemini_auth_headers(
    base_url: str,
    api_key: str,
    *,
    user_agent: str = "Mozilla/5.0 autoslice-cpa-gemini",
    include_goog_key_on_relay: bool = False,
) -> dict[str, str]:
    """Build auth headers for Gemini native calls: official Google uses x-goog-api-key only; CPA uses Bearer; explicit Gemini relays get both."""
    headers = {"Content-Type": "application/json", "User-Agent": user_agent}
    if is_official_google_host(base_url):
        headers["x-goog-api-key"] = api_key
    else:
        headers["Authorization"] = f"Bearer {api_key}"
        if include_goog_key_on_relay:
            headers["x-goog-api-key"] = api_key
    return headers


def protocol_transport(protocol: str) -> str:
    """Map an internal slot protocol identifier to the canonical receipt `transport` string."""
    if protocol == "gemini_native":
        return "cpa_gemini_native"
    if protocol == "openai_chat":
        return "openai_chat"
    return "cpa_responses"


AMBIENT_CREDENTIAL_KEYS: tuple[str, ...] = (
    "CPA_BASE_URL",
    "CPA_API_KEY",
    "CPA_RESPONSES_URL",
    "CPA_PROTOCOL",
    "GEMINI_BASE_URL",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_API_KEY",
)


def is_cpa_key_missing(environ: Mapping[str, str] | None = None) -> bool:
    """True when `CPA_BASE_URL` is explicitly configured without `CPA_API_KEY` (CE-B15 fail-closed)."""
    env = os.environ if environ is None else environ
    return bool(str(env.get("CPA_BASE_URL") or "").strip()) and not bool(str(env.get("CPA_API_KEY") or "").strip())


def resolve_api_credentials(environ: Mapping[str, str] | None = None) -> tuple[str, str, str]:
    """Resolve (base_url, api_key, source) from CPA_*, OPENAI_API_KEY, or GEMINI_API_KEY.

    When `CPA_BASE_URL` is explicitly set without `CPA_API_KEY`, fails closed (`missing`) so ambient keys
    are never hijacked (`CE-B15`). When both `OPENAI_API_KEY` and `GEMINI_API_KEY` are configured without
    `CPA_BASE_URL` (Morphology C hybrid), OpenAI is returned as the default non-Gemini provider while
    `resolve_slot_endpoint` routes Gemini slots to `GEMINI_*` and non-Gemini slots to `OPENAI_*`.
    """
    env = os.environ if environ is None else environ
    cpa_base = str(env.get("CPA_BASE_URL") or "").strip().rstrip("/")
    cpa_key = str(env.get("CPA_API_KEY") or "").strip()
    if cpa_base and cpa_key:
        return cpa_base, cpa_key, "cpa"
    if cpa_base:
        return cpa_base, "", "missing"
    oai_key = str(env.get("OPENAI_API_KEY") or "").strip()
    if oai_key:
        oai_base = str(env.get("OPENAI_BASE_URL") or OFFICIAL_OPENAI_BASE).strip().rstrip("/")
        return oai_base, oai_key, "openai"
    gem_key = str(env.get("GEMINI_API_KEY") or "").strip()
    if gem_key:
        gem_base = str(env.get("GEMINI_BASE_URL") or OFFICIAL_GOOGLE_GEMINI_BASE).strip().rstrip("/")
        return gem_base, gem_key, "gemini"
    return cpa_base, cpa_key, "missing"


def _select_slot_protocol(
    model: str,
    slot: SlotKind,
    *,
    base: str,
    proto_override: str,
    raw_resp_url: str,
    has_gemini_override: bool,
    openai_only: bool = False,
) -> ProtocolId:
    if proto_override in ("gemini_native", "gemini"):
        return "gemini_native"
    if proto_override in ("openai_chat", "chat", "chat_completions"):
        return "openai_chat"
    if proto_override in ("cpa_responses", "responses"):
        return "cpa_responses"
    if base.endswith("/chat/completions"):
        return "openai_chat"
    if is_official_google_host(base) or base.endswith("/v1beta") or base.endswith(":generateContent"):
        return "gemini_native"
    if is_gemini_model(model):
        if openai_only and not has_gemini_override:
            return "openai_chat"
        if slot != "listening" and not has_gemini_override and base.endswith("/v1") and _is_cpa_internal_gemini_alias(model):
            return "cpa_responses"
        return "gemini_native"
    if raw_resp_url or base.endswith("/responses") or is_cpa_proprietary_model(model):
        return "cpa_responses"
    return "openai_chat"


def resolve_slot_endpoint(
    model: str,
    slot: SlotKind,
    *,
    base_url: str,
    api_key: str,
    environ: Mapping[str, str] | None = None,
    user_agent: str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
) -> ResolvedEndpoint:
    """Route (model, slot) to one of three protocols: gemini_native, openai_chat, or cpa_responses."""
    env = os.environ if environ is None else environ
    base = (base_url or "").strip().rstrip("/")
    proto_override = str(env.get("CPA_PROTOCOL") or "").strip().lower()
    raw_resp_url = str(env.get("CPA_RESPONSES_URL") or "").strip()
    cpa_base_env = str(env.get("CPA_BASE_URL") or "").strip().rstrip("/")
    cpa_key_env = str(env.get("CPA_API_KEY") or "").strip()
    cpa_incomplete = bool(cpa_base_env and not cpa_key_env and not api_key)
    gem_base_env = "" if cpa_incomplete else str(env.get("GEMINI_BASE_URL") or "").strip().rstrip("/")
    gem_key_env = "" if cpa_incomplete else str(env.get("GEMINI_API_KEY") or "").strip()
    oai_base_env = "" if cpa_incomplete else str(env.get("OPENAI_BASE_URL") or "").strip().rstrip("/")
    oai_key_env = "" if cpa_incomplete else str(env.get("OPENAI_API_KEY") or "").strip()
    resolved_gem_base = gem_base_env or (OFFICIAL_GOOGLE_GEMINI_BASE if gem_key_env else "")

    has_gemini_override = bool(gem_base_env or gem_key_env)
    openai_only = (
        not cpa_base_env
        and not cpa_key_env
        and not has_gemini_override
        and bool(oai_key_env or oai_base_env)
        and (
            not base
            or base == oai_base_env
            or base == OFFICIAL_OPENAI_BASE
        )
    )

    eff_non_gem_base = base
    eff_non_gem_key = api_key
    if (
        not cpa_base_env
        and proto_override not in ("gemini_native", "gemini")
        and bool(oai_key_env or oai_base_env)
        and (
            (
                not is_gemini_model(model)
                and (
                    not base
                    or not api_key
                    or is_official_google_host(base)
                    or (bool(resolved_gem_base) and base == resolved_gem_base)
                    or (bool(gem_key_env) and api_key == gem_key_env)
                )
            )
            or (openai_only and (not base or not api_key))
        )
    ):
        eff_non_gem_base = oai_base_env or (OFFICIAL_OPENAI_BASE if oai_key_env else base)
        eff_non_gem_key = oai_key_env or api_key

    protocol = _select_slot_protocol(
        model,
        slot,
        base=eff_non_gem_base,
        proto_override=proto_override,
        raw_resp_url=raw_resp_url,
        has_gemini_override=has_gemini_override,
        openai_only=openai_only,
    )

    if protocol == "gemini_native":
        eff_base = gem_base_env or (OFFICIAL_GOOGLE_GEMINI_BASE if gem_key_env else base)
        eff_key = gem_key_env or api_key
        wire = gemini_wire_model(model)
        root = eff_base[:-3] if eff_base.endswith("/v1") else eff_base
        native_base = root if root.endswith("/v1beta") else f"{root}/v1beta"
        url = eff_base if eff_base.endswith(":generateContent") else f"{native_base}/models/{urllib.parse.quote(wire, safe='')}:generateContent"
        headers = gemini_auth_headers(
            eff_base,
            eff_key,
            user_agent=user_agent,
            include_goog_key_on_relay=bool(gem_base_env or gem_key_env),
        )
        auth_mode: AuthMode = "x_goog_api_key" if is_official_google_host(eff_base) else "bearer"
        return ResolvedEndpoint(protocol=protocol, url=url, headers=headers, wire_model=wire, auth_mode=auth_mode)

    if protocol == "cpa_responses":
        wire = model.strip()
        if raw_resp_url:
            url = raw_resp_url
        elif eff_non_gem_base.endswith("/responses"):
            url = eff_non_gem_base
        else:
            url = f"{eff_non_gem_base}/responses" if eff_non_gem_base.endswith("/v1") else f"{eff_non_gem_base}/v1/responses"
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {eff_non_gem_key}", "User-Agent": user_agent}
        return ResolvedEndpoint(protocol=protocol, url=url, headers=headers, wire_model=wire, auth_mode="bearer")

    wire = model.strip()
    if eff_non_gem_base.endswith("/chat/completions"):
        url = eff_non_gem_base
    else:
        v1_base = eff_non_gem_base if eff_non_gem_base.endswith("/v1") else f"{eff_non_gem_base}/v1"
        url = f"{v1_base}/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {eff_non_gem_key}", "User-Agent": user_agent}
    return ResolvedEndpoint(protocol="openai_chat", url=url, headers=headers, wire_model=wire, auth_mode="bearer")


def should_probe_responses_before_chat(
    ep: ResolvedEndpoint,
    *,
    base_url: str,
    environ: Mapping[str, str] | None = None,
) -> ResolvedEndpoint | None:
    """For auto-routed `openai_chat` text/vision endpoints, return a companion `/v1/responses` endpoint to try first
    before falling back to `ep` strictly on HTTP 404/405/501 (never on 401/403/429/500)."""
    if ep.protocol != "openai_chat":
        return None
    env = os.environ if environ is None else environ
    if str(env.get("CPA_PROTOCOL") or "").strip():
        return None
    base = (base_url or "").strip().rstrip("/")
    oai_base = str(env.get("OPENAI_BASE_URL") or "").strip().rstrip("/")
    if (base.endswith("/chat/completions") and ep.url == base) or (
        oai_base.endswith("/chat/completions") and ep.url == oai_base
    ):
        return None
    if ep.url.endswith("/chat/completions"):
        resp_url = ep.url[: -len("/chat/completions")] + "/responses"
    elif base.endswith("/responses"):
        resp_url = base
    else:
        resp_url = f"{base}/responses" if base.endswith("/v1") else f"{base}/v1/responses"
    return ResolvedEndpoint(
        protocol="cpa_responses",
        url=resp_url,
        headers=dict(ep.headers),
        wire_model=ep.wire_model,
        auth_mode=ep.auth_mode,
    )


_ROUTE_404_CODES: frozenset[str] = frozenset({
    "",
    "404",
    "not_found",
    "route_not_found",
    "endpoint_not_found",
    "path_not_found",
    "method_not_found",
    "unknown_route",
    "unknown_url",
    "invalid_url",
    "unsupported_endpoint",
    "endpoint_unsupported",
})
_GENERIC_404_MESSAGES: frozenset[str] = frozenset({
    "not found",
    "404",
    "404 not found",
    "page not found",
    "404 page not found",
})
_ROUTE_UNSUPPORTED_RX = re.compile(
    r"(?:/responses\b|\bresponses\s+(?:api|endpoint|route)\b|"
    r"\b(?:unknown\s+(?:route|endpoint|path|url)|invalid\s+(?:url|route|endpoint|path)|"
    r"cannot\s+post|no\s+(?:such\s+)?(?:route|endpoint|path)|"
    r"(?:page|endpoint|route|path|url)\s+not\s+found|"
    r"(?:route|endpoint|path|api)\s+(?:is\s+)?(?:not\s+supported|unsupported|disabled|not\s+implemented)|"
    r"404\s+(?:page\s+)?not\s+found)\b)",
    re.IGNORECASE,
)


def is_endpoint_unsupported_status(http_code: int, body: bytes | str = b"") -> bool:
    """True when an HTTP error from `/v1/responses` indicates the endpoint/route itself is unsupported
    (405/501, non-JSON proxy 404, or a route-missing JSON 404) rather than a deterministic domain/model 404."""
    if http_code in (405, 501):
        return True
    if http_code != 404:
        return False
    text = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else str(body or "")
    stripped = text.strip()
    if not stripped:
        return True
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return True
    if not isinstance(parsed, dict):
        return True
    err_obj = parsed.get("error")
    err_dict = err_obj if isinstance(err_obj, dict) else {}
    raw_code = err_dict.get("code")
    if raw_code is None:
        raw_code = parsed.get("code")
    code = "" if raw_code is None else str(raw_code).strip().lower()
    if code not in _ROUTE_404_CODES:
        return False
    msg_parts = [
        err_obj.strip() if isinstance(err_obj, str) else "",
        str(err_dict.get("message") or "").strip(),
        str(parsed.get("message") or "").strip(),
        str(parsed.get("detail") or "").strip(),
    ]
    combined = " ".join(part for part in msg_parts if part)
    if _ROUTE_UNSUPPORTED_RX.search(combined):
        return True
    if combined.lower().strip(" .!:") in _GENERIC_404_MESSAGES:
        return True
    return False


def build_openai_chat_body(
    *,
    model: str,
    prompt: str,
    max_tokens: int = 16000,
    instructions: str = "",
    images: Sequence[tuple[str, str]] = (),
    audio_parts: Sequence[tuple[str, str]] = (),
    response_format: JsonDict | None = None,
    stream: bool = False,
) -> JsonDict:
    """Build a standard OpenAI `/v1/chat/completions` request body for text, vision, or `input_audio`."""
    messages: list[JsonVal] = []
    if instructions.strip():
        messages.append({"role": "system", "content": instructions})
    if images or audio_parts:
        content: list[JsonVal] = [{"type": "text", "text": prompt}]
        for label, b64_or_url in images:
            if label:
                content.append({"type": "text", "text": f"[附图：{label}]"})
            img_url = b64_or_url if b64_or_url.startswith("data:") else f"data:image/jpeg;base64,{b64_or_url}"
            content.append({"type": "image_url", "image_url": {"url": img_url}})
        for b64_data, fmt in audio_parts:
            content.append({"type": "input_audio", "input_audio": {"data": b64_data, "format": fmt}})
        messages.append({"role": "user", "content": content})
    else:
        messages.append({"role": "user", "content": prompt})
    body: JsonDict = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if response_format:
        rf_type = response_format.get("type")
        if rf_type == "json_schema" and "json_schema" not in response_format:
            schema_obj: JsonDict = {k: v for k, v in response_format.items() if k != "type"}
            body["response_format"] = {"type": "json_schema", "json_schema": schema_obj}
        else:
            body["response_format"] = dict(response_format)
    if stream:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
    return body


def extract_openai_chat_reply(payload: Mapping[str, JsonVal]) -> tuple[str, JsonDict, str, str]:
    """Extract (text, usage, finish_reason, reported_model) from a `/v1/chat/completions` JSON response."""
    choices = payload.get("choices")
    text = ""
    finish = ""
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        first = choices[0]
        finish = str(first.get("finish_reason") or "")
        msg = first.get("message")
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                chunks: list[str] = []
                for part in content:
                    if isinstance(part, dict):
                        part_text = part.get("text")
                        if isinstance(part_text, str):
                            chunks.append(part_text)
                text = "".join(chunks)
    raw_usage = payload.get("usage")
    usage: JsonDict = dict(raw_usage) if isinstance(raw_usage, dict) else {}
    raw_model = payload.get("model")
    reported = raw_model if isinstance(raw_model, str) and raw_model.strip() else "UNKNOWN"
    return text, usage, finish, reported


def build_gemini_generate_body(
    *,
    prompt: str,
    max_tokens: int = 16000,
    instructions: str = "",
    inline_parts: Sequence[tuple[str, str]] = (),
    response_mime_type: str = "",
) -> JsonDict:
    """Build a Gemini native `:generateContent` request body for text, vision, or audio."""
    parts: list[JsonVal] = [{"text": prompt}]
    for b64_data, mime in inline_parts:
        parts.append({"inline_data": {"mime_type": mime, "data": b64_data}})
    gen_cfg: JsonDict = {"maxOutputTokens": max_tokens}
    if response_mime_type:
        gen_cfg["responseMimeType"] = response_mime_type
    body: JsonDict = {"contents": [{"parts": parts}], "generationConfig": gen_cfg}
    if instructions.strip():
        body["systemInstruction"] = {"parts": [{"text": instructions}]}
    return body


def extract_gemini_generate_reply(payload: Mapping[str, JsonVal]) -> tuple[str, JsonDict, str, str]:
    """Extract (text, usage_metadata, finish_reason, reported_model) from a Gemini `:generateContent` JSON response."""
    candidates = payload.get("candidates")
    text = ""
    finish = ""
    if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
        first = candidates[0]
        finish = str(first.get("finishReason") or "")
        content = first.get("content")
        if isinstance(content, dict):
            raw_parts = content.get("parts")
            if isinstance(raw_parts, list):
                chunks: list[str] = []
                for part in raw_parts:
                    if isinstance(part, dict) and not part.get("thought"):
                        part_text = part.get("text")
                        if isinstance(part_text, str):
                            chunks.append(part_text)
                text = "".join(chunks)
    raw_usage = payload.get("usageMetadata")
    usage: JsonDict = dict(raw_usage) if isinstance(raw_usage, dict) else {}
    raw_model = payload.get("modelVersion")
    reported = raw_model if isinstance(raw_model, str) and raw_model.strip() else "UNKNOWN"
    return text, usage, finish, reported

# The ASR clients refuse what they were handed (audio type, size, duration) before reading a key or opening a connection: that is our
# hand-over being wrong, not a recogniser that heard nothing (witness_windows prints LOCAL_HANDOFF_MARKER, exits non-zero, the step stops).
LOCAL_HANDOFF_REASONS = frozenset({"MAI_AUDIO_INVALID", "MAI_AUDIO_TOO_LARGE", "MAI_DURATION_INVALID", "MOSS_AUDIO_INVALID", "MOSS_DURATION_INVALID"})
LOCAL_HANDOFF_MARKER = "WITNESS_WINDOWS_HANDOFF_ERROR"


def prompt_modalities(usage: object) -> dict[str, int] | None:
    """{modality: prompt tokens} of a Gemini usageMetadata's promptTokensDetails; None when the receipt has none."""
    details = usage.get("promptTokensDetails") if isinstance(usage, dict) else None
    if not isinstance(details, list):
        return None
    out: dict[str, int] = {}
    for item in details:
        if isinstance(item, dict) and isinstance(item.get("modality"), str) and type(item.get("tokenCount")) is int:
            out[item["modality"].upper()] = out.get(item["modality"].upper(), 0) + item["tokenCount"]
    return out


def text_tokens_upper(text: str) -> float:
    """No fewer tokens than a prompt's text costs alone: one per Han character, a quarter per other character.  Against the
    receipts that took no audio (ten prompt variants of 436-674 characters, two models) it came out 2 below to 36 above."""
    han = sum(1 for ch in text if "一" <= ch <= "鿿")
    return han + 0.25 * (len(text) - han)


def _audio_verdict(heard: float | None, need: float | None, basis: str, seconds: float | None) -> dict[str, object]:
    if heard is None or (need is None and basis != "modality"):
        return {"verdict": UNDETERMINED, "basis": basis, "seconds": seconds}
    ok = heard > 0 if need is None else heard >= need
    return {"verdict": CONSUMED if ok else NOT_CONSUMED, "basis": basis, "heard": round(heard, 2),
            "need": None if need is None else round(need, 2), "seconds": seconds}


def gemini_audio_check(usage: object, *, seconds: float | None = None, prompt_text: str = "",
                       modalities: dict[str, int] | None = None) -> dict[str, object]:
    """Whether a Gemini call consumed its audio, via promptTokensDetails AUDIO or promptTokenCount - prompt upper bound."""
    by = modalities if modalities is not None else prompt_modalities(usage)
    need = None if seconds is None else MIN_HEARD_FRACTION * GEMINI_AUDIO_TOKENS_PER_S * float(seconds)
    if by is not None:
        return _audio_verdict(float(by.get("AUDIO", 0)), need, "modality", seconds)
    total = usage.get("promptTokenCount") if isinstance(usage, dict) else None
    check = _audio_verdict(None if type(total) is not int else total - text_tokens_upper(prompt_text), need, "total", seconds)
    if check["verdict"] == NOT_CONSUMED and type(total) is int and total > 0 and float(seconds or 0) < TOTAL_MIN_SECONDS:
        check["verdict"] = UNDETERMINED
    return check


def responses_audio_check(usage: object, *, seconds: float | None = None, prompt_text: str = "") -> dict[str, object]:
    """Whether an OpenAI /responses input_audio call consumed its audio, via audio_tokens or input_tokens - prompt upper bound."""
    need = None if seconds is None else MIN_HEARD_FRACTION * RESPONSES_AUDIO_TOKENS_PER_S * float(seconds)
    details = usage.get("input_tokens_details") if isinstance(usage, dict) else None
    if isinstance(details, dict) and type(details.get("audio_tokens")) is int:
        return _audio_verdict(float(details["audio_tokens"]), need, "modality", seconds)
    total = usage.get("input_tokens") if isinstance(usage, dict) else None
    check = _audio_verdict(None if type(total) is not int else total - text_tokens_upper(prompt_text), need, "total", seconds)
    if check["verdict"] == NOT_CONSUMED and type(total) is int and total > 0 and float(seconds or 0) < TOTAL_MIN_SECONDS:
        check["verdict"] = UNDETERMINED
    return check


def chat_completions_audio_check(usage: object, *, seconds: float | None = None, prompt_text: str = "") -> JsonDict:
    """Whether an OpenAI `/v1/chat/completions` `input_audio` call consumed its audio.

    Checks `prompt_tokens_details.audio_tokens` first, then `prompt_tokens - text_tokens_upper(prompt_text)`.
    """
    need = None if seconds is None else MIN_HEARD_FRACTION * CHAT_AUDIO_TOKENS_PER_S * float(seconds)
    details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
    if isinstance(details, dict) and type(details.get("audio_tokens")) is int:
        return _audio_verdict(float(details["audio_tokens"]), need, "modality", seconds)  # type: ignore[return-value]
    total = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    check = _audio_verdict(None if type(total) is not int else total - text_tokens_upper(prompt_text), need, "total", seconds)
    if check["verdict"] == NOT_CONSUMED and type(total) is int and total > 0 and float(seconds or 0) < TOTAL_MIN_SECONDS:
        check["verdict"] = UNDETERMINED
    return check  # type: ignore[return-value]


def is_audio_receipt_acceptable(check: Mapping[str, JsonVal], *, seconds: float | None) -> bool:
    """Anti-hollowing audio receipt gate: reject NOT_CONSUMED, empty/zero usage, and >=TOTAL_MIN_SECONDS UNDETERMINED."""
    verdict = check.get("verdict")
    if verdict == CONSUMED:
        return True
    if verdict == NOT_CONSUMED:
        return False
    if seconds is None or seconds <= 0 or seconds >= TOTAL_MIN_SECONDS:
        return False
    return check.get("basis") == "total" and check.get("heard") is not None


def asr_audio_check(provider: str, raw: object, *, seconds: float | None) -> dict[str, object]:
    """Whether an ASR call (MAI, MOSS) consumed its audio, in seconds: what the provider says it processed (MAI
    durationMilliseconds; MOSS usage.input_audio_seconds, else duration) against MIN_HEARD_FRACTION of the seconds sent.  A reply
    without that figure is UNDETERMINED."""
    value: object = None
    if isinstance(raw, dict) and provider == "mai":
        ms = raw.get("durationMilliseconds")
        value = ms / 1000 if isinstance(ms, (int, float)) and not isinstance(ms, bool) else None
    elif isinstance(raw, dict):
        usage = raw.get("usage")
        value = usage.get("input_audio_seconds") if isinstance(usage, dict) else None
        value = raw.get("duration") if value is None else value
    heard = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    return _audio_verdict(heard, None if not seconds else MIN_HEARD_FRACTION * float(seconds), "billed", seconds)


_CHAT_COMPLETIONS_TRANSPORTS = (
    "openai_chat",
    "openai_chat_completions",
    "cpa_chat_completions",
    "chat_completions",
)


def receipt_audio_check(receipt: object, *, seconds: float | None, prompt_text: str = "") -> dict[str, object]:
    """The audio check of a stored call receipt (cpa_gemini_native, cpa_responses, or chat_completions); agy/legacy receipts are UNDETERMINED."""
    if not isinstance(receipt, dict) or receipt.get("transport") not in ("cpa_gemini_native", "cpa_responses", *_CHAT_COMPLETIONS_TRANSPORTS):
        return {"verdict": UNDETERMINED, "basis": "none", "seconds": seconds}
    if isinstance(receipt.get("audio_check"), dict):
        return receipt["audio_check"]
    if receipt.get("transport") == "cpa_responses":
        return responses_audio_check(receipt.get("usage") or {}, seconds=seconds, prompt_text=prompt_text)
    if receipt.get("transport") in _CHAT_COMPLETIONS_TRANSPORTS:
        return chat_completions_audio_check(receipt.get("usage") or {}, seconds=seconds, prompt_text=prompt_text)  # type: ignore[return-value]
    by = receipt.get("prompt_tokens_by_modality")
    return gemini_audio_check(receipt.get("usage") or {}, seconds=seconds, prompt_text=prompt_text,
                              modalities=by if isinstance(by, dict) else None)


# ----- channel windows -----------------------------------------------------------------------------------------------------
WINDOW_DIR_ENV = "MANUAL_LANE_CHANNEL_WINDOW_DIR"
DEFAULT_WINDOW_S = {BALANCE: 1800.0, QUOTA: 60.0, UPSTREAM_BUSY: 120.0}
MAX_WINDOW_S = 8 * 86400.0


def model_key(name: str) -> str:
    """The channel's model, one spelling: 'Gemini 4 Hydrogen (Low)' and 'gemini-4-hydrogen' are the same model."""
    return re.sub(r"\s*\((?:low|medium|high|xhigh)\)\s*$", "", name.strip(), flags=re.IGNORECASE).lower().replace(" ", "-")


def channel_key(route: str, model: str) -> str:
    return f"{route}:{model_key(model)}"


def window_dir(env: dict[str, str] | None = None) -> Path:
    return Path((os.environ if env is None else env).get(WINDOW_DIR_ENV) or Path(tempfile.gettempdir()) / "manual-lane-channel-windows")


def _window_files(root: Path) -> list[Path]:
    return sorted(root.glob("windows-*.json")) if root.is_dir() else []


def _read_table(path: Path) -> dict[str, dict[str, object]]:
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return table if isinstance(table, dict) else {}


@contextlib.contextmanager
def _flocked(lock_path: Path):
    """An exclusive lock on `lock_path` (every thread and process that asks for it waits its turn)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write_table(path: Path, table: dict, **dumps) -> None:
    """Atomic replace, the temporary name its own per process and thread."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(table, ensure_ascii=False, **dumps), encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def open_window(channel: str, kind: str, *, seconds: float | None = None, code: str = "", now: float | None = None,
                root: Path | None = None) -> float:
    """Record that `channel` (channel_key) gives nothing for `seconds` (kind's default when None, at most MAX_WINDOW_S);
    returns when it ends.  One file per user id, so a root tool and a user tool never overwrite each other; a window is
    only ever extended."""
    ts = time.time() if now is None else now
    until = ts + min(max(1.0, float(seconds if seconds is not None else DEFAULT_WINDOW_S.get(kind, 60.0))), MAX_WINDOW_S)
    folder = window_dir() if root is None else root
    folder.mkdir(parents=True, exist_ok=True, mode=0o1777)
    try:
        os.chmod(folder, 0o1777)
    except OSError:
        pass
    path = folder / f"windows-{os.getuid()}.json"
    with _flocked(folder / "windows.lock"):         # two callers of one table never lose each other's entry
        table = {k: v for k, v in _read_table(path).items() if float(v.get("until", 0)) > ts}
        prior = float(table.get(channel, {}).get("until", 0))
        table[channel] = {"kind": kind, "code": code, "opened": ts, "until": max(prior, until)}
        _write_table(path, table, indent=1)
    return table[channel]["until"]  # type: ignore[return-value]


def close_window(channel: str, *, root: Path | None = None) -> None:
    """End `channel`'s window now (a success proves it gives answers again): the entry goes from every table it is in."""
    folder = window_dir() if root is None else root
    for path in _window_files(folder):
        if channel not in _read_table(path):
            continue
        with _flocked(folder / "windows.lock"):
            table = _read_table(path)
            if table.pop(channel, None) is not None:
                _write_table(path, table, indent=1)


def window_until(channel: str, *, now: float | None = None, root: Path | None = None) -> dict[str, object] | None:
    """The window still open on `channel` ({kind, code, opened, until}), else None."""
    ts = time.time() if now is None else now
    best: dict[str, object] | None = None
    for path in _window_files(window_dir() if root is None else root):
        entry = _read_table(path).get(channel)
        if isinstance(entry, dict) and float(entry.get("until", 0)) > ts and (
                best is None or float(entry["until"]) > float(best["until"])):  # type: ignore[arg-type]
            best = entry
    return best


def error_codes(raw: object) -> list[str]:
    """The upstream error-code strings (code, type) of a JSON error body (bytes/str) or an error dict, else []."""
    if isinstance(raw, (bytes, str)):
        try:
            raw = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
        except ValueError:
            return []
    err = raw.get("error", raw) if isinstance(raw, dict) else None
    err = err if isinstance(err, dict) else raw
    return [err[k] for k in ("code", "type") if isinstance(err, dict) and isinstance(err.get(k), str)]


def close_channel(route: str, model: str, kind: str, code: str = "") -> float:
    """Close `model`'s channel on `route` (cpa/agy) for the kind's window; returns when it ends."""
    return open_window(channel_key(route, model), kind, code=code or "")


def channel_window(route: str, model: str) -> dict[str, object] | None:
    return window_until(channel_key(route, model))


# ----- adaptive backoff memory  -------------------------------------------------------------------------------------
# What a window needs besides its end: how many failures since the last success and how long the next quiet interval is.  One
# file per key in `root`, read-modify-written under flock, so every thread and process of the host shares one memory (a limit
# that each call counted for itself reset with every call).  The interval starts at `base`, doubles when a failure arrives
# after the previous interval is over (a failure inside it, one more call of the same burst, only counts), stops at `cap`;
# a success forgets everything.  Users: cpa_busy_window (a busy CPA model) and agy_cli (a spent Antigravity quota's probes).
BUSY_WINDOW_BASE_S, BUSY_WINDOW_MAX_S = 120.0, 900.0
QUOTA_PROBE_BASE_S, QUOTA_PROBE_MAX_S = 900.0, 4 * 3600.0
PROBE_LEASE_S = 300.0         # one probe in flight holds the right to probe this long


@contextlib.contextmanager
def _memory_locked(root: Path, key: str):
    """(state, save): the memory of `key` under an exclusive lock; save(state) writes it back, save(None) forgets it."""
    stem = "backoff-" + re.sub(r"[^A-Za-z0-9_.-]", "_", key)
    path = root / f"{stem}.json"
    with _flocked(root / f"{stem}.lock"):
        state = {"failures": 0, "interval": 0.0, "next_at": 0.0, "lease_until": 0.0, **_read_table(path)}
        yield state, lambda new: path.unlink(missing_ok=True) if new is None else _write_table(path, new)


def backoff_state(root: Path, key: str) -> dict[str, float]:
    """{failures, interval, next_at, lease_until} of `key` (zeros when it never failed)."""
    with _memory_locked(root, key) as (state, _save):
        return state  # type: ignore[return-value]


def backoff_failure(root: Path, key: str, *, base: float, cap: float, now: float | None = None,
                    counted: bool = False) -> dict[str, float]:
    """One more failure of `key`: counted (unless backoff_reserve counted it when the attempt was allowed); the quiet interval
    (state next_at) is `base` the first time and doubled (to `cap`) when the previous one is over.  Returns the state."""
    ts = time.time() if now is None else now
    with _memory_locked(root, key) as (state, save):
        state["failures"] = int(state["failures"]) + (0 if counted else 1)
        state["lease_until"] = 0.0
        if float(state["next_at"]) <= ts:
            state["interval"] = min(cap, base if float(state["interval"]) <= 0 else float(state["interval"]) * 2)
            state["next_at"] = ts + float(state["interval"])
        save(state)
        return state  # type: ignore[return-value]


def backoff_reserve(root: Path, key: str, *, limit: int) -> bool:
    """Count one more attempt of `key` before it is sent, unless `limit` are counted already: the attempts of every thread
    and process together stay inside the budget, in flight or not.  An attempt that dies unrecorded stays counted."""
    with _memory_locked(root, key) as (state, save):
        if int(state["failures"]) >= limit:
            return False
        state["failures"] = int(state["failures"]) + 1
        save(state)
        return True


def backoff_success(root: Path, key: str) -> None:
    """`key` answers again: everything it remembered is forgotten."""
    if not (root / ("backoff-" + re.sub(r"[^A-Za-z0-9_.-]", "_", key) + ".json")).exists():
        return          # nothing remembered: an answer from a model that never failed touches no file
    with _memory_locked(root, key) as (_state, save):
        save(None)


def probe_claim(root: Path, key: str, *, now: float | None = None, lease: float = PROBE_LEASE_S) -> bool:
    """True for exactly one caller once `key`'s quiet interval is over: it may send the probe (the lease keeps the others
    from probing while it is in flight); False while the interval runs or another probe holds the lease."""
    ts = time.time() if now is None else now
    with _memory_locked(root, key) as (state, save):
        if float(state["next_at"]) > ts or float(state["lease_until"]) > ts:
            return False
        state["lease_until"] = ts + lease
        save(state)
        return True


# ----- the one order of a call's channels (REQUIREMENTS §8 and §12) -------------------------------------------------
# Antigravity (the subscription) first, CPA after it with the SAME model; a model that is down on both is replaced by its
# same-price or cheaper fallback model, which again asks Antigravity first.  Four clients used to write this order each in
# its own way (adapters' remote shell, listen_windows, pick_frame, cover_vision); they all call these four functions now, and
# tests/manual_lane/test_one_channel_chain.py fails when a client writes the order again.
def load_agy_cli():
    """agy_cli.py, uploaded next to the tool by the same step; None without it (the call then goes to CPA as before)."""
    try:
        import agy_cli
    except ImportError:
        return None
    return agy_cli


def agy_usable(agy, model: str, effort: str | None = None, *, enabled: bool | None = None) -> bool:
    """Whether `model` can be asked on Antigravity: its module is there, the route is switched on (`enabled`, else the
    module's own is_enabled) and map_model knows the model."""
    if agy is None or not (agy.is_enabled() if enabled is None else enabled):
        return False
    return (agy.map_model(model) if effort is None else agy.map_model(model, effort)) is not None


def agy_first(agy_leg, cpa_leg, *, label: str, tag: str):
    """One model's channels in order: `agy_leg()` (its answer, or None when Antigravity does not apply or declined); any
    failure of it goes on to `cpa_leg()` with the same model."""
    try:
        answer = agy_leg()
        if answer is not None:
            return answer
    except Exception as exc:  # noqa: BLE001 - any Antigravity failure goes on to CPA with the same model
        import sys
        print(f"{tag} {label}: {str(exc)[:180]}", file=sys.stderr, flush=True)
    return cpa_leg()


def agy_then_cpa_shell(agy_cmd: str | None, cpa_step: str) -> str:
    """agy_first for a remote shell body: the Antigravity command (None: not applicable) and, only when it fails, the CPA step."""
    return cpa_step if agy_cmd is None else f"if ! {agy_cmd}; then\n{cpa_step}fi\n"


def ask_with_fallback(primary: str, fallback: str, ask, *, primary_failure, before_fallback, fallback_failure):
    """`ask(model, is_fallback)` on `primary`; any failure of it moves to `fallback` (when there is one that differs).
    `primary_failure(exc)` -> (reason, how it failed in words, the exception to raise when there is no fallback);
    `before_fallback(reason, first)` -> a stored answer for the fallback (returned as it is) or None;
    `fallback_failure(first, exc)` -> the exception to raise when the fallback fails too.
    Returns (answer, first): `first` is the primary's failure in words when the fallback answered, else None."""
    try:
        return ask(primary, False), None
    except Exception as exc:  # noqa: BLE001 - any failure of the primary moves to the fallback model
        reason, failed, again = primary_failure(exc)
        if not fallback or fallback == primary:
            raise again from None
    first = f"原模型 {primary} {failed}（{reason}）"
    stored = before_fallback(reason, first)
    if stored is not None:
        return stored, first
    try:
        return ask(fallback, True), first
    except Exception as fb_exc:  # noqa: BLE001
        raise fallback_failure(first, fb_exc) from fb_exc


# ----- how long one call may run on the Antigravity subscription, and what counts as its whole answer (12-06, §8, §12) -------------
# One definition for every caller of agy_cli (adapters.SshCpaJudge, listen_windows, pick_frame, cover_vision, llm_via_cpa.sh):
# the time follows from what the call has to write, not from a fixed 240 s.  12-06 OCI3: 30 neon-high calls of a 200 KB prompt
# were still writing (23.7-31.5k tokens, 111-135 tokens/s) when the 240 s ran out, and each fell to the CPA the balance refuses.
AGY_TOKENS_PER_S = {"neon": 110.0, "hydrogen": 200.0}   # the slowest rate measured per family (neon 111-135 over 29 calls; hydrogen one call, 251)
AGY_UNMEASURED_TOKENS_PER_S = min(AGY_TOKENS_PER_S.values())   # a family nobody measured is held to the slowest
AGY_READ_S = 60.0              # reading a staged prompt or media before writing: 10-45 s measured
AGY_FLOOR_S = 240.0            # what a call had before this definition: a call is never given less
AGY_CEILING_S = 600.0          # the most one call may wait, whatever it declares: past it agy is stuck and the next channel goes
AGY_STOP_GRACE_S = 15.0        # agy's own print timeout fires first; the process is stopped this much after it
DEFAULT_OUTPUT_TOKENS = 16000  # a call that declares no output cap (cpa_text.py, agy_cli.py)


def agy_call_seconds(family: str, output_tokens: int | None = None) -> int:
    """The time a call that may write `output_tokens` (thinking and answer; DEFAULT_OUTPUT_TOKENS when it declares none) on the
    Antigravity subscription is given: reading plus those tokens at the family's slowest measured rate, between AGY_FLOOR_S and
    AGY_CEILING_S.  agy has no output cap of its own, so the declared amount is the measure and the ceiling the stop."""
    rate = AGY_TOKENS_PER_S.get(family, AGY_UNMEASURED_TOKENS_PER_S)
    wanted = AGY_READ_S + (output_tokens or DEFAULT_OUTPUT_TOKENS) / rate
    return int(min(AGY_CEILING_S, max(AGY_FLOOR_S, wanted)) + 0.999)


def agy_call_ceiling_seconds(family: str, output_tokens: int | None = None) -> int:
    """The longest the Antigravity leg of a call can take in all: its time, the stop grace, and the one small request that asks
    whether the family is stuck after a timeout (agy_cli.QUOTA_PROBE_TIMEOUT_S plus its grace).  What a lane round waits for it."""
    return int(agy_call_seconds(family, output_tokens) + 2 * AGY_STOP_GRACE_S + 60)


def agy_within(wait_s: float) -> int:
    """The time to give agy when the caller itself stops waiting after `wait_s` (listen_windows' bound on a window's call): agy's
    own limit and its stop come first, so its verdict, a whole answer of a turn that did not end included, reaches the caller."""
    return int(max(15.0, wait_s - 2 * AGY_STOP_GRACE_S))


def _account_segment(headers: object) -> str | None:
    """The account segment of CPA's X-CPA-TRACE-ID (the 16 hex between the first and second dash), None when the header has none.
    Private to this module: route_tag and route_tier are the only readers, and neither returns it."""
    parts = str(getattr(headers, "get", lambda _name, _default="": "")("X-CPA-TRACE-ID", "")).split("-")
    return parts[1] if len(parts) >= 3 and re.fullmatch(r"[a-fA-F0-9]{16}", parts[1]) else None


def route_tag(salt: str, headers: object) -> str:
    """The one definition of what a lane records of the upstream account that answered (cpa_text.py, pick_frame.py,
    cpa_gemini_client.py): 8 hex of sha256(salt, the account segment of CPA's X-CPA-TRACE-ID), UNKNOWN when the header has none.
    The segment is read here and returned to no one: same salt and same upstream give the same tag, and the segment cannot be
    read back from it."""
    segment = _account_segment(headers)
    return "UNKNOWN" if segment is None else hashlib.sha256((salt + "\n" + segment).encode()).hexdigest()[:8]


def route_tier(headers: object, tiers: Mapping[str, str]) -> str | None:
    """The billing tier `tiers` (AUTOSLICE_CPA_GEMINI_AUTH_TIERS, segment -> tier) gives the account that answered, None when the
    header names none or the table does not know it.  Like route_tag it reads the segment and hands back only what it maps to."""
    segment = _account_segment(headers)
    return None if segment is None else tiers.get(segment)


def is_terminal_answer(payload: object) -> bool:
    """Whether a record is a whole answer to reuse: the one definition (adapters.is_terminal_answer, cpa_text.py and agy_cli.py
    apply the same test).  A refusal, a timeout, an empty answer or a cut one is not."""
    return (isinstance(payload, dict) and payload.get("complete") is True
            and isinstance(payload.get("text"), str) and bool(payload["text"].strip()))

_DEFAULT_LANE_RULES = Path(__file__).resolve().parents[2] / "assets" / "manual_lane" / "lane_rules.json"
MODELS_SCHEMA = "autoslice.models.v1"
MODELS_ENV = "MANUAL_LANE_MODELS_FILE"
_MODELS_KEYS = frozenset({
    "schema", "text_model", "vision_model", "listening_model",
    "listening_probe_model", "fallback_model", "fallback_models",
})


def models_override_path(rules_path: Path | None = None, environ: Mapping[str, str] | None = None) -> Path | None:
    """Optional `config/models.json` beside the repository whose `assets/manual_lane/lane_rules.json` is active."""
    env = os.environ if environ is None else environ
    explicit = str(env.get(MODELS_ENV, "") or "").strip()
    if explicit:
        return Path(explicit)
    rp = Path(rules_path) if rules_path is not None else _DEFAULT_LANE_RULES
    if rp.name == "lane_rules.json" and rp.parent.name == "manual_lane" and rp.parent.parent.name == "assets":
        cand = rp.parent.parent.parent / "config" / "models.json"
        if cand.is_file():
            return cand
    return None


def load_models_override(path: Path) -> dict[str, object]:
    """Validate and return a `config/models.json` override mapping."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema") != MODELS_SCHEMA:
        raise ValueError(f"{path}: schema must be {MODELS_SCHEMA!r}")
    extra = sorted(k for k in doc if not k.startswith("_") and k not in _MODELS_KEYS)
    if extra:
        raise ValueError(f"{path}: unknown keys {extra}")
    for key in ("text_model", "vision_model", "listening_probe_model", "fallback_model"):
        if key in doc and not isinstance(doc[key], str):
            raise ValueError(f"{path}: {key} must be a string")
    if "listening_model" in doc:
        lm = doc["listening_model"]
        if not (isinstance(lm, str) or (isinstance(lm, list) and lm and all(isinstance(x, str) and x.strip() for x in lm))):
            raise ValueError(f"{path}: listening_model must be a string or non-empty list of strings")
    if "fallback_models" in doc:
        fm = doc["fallback_models"]
        if not isinstance(fm, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in fm.items()):
            raise ValueError(f"{path}: fallback_models must be a {{model: fallback}} string object")
    return doc


def apply_models_override(
    doc: dict[str, object],
    rules_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Overlay `config/models.json` (when present) onto the single `lane_rules.json` truth."""
    ov_path = models_override_path(rules_path, environ)
    if ov_path is None:
        return doc
    ov = load_models_override(ov_path)
    out = dict(doc)
    cpa = dict(out["cpa"]) if isinstance(out.get("cpa"), Mapping) else {}
    old_text = str(cpa.get("model") or "")
    text_m = str(ov.get("text_model") or "").strip()
    vision_m = str(ov.get("vision_model") or "").strip()
    if text_m:
        cpa["model"] = text_m
        if not vision_m and str(cpa.get("vision_model") or "") in ("", old_text):
            cpa["vision_model"] = text_m
        if isinstance(out.get("effort"), Mapping):
            effort = dict(out["effort"])  # type: ignore[arg-type]
            if isinstance(effort.get("purposes"), Mapping):
                purposes = {}  # The deployment override also moves readers pinned to their own model.
                for k, v in effort["purposes"].items():  # type: ignore[attr-defined]
                    if isinstance(v, Mapping) and v.get("model"):
                        purposes[k] = {**v, "model": text_m}
                    else:
                        purposes[k] = v
                effort["purposes"] = purposes
            out["effort"] = effort
        if "fallback_models" not in ov and isinstance(cpa.get("fallback_models"), Mapping):
            cpa["fallback_models"] = {
                k: (text_m if v == old_text else v)
                for k, v in cpa["fallback_models"].items()  # type: ignore[attr-defined]
            }
    if vision_m:
        cpa["vision_model"] = vision_m
    if "fallback_model" in ov:
        cpa["fallback_model"] = str(ov["fallback_model"]).strip()
    if "fallback_models" in ov and isinstance(ov["fallback_models"], Mapping):
        cpa["fallback_models"] = {str(k).strip(): str(v).strip() for k, v in ov["fallback_models"].items() if str(k).strip()}
    if cpa:
        out["cpa"] = cpa
    listening = dict(out["listening"]) if isinstance(out.get("listening"), Mapping) else {}
    raw_lm = ov.get("listening_model")
    lm_list = ([raw_lm.strip()] if isinstance(raw_lm, str) and raw_lm.strip()
               else [str(x).strip() for x in raw_lm] if isinstance(raw_lm, list) else [])
    if lm_list:
        models_map = dict(listening["models"]) if isinstance(listening.get("models"), Mapping) else {}
        models_map["38m"] = lm_list
        listening["models"] = models_map
        raw_sm = out.get("subtitle_models")
        if isinstance(raw_sm, Mapping):
            sm = dict(raw_sm)
            raw_hyb = sm.get("hybrid")
            if isinstance(raw_hyb, Mapping):
                sm["hybrid"] = {**raw_hyb, "relisten_model": lm_list[0]}
            out["subtitle_models"] = sm
        raw_svr = out.get("single_vod_review")
        if isinstance(raw_svr, Mapping):
            svr = dict(raw_svr)
            svr["model"] = lm_list[0]
            out["single_vod_review"] = svr
    if "listening_probe_model" in ov:
        listening["probe_model"] = str(ov["listening_probe_model"]).strip()
    if listening:
        out["listening"] = listening
    return out


def cpa_fallback_section(cpa_rules: Mapping[str, object] | None = None) -> Mapping[str, object]:
    """Read the one CPA fallback configuration (`assets/manual_lane/lane_rules.json` `cpa`, or `MANUAL_LANE_RULES`)."""
    if isinstance(cpa_rules, Mapping):
        return cpa_rules
    raw_path = os.environ.get("MANUAL_LANE_RULES", "").strip()
    path = Path(raw_path) if raw_path else _DEFAULT_LANE_RULES
    try:
        raw_doc = json.loads(path.read_text(encoding="utf-8"))
        doc = apply_models_override(raw_doc, path) if isinstance(raw_doc, dict) else raw_doc
    except (OSError, ValueError):
        return {}
    sec = doc.get("cpa") if isinstance(doc, Mapping) else None
    return sec if isinstance(sec, Mapping) else {}


def configured_fallback_model(primary_model: str, cpa_rules: Mapping[str, object] | None = None) -> str:
    """Single source of truth for which model a failed non-listening call moves to (`lane_rules.json` `cpa`), or `""`."""
    primary = str(primary_model or "").strip()
    if not primary:
        return ""
    sec = cpa_fallback_section(cpa_rules)
    per = sec.get("fallback_models")
    if isinstance(per, Mapping) and primary in per:
        fb = str(per[primary] or "").strip()
    else:
        fb = str(sec.get("fallback_model") or "").strip()
    return "" if fb == primary else fb


# ----- dynamic module attributes with exact override/undo tracking ----------------------------


def _active_patcher_call() -> tuple[str, str, object | None]:
    """Identify the nearest active `pytest.MonkeyPatch` or `unittest.mock._patch` caller frame, if any."""
    getframe = getattr(sys, "_getframe", None)
    if getframe is None:
        return "", "", None
    frame = getframe(1)
    for _ in range(12):
        if frame is None:
            return "", "", None
        code = frame.f_code
        self_obj = frame.f_locals.get("self")
        if self_obj is not None:
            cls = type(self_obj)
            mod_name = cls.__module__ or ""
            if cls.__name__ == "MonkeyPatch" and "monkeypatch" in mod_name and code.co_name in ("setattr", "delattr", "undo"):
                return "monkeypatch", code.co_name, self_obj
            if cls.__name__ == "_patch" and "mock" in mod_name and code.co_name in ("__enter__", "__exit__"):
                return "mock", code.co_name, self_obj
        frame = frame.f_back
    return "", "", None


_DIRECT_OVERRIDE_TOKEN = object()
_DELETED_OVERRIDE_VALUE = object()


def _patch_token(patcher: object) -> object:
    try:
        return weakref.ref(patcher)
    except TypeError:
        return patcher


@dataclass
class DynamicAttrSlot:
    """One live-evaluated module attribute with thread-safe MonkeyPatch, unittest.mock, and direct override/undo semantics."""

    getter: Callable[[], object]
    owner: types.ModuleType | None = None
    attr_name: str = ""
    has_override: bool = False
    override_value: object = None
    _stack: list[tuple[object, object]] = field(
        default_factory=list, repr=False, compare=False
    )
    _lock: threading.RLock = field(
        default_factory=threading.RLock, repr=False, compare=False
    )

    def _apply_override(self, value: object) -> None:
        self.override_value = value
        self.has_override = True
        if self.owner is not None and self.attr_name:
            self.owner.__dict__[self.attr_name] = value

    def _clear_override(self) -> None:
        self.has_override = False
        self.override_value = None
        if self.owner is not None and self.attr_name:
            self.owner.__dict__.pop(self.attr_name, None)

    def _has_active_patcher(self) -> bool:
        return any(tok is not _DIRECT_OVERRIDE_TOKEN for tok, _val in self._stack)

    def _sync_from_stack(self) -> None:
        if (
            self._stack
            and self._stack[-1] == (_DIRECT_OVERRIDE_TOKEN, _DELETED_OVERRIDE_VALUE)
            and not self._has_active_patcher()
        ):
            self._stack.clear()
        if self._stack and self._stack[-1][1] is not _DELETED_OVERRIDE_VALUE:
            self._apply_override(self._stack[-1][1])
        else:
            self._clear_override()

    def _pop_patcher(self, patcher: object) -> bool:
        token = _patch_token(patcher)
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == token:
                has_newer_patcher = any(
                    entry_tok is not _DIRECT_OVERRIDE_TOKEN
                    for entry_tok, _val in self._stack[idx + 1 :]
                )
                if has_newer_patcher:
                    del self._stack[idx]
                else:
                    del self._stack[idx:]
                return True
        return False

    def get(self) -> object:
        with self._lock:
            if self.has_override:
                return self.override_value
        return self.getter()

    def set(self, value: object) -> None:
        kind, method, patcher = _active_patcher_call()
        with self._lock:
            if kind == "monkeypatch" and patcher is not None:
                if method == "setattr":
                    self._stack.append((_patch_token(patcher), value))
                    self._sync_from_stack()
                    return
                if method == "undo":
                    self._pop_patcher(patcher)
                    self._sync_from_stack()
                    return
            if kind == "mock" and patcher is not None:
                if method == "__enter__":
                    self._stack.append((_patch_token(patcher), value))
                    self._sync_from_stack()
                    return
                if method == "__exit__":
                    self._pop_patcher(patcher)
                    self._sync_from_stack()
                    return
            if self._stack and self._stack[-1][0] is _DIRECT_OVERRIDE_TOKEN:
                self._stack[-1] = (_DIRECT_OVERRIDE_TOKEN, value)
            else:
                self._stack.append((_DIRECT_OVERRIDE_TOKEN, value))
            self._sync_from_stack()

    def delete(self) -> None:
        kind, method, patcher = _active_patcher_call()
        with self._lock:
            if kind == "monkeypatch" and patcher is not None:
                if method == "delattr":
                    self._stack.append((_patch_token(patcher), _DELETED_OVERRIDE_VALUE))
                    self._sync_from_stack()
                    return
                if method == "undo":
                    self._pop_patcher(patcher)
                    self._sync_from_stack()
                    return
            if kind == "mock" and patcher is not None and method == "__exit__":
                self._pop_patcher(patcher)
                self._sync_from_stack()
                return
            if self._has_active_patcher():
                if self._stack and self._stack[-1][0] is _DIRECT_OVERRIDE_TOKEN:
                    self._stack[-1] = (_DIRECT_OVERRIDE_TOKEN, _DELETED_OVERRIDE_VALUE)
                else:
                    self._stack.append((_DIRECT_OVERRIDE_TOKEN, _DELETED_OVERRIDE_VALUE))
            else:
                self._stack.clear()
            self._sync_from_stack()


class _DynamicAttrModule(types.ModuleType):
    """ModuleType subclass hosting live-evaluated descriptor properties with standard `__dir__` visibility."""

    _dynamic_attr_names: ClassVar[frozenset[str]] = frozenset()

    def __dir__(self) -> list[str]:
        return sorted(set(self.__dict__) | set(type(self)._dynamic_attr_names))


def _find_module_object(module_globals: object) -> types.ModuleType | None:
    if not isinstance(module_globals, dict):
        return None
    mod_name = module_globals.get("__name__")
    if isinstance(mod_name, str):
        candidate = sys.modules.get(mod_name)
        if isinstance(candidate, types.ModuleType) and candidate.__dict__ is module_globals:
            return candidate
    for candidate in tuple(sys.modules.values()):
        if isinstance(candidate, types.ModuleType) and candidate.__dict__ is module_globals:
            return candidate
    getframe = getattr(sys, "_getframe", None)
    if getframe is not None:
        frame = getframe(1)
        for _ in range(8):
            if frame is None:
                break
            for val in frame.f_locals.values():
                if isinstance(val, types.ModuleType) and val.__dict__ is module_globals:
                    return val
            frame = frame.f_back
    return None


def _make_slot_property(slot: DynamicAttrSlot) -> property:
    def _get(_self: types.ModuleType) -> object:
        return slot.get()

    def _set(_self: types.ModuleType, value: object) -> None:
        slot.set(value)

    def _delete(_self: types.ModuleType) -> None:
        slot.delete()

    return property(_get, _set, _delete)


def _make_alias_property(owner: types.ModuleType, attr: str) -> property:
    def _get(_self: types.ModuleType) -> object:
        return getattr(owner, attr)

    def _set(_self: types.ModuleType, value: object) -> None:
        setattr(owner, attr, value)

    def _delete(_self: types.ModuleType) -> None:
        delattr(owner, attr)

    return property(_get, _set, _delete)


def _attach_dynamic_properties(module: types.ModuleType, props: Mapping[str, property]) -> None:
    merged: dict[str, property] = {}
    if isinstance(module, _DynamicAttrModule):
        for attr_name in type(module)._dynamic_attr_names:
            existing = getattr(type(module), attr_name, None)
            if isinstance(existing, property):
                merged[attr_name] = existing
    merged.update(props)
    cls_name = f"_{module.__name__.rsplit('.', 1)[-1]}DynamicModule"
    dyn_cls = cast(
        "type[types.ModuleType]",
        type(cls_name, (_DynamicAttrModule,), {**merged, "_dynamic_attr_names": frozenset(merged)}),
    )
    module.__class__ = dyn_cls


def install_dynamic_attrs(
    getters: Mapping[str, Callable[[], object]],
    *,
    module: types.ModuleType | None = None,
) -> dict[str, DynamicAttrSlot]:
    """Attach live-evaluated descriptor properties to the calling (or specified) module.

    Unlike PEP 562 `__getattr__`, descriptor properties intercept `pytest.MonkeyPatch` and `unittest.mock.patch`
    without freezing stale snapshots after undo, track per-patcher override state directly without value heuristics,
    preserve `dir()`/`inspect.getmembers()` introspection, and keep MRO depth constant across `importlib.reload`.
    """
    target = module
    if target is None:
        getframe = getattr(sys, "_getframe", None)
        if getframe is not None:
            target = _find_module_object(getframe(1).f_globals)
    slots = {
        name: DynamicAttrSlot(getter=getter, owner=target, attr_name=name)
        for name, getter in getters.items()
    }
    if target is not None:
        for name in slots:
            target.__dict__.pop(name, None)
        _attach_dynamic_properties(target, {name: _make_slot_property(slot) for name, slot in slots.items()})
    return slots


def install_dynamic_aliases(
    aliases: Mapping[str, tuple[types.ModuleType, str]],
    *,
    module: types.ModuleType | None = None,
) -> None:
    """Attach forwarding descriptor properties on a re-exporting module (e.g. `stage_impl`)."""
    target = module
    if target is None:
        getframe = getattr(sys, "_getframe", None)
        if getframe is not None:
            target = _find_module_object(getframe(1).f_globals)
    if target is not None:
        for name in aliases:
            target.__dict__.pop(name, None)
        _attach_dynamic_properties(
            target,
            {name: _make_alias_property(owner, attr) for name, (owner, attr) in aliases.items()},
        )
