"""One definition of "this lane clip is published": the lane's reclaim (auto_run) and runtime_gc ask the same function
(title_history.lane_published) of the same registry, and the clip's own online.json says nothing either way."""
import json
import os
import time
from datetime import datetime
from pathlib import Path

import pytest
from fakes import SESSION, FakeRemote
from lane_registry import register
from src.autoslice import runtime_gc as gc
from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.state import ClipState

DATE = "2026-11-20"
STAMP = "2026-11-20T00:00:00+00:00"
AT = datetime.fromisoformat(STAMP).timestamp()
# published: by its own verified row, by the manuscript's row once its own upload is done, a superseded clip with its replacement
PUBLISHED = {"pub", "reg_only", "old", "old_trim"}
EVERY = {"pub": {"upload": {"status": "DONE"}}, "reg_only": {}, "old": {"review": {"status": "DONE"}},
         "old_trim": {"upload": {"status": "DONE"}}, "held": {"review": {"status": "DONE"}},
         "held_trim": {"review": {"status": "DONE"}}, "ghost": {"upload": {"status": "DONE"}},
         "unverified": {"upload": {"status": "DONE"}}, "fresh": {"review": {"status": "DONE"}}}
SUPERSEDED = {"old": "old_trim", "held": "held_trim"}
ROWS = [{"cid": "pub", "date": DATE}, {"cid": "reg_only", "date": DATE}, {"cid": "old", "date": DATE},
        {"cid": "held", "date": DATE},       # the manuscript was published once; held_trim, its replacement, has not finished its upload
        {"cid": "unverified", "date": DATE, "verified": False}]


def media(path: Path, size: int = 2_000_000, age: float = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0" * size)
    stamp = time.time() - age * gc.DAY
    os.utime(path, (stamp, stamp))
    return path


def world(tmp_path, monkeypatch, *, online_json: bool, cids=EVERY, rows=ROWS):
    """A lane work root with one clip of every kind (state and a media file in its workspace) and the registry."""
    work = tmp_path / "manual-work"
    task = work / "lane" / "task"
    for cid, steps in cids.items():
        info = {"cid": cid, "recording_date": DATE, "source_name": "s.flv", "start_ms": 0, "end_ms": 1000, "start_cue": 1,
                "end_cue": 2, "hook": "", "mac_bcut_srt": "x.srt", "remote_dir": str(work / DATE / cid),
                **({"superseded_by": SUPERSEDED[cid]} if cid in SUPERSEDED else {})}
        state = ClipState.create(task / "state" / f"{cid}.json", clip=info, session=SESSION)
        state.data["steps"] = steps
        state.save()
        media(work / DATE / cid / "cut" / "clip.mp4")
        if online_json:
            online = task / "clips" / cid / "upload" / "online.json"
            online.parent.mkdir(parents=True, exist_ok=True)
            online.write_text("{}")
    base, registry = register(monkeypatch, tmp_path, rows)
    (tmp_path / "topology.json").write_text(json.dumps({"spool_root": str(tmp_path / "spool")}))     # the sweep names the recorder's spool
    monkeypatch.setattr(ar, "TOPOLOGY_FILE", tmp_path / "topology.json")
    return work, task, base, registry


def lane_side(task, *, now=AT + 3600) -> set[str]:
    remote = FakeRemote(on_script=lambda name, body, remote: RemoteResult(0, "RECLAIMED\n", ""))
    ledger = {"clips": {}}
    return {row["cid"] for row in ar.reclaim(task, ledger, remote, now=now) if row["what"] == "intermediates"}


def gc_side(work, base, registry) -> set[str]:
    base.mkdir(exist_ok=True)
    stamp = time.time() - 10 * gc.DAY  # directories too: a parent written just now is a recent write of its files
    for root in {base, work}:
        for directory, _dirs, _files in os.walk(root):
            os.utime(directory, (stamp, stamp))
    plan = gc.collect(base, home=base / "absent-home", live=gc.Activity(), free_bytes=30 * gc.GIB,
                      configured=frozenset({str(work)}), registry=registry)
    return {Path(row["path"]).parent.parent.name for row in plan["targets"]}


@pytest.mark.parametrize("online_json", [True, False], ids=["online.json-written-for-every-clip", "no-online.json"])
def test_lane_reclaim_and_runtime_gc_answer_alike_for_every_kind_of_clip(tmp_path, monkeypatch, online_json):
    work, task, base, registry = world(tmp_path, monkeypatch, online_json=online_json)
    assert gc_side(work, base, registry) == PUBLISHED
    assert lane_side(task) == PUBLISHED      # a clip with online.json and no verified row (ghost, unverified) is not published; a verified row without one is


def test_the_days_recordings_wait_for_the_registry_not_for_online_json(tmp_path, monkeypatch):
    for cid, date in (("ghost", "2026-11-15"), ("reg_only", "2026-11-16")):
        state = ClipState.create(tmp_path / "state" / f"{cid}.json", clip={"cid": cid, "recording_date": date, "remote_dir": f"/r/{cid}"}, session=SESSION)
        state.data["steps"] = {"upload": {"status": "DONE"}} if cid == "ghost" else {}
        state.save()
    (tmp_path / "clips/ghost/upload").mkdir(parents=True)
    (tmp_path / "clips/ghost/upload/online.json").write_text("{}")    # uploaded by its own record, but no verified row
    register(monkeypatch, tmp_path, [{"cid": "reg_only", "date": "2026-11-16"}])
    days = {d: {"status": "COMPLETE"} for d in ("2026-11-15", "2026-11-16")}
    states = ar._states(tmp_path)
    assert ar.recordings_released(tmp_path, days, states, ar._published(None, states), now=time.time()) == ["2026-11-16"]


def test_the_package_video_is_kept_from_the_registrys_clock_not_online_jsons(tmp_path, monkeypatch):
    work, task, _base, _registry = world(tmp_path, monkeypatch, online_json=True, cids={"pub": EVERY["pub"]}, rows=[{"cid": "pub", "date": DATE, "reconciled_at": STAMP}])
    final = media(task / "clips/pub/pkg/final.mp4")
    old = AT - 30 * 86400
    os.utime(task / "clips/pub/upload/online.json", (old, old))       # the clip's own receipt is a month older than the row: no clock
    remote = FakeRemote(on_script=lambda name, body, remote: RemoteResult(0, "RECLAIMED\n", ""))
    assert ar.reclaim(task, {"clips": {}}, remote, now=AT + 86400)[0]["what"] == "intermediates" and final.exists()
    assert {r["what"] for r in ar.reclaim(task, {"clips": {}}, remote, now=AT + 8 * 86400)} == {"intermediates", "final"} and not final.exists()


def test_an_unreadable_registry_reclaims_nothing_and_the_round_says_so(tmp_path, monkeypatch):
    work, task, base, registry = world(tmp_path, monkeypatch, online_json=True)
    registry.write_text("{not json", encoding="utf-8")
    remote = FakeRemote(on_script=lambda name, body, remote: pytest.fail("nothing is known to be published: nothing may be deleted"))
    result = ar.auto_round(task, discover_days=lambda: {}, run_clips=lambda cids: 0, upload=False, remote=remote, now=AT + 30 * 86400)
    assert result["reclaimed"] == [] and result["reclaim_skipped"].startswith("REGISTRY_UNREADABLE")
    assert not remote.scripts


# --- the discovery media of a day: reclaimed when every clip of the day is terminal (published, by the same definition) ---

def discover_day(work: Path, task: Path, monkeypatch, *, status="COMPLETE", age: float = 3) -> dict[str, Path]:
    """The day's discover directory on the host (media and small records), a finished day in the discover ledger, `layout` pointing at `work`."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import discover

    monkeypatch.setattr(ar, "layout", lambda: SimpleNamespace(session_root=lambda date: str(work / date)))
    monkeypatch.setattr(ar, "reclaim_recordings", lambda *args, **kwargs: [])     # the recordings have their own tests; the host here holds none
    discover.ledger_path(task).parent.mkdir(parents=True, exist_ok=True)
    discover.ledger_path(task).write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": {DATE: {"status": status}}}))
    files = {"audio": media(work / DATE / "discover" / "s1" / "audio.wav", age=age), "video": media(work / DATE / "discover" / "s2" / "clip.mp4", age=age)}
    for name in ("s1/recall.json", "s1/transcript.srt", "s2/prepared.json"):
        small = work / DATE / "discover" / name
        small.write_bytes(b"{}")
        os.utime(small, (time.time() - age * gc.DAY,) * 2)
    for directory, _dirs, _files in os.walk(work / DATE / "discover"):
        os.utime(directory, (time.time() - age * gc.DAY,) * 2)
    return {**files, "small": work / DATE / "discover" / "s1" / "recall.json"}


def host_round(task, remote_box: list, *, now=AT + 3600) -> dict:
    import subprocess

    def host(name, body, remote):          # the media host runs the script for real, in this test's directory
        done = subprocess.run(["bash", "-c", body], capture_output=True, text=True)
        return RemoteResult(done.returncode, done.stdout, done.stderr)
    remote = FakeRemote(on_script=host)
    remote_box[:] = [remote]
    return ar.auto_round(task, discover_days=lambda: {}, run_clips=lambda cids: 0, upload=False, remote=remote, now=now)


PAIR = {k: EVERY[k] for k in ("pub", "reg_only")}
PAIR_ROWS = [{"cid": "pub", "date": DATE}, {"cid": "reg_only", "date": DATE}]


def test_a_finished_day_whose_clips_are_all_published_loses_its_discovery_media_once(tmp_path, monkeypatch):
    work, task, _base, _registry = world(tmp_path, monkeypatch, online_json=False, cids=PAIR, rows=PAIR_ROWS)
    kept = discover_day(work, task, monkeypatch)
    box: list = []
    first = host_round(task, box)
    assert {"date": DATE, "what": "discover", "files": 2} in first["reclaimed"]
    assert not kept["audio"].exists() and not kept["video"].exists() and kept["small"].exists()     # media by reclaim's criterion; records stay
    assert (work / DATE / "discover" / "s2" / "prepared.json").exists()
    second = host_round(task, box)
    assert not [r for r in second["reclaimed"] if r["what"] == "discover"] and not [n for n, _ in box[0].scripts if "discover" in n]   # noted in the ledger: asked once


@pytest.mark.parametrize("cids,rows", [
    ({**PAIR, "fresh": EVERY["fresh"]}, PAIR_ROWS),                                       # one clip of the day is still on the way
    ({"held": EVERY["held"], "held_trim": EVERY["held_trim"]}, [{"cid": "held", "date": DATE}]),   # superseded by a clip that has not finished its upload
    ({**PAIR, "unverified": EVERY["unverified"]}, [*PAIR_ROWS, {"cid": "unverified", "date": DATE, "verified": False}]),   # online.json-style "done", no verified row
], ids=["a-clip-on-the-way", "superseded-by-an-unpublished-clip", "a-row-the-registry-does-not-verify"])
def test_a_day_with_a_clip_that_is_not_terminal_keeps_its_discovery_media(tmp_path, monkeypatch, cids, rows):
    work, task, _base, _registry = world(tmp_path, monkeypatch, online_json=True, cids=cids, rows=rows)
    kept = discover_day(work, task, monkeypatch)
    box: list = []
    result = host_round(task, box)
    assert kept["audio"].exists() and kept["video"].exists()
    assert not [r for r in result["reclaimed"] if r["what"] == "discover"] and not [n for n, _ in box[0].scripts if "discover" in n]


def test_a_clip_that_holds_its_run_lock_or_a_day_discovery_has_not_finished_keeps_the_discovery_media(tmp_path, monkeypatch):
    import fcntl

    work, task, _base, _registry = world(tmp_path, monkeypatch, online_json=False, cids=PAIR, rows=PAIR_ROWS)
    kept = discover_day(work, task, monkeypatch)
    fd = os.open(task / "state" / "pub.json.run.lock", os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host_round(task, [])
        assert kept["audio"].exists() and kept["video"].exists()
    finally:
        os.close(fd)
    discover_day(work, task, monkeypatch, status="PARTIAL")      # discovery has not finished the day: its media are still read
    host_round(task, [])
    assert kept["audio"].exists() and kept["video"].exists()


def test_anything_written_under_the_discover_directory_in_the_last_day_keeps_the_media_for_a_later_round(tmp_path, monkeypatch):
    work, task, _base, _registry = world(tmp_path, monkeypatch, online_json=False, cids=PAIR, rows=PAIR_ROWS)
    kept = discover_day(work, task, monkeypatch)
    fresh = work / DATE / "discover" / "s1" / "late.json"
    fresh.write_bytes(b"{}")                                       # written just now
    box: list = []
    result = host_round(task, box)
    assert kept["audio"].exists() and kept["video"].exists() and not [r for r in result["reclaimed"] if r["what"] == "discover"]
    old = time.time() - 3 * gc.DAY
    for path in (fresh, fresh.parent, work / DATE / "discover"):
        os.utime(path, (old, old))
    assert {"date": DATE, "what": "discover", "files": 2} in host_round(task, box)["reclaimed"] and not kept["audio"].exists()


# --- one reading of a registry row, in two senses: the duplicate check ("ours is published", verified or not) and "published" for reclaim ---

def test_the_duplicate_check_and_the_reclaim_read_a_row_through_the_same_function(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import title_history

    register(monkeypatch, tmp_path, [{"cid": "verified", "date": DATE}, {"cid": "uploading", "date": DATE, "verified": False}])
    entries = title_history.load_publication_registry()["entries"]
    facts = {c: {"recording_date": DATE, "superseded_by": None, "uploaded": True} for c in ("verified", "uploading", "absent")}
    assert title_history.is_published("verified") and title_history.is_published("uploading") and not title_history.is_published("absent")
    # just uploaded, not verified yet: the duplicate check still finds it; reclaim does not take it for published
    assert title_history.lane_published(entries, facts, "uploading") is None and title_history.lane_published(entries, facts, "verified") is not None
    calls = []
    monkeypatch.setattr(title_history, "verified_publication", lambda row, require_verified=True: calls.append(require_verified) and False)
    assert not title_history.is_published("verified") and title_history.lane_published(entries, facts, "verified") is None
    assert set(calls) == {True, False}                     # replace the one function and both senses change with it
