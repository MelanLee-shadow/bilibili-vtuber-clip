"""ops/recording/slow_stream_recovery.py: the recording side acts, within a bound, when the open file is FRAGMENTED.

Everything here is driven by a fake recorder API (a scripted media timeline, a recorded list of the mutations it was asked
for); nothing touches a network or a real recorder."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.test_slice_monitor_recorders import _host_probe, _monitor, _n100
from ops.recording import bililive_recorder_adapter as adapter
from ops.recording import record_health_audit as audit_module
from ops.recording import recording_continuity as rc
from ops.recording import slow_stream_recovery as ssr

ROOT = Path(__file__).resolve().parents[1]
TZ8 = timezone(timedelta(hours=8))
START = datetime(2010, 6, 9, 20, 59, 33, 394000, tzinfo=TZ8).timestamp()
ROOM = 22966160
POLL = 60.0


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=TZ8).isoformat(timespec="milliseconds")


def slow(ratio: float):
    return lambda seq, age: ratio * age


def healthy(seq, age):
    return max(0.0, age - 1.5)  # a recorder lags the wall clock by a second or two: ratio ~0.97-1.0


class Recorder:
    """A fake recorder + its webhook ledger: the open file's media follows `profile(file_seq, age_seconds)`."""

    def __init__(self, profile=slow(0.12), *, gap=360.0) -> None:
        self.now, self.profile, self.gap = START, profile, gap
        self.state: dict = {"webhook_files": {}}
        self.calls: list[str] = []
        self.queries: list[str] = []
        self.fail: set[str] = set()  # mutation names, or "read", that raise
        self.no_field = False
        self.recording = self.streaming = True
        self.seq = 0
        self.opened = START
        self.snapshots: list[dict] = []  # state[record] at every persist()
        self.seen_at_mutation: list[int] = []  # attempts durable at the moment the recorder was touched
        self._open(START)
        self.api = ssr.RecorderApi(self._read_room, self._mutate)

    def _open(self, epoch: float) -> None:
        for row in self.state["webhook_files"].values():
            row["status"] = "CLOSED"
        self.seq += 1
        self.opened = epoch
        name = f"2010-06-09/22966160_{datetime.fromtimestamp(epoch, tz=TZ8):%Y%m%d-%H-%M-%S}.flv"
        self.state["webhook_files"][name] = {"status": "OPEN", "file_open_time": iso(epoch), "session_id": f"s{self.seq}"}

    def _read_room(self, query: str):
        self.queries.append(query)
        if "read" in self.fail:
            raise RuntimeError("recorder GraphQL unavailable")
        if self.no_field:
            return {"recordingStats": {}}
        return {"recordingStats": {"fileMaxTimestamp": int(self.profile(self.seq, self.now - self.opened) * 1000)}}

    def _mutate(self, query: str):
        name = re.search(r"\{ (\w+)\(roomId", query).group(1)
        self.seen_at_mutation.append(len((self.snapshots[-1] or {}).get("attempts", [])) if self.snapshots else 0)
        self.calls.append(name)
        if name in self.fail:
            raise RuntimeError(f"recorder GraphQL error: {name}")
        if name == "stopRecording":
            self.recording = False
        elif name == "startRecording" and not self.recording:
            self.recording = True
            self._open(self.now)

    def persist(self) -> None:
        self.snapshots.append(copy.deepcopy(self.state.get(ssr.STATE_KEY)))

    def poll(self, seconds: float = POLL):
        self.now += seconds
        room = {"recording": self.recording, "streaming": self.streaming, "ioStats": {"streamHost": "ov-gotcha07"}}
        return ssr.step(self.state, room=room, api=self.api, now_epoch=self.now, session_gap_seconds=self.gap,
                        persist=self.persist)

    def run(self, seconds: float):
        block = None
        for _ in range(int(seconds // POLL)):
            block = self.poll()
        return block

    @property
    def record(self) -> dict:
        return self.state[ssr.STATE_KEY]

    def minutes_after_open(self, attempt: dict) -> float:
        return (attempt["at_epoch"] - START) / 60


RESTART_CALLS = ["stopRecording", "startRecording"]


# --- the guards: they fail on base 9295e6b00 (the module does not exist there) and pass on the commit ----------------------

def test_a_fragmented_open_file_triggers_the_first_action_once_it_is_confirmed():
    rec = Recorder()
    for _ in range(2):  # 60 s: the one-minute floor of `live`; 120 s: first FRAGMENTED verdict (1 of CONFIRM_POLLS)
        assert rec.poll() is None
    assert rec.calls == []
    block = rec.poll()  # 180 s: the verdict held twice
    assert rec.calls == ["refreshRoomInfo"]  # the least disruptive action first
    assert block["attempts_made"] == 1 and block["attempts"][0]["action"] == "refresh"
    assert rec.minutes_after_open(rec.record["attempts"][0]) == 3.0  # the witness took 38 minutes to even close the file


def test_attempts_stop_at_the_limit_and_leave_an_alert_until_the_next_live_session():
    rec = Recorder()  # the new stream is as slow as the old one: nothing helps (the N100 got byte-identical files)
    block = rec.run(3 * 3600)
    assert rec.calls == ["refreshRoomInfo", *RESTART_CALLS, *RESTART_CALLS]
    assert [a["action"] for a in rec.record["attempts"]] == ["refresh", "restart", "restart"] and ssr.MAX_ATTEMPTS == 3
    assert [round(rec.minutes_after_open(a)) for a in rec.record["attempts"]] == [3, 6, 16]
    assert block["exhausted"] is True and "no more attempts this live session" in block["alert"]
    calls_when_exhausted = list(rec.calls)
    rec.run(3600)
    assert rec.calls == calls_when_exhausted  # nothing more, however long the stream stays slow
    rec.now += 10 * 60  # the stream ends: no active poll for longer than the finalizing grace
    rec.streaming = rec.recording = True
    rec.poll()
    assert rec.record["history"][0]["exhausted"] is True and rec.record["attempts"] == []  # a new live session, a new budget
    rec.run(2 * 60)  # the slow file is still slow: confirmed on the second poll of the new session, one refresh, then the wait
    assert rec.calls[len(calls_when_exhausted):] == ["refreshRoomInfo"] and len(rec.record["attempts"]) == 1


def test_the_waits_between_attempts_grow_and_are_the_constants():
    assert list(ssr.ATTEMPT_WAIT_SECONDS) == sorted(set(ssr.ATTEMPT_WAIT_SECONDS)) and len(ssr.ATTEMPT_WAIT_SECONDS) == ssr.MAX_ATTEMPTS
    rec = Recorder()
    rec.run(2 * 3600)
    stamps = [a["at_epoch"] for a in rec.record["attempts"]]
    assert all(later - earlier >= wait for earlier, later, wait in zip(stamps, stamps[1:], ssr.ATTEMPT_WAIT_SECONDS))


@pytest.mark.parametrize("profile", [healthy, slow(0.97), slow(0.91), slow(1.4)], ids=["lagging", "0.97", "0.91", "burst"])
def test_a_healthy_stream_triggers_nothing(profile):
    rec = Recorder(profile)
    for _ in range(300):  # five hours of polls
        assert rec.poll() is None
    assert rec.calls == [] and ssr.STATE_KEY not in rec.state  # not even a record: the adapter's state is as it was


def test_the_one_minute_floor_and_a_missing_ratio_are_not_triggers():
    short = Recorder(slow(0.05))  # 5 % of real time, but the file is only a minute old: `live`'s own floor
    assert short.poll() is None and short.calls == []
    gone = Recorder(slow(0.05))
    gone.no_field = True  # a recorder without the field (an unknown version): no ratio, no action, no error
    assert gone.run(3600) is None and gone.calls == [] and ssr.STATE_KEY not in gone.state
    stalled = Recorder(lambda seq, age: 0.0)  # nothing written yet is no measurement either
    assert stalled.run(3600) is None and stalled.calls == []


def test_an_api_error_means_no_action_and_no_status_error():
    rec = Recorder()
    rec.fail.add("read")
    assert rec.run(3600) is None and rec.calls == [] and ssr.STATE_KEY not in rec.state
    rec.fail.clear()
    rec.fail.add("refreshRoomInfo")  # the first action fails: it is recorded, counts, and nothing else is touched
    block = rec.run(180)
    assert block["attempts"][0]["ok"] is False and "refreshRoomInfo" in block["attempts"][0]["error"]
    assert rec.calls == ["refreshRoomInfo"] and block["pending_start"] is None and "error" not in block


def test_each_attempt_is_recorded_with_the_ratio_before_and_about_a_minute_after():
    rec = Recorder(lambda seq, age: slow(0.12)(seq, age) if seq == 1 else healthy(seq, age))  # the restart finds a good stream
    block = rec.run(30 * 60)
    first, second = block["attempts"]
    assert rec.calls == ["refreshRoomInfo", *RESTART_CALLS]  # the restart helped: no third attempt
    assert (first["action"], first["ratio_before"], first["verdict_before"]) == ("refresh", 0.12, rc.FRAGMENTED)
    assert first["ratio_after"] == 0.12 and first["after_at"] > first["at"] and first["file_after"] == first["file"]
    assert (second["action"], second["ratio_before"]) == ("restart", 0.12)
    assert second["file_after"] != second["file"] and 0.95 <= second["ratio_after"] <= 1.0
    assert second["verdict_after"] == rc.CONTINUOUS and second["stream_host_before"] == "ov-gotcha07"
    assert not block["exhausted"] and block["alert"] is None
    assert [a["n"] for a in rec.record["attempts"]] == [1, 2] and all("at_epoch" in a for a in rec.record["attempts"])  # state keeps more


def test_the_trigger_goes_through_recording_continuity_live(monkeypatch):
    asked = []
    real = rc.live

    def spy(ratio, opened, now):
        asked.append((ratio, opened))
        return real(ratio, opened, now)

    monkeypatch.setattr(rc, "live", spy)
    rec = Recorder()
    rec.run(180)
    assert rec.calls == ["refreshRoomInfo"] and len(asked) == 3 and asked[-1][1] == iso(START)
    # the verdict is the definition's, not the watcher's: a healthy ratio judged FRAGMENTED acts, a slow one judged CONTINUOUS does not
    def verdict(name):
        return rc.Continuity(name, None, None, None, None, None)

    monkeypatch.setattr(rc, "live", lambda *_a: verdict(rc.FRAGMENTED))
    forced = Recorder(healthy)
    forced.run(180)
    assert forced.calls == ["refreshRoomInfo"]
    monkeypatch.setattr(rc, "live", lambda *_a: verdict(rc.CONTINUOUS))
    calm = Recorder(slow(0.05))
    calm.run(3600)
    assert calm.calls == []


def test_the_watcher_holds_no_threshold_or_ratio_comparison_of_its_own():
    text = (ROOT / "ops/recording/slow_stream_recovery.py").read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "FRAGMENTED_MAX_RATIO" not in text and "FRAGMENTED_MIN_LOST" not in text
    assert not re.search(r"\bratio\w*\s*(<|>|<=|>=|==)", code) and not re.search(r"(<|>|<=|>=)\s*0\.\d", code)
    assert "recording_continuity.live(" in code


def test_one_noisy_sample_acts_on_nothing_and_the_recorders_instantaneous_ratio_is_not_read():
    spike = {"n": 0}

    def noisy(seq, age):
        spike["n"] += 1
        return 0.0001 if spike["n"] == 40 else healthy(seq, age)  # a single bad reading in an hour of good ones

    rec = Recorder(noisy)
    rec.run(2 * 3600)
    assert rec.calls == []
    assert all("durationRatio" not in q and "fileMaxTimestamp" in q for q in rec.queries)  # the per-batch figure is never asked


def test_a_refresh_that_worked_is_not_followed_by_a_restart_on_the_loss_the_file_already_had():
    rec = Recorder(lambda seq, age: 0.12 * age if age <= 180 else 0.12 * 180 + (age - 180))  # recovers at the refresh
    rec.run(30 * 60)
    assert rec.calls == ["refreshRoomInfo"]  # the whole file is still <0.9 (the early loss), the stretch since the refresh is 1.0
    assert rec.record["observed"]["ratio"] == pytest.approx(1.0, abs=0.01)
    assert rec.record["observed"]["window_start"] == rec.record["attempts"][0]["at"]


def test_a_restart_that_stopped_the_recording_is_put_right_until_the_recorder_records_again():
    rec = Recorder()
    rec.fail.add("startRecording")
    rec.run(6 * 60)  # attempt 2 at 6 minutes: stop works, start fails
    assert rec.calls[-2:] == RESTART_CALLS and rec.recording is False and rec.record["attempts"][1]["ok"] is False
    rec.poll()
    rec.poll()
    assert rec.calls[-2:] == ["startRecording", "startRecording"]  # one retry per poll
    rec.fail.clear()
    rec.poll()  # the retry works: the recorder records again (a new file) ...
    assert rec.recording is True and rec.calls[-1] == "startRecording"
    rec.poll()  # ... and the next poll sees it recording and closes the book
    assert rec.record["pending_start"] is None
    for _ in range(30):
        rec.poll()
    assert rec.calls.count("stopRecording") == 2  # and nothing is stopped again before the wait has passed


def test_a_start_that_never_works_is_retried_a_bounded_number_of_times_then_alerted():
    rec = Recorder()
    rec.fail.add("startRecording")
    rec.run(6 * 60)
    rec.run(60 * 60)
    assert rec.calls.count("startRecording") == 1 + ssr.START_RETRY_LIMIT and "start the recording by hand" in rec.record["start_alert"]
    rec.recording = True  # someone starts it by hand: the alert is over
    rec.poll()
    assert "start_alert" not in rec.record and rec.record["pending_start"] is None


def test_a_stop_that_was_not_applied_leaves_the_recorder_alone():
    rec = Recorder()
    rec.fail.add("stopRecording")
    rec.run(6 * 60)
    assert rec.calls[-1] == "stopRecording" and "startRecording" not in rec.calls and rec.recording is True
    rec.poll()
    assert rec.record["pending_start"] is None and rec.calls.count("startRecording") == 0


def test_the_intent_is_durable_before_the_recorder_is_touched():
    rec = Recorder()
    rec.run(6 * 60)
    assert rec.seen_at_mutation == [1, 2, 2]  # each mutation found its attempt already persisted


def test_nothing_is_judged_while_the_recorder_is_not_recording():
    rec = Recorder()
    rec.recording = False
    assert rec.run(3600) is None and rec.calls == []


def test_the_12_05_witness_is_acted_on_within_minutes_of_the_file_opening():
    """The three files of 2010-06-09 (media/wall 0.179, 0.120, 0.111 over 2271 s, 1272 s, 495 s); the first one was
    continuous for its first 158 s (A-CONCLUSION-gap1205), then squeezed."""
    first = Recorder(lambda seq, age: min(age, 158.0) + max(0.0, age - 158.0) * 0.1175)
    first.run(10 * 60)
    attempt = first.record["attempts"][0]
    assert attempt["action"] == "refresh" and 3 <= first.minutes_after_open(attempt) <= 5  # not 38 minutes
    for ratio in (0.120, 0.111):
        again = Recorder(slow(ratio))
        again.run(10 * 60)
        assert again.calls and 2 <= again.minutes_after_open(again.record["attempts"][0]) <= 4


# --- the adapter's wiring and the controls -------------------------------------------------------------------------------

BASE_ROOM_QUERY_SHA256 = "c56aa75ddbbbaa85dcb4f63118043a6015c05839b1b122c3c632dd6ca9e630d4"  # GRAPHQL_ROOM_QUERY at base 9295e6b00


def _args(tmp_path: Path) -> argparse.Namespace:
    return argparse.Namespace(
        room=ROOM, endpoint="http://127.0.0.1:1/graphql", record_root=tmp_path / "recordings",
        status_path=tmp_path / "runtime/status.json", state_path=tmp_path / "runtime/state.json",
        webhook_journal=tmp_path / "runtime/webhook-events.jsonl", env_file=tmp_path / "missing.env",
        recorder_config=tmp_path / "missing-config.json", cookie_health_refresh=6 * 3600, cookie_health_timeout=1.0,
        managed_since_epoch=0.0, api_timeout=1.0, inactive_grace_seconds=360, status_continuity_max_gap_seconds=150,
        max_finalize=8, ffmpeg="ffmpeg", ffprobe="ffprobe",
    )


class WireRecorder:
    """The recorder behind the adapter's own transport (`graphql_request`), so the real wiring of run_once is exercised."""

    def __init__(self, tmp_path: Path, monkeypatch, profile) -> None:
        self.args = _args(tmp_path)
        self.args.record_root.mkdir(parents=True)
        self.clock = START
        self.opened = START
        self.profile = profile
        self.requests: list[tuple[str, dict]] = []
        self.batch_sample: float | None = None  # the recorder's per-batch `durationRatio` (a real recorder answers it; the code must not)
        self.asked_batch_sample = False
        self.fail_mutations = False
        self.room = {"streaming": True, "recording": True, "danmakuConnected": True,
                     "ioStats": {"streamHost": "ov-gotcha07"}, "recordingStats": {"currentFileSize": 1234}}
        relative = "2010-06-09/22966160_20100609-20-59-33.flv"
        state = {"schema_version": adapter.STATE_SCHEMA_VERSION, "managed_since_epoch": 0.0, "finalized": {},
                 "webhook_event_ids": {}, "source_dispositions": {},
                 "webhook_files": {relative: {"status": "OPEN", "file_open_time": iso(START), "session_id": "s1"}}}
        self.args.state_path.parent.mkdir(parents=True)
        self.args.state_path.write_text(json.dumps(state), encoding="utf-8")
        monkeypatch.setattr(adapter.time, "time", lambda: self.clock)
        monkeypatch.setattr(adapter, "graphql_request", self._request)
        monkeypatch.setattr(adapter, "query_room_status", self._room_status)

    def _room_status(self, _endpoint, _room, *, query=adapter.GRAPHQL_ROOM_QUERY, **_k):
        if "durationRatio" in query:  # the base's and round 1's per-batch read: answered like the real recorder, flagged
            self.asked_batch_sample = True
            return {"recordingStats": {"durationRatio": self.batch_sample}}
        if query == ssr.FILE_STATS_QUERY:
            return {"recordingStats": {"fileMaxTimestamp": int(self.profile(self.clock - self.opened) * 1000)}}
        return json.loads(json.dumps(self.room))

    def _request(self, endpoint, query, variables, **kwargs):
        self.requests.append((query, variables))
        if self.fail_mutations:
            raise adapter.AdapterError("recorder GraphQL unavailable: URLError: refused")
        return {"refreshRoomInfo": {"objectId": "x"}}

    def tick(self, seconds: float = POLL) -> int:
        self.clock += seconds
        return adapter.run_once(self.args)

    def status(self) -> dict:
        return json.loads(self.args.status_path.read_text(encoding="utf-8"))

    def state(self) -> dict:
        return json.loads(self.args.state_path.read_text(encoding="utf-8"))


def test_run_once_acts_through_the_recorders_graphql_and_records_the_attempt(tmp_path, monkeypatch):
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: 0.12 * age)
    codes = [wire.tick() for _ in range(3)]
    assert codes == [0, 0, 0]
    assert wire.requests == [("mutation SlowStream($roomId: Int!) { refreshRoomInfo(roomId: $roomId) { objectId } }",
                              {"roomId": ROOM})]
    status = wire.status()
    attempt = status["slow_stream_recovery"]["attempts"][0]
    assert status["error"] is None and attempt["action"] == "refresh" and attempt["ratio_before"] == 0.12
    assert wire.state()[ssr.STATE_KEY]["attempts"][0]["at"] == attempt["at"]  # the adapter's state keeps it too


def test_a_failing_mutation_is_recorded_and_never_a_status_error(tmp_path, monkeypatch):
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: 0.12 * age)
    wire.fail_mutations = True
    assert [wire.tick() for _ in range(3)] == [0, 0, 0]
    status = wire.status()
    assert status["error"] is None and status["service_reachable"] is True
    assert status["slow_stream_recovery"]["attempts"][0]["ok"] is False


def test_a_healthy_stream_leaves_the_status_exactly_as_it_was(tmp_path, monkeypatch):
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: age - 1.5)
    for _ in range(10):
        assert wire.tick() == 0
    status = wire.status()
    assert "slow_stream_recovery" not in status and wire.requests == [] and ssr.STATE_KEY not in wire.state()
    assert wire.asked_batch_sample is False  # R2-1: the recorder's per-batch sample is never asked
    # R2-1, the one named exception to "as it was": `recording_duration_ratio` is the open file's ratio since it opened
    assert status["recording_duration_ratio"] == pytest.approx(1.0 - 1.5 / (10 * POLL), abs=1e-6)
    assert sorted(status) == sorted(BASE_STATUS_KEYS)
    assert hashlib.sha256(adapter.GRAPHQL_ROOM_QUERY.encode()).hexdigest() == BASE_ROOM_QUERY_SHA256


def test_an_adapter_installed_without_its_sibling_modules_runs_as_before(tmp_path, monkeypatch):
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: 0.12 * age)
    monkeypatch.setattr(adapter, "slow_stream_recovery", None)
    assert [wire.tick() for _ in range(5)] == [0] * 5
    assert "slow_stream_recovery" not in wire.status() and wire.requests == []


@pytest.mark.parametrize("with_siblings", [True, False])
def test_the_installed_layout_imports_the_siblings_or_says_it_cannot(tmp_path, with_siblings):
    """/opt/bilive/recording/ holds the adapter script and its siblings flat (no `ops` package): the import fallbacks."""
    for name in ("bililive_recorder_adapter.py", *(("slow_stream_recovery.py", "recording_continuity.py") if with_siblings else ())):
        (tmp_path / name).write_bytes((ROOT / "ops/recording" / name).read_bytes())
    (tmp_path / "recording_archive.py").write_bytes((ROOT / "ops/recording/recording_archive.py").read_bytes())
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import bililive_recorder_adapter as a; "
            "print(a.SLOW_STREAM_RECOVERY_UNAVAILABLE)")
    # -I + no PYTHONPATH: the installed layout has no repo on its path. CI runs with PYTHONPATH=<tree>, which would
    # make `from ops.recording import ...` succeed even when the flat siblings are missing and hide the failure case.
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    out = subprocess.run([sys.executable, "-I", "-c", code, str(tmp_path)], cwd=tmp_path, env=env, capture_output=True,
                         text=True, check=True)
    assert (out.stdout.strip() == "None") is with_siblings
    assert with_siblings or "ModuleNotFoundError" in out.stdout


BASE_STATUS_KEYS = [
    "actual_quality_number", "backend", "bilibili_cookie", "danmaku_connected", "error", "finalize_errors", "finalized",
    "finalizing", "generated_at", "generated_at_epoch", "inactive_grace_remaining_seconds", "latest_source", "live_status",
    "real_stream_format", "rec_rate", "rec_total", "recording", "recording_duration_ratio", "recording_path",
    "requested_quality_number", "requested_quality_priority", "room_id", "running_status", "schema_version",
    "service_reachable", "stream_host", "streaming", "total_input_bytes", "total_output_bytes",
]


# --- round 2 / R2-1: one ratio for the open file ---------------------------------------------------------------------------

def _audit(wire: WireRecorder) -> dict:
    """The audit as the cron runs it, on the status.json and adapter-state.json the adapter just wrote."""
    return audit_module.audit(status_path=wire.args.status_path, state_path=wire.args.state_path, lookback_hours=96,
                              now_epoch=wire.clock)


def test_a_healthy_stream_whose_per_batch_sample_is_0_2_is_not_fragmented_by_the_audit(tmp_path, monkeypatch):
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: age - 1.5)
    wire.batch_sample = 0.2  # one noisy batch (the base and round 1 wrote this into the status field)
    for _ in range(10):
        wire.tick()
    assert wire.status()["recording_duration_ratio"] > 0.98
    verdict = _audit(wire)
    assert "fragmented_recordings" not in verdict and verdict["healthy"] is True


def test_a_slow_stream_whose_last_batch_reads_1_2_is_fragmented_by_the_audit(tmp_path, monkeypatch):
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: 0.15 * age)  # the whole file runs at 0.15 ...
    wire.batch_sample = 1.2  # ... but the last batch happened to look fine (the base and round 1 missed it)
    for _ in range(3):
        wire.tick()
    assert wire.status()["recording_duration_ratio"] == pytest.approx(0.15, abs=1e-6)
    found, = _audit(wire)["fragmented_recordings"]
    assert found["open"] is True and found["ratio"] == pytest.approx(0.15, abs=1e-3)


def test_the_status_field_and_the_watcher_get_their_ratio_from_the_same_function(tmp_path, monkeypatch):
    sentinel, calls = 0.432, []  # the watcher records ratios to 3 places

    def one_measure(media, since, now, base=0.0):
        calls.append(media)
        return sentinel

    monkeypatch.setattr(ssr, "measure_ratio", one_measure)
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: age - 1.5)  # healthy by its media: only the sentinel can make it slow
    for _ in range(3):
        wire.tick()
    assert wire.status()["recording_duration_ratio"] == sentinel  # the status field took it from `measure_ratio` ...
    assert wire.state()[ssr.STATE_KEY]["attempts"][0]["ratio_before"] == sentinel  # ... and so did the watcher: it acted on it
    assert len(calls) >= 6  # both asked it, on every poll
    for name in ("ops/recording/bililive_recorder_adapter.py", "ops/recording/record_health_audit.py"):
        code = "\n".join(line for line in (ROOT / name).read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))
        assert "durationRatio" not in code and "fileMaxTimestamp" not in code and "query_duration_ratio" not in code, name
    watcher = (ROOT / "ops/recording/slow_stream_recovery.py").read_text(encoding="utf-8")
    assert len(re.findall(r"/\s*wall\b", watcher)) == 1  # the one division, inside `measure_ratio`


def test_measure_ratio_is_media_over_wall_and_says_none_when_it_cannot():
    opened = iso(START)
    now = datetime.fromtimestamp(START + 600, tz=TZ8)
    assert ssr.measure_ratio(90.0, opened, now) == pytest.approx(0.15)
    assert ssr.measure_ratio(190.0, opened, now, 100.0) == pytest.approx(0.15)  # a stretch that began with 100 s already written
    for unusable in (ssr.measure_ratio(None, opened, now), ssr.measure_ratio(90.0, "not a time", now),
                     ssr.measure_ratio(90.0, iso(START + 600), now), ssr.measure_ratio(90.0, opened, now, 100.0)):
        assert unusable is None


def test_open_file_ratio_is_none_unless_recording_a_ledger_open_file_and_never_raises():
    rec = Recorder(slow(0.15))
    rec.now = now = START + 600
    room = {"recording": True}
    assert ssr.open_file_ratio(rec.state, room, rec.api, now) == pytest.approx(0.15)  # from the file's open
    assert ssr.open_file_ratio(rec.state, {"recording": False}, rec.api, now) is None
    assert ssr.open_file_ratio({"webhook_files": {}}, room, rec.api, now) is None
    rec.fail.add("read")
    assert ssr.open_file_ratio(rec.state, room, rec.api, now) is None  # an API error is "no ratio", not an exception
    assert ssr.open_file_ratio({"webhook_files": 5}, room, rec.api, now) is None


# --- round 2 / R2-2: the alerts reach the audit and the monitor -----------------------------------------------------------

ALERT_IDS = {"recording_slow_stream_unrepaired", "recording_start_by_hand"}


def _slow_problems(monitor, audit: dict) -> list[dict]:
    probe = _host_probe({"n100": _n100()})
    probe["record_health"] = audit
    _, problems, _, _ = monitor.evaluate(probe, {})
    return [p for p in problems if p["id"] in ALERT_IDS]


def test_an_exhausted_alert_becomes_exactly_one_problem_through_audit_then_monitor(tmp_path, monkeypatch):
    monitor = _monitor(monkeypatch, tmp_path / "reports")
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: 0.12 * age)  # the reconnects find the same slow stream
    for _ in range(40):
        wire.tick()
    status = wire.status()["slow_stream_recovery"]
    assert status["exhausted"] is True and status["alert"] and status["start_alert"] is None
    audit = _audit(wire)
    assert [a["kind"] for a in audit["slow_stream_alerts"]] == ["exhausted"] and audit["slow_stream_alerts"][0]["attempts_made"] == 3
    problem, = _slow_problems(monitor, audit)
    assert problem["id"] == "recording_slow_stream_unrepaired" and problem["sev"] == "DOWN" and problem["fix"]
    for _ in range(10):  # more polls of the same standing alert: still the one problem under the one id
        wire.tick()
    again, = _slow_problems(monitor, _audit(wire))
    assert again["id"] == problem["id"] and again["sev"] == problem["sev"]
    assert {p["id"] for p in monitor.evaluate({**_host_probe({"n100": _n100()}), "record_health": _audit(wire)}, {})[1]} >= ALERT_IDS & {again["id"]}


def test_a_start_alert_becomes_exactly_one_problem_through_audit_then_monitor(tmp_path, monkeypatch):
    monitor = _monitor(monkeypatch, tmp_path / "reports")
    wire = WireRecorder(tmp_path, monkeypatch, lambda age: 0.12 * age)
    real_request = wire._request

    def stop_works_start_fails(endpoint, query, variables, **kwargs):
        wire.requests.append((query, variables))
        if "stopRecording" in query:
            wire.room["recording"] = False  # the recorder stopped (streaming stays: the stream is live, nothing records it)
            return {"stopRecording": {"objectId": "x"}}
        if "startRecording" in query:
            raise adapter.AdapterError("recorder GraphQL error: could not start")
        return real_request(endpoint, query, variables, **kwargs)

    monkeypatch.setattr(adapter, "graphql_request", stop_works_start_fails)
    for _ in range(40):
        wire.tick()
    block = wire.status()["slow_stream_recovery"]
    assert block["start_alert"] and "start the recording by hand" in block["start_alert"]
    audit = _audit(wire)
    assert "start" in [a["kind"] for a in audit["slow_stream_alerts"]]
    started = [p for p in _slow_problems(monitor, audit) if p["id"] == "recording_start_by_hand"]
    assert len(started) == 1 and started[0]["sev"] == "DOWN"
    wire.room["recording"] = True  # someone starts it by hand: the alert ends with the next poll
    wire.tick()
    assert "start_alert" not in (wire.status().get("slow_stream_recovery") or {}) or not wire.status()["slow_stream_recovery"]["start_alert"]
    assert [a for a in _audit(wire).get("slow_stream_alerts", []) if a["kind"] == "start"] == []


def test_a_healthy_stream_and_a_recovered_one_give_no_problem(tmp_path, monkeypatch):
    monitor = _monitor(monkeypatch, tmp_path / "reports")
    healthy_wire = WireRecorder(tmp_path / "healthy", monkeypatch, lambda age: age - 1.5)
    for _ in range(30):
        healthy_wire.tick()
    assert "slow_stream_alerts" not in _audit(healthy_wire) and _slow_problems(monitor, _audit(healthy_wire)) == []
    # a recovery that worked: slow for 3 minutes, the first refresh puts it right, the stream stays healthy after it
    recovered = WireRecorder(tmp_path / "recovered", monkeypatch,
                             lambda age: 0.12 * age if age <= 180 else 0.12 * 180 + (age - 180))
    for _ in range(40):
        recovered.tick()
    block = recovered.status()["slow_stream_recovery"]
    assert block["attempts_made"] == 1 and block["alert"] is None and block["start_alert"] is None and block["exhausted"] is False
    assert "slow_stream_alerts" not in _audit(recovered) and _slow_problems(monitor, _audit(recovered)) == []


def test_the_audit_ignores_a_malformed_block_and_the_monitor_ignores_unknown_kinds():
    assert audit_module._slow_stream_alerts({"slow_stream_recovery": "x"}) == []
    assert audit_module._slow_stream_alerts({"slow_stream_recovery": {"alert": 5, "start_alert": ""}}) == []
    assert audit_module._slow_stream_alerts({}) == []
    from scripts import slice_monitor_recorders as recorders
    assert recorders.slow_stream_problems({"slow_stream_alerts": [{"kind": "other", "message": "x"}, "junk", None]}) == []
    twice = {"slow_stream_alerts": [{"kind": "exhausted", "attempts_made": 3, "message": "a"},
                                    {"kind": "exhausted", "attempts_made": 3, "message": "b"}]}
    assert len(recorders.slow_stream_problems(twice)) == 1  # one problem per kind, however many entries
