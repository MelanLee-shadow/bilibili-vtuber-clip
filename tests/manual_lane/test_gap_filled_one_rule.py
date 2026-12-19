"""A recording gap is filled exactly when the rescue would find nothing left to rescue: no uncovered stretch of it reaches the minimum that
makes something a gap in the first place (`replay_job.open_stretches`, asked by the ledger's `assess` and by the rescue's `remaining`).

12-09: the rescued recording started 8 s after the gap did.  The rescue answered "nothing open"; the ledger kept the gap OPEN and every
round launched another rescue.  These tests enter where the ordinary path does: `assess` with a previous ledger gap, `discover` with a late
recording, `advance` reading the ledger.
"""

import dataclasses
import itertools
from pathlib import Path

import pytest
import replay_world as w
from test_discover import DATE, CoverageHost, _no_core_draws, run  # noqa: F401  (the autouse fixture of the discover tests)

from src.autoslice.manual_lane import discover as dv
from src.autoslice.manual_lane import discover_coverage as dc
from src.autoslice.manual_lane import replay_rescue_merge as rm
from src.autoslice.manual_lane import replay_rescue_state as rs
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.discover_media import started_at
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.replay_rescue_config import HostConfig, Series

MINIMUM = float(rules("discover")["recording_gap_min_seconds"])
T0 = started_at("22966160_20261209-21-00-00")


def previous_gap(start: float, end: float, files: tuple[str, ...] = ()) -> dc.Gap:
    return {"start": dc._beijing(start), "end": dc._beijing(end), "seconds": round(end - start, 3), "files": list(files), "status": "OPEN",
            "waived_reason": None}


def audio(name: str, start: float, end: float | None) -> dc.AudioEvidence:
    return dc.AudioEvidence(name, f"/archive/{name}.flv", start, end, end if end is not None else start)


def status_of(tmp_path: Path, evidence: list[dc.AudioEvidence], gap: dc.Gap) -> dc.Gap:
    """The one ledger row of the previous gap after a round that saw `evidence` (no other gap may appear beside it)."""
    row, = dc.assess(tmp_path, evidence, [], [gap], [])["gaps"]
    return row


# ===== 12-09, as the ledger and the rescue saw it ==========================================================================

RESCUED = "22966160_20261209-21-00-44"


def day_of_12_09():
    rows = [{"name": name, "path": f"/archive/{name}.flv", "mtime": "0", "stub": False, "audio_duration_seconds": seconds, **extra}
            for name, seconds, extra in (("22966160_20261209-20-30-36", 1800.093, {}), (RESCUED, 1804.284, {"rescued": "replay"}),
                                         ("22966160_20261209-21-30-44", 600.0, {}))]
    gap = {"start": "2026-12-09T21:00:36.093+08:00", "end": "2026-12-09T21:30:44.000+08:00", "seconds": 1807.907, "status": "OPEN",
           "waived_reason": None, "files": [rows[0]["path"], rows[2]["path"]]}
    return rows, gap


class RefusingHost:
    def __init__(self):
        self.calls = []

    def put(self, local, remote_path):
        self.calls.append(("put", remote_path))

    def run_script(self, *, name, body, timeout):
        self.calls.append(name)
        return RemoteResult(0, "", "")


def advance(tmp_path, day, host, on_launch=None):
    config = HostConfig(**{"enabled": True, "copies": (), "downloader_argv": ("fake",), "cookie_file": "", "series": Series(1, "season", 2)})
    return rs.advance(day_dir=tmp_path / "day", date="2026-12-09", day=day, windows=[dc.StreamWindow(T0 - 3600, T0 + 7200)], remote=host,
                      config=config, rules=w.rules_for_test(), room=w.ROOM, landing_dir=str(tmp_path / "landing"),
                      work_dir=str(tmp_path / "work"), now=T0 + 7200 + 3600, on_launch=on_launch)


def test_a_rescued_recording_that_starts_eight_seconds_into_the_gap_fills_it_and_no_new_rescue_is_launched(tmp_path):
    rows, gap = day_of_12_09()
    coverage = dc.assess(tmp_path, dc.audio_evidence(rows, {}), [], [gap], [])
    row, = coverage["gaps"]
    assert (row["start"], row["end"], row["status"], row["filled_by"]) == (gap["start"], gap["end"], "FILLED", [RESCUED])
    host, day = RefusingHost(), {"date": "2026-12-09", "segments": rows, "recording_coverage": coverage}
    assert advance(tmp_path, day, host) is False
    assert host.calls == []


@pytest.mark.parametrize("head", [MINIMUM - 0.001, MINIMUM], ids=["just-under-the-minimum", "exactly-the-minimum"])
def test_a_leftover_that_reaches_the_minimum_keeps_the_gap_open_with_its_bounds_and_the_rescue_gets_it(tmp_path, head):
    rows, gap = day_of_12_09()
    start = dc._timestamp(gap["start"])
    evidence = [audio("before", start - 1800, start), audio("rescued", start + head, start + 1800), audio("after", start + 1800, start + 2400)]
    coverage = dc.assess(tmp_path, evidence, [], [gap], [])
    row, = coverage["gaps"]
    assert (row["start"], row["end"], row["seconds"], row["status"]) == (gap["start"], gap["end"], gap["seconds"], "OPEN" if head >= MINIMUM else "FILLED")
    day, launched, host = {"date": "2026-12-09", "segments": rows, "recording_coverage": coverage}, [], RefusingHost()
    assert advance(tmp_path, day, host, on_launch=launched.append) is (head >= MINIMUM)
    if head >= MINIMUM:
        assert [job.targets for job in launched] == [((dc._timestamp(gap["start"]), dc._timestamp(gap["end"])),)]
    else:
        assert host.calls == [] and launched == []


# ===== the ledger on its own: where the leftover lies and how long it is =====================================================

GAP_START, GAP_END = T0, T0 + 600


def covering(place: str, left: float) -> list[dc.AudioEvidence]:
    """Recordings that leave exactly `left` seconds of the gap [T0, T0 + 600] uncovered, at its head, in its middle or at its tail."""
    if place == "head":
        return [audio("a", GAP_START + left, GAP_END + 50)]
    if place == "tail":
        return [audio("a", GAP_START - 50, GAP_END - left)]
    return [audio("a", GAP_START - 50, GAP_START + 300), audio("b", GAP_START + 300 + left, GAP_END + 50)]


@pytest.mark.parametrize("place", ["head", "middle", "tail"])
@pytest.mark.parametrize("left", [8.0, MINIMUM - 0.001, MINIMUM, MINIMUM + 0.001, 300.0])
def test_the_ledger_marks_a_gap_filled_when_every_uncovered_stretch_is_shorter_than_the_minimum(tmp_path, place, left):
    gap = previous_gap(GAP_START, GAP_END)
    row = status_of(tmp_path, covering(place, left), gap)
    assert row["status"] == ("FILLED" if left < MINIMUM else "OPEN")
    assert (row["start"], row["end"], row["seconds"]) == (gap["start"], gap["end"], gap["seconds"])


def test_a_gap_nobody_recorded_is_not_made_by_a_recording_that_leaves_less_than_the_minimum(tmp_path):
    """The first sighting of a gap asks the same question: the files on both sides are 600 s apart, a long one runs across and ends 8 s short."""
    evidence = [audio("long", GAP_START - 1000, GAP_END - 8), audio("a", GAP_START - 100, GAP_START), audio("b", GAP_END, GAP_END + 60)]
    assert dc.assess(tmp_path, evidence, [], [], [])["gaps"] == []
    short = [audio("long", GAP_START - 1000, GAP_END - MINIMUM), *evidence[1:]]
    row, = dc.assess(tmp_path, short, [], [], [])["gaps"]
    assert (row["start"], row["end"], row["status"]) == (dc._beijing(GAP_START), dc._beijing(GAP_END), "OPEN")


def test_stretches_that_cannot_cover_do_not_split_one_open_stretch_into_short_ones(tmp_path):
    """An empty recording (a stub) and one whose audio length is unknown cover nothing: 200 s with one inside are still 200 s."""
    gap = previous_gap(GAP_START, GAP_END)
    stub, unknown = audio("stub", GAP_START + 300, GAP_START + 300), audio("unknown", GAP_START + 300, None)
    for middle in (stub, unknown):
        evidence = [audio("a", GAP_START - 50, GAP_START + 200), middle, audio("b", GAP_START + 400, GAP_END + 50)]
        assert status_of(tmp_path, evidence, gap)["status"] == "OPEN"


def test_a_fragmented_recording_covers_only_its_reviewed_opening(tmp_path):
    """The gap beside a FRAGMENTED recording is worked out again: with nothing reviewed it stays the whole stretch, whatever the length."""
    torn = dc.AudioEvidence("torn", "/archive/torn.flv", GAP_START, GAP_START, GAP_START, 0.2)
    evidence = [audio("a", GAP_START - 600, GAP_START), torn, audio("b", GAP_END, GAP_END + 60)]
    row, = dc.assess(tmp_path, evidence, [], [], [])["gaps"]
    assert (row["start"], row["end"], row["status"]) == (dc._beijing(GAP_START), dc._beijing(GAP_END), "OPEN")
    assert "/archive/torn.flv" in row["files"]


# ===== discover: a late recording arrives for a day whose gap the ledger holds =============================================

LATE = {
    "head-under": ({"21-05-59": (700_000_000, 293)}, "FILLED"),        # starts 7 s into the gap 21:05:52 - 21:10:52
    "head-over": ({"21-08-02": (700_000_000, 170)}, "OPEN"),           # 130 s uncovered at its head
    "tail-under": ({"21-05-52": (700_000_000, 292)}, "FILLED"),        # ends 8 s short
    "tail-over": ({"21-05-52": (700_000_000, 170)}, "OPEN"),
    "middle-under": ({"21-05-52": (700_000_000, 100), "21-09-02": (700_000_000, 110)}, "FILLED"),     # 90 s between the two
    "middle-over": ({"21-05-52": (700_000_000, 100), "21-09-52": (700_000_000, 60)}, "OPEN"),         # 140 s between the two
}


@pytest.mark.parametrize("case", LATE)
def test_discover_fills_a_held_gap_by_the_minimum_and_not_by_the_last_second(tmp_path, case):
    late, expected = LATE[case]
    task = tmp_path / "task"
    host = CoverageHost({"21-00-52": (700_000_000, 300), "21-10-52": (700_000_000, 300)})
    assert run(tmp_path, host).days[0]["status"] == dv.COMPLETE
    dv.mark_recordings_reclaimed(task, DATE)
    host.recordings = late                                            # only the late files are visible now
    host.listing = "D\t2026-11-10\nD\t2026-11-11\nD\t2026-11-12"      # beyond the usual automatic window
    assert run(tmp_path, host).days[0]["status"] == dv.COMPLETE
    row, = dv.load_ledger(task)["days"][DATE]["recording_coverage"]["gaps"]
    assert (row["start"], row["end"], row["seconds"], row["status"]) == (f"{DATE}T21:05:52.000+08:00", f"{DATE}T21:10:52.000+08:00", 300, expected)
    assert ("录像缺口" in "\n".join(dv.ledger_lines(task))) is (expected == "OPEN")


# ===== one definition: the ledger and the rescue agree over a grid of coverings =============================================

def test_the_ledger_and_the_rescue_agree_on_whether_anything_is_left_open(tmp_path):
    job = dataclasses.replace(w.job_for(tmp_path, (), ((0, 600),), config=HostConfig(False, (), (), "", None)), min_gap_seconds=MINIMUM)
    offsets = (0.0, 8.0, MINIMUM - 0.001, MINIMUM)
    seen = set()
    for head, hole, tail in itertools.product((*offsets, 200.0), offsets, (*offsets, 150.0)):
        evidence = [audio("a", GAP_START + head, GAP_START + 300), audio("b", GAP_START + 300 + hole, GAP_END - tail)]
        gap = previous_gap(GAP_START, GAP_END)
        merged = rm.MergeResult(covered=[(r.start, r.end) for r in evidence])
        left = rm.remaining(dataclasses.replace(job, targets=((GAP_START, GAP_END),)), merged)
        row = status_of(tmp_path, evidence, gap)
        assert (row["status"] == "FILLED") is (left == []), (head, hole, tail)
        fresh = dc.assess(tmp_path, evidence, [dc.StreamWindow(GAP_START, GAP_END)], [], [])["gaps"]
        assert bool(fresh) is bool(left), (head, hole, tail)            # the first sighting of the gap asks the same question
        seen.add(row["status"])
    assert seen == {"FILLED", "OPEN"}
