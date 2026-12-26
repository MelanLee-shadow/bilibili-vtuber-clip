"""`discover`: the recordings of a day become candidate clips (inventory -> subtitles -> selection -> clip states)."""
import dataclasses
import json
import os
import re
import types

import pytest

from fakes import FakeDanmaku, FakeRemote
from src.autoslice.manual_lane import discover as dv, discover_media as dm, discover_select as ds, layout as layout_module
from src.autoslice.manual_lane.adapters import Adapters, RemoteResult
from src.autoslice.manual_lane.state import ClipState

@pytest.fixture(autouse=True)
def _no_core_draws(monkeypatch):
    """These tests are about the recordings and the seats; the core-draw labels and points have their own (test_core_draws)."""
    monkeypatch.setattr(ds.core_draws, "load", lambda: None)


DATE = "2026-11-09"
ARCHIVE = dm.archive_dir(DATE)
# a real scorecard of the trial (texts shortened); raw = sum(dimension * weight) / 4
CARD = json.loads('{"schema_version": "lidousha-selection-scorecard.v1", "status": "VALID", "tier": 1, "requested_tier": 1, '
                  '"tier_basis": "generic_event", "tier_reason": "窗内完整交代起因、误会和她的辩解。", '
                  '"tier_evidence_cues": [176, 183, 186, 190, 242, 246, 248], "dimensions": {"lidousha_centrality": 3, '
                  '"stance_intensity": 2, "audience_salience": 2, "relationship_interaction": 3, "persona_reversal": 3, '
                  '"comedic_payoff": 3, "self_contained": 4}, "weights": {"lidousha_centrality": 25, "stance_intensity": 20, '
                  '"audience_salience": 15, "relationship_interaction": 15, "persona_reversal": 10, "comedic_payoff": 10, '
                  '"self_contained": 5}, "raw_score": 67.5, "uncertainty_penalty": 0.0, "fatigue_penalty": 0.0, '
                  '"effective_score": 67.5, "reason_codes": [], "candidate_quality": {"schema_version": '
                  '"candidate-selection-quality.v1", "watchability": "STRONG", "differentiation": "DISTINCTIVE", '
                  '"production_disposition": "PRODUCTION", "reason": "面向路人也能理解的故事，主事件成立。", '
                  '"evidence_cues": [176, 179, 181, 183]}, "admission_policy": "selection-scorecard-admission.v4", '
                  '"start_cue": 2, "end_cue": 4}')


def card(level=3, *, floor=True):
    """A valid scorecard whose score moves with one dimension (level 0-4; this one keeps the card admitted at every level).
    With `floor` the three strongest dimensions are raised so every level clears min_effective_score (80 + 2.5 * level);
    without it the card scores 60 + 2.5 * level, under the floor (the trial's own card scored 67.5)."""
    doc = json.loads(json.dumps(CARD))
    if floor:
        doc["dimensions"].update(lidousha_centrality=4, stance_intensity=4, audience_salience=3)
    doc["dimensions"]["persona_reversal"] = level
    doc["raw_score"] = doc["effective_score"] = sum(doc["dimensions"][k] * w for k, w in doc["weights"].items()) / 4
    return doc


def entry(cid, segment, start, end, *, confidence=0.9, kind="talk", level=3, floor=True):
    return {"cid": cid, "candidate_id": cid, "kind": kind, "start_ms": start, "end_ms": end, "confidence": confidence,
            "hook": cid, "selection_scorecard": card(level, floor=floor),
            "source": {"name": segment, "path": f"{ARCHIVE}/{segment}.flv"}}


def test_without_a_draws_asset_the_effective_score_is_no_floor():
    """维护者: the basic quality gate passes or fails; the floor is on the content points, which a channel
    without a draws asset does not have (before 11-18 every seat needed effective score 75)."""
    pool = [entry("high", "segA", 0, 500, level=4), *(entry(f"low{n}", "segB", n * 1000, n * 1000 + 500, level=4, floor=False)
                                                       for n in range(2))]
    seating = ds.seat_day(DATE, pool, built=[])
    assert [e["cid"] for e in seating.seated][0] == "high" and len(seating.seated) == 3 and seating.rejected == []


def test_clip_id_carries_the_recording_start_and_fits_the_package_slug():
    assert ds.lane_cid("semantictalk_544690_710640", "22966160_20261109-21-49-17") == "semantictalk_544690_710640_11092149"
    with pytest.raises(dm.DiscoverError, match="SEGMENT_NAME_UNRECOGNISED"):
        ds.lane_cid("semantictalk_1_2", "recording")
    with pytest.raises(dm.DiscoverError, match="CLIP_ID_UNUSABLE"):
        ds.lane_cid("semantictalk_" + "9" * 30, "22966160_20261109-21-49-17")


def test_an_ordinary_day_has_three_seats_and_they_go_to_the_best_content_points():
    """five candidates in five recordings, three seats, the three best take them."""
    pool = [entry(f"c{level}", f"seg{level}", 0, 500, level=level) for level in (1, 4, 2, 3, 0)]
    seating = ds.seat_day(DATE, pool, built=[])
    assert seating.policy["cap"] == 3 and seating.policy["free_seats"] == 3
    assert [e["cid"] for e in seating.seated] == ["c4", "c3", "c2"]
    assert [(r["cid"], r["reason"]) for r in seating.rejected] == [("c1", ds.QUOTA_FULL), ("c0", ds.QUOTA_FULL)]


def test_seats_go_by_rank_then_the_soft_limit_per_recording_is_refilled():
    pool = [entry(f"a{n}", "segA", n * 1000, n * 1000 + 500, level=4) for n in range(4)]        # four strong ones in one recording
    pool += [entry("b0", "segB", 0, 500, level=2), entry("b1", "segB", 1000, 1500, level=1)]
    seating = ds.seat_day(DATE, pool, built=[])
    # two of segA first (soft limit), the last seat goes to segB's best rather than segA's third
    assert [e["cid"] for e in seating.seated] == ["a0", "a1", "b0"]
    assert [(r["cid"], r["reason"]) for r in seating.rejected] == [("a2", ds.QUOTA_FULL), ("a3", ds.QUOTA_FULL), ("b1", ds.QUOTA_FULL)]
    # nobody else to give the third seat to: the slack goes back to segA's third
    alone = ds.seat_day(DATE, pool[:4], built=[])
    assert [e["cid"] for e in alone.seated] == ["a0", "a1", "a2"]
    assert [(r["cid"], r["reason"]) for r in alone.rejected] == [("a3", ds.QUOTA_FULL)]


def test_candidates_that_cannot_be_seated_keep_the_reason():
    pool = [entry("song", "segA", 0, 500, kind="song"), entry("unsure", "segA", 1000, 1500, confidence=0.7),
            entry("top", "segA", 2000, 3000, level=4), entry("inside", "segA", 2500, 2800, level=3)]
    held = entry("held", "segB", 0, 500)
    held["selection_scorecard"]["candidate_quality"]["production_disposition"] = "RESERVE"
    seating = ds.seat_day(DATE, [*pool, held], built=[])
    assert [e["cid"] for e in seating.seated] == ["top"]
    assert {r["cid"]: r["reason"] for r in seating.rejected} == {
        "song": ds.NOT_TALK, "unsure": ds.BELOW_MIN_CONFIDENCE, "inside": ds.OVERLAPS_SEATED, "held": ds.ADMISSION_HOLD}


def test_clips_already_built_keep_their_seats_and_are_not_seated_again():
    built = [{"cid": f"old{n}", "segment": "segA", "start_ms": n * 1000, "end_ms": n * 1000 + 500} for n in range(2)]
    pool = [entry("old0", "segA", 0, 500), entry("new1", "segB", 0, 500, level=4), entry("new2", "segB", 1000, 1500),
            entry("clash", "segA", 1200, 1400, level=4)]
    seating = ds.seat_day(DATE, pool, built)
    assert seating.policy["free_seats"] == 1 and [e["cid"] for e in seating.seated] == ["new1"]
    assert {r["cid"]: r["reason"] for r in seating.rejected} == {"clash": ds.OVERLAPS_SEATED, "new2": ds.QUOTA_FULL}


@pytest.mark.parametrize("made", [4, 5])
def test_a_day_that_made_four_or_five_clips_before_the_three_seat_rule_keeps_them_and_gets_no_new_ones(made):
    """The days made under five seats are seated again under three: no error, no clip given up, nothing new."""
    built = [{"cid": f"old{n}", "segment": "segA", "start_ms": n * 1000, "end_ms": n * 1000 + 500} for n in range(made)]
    pool = [*(entry(f"old{n}", "segA", n * 1000, n * 1000 + 500) for n in range(made)),
            entry("late", "segB", 0, 500, level=4), entry("later", "segC", 0, 500)]
    seating = ds.seat_day(DATE, pool, built)
    assert seating.seated == [] and seating.policy["free_seats"] == 0 and seating.policy["built"] == made
    assert {r["cid"]: r["reason"] for r in seating.rejected} == {"late": ds.QUOTA_FULL, "later": ds.QUOTA_FULL}



def test_the_bursts_of_a_day_go_as_far_as_their_candidates_and_their_points_say_whom_they_seated_instead(monkeypatch):
    """Every burst of the day, how far it got (found -> nominated -> past the gates -> seated -> made), and what the burst
    points changed: the day seated again without them (the 11-25 「十个活男人／方大同」 was nominated and lost its seat to
    QUOTA_FULL; which seat a burst takes, or does not, is said, not guessed)."""
    monkeypatch.setattr(ds.core_draws, "burst_points", lambda e, asset=None: 100.0 if e.get("bursts") else 0.0)
    pool = [entry("a0", "segA", 0, 500, level=4), entry("a1", "segB", 0, 500, level=4), entry("a2", "segC", 0, 500, level=3),
            entry("a3", "segD", 0, 500, level=3), dict(entry("a4", "segH", 0, 500, level=2), bursts=["B4"]),
            dict(entry("twin", "segH", 200, 400, level=1), bursts=["B5"]),
            dict(entry("hot", "segH", 1000, 1500, level=1), bursts=["B1"]),
            dict(entry("song", "segH", 2000, 2500, kind="song"), bursts=["B3"])]
    seating = ds.seat_day(DATE, pool, built=[])
    assert sorted(e["cid"] for e in seating.seated) == ["a0", "a4", "hot"]
    assert ds.burst_swaps(DATE, pool, [], seating) == {"in": ["a4", "hot"], "out": ["a1", "a2"]}
    held = {"disposition": ds.BURST_IN_CANDIDATE, "start_ms": 0, "end_ms": 30_000, "count": 9}
    segments = [{"name": "segH", "bursts": [dict(held, id="B1"), dict(held, id="B2", disposition=ds.BURST_NOT_SELECTED, reason="打卡刷屏"),
                                            dict(held, id="B3"), dict(held, id="B4"), dict(held, id="B5"),
                                            dict(held, id="B6", disposition=ds.BURST_UNANSWERED)]}]
    rows = ds.burst_funnel(segments, pool, seating, made={"hot"})
    assert [(r["id"], r["stage"], r["cid"], r["why"]) for r in rows] == [
        ("B1", ds.BURST_MADE, "hot", ""), ("B2", ds.BURST_NOT_SELECTED, None, "打卡刷屏"), ("B3", ds.BURST_GATED, "song", ds.NOT_TALK),
        ("B4", ds.BURST_SEATED, "a4", ""), ("B5", ds.BURST_PAST_GATE, "twin", ds.OVERLAPS_SEATED), ("B6", ds.BURST_UNANSWERED, None, "")]
    assert ds.burst_swaps(DATE, [{k: v for k, v in e.items() if k != "bursts"} for e in pool], [], seating) == {"in": [], "out": []}

# ----- a whole day through a fake media host ---------------------------------------------------------------------

SRT = "".join(f"{n}\n00:00:{n:02d},000 --> 00:00:{n + 1:02d},000\n第{n}句\n\n" for n in range(1, 7))
SEGMENTS = {"22966160_20261109-21-00-51": 90_000,          # the empty shell of the stream's first moment (under stub_max_bytes)
            "22966160_20261109-21-00-52": 700_000_000,
            "22966160_20261109-21-30-00": 600_000_000,
            "22966160_20261109-23-59-05": 1_282_220}        # a second of silence after the stream: recognised, nothing said


class Host:
    """What the media host answers: the archive listing, the audio, the recognition, the danmaku copy."""

    def __init__(self, now=2_000_000_000.0, written=1_000_000_000.0, arrived=None):
        self.now, self.written, self.asr_calls, self.failing = now, written, [], set()
        self.arrived = set(SEGMENTS) if arrived is None else set(arrived)        # the recordings in the archive; danmaku always is
        self.copy_rc, self.bodies, self.listing, self.extra = 0, {}, None, ""

    def __call__(self, name, body, remote):
        self.bodies[name] = body
        if name == "disc-direct-copy":                      # the recorder's newest days, copied straight to the host
            return RemoteResult(self.copy_rc, "DIRECT_COPY_OK\n" if self.copy_rc == 0 else "", "ssh: no route" if self.copy_rc else "")
        if name.startswith("disc-dates"):
            if self.listing is not None:                    # a host with no recordings root, or no directory for the room yet
                return RemoteResult(0, f"NOW {self.now}\n{self.listing}\n", "")
            return RemoteResult(0, f"NOW {self.now}\nD\t2026-11-07\nD\t{DATE}\n", "")       # 11-07: made by hand, before auto_not_before
        if name.startswith("disc-inv-"):
            rows = "".join((f"F\t{ARCHIVE}/{seg}.flv\t{size}\t{self.written}\n" if seg in self.arrived else "")
                           + f"F\t{ARCHIVE}/{seg}.xml\t10\t{self.written}\n" for seg, size in SEGMENTS.items())
            return RemoteResult(0, f"NOW {self.now}\nDIR\t{DATE}\n{rows}{self.extra}", "")
        if name == "disc-recorder-events":
            return RemoteResult(0, "" if self.listing == "NO_ROOM_DIR" else self.events("21-00-52", "23-59-02"), "")
        if name == f"disc-gap-audio-{DATE}":
            durations = {"21-00-52": 1748, "21-30-00": 8942, "23-59-05": 1, "00-00-03": 1200}
            return RemoteResult(0, "\n".join(f"{seg}\t{durations[seg[-8:]]}" for seg in SEGMENTS if seg[-8:] in durations), "")
        segment = name.split("-", 2)[2]
        rd = f"{dm.layout().session_root(DATE)}/discover/{segment}"
        if name.startswith("disc-audio-"):
            return RemoteResult(0, "AUDIO_OK\n", "")
        if name.startswith("disc-asr-"):
            self.asr_calls.append(segment)
            if segment in self.failing:
                return RemoteResult(1, "FREE_ASR jianying FAILED\nASR_MISSING\n", "")
            if segment.endswith("23-59-05"):
                return RemoteResult(0, "FREE_ASR jianying OK\nASR_MISSING\n", "")
            remote.files[f"{rd}/asr/bcut.srt"], remote.files[f"{rd}/asr/bcut.json"] = SRT.encode(), b"{}"
            remote.files[f"{rd}/asr/jianying.srt"], remote.files[f"{rd}/asr/jianying.json"] = SRT.encode(), b"{}"
            return RemoteResult(0, "FREE_ASR jianying OK\nASR_OK\n", "")
        if name.startswith("disc-xml-"):
            remote.files[f"{rd}/source.xml"] = b"<i></i>"
            return RemoteResult(0, "", "")
        raise AssertionError(name)

    @staticmethod
    def events(start, end):
        return "\n".join(json.dumps({
            "EventType": kind, "EventTimestamp": f"{DATE}T{clock.replace('-', ':')}+08:00",
            "EventData": {"RoomId": 22966160},
        }) for kind, clock in (("StreamStarted", start), ("StreamEnded", end)))

def selector(cues, *, llm_call, max_candidates, danmaku_hints, danmaku_xml):
    """Two talk candidates per recording (cues 2-4 and 5-6), the first the better one."""
    def candidate(cid, first, last):
        mine = [types.SimpleNamespace(cue_id=c.cue_id, text=c.text) for c in cues if first <= int(c.cue_id) <= last]
        return types.SimpleNamespace(anchor=types.SimpleNamespace(candidate_id=cid), content_type_hint="talk", cues=mine,
                                     boundary=types.SimpleNamespace(resolved_start_ms=first * 1000, resolved_end_ms=(last + 1) * 1000,
                                                                    start_boundary_score=0.9))
    found = [candidate("semantictalk_2000_5000", 2, 4), candidate("semantictalk_5000_7000", 5, 6)]
    cards = {"semantictalk_2000_5000": dict(card(4), start_cue=2, end_cue=4), "semantictalk_5000_7000": dict(card(2), start_cue=5, end_cue=6)}
    return found, {"hooks": {c.anchor.candidate_id: "钩子" for c in found}, "scorecards": cards}


def run(tmp_path, host, **kwargs):
    adapters = Adapters(remote=FakeRemote(on_script=host), cpa=None, danmaku=FakeDanmaku())
    return dv.discover(task=tmp_path / "task", adapters=adapters, selector=selector, **kwargs)


class CoverageHost(Host):
    def __init__(self, recordings, *, windows=(("21-00-52", "21-15-52"),), has_dir=True, event_rc=0):
        super().__init__()
        self.recordings, self.windows, self.has_dir, self.event_rc = recordings, windows, has_dir, event_rc
        self.write_offsets = {}

    def __call__(self, name, body, remote):
        if name == "disc-recorder-events":
            return RemoteResult(self.event_rc, "\n".join(self.events(*w) for w in self.windows), "")
        if name.startswith("disc-dates") and not self.has_dir:
            return RemoteResult(0, f"NOW {self.now}\nNO_ROOM_DIR\n", "")
        if name == f"disc-inv-{DATE}":
            self.bodies[name] = body
            rows = ""
            for clock, (size, audio) in self.recordings.items():
                stem = f"22966160_20261109-{clock}"
                written = dm.started_at(stem) + self.write_offsets.get(clock, audio or 0)
                rows += f"F\t{ARCHIVE}/{stem}.flv\t{size}\t{written}\n"
            directory = f"DIR\t{DATE}\n" if self.has_dir else ""
            return RemoteResult(0, f"NOW {self.now}\n{directory}{rows}", "")
        if name.startswith("disc-inv-"):
            return RemoteResult(0, f"NOW {self.now}\n", "")
        if name == f"disc-gap-audio-{DATE}":
            self.bodies[name] = body
            rows = "".join(f"22966160_20261109-{clock}\t{audio}\n"
                           for clock, (_, audio) in self.recordings.items() if audio is not None)
            return RemoteResult(0, rows, "")
        return super().__call__(name, body, remote)


FULL = (700_000_000, 300)


@pytest.mark.parametrize(("recordings", "gap", "file_time"), [
    ({"21-00-52": FULL, "21-05-52": (377632, 2), "21-10-52": FULL}, ("21:05:54", "21:10:52", 298), "21-05-52"),
    ({"21-00-52": FULL, "21-10-52": FULL}, ("21:05:52", "21:10:52", 300), "21-00-52"),
    ({"21-05-52": FULL, "21-10-52": FULL}, ("21:00:52", "21:05:52", 300), "21-05-52"),
    ({"21-00-52": FULL, "21-05-52": FULL, "21-10-52": (20_000_000, 100)}, ("21:12:32", "21:15:52", 200), "21-10-52"),
    ({"21-00-52": FULL, "21-05-52": (700_000_000, 40), "21-10-52": FULL}, ("21:06:32", "21:10:52", 260), "21-05-52"),
    ({"21-00-52": FULL, "21-05-52": (110_000, None), "21-10-52": FULL}, ("21:05:52", "21:10:52", 300), "21-05-52"),
    ({}, ("21:00:52", "21:15:52", 900), None),
], ids=["short-file", "missing-file", "missing-start", "truncated-tail", "short-audio", "interior-stub", "no-files"])
def test_a_live_window_with_missing_media_reports_but_allows_discover_and_reclaim(tmp_path, recordings, gap, file_time):
    from src.autoslice.manual_lane import auto_run

    task = tmp_path / "task"
    host = CoverageHost(recordings)
    report = run(tmp_path, host, dates=[DATE])
    days = dv.load_ledger(task)["days"]
    assert days[DATE]["status"] == (dv.COMPLETE if recordings else dv.NO_CONTENT)
    assert not report.failures and report.exit_code == 0
    row, = days[DATE]["recording_coverage"]["gaps"]
    start, end, seconds = gap
    assert (row["start"], row["end"], row["seconds"]) == (f"{DATE}T{start}.000+08:00", f"{DATE}T{end}.000+08:00", seconds)
    assert row["status"] == "OPEN"
    if file_time:
        assert f"22966160_20261109-{file_time}.flv" in " ".join(row["files"])
    for _ in range(2):
        assert any("录像缺口" in line and start in line and end in line for line in dv.ledger_lines(task))
    assert auto_run.recordings_released(task, days, {}, {}, now=0.0) == [DATE]
    assert bool(days[DATE]["built"]) == bool(host.asr_calls) == bool(recordings)
    assert not any("show_packets" in body for body in host.bodies.values())


def test_live_window_ignores_edge_shells_and_separates_two_broadcasts(tmp_path):
    host = CoverageHost({
        "21-00-49": (90_000, None), "21-00-52": FULL,
        "23-59-00": FULL, "23-59-05": (1_282_220, 2),
    }, windows=(("21-00-52", "21-05-52"), ("23-59-00", "23-59-05")))
    report = run(tmp_path, host, dates=[DATE])
    day = dv.load_ledger(tmp_path / "task")["days"][DATE]
    assert day["status"] == dv.COMPLETE and not report.failures
    assert day["recording_coverage"]["gaps"] == []
    assert [s["status"] for s in day["segments"]] == ["STUB_SKIPPED", "SELECTED", "SELECTED", "NO_SPEECH"]


def test_waiver_must_match_exact_interval_and_only_changes_gap_status(tmp_path):
    task = tmp_path / "task"
    host = CoverageHost({"21-00-52": FULL})
    run(tmp_path, host)
    waiver = dv.root_of(task) / DATE / "recording-gap-waivers.json"
    row, = dv.load_ledger(task)["days"][DATE]["recording_coverage"]["gaps"]
    waiver.write_text(json.dumps([{**row, "start": row["end"], "reason": "checked the alternate recorder"}]))
    run(tmp_path, host)
    assert "录像缺口" in "\n".join(dv.ledger_lines(task))
    waiver.write_text(json.dumps([{**row, "reason": "checked the alternate recorder"}]))
    assert not run(tmp_path, host).days
    day = dv.load_ledger(task)["days"][DATE]
    assert day["status"] == dv.COMPLETE
    assert day["recording_coverage"]["gaps"][0]["status"] == "WAIVED"
    assert "录像缺口" not in "\n".join(dv.ledger_lines(task))


@pytest.mark.parametrize("event_rc", [0, 1], ids=["empty", "unreadable"])
def test_missing_events_skip_only_edges_and_do_not_fail(tmp_path, event_rc):
    host = CoverageHost({"21-03-52": FULL, "21-10-52": (700_000_000, 100)}, windows=(), event_rc=event_rc)
    report = run(tmp_path, host)
    task = tmp_path / "task"
    assert report.days[0]["status"] == dv.COMPLETE and not report.failures
    row, = dv.load_ledger(task)["days"][DATE]["recording_coverage"]["gaps"]
    assert row["seconds"] == 120
    lines = "\n".join(dv.ledger_lines(task))
    assert "21:08:52" in lines and "开下播时间读不到，开头和尾段没查" in lines


def test_short_reconnect_or_offline_interval_is_not_reported(tmp_path):
    host = CoverageHost({"21-00-52": FULL, "21-07-51": FULL, "23-17-00": FULL}, windows=())
    run(tmp_path, host)
    assert dv.load_ledger(tmp_path / "task")["days"][DATE]["recording_coverage"]["gaps"] == []


def test_measured_audio_confirms_a_continuation_when_the_reconnect_files_write_clock_is_short(tmp_path):
    host = CoverageHost({"21-05-51": (700_000, 5), "21-05-52": (377632, 0.144), "21-35-55": FULL}, windows=())
    host.write_offsets = {"21-05-51": 0, "21-05-52": 0.28}
    run(tmp_path, host)
    row, = dv.load_ledger(tmp_path / "task")["days"][DATE]["recording_coverage"]["gaps"]
    assert row["seconds"] == 1802.856


def test_missing_audio_duration_cannot_turn_into_an_assumed_gap_or_hold_selection(tmp_path):
    host = CoverageHost({"21-00-52": (700_000_000, None), "21-10-52": FULL})
    report = run(tmp_path, host)
    task = tmp_path / "task"
    assert report.days[0]["status"] == dv.COMPLETE and not report.failures
    assert dv.load_ledger(task)["days"][DATE]["recording_coverage"]["gaps"] == []
    assert "未读到转写音频时长" in "\n".join(dv.ledger_lines(task))


def test_a_broadcast_with_no_media_directory_is_reported_from_the_stream_events(tmp_path):
    host = CoverageHost({}, has_dir=False)
    report = run(tmp_path, host)
    assert report.days[0]["status"] == dv.NO_CONTENT and report.exit_code == 0
    assert "900 秒" in "\n".join(dv.ledger_lines(tmp_path / "task"))


def test_a_day_in_the_ledger_is_not_taken_back_up_by_its_stream_events_when_a_listing_leaves_it_out(tmp_path):
    """the cloud drive's listing came back without the old days; their stream events took them for days with
    no recording, and 11-15 and 11-18 were reopened from the archive copies.  A day the ledger has is not such a day."""
    host = CoverageHost({"21-00-52": FULL}, windows=(("21-00-52", "21-05-52"),))
    assert run(tmp_path, host).days[0]["status"] == dv.COMPLETE
    assert dv.load_ledger(tmp_path / "task")["days"][DATE]["recording_coverage"]["gaps"] == []
    host.listing = "D\t2026-11-10\nD\t2026-11-11\nD\t2026-11-12"      # the day is missing from this listing
    host.bodies.clear()
    assert not run(tmp_path, host).days
    assert f"disc-inv-{DATE}" not in host.bodies


def test_a_late_recording_is_recalled_and_fills_a_gap_after_the_completed_day_was_reclaimed(tmp_path):
    task = tmp_path / "task"
    host = CoverageHost({"21-00-52": FULL, "21-10-52": FULL})
    assert run(tmp_path, host).days[0]["status"] == dv.COMPLETE
    dv.mark_recordings_reclaimed(task, DATE)
    host.recordings = {"21-05-52": FULL}                       # only the late file is visible now
    host.listing = "D\t2026-11-10\nD\t2026-11-11\nD\t2026-11-12"  # beyond the usual automatic window
    assert run(tmp_path, host).days[0]["status"] == dv.COMPLETE
    day = dv.load_ledger(task)["days"][DATE]
    assert day["segments"][0]["status"] == "SELECTED"
    row, = day["recording_coverage"]["gaps"]
    assert row["status"] == "FILLED" and row["seconds"] == 300
    assert host.asr_calls.count("22966160_20261109-21-05-52") == 1
    assert "录像缺口" not in "\n".join(dv.ledger_lines(task))
    assert not run(tmp_path, host, dates=[DATE]).failures
    assert dv.load_ledger(task)["days"][DATE]["recording_coverage"]["gaps"][0]["status"] == "FILLED"


def test_a_day_of_recordings_becomes_clip_states_and_a_ledger(tmp_path):
    host = Host()
    report = run(tmp_path, host, dates=[DATE])
    assert report.exit_code == 0 and not report.failures
    day = dv.load_ledger(tmp_path / "task")["days"][DATE]
    assert {s["name"][-8:]: s["status"] for s in day["segments"]} == {
        "21-00-51": "STUB_SKIPPED", "21-00-52": "SELECTED", "21-30-00": "SELECTED", "23-59-05": "NO_SPEECH"}
    assert day["status"] == dv.COMPLETE                     # a recording nobody speaks in is finished, not a failure
    assert sorted(day["selection"]["seated"]) == [      # four candidates, the day's three seats
        "semantictalk_2000_5000_11092100", "semantictalk_2000_5000_11092130", "semantictalk_5000_7000_11092100"]
    state = json.loads((tmp_path / "task/state/semantictalk_2000_5000_11092130.json").read_text())
    clip = state["clip"]
    assert (clip["source_name"], clip["start_ms"], clip["end_ms"], clip["start_cue"], clip["end_cue"]) == (
        "22966160_20261109-21-30-00.flv", 2000, 5000, 2, 4)
    assert clip["recording_date"] == DATE and clip["source_dir"] == ARCHIVE and clip["hook"] == "钩子"
    assert state["session"]["speaker_mode"] == "uniform_host" and not state["steps"]
    assert "已选片 2" in dv.ledger_lines(tmp_path / "task")[0] and "无人声 1" in dv.ledger_lines(tmp_path / "task")[0]


def test_running_again_recognises_nothing_twice_and_builds_nothing_twice(tmp_path):
    host = Host()
    run(tmp_path, host, dates=[DATE])
    states = sorted((tmp_path / "task/state").iterdir())
    stamps = [p.stat().st_mtime_ns for p in states]
    spoken = [s for s in host.asr_calls if not s.endswith("23-59-05")]
    report = run(tmp_path, host, dates=[DATE])
    assert [s for s in host.asr_calls if not s.endswith("23-59-05")] == spoken          # kept subtitles are not made again
    assert sorted((tmp_path / "task/state").iterdir()) == states and [p.stat().st_mtime_ns for p in states] == stamps
    assert report.days[0]["built"] == 3 and report.days[0]["seated"] == 0


def test_a_danmaku_burst_is_against_the_days_baseline_and_one_nobody_accounts_for_is_the_recordings_failure(tmp_path):
    """the channel's request: the baseline is the day's, over every recording of it; a burst neither
    in a candidate nor explained, asked about again, is the recording's failure -- named, not passed over -- and the others
    are seated as before.  Asking a third time would not change it, so it does not keep the day open: a PARTIAL day is
    never done, and its recordings would never be reclaimed (auto_run.recordings_released)."""
    quiet = "".join(f'<d p="{30 * b + 1},1,25,16777215,0,0,7,0">路过</d>' for b in range(12))
    xml = {"22966160_20261109-21-00-52": quiet,
           "22966160_20261109-21-30-00": quiet + "".join(f'<d p="{301 + i},1,25,16777215,0,0,7,0">哈哈哈{i}</d>' for i in range(7))}

    class Danmaku(Host):
        def __call__(self, name, body, remote):
            if name.startswith("disc-xml-"):
                segment = name.split("-", 2)[2]
                remote.files[f"{dm.layout().session_root(DATE)}/discover/{segment}/source.xml"] = f"<i>{xml.get(segment, '')}</i>".encode()
                return RemoteResult(0, "", "")
            return super().__call__(name, body, remote)

    report = run(tmp_path, Danmaku(), dates=[DATE])
    assert [(f["segment"][-8:], f["code"]) for f in report.failures] == [("21-30-00", ds.BURSTS_UNACCOUNTED)]
    assert "B1 300-330s (8)" in report.failures[0]["detail"]
    day = dv.load_ledger(tmp_path / "task")["days"][DATE]
    bursts = {s["name"][-8:]: s.get("bursts") for s in day["segments"] if s["status"] == "SELECTED"}
    assert bursts["21-00-52"] is None and [(b["id"], b["baseline"], b["disposition"]) for b in bursts["21-30-00"]] == [
        ("B1", 1.0, ds.BURST_UNANSWERED)]
    assert day["status"] == dv.COMPLETE and len(day["built"]) == 3        # the day's three seats
    assert any("21-30-00 弹幕突发区没交代 B1" in line for line in dv.ledger_lines(tmp_path / "task"))


def test_a_days_bursts_are_reported_as_a_funnel_and_the_shadow_counts_are_written_down(tmp_path):
    """The ledger says, per burst, how far it got, and what the burst points changed; the two shadow counts' bursts are
    written next to the recording's (recorded only: the model is not told of them, the seating does not see them)."""
    quiet = "".join(f'<d p="{30 * b + 1},1,25,16777215,0,0,7,0">路过</d>' for b in range(12))
    xml = {"22966160_20261109-21-00-52": quiet,
           "22966160_20261109-21-30-00": quiet + "".join(f'<d p="{2 + i},1,25,16777215,0,0,{100 + i},0">哈哈哈{i}</d>' for i in range(7))}

    class Danmaku(Host):
        def __call__(self, name, body, remote):
            if name.startswith("disc-xml-"):
                segment = name.split("-", 2)[2]
                remote.files[f"{dm.layout().session_root(DATE)}/discover/{segment}/source.xml"] = f"<i>{xml.get(segment, '')}</i>".encode()
                return RemoteResult(0, "", "")
            return super().__call__(name, body, remote)

    report = run(tmp_path, Danmaku(), dates=[DATE])
    assert not report.failures
    day = dv.load_ledger(tmp_path / "task")["days"][DATE]
    assert [(r["segment"][-8:], r["id"], r["stage"], r["cid"]) for r in day["selection"]["bursts"]] == [
        ("21-30-00", "B1", ds.BURST_MADE, "semantictalk_2000_5000_11092130")]
    assert day["selection"]["burst_swaps"] == {"in": [], "out": []}          # no draws asset here: no burst points
    shadows = {s["name"][-8:]: s.get("shadow_bursts") for s in day["segments"] if s["status"] == "SELECTED"}
    assert shadows["21-00-52"] == {"users": [], "laughs": []}
    assert [(k, b["start_ms"], b["count"], b["main"], b["candidate_id"]) for k, found in shadows["21-30-00"].items() for b in found] == [
        ("users", 0, 8, True, "semantictalk_2000_5000"), ("laughs", 0, 7, True, "semantictalk_2000_5000")]
    lines = dv.ledger_lines(tmp_path / "task")
    assert "    弹幕突发区 1：模型不选 0、没交代 0；提名 1 → 过门 1 → 入座 1 → 成片 1" in lines
    assert any(line.strip().startswith("22966160_20261109-21-30-00 B1 00:00 8 条 成片") for line in lines)
    assert "    必切：不占席 0 条，占席 0 条；主人标记 0 条" in lines
    assert "    突发区加分换座：没有（不加也是这几席）" in lines and "    影子（只记下）：数人多出 0 个，数笑多出 0 个" in lines


def test_a_burst_whose_second_question_fails_keeps_the_recordings_candidates_and_the_day_open(tmp_path):
    """The second question about a burst comes after the recall has its candidates: when the model does not answer it, the
    recording's candidates are seated as before and only the burst waits -- the day stays PARTIAL and the next round asks
    it again; answered then (here: still silent), the day is done."""
    from src.autoslice.llm_client import LlmCallError

    quiet = "".join(f'<d p="{30 * b + 1},1,25,16777215,0,0,7,0">路过</d>' for b in range(12))
    xml = {"22966160_20261109-21-00-52": quiet,
           "22966160_20261109-21-30-00": quiet + "".join(f'<d p="{91 + i},1,25,16777215,0,0,7,0">哈哈哈{i}</d>' for i in range(7))}

    class Danmaku(Host):
        def __call__(self, name, body, remote):
            if name.startswith("disc-xml-"):
                segment = name.split("-", 2)[2]
                remote.files[f"{dm.layout().session_root(DATE)}/discover/{segment}/source.xml"] = f"<i>{xml.get(segment, '')}</i>".encode()
                return RemoteResult(0, "", "")
            return super().__call__(name, body, remote)

    down = [True]

    def asking(cues, *, llm_call, max_candidates, danmaku_hints, danmaku_xml):
        if danmaku_hints and max_candidates == 3 and down[0]:          # the second question, while the model is down
            raise LlmCallError("semantic recall completion has no candidates array")
        return selector(cues, llm_call=llm_call, max_candidates=max_candidates, danmaku_hints=danmaku_hints, danmaku_xml=danmaku_xml)

    adapters = Adapters(remote=FakeRemote(on_script=Danmaku()), cpa=None, danmaku=FakeDanmaku())
    report = dv.discover(task=tmp_path / "task", adapters=adapters, selector=asking, dates=[DATE])
    assert [(f["segment"][-8:], f["code"]) for f in report.failures] == [("21-30-00", ds.BURST_REASK_FAILED)]
    day = dv.load_ledger(tmp_path / "task")["days"][DATE]
    assert day["status"] == dv.PARTIAL and len(day["built"]) == 3          # the day's three seats were taken from both recordings' candidates
    down[0] = False
    report = dv.discover(task=tmp_path / "task", adapters=adapters, selector=asking, dates=[DATE])
    assert [(f["segment"][-8:], f["code"]) for f in report.failures] == [("21-30-00", ds.BURSTS_UNACCOUNTED)]
    assert dv.load_ledger(tmp_path / "task")["days"][DATE]["status"] == dv.COMPLETE


def test_a_failed_recording_leaves_the_day_partial_and_the_others_go_on(tmp_path):
    host = Host()
    host.failing.add("22966160_20261109-21-30-00")
    report = run(tmp_path, host, dates=[DATE])
    assert report.exit_code == 0 and [f["code"] for f in report.failures] == ["ASR_MISSING_SOURCE"]
    day = dv.load_ledger(tmp_path / "task")["days"][DATE]
    assert day["status"] == dv.PARTIAL and len(day["built"]) == 2
    host.failing.clear()
    assert run(tmp_path, host, dates=[DATE]).days[0]["status"] == dv.COMPLETE and len(list((tmp_path / "task/state").iterdir())) == 3


def test_a_room_never_recorded_is_said_and_a_wrong_recordings_root_stops(tmp_path):
    never = Host()
    never.listing = "NO_ROOM_DIR"                           # the root is there, the room has no directory yet
    report = run(tmp_path, never)
    assert [d["reason"] for d in report.deferred] == ["NO_RECORDINGS_YET"] and "does not exist yet" in report.deferred[0]["detail"]
    assert not report.days and not report.failures
    wrong = Host()
    wrong.listing = "NO_ARCHIVE_ROOT"                       # a mistyped archive_root must not look like a quiet room
    with pytest.raises(dv.DiscoverError, match="ARCHIVE_ROOT_MISSING"):
        run(tmp_path, wrong)


def test_without_a_date_a_day_that_may_still_be_recording_is_left_alone(tmp_path):
    recording = Host(now=1_000_000_600.0, written=1_000_000_000.0)       # last written ten minutes ago
    report = run(tmp_path, recording)
    assert report.deferred == [{"date": DATE, "reason": "RECORDING_MAY_BE_IN_PROGRESS"}] and not report.days
    report = run(tmp_path, Host())                                       # long finished: taken up without being named
    assert [d["date"] for d in report.days] == [DATE] and report.days[0]["status"] == dv.COMPLETE      # not the earlier day
    assert not run(tmp_path, Host()).days                                # and a finished day is not looked at again


def test_a_named_day_takes_its_finished_recordings_and_leaves_the_one_still_being_written(tmp_path):
    # goldfish 4: with --date, discover read the recorder's growing last file; it now waits for it
    last = sorted(SEGMENTS)[-1]
    def seg(name, mtime):
        return dm.Segment(date=DATE, path=f"{ARCHIVE}/{name}.flv", size=10**9, mtime=str(mtime),
                          xml_size=10, xml_mtime=str(mtime), stub=False)

    inv = dm.DayInventory(date=DATE, now=1000.0, exists=True, segments=(seg("a", 100), seg(last, 990)))
    kept, held = inv.finished(5)
    assert [s.name for s in kept.segments] == ["a"] and [s.name for s in held] == [last]
    assert inv.finished(5)[0] is not inv and dm.DayInventory(date=DATE, now=2000.0, exists=True, segments=inv.segments).finished(5)[1] == ()
    recording = Host(now=1_000_000_600.0, written=1_000_000_000.0)       # last written ten minutes ago
    report = run(tmp_path, recording, dates=[DATE])
    assert {"date": DATE, "segment": last, "reason": "RECORDING_MAY_BE_IN_PROGRESS"} in report.deferred
    paths = [s["path"] for s in dv.load_ledger(tmp_path / "task")["days"][DATE]["segments"]]
    assert report.days and paths and not any(p.endswith(f"{last}.flv") for p in paths)

    # goldfish 5: the recorder's next file went into the next calendar directory.  It is the same broadcast day (U429:
    # started before 04:00), so the file before it is closed and it is the one that may still be growing
    after = f"{dm.archive_dir('2026-11-10')}/22966160_20261110-00-00-03"
    recording.extra = f"F\t{after}.flv\t700000000\t{recording.written}\n"
    deferred = [d.get("segment") for d in run(tmp_path, recording, dates=[DATE]).deferred]
    assert last not in deferred and "22966160_20261110-00-00-03" in deferred
    assert run(tmp_path / "a", Host(now=1_000_000_600.0, written=1_000_000_000.0)).deferred and not run(tmp_path / "b", recording).days
    recording.extra += f"F\t{dm.archive_dir('2026-11-10')}/22966160_20261110-20-00-00.flv\t700000000\t{recording.written}\n"
    assert run(tmp_path / "c", recording).days                         # the next broadcast day's stream began: this one is over


def test_a_day_whose_danmaku_came_before_its_recordings_waits_for_them_and_a_late_recording_reopens_it(tmp_path):
    shell = [next(iter(SEGMENTS))]                                       # only the empty shell has arrived; the danmaku of all four has
    hours = 3600.0
    written = dm.started_at("22966160_20261109-23-59-05")
    report = run(tmp_path, Host(now=written + 5 * hours, written=written, arrived=shell))
    assert report.deferred == [{"date": DATE, "reason": "RECORDING_MAY_BE_IN_PROGRESS"}] and not report.days
    report = run(tmp_path, Host(now=written + 30 * hours, written=written, arrived=shell))
    assert [d["status"] for d in report.days] == [dv.NO_CONTENT]
    assert not report.failures and "录像缺口" in "\n".join(dv.ledger_lines(tmp_path / "task"))
    assert not run(tmp_path, Host(now=written + 31 * hours, written=written, arrived=shell)).days
    report = run(tmp_path, Host(now=written + 32 * hours, written=written))            # they came after all
    assert [d["status"] for d in report.days] == [dv.COMPLETE] and len(list((tmp_path / "task/state").iterdir())) == 3



def test_a_finished_day_whose_recordings_were_reclaimed_is_not_rediscovered(tmp_path):
    # deleting 11-15/11-16's videos after their clips went out made them look changed: rediscovered as NO_CONTENT
    shell = [next(iter(SEGMENTS))]
    assert [d["status"] for d in run(tmp_path, Host()).days] == [dv.COMPLETE]
    assert run(tmp_path, Host(arrived=shell)).days                     # unmarked, fewer recordings reopen the day
    assert [d["status"] for d in run(tmp_path, Host()).days] == [dv.COMPLETE]
    dv.mark_recordings_reclaimed(tmp_path / "task", DATE)
    assert not run(tmp_path, Host(arrived=shell)).days
    assert dv.load_ledger(tmp_path / "task")["days"][DATE]["status"] == dv.COMPLETE


def test_without_a_recorder_host_nothing_is_fetched_and_copy_keeps_the_main_retention(tmp_path):
    # the channel's request
    assert not dm.layout().recordings_direct_host and "N100" not in dm.layout().danmaku_host
    topology = json.loads(layout_module.TOPOLOGY_FILE.read_text(encoding="utf-8"))
    assert dm.archive_room() == dm.layout().archive_room_dir   # the media host's own archive, not the recorder's
    unpinned = {k: v for k, v in os.environ.items() if k != "MANUAL_LANE_ARCHIVE_ROOT"}      # the suite pins it to a fixture directory
    assert layout_module.load_layout(unpinned).archive_room_dir == f"{topology['archive_root']}/{dm.layout().room_id}"
    host = Host()
    run(tmp_path, host)
    copy = host.bodies["disc-direct-copy"]
    assert "rsync" not in copy and "DIRECT_COPY_OK" in copy and not re.search(r"\b(rm|rmdir|unlink|find|-delete)\b", copy)     # it only copies


def test_the_recorders_own_copy_is_fetched_first_and_read_before_the_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, "layout", lambda real=dm.layout(): dataclasses.replace(real, recordings_direct_host="recorder"))
    host = Host()
    report = run(tmp_path, host)
    assert [d["status"] for d in report.days] == [dv.COMPLETE] and not report.failures
    direct = dm.direct_room()
    copy, listing, days = host.bodies["disc-direct-copy"], host.bodies[f"disc-inv-{DATE}"], host.bodies["disc-dates"]
    assert "rsync -a --partial" in copy and f"{dm.layout().recordings_direct_host}:{dm.layout().room_id}/" in copy
    assert copy.index('!= host ]; then continue') < copy.index("rsync -a --partial") < copy.index('echo host > "$mark"')   # one source a day
    assert direct in listing and dm.archive_room() in listing and DATE in listing
    common, late = list(SEGMENTS)[1:3]
    host.extra = (f"F\t{direct}/{DATE}/{common}.flv\t700000001\t{host.written}\n"
                  f"F\t{direct}/{DATE}/{common}.xml\t10\t{host.written}\n")
    segments = {s.name: s for s in dm.inventory(FakeRemote(on_script=host), DATE).segments}
    assert segments[common].path.startswith(direct) and segments[late].path.startswith(ARCHIVE)
    assert direct in days and dm.archive_room() in days                                             # days of either place count
    assert DATE not in copy.split("for skip in", 1)[1].split(";", 1)[0]       # the first round: the day is not completed yet
    again = Host()
    assert not run(tmp_path, again).days                                       # completed: not looked at again ...
    assert DATE in again.bodies["disc-direct-copy"].split("for skip in", 1)[1].split(";", 1)[0]     # ... and not copied again
    assert dm.rules("discover")["auto_not_before"] in again.bodies["disc-direct-copy"]            # nor a day made by hand


def test_a_day_is_the_same_wherever_its_recordings_are_read_from():
    seg = dm.Segment(date=DATE, path="/direct/room/2026-11-09/a_20261109-21-00-52.flv", size=700, mtime="5.0",
                     xml_size=None, xml_mtime=None, stub=False)
    inv = dm.DayInventory(date=DATE, now=10.0, exists=True, segments=(seg,))
    assert inv.same_recordings([{"path": "/archive/room/2026-11-09/a_20261109-21-00-52.flv", "size": 700, "mtime": "9.0"}])
    assert inv.same_recordings([
        {"path": "/archive/room/2026-11-09/a_20261109-21-00-51.flv", "size": 90000, "mtime": "1.0", "stub": True},
        {"path": "/archive/room/2026-11-09/a_20261109-21-00-52.flv", "size": 700, "mtime": "9.0"},
    ])
    assert not inv.same_recordings([{"path": "/archive/room/2026-11-09/a_20261109-21-00-52.flv", "size": 701, "mtime": "5.0"}])
    assert not inv.same_recordings([])


def test_a_failed_copy_is_said_and_the_archive_is_still_read(tmp_path):
    host = Host()
    host.copy_rc = 22
    report = run(tmp_path, host)
    assert [d["status"] for d in report.days] == [dv.COMPLETE]
    assert [f["code"] for f in report.failures] == ["DIRECT_COPY_FAILED"] and report.exit_code == 0


# ----- a clip's cue numbers, milliseconds and subtitle file are one stretch (12-19: two clips stopped for good at step 1) ------
# The selector numbers a card's window by position in the cues of its own call; a recall over the lines around a clue is given
# a slice, so the positions are not the subtitle file's numbers.  Cue k of these files spans (k-1)*4 .. k*4 seconds.
SOURCE = {"name": "22966160_20261216-12-30-19", "path": f"{ARCHIVE}/22966160_20261216-12-30-19.flv"}


def _window_candidate(first, last, *, card_first, card_last, cid="semantictalk_x"):
    """What a recall over a slice hands back: the cues `first..last` of the file, and a card that counts them from the slice's start."""
    cues = [types.SimpleNamespace(cue_id=str(n), text=f"句子{n}") for n in range(first, last + 1)]
    found = types.SimpleNamespace(anchor=types.SimpleNamespace(candidate_id=cid), content_type_hint="talk", cues=cues,
                                  boundary=types.SimpleNamespace(resolved_start_ms=(first - 1) * 4000, resolved_end_ms=last * 4000,
                                                                 start_boundary_score=0.9))
    return found, {"hooks": {cid: "钩"}, "scorecards": {cid: dict(card(3), start_cue=card_first, end_cue=card_last)}}


def _session():
    from src.autoslice.manual_lane.config import SessionConfig

    return SessionConfig(recording_date=DATE, speaker_mode="uniform_host", enablement_evidence=None,
                         participants=(("李豆沙",),), own_uploader_mids=(1,))


def _clip_of(tmp_path, entry):
    from fakes import srt
    from src.autoslice.manual_lane.clip_init import clip_from_entry

    bcut = tmp_path / "bcut.srt"
    bcut.write_text(srt(700, step=4.0), encoding="utf-8")
    selection = tmp_path / "entries" / f"{entry['cid']}.json"
    selection.parent.mkdir(exist_ok=True)
    selection.write_text(json.dumps({"input_pool": [entry]}), encoding="utf-8")
    return clip_from_entry(entry, cid=entry["cid"], recording_date=DATE, bcut_srt=bcut, bcut_source_zero_ms=0, remote_root=None,
                           source_dir=None, selection_file=selection)


@pytest.mark.parametrize("first, last, card_first, card_last", [
    (276, 360, 21, 105),      # 12-16 22966160_20261216-12-30-19: the slice began at cue 256
    (450, 486, 71, 107),      # 12-08 22966160_20261208-12-00-14: it began at cue 380
    (413, 452, 3, 40),        # a slice that began at cue 411: not looked at when the rule was made
    (60, 90, 60, 90),         # a call over the whole recording: positions are the numbers
])
def test_a_candidate_from_a_slice_recall_is_numbered_by_the_subtitle_file(tmp_path, first, last, card_first, card_last):
    from src.autoslice.manual_lane import clip_init

    found, diagnostics = _window_candidate(first, last, card_first=card_first, card_last=card_last)
    entry = ds._entry(found, SOURCE, diagnostics)
    assert (entry["selection_scorecard"]["start_cue"], entry["selection_scorecard"]["end_cue"]) == (first, last)
    clip = _clip_of(tmp_path, entry)
    assert (clip["start_cue"], clip["end_cue"], clip["proposal"]) == (first, last, {"start_cue": first, "end_cue": last})
    assert clip_init.cue_window_problem(clip) == ""
    assert clip_init.create_clip_state(tmp_path / "task", clip, _session()).path.is_file()      # the one way in lets it through
    stale = {**entry, "selection_scorecard": dict(entry["selection_scorecard"], start_cue=card_first, end_cue=card_last)}
    assert clip_init.entry_cues(stale) == (first, last)           # an entry kept from before reads the same: cue_ids say it


def test_a_card_older_than_the_audience_payoff_extension_does_not_end_the_clip_early(tmp_path):
    from src.autoslice.manual_lane import clip_init

    found, diagnostics = _window_candidate(100, 140, card_first=1, card_last=30)       # the card was made for cues 100..129
    entry = ds._entry(found, SOURCE, diagnostics)
    clip = _clip_of(tmp_path, entry)
    assert (clip["start_cue"], clip["end_cue"]) == (100, 140)
    assert clip_init.create_clip_state(tmp_path / "task", clip, _session()).path.is_file()


def test_a_clip_whose_numbers_are_not_its_milliseconds_gets_no_state(tmp_path):
    from src.autoslice.manual_lane import clip_init
    from src.autoslice.manual_lane.state import StateError

    # the shape that made the two stuck clips: no cue_ids to say otherwise, the card's positions taken for numbers
    entry = {"cid": "c", "start_ms": 1_080_000, "end_ms": 1_440_000, "source": SOURCE,
             "selection_scorecard": {"start_cue": 21, "end_cue": 105}}
    clip = _clip_of(tmp_path, entry)
    with pytest.raises(StateError, match=r"CUE_WINDOW_MISMATCH.*start_cue 21 .* 80\.0-84\.0s but start_ms is 1080\.0s"):
        clip_init.create_clip_state(tmp_path / "task", clip, _session())
    assert not (tmp_path / "task" / "state" / "c.json").exists()
    assert "end_cue 9999 is not a cue" in clip_init.cue_window_problem({**clip, "start_cue": 271, "end_cue": 9999})
    assert clip_init.cue_window_problem({**clip, "start_cue": 271, "end_cue": 360}) == ""      # cue 271 spans 1080..1084 s


def _stuck_clip(tmp_path, *, boundary="STOPPED"):
    """A state as the two stuck clips were: the card's positions as numbers, the entry file holding the subtitle file's."""
    found, diagnostics = _window_candidate(276, 360, card_first=21, card_last=105, cid="semantictalk_x_12161230")
    entry = ds._entry(found, SOURCE, diagnostics)
    entry["selection_scorecard"].update(start_cue=21, end_cue=105)          # as the entry file was written then
    good = _clip_of(tmp_path, entry)
    task = tmp_path / "task"
    state = ClipState.create(task / "state" / "semantictalk_x_12161230.json", session={},
                             clip={**good, "start_cue": 21, "end_cue": 105, "proposal": {"start_cue": 21, "end_cue": 105}})
    state.data["steps"]["boundary"] = {"status": boundary, "reason": "BOUNDARY_NOT_ACCEPTED"}
    state.save()
    return task, state


def test_realign_gives_a_stuck_clip_the_numbers_of_its_entry_and_only_once(tmp_path, capsys):
    from src.autoslice.manual_lane import cli, clip_init

    task, state = _stuck_clip(tmp_path)
    assert clip_init.cue_window_problem(state.data["clip"]) != ""
    assert cli.main(["realign-cues", "--task-dir", str(task), "--cid", "semantictalk_x_12161230"]) == 0
    assert json.loads(capsys.readouterr().out) == {"cid": "semantictalk_x_12161230", "start_cue": {"was": 21, "now": 276},
                                                  "end_cue": {"was": 105, "now": 360}}
    clip = ClipState.load(task / "state" / "semantictalk_x_12161230.json").data["clip"]
    assert (clip["start_cue"], clip["end_cue"], clip["proposal"]) == (276, 360, {"start_cue": 276, "end_cue": 360})
    assert clip_init.cue_window_problem(clip) == ""
    assert cli.main(["realign-cues", "--task-dir", str(task), "--cid", "semantictalk_x_12161230"]) == 0     # nothing left to change
    assert json.loads(capsys.readouterr().out)["start_cue"] == {"was": 276, "now": 276}


def test_realign_leaves_a_clip_alone_whose_boundary_step_has_passed_or_whose_entry_does_not_fit(tmp_path):
    from src.autoslice.manual_lane import clip_init
    from src.autoslice.manual_lane.state import StateError

    task, state = _stuck_clip(tmp_path, boundary="DONE")
    with pytest.raises(StateError, match="boundary step is done"):
        clip_init.realign_clip_cues(state)
    state.data["steps"]["boundary"]["status"] = "STOPPED"
    state.data["clip"]["start_ms"] = 5_000_000                       # the milliseconds are the wrong ones: no numbers can fit them
    with pytest.raises(StateError, match="CUE_WINDOW_MISMATCH"):
        clip_init.realign_clip_cues(state)
    assert (state.data["clip"]["start_cue"], state.data["clip"]["end_cue"]) == (21, 105)



# ----- the same recording read from another place is the same recording (12-09: four recordings re-read from 115 after their local copies went) -----

NO_SPEECH_STEM = "22966160_20261109-23-59-05"          # recognised every round: nobody speaks in it, so nothing of it is kept
SPOKEN = [s for s in SEGMENTS if not s.endswith(("21-00-51", "23-59-05"))]
THERE = "/115/room/2026-11-09"


class MovedHost(Host):
    """`Host` whose recordings can be listed from another directory, with another modification time, other sizes and without their XML,
    and which notes every script it is asked to run."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.place, self.xml_listed, self.names, self.sizes = ARCHIVE, True, [], {}

    def __call__(self, name, body, remote):
        self.names.append(name)
        if not name.startswith("disc-inv-"):
            return super().__call__(name, body, remote)
        rows = "".join(f"F\t{self.place}/{seg}.flv\t{self.sizes.get(seg, size)}\t{self.written}\n"
                       + (f"F\t{self.place}/{seg}.xml\t7\t{self.written}\n" if self.xml_listed else "") for seg, size in SEGMENTS.items())
        return RemoteResult(0, f"NOW {self.now}\nDIR\t{DATE}\n{rows}", "")


def _again(tmp_path, host):
    """A named round on `host`: what it asked the host to prepare (audio, recognition, XML) and how often the selection ran."""
    first, selections = len(host.names), []

    def counting(cues, **kw):
        selections.append(cues)
        return selector(cues, **kw)
    adapters = Adapters(remote=FakeRemote(on_script=host), cpa=None, danmaku=FakeDanmaku())
    dv.discover(task=tmp_path / "task", adapters=adapters, selector=counting, dates=[DATE])
    asked = [n for n in host.names[first:] if n.startswith(("disc-audio-", "disc-asr-", "disc-xml-")) and not n.endswith(NO_SPEECH_STEM)]
    return asked, len(selections)


def _kept(tmp_path, stem, name):
    return json.loads((tmp_path / "task" / "discover" / DATE / stem / name).read_text())


def test_one_definition_of_the_same_recording():
    def seg(path, size=700, mtime="5.0"):
        return dm.Segment(date=DATE, path=path, size=size, mtime=mtime, xml_size=None, xml_mtime=None, stub=False)
    seen = {"path": f"{ARCHIVE}/a_20261109-21-00-52.flv", "size": 700, "mtime": "5.0"}
    assert seg(seen["path"]).same_as(seen)
    assert seg("/115/a_20261109-21-00-52.flv", mtime="9.0").same_as(seen)           # another place: its modification time is not this file's
    assert not seg(seen["path"], mtime="9.0").same_as(seen)                          # the same place, written again
    assert not seg(seen["path"], size=701).same_as(seen) and not seg("/115/a_20261109-21-00-53.flv").same_as(seen)


@pytest.mark.parametrize("back", [False, True], ids=["archive-then-115", "and-back-again"])
def test_a_recording_read_from_another_place_is_neither_heard_nor_selected_again(tmp_path, back):
    host = MovedHost()
    run(tmp_path, host, dates=[DATE])
    before = {s: (_kept(tmp_path, s, "prepared.json"), _kept(tmp_path, s, "recall.json")) for s in SPOKEN}
    ledger = dv.load_ledger(tmp_path / "task")["days"][DATE]
    for place, written in [(THERE, 1_000_000_500.0), *([(ARCHIVE, 1_000_000_900.0)] if back else [])]:
        host.place, host.written = place, written
        assert _again(tmp_path, host) == ([], 0)                                      # nothing copied, heard or asked of a model
        for stem, (prepared, recall) in before.items():
            now, kept = _kept(tmp_path, stem, "prepared.json"), _kept(tmp_path, stem, "recall.json")
            assert (now["path"], now["mtime"]) == (f"{place}/{stem}.flv", str(written))      # what is read from the audio later is where it is now
            assert now["source_fp"] == prepared["source_fp"] == dm._fingerprint(f"{ARCHIVE}/{stem}.flv", prepared["size"], "1000000000.0")
            assert now["srt_sha256"] == prepared["srt_sha256"] and now["xml"] == prepared["xml"]
            assert kept["inputs"] == recall["inputs"] and kept["source"]["path"] == f"{place}/{stem}.flv"
            assert {e["source"]["path"] for e in kept["input_pool"]} == {kept["source"]["path"]}       # the candidates point where it is now
            assert [e["candidate_id"] for e in kept["input_pool"]] == [e["candidate_id"] for e in recall["input_pool"]]
        day = dv.load_ledger(tmp_path / "task")["days"][DATE]
        assert [s["source_fp"] for s in day["segments"] if s["name"] in SPOKEN] == [s["source_fp"] for s in ledger["segments"] if s["name"] in SPOKEN]
        assert [s["path"] for s in day["segments"] if s["name"] in SPOKEN] == [f"{place}/{s}.flv" for s in SPOKEN]


def test_a_recording_written_again_in_its_place_is_made_again(tmp_path):
    host = MovedHost()
    run(tmp_path, host, dates=[DATE])
    stem = "22966160_20261109-21-30-00"
    host.sizes = {stem: 600_000_001}                       # the same name and place, other bytes
    assert _again(tmp_path, host) == ([f"disc-audio-{stem}", f"disc-asr-{stem}"], 1)
    host.written = 1_000_000_500.0                         # all written again: the place is the same, the modification time is not
    asked, selections = _again(tmp_path, host)
    assert {n.split("-", 2)[2] for n in asked} == set(SPOKEN) and selections == 2


def test_a_place_without_the_xml_does_not_take_the_danmaku_away_but_a_recording_that_never_had_one_has_none(tmp_path):
    host = MovedHost()
    run(tmp_path, host, dates=[DATE])
    xml = tmp_path / "task" / "discover" / DATE / SPOKEN[1] / "source.xml"
    fetched = xml.read_bytes()
    host.place, host.written, host.xml_listed = THERE, 1_000_000_500.0, False        # 115 does not list the XML (yet)
    for _ in range(2):                                     # nor the next time: it is still not lost
        assert _again(tmp_path, host) == ([], 0) and xml.read_bytes() == fetched
        assert _kept(tmp_path, SPOKEN[1], "prepared.json")["xml"]["exists"] is True
    host.xml_listed = True                                 # listed at the new place after all: read from there, the same bytes, so nothing is selected again
    asked, selections = _again(tmp_path, host)
    assert sorted(asked) == sorted(f"disc-xml-{s}" for s in SPOKEN) and selections == 0 and xml.read_bytes() == fetched
    never = MovedHost()
    never.xml_listed = False
    run(tmp_path / "never", never, dates=[DATE])
    assert not list((tmp_path / "never" / "task" / "discover" / DATE).glob("*/source.xml"))
    assert all(_kept(tmp_path / "never", s, "prepared.json")["xml"]["exists"] is False for s in SPOKEN)


def test_records_written_before_this_change_are_taken_as_they_are(tmp_path):
    """prepared.json and recall.json keep their shape and the fingerprint keeps its definition (path, size, modification time of the place it was
    first read from): a record the earlier code made is what is read here, and it is reused from another place with its fingerprint kept."""
    host = MovedHost()
    run(tmp_path, host, dates=[DATE])
    for stem in SPOKEN:
        doc = _kept(tmp_path, stem, "prepared.json")
        assert set(doc) == {"schema", "date", "segment", "path", "size", "mtime", "source_fp", "directory", "remote_dir", "xml", "xml_fp", "srt_sha256"}
        assert doc["source_fp"] == dm._fingerprint(doc["path"], doc["size"], doc["mtime"])
        assert doc["xml_fp"] == dm._fingerprint(doc["path"].replace(".flv", ".xml"), 7, doc["mtime"])
    host.place, host.written = THERE, 1_000_000_500.0
    assert _again(tmp_path, host) == ([], 0)
