"""The rescue reads the recordings next to a gap where the rest of the lane finds them: this machine, then 115 (source_read.find_recording).

the rest of that day's recordings were reclaimed from the media host and are only on 115, which root alone reads; the rescue read the
ledger's old paths as the lane user and would have ended AUDIO_DECODE_FAILED, retried 12 times, on files that were never missing from 115.
The fake host below runs the commands the controller would run as root for real, on a temporary directory standing for 115 (the existence and
size checks as `source_read` asks them, the copy as the staging script does it); the host tool runs in this process.  Synthetic media, no network.
"""

import json
import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import replay_world as w
from fakes import root_commands
from test_replay_rescue_state import GAP, NOW, InProcessHost, enabled, ledger_day, stub_host_tool, world  # noqa: F401 - the state tests' fixtures

from src.autoslice.manual_lane import discover_coverage as dc
from src.autoslice.manual_lane import discover_media
from src.autoslice.manual_lane import replay_rescue_sources as sources
from src.autoslice.manual_lane import replay_rescue_state as rs
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.discover import LEDGER_SCHEMA, ledger_path
from src.autoslice.manual_lane.replay_job import FAILED, LANDED, REFUSED, WAITING_SPACE, read_back

S = w.STREAM_START


class ArchiveHost(InProcessHost):
    """InProcessHost, plus the root commands of `source_read` and of the staging, run for real against `archive` (115)."""

    def __init__(self, *, unreadable: bool = False, launch_rc: int = 0):
        super().__init__()
        self.unreadable, self.launch_rc = unreadable, launch_rc

    def run_script(self, *, name, body, timeout):
        if name in {"source-exists", "source-size"}:
            self.calls.append(name)
            path = Path(shlex.split(root_commands(body)[0])[-1])
            if self.unreadable or not path.is_file():
                return RemoteResult(1, "", "")
            return RemoteResult(0, f"{path.stat().st_size}\n" if name == "source-size" else "", "")
        if name.startswith("rescue-probe-"):
            self.calls.append(name)
            return RemoteResult(3 if self.unreadable else 0, "ARCHIVE_UNREADABLE\n" if self.unreadable else "ARCHIVE_READABLE\n", "")
        if name.startswith("rescue-workdir-"):
            self.calls.append(name)
            return RemoteResult(subprocess.run(["bash", "-c", body], check=False).returncode, "", "")
        if name.startswith("rescue-stage-"):
            self.calls.append(name)
            argv = shlex.split(root_commands(body)[0])
            argv[0] = sys.executable
            done = subprocess.run(argv, capture_output=True, text=True, check=False)
            return RemoteResult(done.returncode, done.stdout, done.stderr)
        if "launch" in name and self.launch_rc:
            self.calls.append(name)
            return RemoteResult(self.launch_rc, "", "no way")
        return super().run_script(name=name, body=body, timeout=timeout)


@pytest.fixture
def place(tmp_path, monkeypatch, world, stub_host_tool):           # noqa: F811
    """Where the recordings are: the day's `local` directory (this machine) and `archive` (115); the ledger says both."""
    local, archive, task = tmp_path / "direct" / w.DATE, tmp_path / "115" / w.DATE, tmp_path / "task"
    monkeypatch.setattr(discover_media, "archive_dir", lambda date: str(tmp_path / "115" / date))
    monkeypatch.setattr(sources, "archive_dir", discover_media.archive_dir)

    class Place:
        def __init__(self):
            self.local, self.archive, self.task, self.tmp = local, archive, task, tmp_path
            self.day = ledger_day(world, tmp_path)
            for row in self.day["segments"]:
                source = Path(row["path"])
                row["path"], row["size"] = str(local / source.name), source.stat().st_size
            self.real = {row["name"]: Path(world["torn"].parent / Path(row["path"]).name) for row in self.day["segments"]}
            ledger_path(task).parent.mkdir(parents=True, exist_ok=True)
            ledger_path(task).write_text(json.dumps({"schema": LEDGER_SCHEMA, "days": {w.DATE: {"status": "COMPLETE", "segments": [
                {k: row[k] for k in ("name", "path", "size")} | {"stub": False} for row in self.day["segments"]]}}}))

        def put(self, where: Path, *names: str) -> None:
            where.mkdir(parents=True, exist_ok=True)
            for row in self.day["segments"]:
                if not names or row["name"] in names:
                    (where / f"{row['name']}.flv").write_bytes(self.real[row["name"]].read_bytes())

        def go(self, host, *, now=NOW, floor=1):          # the real line is 16 GiB: a developer's disk may be under it
            return rs.advance(day_dir=tmp_path / "day", date=w.DATE, day=self.day, windows=[dc.StreamWindow(S, S + 700)], remote=host, config=enabled(),
                              rules=w.rules_for_test(stage_free_floor_bytes=floor), room=w.ROOM, landing_dir=str(tmp_path / "landing"), work_dir=str(tmp_path / "work"),
                              now=now, task=task)

        @property
        def entry(self):
            return json.loads((tmp_path / "day" / rs.STATE_FILE).read_text(encoding="utf-8"))["gaps"][rs.key_of(GAP)]

    return Place()


def _launched(host):
    return [c for c in host.calls if c.startswith("rescue-launch-")]


def test_recordings_only_on_115_are_copied_to_the_work_directory_read_there_and_the_pieces_land_without_them(place, tmp_path):
    place.put(place.archive)                                         # 115 holds both; this machine none
    host = ArchiveHost()
    place.go(host)
    stage = [i for i, c in enumerate(host.calls) if c.startswith("rescue-stage-")]
    assert stage and stage[0] < host.calls.index(_launched(host)[0])
    job = json.loads((tmp_path / "day" / "replay-rescue-job.json").read_text(encoding="utf-8"))
    assert {Path(r["path"]).parent.as_posix() for r in job["recordings"]} == {(tmp_path / "work" / "src").as_posix()}
    place.go(host, now=NOW + 30)
    entry = place.entry
    assert entry["state"] == LANDED and entry["landed"], entry
    landed = sorted(p.name for p in (tmp_path / "landing").iterdir())
    assert landed and not [n for n in landed if n.startswith("src") or n.endswith(".part")]
    assert not (tmp_path / "landing" / "src").exists() and not (tmp_path / "work" / "src").exists()       # the copies went when the run ended


def test_a_recording_in_neither_place_is_named_with_both_places_and_is_not_retried(place, tmp_path):
    host = ArchiveHost()
    place.go(host)
    entry = place.entry
    assert entry["state"] == REFUSED and entry["kind"] == "SOURCE_RECORDING_MISSING" and entry["final"] is True and entry["attempts"] == 0
    name = f"{w.stem_for(300)}.flv"
    assert name in entry["detail"] and str(place.local) in entry["detail"] and str(place.archive / name) in entry["detail"]
    assert _launched(host) == [] and "本机和 115 都没有" in rs.describe(entry)
    place.go(host, now=NOW + 10 * 86400)                              # the same inputs: no launch, however long it waits
    assert _launched(host) == []


def test_not_enough_room_on_the_work_disk_waits_without_using_an_attempt_and_goes_on_when_there_is(place, tmp_path):
    place.put(place.archive)
    host = ArchiveHost()
    place.go(host, floor=1 << 62)
    entry = place.entry
    assert entry["state"] == WAITING_SPACE and entry["kind"] == "NO_SPACE" and entry["attempts"] == 0 and entry["next_attempt_at"] > NOW
    assert _launched(host) == [] and not (tmp_path / "work" / "src").exists() and "等空间" in rs.describe(entry)
    place.go(host, now=entry["next_attempt_at"] + 1)
    assert len(_launched(host)) == 1 and place.entry["attempts"] == 1


def test_a_copy_that_is_still_here_is_read_where_it_is_and_115_is_not_touched(place, tmp_path):
    place.put(place.local)
    place.put(place.archive)
    host = ArchiveHost()
    place.go(host)
    assert not [c for c in host.calls if c.startswith(("rescue-stage-", "rescue-probe-")) or c == "source-size"]
    job = json.loads((tmp_path / "day" / "replay-rescue-job.json").read_text(encoding="utf-8"))
    assert {r["path"] for r in job["recordings"]} == {str(place.local / f"{r['name']}.flv") for r in place.day["segments"]}
    assert not (tmp_path / "work" / "src").exists()


def test_115_that_cannot_be_read_just_now_is_a_wait_not_a_missing_recording(place):
    place.put(place.archive)
    host = ArchiveHost(unreadable=True)
    place.go(host)
    entry = place.entry
    assert entry["state"] == FAILED and entry["kind"] == "SOURCE_UNREADABLE" and entry["final"] is False and entry["attempts"] == 0
    assert entry["next_attempt_at"] > NOW and _launched(host) == []


def test_with_no_archive_configured_only_this_machine_is_looked_in_and_the_words_say_so(place, monkeypatch):
    def unconfigured(date):
        raise FileNotFoundError("no recorder topology")

    monkeypatch.setattr(discover_media, "archive_dir", unconfigured)
    monkeypatch.setattr(sources, "archive_dir", unconfigured)
    host = ArchiveHost()
    place.go(host)
    entry = place.entry
    assert entry["kind"] == "SOURCE_RECORDING_MISSING" and "no archive is configured" in entry["detail"] and str(place.local) in entry["detail"]
    assert "source-size" not in host.calls and _launched(host) == []


def test_a_launch_that_fails_after_the_copies_were_made_removes_them(place, tmp_path):
    place.put(place.archive)
    host = ArchiveHost(launch_rc=1)
    place.go(host)
    assert any(c.startswith("rescue-stage-") for c in host.calls) and not (tmp_path / "work" / "src").exists()
    assert place.entry["kind"] == "LAUNCH_FAILED" and place.entry["attempts"] == 0


def test_only_the_recordings_the_alignment_reads_are_wanted_never_a_stub_or_the_rest_of_the_day():
    rec = lambda t, **kw: w.rec(w.stem_for(t), Path(f"/gone/{w.stem_for(t)}.flv"), seconds=300.0, **kw)
    recs = (rec(-600), rec(0), rec(300), rec(600, stub=True), rec(1200), rec(1500), rec(1800))
    job = w.job_for(Path("/nowhere"), tuple(replace(r, duration=None if r.stub else r.duration) for r in recs), ((900, 1200),),
                    config=enabled())
    assert [r.name for r in read_back(job)] == [w.stem_for(t) for t in (1200, 1500, 300, 0)]


def test_the_low_space_line_in_the_rules_is_the_spool_movers_one():
    from ops.recording.recording_spool_mover import DISK_GUARD_MINIMUM

    from src.autoslice.manual_lane.replay_rescue_config import load_rules
    assert load_rules().stage_free_floor_bytes == DISK_GUARD_MINIMUM
