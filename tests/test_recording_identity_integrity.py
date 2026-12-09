"""OCI3 regression coverage; compile locally, execute only in server acceptance."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ops.recording import bililive_recorder_adapter as adapter
from ops.recording import recording_archive as identity
from tests.test_recording_spool_mover import RELATIVE  # noqa: F401 (fixture)


def _local_first_ledger(state_path: Path, tmp_path: Path) -> Path:
    current = tmp_path / "oci3-local-first" / "adapter-state.json"
    identity.atomic_json(current, json.loads(state_path.read_text()))
    return current


def _release(mover, client):
    client.backup_mode = "complete"
    mover.tick(now=100)
    return mover.archive["segments"][RELATIVE]


def _successor_names():
    return [RELATIVE, RELATIVE[:-4] + ".mp4"]


def _revalidate(mover, *, archive=True):
    state = identity.read_json(mover.state_path)
    return adapter.revalidate_source_dispositions(
        state, record_root=mover.spool, room_id=int(identity.ROOM),
        archive_state_path=mover.archive_path if archive else None,
    )


# --- the lane's hard link (2010-06-10): a second name is accepted only on a row marked lane_linked --------------------

def _sealed_item(path: Path) -> dict:
    return {"size": path.stat().st_size, "sha256": identity.sha256_file(path),
            "local_fingerprint": identity.fingerprint(path)}


def test_a_second_name_is_refused_unless_the_row_is_marked_lane_linked(tmp_path):
    path = tmp_path / "a.flv"
    path.write_bytes(b"sealed")
    item = _sealed_item(path)
    os.link(path, tmp_path / "lane.flv")
    with pytest.raises(identity.ArchiveError, match="single-link"):
        identity.fingerprint(path)
    with pytest.raises(identity.ArchiveError, match="single-link"):
        identity.validate_artifact(path, item, fingerprint_key="local_fingerprint")
    with pytest.raises(identity.ArchiveError, match="single-link"):
        identity.local_placement_matches(path, item)
    marked = {**item, "lane_linked": True, "local_fingerprint": identity.fingerprint(path, lane_linked=True)}
    assert identity.local_placement_matches(path, marked)
    identity.validate_artifact(path, marked, fingerprint_key="local_fingerprint")


def test_a_lane_linked_row_survives_the_lane_dropping_its_name_but_not_other_changes(tmp_path):
    path, lane = tmp_path / "a.flv", tmp_path / "lane.flv"
    path.write_bytes(b"sealed")
    item = _sealed_item(path)
    os.link(path, lane)
    marked = {**item, "lane_linked": True, "local_fingerprint": identity.fingerprint(path, lane_linked=True)}
    lane.unlink()                                       # nlink 2 -> 1: the inode's ctime moves, the bytes do not
    identity.validate_artifact(path, marked, fingerprint_key="local_fingerprint")
    assert identity.local_placement_matches(path, marked)
    # an unmarked row keeps the strict ctime binding
    assert not identity.local_placement_matches(path, {**item, "local_fingerprint": marked["local_fingerprint"]})
    before = path.stat()
    path.write_bytes(b"sealeD")                          # same size, same mtime: only the SHA tells
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(identity.ArchiveError, match="SHA-256 drifted"):
        identity.validate_artifact(path, marked, fingerprint_key="local_fingerprint")
    replaced = tmp_path / "b.flv"
    replaced.write_bytes(b"sealeD")
    os.replace(replaced, path)                           # another inode
    with pytest.raises(identity.ArchiveError, match="fingerprint drifted"):
        identity.validate_artifact(path, marked, fingerprint_key="local_fingerprint")
