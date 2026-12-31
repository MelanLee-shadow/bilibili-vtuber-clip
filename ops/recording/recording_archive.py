"""Shared recording identity and local-to-CD2 placement contract.

The adapter's CLOSED/finalized ledgers remain the seal authority.  Moving a
file changes its placement, never its room/date/stem or content identity.
This module deliberately performs no cloud I/O.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
from typing import Any

try:
    from ops.recording.recording_topology import load_topology
except ModuleNotFoundError:
    from recording_topology import load_topology

TOPOLOGY = load_topology()
ROOM = TOPOLOGY.room
SPOOL_ROOT = TOPOLOGY.spool_root
CLOUD_MOUNT = TOPOLOGY.cloud_mount
ARCHIVE_ROOT = TOPOLOGY.archive_root
BACKUP_ROOT = TOPOLOGY.backup_root
STATE_DIR = TOPOLOGY.state_dir
ARCHIVE_STATE = STATE_DIR / "archive-state.json"
ARCHIVE_SCHEMA = "recording-local-first-archive.v1"
SUFFIXES = (".flv", ".xml", ".jsonl", ".meta.json", ".mp4")
# A recording the clip lane made itself (src/autoslice/manual_lane/replay_land.py, from the official replay or another recorder's copy) is
# a flv, an xml and one of these provenance files, landed beside each other; there is no adapter ledger for it.  The lane's own constants
# (discover_media.REPLAY_SUFFIX / COPY_SUFFIX) are these two words: tests/manual_lane/test_replay_rescue_archive.py holds them equal.
RESCUE_SUFFIXES = (".replay-provenance.json", ".copy-provenance.json")
RESCUE_SCHEMA = "replay-gap-fill-provenance.v1"
# What the mover leaves beside a rescued video once `Mover.may_leave` says every file of it may go (115 holds it, and 123 or a waiver):
# the lane deletes its own copy (auto_run.reclaim_recordings, discover_media.copy_direct) only where this is.
RECEIPT_SUFFIX = ".archive-receipt.json"
RECEIPT_SCHEMA = "rescued-recording-archive-receipt.v1"


class ArchiveError(ValueError):
    pass


def relative_flv(value: str, room: str = ROOM) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        rf"20\d{{2}}-\d{{2}}-\d{{2}}/{re.escape(str(room))}_20\d{{6}}-\d{{2}}-\d{{2}}-\d{{2}}\.flv", value
    ):
        raise ArchiveError("invalid recording relative path")
    return value


def artifact_paths(relative: str, room: str = ROOM) -> list[str]:
    stem = relative_flv(relative, room)[:-4]
    return [stem + suffix for suffix in SUFFIXES]


def rescued_artifacts(root: Path, relative: str, room: str = ROOM) -> list[str] | None:
    """The artifacts (relative names: the flv, its xml, its provenance file) of a rescued recording that is wholly there under `root`, or
    None: no provenance of the lane's schema naming this stem, or no flv or xml beside it, is a landing that is not finished (or is not a
    rescued recording), and nothing of it is archived.  Their content is checked against the provenance when the archive row is made."""
    stem = relative_flv(relative, room)[:-4]
    provenance = [root / (stem + suffix) for suffix in RESCUE_SUFFIXES if (root / (stem + suffix)).is_file()]
    if len(provenance) != 1:
        return None
    try:
        doc = read_json(provenance[0])
    except ArchiveError:
        return None
    if doc.get("schema") != RESCUE_SCHEMA or doc.get("stem") != PurePosixPath(stem).name:
        return None
    names = [relative, stem + ".xml", provenance[0].relative_to(root).as_posix()]
    return names if all((root / name).is_file() and not (root / name).is_symlink() for name in names) else None


def cloud_path(relative: str, *, archive_root: Path = ARCHIVE_ROOT,
               mount: Path = CLOUD_MOUNT, room: str = ROOM) -> str:
    parsed = PurePosixPath(relative)
    if parsed.is_absolute() or ".." in parsed.parts or len(parsed.parts) != 2:
        raise ArchiveError("invalid artifact path")
    return "/" + (archive_root / str(room) / relative).relative_to(mount).as_posix()


def read_json(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ArchiveError(f"not a regular JSON file: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ArchiveError(f"unreadable JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ArchiveError("JSON must be an object")
    return value


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".archive-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        fsync_dir(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_consumer_state(path: Path, *, primary: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read old direct-115 history beside the new capture ledger, without writes.

    Capture and eviction always use the unmerged new ledger. Only downstream
    historical media readers use this view; overlapping identities fail closed.
    """
    state = dict(read_json(path) if primary is None else primary)
    if path.parent.name != TOPOLOGY.state_dir.name:
        return state
    legacy = path.parent.parent / TOPOLOGY.legacy_state_dirs[-1].name / "adapter-state.json"
    if not legacy.exists():
        return state
    old = read_json(legacy)
    if old.get("schema_version") != state.get("schema_version"):
        raise ArchiveError("legacy/current adapter schemas disagree")
    for field in ("webhook_files", "finalized", "source_dispositions",
                  "source_disposition_identity_rebinds", "source_disposition_identity_rebind_tasks"):
        historical, current = old.get(field, {}), state.get(field, {})
        if not isinstance(historical, dict) or not isinstance(current, dict):
            raise ArchiveError("legacy/current adapter ledger is malformed")
        for key in historical.keys() & current.keys():
            if historical[key] != current[key]:
                raise ArchiveError("legacy/current recording identity overlaps: " + key)
        state[field] = {**historical, **current}
    return state


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fingerprint(path: Path, *, lane_linked: bool = False) -> dict[str, int]:
    """lstat identity of a regular file; one name only, except a file the clip lane shares.

    A row marked lane_linked (recording_spool_mover.Mover.link_to_lane) may carry the lane's second name
    (st_nlink 2), or have lost it again (1): the lane removes its copy of a day when it is done with it.
    """
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink not in ((1, 2) if lane_linked else (1,)):
        raise ArchiveError(f"not a single-link regular file: {path}")
    return {"size": info.st_size, "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns, "inode": info.st_ino, "device": info.st_dev}


def _fingerprint_of(path: Path, lane_linked: bool) -> dict[str, int]:
    return fingerprint(path, lane_linked=True) if lane_linked else fingerprint(path)


def same_placement(current: dict[str, int], recorded: Any, *, lane_linked: bool = False) -> bool:
    """Whether a fingerprint still describes the recorded placement.

    Adding or dropping the lane's name changes the inode's ctime without touching the bytes, so a
    lane_linked row is held to inode/device/size/mtime plus the SHA-256 every consumer rehashes.
    """
    if not isinstance(recorded, dict):
        return False
    skip = {"ctime_ns"} if lane_linked else set()
    return ({k: v for k, v in current.items() if k not in skip}
            == {k: v for k, v in recorded.items() if k not in skip})


def local_placement_matches(path: Path, item: dict[str, Any]) -> bool:
    """The local file of an archive row is the one recorded in it (raises if it is not a regular file)."""
    lane_linked = bool(item.get("lane_linked"))
    return same_placement(_fingerprint_of(path, lane_linked), item.get("local_fingerprint"),
                          lane_linked=lane_linked)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_artifact(path: Path, item: dict[str, Any], *,
                      fingerprint_key: str | None = None) -> dict[str, int]:
    """Revalidate recorded content plus the fingerprint of this placement.

    The local and archive copies share a SHA, but have different legitimate
    inode/device/time bindings. Each is compared to its own saved placement;
    a cache keyed only by stat must not hide a same-size rewrite.
    CD2's FUSE renumbers the inode of an unchanged cloud object (
    53 -> 878 with the same object id, size, mtime and ctime), so the archive
    placement is bound by its other fields plus the full rehash below.
    """
    lane_linked = fingerprint_key == "local_fingerprint" and bool(item.get("lane_linked"))
    before = _fingerprint_of(path, lane_linked)
    recorded = item.get(fingerprint_key) if fingerprint_key is not None else None
    placement_only = {"inode"} if fingerprint_key == "archive_fingerprint" else set()
    if fingerprint_key is None:
        moved = False
    elif lane_linked:
        moved = not same_placement(before, recorded, lane_linked=True)
    else:
        moved = (not isinstance(recorded, dict)
                 or {k: v for k, v in before.items() if k not in placement_only}
                 != {k: v for k, v in recorded.items() if k not in placement_only})
    if before["size"] != item["size"] or moved:
        raise ArchiveError(f"artifact fingerprint drifted: {path}")
    if (not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", "")))
            or sha256_file(path) != item["sha256"]):
        raise ArchiveError(f"artifact SHA-256 drifted: {path}")
    if not same_placement(_fingerprint_of(path, lane_linked), before, lane_linked=lane_linked):
        raise ArchiveError(f"artifact drifted while hashing: {path}")
    return before


def sealed_ledger(state: dict[str, Any], relative: str) -> dict[str, Any]:
    """Use exactly the adapter's native FileClosed + finalized binding.

    N100 imports have their own natural-seal provenance in the finalized row;
    no synthetic webhook is required for those rows.
    """
    relative_flv(relative)
    row = state.get("finalized", {}).get(relative)
    if not isinstance(row, dict) or not row.get("finalized_at"):
        raise ArchiveError("recording has not been finalized by adapter")
    evidence = state.get("webhook_files", {}).get(relative)
    imported = row.get("source_authority") == "N100_115_ARCHIVE_STATE_NATURAL_SEAL"
    if not imported and (not isinstance(evidence, dict) or evidence.get("status") != "CLOSED"
                         or evidence.get("file_size") != row.get("source_size")):
        raise ArchiveError("recording lacks matching adapter FileClosed evidence")
    if not re.fullmatch(r"[0-9a-f]{64}", str(row.get("target_sha256", ""))):
        raise ArchiveError("finalized MP4 has no SHA-256")
    return row


def proof_valid(proof: Any, *, path: str, size: int) -> bool:
    if not isinstance(proof, dict):
        return False
    upload, remote = proof.get("upload", {}), proof.get("object", {})
    if not isinstance(upload, dict) or not isinstance(remote, dict):
        return False
    return (
        proof.get("method") == "CD2_FINISHED_AND_FORCE_REFRESH"
        and upload.get("destPath") == path and upload.get("size") == size
        and upload.get("statusEnum") == 5 and upload.get("errorMessage", "") == ""
        and bool(upload.get("key"))
        and proof.get("forceRefresh") is True
        and remote.get("fullPathName") == path and remote.get("size") == size
        and bool(remote.get("id")) and remote.get("isDirectory") is False
        and remote.get("isCloudFile") is True
        and isinstance(proof.get("checked_at_epoch"), (float, int))
    )


def verified_segment(state: dict[str, Any], archive: dict[str, Any], relative: str) -> bool:
    """A persistent, local receipt usable by adapter and downstream readers."""
    try:
        ledger = sealed_ledger(state, relative)
        row = archive["segments"][relative]
        if archive.get("schema_version") != ARCHIVE_SCHEMA or row.get("phase") != "verified":
            return False
        files = row["files"]
        expected_names = artifact_paths(relative)
        if set(files) != set(expected_names):
            return False
        prefix = "/" + (ARCHIVE_ROOT / str(ROOM)).relative_to(CLOUD_MOUNT).as_posix() + "/"
        for name, item in files.items():
            expected_path = prefix + name
            if (item.get("cloud_path") != expected_path
                    or not isinstance(item.get("archive_fingerprint"), dict)
                    or item["archive_fingerprint"].get("size") != item["size"]
                    or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", "")))
                    or not proof_valid(item.get("proof"), path=expected_path, size=item["size"])):
                return False
        return (files[relative]["size"] == ledger["source_size"]
                and files[relative[:-4] + ".mp4"]["sha256"] == ledger["target_sha256"])
    except (KeyError, TypeError, ArchiveError):
        return False


def archive_date_issues(state: dict[str, Any], archive: dict[str, Any], date: str) -> list[str]:
    """Only archived OCI3 native pieces can enter the cloud consumer lane."""
    issues = []
    for relative, evidence in state.get("webhook_files", {}).items():
        if relative.split("/", 1)[0] != date:
            continue
        disposition = state.get("source_dispositions", {}).get(relative, {})
        if (str(disposition.get("status", "")).startswith("IGNORED")
                or disposition.get("action") == "IGNORED_TRUNCATED_RECONNECT_FRAGMENT"):
            continue
        if not isinstance(evidence, dict) or not verified_segment(state, archive, relative):
            issues.append(relative)
    return sorted(issues)


def predecessor_awaiting_disposition(state: dict[str, Any], relative: str) -> str | None:
    """The piece recorded right before this one, in the same session, that the adapter has not settled yet.

    A short piece at the start of a connection may be a reconnect stub.  The adapter classifies it at the end of
    the stream, against this piece's local source and MP4 (bililive_recorder_adapter.build_connection_stub_disposition).
    If they are gone by then the stub can never be classified and is re-muxed, and fails, on every pass
    (and the first piece was short and left the host before the stream ended).  So a piece
    stays local while the one before it is closed and neither finalized nor given a disposition.
    """
    events = state.get("webhook_files") or {}
    mine = events.get(relative)
    session = mine.get("session_id") if isinstance(mine, dict) else None
    earlier = [name for name in events if name < relative]      # names carry the opening time
    if not session or not earlier:
        return None
    before = max(earlier)
    evidence = events[before]
    if (not isinstance(evidence, dict) or evidence.get("session_id") != session
            or evidence.get("status") != "CLOSED" or before in state.get("finalized", {})
            or before in state.get("source_dispositions", {})):
        return None
    return before


def unsettled_predecessors(state: dict[str, Any]) -> dict[str, str]:
    """Map each piece to its immediately preceding same-session CLOSED unsettled piece.

    Equivalent to calling ``predecessor_awaiting_disposition(state, relative)`` for every piece,
    computed once per pass in O(N) when no piece is unsettled (O(N log N) otherwise) instead of O(N^2).
    """
    events = state.get("webhook_files") or {}
    if not events:
        return {}
    finalized = state.get("finalized") or {}
    dispositions = state.get("source_dispositions") or {}
    if not any(isinstance(ev, dict) and ev.get("status") == "CLOSED"
               and name not in finalized and name not in dispositions
               for name, ev in events.items()):
        return {}
    ordered = sorted(events)
    result: dict[str, str] = {}
    for prev, curr in zip(ordered, ordered[1:]):
        prev_ev, curr_ev = events[prev], events[curr]
        if (isinstance(prev_ev, dict) and isinstance(curr_ev, dict)
                and curr_ev.get("session_id")
                and prev_ev.get("session_id") == curr_ev.get("session_id")
                and prev_ev.get("status") == "CLOSED"
                and prev not in finalized
                and prev not in dispositions):
            result[curr] = prev
    return result


def disposition_references(state: dict[str, Any]) -> set[str]:
    """Physical evidence for dispositions must keep its original placement.

    These rare recovery pieces can be archived, but their local bytes remain
    bound to the adapter's existing physical-evidence validation contract.
    """
    protected: set[str] = set()
    for relative, row in state.get("source_dispositions", {}).items():
        protected.add(relative)
        # Existing typed dispositions contain exact successor relative paths
        # and/or absolute evidence paths. Collect only known recording names.
        def visit(value: Any) -> None:
            if isinstance(value, dict):
                for child in value.values():
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
            elif isinstance(value, str):
                if not any(suffix in value for suffix in SUFFIXES):
                    return
                parts = PurePosixPath(value).parts
                if len(parts) >= 2:
                    candidate = "/".join(parts[-2:])
                    for suffix in SUFFIXES:
                        if candidate.endswith(suffix):
                            try:
                                protected.add(relative_flv(candidate[:-len(suffix)] + ".flv"))
                            except ArchiveError:
                                pass
        visit(row)
    return protected


CONNECTION_STUB_SCHEMA = "recording-connection-stub.v1"
SUCCESSOR_RELEASE_SCHEMA = "recording-disposition-successor-release.v1"
SUCCESSOR_RELEASE_POLICY = "LOCAL_SUCCESSOR_REPLACED_BY_VERIFIED_115_AND_123_COPIES"
# 115 verified; 123 owed for at least one file (the receipt names no 123 object for it, and backfill_123 makes it later).
SUCCESSOR_RELEASE_POLICY_123_OWED = "LOCAL_SUCCESSOR_REPLACED_BY_VERIFIED_115_COPY_123_OWED"
SUCCESSOR_ROLES = {"successor_source": ".flv", "successor_mp4": ".mp4"}
STAT_KEYS = ("size_bytes", "mtime_ns", "ctime_ns", "device", "inode", "mode")


def canonical_sha256(payload: dict[str, Any]) -> str:
    """The adapter's canonical JSON digest (same encoding as its receipts)."""
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def disposition_stat(path: Path) -> dict[str, int]:
    """The fingerprint a disposition binds: lstat of a regular file, with mode."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ArchiveError(f"not a regular file: {path}")
    return {"size_bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
            "device": info.st_dev, "inode": info.st_ino, "mode": stat.S_IMODE(info.st_mode)}


def _as_local_fingerprint(binding: dict[str, Any]) -> dict[str, Any]:
    return {"size": binding.get("size_bytes"),
            **{key: binding.get(key) for key in ("mtime_ns", "ctime_ns", "inode", "device")}}


def stub_successor_rows(state: dict[str, Any], relative: str) -> dict[str, dict[str, Any]] | None:
    """Connection-stub rows that reference this segment only as their successor.

    None when any other row (truncated, untyped, or one carrying FUSE rebind
    state) references it: that evidence keeps its local placement.
    """
    rows: dict[str, dict[str, Any]] = {}
    rebinds = state.get("source_disposition_identity_rebinds") or {}
    tasks = state.get("source_disposition_identity_rebind_tasks") or {}
    for stub, row in state.get("source_dispositions", {}).items():
        if relative not in disposition_references({"source_dispositions": {stub: row}}):
            continue
        session = row.get("session") if isinstance(row, dict) else None
        if (stub == relative or not isinstance(session, dict)
                or row.get("schema_version") != CONNECTION_STUB_SCHEMA
                or session.get("successor_relative_path") != relative
                or not isinstance(row.get("canonical_integrity"), dict)
                or rebinds.get(stub) or stub in tasks):
            return None
        rows[stub] = row
    return rows or None


def successor_release(row: dict[str, Any], relative: str, stubs: dict[str, dict[str, Any]],
                      spool: Path, backed_up: set[str]) -> dict[str, Any]:
    """The receipt written before a disposition-bound successor is evicted.

    It binds the exact local stat the disposition recorded to the archive
    row's SHA, its verified 115 object and, for each file in `backed_up`, its
    verified 123 object; a file 123 does not hold yet names none (backfill_123
    makes it later, and the receipt stays valid). Bytes are rehashed by
    the eviction loop right before each unlink.
    """
    files = {}
    for role, suffix in SUCCESSOR_ROLES.items():
        name = relative[:-4] + suffix
        item = row["files"][name]
        local = disposition_stat(spool / name)
        if item.get("deleted") or _as_local_fingerprint(local) != item["local_fingerprint"]:
            raise ArchiveError("local successor changed since archival")
        for stub_row in stubs.values():
            binding = stub_row["session"][role]
            if (any(binding.get(key) != local[key] for key in STAT_KEYS)
                    or binding.get("sha256") not in (None, item["sha256"])):
                raise ArchiveError("local successor differs from its disposition binding")
        backup = item["backup"] if name in backed_up else {}
        files[name] = {"role": role, "local": local, "sha256": item["sha256"],
                       "cloud_path": item["cloud_path"], "cloud_object_id": item["cloud_object_id"],
                       "backup_cloud_path": backup.get("cloud_path"),
                       "backup_cloud_object_id": backup.get("cloud_object_id")}
    owed = any(file["backup_cloud_object_id"] is None for file in files.values())
    receipt = {"schema_version": SUCCESSOR_RELEASE_SCHEMA,
               "policy": SUCCESSOR_RELEASE_POLICY_123_OWED if owed else SUCCESSOR_RELEASE_POLICY,
               "successor_relative_path": relative,
               "dispositions": {stub: stub_row["canonical_integrity"]["canonical_json_sha256"]
                                for stub, stub_row in stubs.items()},
               "files": files}
    receipt["canonical_integrity"] = {"algorithm": "sha256",
                                      "canonical_json_sha256": canonical_sha256(receipt)}
    return receipt


def released_successor(archive: dict[str, Any], *, finalized: dict[str, Any],
                       webhook_files: dict[str, Any], stub: str, row: dict[str, Any],
                       role: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """(binding, archive item) for a successor file the mover released, else None.

    Callers use it only when the local file is gone. The binding is the
    exact pre-deletion stat plus SHA; the item names the verified 115 copy.
    """
    successor = (row.get("session") or {}).get("successor_relative_path")
    segment = archive.get("segments", {}).get(successor) if isinstance(successor, str) else None
    release = segment.get("disposition_release") if isinstance(segment, dict) else None
    if release is None:
        return None
    if not isinstance(release, dict) or not isinstance(release.get("files"), dict):
        raise ArchiveError("disposition successor release receipt is invalid")
    unsigned = {key: value for key, value in release.items() if key != "canonical_integrity"}
    name = successor[:-4] + SUCCESSOR_ROLES[role]
    entry = release["files"].get(name)
    if (not isinstance(entry, dict)
            or release.get("canonical_integrity") != {"algorithm": "sha256",
                                                      "canonical_json_sha256": canonical_sha256(unsigned)}
            or release.get("schema_version") != SUCCESSOR_RELEASE_SCHEMA
            or release.get("policy") not in (SUCCESSOR_RELEASE_POLICY, SUCCESSOR_RELEASE_POLICY_123_OWED)
            or release.get("successor_relative_path") != successor
            or (release.get("dispositions") or {}).get(stub)
            != (row.get("canonical_integrity") or {}).get("canonical_json_sha256")):
        raise ArchiveError("disposition successor release receipt is invalid")
    if not verified_segment({"finalized": finalized, "webhook_files": webhook_files}, archive, successor):
        raise ArchiveError("released successor is not a verified archive segment")
    item = segment["files"][name]
    backup = item.get("backup") or {}
    local = entry.get("local") or {}
    # A 123 object the receipt names must still be the archive row's. One it does not name was owed at release and
    # may be on the row by now (backfill_123): the receipt binds 115 and the bytes, not today's 123 state.
    owed = entry.get("backup_cloud_path") is None and entry.get("backup_cloud_object_id") is None
    if (entry.get("role") != role or not item.get("delete_authorized")
            or entry.get("sha256") != item["sha256"]
            or set(local) != set(STAT_KEYS) or _as_local_fingerprint(local) != item["local_fingerprint"]
            or entry.get("cloud_path") != item["cloud_path"]
            or entry.get("cloud_object_id") != item["cloud_object_id"]
            or (owed and release["policy"] != SUCCESSOR_RELEASE_POLICY_123_OWED)
            or (not owed and (entry.get("backup_cloud_path") != backup.get("cloud_path")
                              or not entry.get("backup_cloud_object_id")
                              or entry.get("backup_cloud_object_id") != backup.get("cloud_object_id")
                              or not proof_valid(backup.get("proof"), path=backup.get("cloud_path"),
                                                 size=item["size"])))):
        raise ArchiveError("released successor differs from its archive receipt")
    return {**local, "sha256": item["sha256"]}, item


def released_successors(archive: dict[str, Any], *, finalized: dict[str, Any],
                        webhook_files: dict[str, Any], stub: str, row: dict[str, Any],
                        record_root: Path, identity_rebinds: Any = None,
                        recheck_cloud: bool = False) -> dict[str, dict[str, Any]]:
    """Release bindings for successor files missing from their disposition placement.

    With recheck_cloud (the inventory, unless its cloud-date pass already did
    it), each released file's verified 115 copy is rehashed against its own
    placement. The adapter reads only local receipts, never the cloud.
    """
    released: dict[str, dict[str, Any]] = {}
    successor = (row.get("session") or {}).get("successor_relative_path")
    for role, suffix in SUCCESSOR_ROLES.items():
        if not archive or os.path.lexists((record_root / str(successor or "")).with_suffix(suffix)):
            continue
        found = released_successor(archive, finalized=finalized, webhook_files=webhook_files,
                                   stub=stub, row=row, role=role)
        if found is None:
            continue
        binding, item = found
        if recheck_cloud:
            validate_artifact(CLOUD_MOUNT / str(item["cloud_path"]).lstrip("/"), item,
                              fingerprint_key="archive_fingerprint")
        released[role] = binding
    if released and identity_rebinds:
        raise ArchiveError("released successor cannot carry FUSE rebind receipts")
    return released


def retained_validation_source(relative: str, archive: dict[str, Any], *,
                               spool: Path | None = None,
                               state: dict[str, Any] | None = None) -> Path | None:
    """Resolve physical disposition evidence without confusing it with bytes.

    The cloud piece keeps the same SHA. Its original local evidence remains
    available for the existing inode/metadata-based disposition validator,
    rehashed against the archive SHA until a release receipt replaces it.
    """
    row = archive.get("segments", {}).get(relative, {})
    if row.get("retained_reason") != "ADAPTER_DISPOSITION_PHYSICAL_EVIDENCE" and (
            "disposition_release" in row or state is None
            or relative not in disposition_references(state)):
        return None
    root = spool or SPOOL_ROOT / ROOM
    for name in artifact_paths(relative):
        item, path = row["files"][name], root / name
        try:
            validate_artifact(path, item, fingerprint_key="local_fingerprint")
        except ArchiveError as exc:
            raise ArchiveError("retained disposition evidence changed") from exc
    return root / relative
