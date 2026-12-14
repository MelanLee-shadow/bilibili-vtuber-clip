"""12-05 15:07Z: the relay balance was spent and the official Google key was at its monthly cap, so every Neon and Hydrogen call
answered 403.  Replay of what 926880 `_r2` really did in step 6 (tests/fixtures/r2_title_cover_cpa_events.json, read from the
media host): title-judge on Neon -> 403, moved to Hydrogen -> 403, the not-tolerated judge ended the step with
CPA_CALL_FAILED and the clip stopped.  Now the same call moves on to Sol (Hydrogen's non-listening move, 维护者) and
the step completes; when Sol is refused too the clip is suspended with its reason and the next round finishes it.  Fakes only."""
from __future__ import annotations

import json
from pathlib import Path

from fakes import JUDGE_PASS, QUALITY_PASS, FakeRemote, make_ctx
import pytest
from test_suspend import Lane, new_clip

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import step6_title, suspend
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.runner import Ctx, Step, StepOutcome, run_clip
from src.autoslice.manual_lane.state import ClipState

REAL = json.loads((Path(__file__).resolve().parents[1] / "fixtures/r2_title_cover_cpa_events.json").read_text(encoding="utf-8"))
JUDGE_EVENTS = [e for e in REAL["events"] if e.get("purpose") == "title-judge"]
SOL = "gpt-6.2-sol"


class Relay:
    """Neon and Hydrogen answer as the recorded title-judge events did; Sol answers or is refused the same way."""

    def __init__(self, sol_up: bool):
        self.sol_up, self.calls = sol_up, []
        self.recorded = JUDGE_EVENTS[0]

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, **_extra):
        self.calls.append((call_id, model))
        base = {"call_id": call_id, "model": model, "effort": effort, "stream": True, "attempts": 1, "budget_attempts": 1,
                "usage": None, "http_log": []}
        if model == SOL and self.sol_up:
            text = QUALITY_PASS if "-q" in call_id else JUDGE_PASS
            return {**base, "rc": 0, "complete": True, "reason": None, "elapsed_s": 4.0, "response_text": text,
                    "stderr_tail": ""}
        return {**base, "rc": 1, "complete": False, "reason": "HTTP 403", "elapsed_s": self.recorded["elapsed_s"],
                "response_text": "", "stderr_tail": "CPA_NOT_COMPLETE HTTP 403\n" + self.recorded["stderr_tail"].splitlines()[-1]}


def test_the_recorded_events_are_the_shape_the_replay_uses():
    assert REAL["step"] == {"status": "STOPPED", "reason": "CPA_CALL_FAILED"}
    assert len(JUDGE_EVENTS) == 3 and all(e["rc"] == 1 and e["reason"] == "HTTP 403" and not e.get("tolerated") for e in JUDGE_EVENTS)
    assert pfc.classify_text(JUDGE_EVENTS[0]["reason"] + " " + JUDGE_EVENTS[0]["stderr_tail"]) == pfc.BALANCE


def test_a_judge_refused_on_neon_and_hydrogen_is_answered_by_sol_in_the_same_call(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")      # the Neon-first route (the default asks Sol first since 12-12)
    relay = Relay(sol_up=True)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=relay)
    calls: list = []
    judged = step6_title.title_judge(ctx, "title-judge-r0", "字幕里的话", "【李豆沙】她笑了", ["封面"], calls)
    assert not isinstance(judged, StepOutcome), "the old code stopped here: CPA_CALL_FAILED"
    assert judged["overall"] == "PASS"
    by_call: dict[str, list[str]] = {}
    for call_id, model in relay.calls:
        by_call.setdefault(call_id.removesuffix("--fallback"), []).append(model)
    assert set(by_call) == {"title-judge-r0-1", "title-judge-r0-q1", "title-judge-r0-q2"}
    assert all(models == ["gemini-4-neon", "gemini-4-hydrogen", SOL] for models in by_call.values()), by_call
    assert all(c["model"] == SOL and c["fallback_from"] == "gemini-4-neon" and c["rc"] == 0 for c in calls)
    assert all("再改用 gpt-6.2-sol" in c["fallback_note"] for c in calls)


class TitleLane(Lane):
    """The real title judge as the one step of a clip, run by the real round (auto_run) and the real runner."""

    def __init__(self, tmp_path, monkeypatch, relay):
        super().__init__(tmp_path, monkeypatch, failing="failed_call")
        self.relay = relay
        self.steps = [Step(6, "title_cover", "title_cover", self.title)]

    def title(self, ctx):
        self.ran.append(("title_cover", ctx.state.data["clip"]["cid"]))
        judged = step6_title.title_judge(ctx, "title-judge-r0", "字幕里的话", "【李豆沙】她笑了", ["封面"], [])
        return judged if isinstance(judged, StepOutcome) else StepOutcome(True, note="judged")

    def run_clips(self, cids):
        for cid in cids:
            state = ClipState.load(self.task / "state" / f"{cid}.json")
            ctx = Ctx(state=state, session=state.data["session"], clip_dir=self.task / "clips" / cid, remote_dir=f"/r/{cid}",
                      adapters=Adapters(remote=FakeRemote(), cpa=self.relay))
            run_clip(ctx, self.steps, deps={6: ()})
        return 0


def test_when_sol_is_refused_too_the_clip_is_suspended_with_its_reason_and_the_next_round_finishes_it(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")      # the Neon-first route (the default asks Sol first since 12-12)
    relay = Relay(sol_up=False)
    lane = TitleLane(tmp_path, monkeypatch, relay)
    new_clip(tmp_path, "r2")
    first = lane.round()
    state = ClipState.load(tmp_path / "state" / "r2.json")
    record = state.data["suspended"]["title_cover"]
    assert record["cause"] == pfc.BALANCE and record["not_before"] > lane.now[0]
    assert state.data["steps"]["title_cover"]["status"] != "DONE" and first["finished"] == []
    assert first["waiting_provider"] == ["r2"] and first["stuck"] == []
    assert {model for _call, model in relay.calls} == {"gemini-4-neon", "gemini-4-hydrogen", SOL}

    lane.now[0] += 60                                       # a round before not_before asks nothing at all
    asked = len(relay.calls)
    assert lane.round()["ran"] == [] and len(relay.calls) == asked

    relay.sol_up, lane.now[0] = True, record["not_before"] + 1      # the account is back (here: Sol answers again)
    lane.round()
    done = ClipState.load(tmp_path / "state" / "r2.json")
    assert lane.ran == [("title_cover", "r2")] and done.data["steps"]["title_cover"]["status"] == "DONE"
    assert done.data["suspended"] == {} and suspend.suspended_steps(done) == {}


def test_listening_refused_on_balance_is_asked_once_on_hydrogen_only_and_the_step_is_suspended(tmp_path, monkeypatch):
    """Listening never moves to another model (not Sol: it cannot hear): a named 403 is one request on Hydrogen, the window is
    recorded and the step is suspended until the window ends; the next round asks Hydrogen again."""
    import json
    import threading
    from types import SimpleNamespace

    from assets.manual_lane.remote import listen_windows as lw
    from src.autoslice.manual_lane import step3_evidence

    hydrogen = "Gemini 4 Hydrogen (Low)"
    window = {"win": "AGC0001", "audio": [0.0, 8.0], "core": [0.2, 7.2], "tempo": 1.0, "mp3": "unused"}
    level = {"name": hydrogen, "slug": "38m"}
    now, asked = [1_000_000.0], []

    class Refused(RuntimeError):
        code, said = 403, "HTTP 403 insufficient_user_quota，用户额度不足"

    def gateway(_prompt, name, _mp3, timeout=None):
        asked.append(name)
        raise Refused("CPA_GEMINI_HTTP_ERROR")
    monkeypatch.setattr(step3_evidence, "time", SimpleNamespace(time=lambda: now[0]))

    def listen_once(*_a, **_k):
        lw.one((dict(window), level), outdir=tmp_path, prompt_tpl="t", state={"exhausted": {}, "lock": threading.Lock()},
               generate=gateway, max_attempts=3, clock=lambda: now[0])
        return [json.loads((tmp_path / "AGC0001.38m.json").read_text())]
    monkeypatch.setattr(step3_evidence, "_listen_once", listen_once)
    with pytest.raises(suspend.StepSuspended) as caught:
        step3_evidence._listen_pass(None, "AGC0001", [window], [level])
    assert caught.value.cause == pfc.QUOTA and caught.value.not_before > now[0]
    assert asked == [hydrogen], "one request, one model: no retry, no other model"
    now[0] = caught.value.not_before + 1
    with pytest.raises(suspend.StepSuspended):
        step3_evidence._listen_pass(None, "AGC0001", [window], [level])
    assert asked == [hydrogen, hydrogen]
