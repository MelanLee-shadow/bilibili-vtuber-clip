"""Runtime GC covers the lane work root's dated session directories (<work root>/<date>/<cid>/).

A clip's workspace is <date>/<cid>; its state is the lane's own (<work root>/lane/task/state/<cid>.json, whose
clip.remote_dir names the workspace).  Same lifecycle rules as every other root: a verified publication frees the
intermediates at once, a clip still in progress, a recording, a final inside its retention and a run in flight stay.
Synthetic bytes only.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from src.autoslice import runtime_gc as gc
from src.autoslice.manual_lane.state import ClipState

DATE, CID = "2026-11-20", "semantictalk_000_200"


def put(path: Path, content: bytes = b"media", age: float = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    stamp = time.time() - age * gc.DAY
    os.utime(path, (stamp, stamp))
    os.utime(path.parent, (stamp, stamp))
    return path


def clip(work: Path, cid: str = CID, **extra) -> Path:
    workspace = work / DATE / cid
    ClipState.create(work / "lane" / "task" / "state" / f"{cid}.json",
                     clip={"cid": cid, "recording_date": DATE, "remote_dir": str(workspace), **extra}, session={})
    return workspace


def publish(base: Path, cid: str = CID, *, chain: dict | None = None, receipt: bool = True) -> None:
    """A verified publication in the publication registry (a lane clip's row is its package `fm-<date>-<slug>`), bound to a receipt
    (`chain` is the receipt's own content).  The lane's `online.json` is not written: the registry alone says published."""
    body = json.dumps(chain or {}).encode()
    authority = base / "state" / "publication-authority" / f"{cid}.json"
    if receipt:
        put(authority, body)
    candidate = f"fm-{DATE.replace('-', '')}-{cid.lower().replace('_', '-')}"
    put(base.parent / "committed-registry.json", json.dumps({"schema_version": "publication-registry.v1", "entries": [{
        "candidate_id": candidate, "recording_date": DATE, "status": "published", "bvid": "BV1x", "publication_reconciliation": {
            "candidate_id": candidate, "recording_date": DATE, "bvid": "BV1x", "status": "VERIFIED_PUBLIC",
            "schema_version": "publication-reconciliation.v1",
            "authority": {"path": str(authority), "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}}}]}).encode())


def plan(base: Path, work: Path) -> dict:
    base.mkdir(exist_ok=True)
    stamp = time.time() - 10 * gc.DAY  # directories too: a parent written just now is a recent write of its files
    for root in {base, work}:
        for directory, _dirs, _files in os.walk(root):
            os.utime(directory, (stamp, stamp))
    registry = base.parent / "committed-registry.json"
    return gc.collect(base, home=base / "absent-home", live=gc.Activity(), free_bytes=30 * gc.GIB,
                      configured=frozenset({str(work)}), registry=registry if registry.is_file() else None)


def targets(value: dict) -> set[Path]:
    return {Path(row["path"]) for row in value["targets"]}


def workspace_media(workspace: Path, age: float = 3) -> dict[str, Path]:
    """Intermediates 3 days old: past a published run's immediate release, inside any idle clock (7 days)."""
    return {name: put(workspace / name, name.encode(), age) for name in ("cut/clip.mp4", "burn/burned.mp4", "listen/part.wav")}


def test_verified_publication_frees_the_workspace_intermediates(tmp_path):
    base, work = tmp_path / "autoslice", tmp_path / "manual-work"
    media = workspace_media(clip(work))
    steps = put(work / DATE / CID / "steps" / "step3.json", b"{}")
    publish(base)
    value = plan(base, work)
    assert targets(value) == set(media.values()) and {r["lifecycle"] for r in value["targets"]} == {"published-intermediate"}
    assert steps.exists()  # decision records are never reclaimed


def test_receipt_chain_inputs_and_final_inside_retention_stay(tmp_path):
    base = tmp_path / "autoslice"
    work = base / "manual-work"  # the chain is followed only inside the autoslice base
    workspace = clip(work)
    media = workspace_media(workspace)
    chained = put(workspace / "burn" / "chained.mp4", age=3)
    final = put(workspace / "pkg" / "final.mp4", age=3)
    put(workspace / "pkg" / "x.upload_manifest.json", json.dumps({"video": {"path": str(final)}}).encode(), age=3)
    publish(base, chain={"record": {"media_path": str(chained)}})
    value = plan(base, work)
    assert targets(value) == set(media.values())
    assert chained.exists() and final.exists() and value["retained_logical_bytes"]["published-input"] == chained.stat().st_size


def test_clip_in_progress_stays_however_old(tmp_path):
    base, work = tmp_path / "autoslice", tmp_path / "manual-work"
    media = workspace_media(clip(work), age=30)
    value = plan(base, work)  # no publication row: the lane has not finished it
    assert not targets(value) and value["retained_logical_bytes"]["in-progress"] == sum(len(name) for name in media)


def test_running_lane_clip_stays_even_when_published(tmp_path):
    base, work = tmp_path / "autoslice", tmp_path / "manual-work"
    workspace_media(clip(work))
    publish(base)
    lock = work / "lane" / "task" / "state" / f"{CID}.json.run.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert not targets(plan(base, work))
    finally:
        os.close(fd)
    assert len(targets(plan(base, work))) == 3  # the same clip once its run is over


def test_recordings_and_directories_without_lane_state_stay(tmp_path):
    base, work = tmp_path / "autoslice", tmp_path / "manual-work"
    workspace = work / DATE / CID
    clip(work, source_dir=str(workspace), source_name="live-part.mp4")  # a recording copied into the workspace
    named = put(workspace / "22966160_24180920-74-09-36.flv")
    inside = put(workspace / "live-part.mp4")  # the clip's recording by its state, whatever it is called
    stray = put(work / DATE / "no_lane_state_1_2" / "cut.mp4")
    discover = put(work / DATE / "discover" / "segment.mp4")
    clip_media = put(workspace / "cut" / "clip.mp4")
    publish(base)
    assert targets(plan(base, work)) == {clip_media}
    assert all(p.exists() for p in (named, inside, stray, discover))


def test_unresolved_receipt_keeps_the_workspace(tmp_path):
    base, work = tmp_path / "autoslice", tmp_path / "manual-work"
    workspace_media(clip(work))
    publish(base, receipt=False)
    value = plan(base, work)
    assert not targets(value) and value["retained_logical_bytes"]["published-unresolved"] > 0
