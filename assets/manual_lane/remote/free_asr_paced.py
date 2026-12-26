#!/usr/bin/env python3
"""free_asr_paced.py CUT ASR_DIR STATE_DIR MIN_INTERVAL_S COOLDOWN_S ATTEMPTS RATE_LIMIT_ATTEMPTS PROVIDER... :
whole-clip BCUT / jianying recognition through the deployed repo's scripts/free_asr_client.py, paced (U152).

One pace for every clip and process on the host:
- one call per provider at a time (flock per provider under STATE_DIR), at least MIN_INTERVAL_S after the previous call;
- rate-limited cooling sleeps happen OUTSIDE flock, with monotonic epoch counter `rl_seq` broadcasting probe results so
  N concurrent processes share cooldown windows and terminate in O(K_rl * COOLDOWN_S) << 6300s;
- non-rate-limit failures from >=2 distinct callers reaching `down_after` mark the provider down for COOLDOWN_S with
  monotonic `down_seq`; after cooldown expires, one half-open probe is allowed (a failed probe re-locks down_until);
- both single-provider (Step 3) and fallback-chain calls pass budget_s=900.0 so client-side rate-limit backoff does not
  sleep 1500s inside flock.
Prints FREE_ASR <p> OK|FAILED|RATE_LIMITED|PROVIDER_DOWN per provider.
"""
from __future__ import annotations

import fcntl
import functools
import importlib
import inspect
import json
import math
import os
import re
import sys
import threading
import time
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

sys.dont_write_bytecode = True
_REMOTE_REPO = os.environ.get("MANUAL_LANE_REMOTE_REPO")
if _REMOTE_REPO and _REMOTE_REPO not in sys.path:
    sys.path.insert(0, _REMOTE_REPO)
try:
    from scripts._free_asr_state import LOCAL_MIN_INTERVAL_S, LOCAL_PROVIDERS
except ImportError:  # standalone remote execution without repo root on sys.path
    LOCAL_PROVIDERS = frozenset({"local_xasr"})
    LOCAL_MIN_INTERVAL_S = 0.5
MAX_CALLERS = 8        # how many distinct failing callers the state keeps (two are enough to mark a provider down)
RETRY_AFTER_MAX_S = 900.0
VALID_LAST_STATES = frozenset({"INIT", "OK", "RATE_LIMITED", "ERROR"})
RATE_LIMITED = re.compile(
    r"HTTP (?:Error )?(?:412|429)\b|^HTTP (?:412|429)\b|\b(?:412|429)\b.*(?:Too Many|rubick-interface|HTTP)"
    r"|code -509|\bret=3100\b|task rate limit|Too Many Requests|AsrThrottled|still throttled",
    re.IGNORECASE,
)


class ProviderDown(RuntimeError):
    """The provider failed `down_after` times in a row (>=2 clips) and its cooldown has not passed: no call was made."""

    def __init__(self, message: str, *, wait_s: float = 0.0, down_seq: int = 0) -> None:
        super().__init__(message)
        self.wait_s = max(0.0, float(wait_s))
        self.down_seq = max(0, int(down_seq))


class CoolingRateLimit(RuntimeError):
    """The provider is in host-wide rate-limit cooldown; caller should fall back or sleep outside flock."""

    def __init__(self, message: str, *, wait_s: float = 0.0, rl_seq: int = 0) -> None:
        super().__init__(message)
        self.wait_s = max(0.0, float(wait_s))
        self.rl_seq = max(0, int(rl_seq))


def _nonneg_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    val = float(value)
    return val if math.isfinite(val) and val >= 0.0 else 0.0


def _nonneg_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value >= 0 else 0


@ensure(lambda result: (result["failed"] == 0) == (len(result["failed_by"]) == 0))
@ensure(lambda result: result["last"] != "OK" or (result["failed"] == 0 and result["down_until"] == 0.0))
@ensure(lambda result: result["last"] != "RATE_LIMITED" or result["down_until"] == 0.0)
@ensure(lambda result: len(result["failed_by"]) >= 2 or result["down_until"] == 0.0)
def normalize_provider_state(doc: object) -> dict:
    """Idempotent projection Pi(S_p^raw) -> canonical provider state dict."""
    raw = doc if isinstance(doc, dict) else {}
    not_before = _nonneg_float(raw.get("not_before"))
    down_until = _nonneg_float(raw.get("down_until"))
    rl_seq = _nonneg_int(raw.get("rl_seq"))
    down_seq = _nonneg_int(raw.get("down_seq"))
    last_raw = raw.get("last")
    last = str(last_raw) if isinstance(last_raw, str) and last_raw in VALID_LAST_STATES else "INIT"
    if last == "OK":
        return {"not_before": not_before, "last": "OK", "failed": 0, "failed_by": [],
                "down_until": 0.0, "rl_seq": rl_seq, "down_seq": down_seq}
    raw_fb = raw.get("failed_by")
    fb0 = sorted({c for c in raw_fb if isinstance(c, str) and c})[-MAX_CALLERS:] if isinstance(raw_fb, list) else []
    f0 = _nonneg_int(raw.get("failed"))
    if f0 == 0 or not fb0:
        failed, failed_by = 0, []
    else:
        failed, failed_by = max(f0, len(fb0)), fb0
    if last == "RATE_LIMITED" or len(failed_by) < 2:
        down_until = 0.0
    return {"not_before": not_before, "last": last, "failed": failed, "failed_by": failed_by,
            "down_until": down_until, "rl_seq": rl_seq, "down_seq": down_seq}


def serialize_provider_state(state: dict) -> str:
    return json.dumps(normalize_provider_state(state), sort_keys=True, separators=(",", ":"))


@require(lambda min_interval_s, cooldown_s, down_after: min_interval_s > 0 and cooldown_s >= min_interval_s and down_after >= 0)
@ensure(lambda state, event_class, result: result[0]["rl_seq"] == normalize_provider_state(state)["rl_seq"] + (
    1 if (event_class == "PROVIDER_THROTTLED" and result[1] != "PROVIDER_DOWN") else 0))
@ensure(lambda state, event_class, result: event_class != "LOCAL_HANDOFF" or (
    result[0]["failed"] == normalize_provider_state(state)["failed"]
    and result[0]["rl_seq"] == normalize_provider_state(state)["rl_seq"]))
def transition_provider_state(
    state: object,
    event_class: str,
    caller: str,
    now: float,
    *,
    min_interval_s: float,
    cooldown_s: float,
    down_after: int,
    retry_after: float | None = None,
) -> tuple[dict, str]:
    """Pure state transition delta(Pi(S_p), e, caller, t) -> (S'_p, outcome)."""
    s = normalize_provider_state(state)
    now_f = float(now)
    if now_f < s["down_until"]:
        return s, "PROVIDER_DOWN"
    s_act = {**s, "down_until": 0.0}
    if event_class == "OK":
        return ({"not_before": now_f + min_interval_s, "last": "OK", "failed": 0, "failed_by": [],
                 "down_until": 0.0, "rl_seq": s_act["rl_seq"], "down_seq": s_act["down_seq"]}, "OK")
    if event_class == "PROVIDER_THROTTLED":
        ra = _nonneg_float(retry_after) if retry_after is not None else 0.0
        c_eff = max(cooldown_s, min(RETRY_AFTER_MAX_S, ra))
        rl_next = s_act["rl_seq"] + 1
        return ({**s_act, "not_before": max(s_act["not_before"], now_f + c_eff),
                 "last": "RATE_LIMITED", "down_until": 0.0, "rl_seq": rl_next}, "RATE_LIMITED")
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


def rate_limited(error: BaseException) -> bool:
    if isinstance(error, CoolingRateLimit):
        return True
    if getattr(error, "failure_class", None) == "PROVIDER_THROTTLED":
        return True
    if any(cls.__name__ == "AsrThrottled" for cls in type(error).__mro__):
        return True
    return bool(RATE_LIMITED.search(f"{type(error).__name__}: {error}"))


def _classify_pacer_error(error: BaseException) -> str:
    if rate_limited(error):
        return "PROVIDER_THROTTLED"
    cls = getattr(error, "failure_class", None)
    if cls in {"LOCAL_HANDOFF", "BUDGET_EXHAUSTED", "PROVIDER_ERROR", "TASK_RETRYABLE"}:
        return str(cls)
    if isinstance(error, (TypeError, ValueError, KeyError, AttributeError, AssertionError,
                          FileNotFoundError, IsADirectoryError, NotADirectoryError, PermissionError)):
        return "LOCAL_HANDOFF"
    return "PROVIDER_ERROR"


def _atomic_write_state(path: Path, state: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(serialize_provider_state(state), encoding="utf-8")
    os.replace(tmp, path)


class Pacer:
    """Serial calls per provider with lock-free cooling sleeps and atomic cross-process state transitions."""

    def __init__(self, state_dir: Path, *, min_interval_s: float, cooldown_s: float, down_after: int = 0, caller: str = "",
                 clock=time.time, sleep=time.sleep):
        self.state_dir = Path(state_dir)
        self.min_interval_s, self.cooldown_s = float(min_interval_s), float(cooldown_s)
        self.down_after, self.caller = int(down_after), str(caller)
        self.clock, self.sleep = clock, sleep
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def _state(self, provider: str) -> Path:
        return self.state_dir / f"{provider}.json"

    def read_state(self, provider: str) -> dict:
        try:
            raw = json.loads(self._state(provider).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        return normalize_provider_state(raw)

    def _cooldown_file_until(self, provider: str) -> float:
        path = self.state_dir / f"free-asr-{provider}-cooldown.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0.0
        return _nonneg_float(raw.get("until")) if isinstance(raw, dict) else 0.0

    def rate_limit_wait_left(self, provider: str) -> float:
        doc = self.read_state(provider)
        now = self.clock()
        rl_wait = max(0.0, doc["not_before"] - now) if doc["last"] == "RATE_LIMITED" else 0.0
        cd_wait = max(0.0, self._cooldown_file_until(provider) - now)
        return max(rl_wait, cd_wait)

    def down_wait_left(self, provider: str) -> float:
        doc = self.read_state(provider)
        return max(0.0, doc["down_until"] - self.clock())

    def call(self, provider: str, fn, *, skip_rate_limit_wait: bool = False):
        """Phase I lock-free wait + Phase II single-flight RPC under flock with atomic state transition."""
        lock_path = self.state_dir / f"{provider}.lock"
        lock_key = str(lock_path.resolve())
        tdict = threading.current_thread().__dict__
        held: set[str] = tdict.setdefault("_free_asr_held_locks", set())
        paced: set[str] = tdict.setdefault("_free_asr_paced_providers", set())
        if lock_key in held or provider in paced:
            try:
                return fn(), None
            except Exception as exc:  # noqa: BLE001
                return None, exc
        state_path = self._state(provider)
        while True:
            wait_outside = 0.0
            with open(lock_path, "a", encoding="utf-8") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                held.add(lock_key)
                try:
                    doc = self.read_state(provider)
                    now = self.clock()
                    if now < doc["down_until"]:
                        left = doc["down_until"] - now
                        return None, ProviderDown(
                            f"{provider} failed {doc['failed']} times in a row; down for another {left:.0f}s",
                            wait_s=left, down_seq=doc["down_seq"],
                        )
                    cd_wait = max(0.0, self._cooldown_file_until(provider) - now)
                    nb_wait = doc["not_before"] - now
                    wait = max(nb_wait, cd_wait)
                    if wait > 0:
                        is_rl_wait = (doc["last"] == "RATE_LIMITED" and nb_wait > 0) or (cd_wait > 0)
                        if is_rl_wait and skip_rate_limit_wait:
                            return None, CoolingRateLimit(
                                f"{provider} still throttled for {wait:.0f}s",
                                wait_s=wait, rl_seq=doc["rl_seq"],
                            )
                        wait_outside = wait
                    else:
                        paced.add(provider)
                        try:
                            result, error = fn(), None
                        except Exception as exc:  # noqa: BLE001
                            result, error = None, exc
                        finally:
                            paced.discard(provider)
                        if error is not None and getattr(error, "from_local_cooldown", False):
                            wait_s = max(1.0, _nonneg_float(getattr(error, "retry_after", None)) or 1.0)
                            return None, CoolingRateLimit(
                                str(error), wait_s=wait_s, rl_seq=doc["rl_seq"],
                            )
                        if error is not None and getattr(error, "unconfigured", False):
                            return None, error
                        ev_cls = "OK" if error is None else _classify_pacer_error(error)
                        ra = getattr(error, "retry_after", None) if error is not None else None
                        eff_min_interval = (
                            min(self.min_interval_s, LOCAL_MIN_INTERVAL_S)
                            if provider in LOCAL_PROVIDERS
                            else self.min_interval_s
                        )
                        next_state, _ = transition_provider_state(
                            doc, ev_cls, self.caller, self.clock(),
                            min_interval_s=eff_min_interval, cooldown_s=self.cooldown_s,
                            down_after=self.down_after, retry_after=ra,
                        )
                        _atomic_write_state(state_path, next_state)
                        return result, error
                finally:
                    held.discard(lock_key)
                    fcntl.flock(lock, fcntl.LOCK_UN)
            self.sleep(wait_outside)


def run_provider(provider: str, fn, pacer: Pacer, *, attempts: int, rate_limit_attempts: int, log=print):
    """Call one provider under the pacer using epoch-merged `rl_seq` counting and lock-free cooling sleeps."""
    failures = 0
    rl_anchor = pacer.read_state(provider)["rl_seq"]
    while True:
        st_now = pacer.read_state(provider)
        if st_now["rl_seq"] - rl_anchor >= rate_limit_attempts:
            return None, "RATE_LIMITED"
        result, error = pacer.call(provider, fn, skip_rate_limit_wait=True)
        if isinstance(error, ProviderDown):
            log(f"{provider}: down, not asked: {error}")
            return None, "PROVIDER_DOWN"
        if isinstance(error, CoolingRateLimit):
            rl_count = error.rl_seq - rl_anchor
            if rl_count >= rate_limit_attempts:
                return None, "RATE_LIMITED"
            log(f"{provider}: cooling down ({rl_count}/{rate_limit_attempts}), waiting {error.wait_s:.0f}s")
            pacer.sleep(error.wait_s or 1.0)
            continue
        if error is None:
            log(f"{provider}: OK")
            return result, "OK"
        if getattr(error, "unconfigured", False):
            log(f"{provider}: unconfigured (fast-fail): {error}")
            return None, "FAILED"
        if _classify_pacer_error(error) == "LOCAL_HANDOFF":
            log(f"{provider}: local fault (no retry): {type(error).__name__}: {error}")
            return None, "FAILED"
        if rate_limited(error):
            rl_count = pacer.read_state(provider)["rl_seq"] - rl_anchor
            log(f"{provider}: rate limited ({rl_count}/{rate_limit_attempts}): {error}")
            if rl_count >= rate_limit_attempts:
                return None, "RATE_LIMITED"
            continue
        failures += 1
        log(f"{provider}: failed ({failures}/{attempts}): {type(error).__name__}: {error}")
        if failures >= attempts:
            return None, "FAILED"
        pacer.sleep(10 * failures)


def _chain_wait_left(pacer: Pacer, provider: str, local_wait_until: dict[str, float] | None = None) -> float:
    extra = max(0.0, local_wait_until.get(provider, 0.0) - pacer.clock()) if local_wait_until else 0.0
    return max(pacer.rate_limit_wait_left(provider), pacer.down_wait_left(provider), extra)


def _chain_verdict(terminal: dict[str, str]) -> str:
    if "RATE_LIMITED" in terminal.values():
        return "RATE_LIMITED"
    if "FAILED" in terminal.values():
        return "FAILED"
    return "PROVIDER_DOWN"


def _handle_chain_error(
    provider: str,
    error: BaseException,
    pacer: Pacer,
    *,
    rl_anchor: dict[str, int],
    down_anchor: dict[str, int],
    err_tries: dict[str, int],
    terminal: dict[str, str],
    local_wait_until: dict[str, float],
    attempts: int,
    rate_limit_attempts: int,
    others_ready: bool,
    log,
) -> bool:
    if isinstance(error, ProviderDown):
        log(f"{provider}: down, trying fallback: {error}")
        if error.down_seq > down_anchor[provider]:
            terminal[provider] = "PROVIDER_DOWN"
        return False
    if isinstance(error, CoolingRateLimit):
        if error.rl_seq - rl_anchor[provider] >= rate_limit_attempts:
            terminal[provider] = "RATE_LIMITED"
        else:
            local_wait_until[provider] = max(local_wait_until[provider], pacer.clock() + (error.wait_s or 1.0))
        return False
    if getattr(error, "unconfigured", False):
        log(f"{provider}: unconfigured (fast-fail): {error}")
        terminal[provider] = "FAILED"
        return False
    if _classify_pacer_error(error) == "LOCAL_HANDOFF":
        log(f"{provider}: local fault (no retry): {type(error).__name__}: {error}")
        terminal[provider] = "FAILED"
        return False
    if rate_limited(error):
        rl_count = pacer.read_state(provider)["rl_seq"] - rl_anchor[provider]
        log(f"{provider}: rate limited ({rl_count}/{rate_limit_attempts}): {error}")
        if rl_count >= rate_limit_attempts:
            terminal[provider] = "RATE_LIMITED"
        return False
    err_tries[provider] += 1
    log(f"{provider}: failed ({err_tries[provider]}/{attempts}): {type(error).__name__}: {error}")
    if err_tries[provider] >= attempts:
        terminal[provider] = "FAILED"
        return False
    if pacer.down_wait_left(provider) > 0 and pacer.read_state(provider)["down_seq"] > down_anchor[provider]:
        terminal[provider] = "PROVIDER_DOWN"
        return False
    if not others_ready:
        pacer.sleep(10 * err_tries[provider])
        return True
    return False


def _run_chain_pass(
    chain: list[str],
    fn_for,
    pacer: Pacer,
    *,
    rl_anchor: dict[str, int],
    down_anchor: dict[str, int],
    err_tries: dict[str, int],
    terminal: dict[str, str],
    local_wait_until: dict[str, float],
    attempts: int,
    rate_limit_attempts: int,
    log,
):
    slept_for_error = False
    for idx, provider in enumerate(chain):
        if provider in terminal:
            continue
        st_pre = pacer.read_state(provider)
        if st_pre["rl_seq"] - rl_anchor[provider] >= rate_limit_attempts:
            terminal[provider] = "RATE_LIMITED"
            continue
        if pacer.down_wait_left(provider) > 0:
            if st_pre["down_seq"] > down_anchor[provider]:
                terminal[provider] = "PROVIDER_DOWN"
            continue
        others_ready = any(
            q != provider and q not in terminal and _chain_wait_left(pacer, q, local_wait_until) <= 0
            for q in chain
        )
        rl_wait = max(pacer.rate_limit_wait_left(provider), max(0.0, local_wait_until[provider] - pacer.clock()))
        if rl_wait > 0:
            if others_ready:
                log(f"{provider}: cooling down, falling back immediately")
            continue
        result, error = pacer.call(provider, fn_for(provider), skip_rate_limit_wait=True)
        if error is None:
            local_wait_until[provider] = 0.0
            log(f"{provider}: OK" + (f" (fallback for {chain[0]})" if idx else ""))
            return (result, provider, "OK"), slept_for_error
        if _handle_chain_error(
            provider, error, pacer,
            rl_anchor=rl_anchor, down_anchor=down_anchor, err_tries=err_tries, terminal=terminal,
            local_wait_until=local_wait_until, attempts=attempts,
            rate_limit_attempts=rate_limit_attempts, others_ready=others_ready, log=log,
        ):
            slept_for_error = True
    return None, slept_for_error


def run_fallback_chain(chain: list[str], fn_for, pacer: Pacer, *, attempts: int, rate_limit_attempts: int, log=print):
    """Try providers in `chain` in order with epoch-merged `rl_seq` and half-open `down_seq` recovery."""
    rl_anchor = {p: pacer.read_state(p)["rl_seq"] for p in chain}
    down_anchor = {p: pacer.read_state(p)["down_seq"] for p in chain}
    err_tries = {p: 0 for p in chain}
    local_wait_until = {p: 0.0 for p in chain}
    terminal: dict[str, str] = {}
    while True:
        for p in chain:
            if p not in terminal and pacer.read_state(p)["rl_seq"] - rl_anchor[p] >= rate_limit_attempts:
                terminal[p] = "RATE_LIMITED"
        active = [p for p in chain if p not in terminal]
        if not active:
            return None, chain[0], _chain_verdict(terminal)
        if all(pacer.down_wait_left(p) > 0 for p in active):
            for p in active:
                terminal[p] = "PROVIDER_DOWN"
            continue
        waits = {p: _chain_wait_left(pacer, p, local_wait_until) for p in active}
        if all(w > 0 for w in waits.values()):
            wait = min(waits.values())
            log(f"{','.join(active)}: all cooling down, waiting {wait:.0f}s for earliest provider")
            pacer.sleep(wait)
            continue
        found, slept_for_error = _run_chain_pass(
            chain, fn_for, pacer,
            rl_anchor=rl_anchor, down_anchor=down_anchor, err_tries=err_tries, terminal=terminal,
            local_wait_until=local_wait_until, attempts=attempts,
            rate_limit_attempts=rate_limit_attempts, log=log,
        )
        if found is not None:
            return found
        active_after = [p for p in chain if p not in terminal]
        if (active_after and not slept_for_error
                and all(_chain_wait_left(pacer, p, local_wait_until) <= 0 for p in active_after)
                and any(err_tries[p] > 0 for p in active_after)):
            pacer.sleep(10 * max(1, min(err_tries[p] for p in active_after)))


def main(argv: list[str]) -> int:
    cut, asr_dir, state_dir = Path(argv[1]), Path(argv[2]), Path(argv[3])
    os.environ["FREE_ASR_COOLDOWN_DIR"] = str(state_dir)
    os.environ.pop("FREE_ASR_SERIAL_LOCK_DIR", None)
    min_interval_s, cooldown_s, attempts, rl_attempts = float(argv[4]), float(argv[5]), int(argv[6]), int(argv[7])
    providers: list[str] = []
    idx = 8
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--hotwords" and idx + 1 < len(argv):
            os.environ["FREE_ASR_XASR_HOTWORDS_FILE"] = argv[idx + 1]
            idx += 2
            continue
        if arg.startswith("--hotwords="):
            os.environ["FREE_ASR_XASR_HOTWORDS_FILE"] = arg.split("=", 1)[1]
            idx += 1
            continue
        providers.append(arg)
        idx += 1
    if os.environ["MANUAL_LANE_REMOTE_REPO"] not in sys.path:     # once per process, not once per call
        sys.path.insert(0, os.environ["MANUAL_LANE_REMOTE_REPO"])
    from scripts import (
        free_asr_client as fac,
    )

    asr_dir.mkdir(parents=True, exist_ok=True)
    sound = fac.extract_audio_mp3(cut)
    pacer = Pacer(state_dir, min_interval_s=min_interval_s, cooldown_s=cooldown_s, down_after=attempts,
                  caller=str(asr_dir.resolve()))
    statuses: dict[str, str] = {}

    def one(spec: str) -> None:
        chain = [p.strip() for p in spec.split(",") if p.strip()]
        slot = chain[0]
        with open(asr_dir / f"{slot}.log", "w", encoding="utf-8") as logf:
            def log(line: str) -> None:
                logf.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
                logf.flush()

            if len(chain) == 1:
                result, status = run_provider(slot, lambda: fac.transcribe(sound, slot, budget_s=900.0), pacer,
                                              attempts=attempts, rate_limit_attempts=rl_attempts, log=log)
            else:
                result, chosen, status = run_fallback_chain(
                    chain,
                    lambda p: (lambda: fac.transcribe(sound, p, budget_s=900.0)),
                    pacer,
                    attempts=attempts,
                    rate_limit_attempts=rl_attempts,
                    log=log,
                )
                if isinstance(result, dict) and chosen != slot:
                    result.setdefault("fallback_from", slot)
        if result is not None:
            (asr_dir / f"{slot}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1),
                                                  encoding="utf-8")
            (asr_dir / f"{slot}.srt").write_text(fac.to_srt(result, 0), encoding="utf-8")
        statuses[slot] = status

    threads = [threading.Thread(target=one, args=(p,)) for p in providers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for spec in providers:
        slot = spec.split(",", 1)[0].strip()
        print(f"FREE_ASR {slot} {statuses.get(slot, 'FAILED')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
