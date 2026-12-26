"""Shared zero-dependency Free ASR failure classification ADT and provider state machine.

Single source of truth for:
- 7-state closed `AsrFailureClass` and total/disjoint `classify_asr_failure`
- `AsrError` / `AsrThrottled` / `AsrBudgetExhausted` / `AsrThrottledBudgetExhausted`
- Idempotent `normalize_provider_state` and pure `transition_provider_state`
- Executable stdlib `@icontract` fallback shim (no-op-free on remote hosts without icontract)
"""
from __future__ import annotations

from collections.abc import Callable
import functools
import http.client
import importlib
import inspect
import json
import math
import os
import threading
import urllib.error
from pathlib import Path

try:
    _icontract = importlib.import_module("icontract")
    ensure, require = _icontract.ensure, _icontract.require
except ImportError:  # remote host zero-dep executable fallback shim
    def _mk_contract(pred, check_result: bool):
        def _dec(fn):
            sig = inspect.signature(fn)
            pnames = set(inspect.signature(pred).parameters)

            @functools.wraps(fn)
            def _wrap(*a, **k):
                bound = sig.bind(*a, **k)
                bound.apply_defaults()
                if not check_result and not pred(**{x: bound.arguments[x] for x in pnames if x in bound.arguments}):
                    raise AssertionError(f"precondition failed in {fn.__name__}")
                res = fn(*a, **k)
                if check_result:
                    env = {**bound.arguments, "result": res}
                    if not pred(**{x: env[x] for x in pnames if x in env}):
                        raise AssertionError(f"postcondition failed in {fn.__name__}")
                return res

            return _wrap
        return _dec

    def require(pred, *_a, **_k):
        return _mk_contract(pred, False)

    def ensure(pred, *_a, **_k):
        return _mk_contract(pred, True)

THROTTLE_HTTP = {412, 429}
RETRY_AFTER_MAX_S = 900.0
MAX_CALLERS = 8
CAPCUT_QUERY_RL_MAX = 5
LOCAL_PROVIDERS = frozenset({"local_xasr"})
LOCAL_MIN_INTERVAL_S = 0.5
VALID_LAST_STATES = frozenset({"INIT", "OK", "RATE_LIMITED", "ERROR"})
ASR_FAILURE_CLASSES = frozenset({
    "OK", "LOCAL_HANDOFF", "BUDGET_EXHAUSTED", "POLL_THROTTLED_INPLACE",
    "PROVIDER_THROTTLED", "TASK_RETRYABLE", "PROVIDER_ERROR",
})


class AsrError(RuntimeError):
    def __init__(self, message: str = "", *, failure_class: str = "PROVIDER_ERROR",
                 retry_after: float | None = None) -> None:
        super().__init__(message)
        self.failure_class = failure_class if failure_class in ASR_FAILURE_CLASSES else "PROVIDER_ERROR"
        self.retry_after = retry_after


class AsrThrottled(AsrError):
    """The provider kept saying "too many" for the whole waiting budget."""

    def __init__(self, message: str = "", *, retry_after: float | None = None,
                 failure_class: str = "PROVIDER_THROTTLED", from_local_cooldown: bool = False) -> None:
        super().__init__(message, failure_class=failure_class, retry_after=retry_after)
        self.from_local_cooldown = bool(from_local_cooldown)


class AsrBudgetExhausted(AsrError):
    """A call given a time limit (`transcribe(budget_s=...)`) used it up."""

    def __init__(self, message: str = "", *, throttled: bool = False,
                 failure_class: str = "BUDGET_EXHAUSTED", retry_after: float | None = None,
                 from_local_cooldown: bool = False) -> None:
        super().__init__(message, failure_class=failure_class, retry_after=retry_after)
        self.throttled = throttled
        self.from_local_cooldown = bool(from_local_cooldown)


class AsrThrottledBudgetExhausted(AsrBudgetExhausted, AsrThrottled):
    """Both a time-limited budget exhaustion and a structured provider throttle signal."""

    def __init__(self, message: str = "", *, retry_after: float | None = None,
                 from_local_cooldown: bool = False) -> None:
        AsrBudgetExhausted.__init__(self, message, throttled=True, failure_class="PROVIDER_THROTTLED",
                                    retry_after=retry_after, from_local_cooldown=from_local_cooldown)


class _CapCutQueryRateLimited(AsrError):
    """Internal in-flight poll throttle for CapCut common_task/query (ret=3100); never discards job_id."""

    def __init__(self, message: str, *, ret: object = None, errmsg: str = "") -> None:
        super().__init__(message, failure_class="POLL_THROTTLED_INPLACE")
        self.ret = ret
        self.errmsg = errmsg


def is_throttle_signal(*, http_code: int | None = None, api_code: object = None, msg: str = "") -> bool:
    low = msg.lower()
    return ((http_code in THROTTLE_HTTP)
            or (str(api_code) in {"-509", "3100"} if api_code is not None else False)
            or ("rate limit" in low) or ("too many requests" in low))


@ensure(lambda result: result in ASR_FAILURE_CLASSES)
def classify_asr_failure(
    *,
    error: BaseException | None = None,
    ok: bool = False,
    local_invalid: bool = False,
    budget_expired: bool = False,
    stage: str = "CREATE",
    http_code: int | None = None,
    api_code: object = None,
    msg: str = "",
    poll_rl_streak: int = 0,
    max_query_rl: int = CAPCUT_QUERY_RL_MAX,
    task_state3: bool = False,
    task_attempt: int = 0,
    task_max_tries: int = 4,
    http_attempt: int = 0,
    http_max_tries: int = 4,
) -> str:
    """Total, mutually-exclusive 7-state classifier pi(y) -> AsrFailureClass (idempotent on AsrError)."""
    if ok:
        return "OK"
    if local_invalid:
        return "LOCAL_HANDOFF"
    if error is not None:
        if isinstance(error, AsrError) and getattr(error, "failure_class", None) in ASR_FAILURE_CLASSES:
            return error.failure_class
        if isinstance(error, urllib.error.HTTPError):
            http_code = error.code if http_code is None else http_code
            msg = msg or str(error)
        elif isinstance(error, (TypeError, ValueError, KeyError, AttributeError, AssertionError,
                                FileNotFoundError, IsADirectoryError, NotADirectoryError, PermissionError)):
            return "LOCAL_HANDOFF"
        elif not isinstance(error, (AsrError, OSError, http.client.HTTPException)):
            msg = msg or str(error)
        else:
            msg = msg or str(error)
    if budget_expired:
        return "BUDGET_EXHAUSTED"
    if is_throttle_signal(http_code=http_code, api_code=api_code, msg=msg):
        if stage == "POLL" and poll_rl_streak <= max_query_rl:
            return "POLL_THROTTLED_INPLACE"
        return "PROVIDER_THROTTLED"
    if ((task_state3 and task_attempt < task_max_tries)
            or (http_code in {500, 502, 503, 504} and http_attempt < http_max_tries)):
        return "TASK_RETRYABLE"
    return "PROVIDER_ERROR"


def nonneg_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    val = float(value)
    return val if math.isfinite(val) and val >= 0.0 else 0.0


def nonneg_int(value: object) -> int:
    return value if (isinstance(value, int) and not isinstance(value, bool) and value >= 0) else 0


@ensure(lambda result: (result["failed"] == 0) == (len(result["failed_by"]) == 0))
@ensure(lambda result: result["last"] != "OK" or (result["failed"] == 0 and result["down_until"] == 0.0))
@ensure(lambda result: result["last"] != "RATE_LIMITED" or result["down_until"] == 0.0)
@ensure(lambda result: len(result["failed_by"]) >= 2 or result["down_until"] == 0.0)
def normalize_provider_state(doc: object) -> dict:
    raw = doc if isinstance(doc, dict) else {}
    nb, du = nonneg_float(raw.get("not_before")), nonneg_float(raw.get("down_until"))
    rl_seq, down_seq = nonneg_int(raw.get("rl_seq")), nonneg_int(raw.get("down_seq"))
    last_raw = raw.get("last")
    last = last_raw if isinstance(last_raw, str) and last_raw in VALID_LAST_STATES else "INIT"
    if last == "OK":
        return {"not_before": nb, "last": "OK", "failed": 0, "failed_by": [], "down_until": 0.0,
                "rl_seq": rl_seq, "down_seq": down_seq}
    raw_fb = raw.get("failed_by")
    fb0 = sorted({c for c in raw_fb if isinstance(c, str) and c})[-MAX_CALLERS:] if isinstance(raw_fb, list) else []
    f0 = nonneg_int(raw.get("failed"))
    failed, failed_by = (0, []) if (f0 == 0 or not fb0) else (max(f0, len(fb0)), fb0)
    if last == "RATE_LIMITED" or len(failed_by) < 2:
        du = 0.0
    return {"not_before": nb, "last": last, "failed": failed, "failed_by": failed_by, "down_until": du,
            "rl_seq": rl_seq, "down_seq": down_seq}


def serialize_provider_state(state: dict) -> str:
    return json.dumps(normalize_provider_state(state), sort_keys=True, separators=(",", ":"))


@require(lambda min_interval_s, cooldown_s, down_after: min_interval_s > 0 and cooldown_s >= min_interval_s and down_after >= 0)
@ensure(lambda state, event_class, result: result[0]["rl_seq"] == normalize_provider_state(state)["rl_seq"] + (
    1 if (event_class == "PROVIDER_THROTTLED" and result[1] != "PROVIDER_DOWN") else 0))
@ensure(lambda state, event_class, result: event_class != "LOCAL_HANDOFF" or (
    result[0]["failed"] == normalize_provider_state(state)["failed"]
    and result[0]["rl_seq"] == normalize_provider_state(state)["rl_seq"]))
def transition_provider_state(
    state: object, event_class: str, caller: str, now: float, *,
    min_interval_s: float, cooldown_s: float, down_after: int, retry_after: float | None = None,
) -> tuple[dict, str]:
    s = normalize_provider_state(state)
    now_f = float(now)
    if now_f < s["down_until"]:
        return s, "PROVIDER_DOWN"
    s_act = {**s, "down_until": 0.0}
    if event_class == "OK":
        return ({"not_before": now_f + min_interval_s, "last": "OK", "failed": 0, "failed_by": [],
                 "down_until": 0.0, "rl_seq": s_act["rl_seq"], "down_seq": s_act["down_seq"]}, "OK")
    if event_class == "PROVIDER_THROTTLED":
        ra = nonneg_float(retry_after) if retry_after is not None else 0.0
        c_eff = max(cooldown_s, min(RETRY_AFTER_MAX_S, ra))
        return ({**s_act, "not_before": max(s_act["not_before"], now_f + c_eff),
                 "last": "RATE_LIMITED", "down_until": 0.0, "rl_seq": s_act["rl_seq"] + 1}, "RATE_LIMITED")
    if event_class == "LOCAL_HANDOFF":
        return s_act, "LOCAL_FAULT"
    if event_class == "BUDGET_EXHAUSTED":
        return ({**s_act, "not_before": max(s_act["not_before"], now_f + min_interval_s),
                 "last": "ERROR", "down_until": 0.0}, "PROVIDER_ERROR")
    fb_next = sorted({*s_act["failed_by"], *([caller] if caller else [])})[-MAX_CALLERS:]
    f_next = (s_act["failed"] + 1) if fb_next else 0
    down = bool(down_after > 0 and f_next >= down_after and len(fb_next) >= 2)
    return ({"not_before": now_f + min_interval_s, "last": "ERROR", "failed": f_next, "failed_by": fb_next,
             "down_until": (now_f + cooldown_s) if down else 0.0,
             "rl_seq": s_act["rl_seq"], "down_seq": s_act["down_seq"] + (1 if down else 0)}, "PROVIDER_ERROR")


def read_provider_state(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return normalize_provider_state(raw)


def atomic_write_state(path: Path, state: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(serialize_provider_state(state), encoding="utf-8")
    os.replace(tmp, path)


def pacer_state_dirs(cooldown_parent: Path) -> list[Path]:
    dirs: list[Path] = []
    for env_key in ("FREE_ASR_SERIAL_LOCK_DIR", "FREE_ASR_COOLDOWN_DIR"):
        if val := os.environ.get(env_key):
            p = Path(val)
            if p not in dirs:
                dirs.append(p)
    if cooldown_parent not in dirs:
        dirs.append(cooldown_parent)
    return dirs


def provider_down_left(provider: str, cooldown_parent: Path, now: float) -> float:
    best = 0.0
    for d in pacer_state_dirs(cooldown_parent):
        sp = d / f"{provider}.json"
        if sp.is_file():
            st = read_provider_state(sp)
            if st["down_until"] > 0:
                best = max(best, st["down_until"] - now)
    return best


def serial_paced_call(
    provider: str,
    fn,
    *,
    now_fn,
    pause_fn,
    until_var,
    held_locks: threading.local | set[str],
    cooldown_file_fn: Callable[[str], Path] | None = None,
):
    import fcntl

    def _call_provider():
        try:
            return fn()
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            raise AsrError(
                f"{provider}: malformed upstream response ({type(exc).__name__}: {exc})",
                failure_class="PROVIDER_ERROR",
            ) from exc

    tdict = threading.current_thread().__dict__
    held: set[str] = tdict.setdefault("_free_asr_held_locks", set())
    paced: set[str] = tdict.setdefault("_free_asr_paced_providers", set())
    lock_root = os.environ.get("FREE_ASR_SERIAL_LOCK_DIR")
    if not lock_root or provider in paced:
        return _call_provider()
    root = Path(lock_root)
    resolved_lock = str((root / f"{provider}.lock").resolve())
    base_key = f"{root.resolve()}:{provider}"
    if isinstance(held_locks, threading.local):
        locks: set[str] = held_locks.__dict__.setdefault("keys", set())
        lock_key = base_key
    else:
        locks, lock_key = held_locks, f"{threading.get_ident()}:{base_key}"
    if resolved_lock in held or lock_key in locks:
        return _call_provider()

    def _cooldown_until(root_dir: Path) -> float:
        cd_name = f"free-asr-{provider}-cooldown.json"
        cd_paths = [d / cd_name for d in pacer_state_dirs(root_dir)]
        cd_paths.append((cooldown_file_fn or (lambda _p: root_dir / cd_name))(provider))
        best = 0.0
        for p in dict.fromkeys(cd_paths):
            try:
                best = max(best, nonneg_float(json.loads(p.read_text(encoding="utf-8")).get("until")))
            except (OSError, ValueError, AttributeError):
                continue
        return best

    root.mkdir(parents=True, exist_ok=True)
    state_path = root / f"{provider}.json"
    if provider in LOCAL_PROVIDERS:
        raw_gap = float(os.environ.get("FREE_ASR_MIN_INTERVAL_S", str(LOCAL_MIN_INTERVAL_S)))
        min_gap = min(max(1e-3, raw_gap), LOCAL_MIN_INTERVAL_S)
    else:
        min_gap = max(1.0, float(os.environ.get("FREE_ASR_MIN_INTERVAL_S", "60.0")))
    cooldown_s = max(min_gap, float(os.environ.get("FREE_ASR_COOLDOWN_S", "900.0")))
    down_after = max(0, int(os.environ.get("FREE_ASR_DOWN_AFTER", "4")))
    caller = os.environ.get("FREE_ASR_CALLER") or f"pid:{os.getpid()}"
    while True:
        wait_outside = 0.0
        with open(root / f"{provider}.lock", "a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            locks.add(lock_key)
            held.add(resolved_lock)
            paced.add(provider)
            try:
                doc = read_provider_state(state_path)
                now = now_fn()
                if now < doc["down_until"]:
                    raise AsrError(f"{provider} is marked down for {doc['down_until'] - now:.0f}s",
                                   failure_class="PROVIDER_ERROR")
                cd_wait = max(0.0, _cooldown_until(root) - now)
                nb_wait = doc["not_before"] - now
                wait = max(nb_wait, cd_wait)
                if wait > 0:
                    if ((doc["last"] == "RATE_LIMITED" and nb_wait > 0) or cd_wait > 0) and until_var.get() is not None:
                        raise AsrThrottled(
                            f"{provider} is cooling down for {wait:.0f}s more",
                            retry_after=wait,
                            from_local_cooldown=True,
                        )
                    wait_outside = wait
                else:
                    try:
                        res = _call_provider()
                    except Exception as exc:
                        if getattr(exc, "from_local_cooldown", False) or getattr(exc, "unconfigured", False):
                            raise
                        ev_cls = classify_asr_failure(error=exc)
                        nxt, _ = transition_provider_state(
                            doc, ev_cls, caller, now_fn(), min_interval_s=min_gap,
                            cooldown_s=cooldown_s, down_after=down_after,
                            retry_after=getattr(exc, "retry_after", None))
                        atomic_write_state(state_path, nxt)
                        raise
                    nxt, _ = transition_provider_state(
                        doc, "OK", caller, now_fn(), min_interval_s=min_gap,
                        cooldown_s=cooldown_s, down_after=down_after)
                    atomic_write_state(state_path, nxt)
                    return res
            finally:
                paced.discard(provider)
                held.discard(resolved_lock)
                locks.discard(lock_key)
                fcntl.flock(fh, fcntl.LOCK_UN)
        pause_fn(wait_outside)


def retry_after_seconds(headers: dict | object, now_fn) -> float | None:
    import email.utils
    getter = getattr(headers, "get", None)
    value = (getter("Retry-After") if callable(getter) else None) or ""
    try:
        v = float(str(value))
        return max(0.0, v) if math.isfinite(v) else None
    except ValueError:
        pass
    try:
        return max(0.0, email.utils.parsedate_to_datetime(str(value)).timestamp() - now_fn())
    except (TypeError, ValueError):
        return None


def clamp_span_ms(start_ms: int, end_ms: int, ceiling_ms: int | None) -> tuple[int, int]:
    end_c = end_ms if ceiling_ms is None else max(0, min(end_ms, ceiling_ms))
    return (start_ms if ceiling_ms is None else max(0, min(start_ms, end_c))), end_c


def probe_media_duration_ms(sound: bytes) -> int | None:
    import subprocess
    if not (len(sound) >= 64 and (sound.startswith((b"ID3", b"RIFF", b"fLaC", b"OggS"))
                                  or (sound[0] == 0xFF and (sound[1] & 0xE0) == 0xE0) or sound[4:8] == b"ftyp")):
        return None
    try:
        proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                               "-of", "default=noprint_wrappers=1:nokey=1", "-"],
                              input=sound, capture_output=True, timeout=15.0, check=False)
        val = float(proc.stdout.decode("utf-8", errors="replace").strip())
        return max(500, int(round(val * 1000.0))) if val > 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def extract_upstream_constants(sources: dict[str, str]) -> dict[str, str]:
    import re
    patterns = {
        "base_url": ("app/capcut/stt_common.py", r'BASE_URL\s*=\s*"([^"]+)"'),
        "aid": ("app/capcut/device.py", r'"aid"\s*:\s*"([^"]+)"'),
        "appvr": ("app/capcut/device.py", r'"appvr"\s*:\s*"([^"]+)"'),
        "pf": ("app/capcut/device.py", r'"pf"\s*:\s*"([^"]+)"'),
        "vod_region": ("app/capcut/signing.py", r'VOD_REGION\s*=\s*"([^"]+)"'),
        "upload_biz": ("app/capcut/stt.py", r'"biz"\s*:\s*"(cc_[^"]+)"'),
        "upload_key_version": ("app/capcut/stt.py", r'"key_version"\s*:\s*"([^"]+)"'),
        "req_key": ("app/capcut/stt_common.py", r'"req_key"\s*:\s*"([^"]+)"'),
        "task_version": ("app/capcut/stt_common.py", r'"task_version"\s*:\s*"([^"]+)"'),
    }
    found = {k: m.group(1) for k, (rel, pat) in patterns.items() if (m := re.search(pat, sources.get(rel, "")))}
    if (sm := re.search(r'f"([0-9a-fA-F]+)\|\{path\[-7:\]\}\|.*\|([0-9a-fA-F]+)"', sources.get("app/capcut/signing.py", ""))):
        found["sign_prefix"], found["sign_suffix"] = sm.group(1), sm.group(2)
    return found


def _parse_bool_flag(raw: str | None) -> bool | None:
    if raw is None:
        return None
    low = raw.strip().lower()
    if low in {"1", "true", "yes", "on"}:
        return True
    if low in {"0", "false", "no", "off"}:
        return False
    return None


def is_bcut_enabled(environ: dict[str, str] | None = None) -> bool:
    """Resolve `bcut_enabled` from `MANUAL_LANE_BCUT_ENABLED` env or `lane_rules.json` (`asr.bcut_enabled`)."""
    env = os.environ if environ is None else environ
    override = _parse_bool_flag(env.get("MANUAL_LANE_BCUT_ENABLED"))
    if override is not None:
        return override
    rules_path = Path(
        env.get("MANUAL_LANE_RULES")
        or (Path(__file__).resolve().parents[1] / "assets" / "manual_lane" / "lane_rules.json")
    )
    if rules_path.is_file():
        try:
            doc = json.loads(rules_path.read_text(encoding="utf-8"))
            asr = doc.get("asr") if isinstance(doc, dict) else None
            if isinstance(asr, dict) and "bcut_enabled" in asr:
                return bool(asr["bcut_enabled"])
        except (OSError, ValueError):
            pass
    return False


def resolve_provider_chain(
    provider: str,
    auto_chain: list[str] | tuple[str, ...],
    *,
    bcut_enabled: bool | None = None,
) -> list[str]:
    """Resolve provider chain respecting `bcut_enabled` (guarantees 0 `bcut` calls when disabled)."""
    enabled = is_bcut_enabled() if bcut_enabled is None else bool(bcut_enabled)
    if provider == "auto":
        if enabled:
            chain = list(auto_chain)
        else:
            chain = [p for p in auto_chain if p != "bcut"]
            if "local_xasr" not in chain:
                chain.append("local_xasr")
        if not chain:
            raise ValueError("empty provider chain")
        return chain
    raw = [p.strip() for p in provider.split(",") if p.strip()]
    if not raw:
        raise ValueError("empty provider chain")
    if not enabled and "bcut" in raw:
        if all(p == "bcut" for p in raw):
            raise AsrError("bcut disabled by bcut_enabled=false", failure_class="PROVIDER_ERROR")
        filtered = [p for p in raw if p != "bcut"]
        if "local_xasr" not in filtered:
            filtered.append("local_xasr")
        return filtered
    return raw
