#!/usr/bin/env python3
"""free_asr_paced.py CUT ASR_DIR STATE_DIR MIN_INTERVAL_S COOLDOWN_S ATTEMPTS RATE_LIMIT_ATTEMPTS PROVIDER... :
whole-clip BCUT / jianying recognition through the deployed repo's scripts/free_asr_client.py, paced (U152).

the channel's request  Inside one call the client itself waits out bcut's
throttling under the host's shared cooldown (scripts/free_asr_client.py, 11-23: every caller, not only this tool);
this is the one pace for every clip and process on the host:
- one call per provider at a time (an flock per provider under STATE_DIR), at least MIN_INTERVAL_S after that
  provider's previous call ended, whichever clip made it;
- a rate-limited answer (HTTP 429/412, BCUT code -509, or the client's AsrThrottled after its own waiting) sets that provider's next call COOLDOWN_S ahead; after
  RATE_LIMIT_ATTEMPTS rate-limited answers the provider is given up for this clip (no short-interval re-sends);
- any other failure is retried up to ATTEMPTS calls in all, 10 s x attempt apart (the old shell loop's steps);
- those failures are the provider's, not one clip's: ATTEMPTS failed answers in a row, from at least two clips (one
  clip's own audio failing every time says nothing about the provider), mark the provider down for COOLDOWN_S.  While it is down no call is made (PROVIDER_DOWN: the clip stops at once and the next round asks
  again); after that one call probes it, and a failed probe marks it down again.  12-09 to 12-11 the retired domestic
  jianying answered with an empty task (data id '') or 429: every clip queued on its lock for its own tries, and on 12-10
  with seven clips the step ran into its 6300 s limit three rounds in a row (105-minute rounds).  A rate limit is not a
  failure here (it neither counts nor breaks the run): it is waited out as above (U152).
The providers run side by side (each paced on its own).  For each provider that succeeds: ASR_DIR/<p>.srt and <p>.json,
written as free_asr_client.main writes them; every attempt is logged to ASR_DIR/<p>.log.  The repo comes from
MANUAL_LANE_REMOTE_REPO; nothing is written into it.  Prints FREE_ASR <p> OK|FAILED|RATE_LIMITED|PROVIDER_DOWN per provider.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
MAX_CALLERS = 8        # how many distinct failing callers the state keeps (two are enough to mark a provider down)
RATE_LIMITED = re.compile(r"\b429\b|\b412\b|code -509|Too Many Requests|AsrThrottled|still throttled", re.IGNORECASE)


class ProviderDown(RuntimeError):
    """The provider failed `down_after` times in a row (any clips) and its cooldown has not passed: no call was made."""


class Pacer:
    """Serial calls per provider with a minimum gap and a cooldown after a rate limit.  The provider's state (when its
    next call may start, how many of its answers in a row failed, until when it is down) is a small JSON file next to its
    lock, so every process on the host shares it.  `down_after` failed answers in a row, from two `caller`s or more (the
    clip's ASR directory), mark it down (0: never).  The clock and sleep are injected for the tests."""

    def __init__(self, state_dir: Path, *, min_interval_s: float, cooldown_s: float, down_after: int = 0, caller: str = "",
                 clock=time.time, sleep=time.sleep):
        self.state_dir = Path(state_dir)
        self.min_interval_s, self.cooldown_s = float(min_interval_s), float(cooldown_s)
        self.down_after, self.caller = int(down_after), str(caller)
        self.clock, self.sleep = clock, sleep
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def _state(self, provider: str) -> Path:
        return self.state_dir / f"{provider}.json"

    def rate_limit_wait_left(self, provider: str) -> float:
        try:
            doc = json.loads(self._state(provider).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0.0
        if doc.get("last") != "RATE_LIMITED":
            return 0.0
        return max(0.0, float(doc.get("not_before", 0)) - self.clock())

    def call(self, provider: str, fn, *, skip_rate_limit_wait: bool = False):
        """Run fn() as this provider's next call: wait for the provider's turn, call, record when the next may start.
        Returns (result, error); a rate-limited error pushes the next call COOLDOWN_S ahead.  While the provider is down
        no call is made and the error is ProviderDown (read after the lock: a clip that waited for it sees the answer that
        marked it down)."""
        with open(self.state_dir / f"{provider}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                path = self._state(provider)
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    doc = {}
                not_before = float(doc.get("not_before", 0))
                failed, down_until = int(doc.get("failed", 0)), float(doc.get("down_until", 0))
                failed_by = [str(c) for c in doc.get("failed_by") or []]
                if self.clock() < down_until:
                    return None, ProviderDown(f"{provider} failed {failed} times in a row; down for another "
                                              f"{down_until - self.clock():.0f}s")
                wait = not_before - self.clock()
                if wait > 0:
                    if skip_rate_limit_wait and doc.get("last") == "RATE_LIMITED":
                        return None, RuntimeError(f"{provider} still throttled for {wait:.0f}s")
                    self.sleep(wait)
                try:
                    result, error = fn(), None
                except Exception as exc:  # noqa: BLE001 - every provider error is returned to the caller's retry rule
                    result, error = None, exc
                last = "OK" if error is None else "RATE_LIMITED" if rate_limited(error) else "ERROR"
                gap = self.cooldown_s if last == "RATE_LIMITED" else self.min_interval_s
                if last == "OK":
                    failed, failed_by = 0, []
                elif last == "ERROR":
                    failed, failed_by = failed + 1, sorted({*failed_by, self.caller})[-MAX_CALLERS:]
                down = bool(self.down_after) and last == "ERROR" and failed >= self.down_after and len(failed_by) >= 2
                path.write_text(json.dumps({"not_before": self.clock() + gap, "last": last, "failed": failed,
                                            "failed_by": failed_by,
                                            "down_until": self.clock() + self.cooldown_s if down else 0.0}),
                                encoding="utf-8")
                return result, error
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


def rate_limited(error: BaseException) -> bool:
    return bool(RATE_LIMITED.search(f"{type(error).__name__}: {error}"))


def run_provider(provider: str, fn, pacer: Pacer, *, attempts: int, rate_limit_attempts: int, log=print):
    """Call one provider until it answers, under the pacer.  Returns (result or None, status): OK, FAILED (ATTEMPTS
    other failures), RATE_LIMITED (RATE_LIMIT_ATTEMPTS rate-limited answers: the provider is given up) or PROVIDER_DOWN
    (the provider is down for every clip: Pacer)."""
    failures = limited = 0
    while True:
        result, error = pacer.call(provider, fn)
        if isinstance(error, ProviderDown):
            log(f"{provider}: down, not asked: {error}")
            return None, "PROVIDER_DOWN"
        if error is None:
            log(f"{provider}: OK")
            return result, "OK"
        if rate_limited(error):
            limited += 1
            log(f"{provider}: rate limited ({limited}/{rate_limit_attempts}): {error}")
            if limited >= rate_limit_attempts:
                return None, "RATE_LIMITED"
            continue   # the pacer holds the next call COOLDOWN_S off
        failures += 1
        log(f"{provider}: failed ({failures}/{attempts}): {type(error).__name__}: {error}")
        if failures >= attempts:
            return None, "FAILED"
        pacer.sleep(10 * failures)


def run_fallback_chain(chain: list[str], fn_for, pacer: Pacer, *, attempts: int, rate_limit_attempts: int, log=print):
    """Try providers in `chain` in order for a single coarse-transcript slot (`chain[0]`).  Fails over immediately when a
    provider is cooling down from a rate limit, hits a rate limit, is marked down, or errors; sleeps on a rate-limit
    cooldown only when every remaining provider in `chain` is currently cooling down."""
    rl_tries = {p: 0 for p in chain}
    err_tries = {p: 0 for p in chain}
    terminal: dict[str, str] = {}
    while True:
        active = [p for p in chain if p not in terminal]
        if not active:
            verdict = ("RATE_LIMITED" if "RATE_LIMITED" in terminal.values()
                       else "FAILED" if "FAILED" in terminal.values() else "PROVIDER_DOWN")
            return None, chain[0], verdict
        waits = {p: pacer.rate_limit_wait_left(p) for p in active}
        if all(w > 0 for w in waits.values()):
            wait = min(waits.values())
            log(f"{','.join(active)}: all cooling down, waiting {wait:.0f}s for earliest provider")
            pacer.sleep(wait)
        slept_for_error = False
        for idx, provider in enumerate(chain):
            if provider in terminal:
                continue
            others_ready = any(q != provider and q not in terminal and pacer.rate_limit_wait_left(q) <= 0 for q in chain)
            if pacer.rate_limit_wait_left(provider) > 0 and others_ready:
                log(f"{provider}: cooling down, falling back immediately")
                continue
            result, error = pacer.call(provider, fn_for(provider), skip_rate_limit_wait=others_ready)
            if error is None:
                log(f"{provider}: OK" + (f" (fallback for {chain[0]})" if idx else ""))
                return result, provider, "OK"
            if isinstance(error, ProviderDown):
                log(f"{provider}: down, trying fallback: {error}")
                terminal[provider] = "PROVIDER_DOWN"
                continue
            if rate_limited(error):
                rl_tries[provider] += 1
                log(f"{provider}: rate limited ({rl_tries[provider]}/{rate_limit_attempts}): {error}")
                if rl_tries[provider] >= rate_limit_attempts:
                    terminal[provider] = "RATE_LIMITED"
                continue
            err_tries[provider] += 1
            log(f"{provider}: failed ({err_tries[provider]}/{attempts}): {type(error).__name__}: {error}")
            if err_tries[provider] >= attempts:
                terminal[provider] = "FAILED"
            elif not others_ready:
                pacer.sleep(10 * err_tries[provider])
                slept_for_error = True
        active_after = [p for p in chain if p not in terminal]
        if active_after and not slept_for_error and all(pacer.rate_limit_wait_left(p) <= 0 for p in active_after):
            step = max(1, min(err_tries[p] for p in active_after))
            pacer.sleep(10 * step)


def main(argv: list[str]) -> int:
    cut, asr_dir, state_dir = Path(argv[1]), Path(argv[2]), Path(argv[3])
    os.environ.setdefault("FREE_ASR_COOLDOWN_DIR", str(state_dir))
    os.environ.pop("FREE_ASR_SERIAL_LOCK_DIR", None)
    min_interval_s, cooldown_s, attempts, rl_attempts = float(argv[4]), float(argv[5]), int(argv[6]), int(argv[7])
    providers = argv[8:]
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
                result, status = run_provider(slot, lambda: fac.transcribe(sound, slot), pacer,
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
