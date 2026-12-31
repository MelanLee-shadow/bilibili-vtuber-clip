"""Server-side acceptance for local capture and verified CD2 archival.

Run on OCI3; the implementation worker only compiles this file on the Mac.
No live provider, credential, service control or model call is used.
"""
from __future__ import annotations

import io
import json
import os
from functools import partial
from pathlib import Path
import shutil
import sys
import time

import pytest

from ops.recording import bililive_recorder_adapter as adapter
from ops.recording import cd2_status as cd2_module
from ops.recording import recording_archive as identity
from ops.recording import recording_spool_mover as spool_module
from ops.recording.cd2_status import CD2Error, CD2Status, GrpcWeb, UPLOAD, decode, request_bytes
from tests.connection_stub_fixture import _connection_stub_fixture


RELATIVE = "2026-10-24/22966160_20261024-20-00-00.flv"


class FakeCD2:
    def __init__(self, archive_root: Path, backup_root: Path | None = None):
        self.archive_root = archive_root
        self.backup_root = backup_root
        # Both roots sit two levels below the mount (<mount>/<drive>/<folder>).
        self.mount = archive_root.parent.parent
        self.mode = "complete"
        self.backup_mode = "complete"
        self.now = 0
        self.outage_until = 0
        self.refresh_calls = []
        # destPaths CD2 no longer lists (a missed Finished) or keeps in Transfer.
        self.hidden: set[str] = set()
        self.stuck: set[str] = set()

    def check_auth(self):
        pass

    def push_uploads(self, *, on_open=None):
        if on_open is not None:
            on_open()
        # Finished may happen before subscription; only upload_list can then
        # supply evidence. Stream readiness is deliberately cleared on EOF.
        yield from ()

    def upload_list(self, filename):
        if self.now < self.outage_until:
            raise TimeoutError("simulated CD2 outage")
        rows = []
        for root, mode in ((self.archive_root, self.mode), (self.backup_root, self.backup_mode)):
            if root is None or mode == "fuse_only":
                continue
            for path in root.rglob(filename):
                relative = path.relative_to(root / identity.ROOM).as_posix()
                dest = identity.cloud_path(relative, archive_root=root, mount=self.mount)
                if dest in self.hidden:
                    continue
                stuck = dest in self.stuck
                rows.append({"key": "upload:" + relative,
                             "destPath": dest,
                             "size": path.stat().st_size,
                             "statusEnum": 3 if stuck else 7 if mode == "queued" else 5,
                             "errorMessage": "",
                             "transferedBytes": 1 if stuck else path.stat().st_size})
        return rows

    def refresh(self, path):
        self.refresh_calls.append(path)
        relative = path.split("/22966160/", 1)[1]
        local_view = self.mount / path.lstrip("/")
        return {"id": "provider-id:" + path.split("/", 2)[1] + ":" + relative, "fullPathName": path,
                "size": local_view.stat().st_size + (1 if self.mode == "size_mismatch" else 0),
                "isDirectory": False, "isCloudFile": True}


@pytest.fixture
def recording(tmp_path, monkeypatch):
    spool = tmp_path / "spool" / identity.ROOM
    directory = spool / "2026-10-24"
    directory.mkdir(parents=True)
    for name in identity.artifact_paths(RELATIVE):
        (spool / name).write_bytes(("sealed bytes for " + name).encode())
    source = spool / RELATIVE
    state = {"schema_version": "bililive-recorder-adapter-state.v1",
             "webhook_files": {RELATIVE: {"status": "CLOSED", "file_size": source.stat().st_size}},
             "finalized": {RELATIVE: {"source_size": source.stat().st_size,
                                        "source_mtime_ns": source.stat().st_mtime_ns,
                                        "target_sha256": identity.sha256_file(source.with_suffix(".mp4")),
                                        "target": "/adapter/Videos/22966160/" + RELATIVE[:-4] + ".mp4",
                                        "finalized_at": "2026-10-24T21:00:00Z"}},
             "source_dispositions": {}}
    state_path = tmp_path / "state" / "adapter-state.json"
    identity.atomic_json(state_path, state)
    cloud = tmp_path / "mount" / identity.ARCHIVE_ROOT.relative_to(identity.CLOUD_MOUNT)
    cloud.mkdir(parents=True)
    backup = tmp_path / "mount" / identity.BACKUP_ROOT.relative_to(identity.CLOUD_MOUNT)
    backup.mkdir(parents=True)
    client = FakeCD2(cloud, backup)
    monkeypatch.setattr(spool_module, "require_cloud_mount", lambda *args: None)
    monkeypatch.setattr(spool_module, "open_files", lambda paths: set())
    monkeypatch.setattr(spool_module, "capacity", lambda path: {
        "available_bytes": 64 * 1024**3, "total_bytes": 146 * 1024**3})
    observations = spool_module.UploadObservations(client, state_path.with_name("uploads.json"),
                                                   roots=(identity.ARCHIVE_ROOT, identity.BACKUP_ROOT))
    mover = spool_module.Mover(spool=spool, archive_root=cloud,
                               mount=tmp_path / "mount", state_path=state_path,
                               archive_path=state_path.with_name("archive-state.json"),
                               client=client, observations=observations, backup_root=backup)
    return mover, client, state


@pytest.fixture
def main_once(recording, monkeypatch, tmp_path):
    mover, _, _ = recording
    token = tmp_path / "synthetic-token"
    monkeypatch.setattr(sys, "argv", ["recording_spool_mover.py", "--spool", str(mover.spool),
                                     "--state-path", str(mover.state_path),
                                     "--archive-state", str(mover.archive_path),
                                     "--cd2-token-file", str(token)])
    monkeypatch.setattr(spool_module, "require_local_spool", lambda path: None)
    monkeypatch.setattr(identity, "ARCHIVE_ROOT", mover.archive_root)
    # Never let main() reach the real 123 mount from a test on the host.
    monkeypatch.setattr(identity, "BACKUP_ROOT", mover.backup_root)
    monkeypatch.setattr(identity, "CLOUD_MOUNT", mover.mount)
    monkeypatch.setattr(spool_module, "Mover", partial(spool_module.Mover, mount=mover.mount))

    class EndIteration(BaseException):
        pass

    def stop_sleep(seconds):
        raise EndIteration

    class OneWatch:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            with pytest.raises(EndIteration):
                self.target()

    monkeypatch.setattr(spool_module.threading, "Thread", OneWatch)
    monkeypatch.setattr(spool_module.time, "sleep", stop_sleep)

    def run():
        with pytest.raises(EndIteration):
            spool_module.main()
        return identity.read_json(mover.archive_path)

    return run, token


@pytest.mark.parametrize("auth", ["missing", "prefixed", "rejected"])
def test_main_copies_entire_group_without_authenticated_status(recording, main_once, monkeypatch,
                                                               capsys, auth):
    mover, _, _ = recording
    run, token = main_once
    synthetic_secret = "SYNTHETIC-NOT-A-REAL-TOKEN"
    requests = []

    def reject(request, **kwargs):
        requests.append(request.full_url.rsplit("/", 1)[-1])
        trailer = b"grpc-status: 16\r\ngrpc-message: Invalid auth token " + synthetic_secret.encode()
        return io.BytesIO(b"\x80" + len(trailer).to_bytes(4, "big") + trailer)

    monkeypatch.setattr("urllib.request.urlopen", reject)
    if auth != "missing":
        token.write_text(("name1234=" if auth == "prefixed" else "") + synthetic_secret)
        token.chmod(0o600)
    archive = run()
    row = archive["segments"][RELATIVE]
    assert row["phase"] == "pending"
    assert row["error"] == "CD2Error"
    for name in identity.artifact_paths(RELATIVE):
        assert row["files"][name]["copy_complete"]
        assert (mover.spool / name).read_bytes() == (mover.archive_root / identity.ROOM / name).read_bytes()
    assert not mover.events.exists()
    assert requests == (["GetUploadFileList", "PushMessage", "GetUploadFileList"] if auth == "rejected" else [])
    persisted = "".join(path.read_text() for path in mover.archive_path.parent.glob("*.json*"))
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "CD2_AUTH_CHECK_FAILED" in output
    expected_code = {"missing": "CD2_TOKEN_FILE_MISSING", "prefixed": "CD2_TOKEN_NAME_PREFIX",
                     "rejected": "CD2_AUTH_REJECTED"}[auth]
    assert expected_code in output
    assert row["reason"] == expected_code
    assert synthetic_secret not in output + persisted


@pytest.mark.parametrize("mode", ["complete", "queued", "fuse_only", "size_mismatch"])
def test_main_does_not_wait_for_stream_and_preserves_delete_gate(recording, main_once,
                                                                monkeypatch, mode):
    mover, client, state = recording
    client.mode = mode
    monkeypatch.setattr(spool_module, "CD2Status", lambda transport: client)
    archive = main_once[0]()
    row = archive["segments"][RELATIVE]
    assert all(item["copy_complete"] for item in row["files"].values())
    assert identity.verified_segment(state, archive, RELATIVE) == (mode == "complete")
    assert all((mover.spool / name).exists() == (mode != "complete")
               for name in identity.artifact_paths(RELATIVE))
    if mode == "fuse_only":
        assert not client.refresh_calls  # Missed Finished cannot be guessed from FUSE/queue absence.


def test_startup_auth_check_stays_in_background_while_main_copies(recording, main_once, monkeypatch):
    mover, client, _ = recording
    client.mode = "fuse_only"
    callbacks = []

    class DeferredThread:
        def __init__(self, *, target, daemon):
            self.target = target

        def start(self):
            callbacks.append(self.target)

    monkeypatch.setattr(spool_module.threading, "Thread", DeferredThread)
    monkeypatch.setattr(spool_module, "CD2Status", lambda transport: client)
    monkeypatch.setattr(client, "check_auth", lambda: pytest.fail("auth check must remain in background"))
    archive = main_once[0]()
    assert len(callbacks) == 1
    assert all(item["copy_complete"] for item in archive["segments"][RELATIVE]["files"].values())
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_tick_copies_later_group_members_during_cd2_outage(recording, monkeypatch):
    mover, client, _ = recording
    client.outage_until = 30
    mover.tick(now=0)
    persisted = identity.read_json(mover.archive_path)
    assert all(item["copy_complete"] for item in persisted["segments"][RELATIVE]["files"].values())
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert not mover.events.exists()
    # A restart consumes the receipts without recopying, then obtains fresh
    # authenticated Finished + forceRefresh evidence before eviction.
    restarted = spool_module.Mover(spool=mover.spool, archive_root=mover.archive_root,
                                  state_path=mover.state_path, archive_path=mover.archive_path,
                                  client=client, observations=mover.observations, mount=mover.mount,
                                  backup_root=mover.backup_root)
    copy = restarted.copy_file
    # 115 is not copied again; 123 starts only now that 115 holds the group.
    monkeypatch.setattr(restarted, "copy_file", lambda name, item, place=None, root=None: (
        pytest.fail("already copied") if root is None else copy(name, item, place, root)))
    client.now = 35
    restarted.tick(now=35)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_queue_disappearing_without_finished_retains_local(recording):
    mover, client, _ = recording
    client.mode = "queued"
    mover.tick(now=0)
    client.mode = "fuse_only"
    mover.tick(now=5)
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert not mover.events.exists()


def test_copy_capacity_floor_defers_without_create_and_retries(recording, monkeypatch, capsys):
    mover, client, _ = recording
    client.mode = "fuse_only"
    size = (mover.spool / RELATIVE).stat().st_size
    available = 8 * 1024**3 + size - 1
    calls = []
    monkeypatch.setattr(spool_module, "capacity", lambda path: {
        "available_bytes": available, "total_bytes": 146 * 1024**3})
    monkeypatch.setattr(spool_module.subprocess, "run", lambda args, **kw: calls.append(args))
    mover.tick(now=0)
    assert not list(mover.archive_root.rglob("*.flv"))
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert calls[0][:5] == ["logger", "-p", "daemon.warning", "-t", "oci3-disk-guard"]
    assert "RECORDING_SPOOL_LOW_SPACE" in capsys.readouterr().out
    # Equality is permitted; no extra margin may exclude an authorized copy.
    available += 1
    mover.tick(now=5)
    assert (mover.archive_root / identity.ROOM / RELATIVE).exists()
    assert (mover.spool / RELATIVE).exists()


def test_resumed_copy_reserves_only_remaining_bytes(recording, monkeypatch):
    mover, _, state = recording
    row = mover.prepare(state, RELATIVE)
    item = row["files"][RELATIVE]
    target = mover.archive_root / identity.ROOM / RELATIVE
    target.parent.mkdir(parents=True)
    prefix = (mover.spool / RELATIVE).read_bytes()[:-1]
    target.write_bytes(prefix)
    item.update(destination_created=True, copy_started_at_epoch=time.time())
    monkeypatch.setattr(spool_module, "capacity", lambda path: {
        "available_bytes": 8 * 1024**3 + 1, "total_bytes": 146 * 1024**3})
    mover.copy_file(RELATIVE, item)
    assert item["copy_complete"]
    assert target.read_bytes() == (mover.spool / RELATIVE).read_bytes()


def test_zero_size_create_obeys_floor_but_completed_copy_can_be_recovered(recording, monkeypatch):
    mover, _, state = recording
    name = RELATIVE[:-4] + ".jsonl"
    (mover.spool / name).write_bytes(b"")
    row = mover.prepare(state, RELATIVE)
    item = row["files"][name]
    available = 8 * 1024**3 - 1
    monkeypatch.setattr(spool_module, "capacity", lambda path: {
        "available_bytes": available, "total_bytes": 146 * 1024**3})
    monkeypatch.setattr(spool_module.subprocess, "run", lambda *args, **kwargs: None)
    with pytest.raises(identity.ArchiveError, match="8 GiB"):
        mover.copy_file(name, item)
    target = mover.archive_root / identity.ROOM / name
    assert not target.exists()
    available += 1
    mover.copy_file(name, item)
    # A crash after writing all bytes but before marking copy_complete requires
    # no new copy space; low disk must not prevent reaching verification.
    item.pop("copy_complete")
    available = 0
    mover.copy_file(name, item)
    assert item["copy_complete"]
    assert target.read_bytes() == b""


@pytest.mark.parametrize("mode", ["queued", "fuse_only", "size_mismatch"])
def test_only_finished_and_refreshed_equal_size_allows_deletion(recording, mode):
    mover, client, _ = recording
    client.mode = mode
    mover.tick()
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert mover.archive["segments"][RELATIVE]["phase"] != "verified"
    assert not mover.events.exists()


def test_complete_group_tombstones_sha_proof_and_actual_df(recording):
    mover, client, state = recording
    original = {name: identity.sha256_file(mover.spool / name)
                for name in identity.artifact_paths(RELATIVE)}
    mover.tick()
    assert identity.verified_segment(state, mover.archive, RELATIVE)
    assert len(client.refresh_calls) == 10  # each artifact: 115 and 123
    for name, sha in original.items():
        assert not (mover.spool / name).exists()
        assert identity.sha256_file(mover.archive_root / identity.ROOM / name) == sha
        assert identity.sha256_file(mover.backup_root / identity.ROOM / name) == sha
        assert mover.archive["segments"][RELATIVE]["files"][name]["sha256"] == sha
        assert mover.backup_proven(name, mover.archive["segments"][RELATIVE]["files"][name])
    events = [json.loads(line) for line in mover.events.read_text().splitlines()]
    assert len(events) == 10
    for authorized, deleted in zip(events[::2], events[1::2]):
        assert authorized["event"] == "DELETE_AUTHORIZED"
        assert identity.proof_valid(authorized["proof"],
                                    path=authorized["proof"]["object"]["fullPathName"],
                                    size=authorized["size"])
        assert deleted["event"] == "LOCAL_DELETED"
        assert deleted["df"]["available_bytes"] >= 0


def test_thirty_second_cd2_outage_keeps_recording_and_retries_with_bounded_backoff(recording):
    mover, client, state = recording
    client.outage_until = 30
    live = mover.spool / "2026-10-24/22966160_20261024-20-30-00.flv"
    live.write_bytes(b"live")
    state["webhook_files"][str(live.relative_to(mover.spool))] = {"status": "OPEN"}
    identity.atomic_json(mover.state_path, state)
    for second in (0, 5, 15, 30):
        with live.open("ab") as out:
            out.write(b"recording continues")
        client.now = second
        mover.tick(now=second)
        assert live.read_bytes().endswith(b"recording continues")
        assert (mover.spool / RELATIVE).exists()
    assert mover.archive["segments"][RELATIVE]["next_attempt_epoch"] == 35
    client.now = 35
    mover.tick(now=35)
    assert identity.verified_segment(state, mover.archive, RELATIVE)
    assert not (mover.spool / RELATIVE).exists()
    assert live.exists()
    # No path in the new lane can issue Docker stop/restart. Old watchdog
    # stopping behavior is retained in test_mount_watchdog.py.
    source = Path(spool_module.__file__).read_text()
    assert "docker" not in source.lower()


def test_open_or_unfinalized_segments_are_never_copied(recording, monkeypatch):
    mover, _, state = recording
    state["webhook_files"][RELATIVE]["status"] = "OPEN"
    identity.atomic_json(mover.state_path, state)
    mover.tick(now=0)
    assert not list(mover.archive_root.rglob("*.flv"))
    state["webhook_files"][RELATIVE]["status"] = "CLOSED"
    identity.atomic_json(mover.state_path, state)
    monkeypatch.setattr(spool_module, "open_files", lambda paths: {paths[0]})
    mover.tick(now=10)
    assert not list(mover.archive_root.rglob("*.flv"))


def test_no_clobber_unknown_existing_destination(recording):
    mover, _, _ = recording
    target = mover.archive_root / identity.ROOM / RELATIVE
    target.parent.mkdir(parents=True)
    target.write_bytes(b"other owner's data")
    mover.tick()
    assert target.read_bytes() == b"other owner's data"
    assert (mover.spool / RELATIVE).exists()


def test_interrupted_create_only_copy_resumes_only_matching_owned_prefix(recording):
    mover, _, state = recording
    row = mover.prepare(state, RELATIVE)
    item = row["files"][RELATIVE]
    target = mover.archive_root / identity.ROOM / RELATIVE
    target.parent.mkdir(parents=True)
    target.write_bytes((mover.spool / RELATIVE).read_bytes()[:7])
    item.update(destination_created=True, copy_started_at_epoch=time.time())
    mover.save()
    mover.copy_file(RELATIVE, item)
    assert target.read_bytes() == (mover.spool / RELATIVE).read_bytes()
    target.write_bytes(b"conflict")
    with pytest.raises(identity.ArchiveError, match="prefix conflicts"):
        mover.copy_file(RELATIVE, item)


def test_crash_mid_delete_resumes_and_adapter_accepts_archived_identity(recording, monkeypatch):
    mover, _, state = recording
    original_unlink = Path.unlink
    failed = False

    def interrupt(path, *args, **kwargs):
        nonlocal failed
        if str(path).endswith(".xml") and not failed:
            failed = True
            raise OSError("simulated unlink failure")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", interrupt)
    mover.tick(now=0)
    assert not (mover.spool / RELATIVE).exists()
    assert (mover.spool / RELATIVE[:-4]).with_suffix(".xml").exists()
    assert adapter.archived_recordings(state, mover.archive_path) == {RELATIVE}
    mover.tick(now=10)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_disk_guard_warns_on_existing_channel_without_stopping_capture(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(spool_module, "capacity", lambda path: {"available_bytes": 15 * 1024**3,
                                                              "total_bytes": 146 * 1024**3})
    monkeypatch.setattr(spool_module.subprocess, "run", lambda args, **kw: calls.append(args))
    result = spool_module.disk_guard(tmp_path)
    assert result["event"] == "RECORDING_SPOOL_LOW_SPACE"
    assert result["minimum_available_bytes"] == 16 * 1024**3
    assert calls[0][:5] == ["logger", "-p", "daemon.warning", "-t", "oci3-disk-guard"]


def test_cd2_status_requests_get_all_and_force_refresh():
    calls = []
    path = identity.cloud_path(RELATIVE)

    class Transport:
        def stream(self, method, fields, schema, **kwargs):
            calls.append((method, fields))
            if method == "GetUploadFileList":
                yield {"totalCount": 1, "uploadFiles": [{"destPath": path, "statusEnum": 5}]}
            else:
                yield {"subFiles": [{"fullPathName": path, "id": "id", "size": 1, "isCloudFile": True}]}

    client = CD2Status(Transport())
    assert client.upload_list("piece.flv")[0]["statusEnum"] == 5
    assert client.refresh(path)["isDirectory"] is False
    assert calls == [("GetUploadFileList", {1: True, 4: "piece.flv"}),
                     ("GetSubFiles", {1: str(Path(path).parent), 2: True})]


def test_cd2_wire_finished_is_explicit_not_queue_absence():
    decoded = decode(request_bytes({1: "key", 2: "/dest", 3: 42, 8: 5}), UPLOAD)
    assert decoded == {"key": "key", "destPath": "/dest", "size": 42, "statusEnum": 5}
    assert "statusEnum" not in decode(request_bytes({1: "queued"}), UPLOAD)
    with pytest.raises(CD2Error):
        decode(b"\x08\x80", UPLOAD)


def test_grpc_web_refuses_missing_success_trailers(tmp_path, monkeypatch):
    token = tmp_path / "synthetic-test-token"
    token.write_text("dummy-test-value")
    token.chmod(0o600)
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kw: io.BytesIO(b"\x00\x00\x00\x00\x00"))
    with pytest.raises(CD2Error, match="trailers"):
        list(GrpcWeb("http://127.0.0.1:19798", token).stream("GetUploadFileList", {}, {}))


def _success_frames(payload=b""):
    trailer = b"grpc-status: 0\r\n"
    return (b"\x00" + len(payload).to_bytes(4, "big") + payload
            + b"\x80" + len(trailer).to_bytes(4, "big") + trailer)


class IdleResponse(io.BytesIO):
    def read(self, size=-1):
        if self.tell() == len(self.getvalue()):
            raise TimeoutError("SYNTHETIC-REMOTE-DETAIL-MUST-NOT-BE-LOGGED")
        return super().read(size)


@pytest.mark.parametrize("value", ["a-token-123", "jwt.header.signature", "QmFzZTY0Lw=="])
def test_raw_bearer_values_including_padding_are_sent_unchanged(tmp_path, monkeypatch, value):
    token = tmp_path / "synthetic-token"
    token.write_text(value + "\n")
    token.chmod(0o600)
    requests = []

    def reply(request, **kwargs):
        requests.append(request)
        return io.BytesIO(_success_frames())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    assert list(GrpcWeb("http://127.0.0.1:19798", token).stream(
        "GetUploadFileList", {1: True, 4: ".recording-spool-auth-check"}, {})) == [{}]
    assert len(requests) == 1
    assert requests[0].get_header("Authorization") == "Bearer " + value
    assert requests[0].full_url.endswith("/GetUploadFileList")
    assert requests[0].data[5:] == request_bytes({1: True, 4: ".recording-spool-auth-check"})


@pytest.mark.parametrize("contents,code", [
    ("name1234=synthetic-value", "CD2_TOKEN_NAME_PREFIX"),
    ("", "CD2_TOKEN_FILE_FORMAT"),
    ("one\ntwo", "CD2_TOKEN_FILE_FORMAT"),
    ("Bearer synthetic-value", "CD2_TOKEN_FILE_FORMAT"),
])
def test_invalid_token_representations_have_safe_local_codes_before_rpc(tmp_path, monkeypatch, contents, code):
    token = tmp_path / "synthetic-token"
    token.write_text(contents)
    token.chmod(0o600)
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: pytest.fail("must not send malformed token"))
    with pytest.raises(CD2Error) as caught:
        list(GrpcWeb("http://127.0.0.1:19798", token).stream("GetUploadFileList", {}, {}))
    assert caught.value.code == code
    assert "synthetic-value" not in str(caught.value)


def test_grpc_auth_rejection_code_does_not_include_server_details(tmp_path, monkeypatch):
    token = tmp_path / "synthetic-token"
    token.write_text("synthetic-value")
    token.chmod(0o600)
    trailer = b"grpc-status: 16\r\ngrpc-message: SYNTHETIC-SECRET\r\n"
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: io.BytesIO(
        b"\x80" + len(trailer).to_bytes(4, "big") + trailer))
    with pytest.raises(CD2Error) as caught:
        list(GrpcWeb("http://127.0.0.1:19798", token).stream("GetUploadFileList", {}, {}))
    assert caught.value.code == "CD2_AUTH_REJECTED"
    assert "SYNTHETIC-SECRET" not in str(caught.value)


@pytest.mark.parametrize("stage", ["idle", "connect", "partial_header", "partial_body", "unary"])
def test_only_push_timeout_between_frames_is_idle(tmp_path, monkeypatch, stage):
    token = tmp_path / "synthetic-token"
    token.write_text("synthetic-value")
    token.chmod(0o600)

    def reply(*args, **kwargs):
        if stage == "connect":
            raise TimeoutError("synthetic connect failure")
        prefix = {"partial_header": b"\x00\x00", "partial_body": b"\x00\x00\x00\x00\x02\x08"}.get(stage, b"")
        return IdleResponse(prefix)

    monkeypatch.setattr("urllib.request.urlopen", reply)
    client = GrpcWeb("http://127.0.0.1:19798", token)
    expected = CD2Error if stage == "idle" else TimeoutError
    with pytest.raises(expected) as caught:
        list(client.stream("GetUploadFileList" if stage == "unary" else "PushMessage", {}, {}))
    if stage == "idle":
        assert caught.value.code == "CD2_PUSH_IDLE_TIMEOUT"


def test_watch_checks_auth_once_and_reconnects_idle_stream_without_clearing_ready(tmp_path, monkeypatch, capsys):
    token = tmp_path / "synthetic-token"
    token.write_text("synthetic-value")
    token.chmod(0o600)
    client = CD2Status(GrpcWeb("http://127.0.0.1:19798", token))
    observations = spool_module.UploadObservations(client, tmp_path / "uploads.json")
    methods = []
    canary_payloads = []
    ready_at_connect = []

    class Stop(BaseException):
        pass

    def reply(request, **kwargs):
        method = request.full_url.rsplit("/", 1)[-1]
        methods.append(method)
        if method == "GetUploadFileList":
            canary_payloads.append(request.data[5:])
            return io.BytesIO(_success_frames())
        ready_at_connect.append(observations.ready.is_set())
        if len(ready_at_connect) == 3:
            raise Stop
        return IdleResponse()

    monkeypatch.setattr("urllib.request.urlopen", reply)
    monkeypatch.setattr(spool_module.time, "sleep", lambda seconds: pytest.fail("idle must reconnect immediately"))
    with pytest.raises(Stop):
        observations.watch()
    assert methods == ["GetUploadFileList", "PushMessage", "PushMessage", "PushMessage"]
    assert canary_payloads == [request_bytes({1: True, 4: ".recording-spool-auth-check"})]
    assert ready_at_connect == [False, True, True]
    assert observations.ready.is_set()
    assert observations.rows == {}
    assert not observations.path.exists()
    output = capsys.readouterr()
    assert "CD2_AUTH_CHECK_OK" in output.out
    assert output.out.count("CD2_PUSH_IDLE code=CD2_PUSH_IDLE_TIMEOUT") == 2
    assert "CD2_PUSH_RETRY" not in output.out
    assert "SYNTHETIC-REMOTE-DETAIL" not in output.out + output.err


def test_watch_real_errors_back_off_and_idle_resets_delay_without_new_uploads(tmp_path, monkeypatch, capsys):
    class Stop(BaseException):
        pass

    class Client:
        checks = 0

        def check_auth(self):
            self.checks += 1

        def push_uploads(self, *, on_open):
            on_open()
            outcome = outcomes.pop(0)
            raise outcome
            yield  # retain the ordinary generator interface

    rejected = CD2Error("SYNTHETIC-SECRET")
    rejected.code = "CD2_AUTH_REJECTED"
    # The baseline producer represented idle as plain TimeoutError. Keeping
    # that fallback lets this same ordinary-path check run on the old tree.
    idle = getattr(cd2_module, "CD2IdleTimeout", TimeoutError)()
    outcomes = [TimeoutError("SYNTHETIC-SECRET"), rejected,
                idle, TimeoutError("SYNTHETIC-SECRET"), Stop()]
    client = Client()
    observations = spool_module.UploadObservations(client, tmp_path / "uploads.json")
    sleeps = []
    monkeypatch.setattr(spool_module.time, "sleep", lambda seconds: sleeps.append((seconds, observations.ready.is_set())))
    with pytest.raises(Stop):
        observations.watch()
    assert client.checks == 1
    assert sleeps == [(5, False), (10, False), (5, False)]
    assert observations.rows == {}
    output = capsys.readouterr()
    assert "CD2_AUTH_REJECTED" in output.out
    assert "CD2_TIMEOUT" in output.out
    assert "SYNTHETIC-SECRET" not in output.out + output.err


def test_historical_115_ledger_is_read_only_and_conflicting_identity_is_rejected(tmp_path):
    current_path = tmp_path / "oci3-local-first/adapter-state.json"
    old_path = tmp_path / "oci3-115open/adapter-state.json"
    old = {"schema_version": "bililive-recorder-adapter-state.v1",
           "webhook_files": {RELATIVE: {"status": "CLOSED"}},
           "finalized": {RELATIVE: {"target_sha256": "a" * 64}}, "source_dispositions": {}}
    current = {"schema_version": old["schema_version"], "webhook_files": {},
               "finalized": {}, "source_dispositions": {}}
    identity.atomic_json(old_path, old)
    identity.atomic_json(current_path, current)
    before = old_path.read_bytes()
    merged = identity.read_consumer_state(current_path)
    assert merged["finalized"][RELATIVE] == old["finalized"][RELATIVE]
    assert old_path.read_bytes() == before
    assert identity.read_json(current_path)["finalized"] == {}
    current["finalized"][RELATIVE] = {"target_sha256": "b" * 64}
    identity.atomic_json(current_path, current)
    with pytest.raises(identity.ArchiveError, match="identity overlaps"):
        identity.read_consumer_state(current_path)


def test_disposition_bound_evidence_is_archived_but_kept_local(recording):
    mover, _, state = recording
    # The existing adapter validator remains the authority for this row. The
    # mover must never invalidate its physical evidence by deleting a successor.
    state["source_dispositions"] = {"2026-10-24/22966160_20261024-19-59-59.flv": {
        "session": {"successor_relative_path": RELATIVE}}}
    identity.atomic_json(mover.state_path, state)
    mover.tick()
    row = mover.archive["segments"][RELATIVE]
    assert identity.verified_segment(state, mover.archive, RELATIVE)
    assert row["retained_reason"] == "ADAPTER_DISPOSITION_PHYSICAL_EVIDENCE"
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert identity.retained_validation_source(RELATIVE, mover.archive, spool=mover.spool) == mover.spool / RELATIVE
    (mover.spool / RELATIVE).write_bytes(b"changed evidence")
    with pytest.raises(identity.ArchiveError, match="evidence changed"):
        identity.retained_validation_source(RELATIVE, mover.archive, spool=mover.spool)


def test_cloud_object_identity_change_defers_eviction(recording):
    mover, client, state = recording
    row = mover.prepare(state, RELATIVE)
    item = row["files"][RELATIVE]
    mover.copy_file(RELATIVE, item)
    mover.verify_file(item)
    refresh = client.refresh
    client.refresh = lambda path: {**refresh(path), "id": "replacement-object"}
    with pytest.raises(identity.ArchiveError, match="identity changed"):
        mover.verify_file(item)
    assert (mover.spool / RELATIVE).exists()


def test_empty_jsonl_uses_proto3_zero_size_without_relaxing_finished_gate():
    row = CD2Status._upload_defaults({"key": "zero-byte-upload"})
    assert row["size"] == 0
    assert row["statusEnum"] == 0
    assert not identity.proof_valid({"upload": row}, path="/x", size=0)


def _spool_disk(monkeypatch, available_gib):
    """The spool disk has this much free room (the fixture's 64 GiB is above the 16 GiB guard line)."""
    room = {"available_bytes": int(available_gib * 1024**3), "total_bytes": 146 * 1024**3}
    monkeypatch.setattr(spool_module, "capacity", lambda path: room)
    return room


def test_local_copy_does_not_wait_for_123_but_123_is_still_made_from_115(recording, monkeypatch):
    """the channel's request.

    The wait for 123 ends here because the disk is below the guard line (15 GiB < 16 GiB); the copy itself still
    runs (it needs 8 GiB + the file)."""
    mover, client, state = recording
    _spool_disk(monkeypatch, 15)
    client.backup_mode = "queued"
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    # 115 holds the segment and the lane needs nothing: the host's copy is gone, 123 still owed.
    assert identity.verified_segment(state, mover.archive, RELATIVE)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert all(item["deleted"] for item in row["files"].values())
    for name, item in row["files"].items():
        assert item["backup_123"]["state"] == "PENDING"
        assert item["backup_123"]["reason"] == "CD2 has not reported this file Finished"
        assert item["backup_123"]["waived_because"] == "SPOOL_DISK_LOW"
    assert not any(mover.backup_proven(name, item) for name, item in row["files"].items())
    assert "reason" not in row and "error" not in row          # the segment is done; 123 is the file's own debt
    # While 123 is still uploading, a retry does not re-read the 115 copies.
    client.refresh_calls.clear()
    mover.tick(now=10)
    assert not any(path.startswith("/115open/") for path in client.refresh_calls)
    client.backup_mode = "complete"
    for now in range(100, 100 + 20 * len(row["files"]), 10):
        mover.tick(now=now)
    assert all(mover.backup_proven(name, item) for name, item in row["files"].items())
    assert not any("backup_123" in item for item in row["files"].values())
    assert [e["event"] for e in _events(mover)].count("BACKUP_123_COMPLETED") == len(row["files"])


def test_123_waits_until_115_holds_every_copied_segment(recording):
    """the channel's request— the two uploads do not share the uplink."""
    mover, client, state = recording
    backup_files = lambda: [p for p in mover.backup_root.rglob("*") if p.is_file()]
    client.mode = "queued"                       # 115 still uploading
    mover.tick(now=0)
    assert not backup_files()
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    client.mode = "complete"
    mover.tick(now=1000)
    row = mover.archive["segments"][RELATIVE]
    assert len(backup_files()) == len(identity.artifact_paths(RELATIVE))
    assert all(mover.backup_proven(name, item) for name, item in row["files"].items())
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_123_of_an_earlier_segment_waits_for_a_later_segments_115(recording):
    mover, client, state = recording
    later = RELATIVE.replace("20-00-00", "20-30-00")
    for name in identity.artifact_paths(later):
        (mover.spool / name).write_bytes(("sealed bytes for " + name).encode())
    source = mover.spool / later
    state["webhook_files"][later] = {"status": "CLOSED", "file_size": source.stat().st_size}
    state["finalized"][later] = {**state["finalized"][RELATIVE], "source_size": source.stat().st_size,
                                 "source_mtime_ns": source.stat().st_mtime_ns,
                                 "target_sha256": identity.sha256_file(source.with_suffix(".mp4")),
                                 "target": "/adapter/Videos/22966160/" + later[:-4] + ".mp4"}
    identity.atomic_json(mover.state_path, state)
    on_115 = {identity.cloud_path(name, archive_root=mover.archive_root, mount=mover.mount)
              for name in identity.artifact_paths(later)}
    on_123 = lambda: sorted(p.name for p in mover.backup_root.rglob("*") if p.is_file())
    client.hidden |= on_115                      # the later segment's 115 upload is not finished
    for now in (0, 1000):
        mover.tick(now=now)
        assert mover.archive["segments"][RELATIVE]["phase"] == "verified"
        assert mover.archive["segments"][later]["phase"] != "verified"
        assert on_123() == []
    client.hidden -= on_115
    for now in range(2000, 2000 + 12 * 1000, 1000):     # the earlier segment's 123 copies follow one at a time
        mover.tick(now=now)
    assert len(on_123()) == 2 * len(identity.artifact_paths(RELATIVE))
    assert not any("backup_123" in item for relative in (RELATIVE, later)
                   for item in mover.archive["segments"][relative]["files"].values())
    assert not any((mover.spool / name).exists()
                   for relative in (RELATIVE, later) for name in identity.artifact_paths(relative))


def test_row_verified_before_backup_existed_gets_backup_then_evicts(recording):
    mover, client, state = recording
    single = spool_module.Mover(spool=mover.spool, archive_root=mover.archive_root,
                                state_path=mover.state_path, archive_path=mover.archive_path,
                                client=client, observations=mover.observations, mount=mover.mount)
    state["source_dispositions"] = {"2026-10-24/22966160_20261024-19-59-59.flv": {
        "session": {"successor_relative_path": RELATIVE}}}
    identity.atomic_json(mover.state_path, state)
    single.tick(now=0)  # the deployed 115-only mover: verified, kept as evidence
    row = single.archive["segments"][RELATIVE]
    assert row["retained_reason"] == "ADAPTER_DISPOSITION_PHYSICAL_EVIDENCE"
    assert all("backup" not in item for item in row["files"].values())
    upgraded = spool_module.Mover(spool=mover.spool, archive_root=mover.archive_root,
                                  state_path=mover.state_path, archive_path=mover.archive_path,
                                  client=client, observations=mover.observations, mount=mover.mount,
                                  backup_root=mover.backup_root)
    upgraded.tick(now=10)
    row = upgraded.archive["segments"][RELATIVE]
    assert all(upgraded.backup_proven(name, item) for name, item in row["files"].items())
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_retained_evidence_is_not_reread_once_both_copies_are_proven(recording):
    mover, client, state = recording
    state["source_dispositions"] = {"2026-10-24/22966160_20261024-19-59-59.flv": {
        "session": {"successor_relative_path": RELATIVE}}}
    identity.atomic_json(mover.state_path, state)
    mover.tick(now=0)
    assert mover.archive["segments"][RELATIVE]["retained_reason"]
    client.refresh_calls.clear()
    reads = []
    original = identity.sha256_file
    identity_sha = lambda path: reads.append(path) or original(path)
    spool_module.identity.sha256_file = identity_sha
    try:
        for second in (5, 10, 15):
            mover.tick(now=second)
    finally:
        spool_module.identity.sha256_file = original
    assert client.refresh_calls == [] and reads == []
    # Once the disposition no longer references it, normal eviction resumes.
    state["source_dispositions"] = {}
    identity.atomic_json(mover.state_path, state)
    mover.tick(now=20)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_a_pass_over_a_settled_segment_rewrites_the_ledger_once_not_once_per_segment(recording):
    mover, _client, _state = recording
    mover.tick(now=0)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    saves, real = [], mover.save
    mover.save = lambda: saves.append(1) or real()
    mover.tick(now=5)
    assert saves == [1]                 # the heartbeat only: the settled row has nothing to write


def _lane(mover, tmp_path, copied, source="spool"):
    """The clip lane's copy of the room; ``copied`` names the artifacts it already holds."""
    lane = tmp_path / "lane"
    day = lane / Path(RELATIVE).parent
    day.mkdir(parents=True)
    (day / ".source").write_text(source + "\n", encoding="utf-8")
    for name in copied:
        (lane / name).write_bytes((mover.spool / name).read_bytes())
    mover.lane_root = lane
    return lane


def test_eviction_hands_what_the_lane_lacks_to_it_so_the_host_keeps_one_copy(recording, tmp_path):



    mover, client, state = recording
    clip_files = [name for name in identity.artifact_paths(RELATIVE) if name.endswith((".flv", ".xml"))]
    lane = _lane(mover, tmp_path, clip_files[:1])
    originals = {name: (mover.spool / name).read_bytes() for name in clip_files}
    inodes = {name: (mover.spool / name).stat().st_ino for name in clip_files}
    mover.tick(now=0)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    for name in clip_files:
        assert (lane / name).read_bytes() == originals[name]
        assert (lane / name).stat().st_ino == inodes[name]       # linked, not copied
        assert (lane / name).stat().st_nlink == 1 and (lane / name).stat().st_mode & 0o777 == 0o644
    events = mover.events.read_text(encoding="utf-8")
    assert events.count('"LOCAL_HANDED_TO_LANE"') == len(clip_files)
    assert events.count('"LANE_LINKED"') == len(clip_files)
    assert all(item["deleted"] for item in mover.archive["segments"][RELATIVE]["files"].values())


def test_the_lane_guard_yields_to_a_lane_day_from_another_source(recording, tmp_path):
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [], source="n100")
    mover.tick(now=0)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert not any((lane / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_the_lane_guard_yields_to_a_day_the_lane_does_not_copy(recording, tmp_path):
    mover, client, state = recording
    mover.lane_root = tmp_path / "lane"          # older than the days the copy looks at: no day directory
    for newer in ("2026-10-25", "2026-10-26"):
        (mover.spool / newer).mkdir()
    mover.tick(now=0)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def _cloud(mover, name, root=None):
    return identity.cloud_path(name, archive_root=root or mover.archive_root, mount=mover.mount)


def test_missed_finished_is_uploaded_again_and_only_a_fresh_finished_evicts(recording, monkeypatch):
    mover, client, state = recording
    xml = RELATIVE[:-4] + ".xml"
    client.hidden.add(_cloud(mover, xml))
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    # The rest of the group is proven although the XML is not.
    assert {name for name, item in row["files"].items() if item.get("proof")} == (
        set(identity.artifact_paths(RELATIVE)) - {xml})
    assert row["reason"] == "CD2 has not reported this file Finished"
    target = mover.archive_root / identity.ROOM / xml
    mover.tick(now=1000)
    assert target.exists() and "reuploads" not in row["files"][xml]  # within the grace period
    monkeypatch.setattr(spool_module, "REUPLOAD_GRACE_SECONDS", 0)
    mover.tick(now=2000)
    item = row["files"][xml]
    assert row["reason"] == "CD2 has no record of this upload; uploading again"
    assert not target.exists()
    assert not item.get("copy_complete") and not item.get("destination_created")
    assert [attempt["reason"] for attempt in item["reuploads"]] == ["CD2_NO_UPLOAD_RECORD"]
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    events = [json.loads(line)["event"] for line in mover.events.read_text().splitlines()]
    assert events == ["CLOUD_REUPLOAD_AUTHORIZED", "CLOUD_COPY_RESET"]
    client.hidden.clear()
    mover.tick(now=3000)
    assert item["copy_started_at_epoch"] > item["reuploads"][0]["requested_at_epoch"]
    assert identity.proof_valid(item["proof"], path=item["cloud_path"], size=item["size"])
    assert identity.verified_segment(state, mover.archive, RELATIVE)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert target.read_bytes() == ("sealed bytes for " + xml).encode()


def test_a_stalled_backup_upload_is_uploaded_again_from_115_without_touching_it(recording, monkeypatch):
    mover, client, state = recording
    mp4 = RELATIVE[:-4] + ".mp4"
    stuck = _cloud(mover, mp4, mover.backup_root)
    client.stuck.add(stuck)
    _spool_disk(monkeypatch, 15)                    # below the guard line: the host's copy does not wait for 123
    mover.tick(now=0)
    # 115 holds the segment, so the host's copy is gone and 123's mp4 is owed from the 115 original.
    row = mover.archive["segments"][RELATIVE]
    item = row["files"][mp4]
    place = item["backup"]
    assert item["deleted"] and item["backup_123"]["state"] == "PENDING"
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    mover.tick(now=1000)
    assert "reuploads" not in place  # still moving within the stall window
    assert mover.observations.get(stuck)["statusEnum"] == 3
    proof_115 = item["proof"]
    monkeypatch.setattr(spool_module, "UPLOAD_STALL_SECONDS", 0)
    mover.tick(now=2000)
    assert item["backup_123"]["reason"] == "CD2 upload stalled; uploading again"
    assert [attempt["reason"] for attempt in place["reuploads"]] == ["CD2_UPLOAD_STALLED"]
    assert not (mover.backup_root / identity.ROOM / mp4).exists()
    assert item["proof"] == proof_115 and (mover.archive_root / identity.ROOM / mp4).exists()
    client.stuck.clear()
    for now in (3000, 4000, 5000):
        mover.tick(now=now)
    assert mover.backup_proven(mp4, item) and "backup_123" not in item
    assert (mover.backup_root / identity.ROOM / mp4).read_bytes() == ("sealed bytes for " + mp4).encode()


def test_no_reupload_once_the_local_preimage_changed(recording, monkeypatch):
    mover, client, _ = recording
    xml = RELATIVE[:-4] + ".xml"
    client.hidden.add(_cloud(mover, xml))
    mover.tick(now=0)
    (mover.spool / xml).write_bytes(b"rewritten after sealing")
    monkeypatch.setattr(spool_module, "REUPLOAD_GRACE_SECONDS", 0)
    mover.tick(now=1000)
    row = mover.archive["segments"][RELATIVE]
    assert row["reason"] == "local preimage changed; cloud copy not uploaded again"
    assert (mover.archive_root / identity.ROOM / xml).exists()
    assert (mover.spool / xml).exists()


def test_reupload_attempts_are_bounded_and_keep_local(recording, monkeypatch):
    mover, client, _ = recording
    xml = RELATIVE[:-4] + ".xml"
    client.hidden.add(_cloud(mover, xml))
    monkeypatch.setattr(spool_module, "REUPLOAD_GRACE_SECONDS", 0)
    monkeypatch.setattr(spool_module, "REUPLOAD_ATTEMPTS", 1)
    for now in (0, 1000, 2000, 3000):
        mover.tick(now=now)
    row = mover.archive["segments"][RELATIVE]
    assert row["reason"] == "CD2 re-upload attempts exhausted; local copy kept"
    assert len(row["files"][xml]["reuploads"]) == 1
    assert (mover.archive_root / identity.ROOM / xml).exists()  # the second, own copy
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))


def test_a_proven_copy_is_never_uploaded_again(recording, monkeypatch):
    mover, client, _ = recording
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    item = row["files"][RELATIVE]
    with pytest.raises(identity.ArchiveError, match="proven cloud copy"):
        mover.reupload(item, item, reason="CD2_NO_UPLOAD_RECORD", upload={})


def test_upload_progress_time_moves_only_when_the_task_changes(tmp_path, monkeypatch):
    client = FakeCD2(tmp_path / "m" / "115open" / "x")
    observations = spool_module.UploadObservations(client, tmp_path / "uploads.json")
    path = identity.cloud_path(RELATIVE)
    clock = iter([100.0, 200.0, 300.0])
    monkeypatch.setattr(spool_module.time, "time", lambda: next(clock))
    row = {"key": "k", "destPath": path, "statusEnum": 3, "transferedBytes": 1}
    observations.note(row)
    observations.note(dict(row))
    assert observations.get(path)["progress_at_epoch"] == 100.0
    assert observations.get(path)["observed_at_epoch"] == 200.0
    observations.note({**row, "transferedBytes": 2})
    assert observations.get(path)["progress_at_epoch"] == 300.0


def _events(mover):
    return [json.loads(line) for line in mover.events.read_text(encoding="utf-8").splitlines()]


def test_evict_refuses_a_file_outside_the_segment(recording):
    mover, client, state = recording
    client.stuck.add(_cloud(mover, RELATIVE, mover.backup_root))
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    with pytest.raises(identity.ArchiveError, match="outside the segment"):
        mover.evict(RELATIVE, row, ["2026-10-24/22966160_20261024-21-00-00.mp4"])


def test_nothing_leaves_while_115_lacks_any_file_of_the_segment(recording):
    """Per-file eviction starts only once 115 holds the group: until then the adapter reads it."""
    mover, client, state = recording
    client.hidden.add(_cloud(mover, RELATIVE))
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    assert row["phase"] == "pending" and not mover.events.exists()
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    with pytest.raises(identity.ArchiveError, match="identity changed before eviction"):
        mover.evict(RELATIVE, row, [RELATIVE[:-4] + ".mp4"])


def test_what_frees_the_disk_leaves_before_what_the_lane_takes_over(recording, tmp_path):
    mover, client, state = recording
    _lane(mover, tmp_path, [])
    mover.tick(now=0)
    order = [(event["event"], Path(event["path"]).suffix) for event in _events(mover)
             if event["event"] in ("LOCAL_DELETED", "LOCAL_HANDED_TO_LANE")]
    assert [kind for kind, _ in order] == ["LOCAL_DELETED"] * 3 + ["LOCAL_HANDED_TO_LANE"] * 2
    assert {suffix for _, suffix in order[3:]} == {".flv", ".xml"}


def test_a_file_that_already_left_must_not_reappear_while_the_rest_waits(recording, tmp_path):
    mover, client, state = recording
    mp4 = RELATIVE[:-4] + ".mp4"
    mover.lane_root = tmp_path / "lane"                # the lane has not made its day yet: nothing leaves
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    mover.lane_root = None
    mover.evict(RELATIVE, row, [mp4])                  # one file left (a crash or a manual pass), the rest wait
    (mover.spool / mp4).write_bytes(b"came back")
    mover.tick(now=1000)
    assert row["reason"] == "deleted recording path reappeared"
    assert (mover.spool / RELATIVE).exists() and (mover.spool / mp4).read_bytes() == b"came back"


STUB = "2026-10-24/22966160_20261024-19-59-57.flv"


def _with_piece_before(mover, state, **evidence):
    """A closed piece recorded right before RELATIVE (a reconnect stub is one): the adapter has not settled it."""
    state["webhook_files"][STUB] = {"status": "CLOSED", "file_size": 118421, "session_id": "one", **evidence}
    state["webhook_files"][RELATIVE]["session_id"] = "one"
    identity.atomic_json(mover.state_path, state)


def test_a_piece_stays_until_the_one_before_it_is_settled(recording):
    """, the first piece left before the stream ended; its stub could never be classified."""
    mover, client, state = recording
    _with_piece_before(mover, state)
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    assert identity.verified_segment(state, mover.archive, RELATIVE)
    assert all(mover.backup_proven(name, item) for name, item in row["files"].items())
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert row["waiting_for"] == STUB and "error" not in row and not mover.events.exists()
    with pytest.raises(identity.ArchiveError, match="not settled"):
        mover.evict(RELATIVE, row)
    # Waiting costs nothing: no retry timer and no re-read of the archived copies.
    client.refresh_calls.clear()
    mover.tick(now=5)
    assert not client.refresh_calls and "next_attempt_epoch" not in row
    # The adapter settles the stub at the end of the stream (here: gives it a disposition): the piece may go.
    state["source_dispositions"][STUB] = {"status": "IGNORED_CONNECTION_STUB"}
    identity.atomic_json(mover.state_path, state)
    mover.tick(now=10)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert "waiting_for" not in row


@pytest.mark.parametrize("settled", ["finalized", "other_session", "still_open"])
def test_a_settled_or_unrelated_piece_before_does_not_hold_the_next_one(recording, settled):
    mover, client, state = recording
    _with_piece_before(mover, state)
    if settled == "finalized":
        state["finalized"][STUB] = {"finalized_at": "2026-10-24T20:00:00Z"}
    elif settled == "other_session":
        state["webhook_files"][STUB]["session_id"] = "another"
    else:
        state["webhook_files"][STUB]["status"] = "OPEN"
    identity.atomic_json(mover.state_path, state)
    assert identity.predecessor_awaiting_disposition(state, RELATIVE) is None
    assert identity.predecessor_awaiting_disposition(state, STUB) is None      # nothing before the first piece


def test_a_piece_that_left_before_the_one_before_it_was_settled_comes_back(recording):
    """The two stubs of and their successors were gone, so they could never be classified."""
    mover, client, state = recording
    names = identity.artifact_paths(RELATIVE)
    originals = {name: (mover.spool / name).read_bytes() for name in names}
    stamps = {name: (mover.spool / name).stat().st_mtime_ns for name in names}
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    assert all(item["deleted"] for item in row["files"].values())
    _with_piece_before(mover, state)
    mover.tick(now=10)
    for name in names:                                     # the sealed bytes, under the sealed mtime, described by the row
        path, item = mover.spool / name, row["files"][name]
        assert path.read_bytes() == originals[name] and path.stat().st_mtime_ns == stamps[name]
        assert not item.get("deleted") and not item.get("delete_authorized")
        assert item["local_fingerprint"] == identity.fingerprint(path)
    assert row["brought_back_for"] == STUB and row["waiting_for"] == STUB and "error" not in row
    assert sum(event["event"] == "LOCAL_BROUGHT_BACK" for event in _events(mover)) == len(names)
    assert not list((mover.spool / "2026-10-24").glob(".*.back"))
    # Settled: the piece leaves again, the ordinary way.
    state["source_dispositions"][STUB] = {"status": "IGNORED_CONNECTION_STUB"}
    identity.atomic_json(mover.state_path, state)
    mover.tick(now=20)
    assert all(not (mover.spool / name).exists() for name in names) and "waiting_for" not in row


def test_a_piece_is_not_brought_back_from_a_copy_that_differs_or_without_room(recording, monkeypatch):
    mover, client, state = recording
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    _with_piece_before(mover, state)
    cloud = mover.archive_root / identity.ROOM / RELATIVE
    sealed = cloud.read_bytes()
    cloud.write_bytes(b"x" * len(sealed))                  # same size, other bytes
    mover.tick(now=10)
    assert row["reason"] == "the archived copy differs from the sealed SHA; nothing brought back"
    assert not (mover.spool / RELATIVE).exists() and not list((mover.spool / "2026-10-24").glob(".*.back"))
    cloud.write_bytes(sealed)
    monkeypatch.setattr(spool_module, "capacity", lambda path: {"available_bytes": 8 * 1024**3, "total_bytes": 146 * 1024**3})
    mover.tick(now=1000)
    assert row["reason"] == "no room to bring the piece back for the one before it"
    assert not (mover.spool / RELATIVE).exists()


# --- one copy on the host: the lane gets a hard link to the sealed bytes  ---------------------------------

LANE_CLIP_NAMES = (RELATIVE, RELATIVE[:-4] + ".xml")


def _stuck_123(mover, client):
    """The segment is still on the host: 115 has not reported it Finished yet (the host's name stays)."""
    client.mode = "queued"


def test_the_lane_gets_a_link_not_a_second_copy_while_the_segment_is_on_the_host(recording, tmp_path):
    # Old behavior: nothing linked; oci3_lane_spool_copy.sh copied 7.4 GB beside the spool (root disk 9.3 GB free).
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    _stuck_123(mover, client)
    mover.tick(now=0)
    for name in LANE_CLIP_NAMES:
        spooled, laned = (mover.spool / name).stat(), (lane / name).stat()
        assert spooled.st_ino == laned.st_ino and spooled.st_nlink == 2          # one inode, two names
        assert laned.st_mode & 0o777 == 0o644
        item = mover.archive["segments"][RELATIVE]["files"][name]
        assert item["lane_linked"] is True
        assert identity.local_placement_matches(mover.spool / name, item)       # fingerprint re-based with the link
        assert (lane / name).read_bytes() == (mover.spool / name).read_bytes()
    assert not list((lane / "2026-10-24").glob(".*.lanelink"))
    assert mover.events.read_text(encoding="utf-8").count('"LANE_LINKED"') == len(LANE_CLIP_NAMES)
    before = mover.events.read_text(encoding="utf-8")
    mover.tick(now=100)                                                         # nothing more to do, nothing redone
    assert mover.events.read_text(encoding="utf-8").count('"LANE_LINKED"') == len(LANE_CLIP_NAMES)
    assert before.count('"LANE_LINKED"') == len(LANE_CLIP_NAMES)


def test_eviction_of_a_linked_file_drops_only_the_spool_name(recording, tmp_path):
    # rename() of one hard link onto another does nothing, so the spool name must be unlinked explicitly.
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    _stuck_123(mover, client)
    mover.tick(now=0)
    inodes = {name: (lane / name).stat().st_ino for name in LANE_CLIP_NAMES}
    originals = {name: (lane / name).read_bytes() for name in LANE_CLIP_NAMES}
    client.mode = "complete"
    mover.tick(now=1000)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    for name in LANE_CLIP_NAMES:
        assert (lane / name).stat().st_ino == inodes[name] and (lane / name).stat().st_nlink == 1
        assert (lane / name).read_bytes() == originals[name]
    handed = {Path(event["path"]).name for event in _events(mover) if event["event"] == "LOCAL_HANDED_TO_LANE"}
    assert handed == {Path(name).name for name in LANE_CLIP_NAMES}
    assert all(item["deleted"] for item in mover.archive["segments"][RELATIVE]["files"].values())


def test_a_whole_copy_the_lane_already_holds_becomes_the_link_and_is_hashed_once(recording, tmp_path, monkeypatch):
    mover, client, state = recording
    lane = _lane(mover, tmp_path, list(LANE_CLIP_NAMES))        # the script's own full copies: other inodes
    stale = {name: (lane / name).stat().st_ino for name in LANE_CLIP_NAMES}
    assert all(stale[name] != (mover.spool / name).stat().st_ino for name in LANE_CLIP_NAMES)
    _stuck_123(mover, client)
    mover.tick(now=0)
    for name in LANE_CLIP_NAMES:
        assert (lane / name).stat().st_ino == (mover.spool / name).stat().st_ino
        assert (lane / name).stat().st_nlink == 2
    assert [event for event in _events(mover) if event["event"] == "LANE_LINKED"
            and event["replaced_copy"]]
    assert not list((lane / "2026-10-24").glob(".*.lanelink"))


def test_a_lane_copy_that_differs_is_not_replaced_and_not_rehashed_every_pass(recording, tmp_path, monkeypatch):
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    name = LANE_CLIP_NAMES[0]
    sealed = (mover.spool / name).read_bytes()
    (lane / name).write_bytes(bytes(value ^ 1 for value in sealed))              # same size, other bytes
    other = (lane / name).stat().st_ino
    _stuck_123(mover, client)
    hashed = []
    real = identity.sha256_file
    monkeypatch.setattr(identity, "sha256_file", lambda path: hashed.append(Path(path)) or real(path))
    mover.tick(now=0)
    mover.tick(now=10)
    mover.tick(now=20)
    assert (lane / name).stat().st_ino == other and (lane / name).read_bytes() != sealed
    assert not mover.archive["segments"][RELATIVE]["files"][name].get("lane_linked")
    assert hashed.count(lane / name) == 1                                         # the verdict is remembered
    client.mode = "complete"
    mover.tick(now=1000)                                                          # evicted: the lane keeps its one file
    assert not (mover.spool / name).exists() and (lane / name).stat().st_ino == other


def test_nothing_is_linked_across_file_systems(recording, tmp_path, monkeypatch):
    # The lane's script then copies, as before (`stat -c %d` differs); the mover leaves the inode alone.
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    monkeypatch.setattr(spool_module, "same_file_system", lambda a, b: False)
    _stuck_123(mover, client)
    mover.tick(now=0)
    for name in LANE_CLIP_NAMES:
        assert not (lane / name).exists() and (mover.spool / name).stat().st_nlink == 1
        assert "lane_linked" not in mover.archive["segments"][RELATIVE]["files"][name]
    assert '"LANE_LINKED"' not in (mover.events.read_text(encoding="utf-8") if mover.events.exists() else "")
    client.mode = "complete"
    mover.tick(now=1000)                                                          # eviction still renames it over
    assert all((lane / name).is_file() for name in LANE_CLIP_NAMES)


def test_bytes_a_disposition_binds_keep_their_inode(recording, tmp_path):
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    state["source_dispositions"] = {RELATIVE: {"status": "IGNORED_TRUNCATED_SOURCE"}}
    identity.atomic_json(mover.state_path, state)
    _stuck_123(mover, client)
    mover.tick(now=0)
    for name in LANE_CLIP_NAMES:
        assert not (lane / name).exists() and (mover.spool / name).stat().st_nlink == 1
        assert "lane_linked" not in mover.archive["segments"][RELATIVE]["files"][name]


def test_a_piece_whose_predecessor_is_unsettled_keeps_its_inode(recording, tmp_path):
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    _with_piece_before(mover, state)
    _stuck_123(mover, client)
    mover.tick(now=0)
    for name in LANE_CLIP_NAMES:
        assert not (lane / name).exists() and (mover.spool / name).stat().st_nlink == 1


def test_a_crash_between_link_and_rebase_is_finished_by_the_next_pass(recording, tmp_path):
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    name = LANE_CLIP_NAMES[0]
    leftover = lane / "2026-10-24" / ("." + Path(name).name + ".lanelink")
    mover.prepare(state, RELATIVE)                                # sealed and recorded, then the process died:
    os.link(mover.spool / name, leftover)                         # link() done, row not re-based, no rename
    _stuck_123(mover, client)
    mover.tick(now=0)
    item = mover.archive["segments"][RELATIVE]["files"][name]
    assert not leftover.exists() and item["lane_linked"] is True
    assert (lane / name).stat().st_ino == (mover.spool / name).stat().st_ino
    assert identity.local_placement_matches(mover.spool / name, item)


def test_the_lane_dropping_its_name_does_not_strand_the_upload(recording, tmp_path):
    # The lane removes a day's recordings when it is done; the spool file's ctime/link count change must not
    # make the mover think the source changed while 123 is still refusing.
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    _stuck_123(mover, client)
    mover.tick(now=0)
    for name in LANE_CLIP_NAMES:
        (lane / name).unlink()
    assert (mover.spool / LANE_CLIP_NAMES[0]).stat().st_nlink == 1
    client.mode = "complete"
    mover.tick(now=1000)
    row = mover.archive["segments"][RELATIVE]
    assert "error" not in row and all(item["deleted"] for item in row["files"].values())
    assert all((lane / name).is_file() for name in LANE_CLIP_NAMES)               # the file went back over by rename


# --- the host's copy leaves on 115 and the lane alone; 123 is made from 115 later  -----------------------

def _window(mover, *, hours=1.0):
    """123's provider refuses uploads for ``hours`` (the archive's provider_refusal ledger, as provider_refusal writes it)."""
    now = time.time()
    mover.archive["provider_refusal"] = {"backup": {
        "code": "5120", "text": "account abnormal", "refused_at_epoch": now - 60,
        "hold_until_epoch": now + hours * 3600, "strikes": 1, "keys": []}}
    return mover.archive["provider_refusal"]["backup"]


def _end_window(record):
    record["hold_until_epoch"] = time.time() - 1


def _in_123(mover):
    return sorted(p.name for p in mover.backup_root.rglob("*") if p.is_file())


def test_the_host_hands_over_while_123_refuses_and_123_is_made_from_115_after_the_window(recording, tmp_path):
    # Old behavior: eviction waited for 123's Finished, so a refusal window kept every sealed byte on the root disk.
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    record = _window(mover)
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    names = identity.artifact_paths(RELATIVE)
    assert all(not (mover.spool / name).exists() for name in names)               # nothing waits for 123
    assert all(item["deleted"] for item in row["files"].values())
    assert all((lane / name).is_file() for name in LANE_CLIP_NAMES)                 # the lane has the very bytes
    assert all(item["backup_123"]["state"] == "PENDING" and "code 5120" in item["backup_123"]["reason"]
               for item in row["files"].values())                                  # the row says what is owed and why
    assert _in_123(mover) == []                                                     # inside the window: nothing to CD2
    for now in (10, 20, 30):
        mover.tick(now=now)
    assert _in_123(mover) == []
    _end_window(record)
    record["recovered_at_epoch"] = time.time()
    for now in range(100, 100 + 20 * len(names), 10):
        mover.tick(now=now)
    assert len(_in_123(mover)) == len(names)
    for name in names:                                                              # made from the 115 original
        assert (mover.backup_root / identity.ROOM / name).read_bytes() == (mover.archive_root / identity.ROOM / name).read_bytes()
        assert mover.backup_proven(name, row["files"][name]) and "backup_123" not in row["files"][name]
    assert [event["event"] for event in _events(mover)].count("BACKUP_123_COMPLETED") == len(names)
    assert not any(mover.spool.rglob("*.flv"))                                      # and nothing was staged on the host


def test_the_host_waits_for_123_while_123_is_available_and_the_disk_has_room(recording, tmp_path, capsys):
    """Old (TASK-3): 115 + lane were enough, so every file left before 123 and was fetched back from 115 (egress twice)."""
    mover, client, state = recording
    lane = _lane(mover, tmp_path, [])
    client.backup_mode = "queued"                                                   # 123 is up, just not Finished yet
    for now in (0, 10, 20):
        mover.tick(now=now)
    row = mover.archive["segments"][RELATIVE]
    names = identity.artifact_paths(RELATIVE)
    assert identity.verified_segment(state, mover.archive, RELATIVE)               # 115 holds all of it
    assert all((mover.spool / name).exists() for name in names)                    # but the host keeps it for 123
    assert not any("backup_123" in item or item.get("deleted") for item in row["files"].values())
    assert len(_in_123(mover)) == len(names)                                       # 123 is made from the host's bytes
    assert "BACKUP_NOT_AWAITED" not in capsys.readouterr().out
    assert "BACKUP_NOT_AWAITED" not in [event["event"] for event in _events(mover)]
    client.backup_mode = "complete"                                                # 123 reports Finished: all leave, owing nothing
    for now in (100, 110, 120):
        mover.tick(now=now)
    assert all(not (mover.spool / name).exists() for name in names)
    assert not any("backup_123" in item for item in row["files"].values())
    assert all((lane / name).is_file() for name in LANE_CLIP_NAMES)


def test_the_host_stops_waiting_for_123_in_its_refusal_window_and_says_so_once_per_file(recording, tmp_path, capsys):
    """(a) The single judgment is provider_refusal.Ledger.blocked."""
    mover, client, state = recording
    _lane(mover, tmp_path, [])
    _window(mover)
    for now in (0, 10, 20):
        mover.tick(now=now)
    row = mover.archive["segments"][RELATIVE]
    names = identity.artifact_paths(RELATIVE)
    assert all(not (mover.spool / name).exists() for name in names)
    assert all(item["backup_123"]["waived_because"] == "PROVIDER_REFUSAL_WINDOW" for item in row["files"].values())
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("BACKUP_NOT_AWAITED")]
    assert len(lines) == len(names) and all("reason=PROVIDER_REFUSAL_WINDOW" in line for line in lines)
    events = [event for event in _events(mover) if event["event"] == "BACKUP_NOT_AWAITED"]
    assert len(events) == len(names) and {event["reason"] for event in events} == {"PROVIDER_REFUSAL_WINDOW"}


def test_the_host_stops_waiting_for_a_123_copy_that_used_all_its_stall_retries(recording, tmp_path, monkeypatch, capsys):
    """(b) The same count copy_on_its_way and reupload() use: REUPLOAD_ATTEMPTS."""
    mover, client, state = recording
    _lane(mover, tmp_path, [])
    mp4 = RELATIVE[:-4] + ".mp4"
    client.stuck.add(_cloud(mover, mp4, mover.backup_root))
    monkeypatch.setattr(spool_module, "UPLOAD_STALL_SECONDS", 0)
    monkeypatch.setattr(spool_module, "REUPLOAD_ATTEMPTS", 2)
    mover.tick(now=0)                                                              # first stall: uploaded again, one try left
    item = mover.archive["segments"][RELATIVE]["files"][mp4]
    assert len(item["backup"]["reuploads"]) == 1 and (mover.spool / mp4).exists()
    assert "backup_123" not in item
    mover.tick(now=1000)                                                           # second: all tries used
    assert len(item["backup"]["reuploads"]) == 2
    assert not (mover.spool / mp4).exists() and item["deleted"]
    assert item["backup_123"]["waived_because"] == "STALL_RETRIES_EXHAUSTED"
    assert "BACKUP_NOT_AWAITED path=" in capsys.readouterr().out
    other = mover.archive["segments"][RELATIVE]["files"][RELATIVE]
    assert other["deleted"] and "backup_123" not in other                          # 123 proved the others: they owe nothing


def test_the_host_stops_waiting_for_123_when_the_spool_disk_is_below_the_guard_line(recording, tmp_path, monkeypatch):
    """(c) The line is disk_guard's own number: moving it moves this."""
    mover, client, state = recording
    _lane(mover, tmp_path, [])
    client.backup_mode = "queued"
    names = identity.artifact_paths(RELATIVE)
    _spool_disk(monkeypatch, 20)                                                   # above the 16 GiB line
    mover.tick(now=0)
    assert all((mover.spool / name).exists() for name in names)
    monkeypatch.setattr(spool_module, "DISK_GUARD_MINIMUM", 32 * 1024**3)          # the same 20 GiB is now below the line
    mover.tick(now=100)
    row = mover.archive["segments"][RELATIVE]
    assert all(not (mover.spool / name).exists() for name in names)
    assert all(item["backup_123"]["waived_because"] == "SPOOL_DISK_LOW" for item in row["files"].values())
    monkeypatch.setattr(spool_module, "DISK_GUARD_MINIMUM", 1 * 1024**3)           # and the line moves down again
    assert mover.backup_wait_waived(RELATIVE, row["files"][RELATIVE]) is None


def test_evict_itself_refuses_a_file_123_still_holds_back(recording):
    """Not only tick's choice: whoever calls evict gets the same answer (one definition, may_leave)."""
    mover, client, state = recording
    client.stuck.add(_cloud(mover, RELATIVE, mover.backup_root))
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    with pytest.raises(identity.ArchiveError, match="not verified and not waived"):
        mover.evict(RELATIVE, row, [RELATIVE])
    assert (mover.spool / RELATIVE).exists() and "backup_123" not in row["files"][RELATIVE]


def test_the_guard_warning_and_the_wait_for_123_share_one_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(spool_module, "capacity", lambda path: {"available_bytes": 20 * 1024**3, "total_bytes": 146 * 1024**3})
    monkeypatch.setattr(spool_module, "DISK_GUARD_MINIMUM", 32 * 1024**3)
    assert spool_module.disk_guard(tmp_path)["event"] == "RECORDING_SPOOL_LOW_SPACE"
    capsys.readouterr()
    monkeypatch.setattr(spool_module, "DISK_GUARD_MINIMUM", 16 * 1024**3)
    assert spool_module.disk_guard(tmp_path)["event"] == "RECORDING_SPOOL_CAPACITY_OK"


def test_the_host_keeps_a_file_until_115_holds_it(recording, tmp_path):
    mover, client, state = recording
    _lane(mover, tmp_path, [])
    client.mode = "queued"                                                          # 115 has not reported Finished
    _window(mover)
    mover.tick(now=0)
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert not any("backup_123" in item for item in mover.archive["segments"][RELATIVE]["files"].values())


def test_the_host_keeps_a_file_the_lane_has_not_taken_yet(recording, tmp_path):
    # The lane makes its day directory when it first sees the day; a segment handed over before that would leave
    # the lane without it (the channel's request).
    mover, client, state = recording
    mover.lane_root = tmp_path / "lane"
    _window(mover)
    mover.tick(now=0)
    row = mover.archive["segments"][RELATIVE]
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert "has not taken this day" in row["reason"]
    assert not any("backup_123" in item for item in row["files"].values())
    (mover.lane_root / "2026-10-24").mkdir(parents=True)                           # the lane claims the day
    mover.tick(now=1000)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    assert all((mover.lane_root / name).is_file() for name in LANE_CLIP_NAMES)


def test_123_is_made_one_file_at_a_time_and_only_with_room(recording, tmp_path, monkeypatch):
    mover, client, state = recording
    names = identity.artifact_paths(RELATIVE)
    record = _window(mover)
    mover.tick(now=0)
    assert _in_123(mover) == []
    _end_window(record)
    record["recovered_at_epoch"] = time.time()
    client.backup_mode = "queued"                                                   # CD2 keeps each upload a while
    room = {"available_bytes": 8 * 1024**3 + 1, "total_bytes": 146 * 1024**3}      # the file does not fit with 8 GiB free
    monkeypatch.setattr(spool_module, "capacity", lambda path: room)
    for now in (100, 200, 300):
        mover.tick(now=now)
    assert _in_123(mover) == []
    reasons = [item["backup_123"]["reason"] for item in mover.archive["segments"][RELATIVE]["files"].values()]
    assert "copy would leave less than 8 GiB for local recording" in reasons
    room["available_bytes"] = 64 * 1024**3
    mover.tick(now=1000)
    assert len(_in_123(mover)) == 1                                                 # one file, though five are owed
    for now in (1010, 1020, 1030):
        mover.tick(now=now)
    assert len(_in_123(mover)) == 1                                                 # the next waits for CD2's Finished
    client.backup_mode = "complete"
    for now in range(2000, 2000 + 20 * len(names), 10):
        mover.tick(now=now)
    assert len(_in_123(mover)) == len(names)
    assert not any("backup_123" in item for item in mover.archive["segments"][RELATIVE]["files"].values())


def test_123_is_not_made_while_115_still_has_a_segment_in_flight(recording, monkeypatch):
    mover, client, state = recording
    later = RELATIVE.replace("20-00-00", "20-30-00")
    for name in identity.artifact_paths(later):
        (mover.spool / name).write_bytes(("sealed bytes for " + name).encode())
    source = mover.spool / later
    state["webhook_files"][later] = {"status": "CLOSED", "file_size": source.stat().st_size}
    state["finalized"][later] = {**state["finalized"][RELATIVE], "source_size": source.stat().st_size,
                                 "source_mtime_ns": source.stat().st_mtime_ns,
                                 "target_sha256": identity.sha256_file(source.with_suffix(".mp4")),
                                 "target": "/adapter/Videos/22966160/" + later[:-4] + ".mp4"}
    identity.atomic_json(mover.state_path, state)
    client.hidden |= {identity.cloud_path(name, archive_root=mover.archive_root, mount=mover.mount)
                      for name in identity.artifact_paths(later)}
    for now in (0, 1000, 2000):
        mover.tick(now=now)
    first = mover.archive["segments"][RELATIVE]["files"]
    assert _in_123(mover) == []                                                     # 115 first, as 11-18 asked
    assert not any(item.get("deleted") for item in first.values())                  # 123 is awaited: the host keeps them
    _spool_disk(monkeypatch, 15)                                                    # a tight disk ends that wait, not 115 first
    for now in (3000, 4000):
        mover.tick(now=now)
    assert all(item["deleted"] and item["backup_123"]["state"] == "PENDING" for item in first.values())
    assert _in_123(mover) == []


def test_123_is_never_made_from_a_115_original_that_differs_from_the_sealed_bytes(recording):
    mover, client, state = recording
    record = _window(mover)
    mover.tick(now=0)
    _end_window(record)
    record["recovered_at_epoch"] = time.time()
    row = mover.archive["segments"][RELATIVE]
    name, item = next((n, i) for n, i in row["files"].items() if n.endswith(".xml"))
    cloud = mover.archive_root / identity.ROOM / name
    before = cloud.stat()
    cloud.write_bytes(bytes(value ^ 1 for value in cloud.read_bytes()))      # same size, other bytes
    os.utime(cloud, ns=(before.st_atime_ns, before.st_mtime_ns))
    for now in range(100, 100 + 10 * 12, 10):
        mover.tick(now=now)
    assert "copy SHA/preimage mismatch" in item["backup_123"]["reason"] or "preimage changed" in item["backup_123"]["reason"]
    assert not mover.backup_proven(name, item) and item["backup_123"]["state"] == "PENDING"


# ===== a rescued recording (the clip lane's own, replay_land.py) is archived like a sealed one =====================================

def _rescued(tmp_path, *, video=True, lie=False):
    """A rescued recording landed in the lane's direct directory: video, danmaku and a provenance that names their SHA-256."""
    root = tmp_path / "direct" / identity.ROOM
    day = root / "2026-12-05"
    day.mkdir(parents=True)
    stem = f"{identity.ROOM}_20261205-21-00-00"
    (day / f"{stem}.xml").write_bytes(b"<i>danmaku</i>")
    if video:
        (day / f"{stem}.flv").write_bytes(b"rescued bytes " * 1000)
    doc = {"schema": identity.RESCUE_SCHEMA, "stem": stem, "flv_sha256": identity.sha256_file(day / f"{stem}.flv") if video else "0" * 64,
           "xml_sha256": identity.sha256_file(day / f"{stem}.xml")}
    if lie:
        doc["flv_sha256"] = "f" * 64
    (day / f"{stem}.replay-provenance.json").write_text(json.dumps(doc))
    return root, f"2026-12-05/{stem}.flv"


def test_a_rescued_recording_is_archived_to_115_and_123_with_its_provenance_and_the_mover_never_removes_the_local_copy(recording, tmp_path):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    mover.tick()
    row = mover.archive["rescued"][relative]
    names = [relative, relative[:-4] + ".xml", relative[:-4] + ".replay-provenance.json"]
    assert row["phase"] == "verified" and sorted(row["files"]) == sorted(names)
    for name in names:
        for archive in (mover.archive_root, mover.backup_root):
            assert (archive / identity.ROOM / name).read_bytes() == (root / name).read_bytes()        # the same name, the same bytes, on both drives
        assert (root / name).exists()                                                                   # the lane lets go, on its own proof
    saved = identity.read_json(mover.archive_path)
    assert saved["rescued"][relative]["phase"] == "verified" and "2026-10-24/22966160_20261024-20-00-00.flv" in saved["segments"]
    receipt = identity.read_json(root / (relative[:-4] + identity.RECEIPT_SUFFIX))         # the mover's verdict, for the lane that owns the copy
    assert receipt["schema"] == identity.RECEIPT_SCHEMA and sorted(receipt["files"]) == sorted(names)
    assert all(receipt["files"][n]["size"] == (root / n).stat().st_size for n in names)


def test_a_rescued_recording_and_a_sealed_one_are_released_by_the_same_function_of_the_mover(recording, tmp_path, monkeypatch):
    """One judgement of whether a local copy may go: `Mover.may_leave` - what `evict` asks for a sealed recording is what the rescued pass asks
    before it leaves its receipt.  A spy sees both kinds go through it."""
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    seen: list[str] = []
    real = spool_module.Mover.may_leave

    def spy(self, name, item):
        seen.append(name)
        return real(self, name, item)
    monkeypatch.setattr(spool_module.Mover, "may_leave", spy)
    mover.tick()
    assert relative in seen and "2026-10-24/22966160_20261024-20-00-00.flv" in seen
    assert (root / (relative[:-4] + identity.RECEIPT_SUFFIX)).is_file()


def test_a_rescued_recording_that_123_has_not_proved_gets_no_receipt_and_so_stays_where_the_lane_has_it(recording, tmp_path, monkeypatch):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    monkeypatch.setattr(spool_module.Mover, "may_leave", lambda self, name, item: name != relative)
    mover.tick()
    assert not (root / (relative[:-4] + identity.RECEIPT_SUFFIX)).exists()


@pytest.mark.parametrize("case", ["no video yet", "a provenance of other bytes"])
def test_a_landing_that_is_not_finished_or_does_not_match_its_provenance_is_not_archived(recording, tmp_path, case):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path, video=case != "no video yet", lie=case == "a provenance of other bytes")
    mover.rescue_root = root
    mover.tick()
    assert mover.archive.get("rescued", {}).get(relative, {}).get("phase") != "verified"
    assert not list((mover.archive_root / identity.ROOM / "2026-12-05").glob("*")) if (mover.archive_root / identity.ROOM / "2026-12-05").exists() else True


def test_the_recordings_own_pass_goes_on_when_a_rescued_one_cannot_be_archived(recording, tmp_path, monkeypatch):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    real = spool_module.Mover.copy_file

    def copy_file(self, name, item, *args, **kwargs):
        if item.get("source_root"):
            raise RuntimeError("a defect in the rescued copy")
        return real(self, name, item, *args, **kwargs)
    monkeypatch.setattr(spool_module.Mover, "copy_file", copy_file)
    mover.tick()
    assert mover.archive["segments"]["2026-10-24/22966160_20261024-20-00-00.flv"]["phase"] == "verified"        # the recording's own pass
    row = mover.archive["rescued"][relative]
    assert row["phase"] != "verified" and row["error"] == "RuntimeError" and row["next_attempt_epoch"] > 0     # retried later, with a backoff


def test_a_host_install_without_the_rescued_archive_sibling_still_moves_the_recordings(recording, tmp_path, monkeypatch):
    """The installer copies the listed siblings: a mover started where recording_rescued_archive is not (yet) installed must not die on it."""
    mover, client, _state = recording
    monkeypatch.setattr(spool_module, "rescued", None)
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    mover.tick()
    assert mover.archive["segments"]["2026-10-24/22966160_20261024-20-00-00.flv"]["phase"] == "verified" and "rescued" not in mover.archive


# ===== a rescued row is handled like a sealed one in every pass: prepared again after a failed preparation, backed off from the end of the work =====

def test_a_rescued_row_whose_preparation_failed_once_is_prepared_again_and_archived(recording, tmp_path):
    """The sealed pass prepares a row again unless it is prepared (phase != unprepared); the rescued pass did `row or prepare`, so the
    `unprepared` stub the first failure left was kept for ever and the piece never reached 115 (its day stayed RESCUED_KEPT)."""
    mover, client, _state = recording
    root, relative = _rescued(tmp_path, lie=True)
    mover.rescue_root = root
    mover.tick()
    assert mover.archive["rescued"][relative]["phase"] == "unprepared"
    provenance = root / (relative[:-4] + ".replay-provenance.json")
    doc = json.loads(provenance.read_text())
    doc["flv_sha256"] = identity.sha256_file(root / relative)
    provenance.write_text(json.dumps(doc))
    for _ in range(3):
        mover.tick(now=time.time() + 400)
    assert mover.archive["rescued"][relative]["phase"] == "verified"
    assert (root / (relative[:-4] + identity.RECEIPT_SUFFIX)).is_file()


def test_a_rescued_row_keeps_no_error_once_its_receipt_is_written(recording, tmp_path, monkeypatch):
    """The sealed pass clears `error`/`reason`/`next_attempt_epoch` when a row settles; a verified rescued row whose release failed once
    kept them for ever (a stale error on an archived piece)."""
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    real = spool_module.Mover.may_leave
    calls = {"n": 0}

    def flaky(self, name, item):
        if name == relative and item.get("source_root") and calls["n"] == 0:
            calls["n"] += 1
            raise CD2Error("TIMEOUT")
        return real(self, name, item)
    monkeypatch.setattr(spool_module.Mover, "may_leave", flaky)
    mover.tick()
    row = mover.archive["rescued"][relative]
    assert row["phase"] == "verified" and row["error"] == "CD2Error" and not (root / (relative[:-4] + identity.RECEIPT_SUFFIX)).exists()
    mover.tick(now=time.time() + 400)
    row = mover.archive["rescued"][relative]
    assert (root / (relative[:-4] + identity.RECEIPT_SUFFIX)).is_file()
    assert not {"error", "reason", "next_attempt_epoch"} & set(row) and row["failures"] == 0
    assert not {"error", "reason", "next_attempt_epoch"} & set(identity.read_json(mover.archive_path)["rescued"][relative])


def test_a_rescued_rows_backoff_starts_when_the_work_ended_like_a_sealed_ones(recording, tmp_path, monkeypatch):
    """A copy that takes longer than the backoff must not be retried at once: the sealed pass counts from the failure, not from the pass start."""
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    clock = {"skew": 0.0}
    real_time, real_copy = time.time, spool_module.Mover.copy_file
    monkeypatch.setattr(time, "time", lambda: real_time() + clock["skew"])

    def slow_failing_copy(self, name, item, *args, **kwargs):
        if item.get("source_root"):
            clock["skew"] += 1000.0                    # the copy ran 1000 s, then failed
            raise RuntimeError("the copy broke")
        return real_copy(self, name, item, *args, **kwargs)
    monkeypatch.setattr(spool_module.Mover, "copy_file", slow_failing_copy)
    mover.tick()
    assert mover.archive["rescued"][relative]["next_attempt_epoch"] > time.time()


# ===== a rescued row is judged like a sealed one: 123's refusal window, what 123 owes, its backfill, and an object already on 115  =====
# Old behavior: inside 123's refusal window the rescued row stayed `pending` with the provider's text for ever (no receipt, so the lane never
# let the video go), and a 115 object written before the pass existed made `copy_file` refuse for ever.

def _rescued_names(relative):
    return [relative, relative[:-4] + ".xml", relative[:-4] + ".replay-provenance.json"]


def _receipt_of(root, relative):
    return root / (relative[:-4] + identity.RECEIPT_SUFFIX)


@pytest.mark.parametrize("lane_lets_go", [False, True], ids=["lane keeps its copy", "lane has let go"])
def test_a_rescued_row_in_123s_window_is_released_marked_and_made_up_by_the_backfill_when_the_window_ends(recording, tmp_path, lane_lets_go):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    names = _rescued_names(relative)
    record = _window(mover)
    mover.tick(now=0)
    row = mover.archive["rescued"][relative]
    assert row["phase"] == "verified" and "error" not in row and _receipt_of(root, relative).is_file()      # released on 115 alone
    assert all((root / name).exists() for name in names)                                                    # the lane's copy is not touched
    assert all(item["backup_123"]["state"] == "PENDING" and item["backup_123"]["waived_because"] == "PROVIDER_REFUSAL_WINDOW"
               and "code 5120" in item["backup_123"]["reason"] for item in row["files"].values())          # what 123 owes, and why
    assert not any((mover.backup_root / identity.ROOM / name).exists() for name in names)                  # inside the window nothing goes to CD2
    if lane_lets_go:
        for name in names:
            (root / name).unlink()
    _end_window(record)
    record["recovered_at_epoch"] = time.time()
    for now in range(100, 100 + 40 * len(names), 10):
        mover.tick(now=now)
    assert all(bool(item.get("deleted")) is lane_lets_go for item in row["files"].values())
    for name in names:
        assert (mover.backup_root / identity.ROOM / name).read_bytes() == (mover.archive_root / identity.ROOM / name).read_bytes()
        assert mover.backup_proven(name, row["files"][name]) and "backup_123" not in row["files"][name]
    assert [e["event"] for e in _events(mover)].count("BACKUP_123_COMPLETED") >= len(names)


def test_a_rescued_row_still_waits_for_123_while_123_is_healthy_and_says_why_once(recording, tmp_path, capsys):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    client.backup_mode = "queued"                                           # 123 is up, just not Finished yet
    mover.tick(now=0)
    mover.tick(now=time.time() + 400)
    row = mover.archive["rescued"][relative]
    assert row["phase"] == "verified" and row["error"] == "ArchiveError" and not _receipt_of(root, relative).exists()
    assert not any("backup_123" in item for item in row["files"].values())
    assert capsys.readouterr().out.count("RESCUED_ARCHIVE_RETRY path=" + relative) == 1                      # the cause is logged once, not per retry
    client.backup_mode = "complete"
    mover.tick(now=time.time() + 800)
    assert _receipt_of(root, relative).is_file() and not any("backup_123" in item for item in mover.archive["rescued"][relative]["files"].values())


def _old_objects(mover, client, root, relative, *, same_bytes=True, finished=True):
    """The three objects of the rescued piece already on 115, written before the pass existed: CD2 lists no task for them any more, the
    mover's own observations hold their Finished (what cd2-uploads.json holds on the host)."""
    for name in _rescued_names(relative):
        target = mover.archive_root / identity.ROOM / name
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (root / name).read_bytes()
        target.write_bytes(data if same_bytes else bytes(b ^ 1 for b in data))
        dest = identity.cloud_path(name, archive_root=mover.archive_root, mount=mover.mount)
        client.hidden.add(dest)
        if finished:
            mover.observations.note({"destPath": dest, "key": dest, "statusEnum": 5, "size": len(data), "errorMessage": ""})
            mover.observations.rows[dest]["observed_at_epoch"] = time.time() - 3600


def test_a_rescued_object_already_on_115_with_the_same_bytes_and_a_finished_record_is_taken_over_without_touching_it(recording, tmp_path):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    _old_objects(mover, client, root, relative)
    before = {n: (mover.archive_root / identity.ROOM / n).stat() for n in _rescued_names(relative)}
    mover.tick(now=0)
    row = mover.archive["rescued"][relative]
    assert row["phase"] == "verified" and _receipt_of(root, relative).is_file()
    for name, item in row["files"].items():
        after = (mover.archive_root / identity.ROOM / name).stat()
        assert (after.st_size, after.st_mtime_ns) == (before[name].st_size, before[name].st_mtime_ns)       # read only
        assert item["adopted"]["finished_observed_at_epoch"] < time.time() - 3000
        assert not item.get("destination_created") and identity.proof_valid(item["proof"], path=item["cloud_path"], size=item["size"])
        assert item["archive_fingerprint"] and item["cloud_object_id"]                                      # the refreshed listing, as for any copy
    assert (mover.backup_root / identity.ROOM / relative).read_bytes() == (root / relative).read_bytes()


@pytest.mark.parametrize("case", ["other bytes", "no Finished record"])
def test_a_rescued_object_already_on_115_that_is_not_proven_this_way_is_refused_and_left_alone(recording, tmp_path, case):
    mover, client, _state = recording
    root, relative = _rescued(tmp_path)
    mover.rescue_root = root
    _old_objects(mover, client, root, relative, same_bytes=case != "other bytes", finished=case != "no Finished record")
    target = mover.archive_root / identity.ROOM / relative
    held = (target.read_bytes(), target.stat().st_mtime_ns)
    for now in (0, time.time() + 400):
        mover.tick(now=now)
    row = mover.archive["rescued"][relative]
    assert row["phase"] != "verified" and row["error"] == "ArchiveError" and not _receipt_of(root, relative).exists()
    assert row["reason"].startswith("destination exists without this mover's creation receipt")
    assert (target.read_bytes(), target.stat().st_mtime_ns) == held                                          # never overwritten, truncated or removed
    assert not any(item.get("copy_complete") or item.get("destination_created") for item in row["files"].values())
    if case == "other bytes":
        assert "content is not the source's" in row["reason"] and row["files"][relative]["foreign_object"]["size"] == len(held[0])


def test_the_sealed_pass_still_refuses_an_object_it_did_not_create_even_with_the_same_bytes(recording):
    mover, client, _state = recording
    name = identity.artifact_paths(RELATIVE)[0]
    target = mover.archive_root / identity.ROOM / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((mover.spool / name).read_bytes())
    mover.tick(now=0)
    assert mover.archive["segments"][RELATIVE]["phase"] != "verified"
    assert mover.archive["segments"][RELATIVE]["reason"] == "destination exists without this mover's creation receipt"


# --- the piece behind a connection stub leaves on the same judgment as any other  -------------------------
# Old behavior: its 123 copy was always awaited, so with 123 refusing every show opened a stub and the successor's
# ~2.4 GB stayed on the root disk until the account was accepted again.

STUB_DAY = "2026-08-12"


def _stub_world(mover, state, tmp_path, monkeypatch):
    """The adapter's reconnect-stub fixture, moved into the mover's spool under the room's names: its successor is
    the segment the mover releases whole.  Returns (stub path, successor relative, the adapter's disposition row)."""
    stub, successor, webhook, finalized = _connection_stub_fixture(tmp_path / "scratch", monkeypatch)
    day = mover.spool / STUB_DAY
    day.mkdir()
    kept = [(path, day / path.name.replace("123456_", "22966160_")) for path in (
        stub, stub.with_suffix(".xml"), successor, successor.with_suffix(".mp4"))]
    for path, target in kept:
        shutil.copy2(path, target)
    stub_xml = kept[1][1]
    stub_xml.write_text(stub_xml.read_text(encoding="utf-8").replace("123456", "22966160"), encoding="utf-8")
    for suffix in (".xml", ".jsonl", ".meta.json"):
        (day / (kept[2][1].stem + suffix)).write_bytes(b"successor " + suffix.encode())
    webhook = json.loads(json.dumps(webhook).replace("123456_", "22966160_"))
    finalized = json.loads(json.dumps(finalized).replace("123456_", "22966160_"))
    stub_spool, successor_spool = kept[0][1], kept[2][1]
    stub_key, successor_key = f"{STUB_DAY}/{stub_spool.name}", f"{STUB_DAY}/{successor_spool.name}"
    finalized[successor_key]["target"] = str(successor_spool.with_suffix(".mp4"))
    row = adapter.build_connection_stub_disposition(stub_spool, record_root=mover.spool, webhook_files=webhook,
                                                    finalized=finalized)
    assert row is not None
    state.update(webhook_files=webhook, finalized=finalized, source_dispositions={stub_key: row})
    identity.atomic_json(mover.state_path, state)
    return stub_spool, successor_key, row


def _adapter_takes(mover, stub, row):
    """The adapter's own revalidation of the disposition, with the mover's local archive receipt."""
    state = identity.read_json(mover.state_path)
    return adapter.validate_connection_stub_disposition(
        stub, row, record_root=mover.spool, webhook_files=state["webhook_files"], finalized=state["finalized"],
        archive=identity.read_json(mover.archive_path))


def _files_of(mover, successor):
    return mover.archive["segments"][successor]["files"]


def test_the_adapter_validates_a_stub_whose_successor_is_still_local(recording, tmp_path, monkeypatch):
    mover, _client, state = recording
    stub, _successor, row = _stub_world(mover, state, tmp_path, monkeypatch)
    adapter.validate_connection_stub_disposition(stub, row, record_root=mover.spool, webhook_files=state["webhook_files"],
                                                 finalized=state["finalized"])


def test_a_stubs_successor_leaves_whole_while_123_refuses_and_the_receipt_stays_valid_after_the_backfill(
        recording, tmp_path, monkeypatch):
    mover, client, state = recording
    stub, successor, row = _stub_world(mover, state, tmp_path, monkeypatch)
    record = _window(mover)
    mover.tick(now=0)
    files = _files_of(mover, successor)
    names = identity.artifact_paths(successor)
    assert all(not (mover.spool / name).exists() for name in names) and all(files[n]["deleted"] for n in names)
    assert {files[n]["backup_123"]["waived_because"] for n in names} == {"PROVIDER_REFUSAL_WINDOW"}   # every file owes 123
    assert _in_123(mover) == []
    release = mover.archive["segments"][successor]["disposition_release"]
    assert release["policy"] == identity.SUCCESSOR_RELEASE_POLICY_123_OWED
    assert all(entry["backup_cloud_path"] is None and entry["backup_cloud_object_id"] is None
               for entry in release["files"].values())                                  # said so, not written as verified
    assert all(files[n]["cloud_object_id"] and identity.proof_valid(files[n]["proof"], path=files[n]["cloud_path"],
                                                                    size=files[n]["size"]) for n in names)
    assert _adapter_takes(mover, stub, row)
    # The window ends; 123 is made from 115, the marks go, and the receipt written before is not touched.
    _end_window(record)
    record["recovered_at_epoch"] = time.time()
    for now in range(100, 100 + 20 * len(names), 10):
        mover.tick(now=now)
    assert len(_in_123(mover)) == len(names)
    assert all(mover.backup_proven(n, files[n]) and "backup_123" not in files[n] for n in names)
    assert mover.archive["segments"][successor]["disposition_release"] == release
    assert _adapter_takes(mover, stub, row)
    # What the receipt does bind still refuses: the 115 object, the SHA.
    for key, bad in (("cloud_object_id", "another-object"), ("sha256", "0" * 64)):
        good = files[successor][key]
        files[successor][key] = bad
        mover.save()
        with pytest.raises(adapter.AdapterError, match="release"):
            _adapter_takes(mover, stub, row)
        files[successor][key] = good
    mover.save()
    assert _adapter_takes(mover, stub, row)


def test_the_spool_disk_below_the_guard_line_releases_a_stubs_successor_without_123(recording, tmp_path, monkeypatch):
    mover, client, state = recording
    stub, successor, row = _stub_world(mover, state, tmp_path, monkeypatch)
    client.backup_mode = "queued"                                                   # 123 is up, not Finished
    _spool_disk(monkeypatch, 20)
    mover.tick(now=0)
    names = identity.artifact_paths(successor)
    assert all((mover.spool / name).exists() for name in names)                    # room and no refusal: 123 is awaited
    assert "disposition_release" not in mover.archive["segments"][successor]
    monkeypatch.setattr(spool_module, "DISK_GUARD_MINIMUM", 32 * 1024**3)
    mover.tick(now=100)
    files = _files_of(mover, successor)
    assert all(not (mover.spool / name).exists() for name in names)
    assert {files[n]["backup_123"]["waived_because"] for n in names} == {"SPOOL_DISK_LOW"}
    assert _adapter_takes(mover, stub, row)


def test_a_stubs_successor_with_both_copies_proven_gets_the_receipt_it_always_got(recording, tmp_path, monkeypatch):
    mover, _client, state = recording
    stub, successor, row = _stub_world(mover, state, tmp_path, monkeypatch)
    mover.tick(now=0)
    release = mover.archive["segments"][successor]["disposition_release"]
    files = _files_of(mover, successor)
    assert release["policy"] == identity.SUCCESSOR_RELEASE_POLICY
    assert all(entry["backup_cloud_object_id"] == files[name]["backup"]["cloud_object_id"]
               for name, entry in release["files"].items())
    assert all("backup_123" not in item for item in files.values())
    assert _adapter_takes(mover, stub, row)


def test_one_file_123_holds_and_another_it_owes_get_one_honest_receipt(recording, tmp_path, monkeypatch):
    mover, client, state = recording
    stub, successor, row = _stub_world(mover, state, tmp_path, monkeypatch)
    mp4 = successor[:-4] + ".mp4"
    client.stuck.add(_cloud(mover, mp4, mover.backup_root))
    monkeypatch.setattr(spool_module, "UPLOAD_STALL_SECONDS", 0)
    monkeypatch.setattr(spool_module, "REUPLOAD_ATTEMPTS", 2)
    mover.tick(now=0)                                                                # one re-upload left: the segment waits whole
    assert (mover.spool / successor).exists() and "disposition_release" not in mover.archive["segments"][successor]
    mover.tick(now=1000)                                                             # all tries used: the mp4 is waived
    release = mover.archive["segments"][successor]["disposition_release"]
    assert release["policy"] == identity.SUCCESSOR_RELEASE_POLICY_123_OWED
    assert release["files"][successor]["backup_cloud_object_id"]
    assert release["files"][mp4]["backup_cloud_object_id"] is None
    assert set(name for name, item in _files_of(mover, successor).items() if "backup_123" in item) == {mp4}
    assert _adapter_takes(mover, stub, row)


def _stays(mover, successor):
    assert all((mover.spool / name).exists() for name in identity.artifact_paths(successor))
    assert "disposition_release" not in mover.archive["segments"].get(successor, {})


def test_a_stubs_successor_still_waits_for_123_when_123_is_awaited(recording, tmp_path, monkeypatch):
    mover, client, state = recording
    _stub, successor, _row = _stub_world(mover, state, tmp_path, monkeypatch)
    client.backup_mode = "queued"                                                     # no window, room, retries left
    mover.tick(now=0)
    _stays(mover, successor)


def test_a_stubs_successor_stays_when_115_lacks_one_file_even_in_a_123_window(recording, tmp_path, monkeypatch):
    mover, client, state = recording
    _stub, successor, _row = _stub_world(mover, state, tmp_path, monkeypatch)
    _window(mover)
    client.hidden.add(_cloud(mover, identity.artifact_paths(successor)[1]))           # 115 has not reported the xml
    mover.tick(now=0)
    _stays(mover, successor)


def test_a_successor_whose_stub_is_not_judged_yet_stays_even_in_a_123_window(recording, tmp_path, monkeypatch):
    mover, _client, state = recording
    _stub, successor, _row = _stub_world(mover, state, tmp_path, monkeypatch)
    state["source_dispositions"] = {}
    identity.atomic_json(mover.state_path, state)
    _window(mover)
    mover.tick(now=0)
    _stays(mover, successor)


def test_a_receipt_that_names_no_123_object_must_carry_the_policy_that_says_so(recording, tmp_path, monkeypatch):
    mover, _client, state = recording
    stub, successor, row = _stub_world(mover, state, tmp_path, monkeypatch)
    _window(mover)
    mover.tick(now=0)
    release = mover.archive["segments"][successor]["disposition_release"]
    release["policy"] = identity.SUCCESSOR_RELEASE_POLICY                              # forged: claims both were verified
    unsigned = {key: value for key, value in release.items() if key != "canonical_integrity"}
    release["canonical_integrity"]["canonical_json_sha256"] = identity.canonical_sha256(unsigned)
    mover.save()
    with pytest.raises(adapter.AdapterError, match="release"):
        _adapter_takes(mover, stub, row)


def test_tick_reads_adapter_state_and_dispositions_once_across_settled_segments(recording, tmp_path, monkeypatch):
    """A tick over N already-settled segments must be O(1) in state reads and disposition walks, not O(N)."""
    mover, _client, state = recording
    stub, successor, _row = _stub_world(mover, state, tmp_path, monkeypatch)
    # Add two more normal finalized segments beside the stub successor so N > 1.
    extra_relatives = [
        "2026-10-24/22966160_20261024-20-30-00.flv",
        "2026-10-24/22966160_20261024-21-00-00.flv",
    ]
    for extra in extra_relatives:
        day = mover.spool / Path(extra).parent
        day.mkdir(parents=True, exist_ok=True)
        for name in identity.artifact_paths(extra):
            (mover.spool / name).write_bytes(b"extra " + name.encode())
        flv = mover.spool / extra
        mp4 = mover.spool / (extra[:-4] + ".mp4")
        state["webhook_files"][extra] = {"status": "CLOSED", "file_size": flv.stat().st_size, "session_id": "s2"}
        state["finalized"][extra] = {
            "finalized_at": "2026-10-24T21:30:00Z",
            "source_size": flv.stat().st_size,
            "source_mtime_ns": flv.stat().st_mtime_ns,
            "target_sha256": identity.sha256_file(mp4),
        }
    identity.atomic_json(mover.state_path, state)
    # First tick uploads all segments to 115 (115 priority); second tick copies 123 and evicts all of them.
    mover.tick(now=0)
    mover.tick(now=10)
    assert len(state["finalized"]) >= 3
    for rel in state["finalized"]:
        assert all(item.get("deleted") for item in mover.archive["segments"][rel]["files"].values())

    state_reads = []
    full_disp_calls = []
    evict_calls = []
    saves = []
    real_read_json = identity.read_json
    real_disp_refs = identity.disposition_references
    real_evict = mover.evict
    real_save = mover.save

    def spy_read(path):
        if Path(path) == mover.state_path:
            state_reads.append(path)
        return real_read_json(path)

    def spy_disp(st):
        if "finalized" in st:
            full_disp_calls.append(1)
        return real_disp_refs(st)

    monkeypatch.setattr(identity, "read_json", spy_read)
    monkeypatch.setattr(identity, "disposition_references", spy_disp)
    monkeypatch.setattr(mover, "evict", lambda *a, **kw: evict_calls.append(a[0]) or real_evict(*a, **kw))
    monkeypatch.setattr(mover, "save", lambda: saves.append(1) or real_save())

    mover.tick(now=15, save_heartbeat=True)
    assert len(state_reads) == 1
    assert len(full_disp_calls) == 1
    assert evict_calls == []
    assert saves == [1]

    state_reads.clear()
    full_disp_calls.clear()
    saves.clear()
    mover.tick(now=20, save_heartbeat=False)
    assert len(state_reads) == 1
    assert len(full_disp_calls) == 1
    assert evict_calls == []
    assert saves == []


def test_settled_segment_fast_path_still_catches_reappeared_file_and_disposition_drift(recording, tmp_path, monkeypatch):
    mover, _client, state = recording
    stub, successor, row = _stub_world(mover, state, tmp_path, monkeypatch)
    mover.tick(now=0)
    assert all(item.get("deleted") for item in mover.archive["segments"][successor]["files"].values())

    # 1. Reappeared deleted file in spool is still rejected.
    reappeared = mover.spool / (successor[:-4] + ".mp4")
    reappeared.write_bytes(b"unexpected")
    mover.tick(now=10)
    assert mover.archive["segments"][successor]["reason"] == "deleted recording path reappeared"
    reappeared.unlink()
    mover.tick(now=500)
    assert "error" not in mover.archive["segments"][successor]
    assert "reason" not in mover.archive["segments"][successor]

    # 2. Disposition drift after successor release is still rejected.
    stub_key = f"{STUB_DAY}/{stub.name}"
    state = identity.read_json(mover.state_path)
    state["source_dispositions"][stub_key]["canonical_integrity"]["canonical_json_sha256"] = "0" * 64
    identity.atomic_json(mover.state_path, state)
    mover.tick(now=1000)
    assert mover.archive["segments"][successor]["reason"] == "disposition changed after successor release"


def test_settled_released_successor_rebind_drift_and_reappeared_file_never_marks_physical_evidence(
    recording, tmp_path, monkeypatch
):
    """CE1a: rebind task drift (stub_successor_rows -> None) + reappeared file on an evicted successor
    must fail closed, never mark ADAPTER_DISPOSITION_PHYSICAL_EVIDENCE, never make
    retained_validation_source raise FileNotFoundError, and keep steady-state non-heartbeat ticks zero-save.
    """
    mover, _client, state = recording
    stub, successor, _row = _stub_world(mover, state, tmp_path, monkeypatch)
    mover.tick(now=0)
    seg = mover.archive["segments"][successor]
    assert all(item.get("deleted") for item in seg["files"].values())
    assert "disposition_release" in seg

    saves = []
    real_save = mover.save
    monkeypatch.setattr(mover, "save", lambda: saves.append(1) or real_save())

    # Steady-state non-heartbeat tick writes nothing.
    mover.tick(now=5, save_heartbeat=False)
    assert saves == []

    # Inject rebind task (forces stub_successor_rows -> None) AND reappear a deleted spool file.
    stub_key = f"{STUB_DAY}/{stub.name}"
    drifted = identity.read_json(mover.state_path)
    drifted["source_disposition_identity_rebind_tasks"] = {stub_key: {"status": "PENDING"}}
    identity.atomic_json(mover.state_path, drifted)
    reappeared = mover.spool / (successor[:-4] + ".mp4")
    reappeared.write_bytes(b"unexpected-reappeared")

    mover.tick(now=10, save_heartbeat=False)
    seg = mover.archive["segments"][successor]
    assert seg["error"] == "ArchiveError"
    assert seg["reason"] == "deleted recording path reappeared"
    assert "retained_reason" not in seg
    assert identity.retained_validation_source(successor, mover.archive, spool=mover.spool, state=drifted) is None

    # During backoff, another non-heartbeat tick does not rewrite archive-state.json.
    saves.clear()
    mover.tick(now=12, save_heartbeat=False)
    assert saves == []

    # Removing the reappeared file still catches the post-release disposition/rebind drift.
    reappeared.unlink()
    mover.tick(now=100, save_heartbeat=False)
    seg = mover.archive["segments"][successor]
    assert seg["error"] == "ArchiveError"
    assert seg["reason"] == "disposition changed after successor release"
    assert "retained_reason" not in seg
    assert identity.retained_validation_source(successor, mover.archive, spool=mover.spool, state=drifted) is None

    # Direct evict() on an all-deleted segment enforces the same invariant.
    with pytest.raises(identity.ArchiveError, match="disposition changed after successor release"):
        mover.evict(successor, seg)
    assert "retained_reason" not in seg

    # Clearing the rebind drift recovers cleanly, and subsequent non-heartbeat ticks stay zero-save.
    drifted.pop("source_disposition_identity_rebind_tasks", None)
    identity.atomic_json(mover.state_path, drifted)
    saves.clear()
    mover.tick(now=500, save_heartbeat=False)
    seg = mover.archive["segments"][successor]
    assert "error" not in seg and "reason" not in seg and "retained_reason" not in seg
    assert saves == [1]

    saves.clear()
    mover.tick(now=510, save_heartbeat=False)
    mover.tick(now=515, save_heartbeat=False)
    assert saves == []


def test_settled_released_successor_removed_disposition_and_unreleased_evicted_ref_rejected(
    recording, tmp_path, monkeypatch
):
    """CE1b: symmetric drift when source_dispositions is cleared/moved off a released successor,
    plus an evicted segment referenced by a disposition without a release receipt.
    """
    mover, _client, state = recording
    _stub, successor, _row = _stub_world(mover, state, tmp_path, monkeypatch)
    mover.tick(now=0)
    seg = mover.archive["segments"][successor]
    assert all(item.get("deleted") for item in seg["files"].values())
    assert "disposition_release" in seg

    # 1a. Symmetric drift: source_dispositions emptied so successor is no longer in disposition_refs
    # (and must NOT silently rematerialize a segment that already carries disposition_release).
    cleared = identity.read_json(mover.state_path)
    cleared["source_dispositions"] = {}
    identity.atomic_json(mover.state_path, cleared)

    mover.tick(now=10, save_heartbeat=False)
    seg = mover.archive["segments"][successor]
    assert all(item.get("deleted") for item in seg["files"].values())
    assert seg["error"] == "ArchiveError"
    assert seg["reason"] == "disposition changed after successor release"
    assert "retained_reason" not in seg
    assert identity.retained_validation_source(successor, mover.archive, spool=mover.spool, state=cleared) is None

    # 1b. Symmetric drift: stub disposition moved/rewritten away from successor (so stub stays settled).
    moved = identity.read_json(mover.state_path)
    moved["source_dispositions"] = {
        f"{STUB_DAY}/{_stub.name}": {"status": "IGNORED_CONNECTION_STUB"}
    }
    identity.atomic_json(mover.state_path, moved)
    seg.pop("next_attempt_epoch", None)
    mover.tick(now=20, save_heartbeat=False)
    assert seg["error"] == "ArchiveError"
    assert seg["reason"] == "disposition changed after successor release"
    assert "retained_reason" not in seg

    with pytest.raises(identity.ArchiveError, match="disposition changed after successor release"):
        mover.evict(successor, seg)
    assert "retained_reason" not in seg

    # 2. Reverse boundary: an evicted segment referenced by source_dispositions without a release receipt.
    seg.pop("disposition_release")
    seg.pop("next_attempt_epoch", None)
    referenced = identity.read_json(mover.state_path)
    referenced["source_dispositions"] = {
        f"{STUB_DAY}/{_stub.name}": {"session": {"successor_relative_path": successor}}
    }
    identity.atomic_json(mover.state_path, referenced)

    mover.tick(now=500, save_heartbeat=False)
    assert seg["error"] == "ArchiveError"
    assert seg["reason"] == "evicted segment referenced by disposition without release receipt"
    assert "retained_reason" not in seg

    with pytest.raises(identity.ArchiveError, match="without release receipt"):
        mover.evict(successor, seg)
    assert "retained_reason" not in seg


def test_error_recovery_clears_reason_and_waiting_for_and_new_oserror_drops_stale_reason(
    recording, tmp_path, monkeypatch
):
    """CE2: recovering from an error clears stale reason & waiting_for (saving on non-heartbeat ticks),
    and a subsequent non-ArchiveError exception never inherits an older reason string.
    """
    mover, _client, state = recording
    _stub, successor, _row = _stub_world(mover, state, tmp_path, monkeypatch)
    mover.tick(now=0)
    seg = mover.archive["segments"][successor]
    assert all(item.get("deleted") for item in seg["files"].values())

    # Trigger an ArchiveError that sets both error and reason.
    reappeared = mover.spool / (successor[:-4] + ".mp4")
    reappeared.write_bytes(b"unexpected")
    mover.tick(now=10, save_heartbeat=False)
    assert seg["error"] == "ArchiveError"
    assert seg["reason"] == "deleted recording path reappeared"

    # Simulate a stale waiting_for alongside the error, then recover on a non-heartbeat tick.
    reappeared.unlink()
    seg["waiting_for"] = "2026-08-12/stale-predecessor.flv"
    saves = []
    real_save = mover.save
    monkeypatch.setattr(mover, "save", lambda: saves.append(1) or real_save())
    mover.tick(now=500, save_heartbeat=False)
    assert "error" not in seg
    assert "reason" not in seg
    assert "next_attempt_epoch" not in seg
    assert "waiting_for" not in seg
    assert seg["failures"] == 0
    assert saves == [1]

    # Even if a stale waiting_for alone existed on a settled row, clearing it counts as recovered and saves.
    seg["waiting_for"] = "2026-08-12/stale-predecessor.flv"
    saves.clear()
    mover.tick(now=510, save_heartbeat=False)
    assert "waiting_for" not in seg
    assert saves == [1]

    # Trigger an ArchiveError again, then on the next retry raise an ordinary OSError:
    # the stale ArchiveError reason must be dropped so health audit reports "OSError".
    reappeared.write_bytes(b"unexpected-again")
    mover.tick(now=520, save_heartbeat=False)
    assert seg["reason"] == "deleted recording path reappeared"
    reappeared.unlink()

    def raise_oserror(*_args, **_kwargs):
        raise OSError("transient disk error")

    monkeypatch.setattr(mover, "_verify_settled", raise_oserror)
    mover.tick(now=1000, save_heartbeat=False)
    assert seg["error"] == "OSError"
    assert "reason" not in seg
    assert seg.get("reason", seg.get("error")) == "OSError"


def test_unsettled_predecessors_matches_predecessor_awaiting_disposition():
    state = {
        "webhook_files": {
            "2026-10-24/22966160_20261024-19-59-57.flv": {"status": "CLOSED", "session_id": "s1"},
            "2026-10-24/22966160_20261024-20-00-00.flv": {"status": "CLOSED", "session_id": "s1"},
            "2026-10-24/22966160_20261024-20-30-00.flv": {"status": "CLOSED", "session_id": "s1"},
            "2026-10-24/22966160_20261024-21-00-00.flv": {"status": "OPEN", "session_id": "s2"},
            "2026-10-24/22966160_20261024-21-00-05.flv": {"status": "CLOSED", "session_id": "s2"},
            "2026-10-24/22966160_20261024-21-30-00.flv": {"status": "CLOSED", "session_id": "s2"},
        },
        "finalized": {
            "2026-10-24/22966160_20261024-20-00-00.flv": {},
            "2026-10-24/22966160_20261024-20-30-00.flv": {},
            "2026-10-24/22966160_20261024-21-30-00.flv": {},
        },
        "source_dispositions": {},
    }
    bulk = identity.unsettled_predecessors(state)
    for rel in state["webhook_files"]:
        assert bulk.get(rel) == identity.predecessor_awaiting_disposition(state, rel)
    assert bulk == {
        "2026-10-24/22966160_20261024-20-00-00.flv": "2026-10-24/22966160_20261024-19-59-57.flv",
        "2026-10-24/22966160_20261024-21-30-00.flv": "2026-10-24/22966160_20261024-21-00-05.flv",
    }


def test_rescued_copy_provenance_writes_receipt_with_video_stem_after_sorted_reload(recording, tmp_path):
    """copy-provenance.json sorts before .flv under atomic_json(sort_keys=True); receipt must still use the video stem."""
    mover, client, _state = recording
    root = tmp_path / "direct" / identity.ROOM
    day = root / "2026-12-09"
    day.mkdir(parents=True)
    stem = f"{identity.ROOM}_20261209-21-00-44"
    (day / f"{stem}.xml").write_bytes(b"<i>danmaku</i>")
    (day / f"{stem}.flv").write_bytes(b"rescued copy bytes " * 1000)
    doc = {
        "schema": identity.RESCUE_SCHEMA,
        "stem": stem,
        "flv_sha256": identity.sha256_file(day / f"{stem}.flv"),
        "xml_sha256": identity.sha256_file(day / f"{stem}.xml"),
    }
    (day / f"{stem}.copy-provenance.json").write_text(json.dumps(doc))
    relative = f"2026-12-09/{stem}.flv"

    mover.rescue_root = root
    client.backup_mode = "queued"
    mover.tick(now=0)
    assert mover.archive["rescued"][relative]["phase"] == "verified"

    # Reload archive-state.json so row["files"] keys are alphabetically sorted (.copy-provenance.json first).
    reloaded = spool_module.Mover(
        spool=mover.spool, archive_root=mover.archive_root, mount=mover.mount,
        state_path=mover.state_path, archive_path=mover.archive_path,
        client=client, observations=mover.observations, backup_root=mover.backup_root,
        rescue_root=root,
    )
    assert list(reloaded.archive["rescued"][relative]["files"])[0].endswith(".copy-provenance.json")
    client.backup_mode = "complete"
    reloaded.tick(now=time.time() + 400)

    expected_receipt = day / f"{stem}{identity.RECEIPT_SUFFIX}"
    broken_receipt = day / f"{stem}.copy-provenance.{identity.RECEIPT_SUFFIX}"
    assert expected_receipt.is_file()
    assert not broken_receipt.exists()
    receipt = identity.read_json(expected_receipt)
    assert receipt["stem"] == stem
    assert receipt["schema"] == identity.RECEIPT_SCHEMA
