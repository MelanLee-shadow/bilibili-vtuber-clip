"""12-12: the subtitle step went from 7-34 min to 37-92 min because a subtitle agent held a gate place for its whole pass
(minutes, many requests, idle between them) and a later agent could pass an earlier one.  What changes is what a place is held
for (one request in flight) and who is let in (the one that waited longest).  维护者's 12-12 rule on top: a metered API request
has no number at all (only its own rate-limit signal), a subscription-first one (a GPT model through CPA) is still paced.
Fake clock: 7 clips x 3 agents x 3 requests through the real step 3 body, no 429, virtual time."""
from __future__ import annotations

import math
import sys
import threading
import time

from test_playbook_vote import _TaggedCpa, _clip
from virtual_time import SAFETY_NET_S, Clock

from src.autoslice.manual_lane import parallel, playbook_step3 as pb, step3_subtitles as step
from src.autoslice.base.request_class import METERED

CLIPS, TAGS, REQUESTS, DURATION, START = 7, ("", "b", "c"), 3, 1.0, 3


def _run_seven_clips(tmp_path, monkeypatch, *, metered: bool = False):
    clock, spans, arrivals = Clock(CLIPS), {}, {}
    monkeypatch.setattr(parallel, "start", lambda _name: START)
    if metered:                                          # the class is request_class.py's (tested on its own); here: the gate it picks
        monkeypatch.setattr(parallel, "request_class", lambda *_a, **_k: METERED)
    parallel.forget_gates()                              # the gates this run makes are made under the clock's eyes
    clock.watch(monkeypatch, parallel)
    real_ask = pb._ask_cpa

    def arriving(ctx, call_id, *args, **kwargs):
        with clock.cv:
            arrivals[(str(ctx.clip_dir), call_id)] = clock.now
        return real_ask(ctx, call_id, *args, **kwargs)

    monkeypatch.setattr(pb, "_ask_cpa", arriving)

    class Timed(_TaggedCpa):
        key = ""                                         # the clip dir, set once the clip exists

        def __init__(self):
            super().__init__({"": "甲", "b": "甲", "c": "甲"})

        def ask(self, *, call_id, **kwargs):
            with clock.cv:
                begun = clock.now
            answer = super().ask(call_id=call_id, **kwargs)
            clock.sleep(DURATION)                        # the request is in flight for one fake duration
            with clock.cv:
                tag = call_id.split("-")[0][len("agent"):]
                mine = spans.setdefault((self.key, tag), [])
                # an agent is ready at fake time 0; its first request has been waiting since then, wherever it waited
                mine.append((0.0 if not mine else arrivals[(self.key, call_id)], begun, clock.now))
            return answer

    outcomes = {}
    ctxs = [_clip(tmp_path / str(n), monkeypatch, Timed()) for n in range(CLIPS)]
    for ctx in ctxs:
        ctx.adapters.cpa.key = str(ctx.clip_dir)

    def one_clip(ctx):
        failure = ""
        try:
            outcomes[str(ctx.clip_dir)] = outcome = step._step3_body(ctx)
            failure = "" if outcome.ok else f"{outcome.reason}: {outcome.note}"
        except BaseException as exc:                     # the clock must hear of it: this clip's agents will never finish
            failure = f"{type(exc).__name__}: {exc}"
        finally:
            clock.clip_over(failure)

    threads = [threading.Thread(target=one_clip, args=(c,)) for c in ctxs]
    for t in threads:
        t.start()
    try:
        clock.drive()
    finally:
        clock.close()
    for t in threads:
        t.join(SAFETY_NET_S)
        assert not t.is_alive(), "a clip thread did not end after the clock was closed"
    assert clock.failure == "" and len(outcomes) == CLIPS and all(o.ok for o in outcomes.values()), (
        clock.failure, {k: (o.reason, o.note) for k, o in outcomes.items()})
    return spans


def test_a_subscription_first_request_waits_at_most_for_the_agents_ahead_of_it_and_a_clips_agents_overlap(tmp_path, monkeypatch):
    spans = _run_seven_clips(tmp_path, monkeypatch)                    # the default model is a GPT model: paced, start START
    assert len(spans) == CLIPS * len(TAGS) and all(len(v) == REQUESTS for v in spans.values()), spans
    # Every agent has at most one request outstanding, so one that arrives has at most CLIPS*3-1 others ahead of it; the
    # gate lets in at least START at once and serves in arrival order: it waits at most ceil(agents / START) request durations.
    bound = math.ceil(CLIPS * len(TAGS) / START) * DURATION
    waits = [(started - arrived, n) for rows in spans.values() for n, (arrived, started, _end) in enumerate(rows)]
    assert max(w for w, _n in waits) > 0, "a paced gate never made a request wait: the subscription is not being paced"
    assert max(w for w, n in waits if n == 0) <= bound, f"an agent's first request waited {max(w for w, n in waits if n == 0)}"
    assert max(w for w, _n in waits) <= bound, f"a request waited {max(w for w, _n in waits)} > {bound}"
    _clips_overlap(spans)


def test_no_metered_request_waits_behind_a_whole_agent_pass_and_a_clips_agents_overlap(tmp_path, monkeypatch):
    spans = _run_seven_clips(tmp_path, monkeypatch, metered=True)
    assert len(spans) == CLIPS * len(TAGS) and all(len(v) == REQUESTS for v in spans.values()), spans
    # A metered API (12-12): the gate has no number, so with no 429 a request starts the moment it is made, however many
    # agents (7 clips x 3) have one in flight; paced, it waited ceil(agents / start) durations behind the others.
    waits = [(started - arrived, n) for rows in spans.values() for n, (arrived, started, _end) in enumerate(rows)]
    assert max(w for w, _n in waits) == 0, f"a request waited {max(w for w, _n in waits)} at a gate that has no number"
    _clips_overlap(spans)


def _clips_overlap(spans) -> None:
    for clip in {key for key, _tag in spans}:
        mine = [spans[(clip, tag)] for tag in TAGS]
        assert max(rows[0][1] for rows in mine) < min(rows[-1][2] for rows in mine), f"the clip's agents did not overlap: {mine}"


def _parked(thread: threading.Thread) -> bool:
    frame = sys._current_frames().get(thread.ident)
    while frame is not None:
        if frame.f_code.co_name == "wait" and frame.f_code.co_filename.endswith("threading.py"):
            return True
        frame = frame.f_back
    return False


def test_a_waiter_is_served_before_a_thread_that_asks_the_moment_a_place_frees():
    gate = parallel._Gate(1)
    gate.acquire()
    order: list[str] = []

    def waiter():
        gate.acquire()
        order.append("waiter")
        gate.release(False)

    t = threading.Thread(target=waiter)
    t.start()
    deadline = time.monotonic() + 10
    while not _parked(t):
        assert time.monotonic() < deadline, "the waiter never parked at the gate"
        time.sleep(0.001)
    with gate._cv:                          # nobody else runs: a place frees and a thread asks before the waiter can wake
        gate.release(False)
        gate.acquire()
        order.append("late")
    gate.release(False)
    t.join(10)
    assert order == ["waiter", "late"], order


def test_waiters_are_served_in_arrival_order():
    gate = parallel._Gate(1)
    gate.acquire()
    order: list[int] = []
    threads = []
    for n in range(8):
        def one(n=n):
            gate.acquire()
            order.append(n)
            gate.release(False)
        t = threading.Thread(target=one)
        t.start()
        deadline = time.monotonic() + 10
        while not _parked(t):                # the next one arrives only after this one is parked at the gate
            assert time.monotonic() < deadline
            time.sleep(0.001)
        threads.append(t)
    gate.release(False)
    for t in threads:
        t.join(10)
    assert order == list(range(8)), order
