"""A rescued piece is part of the recording (REQUIREMENTS §10 「录播持久在115」; the admin's ruling on U721,): archived, uploaded and
reclaimed like a recorded one, and never deleted from the machine before the cloud disk holds it under the same name and size.  The mover's
side (the archive row, the copies to 115 and 123) is tested in tests/test_recording_spool_mover.py; here, the lane's side.
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import replay_world as w
from test_replay_rescue_review import _bash

from ops.recording import recording_archive as identity
from src.autoslice.manual_lane import discover_media as dm
from src.autoslice.manual_lane import replay_land as rl


def test_the_lane_and_the_archive_mean_the_same_two_provenance_suffixes_and_schema():
    assert set(identity.RESCUE_SUFFIXES) == {dm.REPLAY_SUFFIX, dm.COPY_SUFFIX}
    assert identity.RESCUE_SCHEMA == rl.PROVENANCE_SCHEMA
    assert identity.RECEIPT_SUFFIX == dm.RECEIPT_SUFFIX             # the mover's receipt is what the lane waits for: one word for it


@pytest.fixture
def host(tmp_path, monkeypatch):
    direct, archive = tmp_path / "direct" / w.ROOM, tmp_path / "archive" / w.ROOM
    days = ["2026-11-01", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"]
    for day in days:
        (direct / day).mkdir(parents=True)
        (direct / day / f"{w.ROOM}_{day.replace('-', '')}-20-00-00.flv").write_bytes(b"x")
    fake = type("L", (), {"recordings_direct_host": "", "room_id": w.ROOM})()
    monkeypatch.setattr(dm, "layout", lambda: fake)
    monkeypatch.setattr(dm, "direct_room", lambda: str(direct))
    monkeypatch.setattr(dm, "archive_room", lambda: str(archive))
    return direct, archive, _bash(tmp_path)


def _land(direct: Path, day: str = "2026-11-01") -> str:
    stem = f"{w.ROOM}_{day.replace('-', '')}-21-00-00"
    (direct / day / f"{stem}.flv").write_bytes(b"rescued video" * 20_000)       # over stub_max_bytes
    (direct / day / f"{stem}.xml").write_bytes(b"<i/>")
    (direct / day / f"{stem}{dm.REPLAY_SUFFIX}").write_text(json.dumps({"schema": rl.PROVENANCE_SCHEMA, "stem": stem}))
    return stem


def _sweep(bash, *dirs):
    """The lane's clearing of released day directories (`discover_media.sweep_command`), for real on this machine; the files are a week old."""
    for day in dirs:
        directory = Path(dm.direct_room()) / day
        for path in (*directory.iterdir(), directory):
            os.utime(path, (time.time() - 7 * 86400,) * 2)
    result = bash.run_script(name="sweep", body=dm.sweep_command(dirs, stub_max=120_000, remove=True), timeout=60)
    return dm.read_sweep(result.stdout)


def test_a_released_day_with_a_rescued_piece_is_cleared_only_when_the_archive_holds_every_file_under_the_same_name_and_size(host):
    direct, archive, bash = host
    stem = _land(direct)
    day = direct / "2026-11-01"
    (archive / "2026-11-01").mkdir(parents=True)
    # the video is still here: whatever the archive holds, it is `reclaim_recordings` that lets a video go (115 same size + the mover's receipt)
    kept = _sweep(bash, "2026-11-01")
    assert f"{stem}.flv video" in kept["kept"]["2026-11-01"] and day.exists()
    shutil.copy(day / f"{stem}.flv", archive / "2026-11-01" / f"{stem}.flv")
    (day / f"{stem}.flv").unlink()                                         # the lane reclaimed it: 115 holds it
    still = _sweep(bash, "2026-11-01")                                     # the danmaku and the provenance are not on 115
    assert set(still["kept"]["2026-11-01"]) == {f"{stem}.xml not_on_115", f"{stem}{dm.REPLAY_SUFFIX} not_on_115"} and day.exists()
    (archive / "2026-11-01" / f"{stem}.xml").write_bytes(b"<i/>x")          # another size
    assert f"{stem}.xml not_on_115" in _sweep(bash, "2026-11-01")["kept"]["2026-11-01"]
    for suffix in (".xml", dm.REPLAY_SUFFIX):
        shutil.copy(day / f"{stem}{suffix}", archive / "2026-11-01" / f"{stem}{suffix}")
    (day / f"{stem}{dm.RECEIPT_SUFFIX}").write_text("{}")                  # the mover's receipt is the lane's own marker: it goes with the day
    done = _sweep(bash, "2026-11-01")
    assert done["swept"] == ["2026-11-01"] and not day.exists()


def test_a_rescued_piece_is_reclaimed_by_the_lane_like_a_recorded_one(tmp_path, monkeypatch):
    """auto_run.reclaim_recordings deletes the lane's copy of a released day's video once 115 has the same name and size and the spool has
    let go: a rescued piece is such a video (a ledger segment), so it goes by the same rule - and not before the archive has it."""
    from fakes import FakeRemote
    from test_auto_round import _days

    from src.autoslice.manual_lane import auto_run as ar
    from src.autoslice.manual_lane import discover
    from src.autoslice.manual_lane.adapters import RemoteResult

    date = "2026-11-15"
    direct, arch, spool = (tmp_path / name / "room" for name in ("direct", "archive", "spool"))
    for root in (direct, arch, spool):
        (root / date).mkdir(parents=True)
    big = b"0" * 2_000_000
    (direct / date / "rescued.flv").write_bytes(big)
    (direct / date / f"rescued{dm.REPLAY_SUFFIX}").write_text("{}")
    _days(tmp_path, {date: "COMPLETE"})
    doc = json.loads(discover.ledger_path(tmp_path).read_text())
    doc["days"][date]["recording_coverage"] = {"gaps": [{"status": "OPEN"}]}
    doc["days"][date]["segments"] = [{"path": str(direct / date / "rescued.flv"), "rescued": "replay"}]
    discover.ledger_path(tmp_path).write_text(json.dumps(doc))
    topology = tmp_path / "topology.json"
    topology.write_text(json.dumps({"spool_root": str(tmp_path / "spool")}))
    monkeypatch.setattr(ar, "TOPOLOGY_FILE", topology)
    monkeypatch.setattr(ar, "layout", lambda: type("L", (), {"room_id": "room"})())
    monkeypatch.setattr(dm, "direct_room", lambda: str(direct))
    monkeypatch.setattr(dm, "archive_dir", lambda d: f"{arch}/{d}")
    monkeypatch.setattr(ar, "root_script", lambda cmd, env: cmd.replace("'\\''", "'") + "\n")

    def run(name, body, remote):
        done = subprocess.run(["bash", "-c", body], capture_output=True, text=True)
        return RemoteResult(done.returncode, done.stdout, done.stderr)
    def deleted(done):
        return [e for e in done if e.get("deleted")]
    first = ar.reclaim_recordings(tmp_path, {"clips": {}}, FakeRemote(on_script=run))
    assert not deleted(first) and (direct / date / "rescued.flv").exists()            # the archive does not have it: it stays
    (arch / date / "rescued.flv").write_bytes(big)
    second = ar.reclaim_recordings(tmp_path, {"clips": {}}, FakeRemote(on_script=run))
    # 115 shows the name and the size, but the spool mover (the one that judges "safe on 115 and 123") has not left its receipt: it stays
    assert not deleted(second) and (direct / date / "rescued.flv").exists()
    (direct / date / f"rescued{dm.RECEIPT_SUFFIX}").write_text("{}")
    third = ar.reclaim_recordings(tmp_path, {"clips": {}}, FakeRemote(on_script=run))
    assert deleted(third)[0]["deleted"] == ["rescued.flv"] and not (direct / date / "rescued.flv").exists()
