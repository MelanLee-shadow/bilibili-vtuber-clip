"""Act, within a bound, when the live stream arrives far slower than real time (task slow-reconnect-20261207).

On the overseas CDN stream sent 12-18 % of real time for about 66 minutes.  The recorder kept writing fragments
(no error, no reconnect) and `recording_continuity` only judged the files once they closed.  This module is the one place that
*acts* on the same verdict while the file is still open; the adapter (the only process that holds the recorder's GraphQL
client) calls `step` once per poll while the stream is live.

  trigger   `recording_continuity.live(...)` says FRAGMENTED for the open file, on `CONFIRM_POLLS` consecutive polls.  This
            module compares no ratio of its own: the ratio is only *measured* (media seconds the recorder has written into the
            file, over the wall clock since the file opened) and handed to `live`, which owns the threshold and the floor.
  action    the least disruptive first: `ATTEMPT_ACTIONS` (refresh the room info, then stop+start the recording, which closes
            the file and opens a new one).  The recorder's API (introspected on 2.18.0; its GraphQL source is unchanged in 2.20.0) offers no stream-host or CDN-node option,
            so there is no "other host" action.
  bound     at most `MAX_ATTEMPTS` per live session, `ATTEMPT_WAIT_SECONDS` apart; each attempt is persisted before the
            recorder is touched and carries the ratio before and the ratio about `AFTER_SECONDS` after.  After the last one
            fails the session is `exhausted`: an alert, no more attempts until the next live session.
  safe      an API error, a missing field or a recorder without the field is "no ratio", which is never a trigger and never a
            status error; a healthy stream (or no ratio) triggers nothing.  A restart that stopped the recording is put right
            on the following polls (`pending_start`) until the recorder records again.

Why the ratio is measured here and the recorder's own `recordingStats.durationRatio` is not used: in BililiveRecorder's
`StatsRule` it is `AddedDuration / PassedTime` of the *last processed batch* (one pipeline run, a fraction of a second to a
couple of seconds), not of the file, so a healthy stream's sample swings from 0 to several.  `fileMaxTimestamp` is the last
tag timestamp of the file being written: the very figure FileClosed later reports as `Duration` (`FlvProcessingContextWriter`
writes `lastDuration = tags[last].Timestamp / 1000`), so the open file is judged by the same quantity as the closed one.

That measure is ONE function, `measure_ratio` (media seconds written in a stretch over the wall seconds since the stretch
began).  The watcher uses it for the stretch since the file opened or since the last refresh; `open_file_ratio` uses it for
the stretch since the file opened, and the adapter writes that into `status.json` as `recording_duration_ratio`, which the
audit (`record_health_audit`) judges through `recording_continuity.live`.  Nothing else computes it.

Standard library plus `recording_continuity`; installed beside the adapter (`/opt/bilive/recording/`).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

try:
    from ops.recording import recording_continuity
except ModuleNotFoundError:  # installed layout: the module sits beside the adapter script
    import recording_continuity  # type: ignore[no-redef,import-not-found]

SCHEMA_VERSION = "slow-stream-recovery.v1"
STATE_KEY = "slow_stream_recovery"

# The admin's ruling (task slow-reconnect-20261207,): "at most 3 attempts per live session, with growing waits
# between them".  The two numbers are the ruling's; the values of the waits are this worker's choice within it.
MAX_ATTEMPTS = 3
ATTEMPT_ACTIONS = ("refresh", "restart", "restart")  # least disruptive first; the 2.18 API has no stream-host option
ATTEMPT_WAIT_SECONDS = (180, 600, 900)  # after attempt k, wait [k-1] before attempt k+1 (after the last: before "exhausted")
# Not the admin's numbers.  One noisy sample must never act on a production recorder: the verdict must hold on consecutive polls.
CONFIRM_POLLS = 2
AFTER_SECONDS = 60.0  # the "ratio about one minute after" of the ruling
AFTER_GIVE_UP_SECONDS = 300.0
START_RETRY_LIMIT = 5
HISTORY_LIMIT = 5

FILE_STATS_QUERY = """
query SlowStreamFileStats($roomId: Int!) {
  room(roomId: $roomId) {
    recordingStats {
      fileMaxTimestamp
    }
  }
}
""".strip()
# The recorder's mutation names, confirmed by introspection of the deployed 2.18.0 (RecorderMutation); the v2.20.0 source has the
# same Graphql/*.cs files, so they hold there too.
MUTATIONS = {"refresh": "refreshRoomInfo", "start": "startRecording", "stop": "stopRecording"}
_API_ERRORS = (RuntimeError, OSError, ValueError, TypeError, AttributeError, KeyError)


def mutation_query(name: str) -> str:
    return f"mutation SlowStream($roomId: Int!) {{ {MUTATIONS[name]}(roomId: $roomId) {{ objectId }} }}"


class RecorderApi:
    """The recorder's GraphQL, behind two injected callables (the adapter's transport; a fake in tests).

    `read_room(query)` returns the `room` object of a room query; `mutate(query)` runs a mutation.  Both raise on any error."""

    def __init__(self, read_room: Callable[[str], Mapping[str, Any]], mutate: Callable[[str], object]) -> None:
        self._read_room, self._mutate = read_room, mutate

    def file_media_seconds(self) -> float | None:
        """Media seconds written into the open file so far (the figure FileClosed later calls `Duration`), or None when the
        recorder cannot say: an error, a missing field, a non-number, or 0 (no data written yet is not a measurement)."""
        try:
            raw: Any = ((self._read_room(FILE_STATS_QUERY) or {}).get("recordingStats") or {}).get("fileMaxTimestamp")
            value = float(raw)
        except _API_ERRORS:
            return None
        return value / 1000.0 if math.isfinite(value) and value > 0 else None

    def act(self, name: str) -> None:
        self._mutate(mutation_query(name))


@dataclass(frozen=True)
class Seen:
    file: str
    window_start: str
    media_seconds: float | None
    ratio: float | None
    verdict: str
    stream_host: str | None

    def public(self, now: datetime) -> dict[str, Any]:
        return {"at": _iso(now), "file": self.file, "window_start": self.window_start, "ratio": _round(self.ratio),
                "verdict": self.verdict, "stream_host": self.stream_host}


def _iso(moment: datetime | float) -> str:
    if not isinstance(moment, datetime):
        moment = datetime.fromtimestamp(moment, tz=timezone.utc)
    return moment.isoformat(timespec="milliseconds")


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def measure_ratio(media_seconds: float | None, since: object, now: datetime, base_media_seconds: float = 0.0) -> float | None:
    """THE measure of a slow stream: media seconds the recorder wrote into the stretch (`media_seconds` of the open file now,
    less `base_media_seconds` it already had when the stretch began) over the wall seconds since `since` (a recorder timestamp:
    the file's FileOpenTime, or the moment of the last refresh).  None when it cannot be said: no figure, a file that is
    shorter than the stretch's base, a stretch that has not begun."""
    start = recording_continuity.parse_time(since)
    wall = 0.0 if start is None else (now - start).total_seconds()
    if media_seconds is None or media_seconds < base_media_seconds or wall <= 0:
        return None
    return (media_seconds - base_media_seconds) / wall


def _fresh(now_epoch: float) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "session_started": _iso(now_epoch), "last_active_epoch": now_epoch,
            "attempts": [], "confirm": None, "pending_start": None, "exhausted": False, "alert": None,
            "observed": None, "history": []}


def _session_record(state: dict[str, Any], now_epoch: float, session_gap_seconds: float) -> dict[str, Any]:
    """The record of this live session: a gap longer than `session_gap_seconds` since the last active poll (the adapter's own
    notion of "the stream ended") starts a new one and keeps the old one's summary in `history`."""
    rec = state.get(STATE_KEY)
    if not isinstance(rec, dict) or rec.get("schema_version") != SCHEMA_VERSION:
        rec = _fresh(now_epoch)
    elif now_epoch - float(rec.get("last_active_epoch") or 0) > session_gap_seconds:
        past = {key: rec[key] for key in ("session_started", "last_active_epoch", "attempts", "exhausted", "alert")}
        history = [past, *(rec.get("history") or [])][:HISTORY_LIMIT]
        rec = _fresh(now_epoch)
        rec["history"] = history
    rec["last_active_epoch"] = now_epoch
    return rec


def _worth_keeping(rec: Mapping[str, Any]) -> bool:
    """A healthy stream leaves the adapter's state exactly as it was: the record exists only while there is something in it."""
    return bool(rec["attempts"] or rec["confirm"] or rec["pending_start"] or rec["alert"] or rec["history"] or rec.get("error"))


def _open_file(state: Mapping[str, Any]) -> tuple[str, str] | None:
    """The file the recorder is writing now: the newest OPEN row of the webhook ledger, as (relative path, FileOpenTime)."""
    newest: tuple[datetime, str, str] | None = None
    for relative, row in (state.get("webhook_files") or {}).items():
        opened = recording_continuity.parse_time(row.get("file_open_time")) if isinstance(row, dict) else None
        if opened is not None and row.get("status") == "OPEN" and (newest is None or opened > newest[0]):
            newest = (opened, str(relative), str(row["file_open_time"]))
    return None if newest is None else (newest[1], newest[2])


def _observe(rec: dict[str, Any], state: Mapping[str, Any], room: Mapping[str, Any], api: RecorderApi,
             now: datetime) -> Seen | None:
    """What the open file's stretch looks like now, through `recording_continuity.live`.  The stretch is the whole file, or
    - after a refresh, which does not close the file - the stretch since that refresh, so a stream that recovered is not
    judged again by the loss it already had."""
    if room.get("recording") is not True or (opened := _open_file(state)) is None:
        return None
    file, start_iso = opened
    base = 0.0
    last = rec["attempts"][-1] if rec["attempts"] else None
    if last is not None and last.get("file") == file and isinstance(last.get("media_seconds_at"), (int, float)):
        start_iso, base = last["at"], float(last["media_seconds_at"])
    host = (room.get("ioStats") or {}).get("streamHost")
    media = api.file_media_seconds()
    ratio = measure_ratio(media, start_iso, now, base)
    if ratio is None:  # no figure (or the file changed under us): no verdict, never a trigger
        return Seen(file, start_iso, media, None, recording_continuity.UNKNOWN, host)
    return Seen(file, start_iso, media, ratio, recording_continuity.live(ratio, start_iso, now).verdict, host)


def open_file_ratio(state: Mapping, room: Mapping, api: RecorderApi, now_epoch: float) -> float | None:
    """The open file's ratio from the moment it opened: what the adapter writes into `status.json` as
    `recording_duration_ratio`.  None unless the recorder is recording a file the ledger says is open and can say how much
    of it is written.  Never raises: the status must not depend on this feature."""
    try:
        opened = _open_file(state)
        if room.get("recording") is not True or opened is None:
            return None
        return measure_ratio(api.file_media_seconds(), opened[1], datetime.fromtimestamp(now_epoch, tz=timezone.utc))
    except Exception:  # noqa: BLE001
        return None


def _fill_after(rec: dict[str, Any], seen: Seen | None, now_epoch: float) -> None:
    """The ratio about a minute after each attempt: the first observation at least `AFTER_SECONDS` later."""
    for attempt in rec["attempts"]:
        age = now_epoch - attempt["at_epoch"]
        if "after_at" in attempt or age < AFTER_SECONDS or (seen is None and age < AFTER_GIVE_UP_SECONDS):
            continue
        attempt.update(after_at=_iso(now_epoch), ratio_after=_round(seen.ratio if seen else None),
                       verdict_after=seen.verdict if seen else None, file_after=seen.file if seen else None,
                       stream_host_after=seen.stream_host if seen else None)


def _restore_recording(rec: dict[str, Any], room: Mapping[str, Any], api: RecorderApi, persist: Callable[[], None]) -> bool:
    """A restart stops the recording first.  Until the recorder is seen recording again the start is re-asked (bounded);
    returns True while the recorder is still being put right."""
    pending = rec["pending_start"]
    if room.get("recording") is True:
        rec["pending_start"] = None
        rec.pop("start_alert", None)  # recording again (by our start or by hand): that alert is over
        return False
    if pending["tries"] >= START_RETRY_LIMIT:
        rec["start_alert"] = (f"recording was stopped by recovery attempt {len(rec['attempts'])} and startRecording failed "
                              f"{START_RETRY_LIMIT} times: start the recording by hand")
        return True
    pending["tries"] += 1
    persist()
    try:
        api.act("start")
    except _API_ERRORS as exc:
        pending["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    return True


def _attempt(rec: dict[str, Any], seen: Seen, api: RecorderApi, now_epoch: float, persist: Callable[[], None]) -> None:
    action = ATTEMPT_ACTIONS[len(rec["attempts"])]
    attempt: dict[str, Any] = {
        "n": len(rec["attempts"]) + 1, "action": action, "at": _iso(now_epoch), "at_epoch": now_epoch, "ok": None,
        "file": seen.file, "ratio_before": _round(seen.ratio), "verdict_before": seen.verdict,
        "media_seconds_at": seen.media_seconds, "stream_host_before": seen.stream_host}
    rec["attempts"].append(attempt)
    rec["confirm"] = None
    if action == "restart":
        rec["pending_start"] = {"tries": 0}  # cleared only when the recorder is seen recording again
    persist()  # the intent is durable before the recorder is touched: a crash cannot buy extra attempts
    try:
        api.act("refresh" if action == "refresh" else "stop")
        if action == "restart":
            api.act("start")
        attempt["ok"] = True
    except _API_ERRORS as exc:
        attempt.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[:200]}")
    persist()


def _run(rec: dict[str, Any], state: Mapping[str, Any], room: Mapping[str, Any], api: RecorderApi, now_epoch: float,
         persist: Callable[[], None]) -> None:
    now = datetime.fromtimestamp(now_epoch, tz=timezone.utc)
    if rec["pending_start"] and _restore_recording(rec, room, api, persist):
        return
    seen = _observe(rec, state, room, api, now)
    rec["observed"] = seen and seen.public(now)
    _fill_after(rec, seen, now_epoch)
    if seen is None or seen.verdict != recording_continuity.FRAGMENTED:
        rec["confirm"] = None
        return
    confirm: dict[str, Any] = rec["confirm"] if (rec["confirm"] or {}).get("file") == seen.file else {"file": seen.file, "count": 0}
    confirm["count"] += 1
    rec["confirm"] = confirm
    done = len(rec["attempts"])
    if rec["exhausted"] or confirm["count"] < CONFIRM_POLLS:
        return
    if done and now_epoch - rec["attempts"][-1]["at_epoch"] < ATTEMPT_WAIT_SECONDS[done - 1]:
        return
    if done >= MAX_ATTEMPTS:
        rec["exhausted"], rec["exhausted_at"] = True, _iso(now_epoch)
        rec["alert"] = (f"slow stream not repaired: {done} attempts ({', '.join(a['action'] for a in rec['attempts'])}) and "
                        f"{seen.file} still arrives at {_round(seen.ratio)} of real time; no more attempts this live session")
        persist()
        return
    _attempt(rec, seen, api, now_epoch, persist)


def status_block(rec: Mapping[str, Any]) -> dict[str, Any] | None:
    """What `status.json` carries: nothing at all until there is something to say (a healthy stream's status is unchanged)."""
    if not (rec["attempts"] or rec["pending_start"] or rec["alert"] or rec.get("start_alert") or rec.get("error")):
        return None
    internal = {"at_epoch", "media_seconds_at"}
    block: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "max_attempts": MAX_ATTEMPTS, "attempts_made": len(rec["attempts"]),
        "exhausted": rec["exhausted"], "exhausted_at": rec.get("exhausted_at"),
        # Two alerts, two keys: `alert` = the attempts are used up and the stream is still slow; `start_alert` = a restart stopped
        # the recording and it could not be started again.  The audit (record_health_audit) reads both and the monitor raises each.
        "alert": rec["alert"], "start_alert": rec.get("start_alert"),
        "pending_start": rec["pending_start"],
        "attempts": [{k: v for k, v in a.items() if k not in internal} for a in rec["attempts"]]}
    if rec.get("error"):
        block["error"] = rec["error"]
    return block


def step(state: dict[str, Any], *, room: Mapping[str, Any], api: RecorderApi, now_epoch: float,
         session_gap_seconds: float, persist: Callable[[], None]) -> dict[str, Any] | None:
    """One poll while the stream is live.  Mutates `state[STATE_KEY]`; returns the block for `status.json` (or None).

    Any failure of this optional feature is recorded in the record and shown in the block; it never raises into the adapter."""
    unreadable = None
    try:
        rec = _session_record(state, now_epoch, session_gap_seconds)
    except (TypeError, ValueError, KeyError) as exc:  # a record this module wrote but cannot read back: start over, say so
        rec = _fresh(now_epoch)
        unreadable = f"previous record unreadable ({type(exc).__name__}), started over"

    def durable() -> None:
        state[STATE_KEY] = rec
        persist()

    try:
        _run(rec, state, room, api, now_epoch, durable)
        rec.pop("error", None)
    except Exception as exc:  # noqa: BLE001 - recorded, not raised: the adapter's status must not depend on this feature
        rec["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    if unreadable:
        rec["error"] = unreadable
    if _worth_keeping(rec):
        state[STATE_KEY] = rec
    else:
        state.pop(STATE_KEY, None)
    return status_block(rec)
