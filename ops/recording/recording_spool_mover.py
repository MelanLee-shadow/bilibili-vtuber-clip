#!/usr/bin/env python3
"""One OCI3 mover daemon: sealed local recordings -> CD2 (115 + 123) -> verified eviction.

No container/service control or provider-direct calls exist in this module.
The existing disk-guard service also calls this entry with --disk-guard-only,
so a stuck FUSE write cannot suppress local capacity warnings.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable

try:
    from ops.recording import provider_refusal, recording_archive as identity, recording_rescued_archive as rescued
    from ops.recording.cd2_status import CD2Error, CD2IdleTimeout, CD2Status, GrpcWeb, error_code
except ModuleNotFoundError:  # installed host-side siblings, no repo/PYTHONPATH dependency
    import provider_refusal
    import recording_archive as identity
    try:        # a host-side install that lacks the sibling still moves the recordings; only the rescued ones wait
        import recording_rescued_archive as rescued
    except ModuleNotFoundError:
        rescued = None
    from cd2_status import CD2Error, CD2IdleTimeout, CD2Status, GrpcWeb, error_code


def capacity(path: Path) -> dict[str, int]:
    info = os.statvfs(path)
    return {"available_bytes": info.f_bavail * info.f_frsize,
            "total_bytes": info.f_blocks * info.f_frsize}


DISK_GUARD_MINIMUM = 16 * 1024**3       # the one low-space line: the guard's warning and "123 no longer holds a file back"


def disk_guard(path: Path, minimum: int | None = None) -> dict[str, Any]:
    minimum = DISK_GUARD_MINIMUM if minimum is None else minimum
    measured = capacity(path)
    result = {"event": "RECORDING_SPOOL_LOW_SPACE" if measured["available_bytes"] < minimum
              else "RECORDING_SPOOL_CAPACITY_OK", "path": str(path),
              "minimum_available_bytes": minimum, **measured, "checked_at_epoch": time.time()}
    print(json.dumps(result, sort_keys=True), flush=True)
    # When called by oci3-disk-guard's drop-in this is delivered to that
    # service's existing journal. The daemon also tags the same syslog channel.
    if measured["available_bytes"] < minimum:
        subprocess.run(["logger", "-p", "daemon.warning", "-t", "oci3-disk-guard",
                        json.dumps(result, sort_keys=True)], check=False, timeout=5)
    return result


def require_cloud_mount(path: Path, mount: Path = identity.CLOUD_MOUNT) -> None:
    """Only the mover probes CD2; never create directories below an absent mount."""
    if sys.platform != "linux" or shutil.which("findmnt") is None:
        raise identity.ArchiveError("findmnt on Linux is required to verify CloudFS archive mount")
    result = subprocess.run(["findmnt", "-T", str(path), "-n", "-o", "TARGET,FSTYPE,SOURCE"],
                            capture_output=True, text=True, timeout=10, check=True)
    fields = result.stdout.strip().split()
    if len(fields) != 3 or fields[0] != str(mount) or not fields[1].startswith("fuse") or fields[2] != "CloudFS":
        raise identity.ArchiveError("archive destination is not the exact CD2 CloudFS mount")


def require_local_spool(path: Path) -> None:
    if sys.platform != "linux" or shutil.which("findmnt") is None:
        raise identity.ArchiveError("findmnt on Linux is required to verify local spool filesystem")
    result = subprocess.run(["findmnt", "-T", str(path), "-n", "-o", "FSTYPE"],
                            capture_output=True, text=True, timeout=5, check=True)
    if result.stdout.strip() not in {"ext4", "xfs", "btrfs"}:
        raise identity.ArchiveError("recording spool must be on a local disk filesystem")


def open_files(paths: list[Path]) -> set[Path]:
    wanted = {str(path): path for path in paths}
    found: set[Path] = set()
    for process in Path("/proc").iterdir():
        if not process.name.isdigit():
            continue
        try:
            for fd in (process / "fd").iterdir():
                try:
                    target = os.readlink(fd)
                    if target in wanted:
                        found.add(wanted[target])
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass
    return found


def append_event(path: Path, event: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as out:
        os.chmod(path, 0o600)
        out.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        out.flush()
        os.fsync(out.fileno())


class UploadObservations:
    def __init__(self, client: CD2Status, path: Path, roots: tuple[Path, ...] | None = None):
        self.client, self.path = client, path
        # Given roots are fixed now; None = the 115 archive only, read at call time.
        self.prefixes = None if roots is None else tuple(self.prefix(root) for root in roots)
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.rows = identity.read_json(path) if path.exists() else {}

    @staticmethod
    def prefix(root: Path) -> str:
        return "/" + (root / identity.ROOM).relative_to(identity.CLOUD_MOUNT).as_posix() + "/"

    def note(self, row: dict[str, Any]) -> None:
        prefixes = self.prefixes or (self.prefix(identity.ARCHIVE_ROOT),)
        if not str(row.get("destPath", "")).startswith(prefixes) or not row.get("key"):
            return
        with self.lock:
            now = time.time()
            previous = self.rows.get(row["destPath"], {})
            # progress_at_epoch: when this upload last changed (task, state or
            # bytes). Re-reading an unchanged stuck task does not move it.
            same = all(previous.get(key) == row.get(key)
                       for key in ("key", "statusEnum", "transferedBytes"))
            progress = previous.get("progress_at_epoch", now) if same and previous else now
            # A later non-finished update invalidates an earlier Finished.
            self.rows[row["destPath"]] = {**row, "observed_at_epoch": now,
                                          "progress_at_epoch": progress}
            identity.atomic_json(self.path, self.rows)

    def get(self, path: str) -> dict[str, Any]:
        with self.lock:
            return dict(self.rows.get(path, {}))

    def watch(self) -> None:
        # Status thread: even the startup check cannot hold up copying; it never creates credentials or changes CD2 state.
        try:
            self.client.check_auth()
        except Exception as exc:
            print(f"CD2_AUTH_CHECK_FAILED code={error_code(exc)}", flush=True)
        else:
            print("CD2_AUTH_CHECK_OK", flush=True)
        delay = 5
        while True:
            failed = False
            try:
                for row in self.client.push_uploads(on_open=self.ready.set):
                    self.note(row)
                    delay = 5
            except CD2IdleTimeout:
                # Only a between-frame timeout on an opened PushMessage is
                # classified idle. Connect/partial-frame failures still retry.
                print("CD2_PUSH_IDLE code=CD2_PUSH_IDLE_TIMEOUT", flush=True)
                delay = 5
                continue
            except Exception as exc:
                # Do not print remote messages (which may contain URLs/tokens).
                print(f"CD2_PUSH_RETRY error={type(exc).__name__} code={error_code(exc)} delay={delay}", flush=True)
                failed = True
            else:
                delay = 5
            self.ready.clear()
            time.sleep(delay)
            delay = min(300, delay * 2) if failed else 5


# A copied file CD2 no longer tracks (Finished missed, task gone) or whose task
# has not moved for this long is uploaded again: proof stays a fresh Finished.
REUPLOAD_GRACE_SECONDS = 30 * 60
UPLOAD_STALL_SECONDS = 2 * 3600
REUPLOAD_ATTEMPTS = 3


def same_file_system(a: Path, b: Path) -> bool:
    """A hard link between these two paths is possible (the same `stat -c %d` the lane's script compares)."""
    return a.stat().st_dev == b.stat().st_dev


LANE_FILES = (".flv", ".xml")      # what the clip lane reads (oci3_lane_spool_copy.sh)


class Mover:
    def __init__(self, *, spool: Path, archive_root: Path, state_path: Path,
                 archive_path: Path, client: CD2Status, observations: UploadObservations,
                 mount: Path = identity.CLOUD_MOUNT, backup_root: Path | None = None,
                 lane_root: Path | None = None, rescue_root: Path | None = None):
        self.spool, self.archive_root, self.mount = spool, archive_root, mount
        self.lane_root, self.rescue_root = lane_root, rescue_root      # rescue_root: the lane's own recordings, archived by recording_rescued_archive
        # the channel's request. With a backup root, every artifact
        # is also copied to 123 and local bytes stay until both are verified.
        self.backup_root = backup_root
        self.state_path, self.archive_path = state_path, archive_path
        self.client, self.observations = client, observations
        self.archive = identity.read_json(archive_path) if archive_path.exists() else {
            "schema_version": identity.ARCHIVE_SCHEMA, "segments": {}}
        if self.archive.get("schema_version") != identity.ARCHIVE_SCHEMA:
            raise identity.ArchiveError("archive state schema mismatch")
        self.events = archive_path.with_name("archive-tombstones.jsonl")
        self.refusals = provider_refusal.Ledger(self.archive)    # the 123 backup's refusal window
        self.deferred_logged: set[tuple[str, Any]] = set()

    def save(self) -> None:
        self.archive["generated_at_epoch"] = time.time()
        identity.atomic_json(self.archive_path, self.archive)

    def prepare(self, state: dict[str, Any], relative: str) -> dict[str, Any]:
        ledger = identity.sealed_ledger(state, relative)
        paths = identity.artifact_paths(relative)
        local = [self.spool / path for path in paths]
        if open_files(local):
            raise identity.ArchiveError("sealed artifact is still open by a process")
        row = {"phase": "pending", "files": {}, "created_at_epoch": time.time()}
        for name, path in zip(paths, local):
            before = identity.fingerprint(path)
            sha = identity.sha256_file(path)
            if identity.fingerprint(path) != before:
                raise identity.ArchiveError("artifact changed while hashing")
            row["files"][name] = {"size": before["size"], "sha256": sha,
                                  "local_fingerprint": before,
                                  "cloud_path": identity.cloud_path(name, archive_root=self.archive_root,
                                                                      mount=self.mount)}
        if row["files"][relative]["size"] != ledger["source_size"]:
            raise identity.ArchiveError("FLV differs from adapter finalized size")
        if identity.fingerprint(self.spool / relative)["mtime_ns"] != ledger["source_mtime_ns"]:
            raise identity.ArchiveError("FLV changed since adapter finalization")
        if row["files"][relative[:-4] + ".mp4"]["sha256"] != ledger["target_sha256"]:
            raise identity.ArchiveError("MP4 differs from adapter finalized SHA")
        if self.backup_root is not None:
            for name, item in row["files"].items():
                self.backup_place(name, item)
        self.archive["segments"][relative] = row
        self.save()
        return row

    def backup_place(self, name: str, item: dict[str, Any]) -> dict[str, Any]:
        """The 123 copy's own placement record, kept beside the 115 fields.

        Rows prepared before the backup existed get the record on first use.
        """
        assert self.backup_root is not None
        expected = identity.cloud_path(name, archive_root=self.backup_root, mount=self.mount)
        place = item.setdefault("backup", {"cloud_path": expected})
        if place.get("cloud_path") != expected:
            raise identity.ArchiveError("123 backup placement differs from the topology")
        return place

    def backup_proven(self, name: str, item: dict[str, Any]) -> bool:
        place = item.get("backup")
        if self.backup_root is None or not isinstance(place, dict):
            return False
        expected = identity.cloud_path(name, archive_root=self.backup_root, mount=self.mount)
        return (place.get("cloud_path") == expected and bool(place.get("cloud_object_id"))
                and identity.proof_valid(place.get("proof"), path=expected, size=item["size"]))

    def copy_source(self, name: str, item: dict[str, Any]) -> tuple[Path, bool]:
        """(path, is_local): the bytes a 123 or 115 copy is made from.

        The local file while it exists.  Once the host handed it over (the clip lane keeps it, or it is
        gone), the 115 original this mover verified: the 123 copy is then made from it, so nothing stays
        on the local disk for 123 (the channel's request).
        """
        local = Path(item.get("source_root") or self.spool) / name
        if local.exists() or local.is_symlink() or not item.get("deleted"):
            return local, True
        return self.mount / item["cloud_path"].lstrip("/"), False

    @staticmethod
    def source_matches(source: Path, item: dict[str, Any], local: bool) -> bool:
        """The source is still the file the row recorded (the 115 object by its archive fingerprint, inode aside)."""
        if local:
            return identity.local_placement_matches(source, item)
        recorded = item.get("archive_fingerprint")
        if not isinstance(recorded, dict):
            return False
        keep = lambda fp: {k: v for k, v in fp.items() if k != "inode"}
        return keep(identity.fingerprint(source)) == keep(recorded)

    def copy_file(self, name: str, item: dict[str, Any], place: dict[str, Any] | None = None,
                  root: Path | None = None, adopt: Callable[[Path, dict[str, Any], dict[str, Any]], None] | None = None) -> None:
        """Copy to the 115 archive (place=item) or to the 123 backup placement.

        Content identity (size, SHA, local preimage) always comes from item;
        creation receipts are per placement.  The source is hashed while it is read: a copy made
        from the 115 original (after the host handed the local file over) is held to the sealed SHA too.
        An object already at the target without this mover's creation receipt is refused, unless the caller passes `adopt`
        (recording_rescued_archive does): that raises, or marks the placement copied; nothing is written here.
        """
        place = item if place is None else place
        root = self.archive_root if root is None else root
        source, local = self.copy_source(name, item)
        target = root / identity.ROOM / name
        if not self.source_matches(source, item, local):
            raise identity.ArchiveError("source preimage changed")
        # No mkdir/write before the exact CloudFS mount has been checked.
        require_cloud_mount(self.mount, self.mount)
        if any(parent.is_symlink() for parent in (target, *target.parents)):
            raise identity.ArchiveError("destination traverses a symlink")
        length = 0
        exists = target.exists()
        if exists:
            if not place.get("destination_created"):
                if adopt is None:
                    raise identity.ArchiveError("destination exists without this mover's creation receipt")
                adopt(target, item, place)
                self.save()
                return
            length = target.stat().st_size
            if length > item["size"]:
                raise identity.ArchiveError("destination larger than sealed source")
        # Spool and CD2's local cache share the root disk. Auth may stay
        # unavailable indefinitely, so reserve space without assuming eviction.
        pending_bytes = item["size"] - length
        minimum = 8 * 1024**3 + pending_bytes
        if (pending_bytes or not exists) and capacity(self.spool)["available_bytes"] < minimum:
            disk_guard(self.spool, minimum=minimum)
            raise identity.ArchiveError("copy would leave less than 8 GiB for local recording")
        target.parent.mkdir(parents=True, exist_ok=True)
        require_cloud_mount(target.parent, self.mount)
        try:
            out = target.open("xb")
        except FileExistsError:
            if not place.get("destination_created"):
                # An unrelated or crash-before-receipt object is never adopted.
                raise identity.ArchiveError("destination exists without this mover's creation receipt")
            out = target.open("r+b")
        else:
            place["destination_created"] = True
            place["copy_started_at_epoch"] = time.time()
            self.save()
        digest = hashlib.sha256()
        with out, source.open("rb") as inp:
            # Resume only our own create-only file, after comparing its entire
            # prefix. Never truncate/replace an existing object, even on retry.
            length = target.stat().st_size
            if length > item["size"]:
                raise identity.ArchiveError("destination larger than sealed source")
            remaining = length
            while remaining:
                count = min(1024 * 1024, remaining)
                seen = inp.read(count)
                if out.read(count) != seen:
                    raise identity.ArchiveError("destination prefix conflicts with source")
                digest.update(seen)
                remaining -= count
            for chunk in iter(lambda: inp.read(1024 * 1024), b""):
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if (not self.source_matches(source, item, local) or digest.hexdigest() != item["sha256"]
                or identity.sha256_file(target) != item["sha256"]):
            raise identity.ArchiveError("copy SHA/preimage mismatch")
        place["copy_complete"] = True
        place["copy_completed_at_epoch"] = time.time()
        self.save()

    def placement_name(self, item: dict[str, Any], place: dict[str, Any]) -> tuple[str, Path]:
        """The artifact's spool name and archive root, checked against the topology."""
        path = place["cloud_path"]
        name = "/".join(Path(path).parts[-2:])
        for root in (self.archive_root, self.backup_root):
            if root is not None and identity.cloud_path(name, archive_root=root, mount=self.mount) == path:
                if identity.cloud_path(name, archive_root=self.archive_root, mount=self.mount) != item["cloud_path"]:
                    break
                return name, root
        raise identity.ArchiveError("cloud placement differs from the topology")

    def reupload(self, item: dict[str, Any], place: dict[str, Any], *, reason: str,
                 upload: dict[str, Any], bounded: bool = True) -> None:
        """Upload an unproven copy again, so CD2 reports a fresh Finished.

        CD2 lost the task (a Finished missed between push reconnects, then gone
        from its queue) or the task stopped moving. A force-refreshed listing
        shows a stuck upload at full size, so it cannot stand in for Finished.
        Only this mover's own unproven object is removed, and only while the
        local preimage still matches the sealed SHA; local deletion still
        needs the normal proof for every placement. Only a stall spends the
        REUPLOAD_ATTEMPTS; a provider refusal's retry (bounded=False) is paced
        by its window instead.
        """
        name, root = self.placement_name(item, place)
        if place.get("proof"):
            raise identity.ArchiveError("a proven cloud copy is never uploaded again")
        if not place.get("destination_created"):
            raise identity.ArchiveError("cloud object lacks this mover's creation receipt")
        source, local = self.copy_source(name, item)
        if local and (not identity.local_placement_matches(source, item)
                      or identity.sha256_file(source) != item["sha256"]):
            raise identity.ArchiveError("local preimage changed; cloud copy not uploaded again")
        if not local and not self.source_matches(source, item, False):     # the copy that follows is hashed
            raise identity.ArchiveError("115 original changed; cloud copy not uploaded again")
        attempts = place.setdefault("reuploads" if bounded else "refusal_reuploads", [])
        if not attempts or attempts[-1].get("reset_at_epoch"):
            if bounded and len(attempts) >= REUPLOAD_ATTEMPTS:
                raise identity.ArchiveError("CD2 re-upload attempts exhausted; " + (
                    "local copy kept" if local else "123 copy stays owed"))
            attempts.append({"reason": reason, "requested_at_epoch": time.time(),
                             "previous_copy_started_at_epoch": place.get("copy_started_at_epoch"),
                             "upload": upload})
            append_event(self.events, {"event": "CLOUD_REUPLOAD_AUTHORIZED", "cloud_path": place["cloud_path"],
                                       "reason": reason, "attempt": len(attempts),
                                       "size": item["size"], "sha256": item["sha256"],
                                       "checked_at_epoch": time.time()})
            self.save()
        require_cloud_mount(self.mount, self.mount)
        target = root / identity.ROOM / name
        if any(parent.is_symlink() for parent in (target, *target.parents)):
            raise identity.ArchiveError("destination traverses a symlink")
        if target.exists():
            if not target.is_file() or target.stat().st_size > item["size"]:
                raise identity.ArchiveError("cloud object is not this mover's copy")
            target.unlink()
        if target.exists():
            raise identity.ArchiveError("cloud object still present after unlink; re-upload deferred")
        for key in ("destination_created", "copy_started_at_epoch", "copy_complete",
                    "copy_completed_at_epoch", "archive_fingerprint", "cloud_object_id"):
            place.pop(key, None)
        attempts[-1]["reset_at_epoch"] = time.time()
        append_event(self.events, {"event": "CLOUD_COPY_RESET", "cloud_path": place["cloud_path"],
                                   "reason": reason, "checked_at_epoch": time.time()})
        self.save()

    def unfinished(self, item: dict[str, Any], place: dict[str, Any], upload: dict[str, Any],
                   queued: bool) -> None:
        """Decide a copy CD2 has not reported Finished: wait, or upload again. Always raises."""
        now = time.time()
        # Only the 123 copy: 115 keeps the stall rules as they were.
        verdict = None if place is item or place.get("proof") else self.refusals.judge(upload, place, now)
        if verdict is not None:
            if verdict.retry:
                self.reupload(item, place, reason="PROVIDER_REFUSAL_WINDOW_ELAPSED", upload=upload, bounded=False)
            raise identity.ArchiveError(verdict.reason)
        copied_at = place.get("copy_completed_at_epoch", place.get("copy_started_at_epoch", now))
        if not place.get("proof") and place.get("copy_complete"):
            if queued and now - upload.get("progress_at_epoch", now) >= UPLOAD_STALL_SECONDS:
                self.reupload(item, place, reason="CD2_UPLOAD_STALLED", upload=upload)
                raise identity.ArchiveError("CD2 upload stalled; uploading again")
            if not queued and now - copied_at >= REUPLOAD_GRACE_SECONDS:
                self.reupload(item, place, reason="CD2_NO_UPLOAD_RECORD", upload=upload)
                raise identity.ArchiveError("CD2 has no record of this upload; uploading again")
        raise identity.ArchiveError("CD2 has not reported this file Finished")

    @staticmethod
    def stall_retries_used(place: dict[str, Any]) -> bool:
        """This 123 placement has used all its stall re-uploads (reupload() refuses the next one)."""
        return len(place.get("reuploads", [])) >= REUPLOAD_ATTEMPTS

    def backup_wait_waived(self, name: str, item: dict[str, Any]) -> str | None:
        """Why the host's copy of this file need not wait for 123 any longer; None: it waits (the normal case).

        123 is normally awaited, so a file goes to 123 once, from the host (the channel's request), and
        the 115 download that `backfill_123` needs costs OCI_JP egress twice.  Only three things end the wait,
        in this one place: (a) 123 is in a refusal window (provider_refusal.Ledger, the single judgment),
        (b) this file's 123 copy used all its stall re-uploads, (c) the spool disk is below the guard's line
        (DISK_GUARD_MINIMUM, the same number the low-space warning uses).  The file is then handed over on 115
        alone and `backup_123` records what 123 still owes (the channel's request).
        """
        if self.backup_root is None:
            return None
        place = self.backup_place(name, item)
        if self.refusals.blocked(place["cloud_path"], time.time()) is not None:
            return "PROVIDER_REFUSAL_WINDOW"
        if self.stall_retries_used(place):
            return "STALL_RETRIES_EXHAUSTED"
        if capacity(self.spool)["available_bytes"] < DISK_GUARD_MINIMUM:
            return "SPOOL_DISK_LOW"
        return None

    def may_leave(self, name: str, item: dict[str, Any]) -> bool:
        """115 holds the segment; does 123 still hold this file back?  A stub's successor too."""
        return (self.backup_root is None or self.backup_proven(name, item)
                or self.backup_wait_waived(name, item) is not None)

    def log_backup_deferred(self, place: dict[str, Any]) -> None:
        """One log line per placement and window: the 123 copy waits for the provider's refusal window."""
        record = self.refusals.record or {}
        mark = (place["cloud_path"], record.get("hold_until_epoch"))
        if mark in self.deferred_logged:
            return
        self.deferred_logged.add(mark)
        print(f"BACKUP_COPY_DEFERRED path={place['cloud_path']} reason=PROVIDER_REFUSAL_WINDOW "
              f"hold_until_epoch={record.get('hold_until_epoch')}", flush=True)

    def mark_backup_pending(self, name: str, item: dict[str, Any]) -> None:
        """The host hands this file over before 123 holds it: the archive row says what is still owed.

        the channel's request / 「不应该留123补救目录」:
        115 is the archive of record, so where backup_wait_waived says so the local copy does not wait for 123.  The only trace is this
        mark; `backfill_123` makes the 123 copy from the 115 original and clears it (「115和123都传」).
        """
        if self.backup_root is None or self.backup_proven(name, item) or item.get("backup_123"):
            return
        place = self.backup_place(name, item)
        now = time.time()
        waived = self.backup_wait_waived(name, item)
        reason = self.refusals.blocked(place["cloud_path"], now) or (
            "123 copy not finished when the host handed the file over" if place.get("copy_complete")
            else "123 copy not started when the host handed the file over")
        item["backup_123"] = {"state": "PENDING", "reason": reason, "waived_because": waived, "marked_at_epoch": now}
        if (place["cloud_path"], "not_awaited") not in self.deferred_logged:
            self.deferred_logged.add((place["cloud_path"], "not_awaited"))
            print(f"BACKUP_NOT_AWAITED path={place['cloud_path']} reason={waived}", flush=True)
        append_event(self.events, {"event": "BACKUP_NOT_AWAITED", "cloud_path": place["cloud_path"],
                                   "reason": waived, "size": item["size"], "checked_at_epoch": now})

    def settle_backup(self, item: dict[str, Any]) -> None:
        """123 holds the file (verified): the mark goes."""
        if item.pop("backup_123", None) is None:
            return
        place = item["backup"]
        append_event(self.events, {"event": "BACKUP_123_COMPLETED", "cloud_path": place["cloud_path"],
                                   "size": item["size"], "sha256": item["sha256"],
                                   "checked_at_epoch": time.time()})
        print(f"BACKUP_123_COMPLETED path={place['cloud_path']}", flush=True)
        self.save()

    def note_backup(self, item: dict[str, Any], reason: str, clock: float, *, failed: bool = True) -> None:
        mark = item["backup_123"]
        changed = mark.get("reason") != reason
        mark["reason"] = reason
        if failed:
            mark["failures"] = min(16, mark.get("failures", 0) + 1)
            mark["next_attempt_epoch"] = clock + min(300, 5 * 2 ** (mark["failures"] - 1))
            changed = True
        if changed:
            self.save()

    def copy_on_its_way(self, item: dict[str, Any]) -> bool:
        """This file's 123 copy is made and CD2 may still be uploading it (the next one waits for it).

        Not so for a copy the provider already refused (it is older than the window's last refusal, so
        the probe must go ahead of it) and not for one that used all its stall attempts (parked)."""
        place = item["backup"]
        if not place.get("copy_complete") or self.stall_retries_used(place):
            return False
        record = self.refusals.record
        return not (record and not record.get("recovered_at_epoch")
                    and place.get("copy_started_at_epoch", 0) <= record["refused_at_epoch"])

    def pending_backup(self) -> list[tuple[str, dict[str, Any]]]:
        """Files marked `backup_123` whose 123 copy is made here: a sealed file once it is gone from the spool (until then `tick` does it), a
        rescued one while the lane still has it too (its release is the receipt, not a removal): from the lane's copy, then from 115."""
        return [(name, item) for row in (*self.archive["segments"].values(), *self.archive.get("rescued", {}).values())
                if row.get("phase") == "verified" for name, item in (row.get("files") or {}).items()
                if (item.get("deleted") or row.get("source") == "rescued") and isinstance(item.get("backup_123"), dict)]

    def backfill_123(self, state: dict[str, Any], clock: float) -> None:
        """Make the 123 copy of files the host already handed over, from their verified 115 original.

        One file at a time, 115 first (no new copy while a 115 upload is in flight), only as the
        provider's refusal window (provider_refusal.Ledger) allows, and only with the 8 GiB the copy
        itself keeps free.  Nothing is staged locally: the copy streams from the 115 mount into the 123
        placement, and the file's mark is cleared once 123 reports it Finished at the sealed size.
        """
        if self.backup_root is None:
            return
        pending = self.pending_backup()
        for name, item in pending:
            if self.backup_proven(name, item):
                self.settle_backup(item)
        pending = [(name, item) for name, item in pending if item.get("backup_123")]

        def failed(item: dict[str, Any], exc: Exception) -> None:
            reason = str(exc) if isinstance(exc, identity.ArchiveError) else (
                error_code(exc) if isinstance(exc, CD2Error) else type(exc).__name__)
            self.note_backup(item, reason, clock)

        for name, item in pending:      # copies CD2 already has: ask it again (a window verdict or a reupload follows)
            place = self.backup_place(name, item)
            if place.get("copy_complete") and item["backup_123"].get("next_attempt_epoch", 0) <= clock:
                try:
                    self.verify_file(item, place)
                except Exception as exc:        # one file's trouble does not hold back the rest
                    failed(item, exc)
                else:
                    self.settle_backup(item)
        pending = [(name, item) for name, item in pending if item.get("backup_123")]
        if any(self.copy_on_its_way(item) for _, item in pending) or self.archive_upload_in_flight(state):
            return                      # one copy on its way at a time; 115 goes first
        for name, item in pending:
            place = self.backup_place(name, item)
            if item["backup_123"].get("next_attempt_epoch", 0) > clock:
                continue
            held = self.refusals.blocked(place["cloud_path"], time.time(), claim=True)
            if held is not None:
                self.log_backup_deferred(place)
                self.note_backup(item, held, clock, failed=False)
                return
            try:
                self.copy_file(name, item, place, self.backup_root)
            except Exception as exc:
                failed(item, exc)
                continue
            item["backup_123"].pop("failures", None)
            item["backup_123"].pop("next_attempt_epoch", None)
            item["backup_123"]["reason"] = "123 copy made from the 115 original; waiting for CD2 to report it Finished"
            self.save()
            return

    def verify_file(self, item: dict[str, Any], place: dict[str, Any] | None = None) -> None:
        place = item if place is None else place
        path = place["cloud_path"]
        listed = [upload for upload in self.client.upload_list(Path(path).name)
                  if upload.get("destPath") == path]
        # A task left behind by an earlier copy must not mask a newer Finished.
        for upload in sorted(listed, key=lambda upload: upload.get("statusEnum") == 5):
            self.observations.note(upload)
        queued = bool(listed) and all(upload.get("statusEnum") != 5 for upload in listed)
        upload = self.observations.get(path)
        if (upload.get("statusEnum") != 5 or upload.get("size") != item["size"]
                or upload.get("observed_at_epoch", 0) < place["copy_started_at_epoch"]):
            self.unfinished(item, place, upload, queued)
        remote = self.client.refresh(path)
        if place.get("cloud_object_id") and remote.get("id") != place["cloud_object_id"]:
            raise identity.ArchiveError("refreshed cloud object identity changed")
        proof = {"method": "CD2_FINISHED_AND_FORCE_REFRESH", "upload": upload,
                 "object": remote, "forceRefresh": True, "checked_at_epoch": time.time()}
        if not identity.proof_valid(proof, path=path, size=item["size"]):
            raise identity.ArchiveError("CD2 Finished/refreshed identity/size gate failed")
        # Bind the verified copy's own placement after refresh, never reuse the
        # spool inode/mtime for its legitimate create-only archive copy.
        target = self.mount / path.lstrip("/")
        content = {"size": item["size"], "sha256": item["sha256"],
                   "archive_fingerprint": place.get("archive_fingerprint")}
        archive_fingerprint = identity.validate_artifact(
            target, content,
            fingerprint_key="archive_fingerprint" if "archive_fingerprint" in place else None,
        )
        place["archive_fingerprint"] = archive_fingerprint
        place["cloud_object_id"] = remote["id"]
        place["proof"] = proof
        if place is not item:
            self.refusals.recovered(place, time.time())
        self.save()

    def archive_upload_in_flight(self, state: dict[str, Any]) -> bool:
        """A finalized segment is on its way to 115: copied and not proven yet, or not copied yet.

        A segment that has not been copied and is failing (its row carries an error) does not hold
        123 back, so one broken segment cannot keep every other one on the local disk."""
        for row in [self.archive["segments"].get(relative) or {} for relative in state.get("finalized", {})] + list(
                self.archive.get("rescued", {}).values()):      # a rescued recording's 115 upload shares the uplink too
            if row.get("phase") == "verified":
                continue
            if any(item.get("copy_complete") for item in (row.get("files") or {}).values()) or not row.get("error"):
                return True
        return False

    def verify_each(self, placements: list[tuple[dict[str, Any], dict[str, Any] | None]]) -> None:
        """Verify every placement; one unfinished copy does not hold back the rest.

        A contract failure is raised after the others were tried. A CD2/RPC
        failure stops at once (each further call would only wait out the same outage).
        """
        failed: identity.ArchiveError | None = None
        for item, place in placements:
            try:
                self.verify_file(item, place)
            except identity.ArchiveError as exc:
                failed = failed or exc
        if failed is not None:
            raise failed

    def lane_wants(self, relative: str, row: dict[str, Any]) -> set[str]:
        """The FLV/XML of this segment the clip lane still lacks (oci3_lane_spool_copy.sh).

        the channel's request— the host keeps one copy of a recording.  While the
        stream is live the copy waits, and eviction hands these files to the lane by renaming them
        (same disk, no second copy) instead of deleting them.  A day the lane does not copy (no day
        directory) or takes from another source (`.source` not "spool") wants nothing."""
        if self.lane_day(relative) is None:
            return set()
        return {name for name, item in row["files"].items()
                if not item.get("deleted") and name.endswith(LANE_FILES)
                and not ((self.lane_root / name).is_file()
                         and (self.lane_root / name).stat().st_size == item["size"])}

    def lane_day(self, relative: str) -> Path | None:
        """The lane's directory for this segment's day, when the lane copies that day from this spool."""
        if self.lane_root is None:
            return None
        day = self.lane_root / Path(relative).parent
        source = day / ".source"
        if (not day.is_dir() or day.is_symlink()
                or (source.exists() and source.read_text(encoding="utf-8").strip() != "spool")):
            return None
        return day

    def lane_unclaimed(self, relative: str) -> bool:
        """The clip lane has not yet made its directory for a day it is about to copy.

        oci3_lane_spool_copy.sh claims the newest two days of the spool as soon as they hold a video.  A segment
        handed over before that would leave the lane without the recording (「原始录播文件已经不见了，
        还得重新下」), so it stays until the day exists.  A day the script no longer looks at is not waited for."""
        if self.lane_root is None:
            return False
        day = Path(relative).parent
        if (self.lane_root / day).exists() or (self.lane_root / day).is_symlink():
            return False
        days = sorted(p.name for p in self.spool.iterdir() if p.is_dir() and not p.is_symlink()
                      and len(p.name) == 10 and p.name[:2] == "20" and p.name[4] == p.name[7] == "-")
        return day.name in days[-2:]

    def lane_holds_this_file(self, path: Path, name: str) -> bool:
        """The lane's name for this file is the same inode as the spool's."""
        if self.lane_root is None:
            return False
        target = self.lane_root / name
        if target.is_symlink() or not target.is_file():
            return False
        a, b = path.lstat(), target.stat()
        return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)

    def link_to_lane(self, state: dict[str, Any], relative: str, row: dict[str, Any], *,
                     disposition_refs: set[str] | None = None,
                     unsettled_before: dict[str, str] | None = None) -> None:
        """Give the lane a second name for the sealed video/chat instead of a second copy (one copy on disk).

        The lane reads the host's own recording while the mover still waits for 115 and 123 (123 can be
        refused for a day or two).  Spool and lane share a file system, so a hard link costs no space; the
        mover is its only writer, so the row's fingerprint is re-based together with the link.  Pieces whose
        local bytes a disposition binds (stub, truncated, successor) keep their inode untouched, and so does
        a piece whose predecessor is still unsettled (it may yet become a disposition's successor): the
        lane's script copies those the way it always did.  A lane copy that is already there (the script's)
        with the same SHA-256 is replaced by the link; one that differs is left to the handover.
        """
        if not any(not item.get("deleted") and name.endswith(LANE_FILES) for name, item in row["files"].items()):
            return
        day = self.lane_day(relative)
        refs = identity.disposition_references(state) if disposition_refs is None else disposition_refs
        unsettled = (identity.predecessor_awaiting_disposition(state, relative)
                     if unsettled_before is None else unsettled_before.get(relative))
        if day is None or relative in refs or unsettled:
            return
        for name, item in row["files"].items():
            if item.get("deleted") or not name.endswith(LANE_FILES):
                continue
            try:
                self.link_file(name, item, day)
            except (identity.ArchiveError, OSError) as exc:
                reason = f"{type(exc).__name__}: {exc}"
                if item.get("lane_link_error") != reason:
                    item["lane_link_error"] = reason
                    print(f"LANE_LINK_FAILED name={name} reason={reason}", flush=True)
                    self.save()
            else:
                if item.pop("lane_link_error", None) is not None:
                    self.save()

    def adopt_lane_link(self, name: str, item: dict[str, Any], *, rehash: bool) -> None:
        """Re-base a row's local fingerprint on the inode as the lane link left it, and mark the row."""
        path = self.spool / name
        current = identity.fingerprint(path, lane_linked=True)
        if (not identity.same_placement(current, item["local_fingerprint"], lane_linked=True)
                or (rehash and identity.sha256_file(path) != item["sha256"])):
            raise identity.ArchiveError("local file changed while linking it to the lane")
        item["lane_linked"] = True
        item["local_fingerprint"] = current
        item.pop("lane_copy", None)
        self.save()

    def link_file(self, name: str, item: dict[str, Any], day: Path) -> None:
        source, target = self.spool / name, self.lane_root / name
        temp = target.with_name("." + target.name + ".lanelink")
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise identity.ArchiveError("lane path is not a regular file")
        if temp.is_symlink() or temp.exists():
            # A crash between link() and the re-base: the spool inode's ctime/link count moved.
            leftover = temp.lstat()
            temp.unlink()
            if source.exists() and (leftover.st_dev, leftover.st_ino) == (source.lstat().st_dev, source.lstat().st_ino):
                self.adopt_lane_link(name, item, rehash=True)
        if not source.exists() or not same_file_system(source, day):
            return                      # evicted already, or another file system: the lane's script copies
        info = source.lstat()
        replaced = False
        if target.exists():
            held = target.stat()
            if (held.st_dev, held.st_ino) == (info.st_dev, info.st_ino):
                if not item.get("lane_linked"):
                    self.adopt_lane_link(name, item, rehash=True)     # crash after the rename
                return
            if held.st_size != item["size"] or held.st_nlink != 1:
                return                  # not a whole, unshared copy of this file: the handover decides
            seen = {"inode": held.st_ino, "size": held.st_size, "mtime_ns": held.st_mtime_ns}
            known = item.get("lane_copy")
            if not (isinstance(known, dict) and {key: known.get(key) for key in seen} == seen):
                known = {**seen, "same": identity.sha256_file(target) == item["sha256"]}
                item["lane_copy"] = known           # hashed once per copy, not on every pass
                self.save()
            if not known["same"]:
                return
            replaced = True
        if open_files([source]):
            raise identity.ArchiveError("sealed artifact is still open by a process")
        if not identity.local_placement_matches(source, item) or identity.sha256_file(source) != item["sha256"]:
            raise identity.ArchiveError("local file changed; not linked to the lane")
        owner = day.stat()
        os.link(source, temp)
        try:
            # Re-base first: from here on the inode's link count and ctime are the lane link's doing.
            self.adopt_lane_link(name, item, rehash=False)
            os.chown(temp, owner.st_uid, owner.st_gid)
            os.chmod(temp, 0o644)
            os.replace(temp, target)
        except BaseException:
            if temp.exists():
                temp.unlink()
            raise
        finally:
            if item.get("lane_linked"):
                item["local_fingerprint"] = identity.fingerprint(source, lane_linked=True)
        identity.fsync_dir(day)
        item.pop("lane_copy", None)
        append_event(self.events, {"event": "LANE_LINKED", "path": str(target), "size": item["size"],
                                   "sha256": item["sha256"], "replaced_copy": replaced,
                                   "checked_at_epoch": time.time()})
        print(f"LANE_LINKED name={name} replaced_copy={int(replaced)}", flush=True)
        self.save()

    def hand_to_lane(self, path: Path, name: str) -> None:
        """Rename the sealed file into the lane's day directory, owned like that directory."""
        assert self.lane_root is not None
        target = self.lane_root / name
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise identity.ArchiveError("lane path is not a regular file")
        owner = target.parent.stat()
        os.replace(path, target)
        os.chown(target, owner.st_uid, owner.st_gid)
        os.chmod(target, 0o644)
        identity.fsync_dir(target.parent)

    def evict(self, relative: str, row: dict[str, Any], names: list[str] | None = None) -> None:
        """Remove the local copy of the named files (default: every file of the segment).

        A file leaves once 115 holds the whole segment (the adapter then stops reading the local
        group) and the clip lane has it (its name for the file is the same inode, or the file is
        renamed into the lane's directory).  123 holds it back (one egress, 115 and 123 both from the
        host) unless backup_wait_waived: then the file is marked `backup_123` and made from the 115
        original later (backfill_123).  A file does
        not wait for the segment's other files, so a remux is not kept beside its source while the
        source is still uploading.  A segment bound to a connection stub is released whole on the same
        judgment; its receipt names 115, and 123 where it holds the file.
        """
        names = list(row["files"]) if names is None else names
        if not set(names) <= set(row["files"]):
            raise identity.ArchiveError("eviction names a file outside the segment")
        current = identity.read_json(self.state_path)
        if not identity.verified_segment(current, self.archive, relative):
            raise identity.ArchiveError("archive/adapter identity changed before eviction")
        if (any(not row["files"][name].get("deleted") for name in names)
                and identity.predecessor_awaiting_disposition(current, relative)):
            raise identity.ArchiveError("the piece before this one is not settled; eviction waits for it")
        if (any(not row["files"][name].get("deleted") for name in names) and self.lane_unclaimed(relative)):
            raise identity.ArchiveError("the clip lane has not taken this day yet; the local copy stays")
        release = row.get("disposition_release")
        disposition_refs = identity.disposition_references(current)
        all_deleted = all(item.get("deleted") for item in row["files"].values())
        any_deleted = any(item.get("deleted") for item in row["files"].values())
        if all_deleted:
            for name in names:
                path = self.spool / name
                if path.exists() or path.is_symlink():
                    raise identity.ArchiveError("deleted recording path reappeared")
        stubs = None
        if release is not None or relative in disposition_refs:
            # A connection stub's successor is released whole once every file
            # may leave; any other bound evidence keeps its local bytes only
            # while local physical files are still present and unreleased.
            stubs = (identity.stub_successor_rows(current, relative)
                     if (all_deleted or release is not None or self.backup_root is not None) else None)
            if stubs is None:
                if release is not None:
                    raise identity.ArchiveError("disposition changed after successor release")
                if any_deleted:
                    raise identity.ArchiveError("evicted segment referenced by disposition without release receipt")
                row["retained_reason"] = "ADAPTER_DISPOSITION_PHYSICAL_EVIDENCE"
                self.save()
                return
            if all_deleted and release is None:
                raise identity.ArchiveError("evicted segment referenced by disposition without release receipt")
        if stubs is not None and any(not item.get("deleted") and name not in names
                                     for name, item in row["files"].items()):
            raise identity.ArchiveError("a disposition successor is released whole; eviction deferred")
        if any(not row["files"][name].get("deleted") and not self.may_leave(name, row["files"][name]) for name in names):
            raise identity.ArchiveError("123 copy not verified and not waived; eviction deferred")
        wanted = self.lane_wants(relative, row)
        paths = [self.spool / name for name in names if not row["files"][name].get("deleted")]
        if paths and open_files(paths):
            raise identity.ArchiveError("local artifact is in use; eviction deferred")
        if stubs is not None:
            expected = {stub: stub_row["canonical_integrity"]["canonical_json_sha256"]
                        for stub, stub_row in stubs.items()}
            if release is None:
                # Persisted before any unlink, so validators always see either
                # the exact local file or this receipt.
                backed_up = {name for name, item in row["files"].items() if self.backup_proven(name, item)}
                release = identity.successor_release(row, relative, stubs, self.spool, backed_up)
                row["disposition_release"] = release
                row.pop("retained_reason", None)
                append_event(self.events, {"event": "DISPOSITION_SUCCESSOR_RELEASED",
                                           "relative": relative, "dispositions": expected,
                                           "checked_at_epoch": time.time()})
                self.save()
            elif not isinstance(release, dict) or release.get("dispositions") != expected:
                raise identity.ArchiveError("disposition changed after successor release")
        for name in names:
            item = row["files"][name]
            path = self.spool / name
            if item.get("deleted"):
                if path.exists() or path.is_symlink():
                    raise identity.ArchiveError("deleted recording path reappeared")
                continue
            if path.exists() or path.is_symlink():
                if (not identity.local_placement_matches(path, item)
                        or identity.sha256_file(path) != item["sha256"]):
                    raise identity.ArchiveError("local file changed before eviction")
                if open_files([path]) or not identity.local_placement_matches(path, item):
                    raise identity.ArchiveError("local file became active/changed before unlink")
                # Persist the authorization BEFORE unlink, then record the
                # observed result and df. A crash can resume the exact subset.
                item["delete_authorized"] = True
                self.mark_backup_pending(name, item)         # what 123 still owes, on the row before the bytes go
                append_event(self.events, {"event": "DELETE_AUTHORIZED", "path": str(path),
                                           "size": item["size"], "sha256": item["sha256"],
                                           "proof": item["proof"]})
                self.save()
                if name in wanted:
                    self.hand_to_lane(path, name)
                    item["handed_to_lane"] = True
                elif self.lane_holds_this_file(path, name):
                    # The lane's name is this very inode (link_to_lane). rename() of one hard link onto
                    # another does nothing, so the spool name is simply dropped: the lane keeps the only name.
                    path.unlink()
                    item["handed_to_lane"] = True
                else:
                    path.unlink()
                identity.fsync_dir(path.parent)
            elif not item.get("delete_authorized"):
                raise identity.ArchiveError("local file missing without deletion authorization")
            item["deleted"] = True
            append_event(self.events, {"event": "LOCAL_HANDED_TO_LANE" if item.get("handed_to_lane") else "LOCAL_DELETED",
                                       "path": str(path),
                                       "size": item["size"], "sha256": item["sha256"],
                                       "df": capacity(self.spool), "checked_at_epoch": time.time()})
            self.save()

    def rematerialize(self, relative: str, row: dict[str, Any], waiting: str) -> None:
        """Bring the files of an evicted piece back from their verified 115 copies.

        The piece before it (`waiting`) is a closed piece the adapter has not settled: a reconnect stub is
        classified from this piece's local source and MP4, and this piece left before that happened
        ().  With the files back the adapter classifies the stub on its ordinary pass
        and the piece is then released the ordinary way.  Each file is read once from the archive, checked
        against the sealed SHA and put back under its sealed mtime; the row describes the new local copy.
        """
        missing = [(name, item) for name, item in row["files"].items() if item.get("deleted")]
        need = sum(item["size"] for _, item in missing)
        if capacity(self.spool)["available_bytes"] < 8 * 1024**3 + need:
            raise identity.ArchiveError("no room to bring the piece back for the one before it")
        require_cloud_mount(self.mount, self.mount)
        for name, item in missing:
            path, source = self.spool / name, self.mount / item["cloud_path"].lstrip("/")
            if path.exists() or path.is_symlink():
                raise identity.ArchiveError("deleted recording path reappeared")
            if not identity.proof_valid(item.get("proof"), path=item["cloud_path"], size=item["size"]):
                raise identity.ArchiveError("the archived copy is not proven; the piece is not brought back")
            partial = path.with_name("." + path.name + ".back")
            digest = hashlib.sha256()
            with source.open("rb") as inp, partial.open("wb") as out:
                for chunk in iter(lambda: inp.read(1024 * 1024), b""):
                    digest.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if partial.stat().st_size != item["size"] or digest.hexdigest() != item["sha256"]:
                partial.unlink()
                raise identity.ArchiveError("the archived copy differs from the sealed SHA; nothing brought back")
            stamp = item["local_fingerprint"]["mtime_ns"]
            os.utime(partial, ns=(stamp, stamp))
            os.chmod(partial, 0o600)          # as the recorder writes them
            os.replace(partial, path)
            identity.fsync_dir(path.parent)
            previous = item["local_fingerprint"]
            item["local_fingerprint"] = identity.fingerprint(path)
            for key in ("deleted", "delete_authorized", "handed_to_lane", "lane_linked", "lane_copy"):
                item.pop(key, None)
            row["brought_back_for"] = waiting
            append_event(self.events, {"event": "LOCAL_BROUGHT_BACK", "path": str(path), "size": item["size"],
                                       "sha256": item["sha256"], "from": item["cloud_path"], "for": waiting,
                                       "previous_local_fingerprint": previous, "checked_at_epoch": time.time()})
            self.save()

    def _verify_settled(self, state: dict[str, Any], relative: str, row: dict[str, Any],
                        names: list[str], disposition_refs: set[str]) -> bool:
        """Fast integrity pass for a verified segment whose local artifacts are all already deleted.

        Avoids re-reading adapter-state.json per segment (evict()'s pre-unlink freshness guard)
        and skips live-only work (lane linking, 123 copying, upload verification) while keeping
        every post-deletion invariant: adapter/archive agreement, refusal of reappeared spool paths,
        and bidirectional disposition-release consistency.  Local bytes are already gone here, so
        this path never marks ADAPTER_DISPOSITION_PHYSICAL_EVIDENCE.
        """
        if not identity.verified_segment(state, self.archive, relative):
            raise identity.ArchiveError("archive/adapter identity changed before eviction")
        for name in names:
            path = self.spool / name
            if path.exists() or path.is_symlink():
                raise identity.ArchiveError("deleted recording path reappeared")
        release = row.get("disposition_release")
        if release is not None or relative in disposition_refs:
            stubs = identity.stub_successor_rows(state, relative)
            if release is None:
                raise identity.ArchiveError("evicted segment referenced by disposition without release receipt")
            expected = ({stub: stub_row["canonical_integrity"]["canonical_json_sha256"]
                         for stub, stub_row in stubs.items()} if stubs is not None else None)
            if not isinstance(release, dict) or expected is None or release.get("dispositions") != expected:
                raise identity.ArchiveError("disposition changed after successor release")
        recovered = (any([row.pop(k, None) is not None
                          for k in ("error", "reason", "next_attempt_epoch", "waiting_for")])
                     or bool(row.get("failures")))
        row["failures"] = 0
        if recovered:
            self.save()
        return True

    def tick(self, now: float | None = None, *, save_heartbeat: bool = True) -> None:
        supplied_now = now
        now = time.time() if now is None else now
        state = identity.read_json(self.state_path)
        disposition_refs = identity.disposition_references(state)
        unsettled_before = identity.unsettled_predecessors(state)
        for relative in sorted(state.get("finalized", {})):
            row = self.archive["segments"].get(relative)
            if row and row.get("next_attempt_epoch", 0) > now:
                continue
            try:
                identity.sealed_ledger(state, relative)
                row = (row if row and row.get("phase") != "unprepared"
                       else self.prepare(state, relative))
                names = identity.artifact_paths(relative)
                if (row["phase"] == "verified" and "disposition_release" not in row
                        and any(row["files"][name].get("deleted") for name in names)):
                    unsettled = unsettled_before.get(relative)
                    if unsettled:
                        self.rematerialize(relative, row, unsettled)
                live = [name for name in names if not row["files"][name].get("deleted")]
                if row["phase"] == "verified" and not live:
                    if self._verify_settled(state, relative, row, names, disposition_refs):
                        continue
                if (row["phase"] == "verified" and row.get("retained_reason")
                        and relative in disposition_refs
                        and (self.backup_root is None
                             or identity.stub_successor_rows(state, relative) is None)
                        and (self.backup_root is None
                             or all(self.backup_proven(name, row["files"][name]) for name in live))):
                    # Kept local only as adapter evidence, so nothing here will
                    # be deleted: do not re-read the archived copies through
                    # CD2 on every tick (that re-downloaded ~2 GiB forever).
                    continue
                self.link_to_lane(state, relative, row,
                                  disposition_refs=disposition_refs,
                                  unsettled_before=unsettled_before)
                if row["phase"] != "verified":
                    for name in names:
                        item = row["files"][name]
                        if not item.get("copy_complete"):
                            self.copy_file(name, item)
                if row["phase"] != "verified":
                    # Verification needs authenticated CD2 evidence; copying
                    # each sealed artifact does not. One file CD2 has not
                    # reported does not block proving the rest of the group.
                    self.verify_each([(row["files"][name], None) for name in names])
                    row["phase"] = "verified"
                    row.pop("error", None)
                    row.pop("reason", None)
                    self.save()
                    rechecked = True
                else:
                    rechecked = False
                # the channel's request— 123 starts only once 115 holds this segment and no other 115 upload
                # is in flight (never share the uplink); files already evicted (before the backup existed) are not required.
                if (self.backup_root is not None
                        and any(not (row["files"][name].get("backup") or {}).get("copy_complete") for name in live)
                        and not self.archive_upload_in_flight(state)):
                    for name in live:
                        item = row["files"][name]
                        place = self.backup_place(name, item)
                        # Inside a refusal window nothing new goes to CD2; the verify below says why.
                        if not place.get("copy_complete"):
                            if self.refusals.blocked(place["cloud_path"], time.time(), claim=True) is None:
                                self.copy_file(name, item, place, self.backup_root)
                            else:
                                self.log_backup_deferred(place)
                # 123 is checked before any 115 re-check, so waiting for the
                # backup upload does not re-read the 115 copies on each retry.
                # A backup proven once stays proven; 115 stays the archive of
                # record and is re-checked right before deletion.
                held: identity.ArchiveError | None = None
                if self.backup_root is not None:
                    try:
                        self.verify_each([(row["files"][name], self.backup_place(name, row["files"][name]))
                                          for name in live if not self.backup_proven(name, row["files"][name])])
                    except identity.ArchiveError as exc:
                        held = exc
                    for name in live:       # a file brought back from 115 may carry a mark 123 has since settled
                        if self.backup_proven(name, row["files"][name]):
                            self.settle_backup(row["files"][name])
                # Each file leaves on its own two proofs (evict); copies still on their way keep the segment in the retry loop.
                # 123 holds the host's copy back unless backup_wait_waived says it need not (refusal window, stall retries used
                # up, spool disk low): then 115 and the lane decide and `backup_123` is marked.  A disposition successor goes whole.
                whole = relative in disposition_refs
                ready = [name for name in live if self.may_leave(name, row["files"][name])]
                waits_for_123 = [name for name in live if name not in ready]
                if held is not None and whole and (waits_for_123 or identity.stub_successor_rows(state, relative) is None):
                    raise held      # whole or not at all; bound physical evidence waits on 123 as before
                waiting = live and unsettled_before.get(relative)
                if waiting:
                    # Not an error and not retried with a re-read of the 115 copies: the adapter settles the
                    # piece before this one at the end of the stream, from this piece's local files.
                    if row.get("waiting_for") != waiting or row.get("error"):
                        row["waiting_for"] = waiting
                        for key in ("error", "reason", "next_attempt_epoch"):
                            row.pop(key, None)
                        self.save()
                    continue
                cleared_waiting = row.pop("waiting_for", None) is not None
                wanted = set() if whole else self.lane_wants(relative, row)
                # What frees the disk goes first: a file the lane takes over is only renamed.
                # (a file the lane already holds by hard link is only unlinked here: nothing is freed)
                ready.sort(key=lambda name: name in wanted or bool(row["files"][name].get("lane_linked")))
                if not rechecked:
                    # A retry after verification/crash obtains a new refreshed
                    # listing before deleting any remaining local preimage; one
                    # drifted archive copy keeps every file of this pass local.
                    for name in ready:
                        self.verify_file(row["files"][name])
                # Files already gone stay in the pass: evict refuses a path that reappeared.
                self.evict(relative, row, [name for name in names if name not in live] + ready)
                if held is not None and waits_for_123:
                    raise held
                # Only a row that was failing needs rewriting; saving every row each pass rewrote the whole ledger per segment.
                recovered = (cleared_waiting
                             or any([row.pop(k, None) is not None
                                     for k in ("error", "reason", "next_attempt_epoch", "waiting_for")])
                             or bool(row.get("failures")))
                row["failures"] = 0
                if recovered:
                    self.save()
            except Exception as exc:
                row = row or self.archive["segments"].setdefault(relative, {"phase": "unprepared"})
                row["failures"] = min(16, row.get("failures", 0) + 1)
                retry_from = time.time() if supplied_now is None else now
                row["next_attempt_epoch"] = retry_from + min(300, 5 * 2**(row["failures"] - 1))
                row["error"] = type(exc).__name__
                row.pop("reason", None)
                # Local contract errors have safe, concrete messages. Network
                # exceptions may contain authentication/URL details: omit them.
                if isinstance(exc, identity.ArchiveError):
                    row["reason"] = str(exc)
                elif isinstance(exc, CD2Error):
                    # The health audit already consumes this safe string field;
                    # do not lose the cause after a unary verification failure.
                    row["reason"] = error_code(exc)
                self.save()
        clock = time.time() if supplied_now is None else now
        rescued and rescued.archive(self, state, supplied_now)
        try:
            self.backfill_123(state, clock)
        except Exception as exc:        # never stops the next pass; each file's reason is on its own row
            print(f"BACKUP_123_BACKFILL_RETRY error={type(exc).__name__}", flush=True)
        if save_heartbeat:
            self.save()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disk-guard-only", action="store_true")
    parser.add_argument("--spool", type=Path, default=identity.SPOOL_ROOT / identity.ROOM)
    parser.add_argument("--state-path", type=Path, default=identity.STATE_DIR / "adapter-state.json")
    parser.add_argument("--archive-state", type=Path, default=identity.ARCHIVE_STATE)
    parser.add_argument("--cd2-endpoint", default="http://127.0.0.1:19798")
    parser.add_argument("--cd2-token-file", type=Path, default=Path("/opt/bilive/recording/cd2-token"))
    parser.add_argument("--rescue-root", type=Path, default=None, help="the lane's direct recordings of this room (rescued gaps): archived like a sealed one")
    parser.add_argument("--lane-root", type=Path, default=None,
                        help="clip lane copy of this room (oci3_lane_spool_copy.sh); what it lacks is handed to it on eviction")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    require_local_spool(args.spool)
    disk_guard(args.spool)
    if args.disk_guard_only:
        return 0
    args.archive_state.parent.mkdir(parents=True, exist_ok=True)
    with args.archive_state.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client = CD2Status(GrpcWeb(args.cd2_endpoint, args.cd2_token_file))
        observations = UploadObservations(client, args.archive_state.with_name("cd2-uploads.json"),
                                          roots=(identity.ARCHIVE_ROOT, identity.BACKUP_ROOT))
        threading.Thread(target=observations.watch, daemon=True).start()
        mover = Mover(spool=args.spool, archive_root=identity.ARCHIVE_ROOT,
                      state_path=args.state_path, archive_path=args.archive_state,
                      client=client, observations=observations,
                      backup_root=identity.BACKUP_ROOT, lane_root=args.lane_root, rescue_root=args.rescue_root)
        last_capacity_check = 0.0
        last_heartbeat = 0.0
        while True:
            now = time.time()
            if now - last_capacity_check >= 60:
                disk_guard(args.spool)
                last_capacity_check = now
            heartbeat_due = now - last_heartbeat >= 60
            try:
                # Watch starts first to catch rapid Finished events, but its
                # readiness is not a prerequisite for create-only copying.
                # Missed events require upload_list evidence or retain local.
                mover.tick(save_heartbeat=heartbeat_due)
                if heartbeat_due:
                    last_heartbeat = now
            except Exception as exc:
                print(f"SPOOL_RETRY error={type(exc).__name__}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
