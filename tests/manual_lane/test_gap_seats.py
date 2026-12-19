"""An OPEN recording gap gets someone who acts on it; a clip that will never be published gives its day's seat back.

Witness (12-05, A-CONCLUSION-gap1205): 66 minutes of the stream were missing and the ledger listed the gap OPEN for a day and a half
with nobody reading it; clips beside the gap were run again every round; five seats of the day were held by clips that would never
be published (1540 kept back for good, 537130 and 751430 covered by other uploaders' clips, 0_290910, 842750), so the day made fewer
clips than its cap.  Each guard fails on the base commit 9295e6b00 for the behaviour it names."""
import json
import subprocess
import types

import pytest
from fakes import FakeDanmaku, FakeRemote
from test_auto_round import clip, round_, stop
from test_discover import ARCHIVE, DATE, Host, card

from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane import discover as dv
from src.autoslice.manual_lane import discover_select as ds
from src.autoslice.manual_lane import terminal
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.state import ClipState

@pytest.fixture(autouse=True)
def _no_core_draws(monkeypatch):
    """As test_discover: these tests are about the seats; the core-draw labels have their own tests."""
    monkeypatch.setattr(ds.core_draws, "load", lambda: None)


GAP_DAY = "2026-12-05"
SOURCE = "22966160_20261205-21-38-05"
START, END = "2026-12-05T21:40:37.568+08:00", "2026-12-05T22:00:07.000+08:00"


def gap(status="OPEN"):
    return {"start": START, "end": END, "seconds": 1169.432, "status": status, "waived_reason": None,
            "files": [f"/rec/{SOURCE}.flv", "/rec/22966160_20261205-22-00-07.flv"]}


def days(*gaps):
    return {GAP_DAY: {"recording_coverage": {"gaps": list(gaps)}}}


# ----- part 1: the gap reaches the admin ------------------------------------------------------------------------------

def test_an_open_gap_is_posted_once_across_rounds_reminded_after_the_period_and_closed_when_it_is_no_longer_open(tmp_path):
    from src.autoslice.manual_lane import gap_alert as ga

    posted = []

    def inbox(argv):
        posted.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    state = tmp_path / "state.json"
    first = ga.post_due(days(gap()), state, project="vtuber", now=1000.0, run=inbox)
    second = ga.post_due(days(gap()), state, project="vtuber", now=1000.0 + 1800, run=inbox)       # the next round, half an hour later
    assert first == {"opened": ["recording-gap-2026-12-05-214037"], "reminded": [], "closed": []}
    assert second == {"opened": [], "reminded": [], "closed": []} and len(posted) == 1
    argv = posted[0]
    assert argv[:2] == ["admin-inbox", "escalate"] and argv[argv.index("--to") + 1] == "upstream"
    summary = next(a for a in argv if a.startswith("--summary=")).removeprefix("--summary=")
    assert START in summary and END in summary and str(tmp_path / "recording-gap-2026-12-05-214037.json") in summary
    event = json.loads((tmp_path / "recording-gap-2026-12-05-214037.json").read_text())
    assert (event["start"], event["end"], event["files"]) == (START, END, gap()["files"]) and "回放" in event["official_replay"]
    again = ga.post_due(days(gap()), state, project="vtuber", now=1000.0 + ga.REMIND_AFTER_S, run=inbox)
    assert again["reminded"] == ["recording-gap-2026-12-05-214037"] and len(posted) == 3           # the same task: one event, renewed
    assert [p[1] for p in posted[1:]] == ["handover", "escalate"] and "--quiet-done" in posted[1]  # closed quietly, then opened again
    assert {p[p.index("--task") + 1] for p in posted} == {"recording-gap-2026-12-05-214037"}
    closed = ga.post_due(days(gap("FILLED")), state, project="vtuber", now=1000.0 + ga.REMIND_AFTER_S + 60, run=inbox)
    assert closed["closed"] == ["recording-gap-2026-12-05-214037"] and posted[3][1] == "handover" and "--quiet-done" in posted[3]
    assert ga.post_due(days(gap("FILLED")), state, project="vtuber", now=9e9, run=inbox) == {"opened": [], "reminded": [], "closed": []}


def test_a_waived_gap_is_not_posted_and_a_refused_post_is_tried_again_next_time(tmp_path):
    from src.autoslice.manual_lane import gap_alert as ga

    posted = []
    assert ga.post_due(days(gap("WAIVED")), tmp_path / "s.json", project="p", now=1.0, run=lambda a: posted.append(a)) == {
        "opened": [], "reminded": [], "closed": []} and not posted
    refuse = lambda argv: subprocess.CompletedProcess(argv, 2, "", "no inbox")
    with pytest.raises(OSError, match="admin-inbox escalate failed"):
        ga.post_due(days(gap()), tmp_path / "s.json", project="p", now=1.0, run=refuse)
    ok = lambda argv: subprocess.CompletedProcess(argv, 0, "", "")
    assert ga.post_due(days(gap()), tmp_path / "s.json", project="p", now=2.0, run=ok)["opened"]


# ----- part 2: a clip that needs the gap waits, it does not spin -------------------------------------------------------------

def _gap_task(tmp_path, status):
    task = tmp_path / "task"
    (task / "discover").mkdir(parents=True, exist_ok=True)
    (task / "discover" / "ledger.json").write_text(json.dumps({"schema": dv.LEDGER_SCHEMA, "days": {
        GAP_DAY: {"status": dv.COMPLETE, "recording_coverage": {"gaps": [gap(status)]}}}}))
    return task


def _beside_the_gap(task, cid="beside", start_ms=1540, end_ms=152360):
    state = clip(task, cid)
    state.data["clip"].update(recording_date=GAP_DAY, source_name=f"{SOURCE}.flv", start_ms=start_ms, end_ms=end_ms)
    state.save()
    return state


def test_a_clip_needing_a_gapped_stretch_waits_for_the_gap_and_is_run_again_when_it_is_filled(tmp_path):
    task = _gap_task(tmp_path, "OPEN")
    _beside_the_gap(task)
    clip(task, "elsewhere")
    for _ in range(2):                                             # two timer rounds: it does not spin, and says which gap
        result, calls = round_(task, lambda cid: None)
        assert calls == [["elsewhere"]]
        assert result["waiting_gap"] == {"beside": {"reason": "RECORDING_GAP_OPEN", "gap": f"{START}–{END}"}}
    assert json.loads((task / "auto" / "ledger.json").read_text())["clips"]["beside"]["waiting_gap"]["gap"] == f"{START}–{END}"
    _gap_task(tmp_path, "FILLED")                                  # the gap's state changes: no manual step
    result, calls = round_(task, lambda cid: None)
    assert sorted(calls[0]) == ["beside", "elsewhere"] and result["waiting_gap"] == {}
    assert "waiting_gap" not in json.loads((task / "auto" / "ledger.json").read_text())["clips"]["beside"]


def test_a_gap_far_from_the_clip_or_a_clip_past_its_boundary_does_not_wait(tmp_path):
    task = _gap_task(tmp_path, "OPEN")
    _beside_the_gap(task, "far", start_ms=20_000, end_ms=60_000)               # ends 2:00 into the recording; the gap starts at 2:32
    done = _beside_the_gap(task, "cut")
    done.data["steps"]["boundary"] = {"status": "DONE"}
    done.save()
    result, calls = round_(task, lambda cid: None)
    assert sorted(calls[0]) == ["cut", "far"] and result["waiting_gap"] == {}


def test_a_waiting_clip_that_was_counted_stuck_starts_afresh_when_the_gap_is_filled(tmp_path):
    task = _gap_task(tmp_path, "OPEN")
    _beside_the_gap(task)
    stop(task, "beside", "boundary", "BOUNDARY_NOT_ACCEPTED")
    (task / "auto").mkdir()
    (task / "auto" / "ledger.json").write_text(json.dumps({"schema": ar.LEDGER_SCHEMA, "clips": {
        "beside": {"runs": 9, "stopped": {"step": "boundary", "reason": "BOUNDARY_NOT_ACCEPTED", "times": 3, "version": ""}}}}))
    result, calls = round_(task, lambda cid: None)
    assert calls == [] and list(result["waiting_gap"]) == ["beside"] and result["stuck"] == []
    _gap_task(tmp_path, "FILLED")
    result, calls = round_(task, lambda cid: None)
    assert calls == [["beside"]]                                   # not left alone as stuck: its count went with the gap


# ----- part 3: seats --------------------------------------------------------------------------------------------------------

def _plain(built, **extra):
    return [dict(b, **extra.get(b["cid"], {})) for b in built]


def _entry(cid, segment, start, end, level):
    return {"cid": cid, "candidate_id": cid, "kind": "talk", "start_ms": start, "end_ms": end, "confidence": 0.9, "hook": cid,
            "selection_scorecard": card(level), "source": {"name": segment, "path": f"{ARCHIVE}/{segment}.flv"}}


def test_a_released_seat_goes_to_the_best_queued_candidate_and_the_released_one_is_not_picked_again():
    pool = [_entry(f"c{n}", f"seg{n % 3}", n * 1000, n * 1000 + 500, level=4 - n // 2) for n in range(8)]
    full = ds.seat_day(DATE, pool, built=[])
    queued = [r["cid"] for r in full.rejected if r["reason"] == ds.QUOTA_FULL]
    assert len(full.seated) == 5 and len(queued) == 3
    built = [{"cid": e["cid"], "segment": e["source"]["name"], "start_ms": e["start_ms"], "end_ms": e["end_ms"]} for e in full.seated]
    held = ds.seat_day(DATE, pool, built)
    assert held.seated == [] and held.policy["free_seats"] == 0 and "released" not in held.policy
    gone = built[1]["cid"]
    refill = ds.seat_day(DATE, pool, _plain(built, **{gone: {"released": "DECLINED"}}))
    assert [e["cid"] for e in refill.seated] == [queued[0]]                    # the best of the queued ones, by the same rank
    assert refill.policy["free_seats"] == 1 and refill.policy["released"] == {gone: "DECLINED"} and refill.policy["cap"] == 5
    assert gone not in [e["cid"] for e in refill.seated] and gone not in [r["cid"] for r in refill.rejected]
    other = built[2]["cid"]
    both = ds.seat_day(DATE, pool, _plain(built, **{gone: {"released": "DECLINED"}, other: {"released": "UNDECIDABLE"}}))
    live = [b for b in built if b["cid"] not in (gone, other)]
    # two seats back: exactly what the same rank (and the soft limit per recording) gives the queued ones beside the clips that live
    assert [e["cid"] for e in both.seated] == [e["cid"] for e in ds.seat_day(
        DATE, [e for e in pool if e["cid"] not in (gone, other)], live).seated] and len(both.seated) == 2


def _rich_selector(cues, *, llm_call, max_candidates, danmaku_hints, danmaku_xml):
    """Four talk candidates per recording (one cue each, cues 1-4), the first the best."""
    found, cards = [], {}
    for n in range(1, 5):
        cid = f"semantictalk_{n * 1000}_{n * 1000 + 700}"
        mine = [types.SimpleNamespace(cue_id=c.cue_id, text=c.text) for c in cues if int(c.cue_id) == n]
        found.append(types.SimpleNamespace(anchor=types.SimpleNamespace(candidate_id=cid), content_type_hint="talk", cues=mine,
                                           boundary=types.SimpleNamespace(resolved_start_ms=n * 1000, resolved_end_ms=n * 1000 + 700,
                                                                          start_boundary_score=0.9)))
        cards[cid] = dict(card(5 - n), start_cue=n, end_cue=n)
    return found, {"hooks": {c.anchor.candidate_id: "钩子" for c in found}, "scorecards": cards}


def _day(tmp_path):
    host = Host()
    adapters = Adapters(remote=FakeRemote(on_script=host), cpa=None, danmaku=FakeDanmaku())
    task = tmp_path / "task"

    def again():
        return dv.discover(task=task, adapters=adapters, selector=_rich_selector, dates=[DATE])
    return task, again


def _end(task, cid, step="boundary", reason="COVERED_BY_EXTERNAL_CLIP"):
    state = ClipState.load(task / "state" / f"{cid}.json")
    state.data["steps"][step] = {"status": "STOPPED", "reason": reason}
    state.save()


def test_a_finished_day_is_seated_again_when_a_clip_of_it_will_never_be_published(tmp_path):
    task, discover_again = _day(tmp_path)
    discover_again()
    day = dv.load_ledger(task)["days"][DATE]
    first = [b["cid"] for b in day["built"]]
    queued = [r["cid"] for r in day["selection"]["rejected"] if r["reason"] == ds.QUOTA_FULL]
    assert day["status"] == dv.COMPLETE and len(first) == 5 and len(queued) == 3
    _end(task, first[0])                                           # another uploader covers it: 判定不做, not published, ever
    report = discover_again()
    day = dv.load_ledger(task)["days"][DATE]
    assert day["status"] == dv.COMPLETE and [b["cid"] for b in day["built"]] == first + [queued[0]]
    assert day["selection"]["policy"]["released"] == {first[0]: "DECLINED"} and day["selection"]["policy"]["cap"] == 5
    assert (task / "state" / f"{queued[0]}.json").is_file() and report.days[0]["seated"] == 1
    assert any("让出席位" in line and first[0] in line for line in dv.ledger_lines(task))
    stamps = {p.name: p.stat().st_mtime_ns for p in (task / "state").iterdir()}
    discover_again()                                               # nothing new to give back: nothing is seated, nothing rewritten
    assert {p.name: p.stat().st_mtime_ns for p in (task / "state").iterdir()} == stamps
    assert [b["cid"] for b in dv.load_ledger(task)["days"][DATE]["built"]] == first + [queued[0]]


def test_a_clip_kept_back_for_now_keeps_its_seat_and_one_kept_back_for_good_gives_it_up(tmp_path):
    task, discover_again = _day(tmp_path)
    discover_again()
    first = [b["cid"] for b in dv.load_ledger(task)["days"][DATE]["built"]]
    hold = task / "clips" / first[1] / "upload" / "HOLD"
    hold.parent.mkdir(parents=True)
    hold.write_text("行政 2026-12-07：同稿修复待行政审第9步差异；修好前不要让 lane-auto 重跑。\n", encoding="utf-8")
    discover_again()
    assert [b["cid"] for b in dv.load_ledger(task)["days"][DATE]["built"]] == first      # a temporary HOLD keeps its seat
    hold.write_text("行政 2026-12-07 裁定：源件是碎片拼接，召回按现行规则没提这段。不再处理本片。\n", encoding="utf-8")
    discover_again()
    built = [b["cid"] for b in dv.load_ledger(task)["days"][DATE]["built"]]
    assert built[:5] == first and len(built) == 6
    assert dv.load_ledger(task)["days"][DATE]["selection"]["policy"]["released"] == {first[1]: "HELD_FOR_GOOD"}


def test_a_superseded_clip_holds_its_seat_for_its_successor_and_gives_it_up_with_it(tmp_path):
    task = tmp_path / "task"
    old = clip(task, "old")
    clip(task, "new")
    old.data["clip"].update(status="SUPERSEDED", superseded_by="new")
    old.save()
    of = lambda cid: ClipState.load(task / "state" / f"{cid}.json") if (task / "state" / f"{cid}.json").is_file() else None
    assert terminal.seat_end(old, task / "clips" / "old", state_of=of) is None                        # its successor is going
    _end(task, "new")
    assert terminal.seat_end(ClipState.load(old.path), task / "clips" / "old", state_of=of) == "DECLINED"
    lone = clip(task, "lone")
    lone.data["clip"].update(status="SUPERSEDED", superseded_by="")
    lone.save()
    assert terminal.seat_end(ClipState.load(lone.path), task / "clips" / "lone", state_of=of) == "SUPERSEDED"
    assert terminal.seat_end(clip(task, "plain"), task / "clips" / "plain", state_of=of) is None


def test_a_round_seats_a_day_again_before_reclaiming_anything_when_a_clip_gave_its_seat_back_in_it(tmp_path):
    task = tmp_path / "task"
    (task / "discover").mkdir(parents=True)
    (task / "discover" / "ledger.json").write_text(json.dumps({"schema": dv.LEDGER_SCHEMA, "days": {DATE: {
        "status": dv.COMPLETE, "built": [{"cid": "mine", "segment": "s", "start_ms": 0, "end_ms": 1000}],
        "selection": {"policy": {"cap": 5}}}}}))
    clip(task, "mine")
    discovered = []

    def discover_days():
        discovered.append(1)
        return {"days": []}

    def declines(cid):
        stop(task, cid, "boundary", "COVERED_BY_EXTERNAL_CLIP")
    calls = []
    result = ar.auto_round(task, discover_days=discover_days, run_clips=lambda cids: (calls.append(cids), [declines(c) for c in cids], 0)[2],
                           upload=False)
    assert calls == [["mine"]] and len(discovered) == 2 and "reseated" in result      # the second look is the day's seats given back
    quiet = tmp_path / "quiet"
    (quiet / "discover").mkdir(parents=True)
    (quiet / "discover" / "ledger.json").write_text((task / "discover" / "ledger.json").read_text())
    clip(quiet, "mine")
    discovered.clear()
    ar.auto_round(quiet, discover_days=discover_days, run_clips=lambda cids: 0, upload=False)
    assert len(discovered) == 1                                    # no clip gave a seat back: one look, as before


def test_the_command_reads_the_ledger_and_posts_what_is_due(tmp_path, monkeypatch, capsys):
    from src.autoslice.manual_lane import gap_alert as ga

    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"schema": dv.LEDGER_SCHEMA, "days": days(gap())}))
    posted = []
    monkeypatch.setattr(ga, "open_event", lambda project, task, summary, **kw: posted.append((project, task, kw["renew"])))
    args = ["post", "--project", "vtuber", "--state", str(tmp_path / "s" / "state.json"), "--ledger", str(ledger), "--now", "5"]
    assert ga.main(args) == 0 and ga.main(args) == 0
    assert posted == [("vtuber", "recording-gap-2026-12-05-214037", False)]            # the second run: nothing due
    assert json.loads(capsys.readouterr().out.splitlines()[0])["opened"] == ["recording-gap-2026-12-05-214037"]
    with pytest.raises(ValueError, match="name the ledger once"):
        ga.read_ledger_days(None, None)


def test_only_the_recent_days_are_seated_again_by_themselves(tmp_path):
    """A first run on a deploy does not take up the whole history (auto_recent_dates): an older day with a clip that gave its seat back
    is left as it is, unless it is named with --date."""
    task = tmp_path / "task"
    (task / "discover").mkdir(parents=True)
    old, recent = "2026-11-09", "2026-11-13"
    built = lambda cid: [{"cid": cid, "segment": "s", "start_ms": 0, "end_ms": 1000}]
    day = lambda cid: {"status": dv.COMPLETE, "built": built(cid), "selection": {"policy": {"cap": 5}}}
    (task / "discover" / "ledger.json").write_text(json.dumps({"schema": dv.LEDGER_SCHEMA, "days": {
        old: day("gone_old"), "2026-11-10": day("x"), "2026-11-12": day("y"), recent: day("gone_new")}}))
    for cid in ("gone_old", "gone_new"):
        clip(task, cid)
        stop(task, cid, "boundary", "COVERED_BY_EXTERNAL_CLIP")
    days = dv.load_ledger(task)["days"]
    assert dv.reseat_days(days) == ["2026-11-10", "2026-11-12", recent]
    assert dv.seats_to_refill(task, days[old]) and dv.seats_to_refill(task, days[recent])
    assert ar._seats_given_back(task)
    (task / "state" / "gone_new.json").unlink()                  # only the old day has a given-back seat now
    assert not ar._seats_given_back(task)
