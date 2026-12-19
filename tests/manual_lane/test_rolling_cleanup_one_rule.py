"""One rule for when the lane's local copy of a recorded day may go (admin, rolling-cleanup).

the channel's request.
Witness: - the ledger said COMPLETE with no `recordings_reclaimed` note, and the directory vanished when a newer day's directory
appeared, while `semantictalk_1405840_1499040_12081200` was still uncut.  `discover_media.copy_direct` removed every day directory but the
newest `direct_keep_days`, looking neither at the clips nor at 115.  The rule is `auto_run.recordings_released` (+ 115 under the same name and
size, per file) and nothing else: these tests run the host's scripts for real in a temporary tree.
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeRemote
from test_auto_round import clip
from test_replay_rescue_review import _bash

from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane import discover
from src.autoslice.manual_lane import discover_media as dm
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.state import ClipState

ROOM = "22966160"
DAY = 86400
OLD = "2026-11-20"                      # far enough back that every report threshold has passed
BIG = b"0" * 2_000_000                  # over media_min_bytes
STEM = f"{ROOM}_20261120-20-00-00"


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.task = tmp_path, tmp_path / "task"
        self.direct, self.arch, self.spool = (tmp_path / n / ROOM for n in ("direct", "archive", "spool"))
        for root in (self.direct, self.arch, self.spool):
            root.mkdir(parents=True)
        self.days: dict[str, dict] = {}
        topology = tmp_path / "topology.json"
        topology.write_text(json.dumps({"spool_root": str(tmp_path / "spool")}))
        monkeypatch.setattr(ar, "TOPOLOGY_FILE", topology)
        monkeypatch.setattr(ar, "layout", lambda: SimpleNamespace(room_id=ROOM, session_root=lambda d: str(tmp_path / "work" / d)))
        monkeypatch.setattr(dm, "layout", lambda: SimpleNamespace(room_id=ROOM, recordings_direct_host=""))
        monkeypatch.setattr(dm, "direct_room", lambda: str(self.direct))
        monkeypatch.setattr(dm, "archive_room", lambda: str(self.arch))
        monkeypatch.setattr(dm, "archive_dir", lambda d: f"{self.arch}/{d}")
        monkeypatch.setattr(ar, "root_script", lambda cmd, env: cmd.replace("'\\''", "'") + "\n")
        monkeypatch.setattr(ar, "_published", lambda remote, states: {c: None for c in states if c.startswith("pub")})
        self.bash = _bash(tmp_path)
        self.remote = FakeRemote(on_script=lambda n, body, r: RemoteResult(*(lambda d: (d.returncode, d.stdout, d.stderr))(
            subprocess.run(["bash", "-c", body], capture_output=True, text=True))))

    def day(self, date, files, *, status="COMPLETE", on_115=(), segments=None, old=True, dir_date=None):
        """The day's directory with `files` (name -> bytes) here, `on_115` of them also under the same name and size there."""
        directory = self.direct / (dir_date or date)
        directory.mkdir(exist_ok=True)
        for name, data in files.items():
            (directory / name).write_bytes(data)
            if name in on_115:
                (self.arch / (dir_date or date)).mkdir(exist_ok=True)
                (self.arch / (dir_date or date) / name).write_bytes(data)
        if old:
            past = time.time() - 5 * DAY
            for path in (*directory.iterdir(), directory):
                os.utime(path, (past, past))
        videos = [n for n in files if n.endswith(".flv")] if segments is None else segments
        self.days[date] = {"status": status, "segments": [{"path": str(directory / n)} for n in videos]}
        return directory

    def clip(self, cid, date, steps):
        state = clip(self.task, cid, steps)
        state.data["clip"]["recording_date"] = date
        state.save()
        return state

    def write_ledger(self):
        discover.ledger_path(self.task).parent.mkdir(parents=True, exist_ok=True)
        discover.ledger_path(self.task).write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": self.days}))

    def round(self, *, dry_run=False, now=None):
        """What the round does to the recordings: the discover step's copy, then the lane's reclaim."""
        self.write_ledger()
        assert dm.copy_direct(self.bash)["status"] == "OK"
        return ar.reclaim_recordings(self.task, {"clips": {}}, self.remote, dry_run=dry_run, now=now)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


PUBLISHED = {"review": {"status": "DONE"}, "upload": {"status": "DONE"}}
OPEN = {"review": {"status": "DONE"}}                                  # reviewed, not sent: the day still waits for it
FILES = {f"{STEM}.flv": BIG, f"{STEM}.xml": b"<i>chat</i>", ".source": b"spool\n"}


def newer_days(world, count=4):
    """Directories of newer days: the old rule removed every directory but the newest three."""
    for n in range(count):
        (world.direct / f"2026-12-{n + 1:02d}").mkdir()


def entry(done, status):
    return next((e for e in done if e.get("status") == status), None)


def test_an_old_day_with_a_clip_not_done_keeps_its_recording_and_is_reported_every_round(world):
    newer_days(world)
    directory = world.day(OLD, FILES, on_115=FILES)
    world.clip("making", OLD, OPEN)
    for _ in range(2):
        done = world.round()
        assert (directory / f"{STEM}.flv").read_bytes() == BIG and (directory / f"{STEM}.xml").exists()
        kept = entry(done, "KEPT_OLD_DAY")
        assert kept and kept["date"] == OLD and any("clips not done with: making" in why for why in kept["why"]) and kept["mib"] >= 1
        assert not any(e.get("deleted") for e in done)


def test_a_day_whose_clips_are_done_and_that_115_holds_goes_whole(world):
    newer_days(world)
    directory = world.day(OLD, FILES, on_115={f"{STEM}.flv", f"{STEM}.xml"})
    world.clip("pub1", OLD, PUBLISHED)
    done = world.round()
    assert not directory.exists()
    assert [e["deleted"] for e in done if "deleted" in e] == [[f"{STEM}.flv"]]
    assert entry(done, "SWEPT")["left_over"] and OLD not in {e["date"] for e in done if e.get("status") == "KEPT_OLD_DAY"}


def test_a_done_day_is_not_deleted_where_115_lacks_the_file_or_holds_another_size(world):
    newer_days(world)
    directory = world.day(OLD, FILES, on_115={f"{STEM}.xml"})
    (world.arch / OLD).mkdir(exist_ok=True)
    (world.arch / OLD / f"{STEM}.flv").write_bytes(BIG[:-1])                         # 115 holds a part of it
    world.clip("pub1", OLD, PUBLISHED)
    done = world.round()
    assert (directory / f"{STEM}.flv").exists() and directory.exists()
    kept = entry(done, "KEPT_OLD_DAY")
    assert kept and any(f"{STEM}.flv video" in why for why in kept["why"])


def test_a_done_day_keeps_a_chat_file_115_does_not_hold_and_says_so(world):
    chat = b"<i>chat</i>" + BIG                                                      # a chat file large enough for the report to name the directory
    directory = world.day(OLD, {**FILES, f"{STEM}.xml": chat}, on_115={f"{STEM}.flv"})
    world.clip("pub1", OLD, PUBLISHED)
    done = world.round()
    assert not (directory / f"{STEM}.flv").exists()                                  # the video went: 115 holds it
    assert (directory / f"{STEM}.xml").read_bytes() == chat                         # the chat did not: 115 does not hold it
    assert any(f"{STEM}.xml not_on_115" in why for why in entry(done, "KEPT_OLD_DAY")["why"])


def test_a_day_the_ledger_does_not_have_or_has_not_finished_is_kept_and_reported(world):
    newer_days(world)
    world.day("2026-11-05", FILES, on_115=FILES, segments=[])                        # before auto_not_before: no ledger segment lies here
    world.day("2026-11-21", {f"{ROOM}_20261121-20-00-00.flv": BIG}, on_115={f"{ROOM}_20261121-20-00-00.flv"}, status="PARTIAL")
    done = world.round()
    kept = {e["date"]: e for e in done if e.get("status") == "KEPT_OLD_DAY"}
    assert any("no recording of a day in the ledger" in why for why in kept["2026-11-05"]["why"])
    assert any("discovery is PARTIAL" in why for why in kept["2026-11-21"]["why"])
    assert (world.direct / "2026-11-05" / f"{STEM}.flv").exists() and (world.direct / "2026-11-21").exists()


def test_a_clip_nobody_has_written_to_for_stale_days_and_that_can_be_rebuilt_lets_its_day_go_where_115_holds_the_recording(world):
    directory = world.day(OLD, FILES, on_115={f"{STEM}.flv", f"{STEM}.xml"})
    state = world.clip("idle", OLD, OPEN)
    srt = world.tmp / "bcut.srt"
    srt.write_text("1\n")
    state.data["clip"]["mac_bcut_srt"] = str(srt)
    state.save()
    long_ago = time.time() - 8 * DAY
    for path in (state.path, srt):
        os.utime(path, (long_ago, long_ago))
    assert ar.recordings_released(world.task, {OLD: {"status": "COMPLETE"}}, {"idle": state}, {}, now=time.time()) == [OLD]
    assert ar.recordings_released(world.task, {OLD: {"status": "COMPLETE"}}, {"idle": state}, {}, now=long_ago) == []     # a week earlier it was waited for
    world.round()
    assert not directory.exists()
    # the same clip with a recording 115 does not hold: given up on, but nothing of the recording goes
    other = world.day("2026-11-21", {f"{ROOM}_20261121-20-00-00.flv": BIG})
    moved = world.clip("idle2", "2026-11-21", OPEN)
    moved.data["clip"]["mac_bcut_srt"] = str(srt)
    moved.save()
    os.utime(moved.path, (long_ago, long_ago))
    world.round()
    assert (other / f"{ROOM}_20261121-20-00-00.flv").exists()


def test_a_directory_shared_by_two_broadcast_days_goes_only_when_both_are_released(world):
    """A calendar directory holds the small hours of the day before (U429): day A's video is gone, day B (its own files) still waits."""
    a, b = f"{ROOM}_20261120-20-00-00", f"{ROOM}_20261121-01-00-00"
    directory = world.day("2026-11-20", {f"{a}.flv": BIG, f"{a}.xml": b"a", f"{b}.flv": BIG, f"{b}.xml": b"b"}, on_115=[f"{a}.flv", f"{a}.xml", f"{b}.flv", f"{b}.xml"],
                          segments=[f"{a}.flv"])
    world.days["2026-11-19"] = {"status": "COMPLETE", "segments": [{"path": str(directory / f"{b}.flv")}]}
    world.clip("pub1", "2026-11-20", PUBLISHED)
    world.clip("making", "2026-11-19", OPEN)
    world.round()
    assert not (directory / f"{a}.flv").exists() and (directory / f"{b}.flv").exists() and (directory / f"{a}.xml").exists()
    world.clip("pub2", "2026-11-19", PUBLISHED)
    ClipState.load(world.task / "state/making.json").path.unlink()
    world.round()
    assert not directory.exists()


def test_a_stub_shell_is_not_a_last_copy_and_a_file_written_today_is_not_touched(world):
    stub = f"{ROOM}_20261120-19-59-00"
    files = {**FILES, f"{stub}.flv": b"s" * 100_000, f"{stub}.xml": b"<i/>"}              # under stub_max_bytes: discovery skips it, 115 never had it
    directory = world.day(OLD, files, on_115={f"{STEM}.flv", f"{STEM}.xml"}, segments=[f"{STEM}.flv", f"{stub}.flv"])
    world.clip("pub1", OLD, PUBLISHED)
    world.round()
    assert not directory.exists()
    fresh = world.day("2026-11-22", {**FILES, f"{STEM}.xml": b"<i>chat</i>" + BIG}, on_115=FILES, old=False, segments=[f"{STEM}.flv"])
    world.clip("pub2", "2026-11-22", PUBLISHED)
    done = world.round()
    assert (fresh / f"{STEM}.xml").exists()                                           # the video went; the directory was written in the last 24 h
    assert any("written in the last 24 hours" in why for why in entry(done, "KEPT_OLD_DAY")["why"])


def test_a_dry_run_says_what_it_would_clear_and_deletes_nothing(world):
    """Its videos were reclaimed in an earlier round (a dry run deletes none, so it cannot see the directory after them)."""
    directory = world.day(OLD, {k: v for k, v in FILES.items() if not k.endswith(".flv")}, on_115={f"{STEM}.xml"}, segments=[f"{STEM}.flv"])
    world.clip("pub1", OLD, PUBLISHED)
    world.write_ledger()
    before = sorted(p.name for p in directory.iterdir())
    done = ar.reclaim_recordings(world.task, {"clips": {}}, world.remote, dry_run=True)
    assert sorted(p.name for p in directory.iterdir()) == before
    swept = entry(done, "SWEPT")
    assert swept and {Path(f["path"]).name for f in swept["files"]} == {f"{STEM}.xml", ".source"}


# ----- the guards: the direct directory has one deleter -----

def test_copy_direct_deletes_nothing_whatever_the_age_of_the_days(world):
    for n in range(8):
        world.day(f"2026-11-{n + 10:02d}", {f"{ROOM}_202611{n + 10:02d}-20-00-00.flv": BIG}, on_115=())
    before = sorted(p.relative_to(world.direct).as_posix() for p in world.direct.rglob("*"))
    assert dm.copy_direct(world.bash)["status"] == "OK"
    assert sorted(p.relative_to(world.direct).as_posix() for p in world.direct.rglob("*")) == before


def test_no_second_place_deletes_the_direct_directory():
    """The deleters of the lane's recordings are `auto_run.reclaim_recordings` (videos) and `discover_media.sweep_command` (what is left):
    any other source file that names the direct directory and deletes something is a second rule for when a recording may go."""
    import inspect

    root = Path(ar.__file__).resolve().parents[3]
    deleting = re.compile(r"\brm\s+-|\brmtree\b|\.unlink\(|\s-delete\b|\bos\.remove\b|\brmdir\b|\bos\.unlink\b")
    names = re.compile(r"recordings-direct|recordings_direct_root|direct_room\b")
    allowed = {"src/autoslice/manual_lane/auto_run.py", "src/autoslice/manual_lane/discover_media.py"}
    found = {p.relative_to(root).as_posix() for sub in ("src", "ops", "scripts") for p in (root / sub).rglob("*")
             if p.suffix in {".py", ".sh"} and (text := p.read_text(encoding="utf-8")) and names.search(text) and deleting.search(text)}
    assert found <= allowed, f"a second deleter of the direct recordings directory: {sorted(found - allowed)}"
    assert not deleting.search(inspect.getsource(dm.copy_direct)) and "keep=" not in inspect.getsource(dm.copy_direct)
    assert "direct_keep_days" not in (root / "assets/manual_lane/lane_rules.json").read_text(encoding="utf-8")


# ----- the preview reads what the real run reads: 115 is /root/..., which only root can look into -----

@pytest.fixture
def closed_115(world, monkeypatch):
    """115 is closed to this user (mode 000 on the archive's root) and open to what `root_script` runs: the elevation, simulated as a wrapper that
    opens the directory for the command and closes it again.  Nothing here uses sudo."""
    root = world.tmp / "archive"

    def elevated(cmd, env):
        return f'chmod 700 "{root}"\n{cmd.replace(chr(39) + chr(92) + chr(39) + chr(39), chr(39))}\nrc=$?\nchmod 000 "{root}"\nexit $rc\n'
    monkeypatch.setattr(ar, "root_script", elevated)
    world.close_115 = lambda: root.chmod(0o000)            # after the test has put its files there
    yield world
    root.chmod(0o700)


def preview(world):
    world.write_ledger()
    return ar.reclaim_dry_run(world.task, now=time.time())["by_day"]


def test_the_preview_lists_the_videos_the_real_run_deletes_though_only_root_reads_115(closed_115):
    world = closed_115
    world.day(OLD, FILES, on_115={f"{STEM}.flv", f"{STEM}.xml"})
    (world.direct / OLD / ".source").unlink()
    world.clip("pub1", OLD, PUBLISHED)
    world.close_115()
    planned = next(e for e in preview(world)[OLD] if "deleted" in e)
    assert planned["deleted"] == [f"{STEM}.flv"] and [Path(f["path"]).name for f in planned["files"]] == [f"{STEM}.flv"]
    assert (world.direct / OLD / f"{STEM}.flv").exists()                                  # a preview deletes nothing
    real = next(e for e in world.round() if "deleted" in e)
    assert real["deleted"] == planned["deleted"] and not (world.direct / OLD / f"{STEM}.flv").exists()


def test_the_preview_lists_the_small_files_the_real_run_clears_though_only_root_reads_115(closed_115):
    world = closed_115
    directory = world.day(OLD, {k: v for k, v in FILES.items() if not k.endswith(".flv")}, on_115={f"{STEM}.xml"}, segments=[f"{STEM}.flv"])
    world.clip("pub1", OLD, PUBLISHED)
    world.close_115()
    planned = entry(preview(world)[OLD], "SWEPT")
    assert planned and {Path(f["path"]).name for f in planned["files"]} == {f"{STEM}.xml", ".source"} and directory.exists()
    real = entry(world.round(), "SWEPT")
    assert sorted(real["left_over"]) == sorted(planned["left_over"]) and not directory.exists()


def test_a_115_that_cannot_be_read_fails_the_day_instead_of_reporting_its_files_missing(world, monkeypatch):
    root = world.tmp / "archive"
    world.day(OLD, FILES, on_115={f"{STEM}.flv", f"{STEM}.xml"})
    world.clip("pub1", OLD, PUBLISHED)
    root.chmod(0o000)
    try:
        world.write_ledger()
        for done in (ar.reclaim_recordings(world.task, {"clips": {}}, world.remote, dry_run=True), ar.reclaim_recordings(world.task, {"clips": {}}, world.remote)):
            failed = [e for e in done if e.get("status") == "FAILED"]
            assert failed and "ARCHIVE_UNREADABLE" in failed[0]["detail"] and not any(e.get("kept") for e in done)
        assert (world.direct / OLD / f"{STEM}.flv").exists()
    finally:
        root.chmod(0o700)


def test_a_preview_still_refuses_a_script_that_deletes_wrapped_in_the_elevation_or_not(world):
    from src.autoslice.manual_lane import adapters

    remote = ar._DryRemote(scripts_dir=str(world.tmp / "scripts"))
    for command in ('rm -f "$f"', "find . -type f -delete", "x=1; unlink y"):
        with pytest.raises(AssertionError, match="may not delete"):
            ar._as_root(remote, f"{ar.RECLAIM_SCRIPT}probe", command, 60)                    # the command is searched before the wrapper goes round it
        wrapped = adapters.root_script(command.replace("'", "'\\''"), env=())
        with pytest.raises(AssertionError, match="may not delete"):
            remote.run_script(name=f"{ar.RECLAIM_SCRIPT}probe", body=wrapped, timeout=60)    # a wrapped body handed in whole is refused too


def test_the_preview_of_a_given_up_days_discovery_media_checks_115_as_the_real_run_does(closed_115):
    """`reclaim_discover` lets a day with only given-up clips go where 115 holds all its recordings: that look at 115 is root's too."""
    world = closed_115
    world.day(OLD, FILES, on_115={f"{STEM}.flv"})
    state = world.clip("idle", OLD, OPEN)
    srt = world.tmp / "bcut.srt"
    srt.write_text("1\n")
    state.data["clip"]["mac_bcut_srt"] = str(srt)
    state.save()
    long_ago = time.time() - 8 * DAY
    for path in (state.path, srt):
        os.utime(path, (long_ago, long_ago))
    media = world.tmp / "work" / OLD / "discover" / "s1" / "audio.wav"
    media.parent.mkdir(parents=True)
    media.write_bytes(BIG)
    for path in (media, media.parent, media.parent.parent):
        os.utime(path, (long_ago, long_ago))
    world.close_115()
    planned = next(e for e in preview(world)[OLD] if e["what"] == "discover")
    assert [Path(f["path"]).name for f in planned["files"]] == ["audio.wav"] and "status" not in planned and media.exists()
    real = next(e for e in ar.reclaim_discover(world.task, {"clips": {}}, world.remote, now=time.time()) if e["what"] == "discover")
    assert real["files"] == 1 and not media.exists()
