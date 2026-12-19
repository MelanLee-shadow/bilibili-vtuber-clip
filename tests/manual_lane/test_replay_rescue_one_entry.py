"""Manual and automatic rescue are one capability: one entry, one configuration, one implementation (round 4, item 4 and the rehearsal of item 8).

The older `scripts/rescue_from_official_replay.py` and `scripts/build_session_from_replay.py` were a second implementation of the same
capability; the comparison table is in the round-4 section of the task's RESULT.md.  Each test fails on aef0e178e.
"""

import json
import re
from pathlib import Path

import pytest
import replay_world as w
from fakes import FakeDanmaku, FakeRemote
from test_discover import DATE, SEGMENTS, CoverageHost, Host, _no_core_draws, run, selector  # noqa: F401 - the autouse fixture
from test_replay_rescue import SERIES, config, copying
from test_replay_rescue_round4_state import GAP, NOW, InProcessHost, advance, enabled, ledger_day, world  # noqa: F401 - the fixture

from src.autoslice.manual_lane import discover as dv
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane import replay_rehearse as rh
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_state as rs

REPO = Path(__file__).resolve().parents[2]




def test_the_skill_is_how_to_trigger_the_one_entry_and_read_its_events_and_holds_nothing_private():
    skill = (REPO / ".agent/skills/official-replay-rescue/SKILL.md").read_text(encoding="utf-8")
    for needed in ("--rescue-now", "replay_rescue rehearse", "replay_rescue import", "replay-provenance.json", "官方回放"):
        assert needed in skill
    for gone in ("scripts/rescue_from_official_replay", "scripts/build_session_from_replay", "revive_rejected_candidates", "BBDown", "cron", "timer", "SESSDATA"):
        assert gone not in skill, gone
    assert not re.search(r"\b\d{8,}\b", skill) and not re.search(r"BV1[0-9A-Za-z]{9}", skill)           # no account id, no upload id


# ===== the manual trigger is the automatic one ====================================================================================

def test_the_manual_trigger_calls_the_same_entry_with_the_same_configuration_as_the_automatic_round(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(dv, "load_host_config", lambda **kw: enabled())

    def spy(days, **kw):
        seen.append(kw)
        return False, []
    monkeypatch.setattr(rs, "advance_days", spy)
    run(tmp_path / "auto", CoverageHost({"21-00-52": (700_000_000, 300), "21-10-52": (700_000_000, 300)}), dates=[DATE])
    run(tmp_path / "hand", CoverageHost({"21-00-52": (700_000_000, 300), "21-10-52": (700_000_000, 300)}), dates=[DATE], rescue_now=True)
    auto, hand = seen
    assert auto["force"] == frozenset() and hand["force"] == {DATE}
    for key in ("config", "rules", "room", "windows"):
        assert auto[key] == hand[key], key
    assert auto["landing_dir"](DATE) == hand["landing_dir"](DATE) and auto["work_dir"](DATE) == hand["work_dir"](DATE)


# ===== --rescue-now rescues the day's gap and nothing else =========================================================================

PREPARING = ("disc-audio-", "disc-asr-", "disc-xml-")


def _day_after(task):
    day = dv.load_ledger(task)["days"][DATE]
    return {k: json.dumps(day[k], sort_keys=True) for k in ("segments", "selection", "built")}


def _by_hand(tmp_path, monkeypatch, host, *, rescue_now):
    """One `discover --date D` round on a fake host that notes every script it is asked to run, every selection call and every rescue call."""
    scripts, selections, rescues = [], [], []

    def noting(name, body, remote):
        scripts.append(name)
        return host(name, body, remote)

    def counting(cues, **kw):
        selections.append(len(cues))
        return selector(cues, **kw)

    def spy(days, **kw):
        rescues.append(sorted(kw["force"]))
        return False, []
    monkeypatch.setattr(dv, "load_host_config", lambda **kw: enabled())
    monkeypatch.setattr(rs, "advance_days", spy)
    adapters = Adapters(remote=FakeRemote(on_script=noting), cpa=None, danmaku=FakeDanmaku())
    report = dv.discover(task=tmp_path / "task", adapters=adapters, selector=counting, dates=[DATE], rescue_now=rescue_now)
    return scripts, selections, rescues, report


def _redone(scripts, selections):
    return [n for n in scripts if n.startswith(PREPARING)] + [f"select {n} cues" for n in selections]


def _finished_day(tmp_path, scenario, monkeypatch):
    """A finished day of four recordings in the ledger, then what the scenario did to it since."""
    host = Host()
    run(tmp_path, host, dates=[DATE])
    task = tmp_path / "task"
    if scenario == "reclaimed, listed from 115":              # the local copies are gone, the 115 listing gives the same names and sizes
        dv.mark_recordings_reclaimed(task, DATE)
        ledger = dv.load_ledger(task)
        for row in ledger["days"][DATE]["segments"]:
            row["path"] = row["path"].replace("/", "/local-direct/", 1)
            if prepared := dv.load_prepared(dv.root_of(task) / DATE / row["name"]):      # what was prepared is of the local path's fingerprint
                (dv.root_of(task) / DATE / row["name"] / "prepared.json").write_text(json.dumps(dict(prepared, source_fp="of the local path")))
        dv.write_json(dv.ledger_path(task), ledger)
    if scenario == "a seat to refill":
        monkeypatch.setattr(dv, "seats_to_refill", lambda *_: True)
    return host


@pytest.mark.parametrize("scenario", ["reclaimed, listed from 115", "finished, nothing changed", "a seat to refill"])
def test_rescue_now_on_a_finished_day_only_rescues_it(tmp_path, monkeypatch, scenario):
    host = _finished_day(tmp_path, scenario, monkeypatch)
    before = _day_after(tmp_path / "task")
    states = sorted(p.name for p in (tmp_path / "task/state").iterdir())
    scripts, selections, rescues, report = _by_hand(tmp_path, monkeypatch, host, rescue_now=True)
    assert _redone(scripts, selections) == [] and not report.days and rescues == [[DATE]]       # nothing copied, heard or asked of a model; the rescue is called
    assert _day_after(tmp_path / "task") == before and sorted(p.name for p in (tmp_path / "task/state").iterdir()) == states


def test_without_rescue_now_a_named_day_is_still_made_again_by_hand(tmp_path, monkeypatch):
    host = _finished_day(tmp_path, "finished, nothing changed", monkeypatch)
    scripts, selections, rescues, report = _by_hand(tmp_path, monkeypatch, host, rescue_now=False)
    assert report.days and rescues == [[]]


def test_rescue_now_still_takes_up_a_recording_that_arrived_after_the_day_was_done(tmp_path, monkeypatch):
    late = "22966160_20261109-21-30-00"
    host = Host(arrived=set(SEGMENTS) - {late})
    run(tmp_path, host, dates=[DATE])
    host.arrived = set(SEGMENTS)
    scripts, selections, rescues, report = _by_hand(tmp_path, monkeypatch, host, rescue_now=True)
    assert f"disc-asr-{late}" in scripts and report.days and rescues == [[DATE]]
    assert [s["name"] for s in dv.load_ledger(tmp_path / "task")["days"][DATE]["segments"]].count(late) == 1


def test_rescue_now_on_a_day_the_ledger_does_not_have_takes_it_up_as_before(tmp_path, monkeypatch):
    scripts, selections, rescues, report = _by_hand(tmp_path, monkeypatch, Host(), rescue_now=True)
    assert report.days and selections and rescues == [[DATE]] and dv.load_ledger(tmp_path / "task")["days"][DATE]["status"] == dv.COMPLETE


def test_by_hand_the_same_advance_launches_what_the_clock_and_the_attempts_would_hold_back(tmp_path, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rr, "list_series", w.lister([]))
    host, day, rules = InProcessHost(), ledger_day(world, tmp_path), w.rules_for_test(max_attempts=1.0)
    advance(tmp_path, day, host, rules=rules)
    advance(tmp_path, day, host, now=NOW + 30, rules=rules)                    # the one attempt is spent: not published yet
    calls = len(host.calls)
    advance(tmp_path, day, host, now=NOW + 3600 * 40, rules=rules)             # a day and a half on: the budget is out, so it is EXHAUSTED
    assert len(host.calls) == calls and day["replay_rescue"]["gaps"][rs.key_of(GAP)]["state"] == "EXHAUSTED"
    kwargs = dict(day_dir=tmp_path / "day", date=w.DATE, day=day, windows=[rs.StreamWindow(w.STREAM_START, w.STREAM_START + 700)], remote=host,
                  config=enabled(), rules=rules, room=w.ROOM, landing_dir=str(tmp_path / "landing"), work_dir=str(tmp_path / "work"),
                  now=NOW + 3600 * 40 + 5)
    rs.advance(**kwargs, force=True)
    assert len(host.calls) == calls + 1 and host.calls[-1].startswith("rescue-launch-")      # a person asked: the same launch, a new budget


def test_by_hand_the_live_room_is_still_left_alone(tmp_path, world):  # noqa: F811
    host, day = InProcessHost(), ledger_day(world, tmp_path)
    rs.advance(day_dir=tmp_path / "day", date=w.DATE, day=day, windows=[rs.StreamWindow(w.STREAM_START, None)], remote=host, config=enabled(),
               rules=w.rules_for_test(), room=w.ROOM, landing_dir=str(tmp_path / "landing"), work_dir=str(tmp_path / "work"), now=NOW, force=True)
    assert host.calls == []


# ===== the rehearsal: what only a real replay can tell, read-only ================================================================

def test_8_the_rehearsal_prints_the_three_facts_lands_nothing_and_writes_only_into_its_scratch(tmp_path, monkeypatch, world):  # noqa: F811
    sig = world["sig"]
    replay = w.write_media(tmp_path / "g3.mp4", w.replay_of(sig[: 200 * w.SR], 2.0), fmt="mp4", gop=30)
    monkeypatch.setattr(rh, "load_host_config", lambda: config())
    monkeypatch.setattr(rh, "load_rules", lambda: w.rules_for_test())
    asked = []
    found = rh.rehearse(date=w.DATE, start="20:00", scratch=tmp_path / "scratch", lister=w.lister(w.listing(rr.duration(replay)), asked=asked),
                        downloader=copying({"g3": replay}, "g3", "g3"), room=w.ROOM)
    assert asked and found["landed"] == 0 and found["chosen"]["bvid"] == w.BVID
    assert found["listing"]["order_by_its_own_dates"] == "unknown" and found["listing"]["titles_read"] == 1
    assert found["keyframes"]["gop_seconds"]["median"] == pytest.approx(3.0, abs=0.05)
    cuts = found["cuts"]
    middle = [c for c in cuts if c["asked"].startswith("in the middle")]
    assert len(cuts) == 6 and all(abs(c["starts_early_by"] - c["gop"] / 2) < 0.1 for c in middle)       # asked for mid-GOP: begins at the keyframe before
    assert found["facts"]["a_seek_to_a_printed_keyframe_starts_early_by_at_most"] == pytest.approx(0.0, abs=0.05)      # the rescue's own ask: on its keyframe
    assert found["facts"]["cut_length_matches_the_gate"] is True
    files = [p for p in tmp_path.rglob("*") if p.is_file() and "scratch" not in p.parts and p.parent != tmp_path]
    assert not [p for p in files if p.name.endswith((".flv", ".replay-provenance.json"))]                 # nothing outside its scratch
    assert not (tmp_path / "scratch" / "never-landed").exists()
    with pytest.raises(ValueError, match="not empty"):
        rh.rehearse(date=w.DATE, start="20:00", scratch=tmp_path / "scratch", lister=w.lister([]), room=w.ROOM)


def test_8_the_rehearsal_is_a_verb_of_the_one_entry(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rh, "rehearse", lambda **kw: {"landed": 0, "args": {k: str(v) for k, v in kw.items()}})
    assert rr.main(["rehearse", "--date", "2026-12-05", "--start", "20:00", "--scratch", str(tmp_path / "s")]) == 0
    assert json.loads(capsys.readouterr().out)["args"]["date"] == "2026-12-05"


_ = SERIES
