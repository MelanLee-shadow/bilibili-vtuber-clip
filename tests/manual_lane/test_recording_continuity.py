"""A recording the recorder stitched from fragments is not a continuous recording (ops/recording/recording_continuity.py).

The three slow-stream files of are the witnesses: each file's FileClosed `Duration` is 11-18% of the wall-clock
between its opening and its closing, because the recorder repaired the timestamps and squeezed out what a slow stream
skipped.  "File name start + audio length" is then not when anything was said, so such a file proves no coverage, is no
source of candidates, and its span is a gap."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from ops.recording import recording_continuity as rc
from src.autoslice.manual_lane import discover as dv, discover_coverage as dc, discover_select as ds, song_day
from src.autoslice.manual_lane.adapters import RemoteResult
from test_discover import ARCHIVE, DATE, FULL, CoverageHost, run

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _no_core_draws(monkeypatch):
    monkeypatch.setattr(ds.core_draws, "load", lambda: None)


def _stem(clock: str) -> str:
    return f"22966160_20261109-{clock}"


def _time(clock: str) -> str:
    return f"{DATE}T{clock.replace('-', ':')}.1234567+08:00"       # the recorder's seven fractional digits


def closed_event(clock: str, duration: float, opened: str, closed: str, room: int = 22966160) -> str:
    """The journal line of a FileClosed event, in the shape the recorder writes it."""
    return json.dumps({"EventType": "FileClosed", "EventTimestamp": _time(closed), "EventId": f"id-{clock}", "EventData": {
        "RoomId": room, "SessionId": "s", "RelativePath": f"Videos/22966160/{DATE}/{_stem(clock)}.flv", "FileSize": 1,
        "Duration": duration, "FileOpenTime": _time(opened), "FileCloseTime": _time(closed)}})


class JournalHost(CoverageHost):
    """The coverage host whose recorder journal also holds the given FileClosed lines."""

    def __init__(self, recordings, closed=(), **kwargs):
        super().__init__(recordings, **kwargs)
        self.closed = list(closed)

    def __call__(self, name, body, remote):
        result = super().__call__(name, body, remote)
        if name == "disc-recorder-events" and result.rc == 0:
            return RemoteResult(0, "\n".join(line for line in (result.stdout, *self.closed) if line), "")
        return result


# The witnesses' shape at a smaller scale: A and B are ordinary half-hour-style files, F1 and F2 spent 1200 and 1110
# wall-clock seconds and kept 140 and 100 media seconds (0.117 and 0.090).
RECORDINGS = {"21-00-52": FULL, "21-05-52": (200_000_000, 40), "21-26-30": (150_000_000, 25), "21-46-00": FULL}
CLOSED = [closed_event("21-00-52", 300, "21-00-52", "21-05-52"), closed_event("21-05-52", 140, "21-05-52", "21-25-52"),
          closed_event("21-26-30", 100, "21-26-30", "21-45-00"), closed_event("21-46-00", 300, "21-46-00", "21-51-00")]
WRITTEN = {"21-05-52": 1200, "21-26-30": 1110}     # the recorder kept writing F1 and F2 for their whole wall-clock span


def fragmented_host(closed=CLOSED, recordings=RECORDINGS):
    host = JournalHost(dict(recordings), closed, windows=(("21-00-52", "21-51-00"),))
    host.write_offsets = dict(WRITTEN)
    return host


def day_of(tmp_path):
    return dv.load_ledger(tmp_path / "task")["days"][DATE]


# ----- the definition ---------------------------------------------------------------------------------------------

def test_the_three_witnesses_are_fragmented_and_every_other_closed_file_of_the_history_is_not():
    """Durations and open/close times as the recorder wrote them for 12-05; the controls are its neighbours of the same night."""
    witnesses = [("20-59-33", 406.314, "2026-12-05T20:59:33.3940000+08:00", "2026-12-05T21:37:24.8470000+08:00"),
                 ("21-38-05", 152.47, "2026-12-05T21:38:05.8440000+08:00", "2026-12-05T21:59:17.8940000+08:00"),
                 ("22-00-07", 54.971, "2026-12-05T22:00:07.4650000+08:00", "2026-12-05T22:08:22.7690000+08:00")]
    ratios = []
    for _, duration, opened, closed in witnesses:
        verdict = rc.classify(duration, opened, closed)
        assert verdict.fragmented and verdict.verdict == rc.FRAGMENTED
        ratios.append(round(verdict.ratio, 2))
    assert ratios == [0.18, 0.12, 0.11]
    for duration, opened, closed in [(1802.3, "2026-12-05T22:08:28.5580000+08:00", "2026-12-05T22:38:24.8750000+08:00"),
                                     (604.2, "2026-12-05T23:08:29.0000000+08:00", "2026-12-05T23:18:41.0000000+08:00"),
                                     (1620.8, "2026-08-22T21:30:30.0000000+08:00", "2026-08-22T21:58:21.8000000+08:00")]:
        assert rc.classify(duration, opened, closed).verdict == rc.CONTINUOUS      # the lowest ordinary ratio of the history is 0.970


def test_no_usable_close_evidence_is_unknown_never_fragmented():
    open_, close = "2026-12-05T21:00:00.0000000+08:00", "2026-12-05T21:30:00.0000000+08:00"
    for duration, opened, closed in [(None, open_, close), ("x", open_, close), (-5, open_, close),
                                     (100, None, close), (100, open_, "not a time"), (100, close, open_), (100, open_, open_)]:
        assert rc.classify(duration, opened, closed).verdict == rc.UNKNOWN
    stub = rc.classify(3.1, "2026-12-05T20:59:31.1140000+08:00", "2026-12-05T20:59:31.1220000+08:00")   # a connection stub
    assert not stub.fragmented                                   # more media than wall clock is never a squeezed file
    assert rc.from_state_row({"status": "OPEN", "duration": 5, "file_open_time": open_}).verdict == rc.UNKNOWN
    assert rc.from_state_row(None).verdict == rc.UNKNOWN


def test_a_file_that_lost_less_than_the_floor_is_not_fragmented_whatever_its_ratio():
    stub = rc.classify(0.02, "2026-08-20T21:00:26.0000000+08:00", "2026-08-20T21:00:26.5000000+08:00")     # ratio 0.04
    assert stub.ratio < rc.FRAGMENTED_MAX_RATIO and not stub.fragmented
    short = rc.classify(20, "2026-08-20T21:00:00+08:00", "2026-08-20T21:00:50+08:00")                      # 30 s lost of 50
    assert not short.fragmented
    assert rc.classify(20, "2026-08-20T21:00:00+08:00", "2026-08-20T21:01:20+08:00").fragmented            # 60 s lost of 80


def test_a_file_that_is_still_open_is_asked_the_same_definition_with_the_recorders_own_ratio():
    import datetime as dt
    opened = "2026-12-05T21:38:05.8440000+08:00"
    now = rc.parse_time("2026-12-05T21:58:05.8440000+08:00")                    # open for 1200 s
    assert rc.live(1.0, opened, now).verdict == rc.CONTINUOUS
    assert rc.live(0.97, opened, now).verdict == rc.CONTINUOUS
    slow = rc.live(0.12, opened, now)
    assert slow.fragmented and round(slow.duration_seconds) == 144 and slow.wall_seconds == 1200
    assert rc.live(0.0, opened, now).fragmented                                   # a stalled stream: nothing recorded for 20 minutes
    assert not rc.live(0.0, opened, rc.parse_time("2026-12-05T21:38:35.8440000+08:00")).fragmented   # 30 s: under the floor
    for bad in (None, "x", -1, float("nan")):
        assert rc.live(bad, opened, now).verdict == rc.UNKNOWN
    assert rc.live(0.1, "nope", now).verdict == rc.UNKNOWN and rc.live(0.1, None, now).verdict == rc.UNKNOWN
    assert isinstance(now, dt.datetime)


def test_the_threshold_is_the_one_named_constant():
    opened, closed = "2026-12-05T21:00:00+08:00", "2026-12-05T22:00:00+08:00"            # 3600 s of wall clock
    below, at = 3600 * rc.FRAGMENTED_MAX_RATIO - 1, 3600 * rc.FRAGMENTED_MAX_RATIO
    assert rc.classify(below, opened, closed).fragmented and not rc.classify(at, opened, closed).fragmented


def test_closed_files_reads_this_rooms_close_events_and_a_doubly_closed_file_with_other_evidence_is_unknown():
    lines = [CLOSED[0], CLOSED[1], closed_event("21-26-30", 100, "21-26-30", "21-45-00", room=1), "not json", "{}",
             json.dumps({"EventType": "StreamStarted", "EventData": {"RoomId": 22966160}})]
    found = rc.closed_files(lines, "22966160")
    assert {k[-8:]: v.verdict for k, v in found.items()} == {"21-00-52": rc.CONTINUOUS, "21-05-52": rc.FRAGMENTED}
    again = rc.closed_files([CLOSED[1], closed_event("21-05-52", 900, "21-05-52", "21-25-52")], "22966160")
    assert again[_stem("21-05-52")].verdict == rc.UNKNOWN


# ----- coverage: the span of a fragmented file is a gap -------------------------------------------------------------

def test_a_fragmented_files_span_is_one_gap_that_a_later_continuous_file_fills(tmp_path):
    host = fragmented_host()
    report = run(tmp_path, host, dates=[DATE])
    assert not report.failures
    day = day_of(tmp_path)
    gap, = day["recording_coverage"]["gaps"]
    assert (gap["start"], gap["end"], gap["seconds"], gap["status"]) == (
        f"{DATE}T21:05:52.000+08:00", f"{DATE}T21:46:00.000+08:00", 2408, "OPEN")
    assert [Path(f).stem[-8:] for f in gap["files"]] == ["21-00-52", "21-05-52", "21-26-30", "21-46-00"]
    assert [(f["name"][-8:], f["ratio"]) for f in day["recording_coverage"]["fragmented"]] == [("21-05-52", 0.117), ("21-26-30", 0.09)]
    assert any("录像缺口" in line and "21:05:52" in line for line in dv.ledger_lines(tmp_path / "task"))
    # two continuous files (replay copies, as the fill would add them) cover the whole span: the gap is filled
    host.recordings.update({"21-05-50": (700_000_000, 1500), "21-30-45": (700_000_000, 960)})
    assert not run(tmp_path, host, dates=[DATE]).failures
    day = day_of(tmp_path)
    assert [(g["start"], g["end"], g["status"]) for g in day["recording_coverage"]["gaps"]] == [
        (gap["start"], gap["end"], "FILLED")]


def test_without_a_filling_file_the_gap_stays_open_even_when_the_fragmented_files_audio_is_long():
    """The old definition took the audio length as coverage from the file name's start: F1's 40 s and F2's 25 s."""
    audio = dc.audio_evidence([_row("21-05-52", audio=40), _row("21-26-30", audio=25, closed="21-45-00")], {})
    assert all(e.fragmented and e.end == e.start for e in audio)             # only a reviewed continuous opening counts
    narrowed = dc.audio_evidence([_row("21-05-52", audio=40)], {}, {_stem("21-05-52"): 30.0})
    assert narrowed[0].end - narrowed[0].start == 30.0
    assert dc.audio_evidence([_row("21-05-52", audio=40)], {}, {_stem("21-05-52"): 5000.0})[0].end - narrowed[0].start == 140.0


def _row(clock, audio=None, closed="21-25-52"):
    """A ledger row of a recording judged FRAGMENTED: 140 media seconds in the wall clock from its start to `closed`."""
    row = {"name": _stem(clock), "path": f"{ARCHIVE}/{_stem(clock)}.flv", "mtime": "0", "stub": False,
           "continuity": rc.classify(140, _time(clock), _time(closed)).record()}
    if audio is not None:
        row["audio_duration_seconds"] = audio
    return row


def test_a_reviewed_continuous_opening_narrows_the_gap_and_a_bad_registration_is_said(tmp_path):
    host = fragmented_host()
    task = tmp_path / "task"
    run(tmp_path, host, dates=[DATE])
    registry = dv.root_of(task) / DATE / dc.CONTINUITY_FILE
    registry.write_text(json.dumps([{"name": _stem("21-05-52"), "continuous_seconds": 100, "reason": "aligned against the replay"}]))
    run(tmp_path, host, dates=[DATE])
    gaps = day_of(tmp_path)["recording_coverage"]["gaps"]
    assert (gaps[-1]["start"], gaps[-1]["end"]) == (f"{DATE}T21:07:32.000+08:00", f"{DATE}T21:46:00.000+08:00")
    registry.write_text(json.dumps([{"name": _stem("21-05-52"), "continuous_seconds": -1, "reason": "x"}]))
    run(tmp_path, host, dates=[DATE])
    assert any("RECORDING_CONTINUITY_INVALID" in note for note in day_of(tmp_path)["recording_coverage"]["notes"])
    registry.write_text(json.dumps([{"name": _stem("21-00-52"), "continuous_seconds": 10, "reason": "not a fragmented file"}]))
    run(tmp_path, host, dates=[DATE])
    assert any("不是片段化的录像" in note and _stem("21-00-52") in note for note in day_of(tmp_path)["recording_coverage"]["notes"])


def test_gaps_the_old_definition_drew_inside_a_fragmented_file_are_replaced_and_built_clips_are_listed_not_changed(tmp_path):
    """The ledger of an already processed day: its gaps were `name start + audio length` of the fragmented files,
    and clips were built from them.  The next pass replaces the gaps and lists the clips; nothing is rewritten."""
    task = tmp_path / "task"
    host = fragmented_host(closed=[])                                   # a journal that says nothing: the old behaviour
    assert not run(tmp_path, host, dates=[DATE]).failures
    before = day_of(tmp_path)
    assert len(before["recording_coverage"]["gaps"]) == 2 and "fragmented" not in before["recording_coverage"]
    assert any(b["segment"] == _stem("21-05-52") for b in before["built"])
    states = {p.name: p.read_bytes() for p in (task / "state").iterdir()}
    host.closed = list(CLOSED)                                          # the recorder's close events are read now
    run(tmp_path, host)                                                 # an unchanged day: coverage only
    day = day_of(tmp_path)
    gap, = day["recording_coverage"]["gaps"]
    assert (gap["start"], gap["end"]) == (f"{DATE}T21:05:52.000+08:00", f"{DATE}T21:46:00.000+08:00")
    listed = {f["name"][-8:]: f["clips"] for f in day["recording_coverage"]["fragmented"]}
    assert listed["21-05-52"] == sorted(b["cid"] for b in before["built"] if b["segment"] == _stem("21-05-52")) != []
    assert {p.name: p.read_bytes() for p in (task / "state").iterdir()} == states and day["built"] == before["built"]
    assert [s["status"] for s in day["segments"]] == ["SELECTED"] * 4        # the processed rows are annotated, not rewritten
    assert [dc.is_fragmented(s) for s in day["segments"]] == [False, True, True, False]
    lines = "\n".join(dv.ledger_lines(task))
    assert "录像片段化" in lines and "未改动" in lines and listed["21-05-52"][0] in lines


# ----- selection: a fragmented file is no source -------------------------------------------------------------------

def test_a_fragmented_recording_is_recorded_but_not_prepared_recalled_seated_or_built(tmp_path):
    host = fragmented_host()
    report = run(tmp_path, host, dates=[DATE])
    day = day_of(tmp_path)
    assert not report.failures and day["status"] == dv.COMPLETE
    assert sorted(s[-8:] for s in host.asr_calls) == ["21-00-52", "21-46-00"]          # no audio or subtitles were made for F1, F2
    assert {s["name"][-8:]: s["status"] for s in day["segments"]} == {
        "21-00-52": "SELECTED", "21-05-52": dc.FRAGMENTED_SKIPPED, "21-26-30": dc.FRAGMENTED_SKIPPED, "21-46-00": "SELECTED"}
    assert {b["segment"][-8:] for b in day["built"]} == {"21-00-52", "21-46-00"}
    assert {e["source"]["name"][-8:] for e in day["selection"]["rejected"]} <= {"21-00-52", "21-46-00"}
    assert not (dv.root_of(tmp_path / "task") / DATE / _stem("21-05-52") / "recall.json").exists()


def test_a_day_with_only_fragmented_recordings_makes_nothing(tmp_path):
    only = {k: v for k, v in RECORDINGS.items() if k in ("21-05-52", "21-26-30")}
    host = fragmented_host(recordings=only)
    report = run(tmp_path, host, dates=[DATE])
    assert not report.failures and not host.asr_calls
    day = day_of(tmp_path)
    assert day["status"] == dv.NO_CONTENT and day["built"] == []


# ----- controls: nothing else changes -------------------------------------------------------------------------------

SCENARIOS = [
    {"21-00-52": FULL, "21-05-52": (377632, 2), "21-10-52": FULL},
    {"21-00-52": FULL, "21-10-52": FULL},
    {"21-00-52": FULL, "21-05-52": FULL, "21-10-52": (20_000_000, 100)},
    {"21-00-52": FULL, "21-05-52": (700_000_000, 40), "21-10-52": FULL},
    {"21-00-52": FULL, "21-05-52": (110_000, None), "21-10-52": FULL},
]


@pytest.mark.parametrize("recordings", SCENARIOS, ids=["short-file", "missing-file", "truncated-tail", "short-audio", "interior-stub"])
def test_continuous_and_unjudged_recordings_are_covered_and_selected_exactly_as_before(tmp_path, recordings):
    """A file with ratio about 1 and a file with no close event at all (UNKNOWN: a replay copy, an old file) give the same
    ledger, gaps and candidates as a journal that never heard of continuity."""
    ledgers = []
    for name, closed in (("none", []), ("continuous", [closed_event(c, a or 1, c, _end(c, a)) for c, (_, a) in recordings.items()
                                                       if a])):
        base = tmp_path / name
        base.mkdir()
        host = JournalHost(dict(recordings), closed, windows=(("21-00-52", "21-15-52"),))
        run(base, host, dates=[DATE])
        day = dv.load_ledger(base / "task")["days"][DATE]
        day.pop("updated_at")
        ledgers.append(json.loads(json.dumps(day).replace(str(base), "<tmp>")))
    assert ledgers[0] == ledgers[1]
    assert all("continuity" not in s and s["status"] != "FRAGMENTED_SKIPPED" for s in ledgers[0]["segments"])
    assert "fragmented" not in ledgers[0]["recording_coverage"]


def _end(clock, seconds):
    total = int(clock[:2]) * 3600 + int(clock[3:5]) * 60 + int(clock[6:]) + int(seconds)
    return f"{total // 3600:02d}-{total % 3600 // 60:02d}-{total % 60:02d}"


def test_waived_and_filled_gaps_keep_their_state_when_the_day_has_a_fragmented_file(tmp_path):
    host = fragmented_host()
    task = tmp_path / "task"
    run(tmp_path, host, dates=[DATE])
    gap, = day_of(tmp_path)["recording_coverage"]["gaps"]
    (dv.root_of(task) / DATE / "recording-gap-waivers.json").write_text(
        json.dumps([{"start": gap["start"], "end": gap["end"], "reason": "checked: nothing was said"}]))
    run(tmp_path, host, dates=[DATE])
    waived, = day_of(tmp_path)["recording_coverage"]["gaps"]
    assert waived["status"] == "WAIVED" and waived["waived_reason"] == "checked: nothing was said"
    assert "录像缺口" not in "\n".join(dv.ledger_lines(task))


def test_an_unreadable_journal_is_said_and_every_recording_is_treated_as_before(tmp_path):
    host = fragmented_host()
    host.event_rc = 1
    report = run(tmp_path, host, dates=[DATE])
    day = day_of(tmp_path)
    assert not report.failures and dc.CONTINUITY_UNCHECKED in day["recording_coverage"]["notes"]
    assert sorted(s[-8:] for s in host.asr_calls) == ["21-00-52", "21-05-52", "21-26-30", "21-46-00"]


# ----- the other readers of the ledger and of the directories ------------------------------------------------------

def test_song_windows_of_a_fragmented_recording_are_not_candidates(tmp_path):
    for stem in ("seg_a", "seg_b"):
        folder = tmp_path / "discover" / DATE / stem
        folder.mkdir(parents=True)
        (folder / "recall.json").write_text(json.dumps({"input_pool": [
            {"kind": "song", "cid": f"{stem}_song", "start_ms": 5, "end_ms": 9, "hook": "《歌》"}]}))
    rows = [{"name": "seg_a", "continuity": {"verdict": rc.FRAGMENTED}}, {"name": "seg_b"}]
    assert [c["segment"] for c in song_day.candidates(tmp_path, DATE)] == ["seg_a", "seg_b"]
    assert [c["segment"] for c in song_day.candidates(tmp_path, DATE, rows)] == ["seg_b"]


def test_a_lead_in_is_never_read_from_the_left_over_directory_of_a_recording_that_is_no_source(tmp_path):
    from src.autoslice.manual_lane import discover_lead_in as dl
    day = tmp_path / DATE
    for name in ("22966160_20261109-21-00-52", "22966160_20261109-21-05-52"):
        folder = day / name
        folder.mkdir(parents=True)
        (folder / "bcut.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n句\n\n")
        (folder / "recall.json").write_text(json.dumps({"source": {"name": name}}))
    asked = []
    pool = [{"cid": "x", "kind": "talk", "source": {"name": "22966160_20261109-21-00-52"}, "start_ms": 0, "end_ms": 1000,
             "core_draws": {"understood": False, "missing": "?"}, "cue_ids": ["1"]}]
    dl.assign(pool, day, asked.append, ds._cues, {"22966160_20261109-21-00-52"})
    assert not asked                                                         # nothing before it: the fragmented neighbour is not read
    sources = [p.name for p in day.iterdir()]
    assert len(sources) == 2


# ----- every consumer asks the one definition -----------------------------------------------------------------------

def test_every_consumer_of_the_continuity_verdict_goes_through_the_one_definition(monkeypatch):
    from ops.recording import record_health_audit as audit

    asked = []
    real = rc.classify
    monkeypatch.setattr(rc, "classify", lambda *a: asked.append(a) or real(*a))
    # the ledger and selection reader, and the live audit: each one is the same function behind a different door
    assert dc.file_continuity([CLOSED[1]])[_stem("21-05-52")].fragmented
    state = {"webhook_files": {"2026-11-09/22966160_20261109-21-05-52.flv": {
        "status": "CLOSED", "duration": 140, "file_open_time": _time("21-05-52"), "file_close_time": _time("21-25-52")}}}
    found = audit._fragmented(state, now_epoch=_epoch(), lookback_hours=96)
    assert [f["relative_path"][-8:-4] for f in found] == ["5-52"] and len(asked) == 2
    assert dc.continuity is rc and audit.recording_continuity is rc


def _epoch():
    import datetime as dt
    return dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc).timestamp()


def test_the_threshold_and_the_ratio_are_written_nowhere_else():
    """No second definition: the constant is read in the definition's own module only; the other code asks `classify`."""
    owners = []
    for base in ("src", "ops", "scripts"):
        for path in (ROOT / base).rglob("*.py"):
            if "FRAGMENTED_MAX_RATIO" in path.read_text(encoding="utf-8", errors="replace"):
                owners.append(str(path.relative_to(ROOT)))
    assert owners == ["ops/recording/recording_continuity.py"]


def test_the_installer_ships_the_definition_beside_the_audit_that_imports_it():
    installer = (ROOT / "scripts/install_oci3_recording_health.sh").read_text()
    assert "ops/recording/recording_continuity.py" in installer and "opt/bilive/ops/recording_continuity.py" in installer
    result = subprocess.run(["bash", "-n", str(ROOT / "scripts/install_oci3_recording_health.sh")], capture_output=True)
    assert result.returncode == 0
    arrays = {name: re.search(rf"^{name}=\((.*?)^\)", installer, re.M | re.S) for name in ("SOURCE_RELS", "TARGET_RELS")}
    modes = re.search(r"^MODES=\((.*?)\)", installer, re.M).group(1).split()
    assert len(arrays["SOURCE_RELS"].group(1).split()) + 1 == len(arrays["TARGET_RELS"].group(1).split()) == len(modes)
