"""ops/recording/oci3_lane_spool_copy.sh: while the stream is live only chat files are copied; the videos reach the lane
by the mover's handover (one copy on the host, 维护者 2010-05-19), or by this copy once the stream is over and a video
was not handed over within HANDOVER_MIN."""
from __future__ import annotations

import grp
import os
import pwd
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ops" / "recording" / "oci3_lane_spool_copy.sh"
DAY = "2010-05-19"

gnu = shutil.which("rsync") and b"GNU" in subprocess.run(["find", "--version"], capture_output=True).stdout
pytestmark = pytest.mark.skipif(not gnu, reason="needs GNU find/stat/df and rsync (the media host)")


def _file(path: Path, minutes_ago: float, data: bytes = b"x" * 64) -> None:
    path.write_bytes(data)
    when = time.time() - minutes_ago * 60
    os.utime(path, (when, when))


def _run(tmp_path: Path) -> tuple[Path, Path]:
    day, lane, _ = _run_out(tmp_path)
    return day, lane


def _run_out(tmp_path: Path) -> tuple[Path, Path, str]:
    owner = f"{pwd.getpwuid(os.getuid()).pw_name}:{grp.getgrgid(os.getgid()).gr_name}"
    spool, lane = tmp_path / "spool", tmp_path / "lane"
    done = subprocess.run(["bash", str(SCRIPT), str(spool), str(lane), owner], check=True, capture_output=True,
                          text=True, env={**os.environ, "RESERVE_KB": "1"})
    return spool / DAY, lane / DAY, done.stdout


def _spool_day(tmp_path: Path) -> Path:
    day = tmp_path / "spool" / DAY
    day.mkdir(parents=True)
    return day


def test_while_live_only_chat_is_copied(tmp_path):
    day = _spool_day(tmp_path)
    _file(day / "a.flv", 120)
    _file(day / "a.xml", 120)
    _file(day / "b.flv", 0)                       # being recorded
    _, lane = _run(tmp_path)
    assert (lane / "a.xml").is_file()
    assert not (lane / "a.flv").exists() and not (lane / "b.flv").exists()
    assert (lane / ".copy_pending").is_file()


def test_after_the_stream_a_video_not_handed_over_in_time_is_copied(tmp_path):
    day = _spool_day(tmp_path)
    _file(day / "a.flv", 120)
    _file(day / "b.flv", 30)                      # stream over, still within the handover wait
    _, lane = _run(tmp_path)
    assert (lane / "a.flv").read_bytes() == (day / "a.flv").read_bytes()
    assert not (lane / "b.flv").exists()
    assert (lane / ".copy_pending").is_file()


def test_a_handed_over_video_is_not_copied_again(tmp_path):
    day = _spool_day(tmp_path)
    _file(day / "a.xml", 120)
    _file(day / "b.flv", 0)                       # being recorded
    _, lane = _run(tmp_path)
    _file(lane / "a.flv", 120)                    # renamed in by the mover; the spool has no a.flv any more
    _run(tmp_path)
    assert sorted(p.name for p in lane.iterdir()) == [".copy_pending", ".source", "a.flv", "a.xml"]


def test_a_video_the_mover_linked_is_neither_copied_nor_pending(tmp_path):
    # recording_spool_mover.link_to_lane gave the lane a second name for the sealed video: one inode, no copy.
    day = _spool_day(tmp_path)
    _file(day / "a.flv", 120)
    _file(day / "a.xml", 120)
    _file(day / "b.flv", 0)                       # being recorded
    lane = tmp_path / "lane" / DAY
    lane.mkdir(parents=True)
    os.link(day / "a.flv", lane / "a.flv")
    _, lane, out = _run_out(tmp_path)
    assert (lane / "a.flv").stat().st_ino == (day / "a.flv").stat().st_ino
    assert "LANE_SPOOL_COPY_FALLBACK" not in out
    assert (lane / ".copy_pending").is_file()     # b.flv is still being recorded


def test_a_video_copied_on_the_spool_file_system_is_reported_as_the_fallback(tmp_path):
    # What the mover cannot link (a stub it never seals, bytes a disposition binds) is still copied, and says so.
    day = _spool_day(tmp_path)
    _file(day / "a.flv", 120)
    _file(day / "a.xml", 120)
    _, lane, out = _run_out(tmp_path)
    assert (lane / "a.flv").read_bytes() == (day / "a.flv").read_bytes()
    assert "LANE_SPOOL_COPY_FALLBACK day=" + DAY + " videos=1 same_device=1" in out


def test_chat_only_copies_are_not_a_video_fallback(tmp_path):
    day = _spool_day(tmp_path)
    _file(day / "a.xml", 120)
    _file(day / "b.flv", 0)
    _, lane, out = _run_out(tmp_path)
    assert (lane / "a.xml").is_file() and "LANE_SPOOL_COPY_FALLBACK" not in out
