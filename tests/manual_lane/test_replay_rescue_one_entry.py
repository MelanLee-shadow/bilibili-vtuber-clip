"""Manual and automatic rescue are one capability: one entry, one configuration, one implementation (round 4, item 4 and the rehearsal of item 8).

The older `scripts/rescue_from_official_replay.py` and `scripts/build_session_from_replay.py` were a second implementation of the same
capability; the comparison table is in the round-4 section of the task's RESULT.md.  Each test fails on aef0e178e.
"""

import json
import re
from pathlib import Path

import pytest
import replay_world as w
from test_discover import DATE, CoverageHost, run
from test_replay_rescue import SERIES, config, copying
from test_replay_rescue_round4_state import GAP, NOW, InProcessHost, advance, enabled, ledger_day, world  # noqa: F401 - the fixture

from src.autoslice.manual_lane import discover as dv
from src.autoslice.manual_lane import replay_rehearse as rh
from src.autoslice.manual_lane import replay_rescue as rr
from src.autoslice.manual_lane import replay_rescue_state as rs

REPO = Path(__file__).resolve().parents[2]


def test_the_old_scripts_are_gone_and_nothing_names_them():
    for name in ("scripts/rescue_from_official_replay.py", "scripts/build_session_from_replay.py", "tests/test_build_session_from_replay.py"):
        assert not (REPO / name).exists(), name
    for tool in ("tools/oss_slim/report-export.json", "config/gen1_legacy_boundary.v1.json", "config/typed_boundary_ratchet.v1.json"):
        text = (REPO / tool).read_text(encoding="utf-8")
        assert "rescue_from_official_replay" not in text and "build_session_from_replay" not in text, tool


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
