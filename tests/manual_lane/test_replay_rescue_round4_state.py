"""The controller side of what must hold before the recording-gap rescue may be switched on (round 4, items 1, 3, 6): a finished job is always
read, no configuration shape stops the round, and a tool that is not installed yet is not an attempt.  Each test fails on aef0e178e.
"""

import json

import pytest
import replay_world as w
from test_replay_rescue_state import GAP, NOW, InProcessHost, advance, enabled, ledger_day, stub_host_tool, world  # noqa: F401 - fixtures

from src.autoslice.manual_lane import discover as dv
from src.autoslice.manual_lane import discover_coverage as dc
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_config as rc
from src.autoslice.manual_lane import replay_rescue_state as rs
from src.autoslice.manual_lane.replay_job import DOWNLOADER_MISSING, EXHAUSTED, LANDED


def entry_of(tmp_path):
    return json.loads((tmp_path / "day" / rs.STATE_FILE).read_text())["gaps"][rs.key_of(GAP)]


# ===== item 1: a finished job is read even when the round finds no OPEN gap =======================================================

def test_1_a_job_that_landed_is_read_by_the_next_round_although_discover_has_filled_the_gap_by_then(tmp_path, world, stub_host_tool):  # noqa: F811
    host, day = InProcessHost(), ledger_day(world, tmp_path)
    advance(tmp_path, day, host)                                           # launched, and (in this process) the pieces landed
    assert day["replay_rescue"]["gaps"][rs.key_of(GAP)]["state"] == rs.RUNNING
    day["recording_coverage"]["gaps"][0]["status"] = "FILLED"              # discover's next look at the day: the gap is FILLED, none is OPEN
    assert rs.open_gaps(day) == []
    assert advance(tmp_path, day, host, now=NOW + 30) is True
    state = rs.load_state(tmp_path / "day")
    assert state["job"] is None and entry_of(tmp_path)["state"] == LANDED
    assert day["replay_rescue"]["gaps"][rs.key_of(GAP)]["state"] == LANDED          # the ledger shows what landed, not RUNNING for ever
    prefixes = dc.reviewed_prefixes(tmp_path / "day")                              # and what the rescue learned reached recording-continuity.json
    assert list(prefixes) == [w.stem_for(0)] and 30 <= prefixes[w.stem_for(0)] <= 40
    calls = len(host.calls)
    assert advance(tmp_path, day, host, now=NOW + 60) is False and len(host.calls) == calls        # now there is nothing to read: nothing is asked


def test_1_same_class_a_day_whose_gap_the_landing_changed_beyond_recognition_is_still_visited_for_its_job(tmp_path, world, stub_host_tool):  # noqa: F811
    """Another way to the same hole: the pieces landed, the day's gap is now a different (shorter) one and the ledger holds no summary
    of the old one: nothing says OPEN, nothing says rescue - but the day's state file says a job was launched."""
    host, day = InProcessHost(), ledger_day(world, tmp_path)
    advance(tmp_path, day, host)
    day["recording_coverage"]["gaps"] = [dict(GAP, start="2026-12-05T20:10:00.000+08:00", end="2026-12-05T20:11:00.000+08:00", status="FILLED")]
    day.pop("replay_rescue")
    changed, failures = rs.advance_days({w.DATE: day}, day_dir=lambda date: tmp_path / "day", windows=[dc.StreamWindow(w.STREAM_START, w.STREAM_START + 700)],
                                        remote=host, config=enabled(), rules=w.rules_for_test(), room=w.ROOM, landing_dir=lambda date: str(tmp_path / "landing"),
                                        work_dir=lambda date: str(tmp_path / "work"), now=NOW + 30)
    assert failures == [] and rs.load_state(tmp_path / "day")["job"] is None and entry_of(tmp_path)["state"] == LANDED


# ===== item 3: any malformed block is the one failure REPLAY_RESCUE_CONFIG_INVALID, and the round goes on ============================

BLOCKS = [["x"], "text", 5, {"copies": ["n100"]}, {"copies": [7]}, {"copies": {"a": 1}}, {"copies": [{"name": "n"}]},
          {"downloader": ["x"]}, {"downloader": {"argv": "fake"}}, {"series": 3}, {"series": {"mid": [1], "id": 2}}]


@pytest.mark.parametrize("block", BLOCKS, ids=[json.dumps(b) for b in BLOCKS])
def test_3_a_malformed_replay_rescue_block_is_one_config_failure_and_the_round_goes_on(tmp_path, monkeypatch, block):
    profile = tmp_path / "manual_lane.json"
    profile.write_text(json.dumps({"replay_rescue": block}))
    real = rc.load_host_config
    monkeypatch.setattr(dv, "load_host_config", lambda **kw: real({}, path=profile, **kw))
    failures = dv._rescue_open_gaps(tmp_path, None, {"days": {}}, [], NOW)
    assert [f["code"] for f in failures] == ["REPLAY_RESCUE_CONFIG_INVALID"]
    with pytest.raises(rc.ConfigInvalid):                                      # the loader's own error is the one type
        real({}, path=profile)


def test_3_the_lane_rules_section_can_not_stop_the_round_either(tmp_path, monkeypatch):
    for bad in ([], {"retry_minutes": "30"}, {"retry_minutes": [30]}, 7):
        monkeypatch.setattr(rc, "rules", lambda _section, bad=bad: bad)
        with pytest.raises(rc.ConfigInvalid):
            rc.load_rules()


def test_3_a_good_block_and_an_absent_one_are_not_failures(tmp_path, monkeypatch):
    real = rc.load_host_config
    for block in (None, [], {}, {"enabled": False}):
        profile = tmp_path / "manual_lane.json"
        profile.write_text(json.dumps({} if block is None else {"replay_rescue": block}))
        monkeypatch.setattr(dv, "load_host_config", lambda profile=profile, **kw: real({}, path=profile, **kw))
        assert dv._rescue_open_gaps(tmp_path, None, {"days": {}}, [], NOW) == []


# ===== item 6: a missing downloader is not an attempt =============================================================================

def test_6_a_gap_is_not_exhausted_by_rounds_that_found_no_downloader_and_runs_once_one_is_installed(tmp_path, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rr, "list_series", w.lister(w.listing(702.2)))
    rules = w.rules_for_test(max_attempts=3.0)
    host, day, missing = InProcessHost(), ledger_day(world, tmp_path), enabled(downloader_argv=())
    t = NOW
    for _ in range(8):                                                     # more rounds than the gap has attempts
        advance(tmp_path, day, host, now=t, rules=rules, config=missing)                 # launched: the host says no downloader is configured
        advance(tmp_path, day, host, now=t + 30, rules=rules, config=missing)           # read
        entry = entry_of(tmp_path)
        assert entry["state"] == DOWNLOADER_MISSING and entry["attempts"] == 0
        t = entry["next_attempt_at"] + 1
    assert entry["missing"] == 8 and entry["state"] != EXHAUSTED and "装下载器" in rs.describe(entry)
    # an administrator installs it
    def download(job, replay, out):
        out.mkdir(parents=True, exist_ok=True)
        (out / "replay.mp4").write_bytes(world["replay"].read_bytes())
        return out / "replay.mp4"
    monkeypatch.setattr(rr, "download", download)
    installed = enabled(downloader_argv=("fake",))
    advance(tmp_path, day, host, now=t, rules=rules, config=installed)
    advance(tmp_path, day, host, now=t + 30, rules=rules, config=installed)
    assert entry_of(tmp_path)["state"] == LANDED and entry_of(tmp_path)["attempts"] == 1


def test_6_a_launch_that_could_not_even_start_is_not_an_attempt_either(tmp_path, world):  # noqa: F811
    class Down(InProcessHost):
        def run_script(self, *, name, body, timeout):
            self.calls.append(name)
            return rs.RemoteResult(255, "", "ssh: connect to host: Connection refused")
    host, day, rules = Down(), ledger_day(world, tmp_path), w.rules_for_test(max_attempts=3.0)
    t = NOW
    for _ in range(6):
        advance(tmp_path, day, host, now=t, rules=rules)
        entry = entry_of(tmp_path)
        assert entry["kind"] == "LAUNCH_FAILED" and entry["attempts"] == 0
        t = entry["next_attempt_at"] + 1
