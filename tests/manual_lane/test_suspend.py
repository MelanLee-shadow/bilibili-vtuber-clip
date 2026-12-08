"""Suspending a clip while the model channels are silent, and resuming it on a later round (suspend.py).

2010-06-09: a step whose model chain gave nothing used to sleep in its process (listening: up to 10 x 30 min) or to stop with
a failed call that the next round simply ran again.  Now the step is marked SUSPENDED in the clip's state (cause, since,
earliest next try), the round goes on with the other clips, and the next round after `not_before` runs it again from that step;
a clip whose silence lasts a live day is recorded (the listening gap, an ordinary stop for a failed call)."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fakes import SESSION, FakeCpa, FakeRemote

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import auto_run as ar, suspend
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.runner import Ctx, Step, StepOutcome, run_clip
from src.autoslice.manual_lane.state import ClipState

DEPENDS = {3: (), 9: (3,)}


def new_clip(task, cid):
    info = {"cid": cid, "recording_date": "2010-05-02", "source_name": "s.flv", "start_ms": 0, "end_ms": 1000,
            "start_cue": 1, "end_cue": 2, "hook": "", "mac_bcut_srt": "x.srt", "remote_dir": f"/r/{cid}"}
    ClipState.create(task / "state" / f"{cid}.json", clip=info, session=SESSION).save()


class Lane:
    """Two real runner steps with the real keys (subtitles waits for a model channel, review follows it) and a round that runs
    the clips auto_run hands it, as the media host's timer does."""

    def __init__(self, tmp_path, monkeypatch, *, failing):
        self.task, self.now, self.up, self.ran, self.kind = tmp_path, [1_000_000.0], False, [], failing
        monkeypatch.setattr(suspend, "time", SimpleNamespace(time=lambda: self.now[0], strftime=time.strftime,
                                                              gmtime=time.gmtime))
        self.steps = [Step(3, "subtitles", "subtitles", self.subtitles), Step(9, "review", "review", self.review)]

    def subtitles(self, ctx):
        cid = ctx.state.data["clip"]["cid"]
        self.ran.append(("subtitles", cid))
        if cid != "dead" or self.up:
            return StepOutcome(True, note="heard")
        if self.kind == "raise":                     # a step that knows it must wait (the listening pass)
            raise suspend.StepSuspended(pfc.STALL, "listening pass L2: 3 windows not heard", not_before=self.now[0] + 900)
        call = {"call_id": "c1", "rc": 1, "reason": "CPA_QUOTA_REFUSED: HTTP 403", "http_log": [
            {"http": 403, "provider_error": {"code": "insufficient_user_quota", "type": "permission_error"}}]}
        return StepOutcome(False, reason="CPA_QUOTA_REFUSED: HTTP 403", cpa=[call], note="every channel refused")

    def review(self, ctx):
        self.ran.append(("review", ctx.state.data["clip"]["cid"]))
        return StepOutcome(True)

    def run_clips(self, cids):
        for cid in cids:
            state = ClipState.load(self.task / "state" / f"{cid}.json")
            ctx = Ctx(state=state, session=state.data["session"], clip_dir=self.task / "clips" / cid,
                      remote_dir=f"/r/{cid}", adapters=Adapters(remote=FakeRemote(), cpa=FakeCpa([])))
            run_clip(ctx, self.steps, deps=DEPENDS)
        return 0

    def round(self):
        self.ran.clear()
        return ar.auto_round(self.task, discover_days=lambda: {"days": []}, run_clips=self.run_clips, upload=False,
                             now=self.now[0])


@pytest.mark.parametrize("failing", ["raise", "failed_call"])
def test_every_channel_down_suspends_the_clip_the_others_go_on_and_the_next_round_finishes_it(tmp_path, monkeypatch, failing):
    lane = Lane(tmp_path, monkeypatch, failing=failing)
    for cid in ("dead", "other"):
        new_clip(tmp_path, cid)

    first = lane.round()
    assert ("subtitles", "dead") in lane.ran and ("review", "dead") not in lane.ran, "the clip stops at the step"
    assert ("review", "other") in lane.ran and first["finished"] == ["other"], "another clip goes on as usual"
    dead = ClipState.load(tmp_path / "state" / "dead.json")
    record = dead.data["suspended"]["subtitles"]
    assert record["cause"] == (pfc.STALL if failing == "raise" else pfc.BALANCE) and record["attempts"] == 1
    assert record["not_before"] > lane.now[0] and record["since"] == lane.now[0]
    assert first["suspended"] == {"dead": {"subtitles": record["not_before"]}} and first["waiting_provider"] == ["dead"]

    lane.now[0] += 60                                      # a round before not_before leaves the clip alone: no call at all
    again = lane.round()
    assert lane.ran == [] and again["ran"] == [] and again["suspended"] == first["suspended"]
    assert again["stuck"] == []

    lane.now[0] = record["not_before"] + 1                 # the time has come and the channel is back
    lane.up = True
    last = lane.round()
    assert lane.ran == [("subtitles", "dead"), ("review", "dead")] and last["finished"] == ["dead"]
    assert ClipState.load(tmp_path / "state" / "dead.json").data["suspended"] == {}
    assert last["suspended"] == {}


def test_a_clip_that_stays_silent_is_never_stuck_until_a_live_day_then_it_is_an_ordinary_stop(tmp_path, monkeypatch):
    lane = Lane(tmp_path, monkeypatch, failing="failed_call")
    new_clip(tmp_path, "dead")
    waits = []
    for _ in range(40):
        result = lane.round()
        state = ClipState.load(tmp_path / "state" / "dead.json")
        record = state.data["suspended"]["subtitles"]
        waits.append(round(record["not_before"] - lane.now[0]))
        if suspend.expired(state, "subtitles", lane.now[0]):
            break
        assert result["stuck"] == [] and result["waiting_provider"] == ["dead"]
        lane.now[0] = record["not_before"] + 1
    assert waits[:len(suspend.BACKOFF_S)] == [round(s) for s in suspend.BACKOFF_S]       # backoff grows, then stays
    assert set(waits[len(suspend.BACKOFF_S):]) == {round(suspend.BACKOFF_S[-1])}
    assert lane.now[0] - record["since"] >= suspend.MAX_S == pfc.WAIT_LIMIT_S
    assert ar.provider_failed(state, "subtitles") is False, "after a live day the failed call is an ordinary stop"


def test_a_step_that_passes_clears_its_suspension_and_a_failure_of_the_requests_own_fault_is_not_waited_for(tmp_path):
    new_clip(tmp_path, "c")
    state = ClipState.load(tmp_path / "state" / "c.json")
    suspend.mark(state, "subtitles", cause=pfc.STALL, detail="x", now=10.0)
    suspend.clear(state, "subtitles")
    assert state.data["suspended"] == {}
    rejected = {"rc": 1, "reason": "CPA_ANSWER_INCOMPLETE", "http_log": [{"http": 200, "chars": 0, "complete": False,
                                                                           "reason": "EMPTY_ANSWER", "seconds": 5.0}]}
    assert suspend.cause_of([rejected]) is None
    stalled = {"rc": 1, "reason": "EMPTY_ANSWER", "http_log": [{"http": 200, "chars": 0, "complete": False,
                                                                 "reason": "EMPTY_ANSWER", "seconds": 190.0}]}
    assert suspend.cause_of([stalled]) == pfc.STALL
    assert suspend.cause_of([{"rc": 1, "reason": "x", "tolerated": True, "stderr_tail": "HTTP 403"}, {"rc": 0}]) is None


def test_the_suspension_outcome_is_the_hook_the_other_steps_use(tmp_path):
    """suspend.outcome(ctx, step, cause, detail) marks the step and returns the stop a step hands back (entity settlement
    uses it in place of its own placeholder)."""
    new_clip(tmp_path, "c")
    state = ClipState.load(tmp_path / "state" / "c.json")
    ctx = Ctx(state=state, session=state.data["session"], clip_dir=tmp_path / "clips" / "c", remote_dir="/r/c",
              adapters=Adapters(remote=FakeRemote(), cpa=FakeCpa([])))
    out = suspend.outcome(ctx, "subtitles", pfc.UPSTREAM_BUSY, "entity call 503", cpa=[{"call_id": "e1", "rc": 1}])
    assert out.ok is False and out.reason == "SUSPENDED:upstream_busy" and out.cpa == [{"call_id": "e1", "rc": 1}]
    assert state.data["suspended"]["subtitles"]["attempts"] == 1 and "续跑" in out.note
