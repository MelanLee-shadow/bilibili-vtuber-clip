from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ops" / "recording" / "record_health_audit.py"
NOW = 1_788_393_600.0  # T00:00:00Z
RELATIVE = "2026-09-02/22966160_20260902-23-59-00.flv"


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


def test_local_capture_health_names_a_failing_rescued_row_beside_the_failing_sealed_ones(tmp_path: Path) -> None:
    from ops.recording import record_health_audit
    from ops.recording import recording_archive
    status, state = _write_ledgers(
        tmp_path, webhook={RELATIVE: {"status": "CLOSED", "file_size": 1}}, finalized={RELATIVE: {"source_size": 1}},
    )
    spool = tmp_path / "spool"
    spool.mkdir()
    rescued = "2026-12-05/22966160_20261205-21-02-08.flv"
    archive = tmp_path / "archive-state.json"
    archive.write_text(json.dumps({
        "generated_at_epoch": NOW, "schema_version": recording_archive.ARCHIVE_SCHEMA,
        "segments": {RELATIVE: {"phase": "pending", "error": "ArchiveError", "reason": "sealed trouble"}},
        "rescued": {rescued: {"phase": "pending", "error": "ArchiveError", "reason": "destination exists without this mover's creation receipt"},
                    "2026-12-09/22966160_20261209-21-00-44.flv": {"phase": "verified"}}}))
    result = record_health_audit.audit(status_path=status, state_path=state, lookback_hours=96, now_epoch=NOW,
                                      spool_root=spool, archive_state_path=archive)
    assert result["spool"]["mover_errors"] == {RELATIVE: "sealed trouble",
                                               "rescued:" + rescued: "destination exists without this mover's creation receipt"}


def _xml(*, d: int = 0, sc: int = 0, gift: int = 0, guard: int = 0) -> str:
    """A recorder xml of the shape BililiveRecorder 2.18 writes: one indented line per event, the stylesheet at the end."""
    lines = [f'  <d p="1.0,1,25,16777215,0,0,1,0" user="u">hi{i}</d>' for i in range(d)]
    lines += [f'  <sc ts="2.0" user="u" uid="1" price="30" time="60" raw="{{}}">sc{i}</sc>' for i in range(sc)]
    lines += ['  <gift ts="3.0" user="u" uid="1" giftname="小花花" giftcount="1" raw="{}" />' for _ in range(gift)]
    lines += ['  <guard ts="4.0" user="u" uid="1" level="3" count="1" raw="{}" />' for _ in range(guard)]
    return ('<?xml version="1.0" encoding="utf-8"?>\n<i>\n  <chatserver>chat.bilibili.com</chatserver>\n'
            '  <BililiveRecorder version="2.18.0" />\n' + "\n".join(lines) + "\n"
            '  <BililiveRecorderXmlStyle><z:stylesheet xmlns:z="http://www.w3.org/1999/XSL/Transform" version="1.0">'
            '<z:value-of select="@giftname"/></z:stylesheet></BililiveRecorderXmlStyle>\n</i>\n')


SEGMENTS = [f"2026-09-02/22966160_20260902-2{h}-00-00.flv" for h in (0, 1, 2)]


def _audit_streams(tmp_path: Path, xmls: dict[str, str | None], *, sessions: dict[str, str] | None = None) -> dict:
    from ops.recording import record_health_audit, recording_archive
    tmp_path.mkdir(parents=True, exist_ok=True)
    spool = tmp_path / "spool"
    for relative, text in xmls.items():
        for name in recording_archive.artifact_paths(relative):
            (spool / name).parent.mkdir(parents=True, exist_ok=True)
            (spool / name).write_bytes(b"x")
        if text is None:
            (spool / relative.replace(".flv", ".xml")).unlink()
        else:
            (spool / relative.replace(".flv", ".xml")).write_text(text, encoding="utf-8")
    webhook = {r: {"status": "CLOSED", "file_size": 1, "session_id": (sessions or {}).get(r, "s1")} for r in xmls}
    status, state = _write_ledgers(tmp_path, webhook=webhook, finalized={r: {"source_size": 1} for r in xmls})
    spool.mkdir(exist_ok=True)
    return record_health_audit.audit(status_path=status, state_path=state, lookback_hours=96, now_epoch=NOW, spool_root=spool,
                                     archive_state_path=tmp_path / "no-archive.json")


def test_a_whole_stream_with_danmaku_and_sc_and_no_gift_line_fails_the_audit(tmp_path: Path) -> None:
    """The OCI3 recordings: danmaku, SC and guard kept, `<gift>` never written."""
    result = _audit_streams(tmp_path, {SEGMENTS[0]: _xml(d=400, sc=6, guard=1), SEGMENTS[1]: _xml(d=300, sc=2)})
    assert result["healthy"] is False
    gap, = result["gift_capture_gaps"]
    assert gap == {"stream": "s1", "files": SEGMENTS[:2], "danmaku": 700, "sc": 8, "guard": 1, "gift": 0}
    assert any(issue.startswith("gift capture missing: s1 has 700 danmaku") for issue in result["unresolved"])


def test_a_stream_that_kept_any_gift_anywhere_in_it_passes_and_so_do_quiet_or_unreadable_ones(tmp_path: Path) -> None:
    # one gift in the last segment of the stream is a recorder that keeps gifts
    ok = _audit_streams(tmp_path / "a", {SEGMENTS[0]: _xml(d=500, sc=3), SEGMENTS[1]: _xml(d=100, gift=1)})
    assert ok["healthy"] is True, ok["unresolved"]
    # a connection stub or a stream nobody talked in is not evidence
    assert _audit_streams(tmp_path / "b", {SEGMENTS[0]: _xml(d=199, sc=1)}).get("gift_capture_gaps") is None
    # the mover evicted the segment that held the gifts: the tail left in the spool is not evidence about the stream
    tail = _audit_streams(tmp_path / "c", {SEGMENTS[0]: None, SEGMENTS[1]: _xml(d=956, sc=4)})
    assert "gift_capture_gaps" not in tail
    # nor is a truncated xml read as "no gifts"
    assert "gift_capture_gaps" not in _audit_streams(tmp_path / "d", {SEGMENTS[0]: _xml(d=900), SEGMENTS[1]: "<i><d>"})


def test_gift_gaps_are_judged_per_stream_not_across_streams(tmp_path: Path) -> None:
    result = _audit_streams(tmp_path, {SEGMENTS[0]: _xml(d=300, gift=5), SEGMENTS[1]: _xml(d=300, sc=1)},
                            sessions={SEGMENTS[1]: "s2"})
    assert [g["stream"] for g in result["gift_capture_gaps"]] == ["s2"]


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


def test_finalize_errors_name_the_files_not_the_ffmpeg_text(tmp_path: Path) -> None:
    names = [f"2026-09-02/22966160_20260902-0{i}-00-00.flv" for i in range(1, 8)]
    errors = [{"source": f"/opt/bilive/recording/{n}", "error": "ffmpeg: Invalid data found when processing input " * 20} for n in names]
    status, state = _write_ledgers(tmp_path, status_extra={"finalize_errors": errors})
    payload = json.loads(_run(status, state).stdout)
    [issue] = [i for i in payload["unresolved"] if i.startswith("status.finalize_errors is non-empty")]
    assert issue == "status.finalize_errors is non-empty: " + ", ".join(names[:5]) + " (+2 more)"
    assert payload["finalize_errors"] == 7 and payload["healthy"] is False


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

    second = "2026-09-02/22966160_20260902-23-58-00.flv"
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
    open_relative = "2026-09-02/22966160_20260902-23-58-00.flv"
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
    slow = "2026-09-02/22966160_20260902-22-00-07.flv"
    whole = "2026-09-02/22966160_20260902-22-30-07.flv"
    status, state = _write_ledgers(tmp_path, webhook={
        slow: _closed_row(55.0, "2026-09-02T22:00:07.465+08:00", "2026-09-02T22:08:22.769+08:00"),
        whole: _closed_row(1804.2, "2026-09-02T22:30:07.000+08:00", "2026-09-02T23:00:11.000+08:00")},
        finalized={slow: {"source_size": 1}, whole: {"source_size": 1}})
    payload = json.loads(_run(status, state).stdout)
    assert payload["healthy"] is True
    assert payload["fragmented_recordings"] == [{"relative_path": slow, "ratio": 0.111, "duration_seconds": 55.0,
                                                 "wall_seconds": 495.304}]


def test_health_audit_output_is_unchanged_when_no_closed_file_is_fragmented(tmp_path: Path) -> None:
    status, state = _write_ledgers(tmp_path, webhook={
        RELATIVE: _closed_row(1804.2, "2026-09-02T23:30:00.000+08:00", "2026-09-03T00:00:04.000+08:00")},
        finalized={RELATIVE: {"source_size": 1}})
    payload = json.loads(_run(status, state).stdout)
    assert "fragmented_recordings" not in payload and payload["healthy"] is True
    status, state = _write_ledgers(tmp_path, webhook={RELATIVE: {"status": "CLOSED", "file_size": 1}},
                                   finalized={RELATIVE: {"source_size": 1}})
    assert "fragmented_recordings" not in json.loads(_run(status, state).stdout)       # no close evidence: unknown, not named


def test_health_audit_finds_the_file_being_written_from_the_recorders_own_ratio(tmp_path: Path) -> None:
    """A slow stream is found while its file is still open (the adapter writes the recorder's `durationRatio` into
    status.json): the same definition as for a closed file, asked with the media the ratio says it has by now."""
    opened = "2026-09-02T23:40:00+00:00"                                              # open for 1200 s at NOW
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
