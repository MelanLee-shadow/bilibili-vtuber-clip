"""Last-resort PAID Gemini key policy (维护者 2009-11-16, revised 2009-11-29/20).

The three free keys (``GEMINI_API_KEY``/``_2``/``_3``) are the primary
slicing keys. ``GEMINI_KEY_BACKUP`` is a PAID key; the order is always
AGY subscription, then free keys, then the paid key (the channel's request), and the paid key never
gets a cooldown (2009-11-29 「付费key不能加冷却期」):

* Quota exhaustion (revision 2009-11-30 「429 可同 run 连补」): when the whole
  free chain answered HTTP 429, the paid key is admitted in that same round
  (``agy_gemini_client.quota_fastpath_paid_gate``); waiting three rounds on a
  deterministic quota error is not required.
* Other failure classes (503, timeouts, invalid output): a work item
  (identified by its content hash) becomes eligible only after the complete
  free-key chain has already failed **>= 3 separate rounds** for that same
  item (the 2009-11-16 rule). The strike count is persisted per item, so the
  gate holds across ticks and process restarts.
* Development phase (维护者 2009-11-16 update): setting
  ``GEMINI_PAID_BACKUP_DEV_EXCEPTION=1`` on a run lets the paid key fire in
  the same round the free chain fails — free keys are still always tried
  first; the paid key is never *preferred*. Set this only on supervised
  dev/rerun/eval units, never in the unattended production cron env.
* No hard cap by default (维护者 2009-11-16: it is the last resort and must
  stay usable). ``GEMINI_PAID_BACKUP_DAILY_CAP`` remains available as an
  optional brake; unset means uncapped. Every use is still ledgered.

The key value never enters logs, manifests, or ledgers. Ledgers record only
counts, timestamps, item hashes and bounded purpose strings, so a delivery
validator can prove the gate held without ever seeing a secret.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path

from src.autoslice.base_default import default_base

PAID_KEY_ENV = "GEMINI_KEY_BACKUP"
DEV_EXCEPTION_ENV = "GEMINI_PAID_BACKUP_DEV_EXCEPTION"
MIN_FREE_CHAIN_STRIKES = 3
PAID_KEY_TIER = "paid_backup"
FREE_KEY_TIER = "free"
CANDIDATE_BLIND_AUDIO_WITNESS_PURPOSE = "candidate_blind_audio_witness"
CANDIDATE_BLIND_EXACT_TRANSCRIPT_PURPOSE = (
    "candidate_blind_exact_source_transcript"
)
# COST-01 (the channel's request, 10-20
# 免费key用完后必须接付费key「这是要求」): when the free chain provably cannot
# serve an item — the provider's own tier table excludes the model from the
# free tier, or every free route returned a definitive zero-inference
# rejection (complete 429 / FAILED_PRECONDITION) — waiting for three strike
# rounds is an over-restriction (7/19). Such a paid admission is its own
# stamp mode. Ordinary validators do not accept it unless the caller opts in
# (``allow_free_chain_unservable``), so no other consumer gains a new gate.
FREE_CHAIN_UNSERVABLE_MODE = "free_chain_unservable"
FREE_CHAIN_UNSERVABLE_BASES = frozenset({
    "FREE_TIER_UNAVAILABLE_FOR_MODEL", "FREE_CHAIN_DEFINITIVE_REJECTIONS",
})


def _ledger_root() -> Path:
    base = Path(os.environ.get("AUTOSLICE_BASE", default_base()))
    return base / "state" / "gemini-paid-backup"


def paid_backup_key() -> str | None:
    value = os.environ.get(PAID_KEY_ENV, "").strip()
    return value or None


def daily_cap() -> int | None:
    """Optional daily brake; None (the default) means uncapped."""

    raw = os.environ.get("GEMINI_PAID_BACKUP_DAILY_CAP", "").strip()
    if re.fullmatch(r"[0-9]{1,4}", raw or ""):
        return int(raw)
    return None


def dev_exception_active() -> bool:
    return os.environ.get(DEV_EXCEPTION_ENV, "").strip() == "1"


def quota_exhausted_round(categories: object) -> bool:
    """True when a completed free-chain round failed purely on quota class.

    2009-11-28 交付事故根因：免费额度整体耗尽时，一次运行只给每个 item 记
    1 strike，「同项失败≥3轮」永远凑不满，正确的修复提案全部卡死在
    UNCERTAIN。429 对已耗尽的免费链是确定性快败——同一次运行内把失败轮
    连续补足到政策线不是绕过政策，而是让政策的失败证据要求可以被满足。
    调用方只在本函数为 True（纯额度类失败）时才继续下一轮；任何非额度
    失败（认证、超时、输出坏）都保持单轮，交给外层重试。
    """

    values = [str(value or "") for value in (categories or [])]
    return bool(values) and all("QUOTA_EXHAUSTED" in value for value in values)


def _safe_item_name(item_key: str) -> str:
    safe = "".join(ch for ch in str(item_key) if ch.isalnum() or ch in "-_.")[:128]
    return safe or "unkeyed"


def _strike_path(item_key: str) -> Path:
    return _ledger_root() / "strikes" / f"{_safe_item_name(item_key)}.json"


def free_chain_strikes(item_key: str) -> int:
    """Completed free-key-chain failure rounds recorded for this item."""

    try:
        data = json.loads(_strike_path(item_key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    strikes = data.get("strikes") if isinstance(data, dict) else None
    return len(strikes) if isinstance(strikes, list) else 0


def record_free_chain_failure(item_key: str) -> int:
    """Record one complete free-key-chain failure round; returns the total.

    Ledger IO must never break the calling adapter: on an unwritable ledger
    (e.g. a dev machine without the production BASE) the strike simply is
    not persisted — and ``paid_attempt_allowed`` independently refuses paid
    use whenever the ledger is unavailable, so unaccounted paid calls stay
    impossible.
    """

    path = _strike_path(item_key)
    existing: list[str] = []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("strikes"), list):
            existing = [str(value) for value in data["strikes"]]
    except (OSError, ValueError):
        existing = []
    existing.append(dt.datetime.now(dt.timezone.utc).isoformat())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(
                {"item_key": str(item_key), "strikes": existing[-64:]},
                ensure_ascii=False,
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except OSError:
        pass
    return len(existing)


def _usage_path(day: dt.date) -> Path:
    return _ledger_root() / f"usage-{day.strftime('%Y%m%d')}.jsonl"


def paid_calls_today() -> int:
    path = _usage_path(dt.datetime.now(dt.timezone.utc).date())
    try:
        with path.open("r", encoding="utf-8") as handle:
            return sum(1 for line in handle if line.strip())
    except OSError:
        return 0


def paid_attempt_allowed(
    item_key: str, *, prior_strikes: int | None = None, key_configured: bool | None = None,
    uncapped: bool = False,
) -> tuple[bool, str]:
    """Gate one paid attempt; returns (allowed, bounded machine reason).

    ``prior_strikes`` is the strike count from BEFORE the current failure
    round, so a paid attempt can fire at the earliest in the round after
    three complete free-chain failures.
    """

    if key_configured is not None and type(key_configured) is not bool:
        raise TypeError("key_configured must be a bool or None")
    configured = paid_backup_key() is not None if key_configured is None else key_configured
    if not configured:
        return False, "PAID_KEY_NOT_CONFIGURED"
    dev_exception = dev_exception_active()
    strikes = free_chain_strikes(item_key) if prior_strikes is None else int(prior_strikes)
    if not dev_exception and strikes < MIN_FREE_CHAIN_STRIKES:
        return False, f"FREE_CHAIN_STRIKES_{strikes}_BELOW_{MIN_FREE_CHAIN_STRIKES}"
    try:
        _ledger_root().mkdir(parents=True, exist_ok=True)
    except OSError:
        # No auditable ledger -> no paid use, ever.
        return False, "PAID_LEDGER_UNAVAILABLE"
    if type(uncapped) is not bool:
        raise TypeError("uncapped must be bool")
    cap = None if uncapped else daily_cap()
    if cap is not None:
        used = paid_calls_today()
        if used >= cap:
            return False, f"PAID_DAILY_CAP_REACHED_{used}_OF_{cap}"
    if dev_exception:
        return True, "DEV_EXCEPTION"
    return True, f"FREE_CHAIN_STRIKES_{strikes}"


def record_paid_use(item_key: str, *, purpose: str, uncapped: bool = False,
                    admission: str | None = None,
                    unservable_basis: str | None = None) -> dict[str, object]:
    """Append one paid-key use to today's ledger and return the policy stamp.

    The returned stamp is what adapters embed into their run manifests so a
    later delivery validator can prove the gate held (strikes >= 3, cap not
    exceeded) without any secret material. ``admission`` (for example a
    ``QUOTA_FASTPATH:...`` gate reason) is written to the ledger line only.
    """

    if type(uncapped) is not bool:
        raise TypeError("uncapped must be bool")
    if unservable_basis is not None and unservable_basis not in FREE_CHAIN_UNSERVABLE_BASES:
        raise ValueError("unservable_basis is not a proven free-chain condition")
    now = dt.datetime.now(dt.timezone.utc)
    used_before = paid_calls_today()
    stamp: dict[str, object] = {
        "key_tier": PAID_KEY_TIER,
        "mode": (FREE_CHAIN_UNSERVABLE_MODE if unservable_basis is not None
                 else "dev_exception" if dev_exception_active() else "strict"),
        "item_key": _safe_item_name(item_key),
        "free_chain_strikes": free_chain_strikes(item_key),
        "calls_today_before": used_before,
        "daily_cap": None if uncapped else daily_cap(),
        "recorded_at": now.isoformat(),
        "purpose": str(purpose)[:64],
    }
    path = _usage_path(now.date())
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {**stamp, **({"admission": str(admission)[:96]} if admission else {}),
            **({"unservable_basis": unservable_basis} if unservable_basis else {})}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    return stamp
