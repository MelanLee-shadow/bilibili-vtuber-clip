"""Archive the recordings the clip lane makes itself: a rescued recording gap (src/autoslice/manual_lane/replay_land.py) lands a flv, an xml
and a provenance file beside each other in the lane's direct recordings directory.  No adapter ledger seals them, so the spool mover's own
pass never sees them; this is the pass that does, with the mover's own copy and verification code (create-only copy, SHA-256, CD2
Finished-and-refreshed size gate; the 115 archive, then the 123 backup).

the channel's request and REQUIREMENTS §10 「录播持久在115」: a rescued piece is archived, uploaded
and reclaimed exactly like a recorded one.  The local copy is never removed here: the lane lets it go only when the archive holds the same
name and size and the receipt this pass writes (auto_run.reclaim_recordings, discover_media.copy_direct).

One judgement of release: whether the local copy of a file may go is `Mover.may_leave` (115 holds the segment; 123 holds it too, or is waived)
for a sealed recording's eviction and for a rescued one here; the receipt is that verdict, written beside the video for the lane to read.
Where the verdict is "waived" (123 in a refusal window, its stall re-uploads used up, the spool disk low) the receipt is written on 115 alone and
`Mover.mark_backup_pending` records what 123 is owed, as a sealed recording's eviction does; `Mover.backfill_123` makes it up later (it reads
these rows too): from the lane's copy while it is there, from the 115 original once the lane has let it go.

An object already at a destination without this mover's creation receipt is refused by `Mover.copy_file`; here, and only here, `_adopt` may
take it over on the evidence it states.
"""
from __future__ import annotations

import json
import os
import time
from functools import partial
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


def _adopt(mover: Mover, target: Path, item: dict[str, Any], place: dict[str, Any]) -> None:
    """Take over an object that is already at a destination.  Only read: nothing is written, truncated or removed.  The sealed pass does not
    pass this to `Mover.copy_file`, so it keeps refusing such an object.

    The object is this recording's, and proven the way a copy made now is, when all of this holds:
      - a regular file of exactly the source's size, and CD2's own last word on its path (the push the mover keeps in `UploadObservations`,
        where a later non-finished update replaces an earlier Finished) is a Finished upload of that size, no error;
      - every byte of it, read through the mount, hashes to the SHA-256 of the source the row was made from (a foreign object of the same
        size fails here; it is remembered by size and mtime so that a refused object is not read again on every retry);
      - the placement then goes through `Mover.verify_file` like a copy of ours: a force-refreshed listing with the cloud object's id, full
        path, size and isCloudFile, and the SHA-256 once more.  `copy_started_at_epoch` is the observation's own time, so the Finished that
        counts is the one that was seen.
    The placement gets no `destination_created`: `Mover.reupload` (it removes only this mover's own unproven object) refuses it for ever.
    What it cannot show: the mount may serve the bytes from CD2's local cache, so the read says what CD2 holds; that the cloud holds them
    is the Finished of an upload of this size plus the refreshed listing, the same two facts the proof of a new copy rests on."""
    refused = "destination exists without this mover's creation receipt"
    info = target.stat()
    if not target.is_file() or info.st_size != item["size"]:
        raise identity.ArchiveError(refused)
    upload = mover.observations.get(place["cloud_path"])
    if (upload.get("statusEnum") != 5 or upload.get("size") != item["size"] or upload.get("errorMessage")
            or not upload.get("key") or not upload.get("observed_at_epoch")):
        raise identity.ArchiveError(refused + "; CD2 has not reported it Finished")
    seen = {"size": info.st_size, "mtime_ns": info.st_mtime_ns}
    if place.get("foreign_object") == seen or identity.sha256_file(target) != item["sha256"]:
        place["foreign_object"] = seen
        raise identity.ArchiveError(refused + "; its content is not the source's")
    place.pop("foreign_object", None)
    observed = upload["observed_at_epoch"]
    place.update(copy_complete=True, copy_started_at_epoch=observed, copy_completed_at_epoch=observed,
                 adopted={"finished_observed_at_epoch": observed, "sha256_checked_at_epoch": time.time()})


def _receipt(root: Path, relative: str, names: list[str], row: dict[str, Any]) -> None:
    """Write the receipt naming each file's size, SHA-256 and cloud path beside the video, for the lane to read.  The mover does not remove the
    copy itself: it is the lane's own, and the lane may still be cutting clips from it."""
    stem = relative[:-4]
    target = root / (stem + identity.RECEIPT_SUFFIX)
    part = target.with_name(f".{target.name}.part")
    part.write_text(json.dumps(
        {"schema": identity.RECEIPT_SCHEMA, "stem": stem.split("/")[-1], "verified_at_epoch": time.time(),
         "files": {n: {k: row["files"][n][k] for k in ("size", "sha256", "cloud_path")} for n in names}}, sort_keys=True), encoding="utf-8")
    os.chmod(part, 0o644)
    if os.geteuid() == 0:           # the mover runs as root, the lane as its own user: the receipt belongs to whoever owns the video
        owner = (root / relative).stat()
        os.chown(part, owner.st_uid, owner.st_gid)
    os.replace(part, target)
    identity.fsync_dir(target.parent)


def _release(mover: Mover, state: dict[str, Any], root: Path, relative: str, row: dict[str, Any], rechecked: bool) -> None:
    """The sealed pass's steps, for the files of a recording 115 holds that the lane still has: 123 is copied once no 115 upload is in flight
    (never inside a refusal window; that is logged once), its verification is tried, and the receipt is written when every file passes
    `Mover.may_leave`: 123 proven, or waived by `backup_wait_waived` (refusal window, stall re-uploads used up, spool disk low).  What 123 still
    owes is marked on the row before the receipt.  A file that may not go yet raises what 123 is held up by."""
    names = list(row["files"])
    live = [n for n in names if not row["files"][n].get("deleted")]
    held: identity.ArchiveError | None = None
    if mover.backup_root is not None:
        if not mover.archive_upload_in_flight(state):
            for name in live:
                item = row["files"][name]
                place = mover.backup_place(name, item)
                if place.get("copy_complete"):
                    continue
                if mover.refusals.blocked(place["cloud_path"], time.time(), claim=True) is None:
                    mover.copy_file(name, item, place, mover.backup_root, adopt=partial(_adopt, mover))
                else:
                    mover.log_backup_deferred(place)
        try:
            mover.verify_each([(row["files"][n], mover.backup_place(n, row["files"][n])) for n in live
                               if not mover.backup_proven(n, row["files"][n])])
        except identity.ArchiveError as exc:
            held = exc
        for name in live:
            if mover.backup_proven(name, row["files"][name]):
                mover.settle_backup(row["files"][name])
    if not all(mover.may_leave(n, row["files"][n]) for n in live):
        raise held or identity.ArchiveError("123 copy not verified and not waived; release deferred")
    if not rechecked:           # a retry after an earlier pass: a fresh refreshed listing of the 115 copies before the verdict
        for name in live:
            mover.verify_file(row["files"][name])
    for name in live:
        mover.mark_backup_pending(name, row["files"][name])
    _receipt(root, relative, names, row)
    mover.save()


def _handed_over(mover: Mover, root: Path, row: dict[str, Any]) -> bool:
    """A file the lane has let go of is `deleted` on its row, as a sealed one is, with what 123 owes for it marked first: `Mover.backfill_123`
    then makes the 123 copy from the 115 original.  Only a file whose 115 copy is proven counts."""
    changed = False
    for name, item in row["files"].items():
        local = root / name
        if (not item.get("deleted") and not local.exists() and not local.is_symlink()
                and identity.proof_valid(item.get("proof"), path=item["cloud_path"], size=item["size"])):
            mover.mark_backup_pending(name, item)
            item["deleted"] = True
            changed = True
    return changed


def _settled(row: dict[str, Any]) -> bool:
    """A row that is archived carries no error of an earlier try (what the sealed pass does when a segment settles); True if it had one."""
    had = any(key in row for key in ("error", "reason", "next_attempt_epoch")) or row.get("failures", 0) != 0
    for key in ("error", "reason", "next_attempt_epoch"):
        row.pop(key, None)
    row["failures"] = 0
    return had


def archive(mover: Mover, state: dict[str, Any], supplied_now: float | None = None) -> None:
    """One pass over `mover.rescue_root`: each rescued recording is copied to 115 and verified; then, for the files the lane still has, what the
    sealed pass does for a recording 115 holds (`_release`: 123, the verdict, the receipt); files the lane has let go are recorded as such
    (`_handed_over`).  A row that fails is retried with the backoff of a sealed segment's, and each new cause is logged once.  Nothing here
    raises: a rescued recording's trouble never stops the recordings' own pass.  Per row, as in `Mover.tick`: a row whose preparation failed
    is prepared again, the backoff counts from the failure (the clock is the caller's only when it supplied one), an archived row keeps no
    error."""
    now = time.time() if supplied_now is None else supplied_now
    root = mover.rescue_root
    if root is None or not root.is_dir():
        return
    rows = mover.archive.setdefault("rescued", {})
    try:
        found = {f"{p.parent.name}/{p.name[:-len(suffix)]}.flv" for suffix in identity.RESCUE_SUFFIXES for p in root.glob(f"*/*{suffix}")}
    except OSError:
        return
    # rows whose lane copy is partly gone still owe the record of it (and of what 123 owes), though a file of the landing is missing
    owing = {key for key, row in rows.items() if row.get("phase") == "verified" and not all(i.get("deleted") for i in row["files"].values())}
    for relative in sorted(found | owing):
        row = rows.get(relative)
        if row and row.get("next_attempt_epoch", 0) > now:
            continue
        try:
            archived = bool(row) and row.get("phase") == "verified"
            names = list(row["files"]) if archived else identity.rescued_artifacts(root, relative)
            if names is None:
                continue
            if not archived:
                row = row if row and row.get("phase") != "unprepared" else prepare(mover, root, relative, names)       # the sealed pass's condition
                for name in names:
                    if not row["files"][name].get("copy_complete"):
                        mover.copy_file(name, row["files"][name], adopt=partial(_adopt, mover))
                mover.verify_each([(row["files"][name], None) for name in names])
                row["phase"] = "verified"
                row.pop("error", None)
                mover.save()
            elif _handed_over(mover, root, row):
                mover.save()
            video = row["files"][relative]
            if not video.get("deleted") and not (root / (relative[:-4] + identity.RECEIPT_SUFFIX)).exists():
                _release(mover, state, root, relative, row, rechecked=not archived)      # the receipt is what the lane waits for (written again if lost)
            if _settled(row):
                mover.save()
        except Exception as exc:       # noqa: BLE001 - per-row boundary
            row = row or rows.setdefault(relative, {"phase": "unprepared"})
            before = row.pop("reason", None)
            row["failures"] = min(16, row.get("failures", 0) + 1)
            row["next_attempt_epoch"] = (time.time() if supplied_now is None else supplied_now) + min(300, 5 * 2**(row["failures"] - 1))
            row["error"] = type(exc).__name__
            if isinstance(exc, identity.ArchiveError):
                row["reason"] = str(exc)
            elif isinstance(exc, CD2Error):
                row["reason"] = error_code(exc)
            if row.get("reason") != before or row["failures"] == 1:         # once per new cause, not once per retry
                print(f"RESCUED_ARCHIVE_RETRY path={relative} error={row['error']} reason={row.get('reason')}", flush=True)
            mover.save()
