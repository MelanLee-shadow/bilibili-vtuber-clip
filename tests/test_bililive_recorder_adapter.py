from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time

import pytest

from ops.recording import bililive_recorder_adapter as adapter


def _xml(*, start_time: str = "2009-12-04T13:57:26.3170443+08:00") -> str:
    danmaku_info = [
        [0, 1, 25, 16777215, 1784786247],
        "普通弹幕",
        [123, "弹幕用户", 0, 0],
    ]
    superchat = {
        "id": 9,
        "message": "醒目留言",
        "uid": 456,
        "price": 30,
        "time": 60,
        "ts": 1784786248,
        "user_info": {"uname": "SC用户"},
    }
    gift = {
        "giftName": "辣条",
        "num": 2,
        "uid": 789,
        "uname": "礼物用户",
        "send_time": 1784786249,
    }
    guard = {
        "guard_level": 3,
        "num": 1,
        "uid": 101,
        "username": "舰长用户",
        "start_time": 1784786250,
    }
    from xml.sax.saxutils import quoteattr

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<i>"
        '<BililiveRecorder version="2.18.0"/>'
        f'<BililiveRecorderRecordInfo roomid="123456" name="主播" '
        f'title="测试" start_time="{start_time}"/>'
        f'<d p="1.000,1,25,16777215,0,0,123,0" user="弹幕用户" '
        f"raw={quoteattr(json.dumps(danmaku_info, ensure_ascii=False))}>普通弹幕</d>"
        f'<sc ts="2.000" user="SC用户" uid="456" price="30" time="60" '
        f"raw={quoteattr(json.dumps(superchat, ensure_ascii=False))}>醒目留言</sc>"
        f'<gift ts="3.000" user="礼物用户" uid="789" giftname="辣条" giftcount="2" '
        f"raw={quoteattr(json.dumps(gift, ensure_ascii=False))}/>"
        f'<guard ts="4.000" user="舰长用户" uid="101" level="3" count="1" '
        f"raw={quoteattr(json.dumps(guard, ensure_ascii=False))}/>"
        "</i>\n"
    )


def _connection_stub_xml(
    *,
    start_time: str = "2009-12-27T17:52:50.0000000+08:00",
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
    date_dir = tmp_path / "2009-12-27"
    date_dir.mkdir(parents=True)
    stub = date_dir / "123456_20091227-17-52-50.flv"
    successor = date_dir / "123456_20091227-20-29-54.flv"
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
            "file_open_time": "2009-12-27T20:29:52.70775+08:00",
            "file_close_time": "2009-12-27T20:29:53.1716935+08:00",
            "file_size": stub.stat().st_size,
            "duration": 3.03,
        },
        successor_relative: {
            "status": "CLOSED",
            "session_id": session_id,
            "opening_event_id": "successor-opening",
            "closing_event_id": "successor-closed",
            "file_open_time": "2009-12-27T20:29:54.3497935+08:00",
            "file_close_time": "2009-12-27T20:59:58.5961912+08:00",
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
            "finalized_at": "2009-12-27T15:45:21+00:00",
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


def _resign_disposition_after_simulated_remount(row: dict) -> None:
    """Make the persisted row look like it came from the prior FUSE epoch."""

    bindings = (
        row["source"],
        row["xml"],
        row["session"]["successor_source"],
        row["session"]["successor_mp4"],
    )
    for binding in bindings:
        binding["device"] += 1
        binding["inode"] += 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(unsigned)


def _resign_disposition_after_simulated_mixed_remount(row: dict) -> None:
    """Model CloudFS remount plus its successor metadata rewrite exactly."""

    for binding in (row["source"], row["xml"]):
        binding["device"] += 1
        binding["inode"] += 1
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 10
        binding["ctime_ns"] -= 20
        binding["device"] += 1
        binding["inode"] += 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(unsigned)


def _resign_disposition_after_first_combined_remount(row: dict) -> None:
    """Persist the exact zero-receipt CloudFS predecessor shape."""

    bindings = (
        row["source"],
        row["xml"],
        row["session"]["successor_source"],
        row["session"]["successor_mp4"],
    )
    for binding in bindings:
        binding["inode"] += 1
    for binding in bindings[2:]:
        binding["mtime_ns"] -= 1
        binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(unsigned)


def _fuse_mount_identity(_path: Path) -> dict[str, object]:
    return {
        "mount_id": 77,
        "major_minor": "0:67",
        "root": "/",
        "mount_point": "/adapter/Videos",
        "filesystem_type": "fuse.cloudfs",
        "mount_source": "CloudFS",
    }


def _fuse_mount_identity_with_id(mount_id: int) -> dict[str, object]:
    return {**_fuse_mount_identity(Path("/unused")), "mount_id": mount_id}


def _reindexed_fingerprint(real_fingerprint, path: Path) -> dict:
    fingerprint = real_fingerprint(path)
    fingerprint["inode"] += 10_000
    return fingerprint


def _reindexed_attestation(real_attestation, path: Path) -> dict:
    attestation = real_attestation(path)
    attestation["inode"] += 10_000
    return attestation


def _seed_prior_fuse_rebind(
    stub: Path,
    successor: Path,
    webhook_files: dict,
    finalized: dict,
    row: dict,
    monkeypatch,
) -> list[dict]:
    _resign_disposition_after_simulated_remount(row)
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(77),
    )
    receipts: list[dict] = []
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=stub.parent.parent,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )
    assert len(receipts) == 1
    return receipts


def _local_spool_mount_identity(_path: Path) -> dict[str, object]:
    """A deterministic non-FUSE local-disk identity for the rebind spool.

    Real production spool directories always resolve to a concrete mount
    (ext4, tmpfs, APFS, ...) distinct from the FUSE-mounted record root; the
    host's live mountinfo table is never consulted in tests. Returning a
    fixed identity here (instead of ``None``) keeps these tests independent
    of the actual filesystem mounted under the pytest tmp dir and exercises
    the same code path on every platform, including the Linux-only
    fail-closed branch in ``_ensure_identity_rebind_spool`` (see
    ``test_identity_rebind_linux_spool_refuses_unknown_mount`` for the
    dedicated negative canary covering the ``identity is None`` contract).
    """

    return {
        "mount_id": 21,
        "major_minor": "8:1",
        "root": "/",
        "mount_point": "/",
        "filesystem_type": "ext4",
        "mount_source": "/dev/sda1",
    }


def _identity_rebind_attestations(stub: Path, successor: Path) -> dict[str, dict]:
    paths = {
        "source": stub,
        "xml": stub.with_suffix(".xml"),
        "successor_mp4": successor.with_suffix(".mp4"),
    }
    return {role: adapter._attest_regular_file(path) for role, path in paths.items()}


def _args(tmp_path: Path) -> argparse.Namespace:
    return argparse.Namespace(
        room=123456,
        endpoint="http://127.0.0.1:1/graphql",
        record_root=tmp_path / "recordings",
        status_path=tmp_path / "runtime/status.json",
        state_path=tmp_path / "runtime/state.json",
        webhook_journal=tmp_path / "runtime/webhook-events.jsonl",
        env_file=tmp_path / "missing.env",
        recorder_config=tmp_path / "missing-config.json",
        cookie_health_refresh=6 * 60 * 60,
        cookie_health_timeout=1.0,
        managed_since_epoch=0.0,
        api_timeout=1.0,
        inactive_grace_seconds=0,
        status_continuity_max_gap_seconds=150,
        max_finalize=8,
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
    )


def _truncated_ignored_fixture(tmp_path: Path) -> tuple[argparse.Namespace, Path, dict, dict]:
    args = _args(tmp_path)
    date_dir = args.record_root / "2010-01-14"
    date_dir.mkdir(parents=True)
    source = date_dir / "123456_20100114-13-07-44.flv"
    source.write_bytes(b"short reconnect fragment")
    source.with_suffix(".xml").write_text(_connection_stub_xml(event_count=0), encoding="utf-8")
    relative = f"{date_dir.name}/{source.name}"
    webhook = {
        "status": "OPEN",
        "session_id": "truncated-session",
        "opening_event_id": "opening-fragment",
        "closing_event_id": None,
        "file_open_time": "2010-01-14T13:07:44+08:00",
        "file_close_time": None,
        "file_size": None,
        "duration": None,
    }
    recovery = {
        "source_media": {
            "duration_seconds": 5.0,
            "size_bytes": source.stat().st_size,
            "video_codec": "h264",
            "audio_codec": "aac",
            "width": 1920,
            "height": 1080,
        }
    }
    row = adapter.build_truncated_source_disposition(
        source,
        record_root=args.record_root,
        action=adapter.TRUNCATED_SOURCE_DISPOSITION_IGNORED,
        webhook=webhook,
        xml_recovery={
            "repaired_sha256": adapter.hashlib.sha256(b"repaired").hexdigest(),
            "tail_bytes_discarded": 1,
            "recovered_event_count": 0,
            "official_record_info": {"roomid": "123456"},
        },
        recovery=recovery,
    )
    state = {
        "schema_version": adapter.STATE_SCHEMA_VERSION,
        "managed_since_epoch": 0.0,
        "finalized": {},
        "webhook_files": {relative: webhook},
        "source_dispositions": {relative: row},
    }
    args.state_path.parent.mkdir(parents=True, exist_ok=True)
    args.state_path.write_text(json.dumps(state), encoding="utf-8")
    return args, source, state, row


def _truncated_manifest_fixture(
    tmp_path: Path,
    monkeypatch,
    *,
    stage_present: bool = False,
    target_present: bool = False,
) -> tuple[argparse.Namespace, Path, Path, dict, dict, dict, Path]:
    args = _args(tmp_path)
    args.status_path.parent.mkdir(parents=True, exist_ok=True)
    args.offline_confirmed = True
    args.offline_status_max_age = 300.0
    date_dir = args.record_root / "2010-01-14"
    date_dir.mkdir(parents=True)
    source = date_dir / "123456_20100114-13-07-44.flv"
    xml = source.with_suffix(".xml")
    source.write_bytes(b"truncated-source")
    xml.write_bytes(
        (
            '<?xml version="1.0"?><i><BililiveRecorder version="2.18.0"/>'
            '<BililiveRecorderRecordInfo roomid="123456" name="主播" title="测试" '
            'start_time="2010-01-14T13:07:44+08:00"/>X'
        ).encode("utf-8")
    )
    relative = f"{date_dir.name}/{source.name}"
    webhook = {
        "status": "CLOSED",
        "session_id": "manifest-session",
        "opening_event_id": "opening-manifest",
        "closing_event_id": "closing-manifest",
        "file_open_time": "2010-01-14T13:07:44+08:00",
        "file_close_time": "2010-01-14T13:27:44+08:00",
        "file_size": source.stat().st_size,
        "duration": 1200.0,
    }
    errors = adapter._truncated_ordinary_errors(source, webhook)
    source_media = {
        "duration_seconds": 1200.0,
        "size_bytes": source.stat().st_size,
        "video_codec": "h264",
        "audio_codec": "aac",
        "width": 1920,
        "height": 1080,
    }
    output_bytes = b"recovered-output"
    output_media = {
        "duration_seconds": 1200.0,
        "size_bytes": len(output_bytes),
        "video_codec": "h264",
        "audio_codec": "aac",
        "width": 1920,
        "height": 1080,
    }
    remux_stderr = "warning at pointer 0xABCD"
    normalized_sha256 = adapter._truncated_normalized_stderr_sha256(remux_stderr)
    calls = {"remux": 0}

    def fake_probe(path: Path, **_kwargs):
        return source_media if Path(path) == source else output_media

    def fake_packets(path: Path, **_kwargs):
        return {"video": 10, "audio": 5} if Path(path) == source else {"video": 8, "audio": 4}

    def fake_remux(_source: Path, stage: Path, **_kwargs):
        calls["remux"] += 1
        stage.parent.mkdir(mode=0o700, exist_ok=True)
        stage.write_bytes(output_bytes)
        return ["ffmpeg", "-fflags", "+genpts+discardcorrupt"], subprocess.CompletedProcess(
            [], 0, "", remux_stderr
        )

    def fake_decode(path: Path, **_kwargs):
        return [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-map",
            "0",
            "-f",
            "null",
            "-",
        ], subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(adapter, "probe_media", fake_probe)
    monkeypatch.setattr(adapter, "_truncated_media_packet_counts", fake_packets)
    monkeypatch.setattr(adapter, "_truncated_stream_copy", fake_remux)
    monkeypatch.setattr(adapter, "_truncated_full_decode", fake_decode)

    original_xml = xml.read_bytes()
    repaired_xml = original_xml[:-1] + b"</i>"
    repair = {
        "keep_bytes": len(original_xml) - 1,
        "tail_bytes_discarded": 1,
        "repaired_sha256": hashlib.sha256(repaired_xml).hexdigest(),
        "recovered_event_count": 0,
        "record_info": {
            "roomid": "123456",
            "name": "主播",
            "title": "测试",
            "start_time": "2010-01-14T13:07:44+08:00",
        },
    }
    expected = {
        "source_media": source_media,
        "source_packets": {"video": 10, "audio": 5},
        "output_media": output_media,
        "output_packets": {"video": 8, "audio": 4},
        "output_sha256": hashlib.sha256(output_bytes).hexdigest(),
        "stream_copy_stderr_normalized_sha256": normalized_sha256,
        "full_decode_stderr_sha256": hashlib.sha256(b"").hexdigest(),
    }
    row = {
        "source_relative_path": relative,
        "action": adapter.TRUNCATED_SOURCE_DISPOSITION_RECOVERED,
        "source": {"path": str(source), **adapter._attest_regular_file(source)},
        "xml": {"path": str(xml), **adapter._attest_regular_file(xml)},
        "webhook": webhook,
        "errors": errors,
        "xml_repair": repair,
        "packet_loss_maximum": {"video": 2, "audio": 1},
        "warning": {"normalized_sha256": normalized_sha256, "allowed": True},
        "expected": expected,
    }
    unsigned = {
        "schema_version": adapter.TRUNCATED_SOURCE_MANIFEST_SCHEMA_VERSION,
        "room_id": 123456,
        "rows": [row],
    }
    manifest = {
        **unsigned,
        "canonical_integrity": {
            "algorithm": "sha256",
            "canonical_json_sha256": adapter._canonical_json_sha256(unsigned),
        },
    }
    args.state_path.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "schema_version": adapter.STATE_SCHEMA_VERSION,
        "managed_since_epoch": 0.0,
        "webhook_files": {relative: webhook},
        "finalized": {},
        "source_dispositions": {},
    }
    args.state_path.write_text(json.dumps(state), encoding="utf-8")
    os.chmod(args.state_path, 0o600)
    args.status_path.write_text(
        json.dumps(
            {
                "room_id": "123456",
                "service_reachable": True,
                "streaming": False,
                "recording": False,
                "finalizing": False,
                "running_status": "idle",
                "generated_at_epoch": time.time(),
            }
        ),
        encoding="utf-8",
    )
    manifest_path = args.state_path.parent / "truncated-source-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    os.chmod(manifest_path, 0o600)
    args.apply_truncated_source_manifest = manifest_path
    args.expected_truncated_manifest_sha256 = manifest["canonical_integrity"][
        "canonical_json_sha256"
    ]
    stage = adapter._truncated_stage_path(
        source,
        record_root=args.record_root,
        manifest_sha256=args.expected_truncated_manifest_sha256,
    )
    if stage_present:
        stage.parent.mkdir(mode=0o700, exist_ok=True)
        stage.write_bytes(output_bytes)
    if target_present:
        source.with_suffix(".mp4").write_bytes(output_bytes)
    return args, source, xml, manifest, expected, calls, stage


def test_truncated_manifest_recovery_is_atomic_and_idempotent(tmp_path: Path, monkeypatch) -> None:
    args, source, xml, _manifest, _expected, calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    original_source, original_xml = source.read_bytes(), xml.read_bytes()
    before_state = args.state_path.read_bytes()

    result = adapter.apply_truncated_source_manifest(args)
    assert result["recovered"] == 1
    assert calls["remux"] == 1
    assert source.read_bytes() == original_source
    assert xml.read_bytes() == original_xml
    assert stat.S_IMODE(args.state_path.stat().st_mode) == 0o600
    state_after = args.state_path.read_bytes()
    assert state_after != before_state
    row = json.loads(state_after)["source_dispositions"][result["rows"][0]["source_relative_path"]]
    assert row["recovery"]["stream_copy"]["stderr_normalized_sha256"] == _manifest["rows"][0]["warning"]["normalized_sha256"]
    assert row["recovery"]["warning"]["sha256"] == hashlib.sha256(
        b"warning at pointer 0xABCD"
    ).hexdigest()

    assert adapter.apply_truncated_source_manifest(args)["recovered"] == 1
    assert calls["remux"] == 1
    assert args.state_path.read_bytes() == state_after


def test_truncated_manifest_stage_resume_does_not_remux(tmp_path: Path, monkeypatch) -> None:
    args, _source, _xml, _manifest, _expected, calls, stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch, stage_present=True
    )
    result = adapter.apply_truncated_source_manifest(args)
    assert result["recovered"] == 1
    assert calls["remux"] == 0
    assert not stage.exists()


def test_truncated_manifest_target_resume_validates_target(tmp_path: Path, monkeypatch) -> None:
    args, _source, _xml, _manifest, _expected, calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch, target_present=True
    )
    result = adapter.apply_truncated_source_manifest(args)
    assert result["recovered"] == 1
    assert calls["remux"] == 0


def _truncated_target_timestamp_drift(target: Path) -> tuple[os.stat_result, os.stat_result]:
    before = target.stat()
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
    after = target.stat()
    assert after.st_size == before.st_size
    assert after.st_mode == before.st_mode
    assert after.st_dev == before.st_dev
    assert after.st_ino == before.st_ino
    assert after.st_mtime_ns != before.st_mtime_ns
    assert after.st_ctime_ns != before.st_ctime_ns
    return before, after


def _truncated_applied_row(args: argparse.Namespace, source: Path) -> tuple[dict, dict]:
    state = json.loads(args.state_path.read_text(encoding="utf-8"))
    relative = str(source.relative_to(args.record_root))
    return state, state["source_dispositions"][relative]


def test_truncated_mp4_timestamp_drift_needs_operator_apply(tmp_path: Path, monkeypatch) -> None:
    args, source, _xml, _manifest, _expected, _calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    adapter.apply_truncated_source_manifest(args)
    state, row = _truncated_applied_row(args, source)
    _truncated_target_timestamp_drift(source.with_suffix(".mp4"))

    with pytest.raises(adapter.AdapterError, match="metadata rebind is required"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=args.record_root,
            room_id=args.room,
        )
    assert row["metadata_rebinds"] == []


def test_truncated_mp4_timestamp_rebind_is_manifest_bound_and_idempotent(
    tmp_path: Path, monkeypatch
) -> None:
    args, source, _xml, manifest, _expected, calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    adapter.apply_truncated_source_manifest(args)
    state_before, row_before = _truncated_applied_row(args, source)
    old_fingerprint = {
        key: row_before["outputs"]["mp4"][key] for key in adapter._FILE_FINGERPRINT_KEYS
    }
    old_state_bytes = args.state_path.read_bytes()
    _truncated_target_timestamp_drift(source.with_suffix(".mp4"))

    result = adapter.apply_truncated_source_manifest(args)
    assert result["recovered"] == 1
    assert calls["remux"] == 1
    state_after, row_after = _truncated_applied_row(args, source)
    receipts = row_after["metadata_rebinds"]
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["manifest_sha256"] == manifest["canonical_integrity"]["canonical_json_sha256"]
    assert receipt["previous_receipt_canonical_sha256"] is None
    assert receipt["previous_fingerprint"] == {
        "path": row_before["outputs"]["mp4"]["path"],
        **old_fingerprint,
    }
    assert receipt["changed_fields"] == ["mtime_ns", "ctime_ns"]
    assert receipt["output_sha256"] == row_before["outputs"]["mp4"]["sha256"]
    assert receipt["canonical_integrity"] == {
        "algorithm": "sha256",
        "canonical_json_sha256": adapter._canonical_json_sha256(
            {key: value for key, value in receipt.items() if key != "canonical_integrity"}
        ),
    }
    assert row_after["canonical_integrity"] == {
        "algorithm": "sha256",
        "canonical_json_sha256": adapter._canonical_json_sha256(
            {key: value for key, value in row_after.items() if key != "canonical_integrity"}
        ),
    }
    state_after_bytes = args.state_path.read_bytes()
    assert state_after_bytes != old_state_bytes

    assert adapter.apply_truncated_source_manifest(args)["recovered"] == 1
    assert calls["remux"] == 1
    assert args.state_path.read_bytes() == state_after_bytes
    assert state_after["source_dispositions"] != state_before["source_dispositions"]

    first_receipt_sha256 = receipt["canonical_integrity"]["canonical_json_sha256"]
    _truncated_target_timestamp_drift(source.with_suffix(".mp4"))
    adapter.apply_truncated_source_manifest(args)
    _state_chained, row_chained = _truncated_applied_row(args, source)
    assert len(row_chained["metadata_rebinds"]) == 2
    assert (
        row_chained["metadata_rebinds"][1]["previous_receipt_canonical_sha256"]
        == first_receipt_sha256
    )


def test_truncated_mp4_timestamp_rebind_rejects_wrong_manifest_sha(
    tmp_path: Path, monkeypatch
) -> None:
    args, source, _xml, _manifest, _expected, _calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    adapter.apply_truncated_source_manifest(args)
    _truncated_target_timestamp_drift(source.with_suffix(".mp4"))
    before = args.state_path.read_bytes()
    args.expected_truncated_manifest_sha256 = "0" * 64

    with pytest.raises(adapter.AdapterError, match="manifest SHA-256"):
        adapter.apply_truncated_source_manifest(args)
    assert args.state_path.read_bytes() == before
    state, row = _truncated_applied_row(args, source)
    assert row["metadata_rebinds"] == []
    assert state["source_dispositions"]


def test_truncated_mp4_non_timestamp_fingerprint_drift_is_rejected(
    tmp_path: Path, monkeypatch
) -> None:
    args, source, _xml, _manifest, _expected, _calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    adapter.apply_truncated_source_manifest(args)
    state, row = _truncated_applied_row(args, source)
    target = source.with_suffix(".mp4")
    target.chmod(stat.S_IMODE(target.stat().st_mode) ^ stat.S_IXUSR)

    with pytest.raises(adapter.AdapterError, match="fingerprint drifted"):
        adapter.validate_truncated_source_disposition(
            source,
            row,
            record_root=args.record_root,
            webhook_files=state["webhook_files"],
            finalized=state["finalized"],
        )
    assert row["metadata_rebinds"] == []


def test_truncated_mp4_content_hash_drift_is_rejected(tmp_path: Path, monkeypatch) -> None:
    args, source, _xml, _manifest, _expected, _calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    adapter.apply_truncated_source_manifest(args)
    state, row = _truncated_applied_row(args, source)
    target = source.with_suffix(".mp4")
    target.write_bytes(b"x" * target.stat().st_size)

    with pytest.raises(adapter.AdapterError, match="SHA-256 drifted"):
        adapter.validate_truncated_source_disposition(
            source,
            row,
            record_root=args.record_root,
            webhook_files=state["webhook_files"],
            finalized=state["finalized"],
        )
    assert row["metadata_rebinds"] == []


def test_truncated_mp4_metadata_rebind_chain_tamper_is_rejected(
    tmp_path: Path, monkeypatch
) -> None:
    args, source, _xml, _manifest, _expected, _calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    adapter.apply_truncated_source_manifest(args)
    _state, _row = _truncated_applied_row(args, source)
    _truncated_target_timestamp_drift(source.with_suffix(".mp4"))
    adapter.apply_truncated_source_manifest(args)
    state, row = _truncated_applied_row(args, source)
    row["metadata_rebinds"][0]["changed_fields"] = ["mtime_ns"]
    row["canonical_integrity"] = {
        "algorithm": "sha256",
        "canonical_json_sha256": adapter._canonical_json_sha256(
            {key: value for key, value in row.items() if key != "canonical_integrity"}
        ),
    }

    with pytest.raises(adapter.AdapterError, match="receipt integrity mismatch"):
        adapter.validate_truncated_source_disposition(
            source,
            row,
            record_root=args.record_root,
            webhook_files=state["webhook_files"],
            finalized=state["finalized"],
        )


def test_truncated_manifest_ignored_fragment_writes_no_outputs(tmp_path: Path, monkeypatch) -> None:
    args, source, _xml, manifest, expected, calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    expected["source_media"]["duration_seconds"] = 5.0
    row = manifest["rows"][0]
    row["action"] = adapter.TRUNCATED_SOURCE_DISPOSITION_IGNORED
    row.pop("packet_loss_maximum")
    row.pop("warning")
    row.pop("expected")
    unsigned = {key: value for key, value in manifest.items() if key != "canonical_integrity"}
    manifest["canonical_integrity"] = {
        "algorithm": "sha256",
        "canonical_json_sha256": adapter._canonical_json_sha256(unsigned),
    }
    args.apply_truncated_source_manifest.write_text(json.dumps(manifest), encoding="utf-8")
    os.chmod(args.apply_truncated_source_manifest, 0o600)
    args.expected_truncated_manifest_sha256 = manifest["canonical_integrity"][
        "canonical_json_sha256"
    ]

    result = adapter.apply_truncated_source_manifest(args)
    assert result["ignored"] == 1
    assert calls["remux"] == 0
    assert not source.with_suffix(".mp4").exists()
    assert not source.with_suffix(".jsonl").exists()
    assert not source.with_suffix(".meta.json").exists()
    assert json.loads(args.state_path.read_text())["finalized"] == {}


def test_truncated_manifest_rejects_drift_and_lock_contention(tmp_path: Path, monkeypatch) -> None:
    args, source, _xml, manifest, _expected, _calls, _stage = _truncated_manifest_fixture(
        tmp_path, monkeypatch
    )
    source.write_bytes(b"tampered-source")
    with pytest.raises(adapter.AdapterError, match="manifest source/XML evidence drifted"):
        adapter.apply_truncated_source_manifest(args)

    lock_fd = adapter._truncated_acquire_state_lock(args.state_path)
    try:
        with pytest.raises(adapter.AdapterError, match="owner lock is unavailable"):
            adapter.apply_truncated_source_manifest(args)
    finally:
        adapter._truncated_release_state_lock(lock_fd)

    args.expected_truncated_manifest_sha256 = "0" * 64
    with pytest.raises(adapter.AdapterError, match="manifest SHA-256"):
        adapter.apply_truncated_source_manifest(args)


def test_truncated_ignored_fragment_is_explicit_and_suppresses_only_exact_open_errors(
    tmp_path: Path, monkeypatch
) -> None:
    args, source, state, row = _truncated_ignored_fixture(tmp_path)
    original_source = source.read_bytes()
    original_xml = source.with_suffix(".xml").read_bytes()
    lookalike = source.with_name("123456_20100114-13-07-45.flv")
    lookalike.write_bytes(b"another fragment")
    lookalike_relative = f"2010-01-14/{lookalike.name}"
    state["webhook_files"][lookalike_relative] = {
        **state["webhook_files"][f"2010-01-14/{source.name}"],
        "opening_event_id": "opening-lookalike",
    }
    args.state_path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )

    assert adapter.run_once(args) == 1
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    lookalike_errors = [
        entry["error"] for entry in status["finalize_errors"] if entry["source"] == str(lookalike)
    ]
    assert lookalike_errors == [
        "source lacks BililiveRecorder FileClosed evidence",
        "FileOpening has no matching FileClosed event",
    ]
    assert all(entry["source"] != str(source) for entry in status["finalize_errors"])
    assert source.read_bytes() == original_source
    assert source.with_suffix(".xml").read_bytes() == original_xml
    assert row["errors"] == [
        {
            "category": "FILE_CLOSED_MISSING",
            "message": "source lacks BililiveRecorder FileClosed evidence",
        },
        {
            "category": "OPEN_WITHOUT_CLOSE",
            "message": "FileOpening has no matching FileClosed event",
        },
    ]


def test_truncated_errors_recompute_and_source_drift_fail_closed(tmp_path: Path) -> None:
    _args_value, source, state, row = _truncated_ignored_fixture(tmp_path)
    relative = f"2010-01-14/{source.name}"
    assert adapter.revalidate_source_dispositions(
        state,
        record_root=source.parent.parent,
        room_id=123456,
    ) == {relative}

    row["errors"][0]["message"] = "source size does not match BililiveRecorder FileClosed (1 != 2)"
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(unsigned)
    with pytest.raises(adapter.AdapterError, match="ordinary finalization error projection"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=source.parent.parent,
            room_id=123456,
        )


def test_truncated_error_projection_binds_size_numbers_and_xml_parse_message(
    tmp_path: Path,
) -> None:
    args, source, _state, _row = _truncated_ignored_fixture(tmp_path)
    closed = {
        "status": "CLOSED",
        "session_id": "closed-session",
        "opening_event_id": "opening-closed",
        "closing_event_id": "closing-closed",
        "file_open_time": "2010-01-14T13:07:44+08:00",
        "file_close_time": "2010-01-14T13:27:44+08:00",
        "file_size": source.stat().st_size + 17,
        "duration": 1200.0,
    }
    assert adapter._truncated_ordinary_errors(source, closed) == [
        {
            "category": "FILE_CLOSED_SIZE_MISMATCH",
            "message": (
                "source size does not match BililiveRecorder FileClosed "
                f"({source.stat().st_size} != {source.stat().st_size + 17})"
            ),
        }
    ]

    source.with_suffix(".xml").write_bytes(b"<i")
    closed["file_size"] = source.stat().st_size
    parse_errors = adapter._truncated_ordinary_errors(source, closed)
    assert parse_errors == [
        {
            "category": "XML_TAIL_FINALIZATION",
            "message": "invalid BililiveRecorder XML 123456_20100114-13-07-44.xml: unclosed token: line 1, column 0",
        }
    ]
    assert args.record_root == source.parent.parent


def test_truncated_disposition_source_webhook_and_integrity_tamper_fail_closed(
    tmp_path: Path,
) -> None:
    for restore_mtime in (False, True):
        args, source, _state, _row = _truncated_ignored_fixture(
            tmp_path / f"source-{restore_mtime}"
        )
        before = source.stat()
        # This gate compares stat fingerprints, without rereading the large FLV.
        # Cross OCI3's write-clock tick so the fixture actually changes a fingerprint.
        time.sleep(0.025)
        source.write_bytes(b"X" * before.st_size)
        if restore_mtime:
            os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = source.stat()
        assert (after.st_dev, after.st_ino, after.st_size) == (
            before.st_dev, before.st_ino, before.st_size
        )
        assert after.st_ctime_ns != before.st_ctime_ns
        if restore_mtime:
            assert after.st_mtime_ns == before.st_mtime_ns
        state = json.loads(args.state_path.read_text(encoding="utf-8"))
        with pytest.raises(adapter.AdapterError, match="source fingerprint drifted"):
            adapter.revalidate_source_dispositions(
                state,
                record_root=args.record_root,
                room_id=123456,
            )

    args, _source, _state, _row = _truncated_ignored_fixture(tmp_path / "webhook")
    state = json.loads(args.state_path.read_text(encoding="utf-8"))
    relative = next(iter(state["source_dispositions"]))
    state["webhook_files"][relative]["opening_event_id"] = "tampered-opening"
    with pytest.raises(adapter.AdapterError, match="canonical integrity mismatch|webhook projection drifted"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=args.record_root,
            room_id=123456,
        )

    args, _source, _state, _row = _truncated_ignored_fixture(tmp_path / "integrity")
    state = json.loads(args.state_path.read_text(encoding="utf-8"))
    relative = next(iter(state["source_dispositions"]))
    state["source_dispositions"][relative]["canonical_integrity"]["canonical_json_sha256"] = "0" * 64
    with pytest.raises(adapter.AdapterError, match="canonical integrity mismatch"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=args.record_root,
            room_id=123456,
        )


def test_committed_config_prioritizes_1080p_avc_and_forces_ipv4() -> None:
    path = Path(__file__).resolve().parents[1] / "ops/recording/bililive_recorder.config.v3.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    global_config = payload["global"]

    assert global_config["RecordingQuality"]["Value"].split(",")[0] == "avc10000"
    assert global_config["RecordingQuality"]["Value"].split(",") == [
        "avc10000",
        "avc400",
        "avc250",
    ]
    assert global_config["NetworkTransportAllowedAddressFamily"] == {
        "HasValue": True,
        "Value": 1,
    }
    assert payload["rooms"] == [
        {
            "RoomId": {"HasValue": True, "Value": 22966160},
            "AutoRecord": {"HasValue": True, "Value": True},
        }
    ]


def test_xml_to_jsonl_restores_bilibili_command_envelopes(tmp_path: Path) -> None:
    xml_path = tmp_path / "123456_20091204-13-57-26.xml"
    xml_path.write_text(_xml(), encoding="utf-8")

    payload, info, event_count = adapter.xml_to_jsonl(xml_path)
    rows = [json.loads(line) for line in payload.decode().splitlines()]

    assert event_count == 4
    assert info["start_time"].startswith("2009-12-04T13:57:26")
    assert [row["cmd"] for row in rows] == [
        "DANMU_MSG",
        "SUPER_CHAT_MESSAGE",
        "SEND_GIFT",
        "GUARD_BUY",
    ]
    assert rows[0]["info"][1] == "普通弹幕"
    assert rows[1]["data"]["message"] == "醒目留言"
    assert rows[2]["data"]["giftName"] == "辣条"


def test_xml_without_raw_evidence_is_rejected(tmp_path: Path) -> None:
    xml_path = tmp_path / "123456_20091204-13-57-26.xml"
    xml_path.write_text(
        '<?xml version="1.0"?><i><BililiveRecorder version="2.18.0"/>'
        '<BililiveRecorderRecordInfo roomid="123456" name="主播" '
        'title="测试" start_time="2009-12-04T13:57:26+08:00"/>'
        '<d p="1,1,25,1,0,0,1,0">没有 raw</d></i>',
        encoding="utf-8",
    )

    with pytest.raises(adapter.AdapterError, match="lacks required raw evidence"):
        adapter.xml_to_jsonl(xml_path)


def test_webhook_journal_dedupes_and_preserves_closed_state_when_out_of_order(
    tmp_path: Path,
) -> None:
    journal = tmp_path / "webhook-events.jsonl"
    relative = "Videos/123456/2009-12-04/123456_20091204-13-57-26.flv"
    closed = {
        "EventType": "FileClosed",
        "EventTimestamp": "2009-12-04T14:27:26.1234567+08:00",
        "EventId": "11111111-1111-4111-8111-111111111111",
        "EventData": {
            "RoomId": 123456,
            "SessionId": "session-a",
            "RelativePath": relative,
            "FileSize": 123456,
            "Duration": 1800.0,
            "FileOpenTime": "2009-12-04T13:57:26.1234567+08:00",
            "FileCloseTime": "2009-12-04T14:27:26.1234567+08:00",
        },
    }
    opening = {
        "EventType": "FileOpening",
        "EventTimestamp": "2009-12-04T13:57:26+08:00",
        "EventId": "22222222-2222-4222-8222-222222222222",
        "EventData": {
            "RoomId": 123456,
            "SessionId": "session-a",
            "RelativePath": relative,
            "FileOpenTime": "2009-12-04T13:57:26+08:00",
        },
    }
    adapter.append_webhook_event(journal, closed, room_id=123456)
    adapter.append_webhook_event(journal, closed, room_id=123456)
    adapter.append_webhook_event(journal, opening, room_id=123456)
    state = {}

    assert adapter.reconcile_webhook_journal(journal, state, room_id=123456)
    assert not adapter.reconcile_webhook_journal(journal, state, room_id=123456)
    row = state["webhook_files"]["2009-12-04/123456_20091204-13-57-26.flv"]
    assert row["status"] == "CLOSED"
    assert row["file_size"] == 123456
    assert len(state["webhook_event_ids"]) == 2


@pytest.mark.parametrize("event_count", [0, 1])
def test_connection_stub_disposition_binds_first_opening_and_finalized_successor(
    tmp_path: Path,
    monkeypatch,
    event_count: int,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    stub.with_suffix(".xml").write_text(
        _connection_stub_xml(event_count=event_count), encoding="utf-8"
    )

    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )

    assert row is not None
    assert row["schema_version"] == "recording-connection-stub.v1"
    assert row["status"] == "IGNORED_CONNECTION_STUB"
    assert row["reason_code"] == "RECORDER_CONNECTION_STUB_NO_DECODABLE_VIDEO"
    assert row["source"]["sha256"] == adapter.sha256_file(stub)
    assert row["xml"]["event_count"] == event_count
    assert row["decode"]["decoded_video_frames"] == 0
    assert row["decode"]["video_packets"] == 0
    assert row["session"]["prior_same_session_openings"] == 0
    assert row["session"]["successor_relative_path"].endswith(successor.name)
    assert row["source_action"] == {
        "finalized": False,
        "delete_source": "never",
        "move_source": "never",
    }
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )


def test_connection_stub_bootstrap_receipt_is_create_only_and_leaves_state_untouched(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    relative = f"{stub.parent.name}/{stub.name}"
    state_path = tmp_path / "adapter-state.json"
    state = {
        "schema_version": adapter.STATE_SCHEMA_VERSION,
        "managed_since_epoch": 1.0,
        "cookie_health": {"checked_at": "2010-01-07T19:08:54+00:00", "checked_at_epoch": 1.0},
        "finalized": finalized,
        "source_dispositions": {},
        "webhook_files": webhook_files,
    }
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    status_path = tmp_path / "status.json"
    status = {
        "generated_at": "2010-01-07T19:08:54+00:00",
        "generated_at_epoch": 1.0,
        "bilibili_cookie": {
            "checked_at": "2010-01-07T19:08:54+00:00",
            "checked_at_epoch": 1.0,
        },
        "service_reachable": True,
        "streaming": False,
        "recording": False,
        "finalizing": False,
        "error": "1 closed recording(s) failed finalization",
        "finalize_errors": [{"source": str(stub)}],
    }
    status_path.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    before = state_path.read_bytes()
    status_before = status_path.read_bytes()
    candidate = adapter.sha256_file(Path(adapter.__file__))

    receipt = adapter.prepare_connection_stub_bootstrap(
        record_root=tmp_path,
        state_path=state_path,
        receipt_root=tmp_path / "receipts",
        receipt_id="a" * 40,
        source_relatives=[relative],
        candidate_adapter_sha256=candidate,
        installed_adapter_path=Path(adapter.__file__),
        status_path=status_path,
    )

    assert state_path.read_bytes() == before
    assert status_path.read_bytes() == status_before
    assert receipt["source_relative_paths"] == [relative]
    assert receipt["rows"][relative]["status"] == "IGNORED_CONNECTION_STUB"
    assert receipt["adapter_state_material_sha256"] == adapter._canonical_json_sha256(
        {
            **{key: value for key, value in state.items() if key != "last_room_status_epoch"},
            "cookie_health": {},
        }
    )
    assert (tmp_path / "receipts" / ("a" * 40 + ".json")).stat().st_mode & 0o777 == 0o600
    assert adapter.prepare_connection_stub_bootstrap(
        record_root=tmp_path,
        state_path=state_path,
        receipt_root=tmp_path / "receipts",
        receipt_id="a" * 40,
        source_relatives=[relative],
        candidate_adapter_sha256=candidate,
        installed_adapter_path=Path(adapter.__file__),
        status_path=status_path,
    ) == receipt
    state["webhook_files"][relative]["duration"] = 4.0
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(adapter.AdapterError, match="source is not eligible"):
        adapter.prepare_connection_stub_bootstrap(
            record_root=tmp_path,
            state_path=state_path,
            receipt_root=tmp_path / "receipts",
            receipt_id="a" * 40,
            source_relatives=[relative],
            candidate_adapter_sha256=candidate,
            installed_adapter_path=Path(adapter.__file__),
            status_path=status_path,
        )


def test_connection_stub_rejects_more_than_one_orphan_xml_event(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    stub.with_suffix(".xml").write_text(_connection_stub_xml(event_count=2), encoding="utf-8")
    original_attest = adapter._attest_regular_file

    def refuse_expensive_successor_attestation(path: Path):
        if path == successor.with_suffix(".mp4"):
            pytest.fail("ineligible stub must reject before hashing successor MP4")
        return original_attest(path)

    monkeypatch.setattr(adapter, "_attest_regular_file", refuse_expensive_successor_attestation)

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_requires_no_prior_same_session_opening(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    webhook_files["2009-12-27/123456_20091227-20-29-50.flv"] = {
        **webhook_files[next(iter(webhook_files))],
        "opening_event_id": "earlier-opening",
        "closing_event_id": "earlier-closed",
        "file_open_time": "2009-12-27T20:29:50+08:00",
        "file_close_time": "2009-12-27T17:52:50+08:00",
    }

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_accepts_recorder_handoff_within_three_seconds(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    webhook_files[f"2009-12-27/{successor.name}"]["file_open_time"] = (
        "2009-12-27T20:29:55.5000000+08:00"
    )

    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )

    assert row is not None
    assert row["session"]["successor_gap_seconds"] == pytest.approx(2.3283065)
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )


def test_connection_stub_requires_successor_within_three_seconds(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    webhook_files[f"2009-12-27/{successor.name}"]["file_open_time"] = (
        "2009-12-27T20:29:56.5000000+08:00"
    )

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_requires_immediate_next_opening_to_share_session(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    webhook_files["2009-12-27/123456_20091227-20-29-53.flv"] = {
        "status": "CLOSED",
        "session_id": "different-session",
        "opening_event_id": "other-opening",
        "closing_event_id": "other-closed",
        "file_open_time": "2009-12-27T20:29:54+08:00",
        "file_close_time": "2009-12-27T20:29:54.1000000+08:00",
        "file_size": 1,
        "duration": 0.1,
    }

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_requires_zero_event_official_xml(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    stub.with_suffix(".xml").write_text(_xml(), encoding="utf-8")

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_decodable_short_video_stays_in_normal_finalization_lane(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(
        adapter,
        "probe_connection_stub_video",
        lambda *_args, **_kwargs: {
            "duration_seconds": 3.03,
            "size_bytes": stub.stat().st_size,
            "video_codec": "h264",
            "width": 1920,
            "height": 1080,
            "decoded_video_frames": 75,
            "video_packets": 75,
        },
    )

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_requires_real_successor_mp4_to_match_ledger(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    finalized[f"2009-12-27/{successor.name}"]["target_sha256"] = "0" * 64

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_successor_hash_read_error_stays_in_normal_fail_closed_lane(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    real_attest = adapter._attest_regular_file

    def unreadable_successor(path: Path):
        if path.suffix == ".mp4":
            raise adapter.AdapterError("simulated read failure")
        return real_attest(path)

    monkeypatch.setattr(adapter, "_attest_regular_file", unreadable_successor)

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_first_fuse_remount_reattests_successor_timestamps(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A row with no rebind receipt may earn the combined policy exactly once."""

    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_first_combined_remount(row)
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(88),
    )
    bindings = {
        "source": row["source"],
        "xml": row["xml"],
        "successor_source": row["session"]["successor_source"],
        "successor_mp4": row["session"]["successor_mp4"],
    }
    paths = {
        "source": stub,
        "xml": stub.with_suffix(".xml"),
        "successor_source": successor,
        "successor_mp4": successor.with_suffix(".mp4"),
    }
    validation = adapter._prepare_disposition_identity_validation(
        row=row,
        bindings=bindings,
        paths=paths,
        identity_rebinds=[],
    )
    assert (
        validation["rebind_schema_version"]
        == adapter.SOURCE_DISPOSITION_FIRST_TIMESTAMP_REBIND_SCHEMA_VERSION
    )
    assert validation["rebind_policy"] == adapter.SOURCE_DISPOSITION_FIRST_TIMESTAMP_REBIND_POLICY
    assert validation["previous_receipt_sha256"] is None
    assert validation["previous_mount"] is None

    receipts: list[dict] = []
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )
    assert len(receipts) == 1
    assert receipts[0]["policy"] == adapter.SOURCE_DISPOSITION_FIRST_TIMESTAMP_REBIND_POLICY
    assert receipts[0]["previous_receipt_canonical_sha256"] is None

    misordered = dict(receipts[0])
    misordered["previous_receipt_canonical_sha256"] = receipts[0]["canonical_integrity"][
        "canonical_json_sha256"
    ]
    misordered["previous_bindings"] = receipts[0]["current_bindings"]
    misordered["current_bindings"] = receipts[0]["current_bindings"]
    misordered["changed_fields"] = {}
    misordered["canonical_integrity"] = {
        "algorithm": "sha256",
        "canonical_json_sha256": adapter._canonical_json_sha256(
            {key: value for key, value in misordered.items() if key != "canonical_integrity"}
        ),
    }
    with pytest.raises(adapter.AdapterError, match="first timestamp rebind binding drifted"):
        adapter._validate_disposition_rebind_chain(
            row=row,
            bindings=bindings,
            identity_rebinds=[receipts[0], misordered],
        )


@pytest.mark.parametrize("canary", ["source_timestamp", "single_successor", "partial_reindex"])
def test_connection_stub_first_combined_remount_fails_closed(
    tmp_path: Path,
    monkeypatch,
    canary: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_first_combined_remount(row)
    if canary == "source_timestamp":
        row["source"]["mtime_ns"] -= 1
    elif canary == "single_successor":
        row["session"]["successor_mp4"]["mtime_ns"] += 1
        row["session"]["successor_mp4"]["ctime_ns"] += 1
    else:
        row["xml"]["inode"] -= 1
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        {key: value for key, value in row.items() if key != "canonical_integrity"}
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="non-identity fingerprint drift"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )


@pytest.mark.parametrize(
    "broken_gate",
    [
        "source_not_closed",
        "source_opening_id_missing",
        "source_closing_id_missing",
        "source_size_mismatch",
        "source_duration_ten_seconds",
        "source_wall_ten_seconds",
        "successor_not_closed",
        "successor_session_mismatch",
        "successor_closing_id_missing",
        "successor_ledger_size_mismatch",
    ],
)
def test_connection_stub_requires_every_event_session_time_and_stat_gate(
    tmp_path: Path,
    monkeypatch,
    broken_gate: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    stub_relative = f"2009-12-27/{stub.name}"
    successor_relative = f"2009-12-27/{successor.name}"
    source_event = webhook_files[stub_relative]
    successor_event = webhook_files[successor_relative]
    if broken_gate == "source_not_closed":
        source_event["status"] = "OPEN"
    elif broken_gate == "source_opening_id_missing":
        source_event["opening_event_id"] = None
    elif broken_gate == "source_closing_id_missing":
        source_event["closing_event_id"] = None
    elif broken_gate == "source_size_mismatch":
        source_event["file_size"] += 1
    elif broken_gate == "source_duration_ten_seconds":
        source_event["duration"] = 10.0
    elif broken_gate == "source_wall_ten_seconds":
        source_event["file_close_time"] = "2009-12-27T20:30:02.70775+08:00"
    elif broken_gate == "successor_not_closed":
        successor_event["status"] = "OPEN"
    elif broken_gate == "successor_session_mismatch":
        successor_event["session_id"] = "different-session"
    elif broken_gate == "successor_closing_id_missing":
        successor_event["closing_event_id"] = None
    elif broken_gate == "successor_ledger_size_mismatch":
        finalized[successor_relative]["source_size"] += 1

    assert (
        adapter.build_connection_stub_disposition(
            stub,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )
        is None
    )


def test_connection_stub_preserves_historical_ledger_mtime_after_cloudfs_settles(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    successor_relative = f"2009-12-27/{successor.name}"
    finalized[successor_relative]["source_mtime_ns"] -= 1

    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )

    assert row is not None
    assert (
        row["session"]["successor_finalized_ledger"]["source_mtime_ns"]
        != row["session"]["successor_source"]["mtime_ns"]
    )
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )


@pytest.mark.parametrize("unexpected_final_lane", ["mp4", "ledger"])
def test_connection_stub_disposition_drift_if_stub_enters_final_lane(
    tmp_path: Path,
    monkeypatch,
    unexpected_final_lane: str,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    relative = f"2009-12-27/{stub.name}"
    if unexpected_final_lane == "mp4":
        stub.with_suffix(".mp4").write_bytes(b"unexpected-finalization")
    else:
        finalized[relative] = {"unexpected": "finalization"}

    with pytest.raises(adapter.AdapterError, match="evidence drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )


def test_connection_stub_disposition_drift_fails_closed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    stub.write_bytes(b"drifted-stub")

    with pytest.raises(adapter.AdapterError, match="fingerprint drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
        )


def test_connection_stub_fuse_remount_rebinds_once_then_stays_metadata_only(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    rebinds: list[dict] = []

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=rebinds,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )

    assert len(rebinds) == 1
    assert rebinds[0]["schema_version"] == "recording-source-fuse-identity-rebind.v1"
    assert rebinds[0]["policy"] == "FUSE_REMOUNT_DEVICE_INODE_REBIND"
    assert rebinds[0]["current_mount"]["filesystem_type"] == "fuse.cloudfs"
    assert (
        rebinds[0]["previous_bindings"]["source"]["device"]
        != (rebinds[0]["current_bindings"]["source"]["device"])
    )

    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda _path: pytest.fail("a settled rebind must remain metadata-only"),
    )
    container_restart_mount = {
        **_fuse_mount_identity(stub),
        "mount_id": 991,
        "mount_point": "/new-container/Videos",
        "root": "/live-streaming/22966160",
    }
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: container_restart_mount,
    )
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=rebinds,
    )
    assert len(rebinds) == 1

    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: {**container_restart_mount, "major_minor": "0:68"},
    )
    with pytest.raises(adapter.AdapterError, match="mount changed without file identity drift"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=rebinds,
        )


def test_connection_stub_reused_portable_mount_rebind_is_hash_bound(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """CloudFS can reindex a whole FUSE view while reusing major:minor."""

    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file
    monkeypatch.setattr(
        adapter,
        "_regular_file_fingerprint",
        lambda path: _reindexed_fingerprint(real_fingerprint, path),
    )
    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda path: _reindexed_attestation(real_attestation, path),
    )
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(88),
    )

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )

    assert len(receipts) == 2
    receipt = receipts[-1]
    assert receipt["policy"] == adapter.SOURCE_DISPOSITION_REUSED_PORTABLE_REBIND_POLICY
    assert receipt["previous_receipt_canonical_sha256"] == receipts[0]["canonical_integrity"][
        "canonical_json_sha256"
    ]
    assert receipt["current_mount"]["mount_id"] == 88
    assert set(receipt["current_bindings"]) == set(adapter._DISPOSITION_FILE_ROLES)
    assert all(
        receipt["current_bindings"][role]["inode"]
        != receipt["previous_bindings"][role]["inode"]
        for role in adapter._DISPOSITION_FILE_ROLES
    )

    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda _path: pytest.fail("settled reused-portable rebind must remain metadata-only"),
    )
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
    )


def test_connection_stub_reused_portable_remount_reattests_successor_timestamps(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """CloudFS may reindex all roles and refresh only successor timestamps."""

    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file

    def current_fingerprint(path: Path) -> dict:
        fingerprint = _reindexed_fingerprint(real_fingerprint, path)
        if path in {successor, successor.with_suffix(".mp4")}:
            fingerprint["mtime_ns"] += 1
            fingerprint["ctime_ns"] += 1
        return fingerprint

    def current_attestation(path: Path) -> dict:
        attestation = _reindexed_attestation(real_attestation, path)
        if path in {successor, successor.with_suffix(".mp4")}:
            attestation["mtime_ns"] += 1
            attestation["ctime_ns"] += 1
        return attestation

    monkeypatch.setattr(adapter, "_regular_file_fingerprint", current_fingerprint)
    monkeypatch.setattr(adapter, "_attest_regular_file", current_attestation)
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(88),
    )

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )

    receipt = receipts[-1]
    assert len(receipts) == 2
    assert (
        receipt["schema_version"]
        == adapter.SOURCE_DISPOSITION_REUSED_PORTABLE_TIMESTAMP_REBIND_SCHEMA_VERSION
    )
    assert receipt["policy"] == adapter.SOURCE_DISPOSITION_REUSED_PORTABLE_TIMESTAMP_REBIND_POLICY
    assert receipt["changed_fields"] == {
        "source": ["inode"],
        "xml": ["inode"],
        "successor_source": ["mtime_ns", "ctime_ns", "inode"],
        "successor_mp4": ["mtime_ns", "ctime_ns", "inode"],
    }
    assert receipt["legacy_promotion"] == adapter._timestamp_rebind_legacy_contract(
        row, receipts[0]["current_bindings"]
    )
    assert receipt["current_bindings"]["successor_source"]["sha256"] is None
    for role in adapter._DISPOSITION_FILE_ROLES:
        assert receipt["current_bindings"][role]["inode"] != receipt["previous_bindings"][role][
            "inode"
        ]
    for role in ("successor_source", "successor_mp4"):
        assert receipt["current_bindings"][role]["mtime_ns"] != receipt["previous_bindings"][role][
            "mtime_ns"
        ]
        assert receipt["current_bindings"][role]["ctime_ns"] != receipt["previous_bindings"][role][
            "ctime_ns"
        ]


@pytest.mark.parametrize(
    ("canary", "expected"),
    [
        ("hash", "full-byte hash drift"),
        ("size", "non-identity fingerprint drift"),
        ("mode", "non-identity fingerprint drift"),
        ("path", "chain drifted"),
        ("single_timestamp", "non-identity fingerprint drift"),
        ("partial_reindex", "non-identity fingerprint drift"),
        ("same_mount", "non-identity fingerprint drift"),
    ],
)
def test_connection_stub_reused_portable_timestamp_rebind_fails_closed(
    tmp_path: Path,
    monkeypatch,
    canary: str,
    expected: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    if canary == "path":
        row["session"]["successor_source"]["path"] += ".moved"
        row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
            {key: value for key, value in row.items() if key != "canonical_integrity"}
        )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file

    def current_fingerprint(path: Path) -> dict:
        fingerprint = _reindexed_fingerprint(real_fingerprint, path)
        if path in {successor, successor.with_suffix(".mp4")} and not (
            canary == "single_timestamp" and path == successor.with_suffix(".mp4")
        ):
            fingerprint["mtime_ns"] += 1
            fingerprint["ctime_ns"] += 1
        if canary == "size" and path == successor:
            fingerprint["size_bytes"] += 1
        if canary == "mode" and path == successor:
            fingerprint["mode"] ^= 0o100
        if canary == "partial_reindex" and path == stub.with_suffix(".xml"):
            fingerprint["inode"] -= 10_000
        return fingerprint

    def current_attestation(path: Path) -> dict:
        attestation = _reindexed_attestation(real_attestation, path)
        if path in {successor, successor.with_suffix(".mp4")} and not (
            canary == "single_timestamp" and path == successor.with_suffix(".mp4")
        ):
            attestation["mtime_ns"] += 1
            attestation["ctime_ns"] += 1
        if canary == "hash" and path == successor.with_suffix(".mp4"):
            attestation["sha256"] = "0" * 64
        return attestation

    monkeypatch.setattr(adapter, "_regular_file_fingerprint", current_fingerprint)
    monkeypatch.setattr(adapter, "_attest_regular_file", current_attestation)
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(77 if canary == "same_mount" else 88),
    )

    with pytest.raises(adapter.AdapterError, match=expected):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )
    assert len(receipts) == 1


def test_connection_stub_reused_portable_partial_rebind_is_hash_bound(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """CloudFS may retain a finalized MP4 inode during a partial view reindex."""

    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file
    reindexed_paths = {stub, stub.with_suffix(".xml"), successor}

    def partial_reindexed_fingerprint(path: Path) -> dict:
        fingerprint = real_fingerprint(path)
        if path in reindexed_paths:
            fingerprint["inode"] += 10_000
        return fingerprint

    def partial_reindexed_attestation(path: Path) -> dict:
        attestation = real_attestation(path)
        if path in reindexed_paths:
            attestation["inode"] += 10_000
        return attestation

    monkeypatch.setattr(adapter, "_regular_file_fingerprint", partial_reindexed_fingerprint)
    monkeypatch.setattr(adapter, "_attest_regular_file", partial_reindexed_attestation)
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(88),
    )

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )

    assert len(receipts) == 2
    receipt = receipts[-1]
    assert receipt["policy"] == adapter.SOURCE_DISPOSITION_REUSED_PORTABLE_REBIND_POLICY
    assert "changed_fields" not in receipt
    for role in ("source", "xml", "successor_source"):
        assert receipt["previous_bindings"][role]["inode"] != receipt["current_bindings"][role][
            "inode"
        ]
    assert (
        receipt["previous_bindings"]["successor_mp4"]["inode"]
        == receipt["current_bindings"]["successor_mp4"]["inode"]
    )

    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda _path: pytest.fail("settled partial rebind must remain metadata-only"),
    )
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
    )
    assert len(receipts) == 2


def test_connection_stub_partial_rebind_same_mount_epoch_is_placement_reattested(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Partial inode drift in one mount epoch is placement, not identity.

    Before the evidence-identity rule this was a permanent hard failure; now it
    pends a hash-bound re-attestation (status stays non-clean until then)."""

    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    reindexed_paths = {stub, stub.with_suffix(".xml"), successor}

    def partial_reindexed_fingerprint(path: Path) -> dict:
        fingerprint = real_fingerprint(path)
        if path in reindexed_paths:
            fingerprint["inode"] += 10_000
        return fingerprint

    monkeypatch.setattr(adapter, "_regular_file_fingerprint", partial_reindexed_fingerprint)
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(77),
    )

    with pytest.raises(adapter.SourceDispositionIdentityRebindRequired) as required:
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
        )
    assert required.value.validation["rebind_policy"] == (
        adapter.SOURCE_DISPOSITION_PLACEMENT_REBIND_POLICY
    )
    assert len(receipts) == 1

@pytest.mark.parametrize("canary", ["hash", "stable_field", "partial_reindex", "same_mount"])
def test_connection_stub_reused_portable_mount_rebind_fails_closed(
    tmp_path: Path,
    monkeypatch,
    canary: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file

    def current_fingerprint(path: Path) -> dict:
        fingerprint = _reindexed_fingerprint(real_fingerprint, path)
        if canary == "stable_field" and path == stub:
            fingerprint["mtime_ns"] += 1
        if canary == "partial_reindex" and path != stub:
            fingerprint["inode"] -= 10_000
        return fingerprint

    def current_attestation(path: Path) -> dict:
        attestation = _reindexed_attestation(real_attestation, path)
        if canary == "hash" and path == stub:
            attestation["sha256"] = "0" * 64
        return attestation

    monkeypatch.setattr(adapter, "_regular_file_fingerprint", current_fingerprint)
    monkeypatch.setattr(adapter, "_attest_regular_file", current_attestation)
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(77 if canary == "same_mount" else 88),
    )

    if canary == "same_mount":
        # Evidence identity: inode drift within one mount epoch is placement,
        # re-attested by full-byte hash, not an identity error
        # (src/autoslice/evidence_identity.py; 10-source-recording.md).
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )
        assert len(receipts) == 2
        assert receipts[-1]["policy"] == adapter.SOURCE_DISPOSITION_PLACEMENT_REBIND_POLICY
        assert receipts[-1]["changed_fields"]
        return
    # partial_reindex: the attested fingerprints disagree with the observed
    # partial view, so the hash-bound re-attestation itself fails closed.
    expected = {
        "hash": "full-byte hash drift",
        "partial_reindex": "changed during FUSE identity rebind",
    }.get(canary, "drift")
    with pytest.raises(adapter.AdapterError, match=expected):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )
    assert len(receipts) == 1


def test_connection_stub_reused_portable_rebind_receipt_chain_tamper_fails_closed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file
    monkeypatch.setattr(
        adapter,
        "_regular_file_fingerprint",
        lambda path: _reindexed_fingerprint(real_fingerprint, path),
    )
    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda path: _reindexed_attestation(real_attestation, path),
    )
    monkeypatch.setattr(
        adapter,
        "_mount_identity_for_path",
        lambda _path: _fuse_mount_identity_with_id(88),
    )
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )
    receipts[-1]["current_mount"]["mount_id"] = 77
    receipts[-1]["canonical_integrity"] = {
        "algorithm": "sha256",
        "canonical_json_sha256": adapter._canonical_json_sha256(
            {key: value for key, value in receipts[-1].items() if key != "canonical_integrity"}
        ),
    }

    with pytest.raises(adapter.AdapterError, match="reused-portable rebind binding drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
    )


def test_reused_portable_timestamp_rebind_waits_for_recorder_idle_without_hashing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    relative = f"2009-12-27/{stub.name}"
    spool = tmp_path / "local-spool"

    def current_fingerprint(path: Path) -> dict:
        fingerprint = _reindexed_fingerprint(real_fingerprint, path)
        if path in {successor, successor.with_suffix(".mp4")}:
            fingerprint["mtime_ns"] += 1
            fingerprint["ctime_ns"] += 1
        return fingerprint

    def mount_identity(path: Path) -> dict[str, object]:
        return (
            _local_spool_mount_identity(path)
            if str(path).startswith(str(spool))
            else _fuse_mount_identity_with_id(88)
        )

    state = {
        "source_dispositions": {relative: row},
        "source_disposition_identity_rebinds": {relative: receipts},
        "webhook_files": webhook_files,
        "finalized": finalized,
    }
    monkeypatch.setattr(adapter, "_regular_file_fingerprint", current_fingerprint)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", mount_identity)
    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda _path: pytest.fail("active recorder must not hash source bytes"),
    )

    with pytest.raises(adapter.AdapterError, match="waiting for recorder idle"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=tmp_path,
            room_id=123456,
            allow_identity_rebind_start=False,
            identity_rebind_spool=spool,
        )
    task = state["source_disposition_identity_rebind_tasks"][relative]
    assert task["status"] == "WAITING_FOR_IDLE"
    assert task["hash_roles"] == ["source", "xml", "successor_mp4"]


def test_reused_portable_timestamp_rebind_rejects_mount_instability_before_receipt(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file
    mount_reads = 0

    def current_fingerprint(path: Path) -> dict:
        fingerprint = _reindexed_fingerprint(real_fingerprint, path)
        if path in {successor, successor.with_suffix(".mp4")}:
            fingerprint["mtime_ns"] += 1
            fingerprint["ctime_ns"] += 1
        return fingerprint

    def current_attestation(path: Path) -> dict:
        attestation = _reindexed_attestation(real_attestation, path)
        if path in {successor, successor.with_suffix(".mp4")}:
            attestation["mtime_ns"] += 1
            attestation["ctime_ns"] += 1
        return attestation

    def unstable_mount(_path: Path) -> dict[str, object]:
        nonlocal mount_reads
        mount_reads += 1
        return _fuse_mount_identity_with_id(88 if mount_reads <= 4 else 89)

    monkeypatch.setattr(adapter, "_regular_file_fingerprint", current_fingerprint)
    monkeypatch.setattr(adapter, "_attest_regular_file", current_attestation)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", unstable_mount)

    with pytest.raises(adapter.AdapterError, match="FUSE mount changed during identity rebind"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )
    assert len(receipts) == 1


def test_reused_portable_rebind_waits_for_recorder_idle_without_hashing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    spool = tmp_path / "local-spool"

    def mount_identity(path: Path) -> dict[str, object]:
        return (
            _local_spool_mount_identity(path)
            if str(path).startswith(str(spool))
            else _fuse_mount_identity_with_id(88)
        )

    relative = f"2009-12-27/{stub.name}"
    state = {
        "source_dispositions": {relative: row},
        "source_disposition_identity_rebinds": {relative: receipts},
        "webhook_files": webhook_files,
        "finalized": finalized,
    }
    monkeypatch.setattr(
        adapter,
        "_regular_file_fingerprint",
        lambda path: _reindexed_fingerprint(real_fingerprint, path),
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", mount_identity)
    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda _path: pytest.fail("active recorder must not hash source bytes"),
    )

    with pytest.raises(adapter.AdapterError, match="waiting for recorder idle"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=tmp_path,
            room_id=123456,
            allow_identity_rebind_start=False,
            identity_rebind_spool=spool,
        )
    task = state["source_disposition_identity_rebind_tasks"][relative]
    assert task["status"] == "WAITING_FOR_IDLE"
    assert task["hash_roles"] == ["source", "xml", "successor_mp4"]


def test_reused_portable_rebind_rejects_mount_instability_before_receipt(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    real_attestation = adapter._attest_regular_file
    mount_reads = 0

    def unstable_mount(_path: Path) -> dict[str, object]:
        nonlocal mount_reads
        mount_reads += 1
        return _fuse_mount_identity_with_id(88 if mount_reads <= 4 else 89)

    monkeypatch.setattr(
        adapter,
        "_regular_file_fingerprint",
        lambda path: _reindexed_fingerprint(real_fingerprint, path),
    )
    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda path: _reindexed_attestation(real_attestation, path),
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", unstable_mount)

    with pytest.raises(adapter.AdapterError, match="FUSE mount changed during identity rebind"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )
    assert len(receipts) == 1


def test_reused_portable_rebind_hash_child_failure_stays_blocked(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    receipts = _seed_prior_fuse_rebind(
        stub, successor, webhook_files, finalized, row, monkeypatch
    )
    real_fingerprint = adapter._regular_file_fingerprint
    relative = f"2009-12-27/{stub.name}"
    spool = tmp_path / "local-spool"

    def mount_identity(path: Path) -> dict[str, object]:
        return (
            _local_spool_mount_identity(path)
            if str(path).startswith(str(spool))
            else _fuse_mount_identity_with_id(88)
        )

    state = {
        "source_dispositions": {relative: row},
        "source_disposition_identity_rebinds": {relative: receipts},
        "webhook_files": webhook_files,
        "finalized": finalized,
    }
    monkeypatch.setattr(
        adapter,
        "_regular_file_fingerprint",
        lambda path: _reindexed_fingerprint(real_fingerprint, path),
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", mount_identity)

    with pytest.raises(adapter.AdapterError, match="hash is pending"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=tmp_path,
            room_id=123456,
            allow_identity_rebind_start=True,
            identity_rebind_spool=spool,
        )
    task = state["source_disposition_identity_rebind_tasks"][relative]
    result_path = adapter._identity_rebind_run_dir(spool, relative) / "result.json"
    deadline = time.monotonic() + 5
    while not result_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    child = adapter._IDENTITY_REBIND_CHILDREN[int(task["pid"])]
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert child.returncode == 2

    with pytest.raises(adapter.AdapterError, match="identity rebind hash failed"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=tmp_path,
            room_id=123456,
            allow_identity_rebind_start=True,
            identity_rebind_spool=spool,
        )
    assert len(receipts) == 1
    assert state["source_disposition_identity_rebind_tasks"][relative]["status"] == "PENDING_HASH"


def test_connection_stub_fuse_mixed_remount_reattests_historical_bytes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_mixed_remount(row)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    receipts: list[dict] = []

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )

    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["schema_version"] == "recording-source-fuse-identity-timestamp-rebind.v1"
    assert receipt["policy"] == "FUSE_REMOUNT_IDENTITY_AND_SUCCESSOR_MTIME_CTIME_REATTESTATION"
    assert receipt["changed_fields"] == adapter._MIXED_REBIND_CHANGED_FIELDS
    assert receipt["current_bindings"]["successor_source"]["sha256"] is None
    for role in ("source", "xml", "successor_source", "successor_mp4"):
        assert receipt["previous_bindings"][role]["device"] != receipt["current_bindings"][role][
            "device"
        ]
        assert receipt["previous_bindings"][role]["inode"] != receipt["current_bindings"][role][
            "inode"
        ]
    for role in ("successor_source", "successor_mp4"):
        assert receipt["previous_bindings"][role]["mtime_ns"] != receipt["current_bindings"][role][
            "mtime_ns"
        ]
        assert receipt["previous_bindings"][role]["ctime_ns"] != receipt["current_bindings"][role][
            "ctime_ns"
        ]
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
    )


def test_connection_stub_fuse_mixed_remount_refuses_source_metadata_rewrite(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_mixed_remount(row)
    row["source"]["mtime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(unsigned)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="non-identity fingerprint drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
        )


def test_connection_stub_local_inode_drift_still_fails_closed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", lambda _path: None)

    with pytest.raises(adapter.AdapterError, match="outside one shared FUSE mount"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
        )


def test_connection_stub_fuse_rebind_refuses_non_identity_stat_drift(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    row["source"]["mtime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(unsigned)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="non-identity fingerprint drift"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
        )


def test_connection_stub_fuse_timestamp_rebinds_successor_metadata_only(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 10
        binding["ctime_ns"] -= 20
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    receipts: list[dict] = []

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )

    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["schema_version"] == "recording-source-fuse-timestamp-rebind.v1"
    assert receipt["policy"] == "FUSE_SUCCESSOR_MTIME_CTIME_REATTESTATION"
    assert receipt["changed_fields"] == {
        "successor_source": ["mtime_ns", "ctime_ns"],
        "successor_mp4": ["mtime_ns", "ctime_ns"],
    }
    assert receipt["previous_bindings"]["successor_source"]["sha256"] is None
    assert receipt["current_bindings"]["successor_source"]["sha256"] is None
    assert (
        receipt["current_bindings"]["successor_source"]["verification_basis"]
        == adapter._LEGACY_SUCCESSOR_SOURCE_BASIS
    )
    for role in ("successor_source", "successor_mp4"):
        assert receipt["previous_bindings"][role]["mtime_ns"] != receipt["current_bindings"][
            role
        ]["mtime_ns"]
        assert receipt["previous_bindings"][role]["ctime_ns"] != receipt["current_bindings"][
            role
        ]["ctime_ns"]
        for field in ("size_bytes", "device", "inode", "mode"):
            assert receipt["previous_bindings"][role][field] == receipt["current_bindings"][
                role
            ][field]
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
    )
    assert len(receipts) == 1


def test_connection_stub_fuse_timestamp_rebinds_successor_mp4_metadata_only(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    binding = row["session"]["successor_mp4"]
    binding["mtime_ns"] -= 10
    binding["ctime_ns"] -= 20
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    receipts: list[dict] = []

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )

    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt["schema_version"] == "recording-source-fuse-timestamp-rebind.v1"
    assert receipt["policy"] == "FUSE_SUCCESSOR_MTIME_CTIME_REATTESTATION"
    assert receipt["changed_fields"] == {"successor_mp4": ["mtime_ns", "ctime_ns"]}
    assert receipt["previous_bindings"]["successor_source"]["sha256"] is None
    assert receipt["current_bindings"]["successor_source"]["sha256"] is None
    successor_relative = f"{successor.parent.name}/{successor.name}"
    assert receipt["current_bindings"]["successor_mp4"]["sha256"] == finalized[
        successor_relative
    ]["target_sha256"]
    for field in ("size_bytes", "device", "inode", "mode"):
        assert receipt["previous_bindings"]["successor_mp4"][field] == receipt[
            "current_bindings"
        ]["successor_mp4"][field]

    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
    )
    assert len(receipts) == 1


def test_connection_stub_fuse_timestamp_rebind_mp4_only_rejects_byte_drift(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    binding = row["session"]["successor_mp4"]
    binding["mtime_ns"] -= 1
    binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    successor_mp4 = successor.with_suffix(".mp4")
    successor_mp4.write_bytes(b"x" * successor_mp4.stat().st_size)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="full-byte hash drift"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )


def test_connection_stub_fuse_timestamp_rebind_rehashes_historical_bytes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    successor_stat = successor.stat()
    os.utime(
        successor,
        ns=(successor_stat.st_atime_ns, successor_stat.st_mtime_ns + 1_000_000_000),
    )
    successor_mp4 = successor.with_suffix(".mp4")
    original = successor_mp4.read_bytes()
    successor_mp4_stat = successor_mp4.stat()
    successor_mp4.write_bytes(b"x" * len(original))
    os.utime(
        successor_mp4,
        ns=(successor_mp4_stat.st_atime_ns, successor_mp4_stat.st_mtime_ns + 1_000_000_000),
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="full-byte hash drift"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )


def test_connection_stub_timestamp_rebind_refuses_post_hash_fingerprint_drift(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 1
        binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    attestations = _identity_rebind_attestations(stub, successor)
    real_fingerprint = adapter._regular_file_fingerprint
    calls = 0

    def fingerprint_with_post_hash_drift(path: Path) -> dict:
        nonlocal calls
        calls += 1
        fingerprint = real_fingerprint(path)
        if calls > len(adapter._DISPOSITION_FILE_ROLES) and path == successor.with_suffix(".mp4"):
            fingerprint["mtime_ns"] += 1
        return fingerprint

    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    monkeypatch.setattr(adapter, "_regular_file_fingerprint", fingerprint_with_post_hash_drift)

    with pytest.raises(adapter.AdapterError, match="file changed during"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=attestations,
        )


@pytest.mark.parametrize("drift", ["size", "mode", "path"])
def test_connection_stub_fuse_timestamp_rebind_refuses_other_successor_drift(
    tmp_path: Path,
    monkeypatch,
    drift: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 1
        binding["ctime_ns"] -= 1
    successor_binding = row["session"]["successor_source"]
    if drift == "size":
        successor_binding["size_bytes"] -= 1
    elif drift == "mode":
        successor_binding["mode"] ^= 0o100
    else:
        successor_binding["path"] += ".moved"
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )


@pytest.mark.parametrize("role", ["successor_source"])
def test_connection_stub_fuse_timestamp_rebind_refuses_single_role_drift(
    tmp_path: Path,
    monkeypatch,
    role: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    binding = row["session"][role]
    binding["mtime_ns"] -= 1
    binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="non-identity fingerprint drift"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )


def test_connection_stub_timestamp_rebind_refuses_local_filesystem(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 1
        binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", lambda _path: None)

    with pytest.raises(adapter.AdapterError, match="outside one shared FUSE mount"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )


@pytest.mark.parametrize("second_mount", ["same", "different"])
def test_connection_stub_timestamp_rebind_requires_a_new_receipt_for_later_drift(
    tmp_path: Path,
    monkeypatch,
    second_mount: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 1
        binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    mount = _fuse_mount_identity(stub)
    monkeypatch.setattr(adapter, "_mount_identity_for_path", lambda _path: mount)
    receipts: list[dict] = []
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )
    for path in (successor, successor.with_suffix(".mp4")):
        current = path.stat()
        os.utime(path, ns=(current.st_atime_ns, current.st_mtime_ns + 1_000_000_000))
    if second_mount == "different":
        monkeypatch.setattr(
            adapter,
            "_mount_identity_for_path",
            lambda _path: {**mount, "major_minor": "0:68", "mount_id": 78},
        )

    if second_mount == "same":
        with pytest.raises(adapter.SourceDispositionIdentityRebindRequired):
            adapter.validate_connection_stub_disposition(
                stub,
                row,
                record_root=tmp_path,
                webhook_files=webhook_files,
                finalized=finalized,
                identity_rebinds=receipts,
            )
    else:
        with pytest.raises(adapter.AdapterError, match="crossed FUSE mount identity"):
            adapter.validate_connection_stub_disposition(
                stub,
                row,
                record_root=tmp_path,
                webhook_files=webhook_files,
                finalized=finalized,
                identity_rebinds=receipts,
            )
    assert len(receipts) == 1


@pytest.mark.parametrize("tamper", ["changed_fields", "legacy_hash_claim"])
def test_connection_stub_timestamp_rebind_receipt_tamper_fails_closed(
    tmp_path: Path,
    monkeypatch,
    tamper: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 1
        binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    receipts: list[dict] = []
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )
    receipt = receipts[0]
    if tamper == "changed_fields":
        receipt["changed_fields"]["successor_source"] = ["mtime_ns"]
    else:
        receipt["current_bindings"]["successor_source"]["sha256"] = adapter.sha256_file(
            successor
        )
        receipt["legacy_promotion"]["successor_source"]["historical_sha256_available"] = True
        receipt["legacy_promotion"]["successor_source"]["historical_sha256"] = receipt[
            "current_bindings"
        ]["successor_source"]["sha256"]
    receipt["canonical_integrity"] = {
        "algorithm": "sha256",
        "canonical_json_sha256": adapter._canonical_json_sha256(
            {key: value for key, value in receipt.items() if key != "canonical_integrity"}
        ),
    }

    with pytest.raises(adapter.AdapterError, match="binding drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
        )


@pytest.mark.parametrize("binding_name", ["source", "xml", "successor_mp4"])
def test_connection_stub_fuse_rebind_rehashes_every_historically_bound_file(
    tmp_path: Path,
    monkeypatch,
    binding_name: str,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    corrupted_path = {
        "source": stub,
        "xml": stub.with_suffix(".xml"),
        "successor_mp4": successor.with_suffix(".mp4"),
    }[binding_name]
    real_attest = adapter._attest_regular_file

    def attest_with_hash_drift(path: Path) -> dict:
        attestation = real_attest(path)
        if path == corrupted_path:
            attestation["sha256"] = "0" * 64
        return attestation

    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        attest_with_hash_drift,
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)

    with pytest.raises(adapter.AdapterError, match="full-byte hash drift"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=[],
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )


def test_run_once_auto_records_and_revalidates_connection_stub_disposition(
    tmp_path: Path,
    monkeypatch,
) -> None:
    args = _args(tmp_path)
    stub, successor, webhook_files, finalized = _connection_stub_fixture(
        args.record_root, monkeypatch
    )
    args.state_path.parent.mkdir(parents=True, exist_ok=True)
    args.state_path.write_text(
        json.dumps(
            {
                "schema_version": adapter.STATE_SCHEMA_VERSION,
                "managed_since_epoch": 0.0,
                "finalized": finalized,
                "webhook_files": webhook_files,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )
    monkeypatch.setattr(
        adapter,
        "finalize_recording",
        lambda *_args, **_kwargs: pytest.fail("typed stub must not finalize"),
    )

    assert adapter.run_once(args) == 0
    first_state = json.loads(args.state_path.read_text(encoding="utf-8"))
    relative = f"2009-12-27/{stub.name}"
    row = first_state["source_dispositions"][relative]
    assert row["status"] == "IGNORED_CONNECTION_STUB"
    assert relative not in first_state["finalized"]
    assert not stub.with_suffix(".mp4").exists()

    def unexpected_historical_media_read(*_args, **_kwargs):
        pytest.fail("recurring disposition validation must be metadata-only")

    monkeypatch.setattr(adapter, "sha256_file", unexpected_historical_media_read)
    monkeypatch.setattr(adapter, "probe_media", unexpected_historical_media_read)
    monkeypatch.setattr(adapter, "probe_connection_stub_video", unexpected_historical_media_read)
    assert adapter.run_once(args) == 0
    second_state = json.loads(args.state_path.read_text(encoding="utf-8"))
    assert second_state["source_dispositions"][relative] == row


def test_run_once_persists_legacy_fuse_rebind_without_manual_state_edit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    args = _args(tmp_path)
    stub, successor, webhook_files, finalized = _connection_stub_fixture(
        args.record_root, monkeypatch
    )
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=args.record_root,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    relative = f"2009-12-27/{stub.name}"
    args.state_path.parent.mkdir(parents=True, exist_ok=True)
    args.state_path.write_text(
        json.dumps(
            {
                "schema_version": adapter.STATE_SCHEMA_VERSION,
                "managed_since_epoch": 0.0,
                "finalized": finalized,
                "webhook_files": webhook_files,
                "source_dispositions": {relative: row},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    monkeypatch.setattr(
        adapter,
        "_advance_identity_rebind_task",
        lambda **_kwargs: _identity_rebind_attestations(stub, successor),
    )
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )

    assert adapter.run_once(args) == 0

    migrated = json.loads(args.state_path.read_text(encoding="utf-8"))
    receipts = migrated["source_disposition_identity_rebinds"][relative]
    assert len(receipts) == 1
    assert migrated["source_dispositions"][relative] == row


def test_active_revalidation_persists_waiting_task_without_hashing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    relative = f"2009-12-27/{stub.name}"
    state = {
        "source_dispositions": {relative: row},
        "webhook_files": webhook_files,
        "finalized": finalized,
    }
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    monkeypatch.setattr(
        adapter,
        "_attest_regular_file",
        lambda _path: pytest.fail("active revalidation must not hash source bytes"),
    )

    with pytest.raises(adapter.AdapterError, match="waiting for recorder idle"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=tmp_path,
            room_id=123456,
            allow_identity_rebind_start=False,
            identity_rebind_spool=tmp_path / "local-spool",
        )

    task = state["source_disposition_identity_rebind_tasks"][relative]
    assert task["status"] == "WAITING_FOR_IDLE"
    assert task["attempt"] == 0
    assert task["pid"] is None


def test_idle_revalidation_hashes_in_child_then_atomically_seals_receipt(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    relative = f"2009-12-27/{stub.name}"
    state = {
        "source_dispositions": {relative: row},
        "webhook_files": webhook_files,
        "finalized": finalized,
    }
    spool = tmp_path / "local-spool"

    def mount_identity(path: Path) -> dict[str, object] | None:
        return (
            _local_spool_mount_identity(path)
            if str(path).startswith(str(spool))
            else _fuse_mount_identity(path)
        )

    monkeypatch.setattr(adapter, "_mount_identity_for_path", mount_identity)
    with pytest.raises(adapter.AdapterError, match="hash is pending"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=tmp_path,
            room_id=123456,
            allow_identity_rebind_start=True,
            identity_rebind_spool=spool,
        )

    task = state["source_disposition_identity_rebind_tasks"][relative]
    result_path = adapter._identity_rebind_run_dir(spool, relative) / "result.json"
    deadline = time.monotonic() + 5
    while not result_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert result_path.is_file()
    child = adapter._IDENTITY_REBIND_CHILDREN[int(task["pid"])]
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert child.returncode == 0

    assert adapter.revalidate_source_dispositions(
        state,
        record_root=tmp_path,
        room_id=123456,
        allow_identity_rebind_start=True,
        identity_rebind_spool=spool,
    ) == {relative}
    assert relative not in state["source_disposition_identity_rebind_tasks"]
    receipts = state["source_disposition_identity_rebinds"][relative]
    assert len(receipts) == 1
    assert receipts[0]["current_bindings"]["successor_source"]["sha256"] is None
    assert (
        receipts[0]["legacy_promotion"]["successor_source"]["historical_sha256_available"] is False
    )


def test_idle_timestamp_revalidation_reuses_bounded_child_task(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    for binding in (row["session"]["successor_source"], row["session"]["successor_mp4"]):
        binding["mtime_ns"] -= 1
        binding["ctime_ns"] -= 1
    unsigned = {key: value for key, value in row.items() if key != "canonical_integrity"}
    row["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    relative = f"2009-12-27/{stub.name}"
    state = {
        "source_dispositions": {relative: row},
        "webhook_files": webhook_files,
        "finalized": finalized,
    }
    spool = tmp_path / "local-spool"

    def mount_identity(path: Path) -> dict[str, object] | None:
        return (
            _local_spool_mount_identity(path)
            if str(path).startswith(str(spool))
            else _fuse_mount_identity(path)
        )

    monkeypatch.setattr(adapter, "_mount_identity_for_path", mount_identity)
    with pytest.raises(adapter.AdapterError, match="hash is pending"):
        adapter.revalidate_source_dispositions(
            state,
            record_root=tmp_path,
            room_id=123456,
            allow_identity_rebind_start=True,
            identity_rebind_spool=spool,
        )
    task = state["source_disposition_identity_rebind_tasks"][relative]
    assert task["hash_roles"] == ["source", "xml", "successor_mp4"]
    assert task["deadline_epoch"] > task["started_at_epoch"]
    result_path = adapter._identity_rebind_run_dir(spool, relative) / "result.json"
    deadline = time.monotonic() + 5
    while not result_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    child = adapter._IDENTITY_REBIND_CHILDREN[int(task["pid"])]
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert child.returncode == 0

    assert adapter.revalidate_source_dispositions(
        state,
        record_root=tmp_path,
        room_id=123456,
        allow_identity_rebind_start=True,
        identity_rebind_spool=spool,
    ) == {relative}
    receipt = state["source_disposition_identity_rebinds"][relative][0]
    assert receipt["schema_version"] == "recording-source-fuse-timestamp-rebind.v1"
    assert relative not in state["source_disposition_identity_rebind_tasks"]


def test_run_once_two_ticks_persist_pending_then_publish_sealed_rebind(
    tmp_path: Path,
    monkeypatch,
) -> None:
    args = _args(tmp_path)
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(
        args.record_root, monkeypatch
    )
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=args.record_root,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    _resign_disposition_after_simulated_remount(row)
    relative = f"2009-12-27/{stub.name}"
    args.state_path.parent.mkdir(parents=True, exist_ok=True)
    args.state_path.write_text(
        json.dumps(
            {
                "schema_version": adapter.STATE_SCHEMA_VERSION,
                "managed_since_epoch": 0.0,
                "finalized": finalized,
                "webhook_files": webhook_files,
                "source_dispositions": {relative: row},
            }
        ),
        encoding="utf-8",
    )
    spool = args.state_path.parent / ".source-disposition-identity-rebind"

    def mount_identity(path: Path) -> dict[str, object] | None:
        return (
            _local_spool_mount_identity(path)
            if str(path).startswith(str(spool))
            else _fuse_mount_identity(path)
        )

    monkeypatch.setattr(adapter, "_mount_identity_for_path", mount_identity)
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )

    assert adapter.run_once(args) == 2
    pending_state = json.loads(args.state_path.read_text(encoding="utf-8"))
    task = pending_state["source_disposition_identity_rebind_tasks"][relative]
    assert task["status"] == "PENDING_HASH"
    pending_status = json.loads(args.status_path.read_text(encoding="utf-8"))
    assert "identity rebind hash is pending" in pending_status["error"]
    child = adapter._IDENTITY_REBIND_CHILDREN[int(task["pid"])]
    deadline = time.monotonic() + 5
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert child.returncode == 0

    assert adapter.run_once(args) == 0
    completed_state = json.loads(args.state_path.read_text(encoding="utf-8"))
    assert relative not in completed_state["source_disposition_identity_rebind_tasks"]
    receipts = completed_state["source_disposition_identity_rebinds"][relative]
    assert len(receipts) == 1
    assert receipts[0]["canonical_integrity"]["canonical_json_sha256"]
    completed_status = json.loads(args.status_path.read_text(encoding="utf-8"))
    assert completed_status["error"] is None


def test_identity_rebind_local_json_refuses_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "result.json"
    link.symlink_to(target)

    with pytest.raises(adapter.AdapterError, match="cannot open"):
        adapter._local_json(link)


def test_identity_rebind_missing_result_remains_pending(tmp_path: Path) -> None:
    relative = "2009-12-27/123456_20091227-17-52-50.flv"
    run_dir = adapter._identity_rebind_run_dir(tmp_path, relative)
    run_dir.mkdir(parents=True)

    assert (
        adapter._load_identity_rebind_hash_result(
            relative=relative,
            task={"token": "not-finished"},
            spool_root=tmp_path,
        )
        is None
    )


def test_identity_rebind_linux_spool_refuses_unknown_mount(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(adapter.sys, "platform", "linux")
    monkeypatch.setattr(adapter, "_mount_identity_for_path", lambda _path: None)

    with pytest.raises(adapter.AdapterError, match="filesystem identity is unknown"):
        adapter._ensure_identity_rebind_spool(tmp_path / "spool")


def test_run_once_disposition_same_size_byte_drift_is_an_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    args = _args(tmp_path)
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(
        args.record_root, monkeypatch
    )
    args.state_path.parent.mkdir(parents=True, exist_ok=True)
    args.state_path.write_text(
        json.dumps(
            {
                "schema_version": adapter.STATE_SCHEMA_VERSION,
                "managed_since_epoch": 0.0,
                "finalized": finalized,
                "webhook_files": webhook_files,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )

    assert adapter.run_once(args) == 0
    original = stub.read_bytes()
    original_stat = stub.stat()
    stub.write_bytes(b"x" * len(original))
    os.utime(stub, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

    assert adapter.run_once(args) == 2
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    assert "source disposition drift" in status["error"]
    assert not stub.with_suffix(".mp4").exists()


def test_existing_disposition_is_revalidated_even_while_room_is_active(
    tmp_path: Path,
    monkeypatch,
) -> None:
    args = _args(tmp_path)
    stub, _successor, webhook_files, finalized = _connection_stub_fixture(
        args.record_root, monkeypatch
    )
    row = adapter.build_connection_stub_disposition(
        stub,
        record_root=args.record_root,
        webhook_files=webhook_files,
        finalized=finalized,
    )
    assert row is not None
    relative = f"2009-12-27/{stub.name}"
    args.state_path.parent.mkdir(parents=True, exist_ok=True)
    args.state_path.write_text(
        json.dumps(
            {
                "schema_version": adapter.STATE_SCHEMA_VERSION,
                "managed_since_epoch": 0.0,
                "finalized": finalized,
                "webhook_files": webhook_files,
                "source_dispositions": {relative: row},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": True,
            "recording": True,
            "danmakuConnected": True,
            "ioStats": {},
            "recordingStats": {},
        },
    )
    observed = []
    monkeypatch.setattr(
        adapter,
        "validate_connection_stub_disposition",
        lambda source, current, **_kwargs: observed.append((source, current)) or current,
    )

    assert adapter.run_once(args) == 0
    assert observed == [(stub, row)]


def test_closed_segment_is_handed_over_while_live_but_open_and_short_files_wait(
    tmp_path: Path, monkeypatch
) -> None:
    """2010-05-15: a whole stream waited on the local disk for the end of the stream."""
    args = _args(tmp_path)
    date_dir = args.record_root / "2009-12-04"
    date_dir.mkdir(parents=True)

    def segment(stamp: str, size: int, duration: float, closed: bool, event_no: int) -> Path:
        source = date_dir / f"123456_20091204-{stamp}.flv"
        with source.open("wb") as handle:
            handle.truncate(size)
        source.with_suffix(".xml").write_text(_xml(), encoding="utf-8")
        relative_path = f"Videos/123456/2009-12-04/{source.name}"
        opening = {"RoomId": 123456, "SessionId": "session-live", "RelativePath": relative_path,
                   "FileOpenTime": f"2009-12-04T{stamp.replace('-', ':')}+08:00"}
        adapter.append_webhook_event(args.webhook_journal, {
            "EventType": "FileOpening", "EventTimestamp": opening["FileOpenTime"],
            "EventId": f"00000000-0000-4000-8000-0000000000{event_no:02d}", "EventData": opening,
        }, room_id=123456)
        if closed:
            adapter.append_webhook_event(args.webhook_journal, {
                "EventType": "FileClosed", "EventTimestamp": opening["FileOpenTime"],
                "EventId": f"00000000-0000-4000-8000-0000000001{event_no:02d}",
                "EventData": {**opening, "FileSize": size, "Duration": duration,
                              "FileCloseTime": opening["FileOpenTime"]},
            }, room_id=123456)
        return source

    full = segment("13-00-00", 6 * 1024 * 1024, 1800.0, True, 1)
    short = segment("13-30-00", 1024, 3.0, True, 2)
    current = segment("13-30-04", 6 * 1024 * 1024, 0.0, False, 3)
    monkeypatch.setattr(adapter, "query_room_status", lambda *_a, **_k: {
        "streaming": True, "recording": True, "danmakuConnected": True,
        "ioStats": {}, "recordingStats": {"currentFileSize": 1234}})
    calls = []

    def fake_finalize(path: Path, **_kwargs):
        calls.append(path)
        path.with_suffix(".mp4").write_bytes(b"validated-mp4")
        return {"source": str(path), "target": str(path.with_suffix(".mp4")), "status": "finalized",
                "target_sha256": adapter.sha256_file(path.with_suffix(".mp4"))}

    monkeypatch.setattr(adapter, "finalize_recording", fake_finalize)

    assert adapter.run_once(args) == 0
    assert adapter.run_once(args) == 0          # nothing else is ready; the full one is not redone
    assert calls == [full]
    state = json.loads(args.state_path.read_text(encoding="utf-8"))
    assert set(state["finalized"]) == {f"2009-12-04/{full.name}"}
    assert not short.with_suffix(".mp4").exists() and not current.with_suffix(".mp4").exists()
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    assert status["recording"] is True and status["finalizing"] is False
    assert status["finalize_errors"] == [] and "inactive_since_epoch" not in state


def test_run_once_never_finalizes_while_streaming(tmp_path: Path, monkeypatch) -> None:
    args = _args(tmp_path)
    args.record_root.mkdir(parents=True)
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": True,
            "recording": True,
            "danmakuConnected": True,
            "ioStats": {"networkMbps": 2.0},
            "recordingStats": {"currentFileSize": 1234},
        },
    )
    monkeypatch.setattr(
        adapter,
        "finalize_recording",
        lambda *_args, **_kwargs: pytest.fail("active recording must not finalize"),
    )

    assert adapter.run_once(args) == 0
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    assert status["live_status"] == 1
    assert status["recording"] is True
    assert status["rec_total"] == 1234
    assert status["finalizing"] is False


def test_inactive_room_must_stay_inactive_before_finalization(tmp_path: Path, monkeypatch) -> None:
    args = _args(tmp_path)
    args.inactive_grace_seconds = 180
    args.record_root.mkdir(parents=True)
    monkeypatch.setattr(adapter.time, "time", lambda: 1000.0)
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )
    monkeypatch.setattr(
        adapter,
        "finalize_recording",
        lambda *_args, **_kwargs: pytest.fail("inactive grace must hold finalization"),
    )

    assert adapter.run_once(args) == 0
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    state = json.loads(args.state_path.read_text(encoding="utf-8"))
    assert status["live_status"] == 0
    assert status["running_status"] == "finalizing"
    assert status["finalizing"] is True
    assert status["inactive_grace_remaining_seconds"] == 180
    assert state["inactive_since_epoch"] == 1000.0


def test_discovery_does_not_read_old_xml_without_webhook_ownership(
    tmp_path: Path,
) -> None:
    date_dir = tmp_path / "2009-12-04"
    date_dir.mkdir()
    legacy = date_dir / "123456_20091204-10-00-00.flv"
    official = date_dir / "123456_20091204-11-00-00.flv"
    legacy.write_bytes(b"legacy")
    official.write_bytes(b"official")
    official.with_suffix(".xml").write_text(_xml(), encoding="utf-8")

    found = adapter.discover_managed_flvs(
        tmp_path,
        room_id=123456,
        managed_since_epoch=max(legacy.stat().st_mtime, official.stat().st_mtime) + 60,
    )

    assert found == []


def test_discovery_accepts_old_file_from_validated_webhook_ledger(
    tmp_path: Path,
) -> None:
    date_dir = tmp_path / "2009-12-04"
    date_dir.mkdir()
    official = date_dir / "123456_20091204-11-00-00.flv"
    official.write_bytes(b"official")

    found = adapter.discover_managed_flvs(
        tmp_path,
        room_id=123456,
        managed_since_epoch=official.stat().st_mtime + 60,
        explicit_relative_paths=["2009-12-04/123456_20091204-11-00-00.flv"],
    )

    assert found == [official]


def test_idle_status_does_not_probe_historical_flv_bytes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    date_dir = tmp_path / "2009-12-04"
    date_dir.mkdir()
    (date_dir / "123456_20091204-11-00-00.flv").write_bytes(b"x" * 300_000)
    monkeypatch.setattr(
        adapter,
        "probe_stream_shape",
        lambda *_args, **_kwargs: pytest.fail(
            "idle status must not read historical media through FUSE"
        ),
    )

    status = adapter.build_status(
        room_id=123456,
        room={
            "streaming": False,
            "recording": False,
            "ioStats": {},
            "recordingStats": {},
        },
        now_epoch=1.0,
        record_root=tmp_path,
    )

    assert status["latest_source"] is None


def test_local_processing_error_keeps_graphql_reachability_and_idle_status(
    tmp_path: Path,
) -> None:
    error = "source disposition drift: local processing error"
    status = adapter.build_status(
        room_id=123456,
        room={
            "streaming": False,
            "recording": False,
            "ioStats": {},
            "recordingStats": {},
        },
        now_epoch=1.0,
        record_root=tmp_path,
        error=error,
    )

    assert status["service_reachable"] is True
    assert status["running_status"] == "idle"
    assert status["streaming"] is False
    assert status["recording"] is False
    assert status["error"] == error


def test_closed_source_finalization_error_keeps_downstream_fail_closed(
    tmp_path: Path, monkeypatch
) -> None:
    args = _args(tmp_path)
    date_dir = args.record_root / "2009-12-04"
    date_dir.mkdir(parents=True)
    (date_dir / "123456_20091204-13-57-26.flv").write_bytes(b"closed-without-xml")
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )

    assert adapter.run_once(args) == 1
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    assert status["service_reachable"] is True
    assert status["live_status"] == 0
    assert status["error"] == "1 closed recording(s) failed finalization"
    assert status["finalize_errors"]
    assert not (date_dir / "123456_20091204-13-57-26.mp4").exists()


def test_run_once_finalizes_only_with_matching_fileclosed_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    args = _args(tmp_path)
    date_dir = args.record_root / "2009-12-04"
    date_dir.mkdir(parents=True)
    source = date_dir / "123456_20091204-13-57-26.flv"
    source.write_bytes(b"closed-source")
    source.with_suffix(".xml").write_text(_xml(), encoding="utf-8")
    event = {
        "EventType": "FileClosed",
        "EventTimestamp": "2009-12-04T14:27:26+08:00",
        "EventId": "33333333-3333-4333-8333-333333333333",
        "EventData": {
            "RoomId": 123456,
            "SessionId": "session-b",
            "RelativePath": ("Videos/123456/2009-12-04/123456_20091204-13-57-26.flv"),
            "FileSize": source.stat().st_size,
            "Duration": 1800.0,
            "FileOpenTime": "2009-12-04T13:57:26+08:00",
            "FileCloseTime": "2009-12-04T14:27:26+08:00",
        },
    }
    adapter.append_webhook_event(args.webhook_journal, event, room_id=123456)
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )

    def fake_finalize(path: Path, **_kwargs):
        path.with_suffix(".mp4").write_bytes(b"validated-mp4")
        return {
            "source": str(path),
            "target": str(path.with_suffix(".mp4")),
            "status": "finalized",
            "event_count": 4,
            "media": {"duration_seconds": 1.0},
            "target_sha256": adapter.sha256_file(path.with_suffix(".mp4")),
            "publish_method": "test",
        }

    monkeypatch.setattr(adapter, "finalize_recording", fake_finalize)

    assert adapter.run_once(args) == 0
    state = json.loads(args.state_path.read_text(encoding="utf-8"))
    relative = "2009-12-04/123456_20091204-13-57-26.flv"
    assert state["webhook_files"][relative]["status"] == "CLOSED"
    assert state["finalized"][relative]["target_sha256"]


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe required",
)
def test_finalize_real_flv_is_atomic_idempotent_and_preserves_source(tmp_path: Path) -> None:
    source = tmp_path / "123456_20091204-13-57-26.flv"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x180:r=25",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-f",
            "flv",
            str(source),
        ],
        check=True,
    )
    source.with_suffix(".xml").write_text(_xml(), encoding="utf-8")

    first = adapter.finalize_recording(source)
    target = source.with_suffix(".mp4")
    first_bytes = target.read_bytes()

    assert first["status"] == "finalized"
    assert source.is_file()
    assert target.is_file()
    assert not target.with_name(target.name + ".tmp").exists()
    assert source.with_suffix(".jsonl").is_file()
    meta = json.loads(source.with_suffix(".meta.json").read_text(encoding="utf-8"))
    assert meta["description"]["RecordStartTime"].startswith("2009-12-04T13:57:26")

    source_stat = source.stat()
    second = adapter.finalize_recording(
        source,
        existing_ledger={
            "source_size": source_stat.st_size,
            "source_mtime_ns": source_stat.st_mtime_ns,
            "target_sha256": first["target_sha256"],
        },
    )

    assert second["status"] == "already_finalized"
    assert target.read_bytes() == first_bytes


def _byte_identical_restore(path: Path, *, flip_first_byte: bool = False) -> None:
    """Replace ``path`` by a copy: new inode/ctime, restorable size/mtime/mode kept."""

    info = path.stat()
    payload = bytearray(path.read_bytes())
    if flip_first_byte:
        payload[0] ^= 0x01
    copy = path.with_name(path.name + ".restore")
    copy.write_bytes(bytes(payload))
    os.chmod(copy, stat.S_IMODE(info.st_mode))
    os.utime(copy, ns=(info.st_atime_ns, info.st_mtime_ns))
    os.replace(copy, path)


def _restore_stub_evidence(stub: Path, successor: Path, *, flip_stub: bool = False) -> dict:
    paths = [stub, stub.with_suffix(".xml"), successor, successor.with_suffix(".mp4")]
    before = {path: path.stat() for path in paths}
    for path in paths:
        _byte_identical_restore(path, flip_first_byte=flip_stub and path == stub)
    for path in paths:
        after = path.stat()
        assert after.st_ino != before[path].st_ino
        assert (after.st_size, after.st_mtime_ns) == (before[path].st_size, before[path].st_mtime_ns)
    return before


def test_adapter_placement_fields_are_evidence_identity_placement() -> None:
    from src.autoslice.evidence_identity import PLACEMENT_KEYS

    assert adapter._PLACEMENT_FINGERPRINT_FIELDS <= PLACEMENT_KEYS
    assert not set(adapter._FILE_IDENTITY_FINGERPRINT_KEYS) & PLACEMENT_KEYS
    assert set(adapter._FILE_IDENTITY_FINGERPRINT_KEYS) | adapter._PLACEMENT_FINGERPRINT_FIELDS == set(
        adapter._FILE_FINGERPRINT_KEYS
    )


def test_connection_stub_byte_identical_restore_is_the_same_evidence(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A copy with a new inode/ctime is the same disposed evidence once re-hashed."""

    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub, record_root=tmp_path, webhook_files=webhook_files, finalized=finalized
    )
    assert row is not None
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    _restore_stub_evidence(stub, successor)
    receipts: list[dict] = []
    with pytest.raises(adapter.SourceDispositionIdentityRebindRequired) as required:
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
        )
    assert required.value.validation["rebind_policy"] == (
        adapter.SOURCE_DISPOSITION_PLACEMENT_REBIND_POLICY
    )
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )
    assert [receipt["policy"] for receipt in receipts] == [
        adapter.SOURCE_DISPOSITION_PLACEMENT_REBIND_POLICY
    ]
    assert receipts[0]["legacy_promotion"] == adapter._placement_rebind_legacy_contract()
    assert all(
        set(fields) <= {"device", "inode", "ctime_ns"}
        for fields in receipts[0]["changed_fields"].values()
    )
    # Steady state: the receipt's effective placement now matches exactly.
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
    )
    assert len(receipts) == 1


def test_connection_stub_one_changed_byte_with_restored_mtime_is_different_evidence(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub, record_root=tmp_path, webhook_files=webhook_files, finalized=finalized
    )
    assert row is not None
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    _restore_stub_evidence(stub, successor, flip_stub=True)
    receipts: list[dict] = []
    with pytest.raises(adapter.AdapterError, match="full-byte hash drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=receipts,
            identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
        )
    assert receipts == []


def test_connection_stub_placement_receipt_tamper_fails_closed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub, successor, webhook_files, finalized = _connection_stub_fixture(tmp_path, monkeypatch)
    row = adapter.build_connection_stub_disposition(
        stub, record_root=tmp_path, webhook_files=webhook_files, finalized=finalized
    )
    assert row is not None
    monkeypatch.setattr(adapter, "_mount_identity_for_path", _fuse_mount_identity)
    _restore_stub_evidence(stub, successor)
    receipts: list[dict] = []
    adapter.validate_connection_stub_disposition(
        stub,
        row,
        record_root=tmp_path,
        webhook_files=webhook_files,
        finalized=finalized,
        identity_rebinds=receipts,
        identity_rebind_attestations=_identity_rebind_attestations(stub, successor),
    )
    tampered = json.loads(json.dumps(receipts))
    tampered[0]["current_bindings"]["source"]["mtime_ns"] += 1
    unsigned = {key: value for key, value in tampered[0].items() if key != "canonical_integrity"}
    tampered[0]["canonical_integrity"]["canonical_json_sha256"] = adapter._canonical_json_sha256(
        unsigned
    )
    with pytest.raises(adapter.AdapterError, match="placement rebind binding drifted"):
        adapter.validate_connection_stub_disposition(
            stub,
            row,
            record_root=tmp_path,
            webhook_files=webhook_files,
            finalized=finalized,
            identity_rebinds=tampered,
        )


def test_fresh_ledger_for_a_new_recording_root_passes_the_health_audit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """New root + empty ledger dir + idle recorder, before any webhook event."""

    from ops.recording import record_health_audit

    args = _args(tmp_path)
    args.room = 22966160
    args.record_root.mkdir(parents=True)
    args.state_path.parent.mkdir(parents=True)
    assert not args.state_path.exists() and not args.webhook_journal.exists()
    monkeypatch.setattr(
        adapter,
        "query_room_status",
        lambda *_args, **_kwargs: {
            "streaming": False,
            "recording": False,
            "danmakuConnected": False,
            "ioStats": {},
            "recordingStats": {},
        },
    )

    assert adapter.run_once(args) == 0
    state = json.loads(args.state_path.read_text(encoding="utf-8"))
    assert state["webhook_files"] == {} and state["webhook_event_ids"] == {}
    audit = record_health_audit.audit(
        status_path=args.status_path,
        state_path=args.state_path,
        lookback_hours=96,
    )
    assert audit["status"] == "PASS", audit["unresolved"]
    assert stat.S_IMODE(args.state_path.stat().st_mode) == 0o600


def test_loaded_state_without_webhook_ledgers_gets_empty_ledgers(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": adapter.STATE_SCHEMA_VERSION,
                "managed_since_epoch": 0.0,
                "finalized": {},
            }
        ),
        encoding="utf-8",
    )
    state = adapter.load_or_initialize_state(path, now_epoch=1.0)
    assert state["webhook_files"] == {} and state["webhook_event_ids"] == {}
    path.write_text(
        json.dumps(
            {
                "schema_version": adapter.STATE_SCHEMA_VERSION,
                "managed_since_epoch": 0.0,
                "finalized": {},
                "webhook_files": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(adapter.AdapterError, match="webhook_files ledger is malformed"):
        adapter.load_or_initialize_state(path, now_epoch=1.0)


def test_run_once_writes_the_open_files_ratio_to_the_status_only_while_recording(tmp_path: Path, monkeypatch) -> None:
    # R2-1 (slow-reconnect round 2): the field is the open file's own ratio (slow_stream_recovery.open_file_ratio), not the recorder's per-batch sample.
    args = _args(tmp_path)
    args.record_root.mkdir(parents=True)
    room = {"streaming": True, "recording": True, "danmakuConnected": True, "ioStats": {},
            "recordingStats": {"currentFileSize": 1234}}
    monkeypatch.setattr(adapter, "query_room_status", lambda *_a, **_k: json.loads(json.dumps(room)))   # a fresh answer each time
    monkeypatch.setattr(adapter.slow_stream_recovery, "open_file_ratio", lambda *_a, **_k: 0.12)
    assert adapter.run_once(args) == 0
    status = json.loads(args.status_path.read_text(encoding="utf-8"))
    assert status["recording_duration_ratio"] == 0.12 and status["rec_total"] == 1234
    room.update(streaming=False, recording=False)
    monkeypatch.setattr(adapter.slow_stream_recovery, "open_file_ratio", lambda *_a, **_k: pytest.fail("not recording: no second query"))
    adapter.run_once(args)
    assert json.loads(args.status_path.read_text(encoding="utf-8"))["recording_duration_ratio"] is None
    monkeypatch.setattr(adapter, "query_room_status", lambda *_a, **_k: (_ for _ in ()).throw(adapter.AdapterError("down")))
    assert adapter.run_once(args) == 2
    assert json.loads(args.status_path.read_text(encoding="utf-8"))["recording_duration_ratio"] is None
