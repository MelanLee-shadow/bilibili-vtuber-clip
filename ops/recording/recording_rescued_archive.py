"""Archive the recordings the clip lane makes itself: a rescued recording gap (src/autoslice/manual_lane/replay_land.py) lands a flv, an xml
and a provenance file beside each other in the lane's direct recordings directory.  No adapter ledger seals them, so the spool mover's own
pass never sees them; this is the pass that does, with the mover's own copy and verification code (create-only copy, SHA-256, CD2
Finished-and-refreshed size gate; the 115 archive, then the 123 backup).

the channel's request and REQUIREMENTS §10 「录播持久在115」: a rescued piece is archived, uploaded
and reclaimed exactly like a recorded one.  The local copy is never removed here: the lane lets it go only when the archive holds the same
name and size and the receipt this pass writes (auto_run.reclaim_recordings, discover_media.copy_direct).

One judgement of release: whether the local copy of a file may go is `Mover.may_leave` (115 holds the segment; 123 holds it too, or is waived)
for a sealed recording's eviction and for a rescued one here; the receipt is that verdict, written beside the video for the lane to read.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

try:
    from ops.recording import recording_archive as identity
    from ops.recording.cd2_status import CD2Error, error_code
except ModuleNotFoundError:
    import recording_archive as identity  # type: ignore[no-redef]
    from cd2_status import CD2Error, error_code  # type: ignore[no-redef]

if TYPE_CHECKING:
    from ops.recording.recording_spool_mover import Mover


def prepare(mover: Mover, root: Path, relative: str, names: list[str]) -> dict[str, Any]:
    """The archive row of a rescued recording: its artifacts' sizes and hashes, and that the flv and the xml are the files its provenance was
    written for (the provenance carries their SHA-256: a landing the lane finished)."""
    row: dict[str, Any] = {"phase": "pending", "files": {}, "created_at_epoch": time.time(), "source": "rescued"}
    doc = identity.read_json(root / names[2])
    for name in names:
        before = identity.fingerprint(root / name)
        sha = identity.sha256_file(root / name)
        if identity.fingerprint(root / name) != before:
            raise identity.ArchiveError("artifact changed while hashing")
        row["files"][name] = {"size": before["size"], "sha256": sha, "local_fingerprint": before, "source_root": str(root),
                              "cloud_path": identity.cloud_path(name, archive_root=mover.archive_root, mount=mover.mount)}
    for name, key in ((names[0], "flv_sha256"), (names[1], "xml_sha256")):
        if row["files"][name]["sha256"] != doc.get(key):
            raise identity.ArchiveError(f"{name} is not the file its provenance was written for")
    if mover.backup_root is not None:
        for name, item in row["files"].items():
            mover.backup_place(name, item)
    mover.archive.setdefault("rescued", {})[relative] = row
    mover.save()
    return row


def release(mover: Mover, root: Path, names: list[str], row: dict[str, Any]) -> bool:
    """The mover's verdict on the local copy: every file of the rescued recording passes `Mover.may_leave` (the judgement a sealed recording's
    eviction makes), then a receipt naming each file's size, SHA-256 and cloud path is written beside the video, for the lane to read.  The
    mover does not remove the copy itself: it is the lane's own, and the lane may still be cutting clips from it."""
    if not all(mover.may_leave(name, row["files"][name], False) for name in names):
        return False
    stem = names[0][:-4]
    target = root / (stem + identity.RECEIPT_SUFFIX)
    part = target.with_name(f".{target.name}.part")
    part.write_text(json.dumps(
        {"schema": identity.RECEIPT_SCHEMA, "stem": stem.split("/")[-1], "verified_at_epoch": time.time(),
         "files": {n: {k: row["files"][n][k] for k in ("size", "sha256", "cloud_path")} for n in names}}, sort_keys=True), encoding="utf-8")
    os.chmod(part, 0o644)
    if os.geteuid() == 0:           # the mover runs as root, the lane as its own user: the receipt belongs to whoever owns the video
        owner = (root / names[0]).stat()
        os.chown(part, owner.st_uid, owner.st_gid)
    os.replace(part, target)
    identity.fsync_dir(target.parent)
    return True


def _settled(row: dict[str, Any]) -> bool:
    """A row that is archived carries no error of an earlier try (what the sealed pass does when a segment settles); True if it had one."""
    had = any(key in row for key in ("error", "reason", "next_attempt_epoch")) or row.get("failures", 0) != 0
    for key in ("error", "reason", "next_attempt_epoch"):
        row.pop(key, None)
    row["failures"] = 0
    return had


def archive(mover: Mover, supplied_now: float | None = None) -> None:
    """One pass over `mover.rescue_root`: each rescued recording not yet verified is copied and verified; a row that fails is retried with the
    backoff of a sealed segment's.  Nothing here raises: a rescued recording's trouble never stops the recordings' own pass.  Per row it does
    what the sealed pass in `Mover.tick` does: a row whose preparation failed is prepared again, the backoff counts from the failure (the
    clock is the caller's only when it supplied one), an archived row keeps no error."""
    now = time.time() if supplied_now is None else supplied_now
    root = mover.rescue_root
    if root is None or not root.is_dir():
        return
    rows = mover.archive.setdefault("rescued", {})
    try:
        found = sorted({f"{p.parent.name}/{p.name[:-len(suffix)]}.flv" for suffix in identity.RESCUE_SUFFIXES for p in root.glob(f"*/*{suffix}")})
    except OSError:
        return
    for relative in found:
        row = rows.get(relative)
        if row and row.get("next_attempt_epoch", 0) > now:
            continue
        try:
            names = identity.rescued_artifacts(root, relative)
            if names is None:
                continue
            if row and row.get("phase") == "verified":          # archived: the receipt is what the lane waits for (written again if it was lost)
                if (root / (relative[:-4] + identity.RECEIPT_SUFFIX)).exists() or release(mover, root, names, row):
                    if _settled(row):
                        mover.save()
                continue
            row = row if row and row.get("phase") != "unprepared" else prepare(mover, root, relative, names)       # the sealed pass's condition
            for name in names:
                if not row["files"][name].get("copy_complete"):
                    mover.copy_file(name, row["files"][name])
            mover.verify_each([(row["files"][name], None) for name in names])
            if mover.backup_root is not None:
                for name in names:
                    item = row["files"][name]
                    place = mover.backup_place(name, item)
                    if not place.get("copy_complete") and mover.refusals.blocked(place["cloud_path"], time.time(), claim=True) is None:
                        mover.copy_file(name, item, place, mover.backup_root)
                mover.verify_each([(row["files"][name], mover.backup_place(name, row["files"][name])) for name in names
                                   if not mover.backup_proven(name, row["files"][name])])
            row["phase"] = "verified"
            release(mover, root, names, row)
            _settled(row)
        except Exception as exc:       # noqa: BLE001 - per-row boundary
            row = row or rows.setdefault(relative, {"phase": "unprepared"})
            row["failures"] = min(16, row.get("failures", 0) + 1)
            row["next_attempt_epoch"] = (time.time() if supplied_now is None else supplied_now) + min(300, 5 * 2**(row["failures"] - 1))
            row["error"] = type(exc).__name__
            if isinstance(exc, identity.ArchiveError):
                row["reason"] = str(exc)
            elif isinstance(exc, CD2Error):
                row["reason"] = error_code(exc)
        mover.save()
