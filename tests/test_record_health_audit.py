from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ops" / "recording" / "record_health_audit.py"
NOW = 1_788_393_600.0  # 2010-01-28T00:00:00Z
RELATIVE = "2010-01-27/22966160_20100127-23-59-00.flv"


def test_local_capture_health_reports_archive_backlog_without_cloud_probe(tmp_path: Path) -> None:
    from ops.recording import record_health_audit
    from ops.recording import recording_archive
    status, state = _write_ledgers(
        tmp_path, webhook={RELATIVE: {"status": "CLOSED", "file_size": 1}},
        finalized={RELATIVE: {"source_size": 1}},
    )
    spool = tmp_path / "spool"
    for name in recording_archive.artifact_paths(RELATIVE):
        path = spool / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    result = record_health_audit.audit(status_path=status, state_path=state,
                                      lookback_hours=96, now_epoch=NOW, spool_root=spool,
                                      archive_state_path=tmp_path / "not-yet-created.json")
    assert result["healthy"] is True
    assert result["spool"]["archive_pending_segments"] == [RELATIVE]
    assert "RECORDING_ARCHIVE_BACKLOG" in result["spool"]["warnings"]


def test_local_capture_health_rejects_missing_unarchived_spool_file(tmp_path: Path) -> None:
    from ops.recording import record_health_audit
    status, state = _write_ledgers(
        tmp_path, webhook={RELATIVE: {"status": "CLOSED", "file_size": 1}},
        finalized={RELATIVE: {"source_size": 1}},
    )
    spool = tmp_path / "spool"
    spool.mkdir()
    result = record_health_audit.audit(status_path=status, state_path=state,
                                      lookback_hours=96, now_epoch=NOW, spool_root=spool,
                                      archive_state_path=tmp_path / "not-yet-created.json")
    assert result["healthy"] is False
    assert any("missing without verified archive" in issue for issue in result["unresolved"])


def _write_ledgers(
    tmp_path: Path,
    *,
    generated: float = NOW,
    state_epoch: float = NOW,
    recording: bool | None = False,
    webhook: dict[str, object] | None = None,
    finalized: dict[str, object] | None = None,
    dispositions: dict[str, object] | None = None,
    status_extra: dict[str, object] | None = None,
) -> tuple[Path, Path]:
    status = tmp_path / "status.json"
    state = tmp_path / "adapter-state.json"
    status.write_text(
        json.dumps(
            {
                "schema_version": "recorder-neutral-status.v1",
                "room_id": "22966160",
                "generated_at_epoch": generated,
                "service_reachable": True,
                "streaming": recording,
                "recording": recording,
                "error": None,
                "finalize_errors": [],
                **(status_extra or {}),
            }
        ),
        encoding="utf-8",
    )
    state.write_text(
        json.dumps(
            {
                "schema_version": "bililive-recorder-adapter-state.v1",
                "last_room_status_epoch": state_epoch,
                "webhook_files": webhook or {},
                "finalized": finalized or {},
                "source_dispositions": dispositions or {},
                "source_disposition_identity_rebinds": {},
                "source_disposition_identity_rebind_tasks": {},
            }
        ),
        encoding="utf-8",
    )
    return status, state


def _run(status: Path, state: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--lookback-hours",
            "96",
            "--status-path",
            str(status),
            "--state-path",
            str(state),
            "--now-epoch",
            str(NOW),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_health_audit_happy_and_emits_one_stable_json_line(tmp_path: Path) -> None:
    status, state = _write_ledgers(
        tmp_path,
        recording=True,
        webhook={RELATIVE: {"status": "OPEN", "session_id": "active-session"}},
    )

    result = _run(status, state)

    assert result.returncode == 0
    assert result.stderr == ""
    assert result.stdout.count("\n") == 1
    payload = json.loads(result.stdout)
    assert payload["status"] == "PASS"
    assert payload["healthy"] is True
    assert payload["inventory"]["open"] == [RELATIVE]
    assert payload["adapter_state_age_seconds"] == 0


def test_health_audit_fails_stale_status_or_adapter_state(tmp_path: Path) -> None:
    status, state = _write_ledgers(tmp_path, generated=NOW - 181)
    result = _run(status, state)
    assert result.returncode == 1
    assert "status stale: 181s" in json.loads(result.stdout)["unresolved"]

    status, state = _write_ledgers(tmp_path, state_epoch=NOW - 181)
    result = _run(status, state)
    assert result.returncode == 1
    assert "adapter-state stale: 181s" in json.loads(result.stdout)["unresolved"]


def test_health_audit_fails_unresolved_closed_and_open_recording_mismatch(
    tmp_path: Path,
) -> None:
    status, state = _write_ledgers(
        tmp_path,
        webhook={RELATIVE: {"status": "CLOSED"}},
    )
    result = _run(status, state)
    payload = json.loads(result.stdout)
    assert result.returncode == 1
    assert "CLOSED source lacks finalized or disposition binding" in " ".join(
        payload["unresolved"]
    )

    status, state = _write_ledgers(
        tmp_path,
        webhook={RELATIVE: {"status": "OPEN"}},
    )
    result = _run(status, state)
    payload = json.loads(result.stdout)
    assert result.returncode == 1
    assert "OPEN source is not currently recording" in " ".join(payload["unresolved"])

    second = "2010-01-27/22966160_20100127-23-58-00.flv"
    status, state = _write_ledgers(
        tmp_path,
        recording=True,
        webhook={RELATIVE: {"status": "OPEN"}, second: {"status": "OPEN"}},
    )
    result = _run(status, state)
    assert result.returncode == 1
    assert "active OPEN source count is 2" in " ".join(
        json.loads(result.stdout)["unresolved"]
    )


def test_health_audit_accepts_typed_connection_stub_disposition(tmp_path: Path) -> None:
    status, state = _write_ledgers(
        tmp_path,
        webhook={RELATIVE: {"status": "CLOSED"}},
        dispositions={
            RELATIVE: {
                "schema_version": "recording-connection-stub.v1",
                "status": "IGNORED_CONNECTION_STUB",
                "reason_code": "RECORDER_CONNECTION_STUB_NO_DECODABLE_VIDEO",
            }
        },
    )

    result = _run(status, state)

    assert result.returncode == 0
    assert json.loads(result.stdout)["status"] == "PASS"


def test_health_audit_allows_only_same_session_closed_pending_while_recording(
    tmp_path: Path,
) -> None:
    open_relative = "2010-01-27/22966160_20100127-23-58-00.flv"
    session_id = "active-session"
    status, state = _write_ledgers(
        tmp_path,
        recording=True,
        webhook={
            RELATIVE: {"status": "CLOSED", "session_id": session_id},
            open_relative: {"status": "OPEN", "session_id": session_id},
        },
    )

    result = _run(status, state)

    payload = json.loads(result.stdout)
    assert result.returncode == 0
    assert payload["inventory"]["pending_active_session"] == [RELATIVE]
    assert payload["unresolved"] == []

    status, state = _write_ledgers(
        tmp_path,
        recording=True,
        webhook={
            RELATIVE: {"status": "CLOSED", "session_id": "different-session"},
            open_relative: {"status": "OPEN", "session_id": session_id},
        },
    )

    result = _run(status, state)

    payload = json.loads(result.stdout)
    assert result.returncode == 1
    assert RELATIVE in payload["inventory"]["closed_unresolved"]
    assert any("does not match active OPEN session" in item for item in payload["unresolved"])


def test_health_audit_uses_action_for_truncated_disposition(tmp_path: Path) -> None:
    status, state = _write_ledgers(
        tmp_path,
        webhook={RELATIVE: {"status": "CLOSED"}},
        dispositions={
            RELATIVE: {
                "schema_version": "recording-truncated-source-disposition.v1",
                "action": "IGNORED_TRUNCATED_RECONNECT_FRAGMENT",
            }
        },
    )

    result = _run(status, state)

    assert result.returncode == 0
    assert json.loads(result.stdout)["status"] == "PASS"


# ----- a recording the recorder stitched from fragments (ops/recording/recording_continuity.py) -------------------------

def _closed_row(duration: float, opened: str, closed: str) -> dict[str, object]:
    return {"status": "CLOSED", "file_size": 1, "duration": duration, "file_open_time": opened, "file_close_time": closed,
            "session_id": "s", "opening_event_id": "o", "closing_event_id": "c"}


def test_health_audit_reports_a_fragmented_closed_file_without_making_the_recorder_unhealthy(tmp_path: Path) -> None:
    """The three slow-stream files of 12-05 kept 11-18% of their wall-clock span; they are whole files, so the recorder is
    healthy, but their stretches are not recorded: the audit names them for the monitor."""
    slow = "2010-01-27/22966160_20100127-22-00-07.flv"
    whole = "2010-01-27/22966160_20100127-22-30-07.flv"
    status, state = _write_ledgers(tmp_path, webhook={
        slow: _closed_row(55.0, "2010-01-27T22:00:07.465+08:00", "2010-01-27T22:08:22.769+08:00"),
        whole: _closed_row(1804.2, "2010-01-27T22:30:07.000+08:00", "2010-01-27T23:00:11.000+08:00")},
        finalized={slow: {"source_size": 1}, whole: {"source_size": 1}})
    payload = json.loads(_run(status, state).stdout)
    assert payload["healthy"] is True
    assert payload["fragmented_recordings"] == [{"relative_path": slow, "ratio": 0.111, "duration_seconds": 55.0,
                                                 "wall_seconds": 495.304}]


def test_health_audit_output_is_unchanged_when_no_closed_file_is_fragmented(tmp_path: Path) -> None:
    status, state = _write_ledgers(tmp_path, webhook={
        RELATIVE: _closed_row(1804.2, "2010-01-27T23:30:00.000+08:00", "2010-01-28T00:00:04.000+08:00")},
        finalized={RELATIVE: {"source_size": 1}})
    payload = json.loads(_run(status, state).stdout)
    assert "fragmented_recordings" not in payload and payload["healthy"] is True
    status, state = _write_ledgers(tmp_path, webhook={RELATIVE: {"status": "CLOSED", "file_size": 1}},
                                   finalized={RELATIVE: {"source_size": 1}})
    assert "fragmented_recordings" not in json.loads(_run(status, state).stdout)       # no close evidence: unknown, not named


def test_health_audit_finds_the_file_being_written_from_the_recorders_own_ratio(tmp_path: Path) -> None:
    """A slow stream is found while its file is still open (the adapter writes the recorder's `durationRatio` into
    status.json): the same definition as for a closed file, asked with the media the ratio says it has by now."""
    opened = "2010-01-27T23:40:00+00:00"                                              # open for 1200 s at NOW
    open_row = {"status": "OPEN", "session_id": "active-session", "file_open_time": opened}
    for ratio, expected in ((0.12, True), (1.0, False), (0.97, False), (None, False), ("x", False)):
        status, state = _write_ledgers(tmp_path, recording=True, webhook={RELATIVE: open_row},
                                       status_extra={"recording_duration_ratio": ratio})
        payload = json.loads(_run(status, state).stdout)
        assert payload["healthy"] is True
        assert ("fragmented_recordings" in payload) is expected, ratio
    status, state = _write_ledgers(tmp_path, recording=True, webhook={RELATIVE: open_row},
                                   status_extra={"recording_duration_ratio": 0.12})
    assert json.loads(_run(status, state).stdout)["fragmented_recordings"] == [
        {"relative_path": RELATIVE, "open": True, "ratio": 0.12, "duration_seconds": 144.0, "wall_seconds": 1200.0}]
    status, state = _write_ledgers(tmp_path, recording=False, webhook={RELATIVE: {"status": "CLOSED", "file_size": 1}},
                                   status_extra={"recording_duration_ratio": 0.12})
    assert "fragmented_recordings" not in json.loads(_run(status, state).stdout)        # not recording: no live verdict
