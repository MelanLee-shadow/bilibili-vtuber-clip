"""A call stuck on one overloaded backend (12-05 23:36-00:03Z, hn arm, gemini-4-neon): about nine HTTP 200 answers in a row whose
stream ends in an `error` event 503 upstream_overloaded.  CPA's session affinity rebinds only when the quota is spent, never
on overload, so every retry lands on the same backend; Sol had none of it.  The fixture keeps the recorded shape only (status
codes, error body, durations): no key, auth value or request id."""
from __future__ import annotations

import hashlib
import json
import re
import types
from pathlib import Path

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters as ad
from src.autoslice.manual_lane.adapters import RemoteResult, SshCpaJudge
from src.autoslice.manual_lane.step_io import _ask_cpa, _cpa_ok
from tests.manual_lane.fakes import FakeRemote, make_ctx
from tests.manual_lane.test_cpa_busy_window import NEON, FakeCpa, busy_window, cpa_text, run, stream  # noqa: F401

STICKY = json.loads((Path(__file__).resolve().parents[1] / "fixtures/cpa_sticky_busy_http_log.json").read_text(encoding="utf-8"))


def _sticky_rows() -> list[dict]:
    reason = "TERMINAL error: " + json.dumps(STICKY["error"], ensure_ascii=False)
    return [{"status": "FINISHED", "http": 200, "chars": 0, "complete": False, "seconds": s,
             "provider_error": {"code": 503, "type": None}, "reason": reason} for s in STICKY["seconds"]]


def test_an_http_200_whose_stream_says_503_is_the_same_busy_as_a_real_503(cpa_text):  # noqa: F811
    """Not a success (HTTP 200), not a format error: the same typed busy result for both durations the classifier gives it."""
    for row in _sticky_rows():
        assert cpa_text.busy_window.is_busy_result(row, cpa_text.row_kind(row), pfc) is True, row["seconds"]
    real_503 = {"status": "FINISHED", "http": 503, "body": '{"error": {"code": "upstream_overloaded"}}', "seconds": 2.0}
    assert cpa_text.busy_window.is_busy_result(real_503, cpa_text.row_kind(real_503), pfc) is True


def test_a_call_stuck_on_one_backend_stops_after_two_asks_and_leaves_the_rest_to_the_next_channel_and_model(  # noqa: F811
        cpa_text, tmp_path, monkeypatch):
    """The fixture's stream every time: the old client asked all ten tries on the backend CPA's session affinity keeps.
    Now: the first ask, one probe, and the call ends busy; agy and the fallback model get the rest (step_io._ask_cpa) and
    the window keeps the next calls from sticking too."""
    fake = FakeCpa(cpa_text, monkeypatch, lambda model, n: stream([{"type": "error", "error": STICKY["error"]}]))
    doc = run(cpa_text, tmp_path, "sticky")
    assert len(fake.asked) == 2 and doc["attempts"] == 2 and doc["budget_attempts"] == 2
    assert doc["complete"] is False and doc["reason"].startswith("TERMINAL error: ")
    assert [row.get("busy") for row in doc["http_log"]] == [True, True]
    assert busy_window()["kind"] == pfc.UPSTREAM_BUSY


def test_after_a_busy_ending_the_fallback_model_is_asked_agy_first_then_cpa(tmp_path, monkeypatch):
    """REQUIREMENTS §8 on the real remote body: the busy model's own channels (agy first, CPA after) are over, then the
    fallback model runs its own agy -> CPA, in the one order (the new module is uploaded with the client)."""
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")      # the Neon-first route (the default asks Sol first since 12-12)
    monkeypatch.setattr(ad, "layout", lambda: types.SimpleNamespace(cpa_journal_dir="/j"))
    monkeypatch.setattr(ad, "root_script", lambda cmd, *, env, owned=None, **_kw: f"CPA_STEP[{cmd}]\n")
    bodies: list[str] = []
    puts: list[str] = []

    class Remote:
        def put(self, local, remote_path):
            puts.append(Path(remote_path).name)

        def run_script(self, *, name, body, timeout):
            if not name.startswith("cpa-read-"):
                bodies.append(body)
                return RemoteResult(0 if "--fallback" in name else 1, "", "")
            fallback = "fallback" in name
            flag = lambda f: re.search(rf"{f} (\S+)", bodies[-1]).group(1)       # what the client was asked, from its command line
            payload = {"model": flag("--model"), "effort": flag("--effort"), "stream": True,
                       "max_output_tokens": int(re.search(r"--max-tokens (\d+)", bodies[-1]).group(1))
                       if "--max-tokens" in bodies[-1] else 16000,
                       "prompt_sha256": hashlib.sha256(ad._wire_prompt("提示").encode()).hexdigest()}
            payload.update({"complete": True, "text": '{"ok": true}', "attempts": 1} if fallback else
                           {"complete": False, "reason": "TERMINAL error: upstream_overloaded", "attempts": 2,
                            "budget_attempts": 2, "http_log": _sticky_rows()[:2],
                            "busy_window": {"started_inside": False, "probed": True,
                                            "refused": "CPA_BUSY_WINDOW: the probe was busy too", "window_until": 1.0}})
            return RemoteResult(0, json.dumps(payload), "")

    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=SshCpaJudge(Remote()))
    rec = _ask_cpa(ctx, "title-judge", "提示", purpose="title-judge")
    assert _cpa_ok(rec), (rec.get("reason"), rec.get("stderr_tail"))
    assert rec["model"] == "gemini-4-hydrogen" and rec["fallback_from"] == NEON
    assert len(bodies) == 2 and all("if ! MANUAL_LANE_AGY_FIRST=1" in b and "agy_cli.py text" in b for b in bodies)
    assert all(b.index("agy_cli.py text") < b.index("CPA_STEP[") for b in bodies), "agy before CPA, for both models"
    assert "--model gemini-4-hydrogen" in bodies[1] and "--model gemini-4-neon" in bodies[0]
    assert puts.count("cpa_busy_window.py") == 2 and "已试 2 次" in rec["fallback_note"]
