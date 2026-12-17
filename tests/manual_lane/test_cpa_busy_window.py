"""A model CPA says is busy is busy for every call (REQUIREMENTS §8,).

12-05 22:47, semantictalk_0_290910: three title judges on Neon each asked ten times (HTTP 200, then an `error` event 503
upstream_overloaded after CPA's own sweep of ~150 s), 1932-2003 s, then Hydrogen answered each in 49-113 s.  Here the network is
only a fake stream; the clock is a fake one where time matters.  Written against cpa_text.py + cpa_busy_window.py as they run
on the media host (one process per call; threads stand for processes: the memory is a locked file)."""
from __future__ import annotations

import importlib.util
import io
import json
import threading
import types
import urllib.error
from pathlib import Path

import pytest

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters
from src.autoslice.manual_lane.fallback_trace import spent_line
from src.autoslice.manual_lane.step_io import _ask_cpa, _cpa_ok
from tests.manual_lane.fakes import FakeRemote, make_ctx

NEON = "gemini-4-neon"
BUSY_EVENT = {"type": "error", "error": {"code": 503, "status": "UNAVAILABLE",
              "message": "upstream_overloaded，上游服务暂时繁忙或不可用，请稍后重试。 (request id: 2026120522491)"}}
GOOD_EVENTS = [{"type": "response.output_text.delta", "delta": "好"}, {"type": "response.output_text.done", "text": "好"},
               {"type": "response.completed", "response": {"status": "completed", "output_text": "好", "output": [
                   {"type": "message", "status": "completed", "content": [{"text": "好"}]}]}}]


def _load_cpa_text(name: str):
    spec = importlib.util.spec_from_file_location(name, adapters.CPA_TEXT_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Resp(io.BytesIO):
    headers: dict = {}

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def stream(events) -> Resp:
    return Resp(("".join(f"data: {json.dumps(e)}\n\n" for e in events)).encode())


class FakeCpa:
    """The fake SSE service: `answer` decides each request (a busy stream, a whole answer, an HTTP error); the requests
    are counted per model, thread-safely."""

    def __init__(self, cpa_text, monkeypatch, answer=None):
        self.asked: list[str] = []
        self.lock = threading.Lock()
        self.answer = answer or (lambda model, n: stream([BUSY_EVENT]))
        monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
        monkeypatch.setenv("CPA_API_KEY", "test-only")
        monkeypatch.setattr(cpa_text.urllib.request, "urlopen", self)

    def __call__(self, req, timeout):
        model = json.loads(req.data)["model"]
        with self.lock:
            self.asked.append(model)
            n = len(self.asked)
        return self.answer(model, n)


def run(cpa_text, tmp_path: Path, name: str, model: str = NEON) -> dict:
    prompt, out = tmp_path / f"{name}.txt", tmp_path / f"{name}.json"
    prompt.write_text(f"测试 {name}\n", encoding="utf-8")
    rc = cpa_text.main([str(prompt), str(out), "--model", model, "--stream"])
    doc = json.loads(out.read_text(encoding="utf-8"))
    doc["rc"] = rc
    return doc


@pytest.fixture
def cpa_text():
    return _load_cpa_text("cpa_text_busy")


def busy_window(model: str = NEON):
    return pfc.window_until(pfc.channel_key("cpa-busy", model))


# ----- the typed result ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("row, busy", [
    ({"http": 200, "complete": False, "chars": 0, "seconds": 152.0, "provider_error": {"code": 503, "type": None},
      "reason": "TERMINAL error: " + json.dumps(BUSY_EVENT["error"], ensure_ascii=False)}, True),      # the 12-05 shape
    ({"http": 200, "complete": False, "chars": 0, "seconds": 3.0, "provider_error": {"code": None, "type": "server_is_overloaded"},
      "reason": "TERMINAL response.failed: {\"code\": \"server_is_overloaded\"}"}, True),
    ({"http": 503, "body": '{"error": {"code": "auth_unavailable"}}', "seconds": 0.9}, True),
    ({"http": 502, "body": "bad gateway", "seconds": 1.0}, True),
    ({"http": 504, "body": "", "seconds": 61.0}, True),
    ({"http": 524, "body": "timeout", "seconds": 125.0}, False),                      # the stream's own timeout, not a busy answer
    ({"http": 400, "body": '{"error": {"code": "group_capability_unavailable"}}', "seconds": 1.0}, False),   # a route draw
    ({"http": 403, "body": '{"error": {"code": "insufficient_user_quota"}}', "seconds": 1.0}, False),       # an account
    ({"http": 429, "body": '{"error": {"code": "rate_limit_exceeded"}}', "seconds": 1.0}, False),
    ({"http": 200, "complete": False, "chars": 0, "seconds": 5.0, "reason": "EMPTY_ANSWER"}, False),          # held back
    ({"http": 200, "complete": True, "chars": 5, "seconds": 5.0}, False),
])
def test_a_busy_answer_is_recognised_by_its_signals_and_nothing_else(cpa_text, row, busy):
    row = {"status": "FINISHED", **row}
    assert cpa_text.busy_window.is_busy_result(row, cpa_text.row_kind(row), pfc) is busy


def test_a_cut_connection_is_not_a_busy_answer(cpa_text):
    row = {"status": "OUTCOME_UNKNOWN", "error": "TimeoutError()", "seconds": 600.0}
    assert cpa_text.busy_window.is_busy_result(row, cpa_text.row_kind(row), pfc) is False


# ----- one budget for every thread -----------------------------------------------------------------------------------------
def test_three_calls_at_once_share_one_budget_and_ask_far_fewer_than_thirty_times(cpa_text, tmp_path, monkeypatch):
    """The 12-05 shape: three judges start together on a busy Neon.  Old: 3 x 10 = 30 requests.  Now: each asks once, each
    sends the one probe, 6 in all, inside the shared ten; every call ends busy and the model has one open window."""
    barrier = threading.Barrier(3)
    state = threading.local()

    def answer(model, n):
        if not getattr(state, "waited", False):          # all three first requests are in flight before any failure is known
            state.waited = True
            barrier.wait(timeout=20)
        return stream([BUSY_EVENT])

    fake = FakeCpa(cpa_text, monkeypatch, answer)
    docs: list[dict] = []

    def call(i):
        docs.append(run(cpa_text, tmp_path, f"j{i}"))

    threads = [threading.Thread(target=call, args=(i,)) for i in range(3)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert len(docs) == 3 and all(d["rc"] == 1 and d["complete"] is False for d in docs)
    assert len(fake.asked) == 6 <= 10, fake.asked
    assert all(d["attempts"] == 2 and d["reason"].startswith("TERMINAL error") for d in docs)
    assert all(d["busy_window"]["probed"] is True and d["busy_window"]["refused"].endswith("busy too") for d in docs)
    window = busy_window()
    assert window and window["kind"] == pfc.UPSTREAM_BUSY
    assert pfc.window_until(pfc.channel_key("cpa", NEON)) is None, "a busy window is not a quota window: asking stays allowed"


def test_the_budget_of_ten_holds_across_calls_and_calls_after_it_send_nothing(cpa_text, tmp_path, monkeypatch):
    """Fifteen calls one after another on a model that stays busy: 10 requests in all (the first call's two, then one
    probe per call), the calls after that are not asked at all and say why.  The old client asked 10 times per call."""
    fake = FakeCpa(cpa_text, monkeypatch)
    docs = [run(cpa_text, tmp_path, f"c{i}") for i in range(15)]
    assert len(fake.asked) == 10
    assert [d["attempts"] for d in docs] == [2] + [1] * 8 + [0] * 6
    assert all(d["rc"] == 1 for d in docs)
    last = docs[-1]
    assert last["reason"].startswith("CPA_BUSY_WINDOW: the shared budget of 10 busy answers is spent")
    assert last["budget_attempts"] == 0 and last["busy_window"]["started_inside"] is True


def test_a_window_that_ended_lets_exactly_one_probe_through_and_a_busy_probe_lengthens_the_next(cpa_text, tmp_path, monkeypatch):
    fake = FakeCpa(cpa_text, monkeypatch)
    [run(cpa_text, tmp_path, f"c{i}") for i in range(12)]
    asked = len(fake.asked)
    first = busy_window()["until"]
    key = pfc.channel_key("cpa-busy", NEON)
    state = pfc.backoff_state(pfc.window_dir(), key)
    assert state["interval"] == pfc.BUSY_WINDOW_BASE_S and state["failures"] >= 10
    # the window ends (the clock the module reads is the real one: age the memory and the window by hand)
    pfc.open_window(key, pfc.UPSTREAM_BUSY, seconds=1.0, now=1.0, root=pfc.window_dir())      # never shortened: still open
    for path in pfc.window_dir().glob("windows-*.json"):
        path.write_text(json.dumps({key: {"kind": pfc.UPSTREAM_BUSY, "code": "", "opened": 1.0, "until": 2.0}}))
    mem = pfc.window_dir() / ("backoff-" + key.replace(":", "_") + ".json")
    doc = json.loads(mem.read_text())
    doc["next_at"] = 2.0
    mem.write_text(json.dumps(doc))
    run(cpa_text, tmp_path, "after")
    assert len(fake.asked) == asked + 1, "one probe of the ended window, nothing more"
    assert pfc.backoff_state(pfc.window_dir(), key)["interval"] == 2 * pfc.BUSY_WINDOW_BASE_S
    assert busy_window()["until"] > first - 1


# ----- a window, a probe, a success ---------------------------------------------------------------------------------------
def test_a_call_that_starts_inside_a_busy_window_probes_once_and_goes(cpa_text, tmp_path, monkeypatch):
    pfc.open_window(pfc.channel_key("cpa-busy", NEON), pfc.UPSTREAM_BUSY, seconds=600, code="upstream_overloaded")
    fake = FakeCpa(cpa_text, monkeypatch)
    doc = run(cpa_text, tmp_path, "inside")
    assert fake.asked == [NEON] and doc["attempts"] == 1 and doc["rc"] == 1
    assert doc["busy_window"]["started_inside"] is True and doc["http_log"][0]["busy"] is True
    assert doc["reason"].startswith("TERMINAL error: ")


def test_one_whole_answer_closes_the_window_and_forgets_the_failures(cpa_text, tmp_path, monkeypatch):
    fake = FakeCpa(cpa_text, monkeypatch)
    run(cpa_text, tmp_path, "down")
    assert busy_window() and len(fake.asked) == 2
    fake.answer = lambda model, n: stream(GOOD_EVENTS)
    doc = run(cpa_text, tmp_path, "up")                       # inside the window: one probe, and it answers
    assert doc["rc"] == 0 and doc["text"] == "好" and len(fake.asked) == 3
    assert busy_window() is None
    assert pfc.backoff_state(pfc.window_dir(), pfc.channel_key("cpa-busy", NEON))["failures"] == 0
    fake.answer = lambda model, n: stream([BUSY_EVENT])
    again = run(cpa_text, tmp_path, "down-again")             # the window is gone: a normal call again, first try + one more
    assert again["attempts"] == 2 and again["busy_window"]["started_inside"] is False


def test_a_model_that_was_never_busy_is_asked_as_before(cpa_text, tmp_path, monkeypatch):
    fake = FakeCpa(cpa_text, monkeypatch, lambda model, n: stream(GOOD_EVENTS))
    doc = run(cpa_text, tmp_path, "fine")
    assert doc["rc"] == 0 and len(fake.asked) == 1 and "busy_window" not in doc
    assert not list(pfc.window_dir().glob("backoff-*")), "a healthy call touches no shared memory"


def test_the_window_of_one_model_does_not_stop_another(cpa_text, tmp_path, monkeypatch):
    fake = FakeCpa(cpa_text, monkeypatch)
    run(cpa_text, tmp_path, "neon-down")
    fake.answer = lambda model, n: stream(GOOD_EVENTS)
    assert run(cpa_text, tmp_path, "hydrogen", model="gemini-4-hydrogen")["rc"] == 0
    assert busy_window("gemini-4-hydrogen") is None and busy_window()


# ----- the quota windows are as they were ---------------------------------------------------------------------------------
def test_a_quota_refusal_still_asks_once_and_opens_the_quota_window_not_a_busy_one(cpa_text, tmp_path, monkeypatch):
    def refuse(model, n):
        raise urllib.error.HTTPError("https://cpa.invalid/v1/responses", 403, "no", {}, io.BytesIO(json.dumps(
            {"error": {"code": "insufficient_user_quota", "type": "permission_error", "message": "余额不足"}}).encode()))

    fake = FakeCpa(cpa_text, monkeypatch, refuse)
    docs = [run(cpa_text, tmp_path, f"q{i}") for i in range(3)]
    assert len(fake.asked) == 1 and all(d["reason"].startswith("CPA_QUOTA_REFUSED") for d in docs)
    assert pfc.window_until(pfc.channel_key("cpa", NEON))["kind"] == pfc.BALANCE
    assert busy_window() is None and "busy_window" not in docs[0] and not list(pfc.window_dir().glob("backoff-*"))


def test_held_back_answers_are_not_busy_and_keep_their_own_early_stop(cpa_text, tmp_path, monkeypatch):
    empty = [{"type": "response.completed", "response": {"status": "completed", "output_text": "", "output": []}}]
    fake = FakeCpa(cpa_text, monkeypatch, lambda model, n: stream(empty))
    doc = run(cpa_text, tmp_path, "empty")
    assert len(fake.asked) == cpa_text.FILTER_STREAK and doc["filtered_streak"] == cpa_text.FILTER_STREAK
    assert busy_window() is None


# ----- the DIAG timeline --------------------------------------------------------------------------------------------------
# review-title-judge-1, 12-05: sent 22:47:18; the ten failures came back at 22:49:50 22:52:54 22:54:57 22:58:52 23:02:08
# 23:05:14 23:08:10 23:12:18 23:15:23 23:19:29 (1931.9 s); Hydrogen then answered in 48.6 s.
JUDGE_1_FAILED_AT = ["22:49:50", "22:52:54", "22:54:57", "22:58:52", "23:02:08", "23:05:14", "23:08:10", "23:12:18",
                     "23:15:23", "23:19:29"]
OLD_BACKOFF_S = [0, 2, 4, 8, 16, 32, 60, 60, 60]       # wait_seconds(1..9) without jitter


def _seconds(clock: str) -> int:
    h, m, s = map(int, clock.split(":"))
    return h * 3600 + m * 60 + s


def _cpa_sweep_seconds() -> list[float]:
    """How long each of the ten requests really waited inside CPA: the gap between failures less the old client's sleep."""
    ends = [_seconds("22:47:18")] + [_seconds(c) for c in JUDGE_1_FAILED_AT]
    gaps = [b - a for a, b in zip(ends, ends[1:])]
    return [float(g - (OLD_BACKOFF_S[i - 1] if i else 0)) for i, g in enumerate(gaps)]


def test_replay_of_the_12_05_title_judge_neon_leg_costs_minutes_not_half_an_hour(cpa_text, tmp_path, monkeypatch):
    sweeps = _cpa_sweep_seconds()
    assert abs(sum(sweeps) + sum(OLD_BACKOFF_S) - 1931.9) <= 1.5, "the replay reproduces the recorded 1931.9 s of the old client"
    clock = types.SimpleNamespace(now=1_800_000_000.0)
    fake_time = types.SimpleNamespace(time=lambda: clock.now, strftime=cpa_text.time.strftime, gmtime=cpa_text.time.gmtime,
                                      sleep=lambda s: setattr(clock, "now", clock.now + s))
    monkeypatch.setattr(cpa_text, "time", fake_time)
    monkeypatch.setattr(cpa_text.random, "random", lambda: 0.0)
    seen = iter(sweeps)

    def answer(model, n):
        clock.now += next(seen)                          # CPA's own sweep before it hands the error back
        return stream([BUSY_EVENT])

    fake = FakeCpa(cpa_text, monkeypatch, answer)
    t0 = clock.now
    neon = run(cpa_text, tmp_path, "judge-1")
    neon_s = clock.now - t0
    assert neon["rc"] == 1 and len(fake.asked) == 2
    fake.answer = lambda model, n: (setattr(clock, "now", clock.now + 48.6), stream(GOOD_EVENTS))[1]    # Hydrogen: 48.6 s
    assert run(cpa_text, tmp_path, "judge-1-fallback", model="gemini-4-hydrogen")["rc"] == 0
    total = clock.now - t0
    assert neon_s < 400 and total < 480, (neon_s, total)       # old client: 1932 s and 1981 s
    assert neon["busy_window"]["probed"] is True


# ----- the PROCESS record -------------------------------------------------------------------------------------------------
class Scripted:
    def __init__(self, neon_record):
        self.neon = neon_record
        self.calls: list[str] = []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, **_extra):
        self.calls.append(model)
        if model == NEON:
            return {"call_id": call_id, "model": model, "effort": effort, "stream": True, **self.neon}
        return {"call_id": call_id, "model": model, "effort": effort, "stream": True, "rc": 0, "complete": True,
                "elapsed_s": 48.6, "attempts": 1, "response_text": '{"ok": true}'}


def test_the_fallback_record_says_how_often_and_how_long_the_first_model_was_asked(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")      # the Neon-first route (the default asks Sol first since 12-12)
    last_error = "TERMINAL error: " + json.dumps(BUSY_EVENT["error"], ensure_ascii=False)
    cpa = Scripted({"rc": 1, "complete": False, "reason": last_error, "elapsed_s": 1931.9, "attempts": 10,
                    "budget_attempts": 10, "response_text": "", "stderr_tail": "CPA_NOT_COMPLETE " + last_error})
    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=cpa)
    rec = _ask_cpa(ctx, "title-judge", "提示词", purpose="title-judge")
    assert _cpa_ok(rec) and rec["model"] == "gemini-4-hydrogen" and rec["fallback_from"] == NEON
    note = rec["fallback_note"]
    assert "已试 10 次、累计 1931.9 s" in note and "upstream_overloaded" in note and "改用 gemini-4-hydrogen" in note


def test_a_call_the_window_stopped_before_asking_is_not_reported_as_tried(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")      # the Neon-first route (the default asks Sol first since 12-12)
    why = "CPA_BUSY_WINDOW: the shared budget of 10 busy answers is spent, window until 2026-12-05T23:30:00Z, not asked"
    cpa = Scripted({"rc": 1, "complete": False, "reason": why, "elapsed_s": 6.0, "attempts": 0, "budget_attempts": 0,
                    "response_text": "", "stderr_tail": "CPA_NOT_COMPLETE " + why,
                    "busy_window": {"started_inside": True, "probed": False, "refused": why, "window_until": None}})
    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=cpa)
    note = _ask_cpa(ctx, "title-judge", "提示词", purpose="title-judge")["fallback_note"]
    assert "已试 0 次" in note and "繁忙窗口内只探测 1 次" in note and "budget of 10" in note


def test_spent_line_counts_the_requests_of_every_re_ask():
    assert spent_line(3, 12.34, {"attempts": 1}) == "；已试 3 次、累计 12.3 s"


def test_adapter_hands_the_busy_window_record_on_and_uploads_the_module(tmp_path):
    payload = {"complete": False, "reason": "TERMINAL error: x", "attempts": 2, "budget_attempts": 2, "http_log": [],
               "busy_window": {"started_inside": False, "probed": True, "refused": "CPA_BUSY_WINDOW: the probe was busy too",
                               "window_until": 1.0}}
    got = adapters._decode_cpa_result(call_id="c", prompt_text="p", model=NEON, effort="medium", payload=payload, rc=1,
                                      elapsed_s=300.0, stderr="")
    assert got["busy_window"]["probed"] is True
    assert adapters.BUSY_WINDOW_SCRIPT == adapters.CPA_TEXT_SCRIPT.with_name("cpa_busy_window.py") and adapters.BUSY_WINDOW_SCRIPT.is_file()
