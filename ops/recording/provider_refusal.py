"""A cloud provider's explicit refusal of service, told apart from a stalled upload.

CD2 reports a task the provider refused as FatalError with the provider's own text
(a code, often a date it expects to serve again). That is not a stall: uploading
again before the provider says so only repeats a refused request, and giving up
after a few such tries leaves the file stranded when the provider is back.

classify() reads one CD2 upload row. Ledger keeps one window per provider in the
archive state: inside it nothing new is copied to the provider and nothing is
uploaded again; after it a single probe upload goes first, and only its outcome
(Finished, or a new refusal with a longer backoff) decides about the rest.
The stall rules of the mover (bounded attempts) are not touched by any of this.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from datetime import datetime, timedelta, timezone

FATAL_ERROR_ENUM = 10                      # CD2 upload status FatalError
BEIJING = timezone(timedelta(hours=8))     # provider texts carry dates without a zone
BACKOFF_BASE_SECONDS = 3600                # no stated recovery: 1h, 2h, 4h ... up to a day
BACKOFF_CAP_SECONDS = 24 * 3600
MAX_WINDOW_SECONDS = 14 * 24 * 3600        # a stated recovery further away is still retried
PROBE_TIMEOUT_SECONDS = 3 * 3600           # a probe that never settles does not block the rest
MAX_TEXT, MAX_KEYS = 240, 200
LEDGER_KEY = "provider_refusal"

_CODE = re.compile(r"(?:\bcode\b|错误码|错误代码|\berr(?:or)?[_ ]?code\b)\s*[:：=\"']*\s*(\d{3,6})", re.I)
_DATE = (r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})日?"
         r"(?:[\sT]*(\d{1,2}):(\d{2})(?::(\d{2}))?)?")
# The recovery time is named either before ("预计恢复时间：<date>") or after ("<date>恢复") its keyword.
_RECOVERY = (re.compile(r"(?:恢复|解封|解除|recover\w*|resum\w*|until|retry[- ]after)\D{0,12}?" + _DATE, re.I),
             re.compile(_DATE + r"\s*(?:前后)?(?:恢复|解封)"))


@dataclass(frozen=True)
class Refusal:
    code: str | None
    text: str                       # the provider's wording, without ids, URLs or tokens
    recover_at_epoch: float | None  # None: the provider named no time


@dataclass(frozen=True)
class Verdict:
    retry: bool                     # True: the window is over and this file goes first
    reason: str


def redact(text: str) -> str:
    """Original wording for the archive reason; account ids, URLs and opaque tokens do not stay."""
    text = re.sub(r"https?://\S+", "<url>", text)
    text = re.sub(r"[A-Za-z0-9_+/=-]{24,}", "<token>", text)
    text = re.sub(r"\d{6,}", "<id>", text)
    return " ".join(text.split())[:MAX_TEXT]


def _recovery_epoch(message: str) -> float | None:
    found = next((m for m in (rx.search(message) for rx in _RECOVERY) if m), None)
    if not found:
        return None
    year, month, day, hour, minute, second = (int(part) if part else None for part in found.groups())
    try:
        if hour is None:    # a bare date is served again by the end of that day
            return (datetime(year, month, day, tzinfo=BEIJING) + timedelta(days=1)).timestamp()
        return datetime(year, month, day, hour, minute, second or 0, tzinfo=BEIJING).timestamp()
    except ValueError:
        return None


def classify(upload: dict) -> Refusal | None:
    """A FatalError that carries a provider code or a recovery time; anything else is no refusal."""
    if upload.get("statusEnum") != FATAL_ERROR_ENUM:
        return None
    message = str(upload.get("errorMessage") or "")
    code = _CODE.search(message)
    when = _recovery_epoch(message)
    if code is None and when is None:
        return None
    return Refusal(code.group(1) if code else None, redact(message), when)


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


class Ledger:
    """The refusal window of one provider (here: the 123 backup), kept in the archive state."""

    def __init__(self, archive: dict, provider: str = "backup", label: str = "123"):
        self.archive, self.provider, self.label = archive, provider, label

    @property
    def record(self) -> dict | None:
        return self.archive.get(LEDGER_KEY, {}).get(self.provider)

    def _hold_reason(self, record: dict) -> str:
        code = f" (code {record['code']})" if record.get("code") else ""
        return (f"{self.label} provider refused uploads{code}: {record['text']}; "
                f"no upload until {_iso(record['hold_until_epoch'])}")

    def blocked(self, cloud_path: str, now: float, *, claim: bool = False) -> str | None:
        """Why this placement may not be copied or uploaded now; None when it may."""
        record = self.record
        if record is None or record.get("recovered_at_epoch"):
            return None
        if now < record["hold_until_epoch"]:
            return self._hold_reason(record)
        probe = record.get("probe")
        if (probe and probe["cloud_path"] != cloud_path
                and now - probe["started_at_epoch"] < PROBE_TIMEOUT_SECONDS):
            return f"{self.label} provider recovery probe is still running; waiting for its result"
        if claim:
            record["probe"] = {"cloud_path": cloud_path, "started_at_epoch": now}
        return None

    def _open(self, refusal: Refusal, key: str, now: float) -> None:
        """A refusal the provider gave after the last window ended: a new, longer window."""
        old = self.record or {}
        strikes = 1 if not old or old.get("recovered_at_epoch") else old["strikes"] + 1
        if refusal.recover_at_epoch is not None and refusal.recover_at_epoch > now:
            until = refusal.recover_at_epoch
        else:
            until = now + min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (strikes - 1))
        self.archive.setdefault(LEDGER_KEY, {})[self.provider] = {
            "code": refusal.code, "text": refusal.text, "refused_at_epoch": now,
            "hold_until_epoch": min(until, now + MAX_WINDOW_SECONDS), "strikes": strikes,
            "keys": [*old.get("keys", []), key][-MAX_KEYS:]}

    def judge(self, upload: dict, place: dict, now: float) -> Verdict | None:
        """The refusal side of an unfinished placement; None leaves it to the stall rules."""
        if not place.get("copy_complete"):
            reason = self.blocked(place["cloud_path"], now)
            return None if reason is None else Verdict(False, reason)
        copied_at = place.get("copy_started_at_epoch", 0)
        if upload.get("observed_at_epoch", 0) < copied_at:
            return None         # a row of an earlier copy says nothing about this one
        refusal, key = classify(upload), upload.get("key", "")
        if refusal is None or not key:
            return None
        record = self.record
        if record is None or (key not in record["keys"] and copied_at > record["refused_at_epoch"]):
            self._open(refusal, key, now)       # first refusal, or the answer to our own retry
            return Verdict(False, self._hold_reason(self.record))
        if key not in record["keys"]:
            record["keys"].append(key)          # another file of the same refusal
        elif copied_at > record["refused_at_epoch"]:
            return None                         # a known row of a copy older than this one
        reason = self.blocked(place["cloud_path"], now, claim=True)
        if reason is not None:
            return Verdict(False, reason)
        return Verdict(True, f"{self.label} provider refusal window is over; uploading again")

    def recovered(self, place: dict, now: float) -> None:
        """A copy started after the refusal was proven: the provider takes uploads again."""
        record = self.record
        if (record is not None and not record.get("recovered_at_epoch")
                and place.get("copy_started_at_epoch", 0) > record["refused_at_epoch"]):
            record["recovered_at_epoch"] = now
            record.pop("probe", None)
