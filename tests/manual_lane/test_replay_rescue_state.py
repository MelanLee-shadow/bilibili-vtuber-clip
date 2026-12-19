"""The controller side of the recording-gap rescue: which OPEN gaps are handed over, one persisted attempt state per gap, what the ledger
and the gap event say, and the whole loop - a landed rescue fills the gap by discover's own rule and the clip that waited for it runs.

Each guard fails on the base commit 761ab6e22 (nothing there hands a gap to anything).  The host tool runs in-process on synthetic media
(replay_world.py); no network and no real recording.
"""

import contextlib
import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import replay_world as w
from test_auto_round import clip, round_
from test_discover import DATE, CoverageHost, run

from src.autoslice.manual_lane import discover as dv
from src.autoslice.manual_lane import discover_coverage as dc
from src.autoslice.manual_lane import gap_alert as ga
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_state as rs
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.replay_job import FAILED, LANDED, NOT_PUBLISHED, iso
from src.autoslice.manual_lane.replay_rescue_config import HostConfig, Series

S = w.STREAM_START
NOW = S + 700 + 3600
SERIES = Series(1, "season", 2)
GAP = {"start": iso(S), "end": iso(S + 300), "seconds": 300.0, "status": "OPEN", "waived_reason": None}


def enabled(**kwargs):
    return HostConfig(**{"enabled": True, "copies": (), "downloader_argv": ("fake",), "cookie_file": "", "series": SERIES, **kwargs})


class InProcessHost:
    """The media host as the controller sees it, running the host tool in this process: `launch` runs the whole attempt at once."""

    def __init__(self):
        self.calls: list[str] = []

    def put(self, local, remote_path):
        Path(remote_path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(local, remote_path)

    def run_script(self, *, name, body, timeout):
        self.calls.append(name)
        verb, path, job_id = re.search(r"replay_rescue (launch|status|clean) '?([^'\s]+)'?(?: '?([^'\s]+)'?)?", body).groups()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            if verb == "launch":
                rr.run(Path(path))
                print(json.dumps({"launched": 1}))
            elif verb == "clean":
                rr.clean(Path(path))
            else:
                rr.status(Path(path).parent if path.endswith(".json") else Path(path), job_id)
        return RemoteResult(0, out.getvalue(), "")


@pytest.fixture(scope="module")
def world(tmp_path_factory, request):
    root = tmp_path_factory.mktemp("state-world")
    write = w.world_writer(request, tmp_path_factory)
    sig = w.live(700)
    cut = lambda a, b: sig[int(a * w.SR): int(b * w.SR)]
    files = {"torn": write(root / f"{w.stem_for(0)}.flv", np.concatenate([cut(0, 40), cut(250, 262)])),
             "after": write(root / f"{w.stem_for(300)}.flv", cut(300, 600))}
    w.write_xml(files["torn"].with_suffix(".xml"), S, [(5.0, "a"), (100.5, "b")])
    files["replay"] = write(root / "replay.mp4", w.replay_of(sig, 2.0, ((150, 0.2),)), fmt="mp4")
    return {"sig": sig, **files}


@pytest.fixture
def stub_host_tool(monkeypatch, world):
    """What the host tool would read and fetch: the series listing, and the downloader that 'downloads' the prepared replay."""
    monkeypatch.setattr(rr, "list_series", w.lister(w.listing(702.2)))

    def download(job, replay, out):
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(world["replay"], out / "replay.mp4")
        return out / "replay.mp4"
    monkeypatch.setattr(rr, "download", download)


def ledger_day(world, tmp_path, *, gaps=(GAP,)):
    torn = {"name": w.stem_for(0), "path": str(world["torn"]), "mtime": "1", "stub": False, "status": dc.FRAGMENTED_SKIPPED,
            "continuity": {"verdict": "FRAGMENTED", "ratio": 0.173, "duration_seconds": 52.0, "wall_seconds": 300.0,
                           "opened": iso(S), "closed": iso(S + 300)}}
    after = {"name": w.stem_for(300), "path": str(world["after"]), "mtime": "1", "stub": False, "audio_duration_seconds": 300.0}
    return {"date": w.DATE, "segments": [torn, after],
            "recording_coverage": {"min_gap_seconds": 30.0, "gaps": [dict(g, files=[torn["path"], after["path"]]) for g in gaps], "notes": []}}


def advance(tmp_path, day, host, *, windows=((S, S + 700),), config=None, now=NOW, rules=None):
    return rs.advance(day_dir=tmp_path / "day", date=w.DATE, day=day, windows=[dc.StreamWindow(a, b) for a, b in windows], remote=host,
                      config=config or enabled(), rules=rules or w.rules_for_test(), room=w.ROOM, landing_dir=str(tmp_path / "landing"),
                      work_dir=str(tmp_path / "work"), now=now)


_LAUNCHED_DAY = pytest.StashKey[tuple[Path, Path, str, tuple[str, ...]]]()


@pytest.fixture
def launched_day(tmp_path, tmp_path_factory, request, world, stub_host_tool):
    """Clone one real initial launch of `ledger_day(world, ...)` into `tmp_path` so controller follow-up tests keep
    isolated files and paths without re-decoding and re-cutting the same 702 s replay."""
    cached = request.session.stash.get(_LAUNCHED_DAY, None)
    if cached is None:
        base = tmp_path_factory.mktemp("launched-day")
        template_host, template_day = InProcessHost(), ledger_day(world, base)
        assert advance(base, template_day, template_host) is True
        cached = (base, world["torn"].parent, json.dumps(template_day, ensure_ascii=False), tuple(template_host.calls))
        request.session.stash[_LAUNCHED_DAY] = cached
    base, base_world, raw_day, calls = cached
    world_root = world["torn"].parent

    def relocate(text: str) -> str:
        for old, new in ((base, tmp_path), (base_world, world_root)):
            if old != new:
                esc_old, esc_new = json.dumps(str(old))[1:-1], json.dumps(str(new))[1:-1]
                text = text.replace(esc_old, esc_new)
                if esc_old != str(old):
                    text = text.replace(str(old), str(new))
        return text

    for folder in ("day", "work", "landing"):
        src_dir = base / folder
        if not src_dir.is_dir():
            continue
        dst_dir = tmp_path / folder
        dst_dir.mkdir(parents=True, exist_ok=True)
        for src in sorted(src_dir.rglob("*")):
            dst = dst_dir / src.relative_to(src_dir)
            if src.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
            elif src.suffix == ".json":
                dst.write_text(relocate(src.read_text(encoding="utf-8")), encoding="utf-8")
                dst.chmod(src.stat().st_mode & 0o777)
            else:
                shutil.copy2(src, dst)
    host = InProcessHost()
    host.calls = list(calls)
    return host, json.loads(relocate(raw_day))


# ===== controls: nothing is done when nothing should be =======================================================================

@pytest.mark.parametrize("case", ["no open gap", "waived gap", "room live", "rescue not enabled", "stream ended a moment ago"])
def test_nothing_is_handed_over_when_no_gap_is_due(tmp_path, world, case):
    host = InProcessHost()
    gap = dict(GAP, status="FILLED" if case == "no open gap" else "OPEN", waived_reason="维护者: not wanted" if case == "waived gap" else None)
    windows, now, config = ((S, S + 700),), NOW, enabled()
    if case == "room live":
        windows = ((S, None),)
    if case == "rescue not enabled":
        config = HostConfig(False, (), (), "", None)
    if case == "stream ended a moment ago":
        now = S + 700 + 60
    day = ledger_day(world, tmp_path, gaps=(gap,))
    assert advance(tmp_path, day, host, windows=windows, config=config, now=now) is False
    assert host.calls == [] and "replay_rescue" not in day and not (tmp_path / "day" / rs.STATE_FILE).exists()


def test_without_stream_events_nothing_is_attempted_because_the_stream_may_still_be_recording(tmp_path, world):
    host = InProcessHost()
    day = ledger_day(world, tmp_path)
    advance(tmp_path, day, host, windows=())
    assert host.calls == []


# ===== guards: one attempt state per gap, a schedule, the whole loop ============================================================

def test_a_due_gap_is_handed_over_once_its_result_is_taken_in_and_a_failure_is_retried_on_the_schedule_not_every_round(tmp_path, world, monkeypatch):
    monkeypatch.setattr(rr, "list_series", w.lister([]))                       # the replay is not published yet
    host, day, rules = InProcessHost(), ledger_day(world, tmp_path), w.rules_for_test()
    assert advance(tmp_path, day, host, rules=rules) is True
    assert host.calls == [f"rescue-launch-{w.DATE}-{int(NOW)}"] and day["replay_rescue"]["gaps"][rs.key_of(GAP)]["state"] == rs.RUNNING
    assert advance(tmp_path, day, host, now=NOW + 30, rules=rules)                  # the next round reads the result
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == NOT_PUBLISHED and entry["attempts"] == 1 and "looked_at" in entry
    assert entry["next_attempt_at"] == NOW + 30 + 60 * rules.retry_minutes[0]
    count = len(host.calls)
    advance(tmp_path, day, host, now=NOW + 600, rules=rules)                        # ten minutes on: not due, nothing happens
    assert len(host.calls) == count
    advance(tmp_path, day, host, now=NOW + 30 + 60 * rules.retry_minutes[0] + 1, rules=rules)   # due: the second attempt
    assert host.calls[-1].startswith("rescue-launch-") and json.loads((tmp_path / "day" / rs.STATE_FILE).read_text())["gaps"][rs.key_of(GAP)]["attempts"] == 2
    assert "尚未发布" in rs.describe(entry) or "还没发布" in rs.describe(entry)


def test_a_running_job_is_not_started_again_and_one_that_vanished_is_retried(tmp_path, world, monkeypatch):
    host, day, rules = InProcessHost(), ledger_day(world, tmp_path), w.rules_for_test()

    class Slow(InProcessHost):
        def run_script(self, *, name, body, timeout):
            self.calls.append(name)
            if "launch" in name:
                return RemoteResult(0, json.dumps({"launched": 1}), "")                  # started, nothing ran
            return RemoteResult(0, json.dumps({"running": True, "result": None}), "")
    slow = Slow()
    advance(tmp_path, day, slow, rules=rules)
    advance(tmp_path, day, slow, now=NOW + 60, rules=rules)
    assert [c.split("-")[1] for c in slow.calls] == ["launch", "status"]            # a running job: asked after, not launched again

    class Gone(Slow):
        def run_script(self, *, name, body, timeout):
            self.calls.append(name)
            return RemoteResult(0, json.dumps({"running": False, "result": None}), "")
    gone = Gone()
    advance(tmp_path, day, gone, now=NOW + rs.LAUNCH_GRACE_S + 100, rules=rules)
    assert day["replay_rescue"]["gaps"][rs.key_of(GAP)]["state"] == FAILED and host.calls == []


def test_a_landed_rescue_fills_the_gap_by_discovers_own_rule_and_the_clip_that_waited_for_it_is_run(tmp_path, world, launched_day):
    host, day = launched_day
    advance(tmp_path, day, host, now=NOW + 30)
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == LANDED and len(entry["landed"]) == 2 and "已落地" in rs.describe(entry)
    day_dir, landing = tmp_path / "day", tmp_path / "landing"
    # the old fragment's gap shrinks through the one file discover reads: recording-continuity.json
    prefixes = dc.reviewed_prefixes(day_dir)
    assert list(prefixes) == [w.stem_for(0)] and 30 <= prefixes[w.stem_for(0)] <= 40
    # discover's next look: the landed pieces are recordings of the day, the gap is FILLED by the existing rule
    rows = day["segments"] + [{"name": stem, "path": str(landing / f"{stem}.flv"), "mtime": "9", "stub": False,
                               "audio_duration_seconds": rr.duration(landing / f"{stem}.flv")} for stem in entry["landed"]]
    evidence = dc.audio_evidence(rows, {}, prefixes)
    coverage = dc.assess(day_dir, evidence, [dc.StreamWindow(S, S + 700)], day["recording_coverage"]["gaps"], [])
    assert [g["status"] for g in coverage["gaps"]] == ["FILLED"]
    # ... and the clip beside it, which waited while it was OPEN, is picked by the existing round code
    task = tmp_path / "task"
    (task / "discover").mkdir(parents=True)
    state = clip(task, "beside")
    state.data["clip"].update(recording_date=w.DATE, source_name=f"{w.stem_for(0)}.flv", start_ms=1540, end_ms=30_000)
    state.save()

    def write_ledger(gaps):
        (task / "discover" / "ledger.json").write_text(json.dumps({"schema": dv.LEDGER_SCHEMA, "days": {
            w.DATE: {"status": dv.COMPLETE, "recording_coverage": {"gaps": gaps}}}}))
    write_ledger(day["recording_coverage"]["gaps"])
    result, calls = round_(task, lambda cid: None)
    assert calls == [] and list(result["waiting_gap"]) == ["beside"]
    write_ledger(coverage["gaps"])
    result, calls = round_(task, lambda cid: None)
    assert calls == [["beside"]] and result["waiting_gap"] == {}


def test_a_gap_whose_replay_is_refused_keeps_the_reason_in_the_event_and_is_retried(tmp_path, world, monkeypatch):
    monkeypatch.setattr(rr, "list_series", w.lister(w.listing(702.2)))
    monkeypatch.setattr(rr, "download", lambda job, replay, out: (_ for _ in ()).throw(OSError("connection reset")))
    host, day = InProcessHost(), ledger_day(world, tmp_path)
    advance(tmp_path, day, host)
    advance(tmp_path, day, host, now=NOW + 30)
    entry = day["replay_rescue"]["gaps"][rs.key_of(GAP)]
    assert entry["state"] == "FOUND" and entry["bvid"] == "BV1testrepl1" and "connection reset" in entry["detail"]
    event, = ga.open_gaps({w.DATE: day})
    assert "BV1testrepl1" in event.replay and "connection reset" in event.replay and entry["next_attempt_at"] > NOW


# ===== the gap event ==============================================================================================================

def test_the_gap_event_is_posted_again_when_the_rescue_state_changes_and_not_for_a_retrys_clock_times(tmp_path, world):
    posted = []

    def inbox(argv):
        posted.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    def day_with(state, **extra):
        day = ledger_day(world, tmp_path)
        day["replay_rescue"] = {"gaps": {rs.key_of(GAP): {"state": state, "attempts": 1, **extra}}}
        return {w.DATE: day}

    state = tmp_path / "alerts.json"
    ga.post_due(day_with("NOT_PUBLISHED", looked_at="t1", next_attempt_at=100.0), state, project="p", now=1000.0, run=inbox)
    ga.post_due(day_with("NOT_PUBLISHED", looked_at="t2", next_attempt_at=900.0), state, project="p", now=1100.0, run=inbox)       # only clocks differ
    assert len(posted) == 1
    ga.post_due(day_with("DOWNLOADER_MISSING", bvid="BV1x", detail="the downloader bbdown is not installed on this host"),
                state, project="p", now=1200.0, run=inbox)                                                                         # a real change
    assert [p[1] for p in posted] == ["escalate", "handover", "escalate"] and "bbdown" in posted[2][-1]   # renewed: closed quietly, opened again
    assert ga.open_gaps({w.DATE: ledger_day(world, tmp_path)})[0].replay == rs.DISABLED_TEXT          # a profile with the rescue off says so


# ===== the lane's own round hands the gap over =====================================================================================

class RescueHost(CoverageHost):
    def __init__(self, recordings):
        super().__init__(recordings)
        self.rescue: list[str] = []

    def __call__(self, name, body, remote):
        if name.startswith("rescue-"):
            self.rescue.append(name)
            return RemoteResult(0, json.dumps({"running": True, "result": None} if "status" in name else {"launched": 1}), "")
        return super().__call__(name, body, remote)


GAP_RECORDINGS = {"21-00-52": (700_000_000, 300), "21-10-52": (700_000_000, 300)}


def test_a_lane_round_hands_the_open_gap_over_once_and_a_profile_without_the_switch_does_nothing(tmp_path, monkeypatch):
    off = RescueHost(GAP_RECORDINGS)
    run(tmp_path / "off", off, dates=[DATE])
    assert off.rescue == [] and "replay_rescue" not in dv.load_ledger(tmp_path / "off" / "task")["days"][DATE]
    monkeypatch.setattr(dv, "load_host_config", lambda **kw: enabled())
    monkeypatch.setattr(rs, "stage_sources", lambda remote, task, job: job)      # this round's recordings are not made: where the rescue reads them is test_replay_rescue_sources_115
    host = RescueHost(GAP_RECORDINGS)
    run(tmp_path / "on", host, dates=[DATE])
    assert [n.split("-")[1] for n in host.rescue] == ["launch"]
    day = dv.load_ledger(tmp_path / "on" / "task")["days"][DATE]
    entry, = day["replay_rescue"]["gaps"].values()
    assert entry["state"] == rs.RUNNING and entry["attempts"] == 1
    run(tmp_path / "on", host, dates=[DATE])                                 # the next round: asks, does not launch again
    assert [n.split("-")[1] for n in host.rescue] == ["launch", "status"]
    assert any("官方回放" in line and "进行中" in line for line in dv.ledger_lines(tmp_path / "on" / "task"))


# ===== the configuration: the profile carries the series; the lane's environment can override it ==============================

def test_the_profile_carries_the_series_and_the_lanes_environment_overrides_it(tmp_path):
    from src.autoslice.manual_lane.layout import REPO_ROOT
    from src.autoslice.manual_lane.replay_rescue_config import load_host_config

    shipped = REPO_ROOT / "profiles" / "lidousha" / "manual_lane.json"
    shipped_config = load_host_config({}, path=shipped)
    assert shipped_config.series is not None and shipped_config.series.kind in ("season", "series")
    off = load_host_config({"MANUAL_LANE_REPLAY_RESCUE_ENABLED": "0"}, path=shipped)
    assert off.enabled is False and off.series == shipped_config.series
    on = load_host_config({"MANUAL_LANE_REPLAY_RESCUE_ENABLED": "true", "MANUAL_LANE_REPLAY_RESCUE_SERIES_MID": "7",
                           "MANUAL_LANE_REPLAY_RESCUE_SERIES_KIND": "season", "MANUAL_LANE_REPLAY_RESCUE_SERIES_ID": "9"}, path=shipped)
    assert on.enabled and on.series == Series(7, "season", 9)
    bare = tmp_path / "manual_lane.json"
    bare.write_text("{}")
    assert load_host_config({}, path=bare) is None                                  # a profile without the block has no rescue


def test_a_shipped_yt_dlp_command_always_asks_for_a_named_range_of_bytes():
    """one of Bilibili's download nodes (upos-sz-mirrorcosov) answers HTTP 567 to a request without a Range, and yt-dlp sends one
    only with --http-chunk-size; which node a replay comes from changes from one attempt to the next."""
    from src.autoslice.manual_lane.layout import REPO_ROOT
    for path in sorted((REPO_ROOT / "profiles").glob("*/manual_lane.json")):
        argv = json.loads(path.read_text(encoding="utf-8")).get("replay_rescue", {}).get("downloader", {}).get("argv", [])
        if argv and Path(argv[0]).name == "yt-dlp":
            assert "--http-chunk-size" in argv and argv[argv.index("--http-chunk-size") + 1][:1].isdigit(), path
