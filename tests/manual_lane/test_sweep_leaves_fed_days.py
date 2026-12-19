"""The clearing of released day directories leaves the directories the host's own recording still feeds (admin).

Witness: - the round of 10:57Z cleared the directory; at 10:58:38Z `.source`, the 118384-byte stub flv and its xml were back.
`ops/recording/oci3_lane_spool_copy.sh` (every two minutes) copies what the lane lacks from the newest two day directories of the spool, and
the mover never seals a stub shell, so a stub stays in the spool for good: clear once a day, refill within two minutes, and the report says
"a file was written in the last 24 hours" every round.  These tests run the real copy script and the real sweep in a temporary tree.
"""
import grp
import os
import pwd
import re
import subprocess
import time
from pathlib import Path

import pytest
from test_rolling_cleanup_one_rule import BIG, DAY, OLD, PUBLISHED, ROOM, STEM, World, entry

from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane.lane_rules import rules

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops" / "recording" / "oci3_lane_spool_copy.sh"
STUB = f"{ROOM}_20261120-19-59-00"
STUB_FILES = {f"{STUB}.flv": b"s" * 100_000, f"{STUB}.xml": b"<i/>"}     # under stub_max_bytes: discovery skips it, 115 never had it
NEWER = ("2026-11-22", "2026-11-23")


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def age(*paths, days=5):
    past = time.time() - days * DAY
    for path in paths:
        os.utime(path, (past, past))


def spool_day(world, date, files):
    directory = world.spool / date
    directory.mkdir(exist_ok=True)
    for name, data in files.items():
        (directory / name).write_bytes(data)
    age(*directory.iterdir(), directory)


def copy_script(world):
    """The real copy script, then the day a day later: what it wrote is old again (the sweep leaves a directory written within 24 hours)."""
    owner = f"{pwd.getpwuid(os.getuid()).pw_name}:{grp.getgrgid(os.getgid()).gr_name}"
    subprocess.run(["bash", str(SCRIPT), str(world.spool), str(world.direct), owner], check=True, capture_output=True, text=True,
                   env={**os.environ, "RESERVE_KB": "1"})
    for directory in world.direct.iterdir():
        age(*directory.iterdir(), directory)


def listing(directory):
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else None


def ledger_day(world, date, segments):
    world.days[date] = {"status": "COMPLETE", "segments": [{"path": str(world.direct / date / name)} for name in segments]}


def sweeps(done):
    return [e for e in done if e.get("status") in {"SWEPT", "KEPT_OLD_DAY"}]


def test_a_directory_the_spool_copy_feeds_is_left_alone_and_does_not_come_and_go(world):
    for date in (OLD, NEWER[0]):
        spool_day(world, date, STUB_FILES)
    ledger_day(world, OLD, [f"{STUB}.flv"])
    world.clip("pub1", OLD, PUBLISHED)
    copy_script(world)
    fed = world.direct / OLD
    assert listing(fed) == sorted([".source", *STUB_FILES])
    seen = []
    for _ in range(3):
        done = world.round()
        seen.append(listing(fed))
        assert sweeps(done) == [], done                       # nothing swept, and no line for a directory of stub shells
        copy_script(world)
    assert all(names == seen[0] and names is not None for names in seen)


def test_a_directory_outside_the_fed_days_still_goes_and_stays_gone(world):
    spool_day(world, OLD, STUB_FILES)                          # the third newest day of the spool: the script no longer feeds it
    for date in NEWER:
        spool_day(world, date, STUB_FILES)
    ledger_day(world, OLD, [f"{STUB}.flv"])
    world.clip("pub1", OLD, PUBLISHED)
    old = world.direct / OLD
    old.mkdir()
    for name, data in {**STUB_FILES, ".source": b"spool\n"}.items():
        (old / name).write_bytes(data)
    age(*old.iterdir(), old)
    done = world.round()
    assert not old.exists() and entry(done, "SWEPT")["date"] == OLD
    for _ in range(2):
        copy_script(world)
        done = world.round()
        assert not old.exists() and sweeps(done) == []


def test_a_fed_day_whose_spool_holds_no_video_is_not_fed_and_goes(world):
    spool_day(world, OLD, {f"{STUB}.xml": b"<i/>"})            # one of the newest two days, but nothing for the script to copy
    spool_day(world, NEWER[0], STUB_FILES)
    ledger_day(world, OLD, [f"{STUB}.flv"])
    world.clip("pub1", OLD, PUBLISHED)
    old = world.direct / OLD
    old.mkdir()
    (old / ".source").write_bytes(b"spool\n")
    age(*old.iterdir(), old)
    assert entry(world.round(), "SWEPT")["date"] == OLD and not old.exists()


def test_the_preview_lists_what_the_real_run_clears_beside_a_fed_day(world):
    """Two directories of the same state: one in the newest two days of the spool (left alone), one outside them (cleared)."""
    for date in (OLD, "2026-11-21", *NEWER[:1]):
        spool_day(world, date, STUB_FILES)
    for date in (OLD, "2026-11-21"):
        ledger_day(world, date, [f"{STUB}.flv"])
        world.clip(f"pub{date}", date, PUBLISHED)
        directory = world.direct / date
        directory.mkdir()
        for name, data in {**STUB_FILES, ".source": b"spool\n"}.items():
            (directory / name).write_bytes(data)
        age(*directory.iterdir(), directory)
    world.write_ledger()
    preview = [e for e in ar.reclaim_recordings(world.task, {"clips": {}}, world.remote, dry_run=True) if e.get("status") == "SWEPT"]
    assert (world.direct / OLD).exists()                       # the preview deleted nothing
    real = [e for e in world.round() if e.get("status") == "SWEPT"]
    assert [e["date"] for e in preview] == [e["date"] for e in real] == [OLD]
    assert sorted(Path(f["path"]).name for f in preview[0]["files"]) == sorted(real[0]["left_over"])
    assert not (world.direct / OLD).exists() and (world.direct / "2026-11-21").exists()


def test_a_kept_directory_without_a_large_file_is_not_reported(world):
    for date in ("2026-11-21", *NEWER):
        spool_day(world, date, STUB_FILES)
    ledger_day(world, "2026-11-21", [f"{STUB}.flv"])
    world.clip("making", "2026-11-21", {"review": {"status": "DONE"}})      # a clip not done: the day stays
    directory = world.direct / "2026-11-21"
    directory.mkdir()
    for name, data in {**STUB_FILES, ".source": b"spool\n"}.items():
        (directory / name).write_bytes(data)
    age(*directory.iterdir(), directory)
    done = world.round()
    assert directory.exists() and entry(done, "KEPT_OLD_DAY") is None


def test_a_fed_directory_that_holds_a_video_is_reported_with_its_reason(world):
    spool_day(world, OLD, {f"{STEM}.flv": BIG})                              # the spool has not let go of it yet
    spool_day(world, NEWER[0], STUB_FILES)
    copy_script(world)
    (world.arch / OLD).mkdir()
    (world.arch / OLD / f"{STEM}.flv").write_bytes(BIG)
    ledger_day(world, OLD, [f"{STEM}.flv"])
    world.clip("pub1", OLD, PUBLISHED)
    done = world.round()
    kept = entry(done, "KEPT_OLD_DAY")
    assert (world.direct / OLD / f"{STEM}.flv").exists() and kept and kept["mib"] >= 1
    assert any("still copied into it" in why for why in kept["why"])


def test_the_script_and_the_sweep_name_the_same_number_of_fed_days():
    """`discover.spool_fed_days` is the sweep's definition; the script's `tail -n` is the copy's.  They must not drift apart."""
    shown = re.findall(r'find "\$SPOOL"[^\n]*\| tail -n (\d+)\)', SCRIPT.read_text())
    assert shown == [str(rules("discover")["spool_fed_days"])]
