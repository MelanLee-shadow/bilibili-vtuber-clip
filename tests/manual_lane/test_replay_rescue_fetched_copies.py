"""A day fetched from another recorder's copy is media the rescue brought in, like its replay download: when an attempt has ended it is
gone, unless the next attempt will want it.  Each guard that checks a removal fails on bfb0807927 (nothing removed the fetched day there).

The rsync is an injected `fetch` (for `run`: the real `rsync_fetch` with a fake rsync process): no network and no real rsync; the media of
the landing test are synthetic (replay_world.py).
"""

import fcntl
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
import replay_world as w
from test_replay_rescue import SERIES, config

from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_merge as rm
from src.autoslice.manual_lane.replay_job import LANDED, NOT_PUBLISHED, NOTHING_OPEN, PROGRAM_ERROR, WAITING
from src.autoslice.manual_lane.replay_rescue_config import Copy

S = w.STREAM_START
SHORT = ((0, 10),)          # shorter than the job's minimum gap: nothing is open
OPEN = ((0, 100),)
MAX_ATTEMPTS = 3


@pytest.fixture(scope="module")
def world(tmp_path_factory, request):
    """One continuous copy of 150-450 s of a stream, with its xml."""
    root = tmp_path_factory.mktemp("fetched-world")
    flv = w.world_writer(request, tmp_path_factory)(root / f"{w.stem_for(150)}.flv", w.live(450)[int(150 * w.SR): int(450 * w.SR)])
    w.write_xml(flv.with_suffix(".xml"), S + 150, [(10.0, "a"), (60.0, "b")])
    return {"flv": flv}


def make_job(tmp_path, copies, *, targets=OPEN, attempt=1, series=SERIES):
    job = w.job_for(tmp_path, (), targets, config=config(copies=copies, series=series), rules=w.rules_for_test(max_attempts=MAX_ATTEMPTS))
    return replace(job, attempt=attempt)


def write_job(path: Path, job) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(job.document()), encoding="utf-8")
    return path


def result_of(job) -> dict:
    return json.loads((job.work / rr.result_file(job.job_id)).read_text(encoding="utf-8"))


def day_of(copy: Copy, date: str = w.DATE, room: str = w.ROOM) -> Path:
    return Path(copy.root) / room / date


def fill(day: Path) -> Path:
    """What a fetch leaves in a day: a file, and an unfinished transfer in rsync's hidden directory."""
    (day / ".rsync-partial").mkdir(parents=True, exist_ok=True)
    (day / ".rsync-partial" / "half.flv").write_bytes(b"half")
    (day / "unreadable.flv").write_bytes(b"not media")
    return day


def fetching(*files: Path):
    def fetch(copy, date):
        day = fill(day_of(copy, date))
        for path in files:
            shutil.copy(path, day / path.name)
    return fetch


def interrupted(copy, date):
    fill(day_of(copy, date))
    raise OSError("rsync from the copy ended rc=30")


def fake_rsync(monkeypatch, *, returncode=0, after=lambda day: None):
    """The rsync process of `rsync_fetch`: it fills the target directory (the last word of its command) and ends with `returncode`."""
    real = subprocess.run

    def run(argv, **kw):
        if argv[0] != "rsync":
            return real(argv, **kw)
        after(fill(Path(argv[-1])))
        return subprocess.CompletedProcess(argv, returncode, "", "rsync words")
    monkeypatch.setattr(rm.subprocess, "run", run)


def listed_nothing(series, since):
    return w.lister([])(series, since)


def listing_down(_series, _since):
    raise OSError("the series could not be read")


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def bystanders(tmp_path, copy: Copy) -> dict[Path, dict[str, bytes]]:
    """Directories that must survive whatever the rescue does, with their content: another date and another room of the same copy, and a
    copy without rsync_from (its whole root)."""
    plain = Copy("local", str(tmp_path / "local"))
    paths = [fill(day_of(copy, "2026-12-04")), fill(day_of(copy, room="999")), fill(day_of(plain))]
    return {path: snapshot(path) for path in paths}


# ===== which endings keep the fetched day ==========================================================================================

# name: (job arguments, rescue arguments, kept?).  Kept only for an attempt that will be retried and whose merge was cut short, while
# attempts remain; the default fetch brings the day in and finishes, the default listing says nothing is published yet.
CASES = {
    "nothing open": (dict(targets=SHORT), {}, False),
    "not published, merge complete": ({}, {}, False),
    "listing failed, merge complete": ({}, dict(lister=listing_down), False),
    "not configured, fetch interrupted": (dict(series=None), dict(fetch=interrupted), False),
    "nothing open, fetch interrupted": (dict(targets=SHORT), dict(fetch=interrupted), False),
    "failed, fetch interrupted": ({}, dict(fetch=interrupted, lister=listing_down), True),
    "not published, fetch interrupted": ({}, dict(fetch=interrupted), True),
    "failed, fetch interrupted, last attempt": (dict(attempt=MAX_ATTEMPTS), dict(fetch=interrupted, lister=listing_down), False),
    "not published, fetch interrupted, last attempt": (dict(attempt=MAX_ATTEMPTS), dict(fetch=interrupted), False),
}


@pytest.mark.parametrize("name", CASES)
def test_the_fetched_day_stays_only_for_a_retry_whose_merge_was_cut_short(tmp_path, name):
    job_args, rescue_args, kept = CASES[name]
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")
    job = make_job(tmp_path, [copy], **job_args)
    others = bystanders(tmp_path, copy)
    result = rr.rescue(job, **{"fetch": fetching(), "lister": listed_nothing, **rescue_args})
    assert result.outcome != PROGRAM_ERROR
    assert day_of(copy).is_dir() is kept
    if kept:
        assert (day_of(copy) / ".rsync-partial" / "half.flv").read_bytes() == b"half"         # the transfer a retry goes on from
    assert {path: snapshot(path) for path in others} == others


def test_a_merge_that_raised_keeps_the_fetched_day_for_the_retry_and_not_after_the_last_attempt(tmp_path, monkeypatch):
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")

    def raising(job, **kw):
        raise OSError("no space left on device")
    monkeypatch.setattr(rr, "merge", raising)
    for attempt, kept in ((1, True), (MAX_ATTEMPTS, False)):
        fill(day_of(copy))
        result = rr.rescue(make_job(tmp_path, [copy], attempt=attempt), lister=listed_nothing)
        assert (result.replay, result.outcome) == (NOT_PUBLISHED, WAITING)
        assert day_of(copy).is_dir() is kept
        shutil.rmtree(day_of(copy), ignore_errors=True)


def test_a_defect_in_the_replay_road_ends_in_program_error_and_the_fetched_day_is_gone(tmp_path, monkeypatch):
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")
    job = make_job(tmp_path, [copy])
    job_path = write_job(tmp_path / "job.json", job)

    def defect(_series, _since):
        raise KeyError("a defect, not a failure of the world")
    monkeypatch.setattr(rr, "list_series", defect)
    fake_rsync(monkeypatch, returncode=30)                                                    # the fetch was cut short as well
    assert rr.run(job_path) == 0
    assert result_of(job)["outcome"] == PROGRAM_ERROR
    assert not day_of(copy).exists()


# ===== the ordinary path ==========================================================================================================

def test_run_removes_the_day_it_fetched_and_still_writes_its_result(tmp_path, monkeypatch):
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")
    job = make_job(tmp_path, [copy], targets=SHORT)
    job_path = write_job(tmp_path / "job.json", job)
    fake_rsync(monkeypatch)
    assert rr.run(job_path) == 0
    assert result_of(job)["outcome"] == NOTHING_OPEN
    assert not day_of(copy).exists() and (tmp_path / "n100").is_dir()           # the day, not the copy's root


@pytest.mark.skipif(os.geteuid() == 0, reason="root can remove what a read-only directory holds")
def test_a_day_that_cannot_be_removed_does_not_change_the_outcome(tmp_path, monkeypatch):
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")
    job = make_job(tmp_path, [copy], targets=SHORT)
    job_path = write_job(tmp_path / "job.json", job)
    room_dir = day_of(copy).parent
    fake_rsync(monkeypatch, after=lambda day: room_dir.chmod(0o500))        # the day cannot be unlinked from a read-only directory
    try:
        assert rr.run(job_path) == 0
        assert day_of(copy).is_dir()
    finally:
        room_dir.chmod(0o700)
    assert result_of(job)["outcome"] == NOTHING_OPEN


def test_a_landed_recording_is_its_own_file_and_survives_the_removal_of_the_day_it_was_cut_from(tmp_path, world):
    journal = w.journal(tmp_path / "n100.jsonl", w.stem_for(150), seconds=300.0, opened=150, closed=450)
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data", events=str(journal))
    job = make_job(tmp_path, [copy], targets=((200, 400),))
    others = bystanders(tmp_path, copy)
    fetch = fetching(world["flv"], world["flv"].with_suffix(".xml"))
    result = rr.rescue(job, fetch=fetch, lister=lambda *a: pytest.fail("no replay needed"))
    assert result.outcome == LANDED and len(result.landed) == 1
    assert not day_of(copy).exists()
    for suffix in (".flv", ".xml", ".copy-provenance.json"):
        landed = Path(job.landing_dir) / f"{result.landed[0]}{suffix}"
        assert landed.is_file() and not landed.is_symlink() and landed.stat().st_nlink == 1 and landed.stat().st_size > 0, suffix
    assert rr.duration(Path(job.landing_dir) / f"{result.landed[0]}.flv") > 100
    assert {path: snapshot(path) for path in others} == others


# ===== what is never removed =====================================================================================================

def test_a_copy_without_rsync_from_is_not_ours_in_any_ending(tmp_path):
    plain = Copy("local", str(tmp_path / "local"))
    fill(day_of(plain))
    before = snapshot(day_of(plain))
    for job_args, rescue_args in ((dict(targets=SHORT), {}), ({}, {}), ({}, dict(lister=listing_down)),
                                  (dict(attempt=MAX_ATTEMPTS), dict(lister=listing_down))):
        rr.rescue(make_job(tmp_path, [plain], **job_args), **{"lister": listed_nothing, **rescue_args})
        assert snapshot(day_of(plain)) == before
    write_job(tmp_path / "work" / rr.JOB_FILE, make_job(tmp_path, [plain]))
    assert rr.clean(tmp_path / "work") == 0 and snapshot(day_of(plain)) == before


def test_a_symlinked_root_or_room_or_day_is_not_followed(tmp_path):
    fill(tmp_path / "real-root" / w.ROOM / w.DATE)
    (tmp_path / "linked-root").symlink_to(tmp_path / "real-root", target_is_directory=True)
    fill(tmp_path / "elsewhere")
    (tmp_path / "linked-day" / w.ROOM).mkdir(parents=True)
    (tmp_path / "linked-day" / w.ROOM / w.DATE).symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    fill(tmp_path / "real-room" / w.DATE)
    (tmp_path / "linked-room").mkdir()
    (tmp_path / "linked-room" / w.ROOM).symlink_to(tmp_path / "real-room", target_is_directory=True)
    copies = [Copy(name, str(tmp_path / name), rsync_from=f"host:/{name}") for name in ("linked-root", "linked-day", "linked-room")]
    guarded = (tmp_path / "real-root", tmp_path / "elsewhere", tmp_path / "real-room")
    before = {path: snapshot(path) for path in guarded}
    rr.rescue(make_job(tmp_path, copies, targets=SHORT), fetch=lambda c, d: None, lister=listed_nothing)
    write_job(tmp_path / "work" / rr.JOB_FILE, make_job(tmp_path, copies))
    assert rr.clean(tmp_path / "work") == 0
    assert {path: snapshot(path) for path in guarded} == before
    assert (tmp_path / "linked-root").is_symlink() and (tmp_path / "linked-day" / w.ROOM / w.DATE).is_symlink()


# ===== clean =====================================================================================================================

def test_clean_after_a_vanished_job_removes_the_day_the_job_file_names(tmp_path):
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")
    job = make_job(tmp_path, [copy])
    fill(day_of(copy))
    others = bystanders(tmp_path, copy)
    (job.work / "dl").mkdir(parents=True)
    write_job(job.work / rr.JOB_FILE, job)
    assert rr.clean(job.work) == 0
    assert not day_of(copy).exists() and not (job.work / "dl").exists() and (job.work / rr.JOB_FILE).is_file()
    assert {path: snapshot(path) for path in others} == others


def test_clean_while_a_rescue_holds_the_lock_removes_nothing(tmp_path):
    copy = Copy("n100", str(tmp_path / "n100"), rsync_from="host:/data")
    job = make_job(tmp_path, [copy])
    fill(day_of(copy))
    write_job(job.work / rr.JOB_FILE, job)
    with open(job.work / rr.LOCK_FILE, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert rr.clean(job.work) == 75
    assert day_of(copy).is_dir()


def test_clean_of_a_work_directory_without_a_job_file_removes_only_its_media(tmp_path):
    work = tmp_path / "work"
    (work / "dl").mkdir(parents=True)
    assert rr.clean(work) == 0 and not (work / "dl").exists()
