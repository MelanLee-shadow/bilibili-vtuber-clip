"""A connection stub and the piece after it, as the adapter's tests, the stub-gap tests and the spool mover's tests build them.

In a file of its own because the public export leaves test_bililive_recorder_adapter out, and with it every test that imports from it."""
from __future__ import annotations

import json
from pathlib import Path

from ops.recording import bililive_recorder_adapter as adapter


def _connection_stub_xml(
    *,
    start_time: str = "2026-08-12T20:29:51.0000000+08:00",
    event_count: int = 1,
) -> str:
    from xml.sax.saxutils import quoteattr

    events = []
    for index in range(event_count):
        raw = [[0, 1, 25, 16777215, 1786537791 + index], "你好", [123, "观众", 0, 0]]
        events.append(
            '<d p="0.009,1,25,16777215,0,0,123,0" user="观众" '
            f"raw={quoteattr(json.dumps(raw, ensure_ascii=False))}>你好</d>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<i>"
        '<BililiveRecorder version="2.18.0"/>'
        '<BililiveRecorderRecordInfo roomid="123456" name="主播" title="测试" '
        f'start_time="{start_time}"/>' + "".join(events) + "</i>\n"
    )


def _connection_stub_fixture(tmp_path: Path, monkeypatch):
    date_dir = tmp_path / "2026-08-12"
    date_dir.mkdir(parents=True)
    stub = date_dir / "123456_20260812-20-29-51.flv"
    successor = date_dir / "123456_20260812-20-29-54.flv"
    successor_mp4 = successor.with_suffix(".mp4")
    stub.write_bytes(b"first-connection-stub")
    stub.with_suffix(".xml").write_text(_connection_stub_xml(), encoding="utf-8")
    successor.write_bytes(b"valid-successor-source")
    successor_mp4.write_bytes(b"valid-successor-mp4")
    session_id = "a9af9685-8991-4923-af3e-ef6067d1b9bb"
    stub_relative = f"{date_dir.name}/{stub.name}"
    successor_relative = f"{date_dir.name}/{successor.name}"
    webhook_files = {
        stub_relative: {
            "status": "CLOSED",
            "session_id": session_id,
            "opening_event_id": "stub-opening",
            "closing_event_id": "stub-closed",
            "file_open_time": "2026-08-12T20:29:52.70775+08:00",
            "file_close_time": "2026-08-12T20:29:53.1716935+08:00",
            "file_size": stub.stat().st_size,
            "duration": 3.03,
        },
        successor_relative: {
            "status": "CLOSED",
            "session_id": session_id,
            "opening_event_id": "successor-opening",
            "closing_event_id": "successor-closed",
            "file_open_time": "2026-08-12T20:29:54.3497935+08:00",
            "file_close_time": "2026-08-12T20:59:58.5961912+08:00",
            "file_size": successor.stat().st_size,
            "duration": 1804.164,
        },
    }
    finalized = {
        successor_relative: {
            "source_size": successor.stat().st_size,
            "source_mtime_ns": successor.stat().st_mtime_ns,
            "target": str(successor_mp4),
            "target_sha256": adapter.sha256_file(successor_mp4),
            "finalized_at": "2026-08-12T15:45:21+00:00",
        }
    }
    monkeypatch.setattr(
        adapter,
        "probe_connection_stub_video",
        lambda *_args, **_kwargs: {
            "duration_seconds": 3.03,
            "size_bytes": stub.stat().st_size,
            "video_codec": "h264",
            "width": 0,
            "height": 0,
            "decoded_video_frames": 0,
            "video_packets": 0,
        },
    )
    monkeypatch.setattr(
        adapter,
        "probe_media",
        lambda *_args, **_kwargs: {
            "duration_seconds": 1804.164,
            "size_bytes": successor_mp4.stat().st_size,
            "video_codec": "h264",
            "audio_codec": "aac",
            "width": 1920,
            "height": 1080,
        },
    )
    return stub, successor, webhook_files, finalized
