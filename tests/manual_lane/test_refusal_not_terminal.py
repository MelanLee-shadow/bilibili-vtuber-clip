"""A refusal of the channel or the account is not a terminal answer: a resume asks again (REQUIREMENTS section 8, 12-06).

Witness (semantictalk_1533470_1748520_12021200_m, step 9 `review-wide-held-2`): Sol and its fallback answered HTTP 403
(balance), the failed call was kept in the state's review record and the out.json; after the balance came back the resume
replayed that record and never asked.  The same relation is checked here for every reader of a recorded call: the state record
(focused_retry.may_resume_focused), the remote out.json read back by recover_cpa_terminal, and the clients' own reuse of an
earlier out.json (cpa_text.py, agy_cli.py), with a real adapter and a fake transport.  No network."""
from __future__ import annotations

import email.message
import importlib.util
import io
import json
import urllib.error
from pathlib import Path

import pytest
import test_cpa_terminal_recovery as tcr
from test_cpa_terminal_recovery import _start
from test_review_doubt_authority import _row

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters, doubt_policy, stage_package as sp
from src.autoslice.manual_lane.adapters import CPA_TEXT_TRIES, is_terminal_answer
from src.autoslice.manual_lane.focused_retry import may_resume_focused
from src.autoslice.manual_lane.runner import run_clip

QUOTA_BODY = json.dumps({"error": {"code": "insufficient_user_quota", "type": "insufficient_quota",
                                   "message": "balance"}})


@pytest.fixture(autouse=True)
def _channel_windows_are_this_test_s_own():
    """The session shares one window directory; a refusal here must not close a channel for other tests."""
    def clear():
        for path in pfc.window_dir().glob("*"):
            if path.is_file():
                path.unlink()
    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def _isolate_from_post_review_listening(monkeypatch):
    """As in test_cpa_terminal_recovery: keep the controls on the original request."""
    monkeypatch.setattr(sp, "_finish_or_wide", lambda ctx, record, process:
                        sp._finish(ctx, cpa=record["cpa"], process=process))


class RefusingRemote(tcr.SseRemote):
    """tcr.SseRemote whose n-th request is answered by the scripted HTTP failure instead of a stream."""
    plan: list = []

    def _urlopen(self, request, timeout):
        item = self.plan.pop(0) if self.plan else None
        if item is None:
            return super()._urlopen(request, timeout)
        self.requests.append(json.loads(request.data))
        code, body = item
        raise urllib.error.HTTPError("https://cpa.invalid/v1/responses", code, "refused", email.message.Message(),
                                     io.BytesIO(body.encode()))


def _failed_event(ctx, reason, attempts, budget, **extra):
    event = next(c for c in ctx.state.data["review"]["cpa"] if c["call_id"] == "review-held")
    event.update(rc=1, complete=False, reason=reason, attempts=attempts, budget_attempts=budget,
                 stderr_tail=reason, **extra)
    ctx.state.save()
    return event


# ---- the state's record of a failed call ------------------------------------------------------------------------------
WITNESS = dict(reason="HTTP 403", attempts=1, budget=1, fallback_from="gpt-6.2-sol",
               fallback_reason="CPA_QUOTA_REFUSED: HTTP 403 insufficient_user_quota",
               stderr_tail="CPA_FALLBACK_FAILED: 原模型 gpt-6.2-sol 额度不足；回退模型 gemini-4-neon 也不可用（HTTP 403）")


def test_state_record_of_the_witness_two_403_is_asked_again(tmp_path, monkeypatch):
    ctx, steps, _, remote, _ = tcr._start(tmp_path, monkeypatch)
    event = _failed_event(ctx, WITNESS["reason"], 1, 1, fallback_from=WITNESS["fallback_from"],
                          fallback_reason=WITNESS["fallback_reason"])
    event["stderr_tail"] = WITNESS["stderr_tail"]
    ctx.state.save()
    before = len(remote.requests)
    outcome = run_clip(ctx, steps)
    assert outcome.stopped_at is None, outcome
    assert len(remote.requests) == before + 1                       # the question went out again, once
    saved = next(c for c in ctx.state.data["review"]["cpa"] if c["call_id"] == "review-held")
    assert saved["complete"] is True and not doubt_policy.is_hold(_row(ctx))


@pytest.mark.parametrize(("reason", "attempts", "budget"), [
    ("HTTP 429", 3, 3),                                               # another failure kind, same call
    ("HTTP 503", 2, 2),
    ("HTTP 402", 1, 1),
    ("ERROR TimeoutError", 4, 4),
    ("CPA_QUOTA_REFUSED: channel window open (balance insufficient_user_quota) until 2026-12-05T04:24:00Z, not asked", 0, 0),
])
def test_state_record_of_any_channel_failure_is_asked_again(tmp_path, monkeypatch, reason, attempts, budget):
    ctx, steps, _, remote, _ = tcr._start(tmp_path, monkeypatch)
    _failed_event(ctx, reason, attempts, budget)
    before = len(remote.requests)
    assert run_clip(ctx, steps).stopped_at is None
    assert len(remote.requests) == before + 1


@pytest.mark.parametrize(("reason", "attempts", "budget"), [
    ("HTTP 401", 1, 1),                                               # the request's own fault: not asked again
    ("HTTP 400", 1, 1),
    ("ERROR TimeoutError", CPA_TEXT_TRIES, CPA_TEXT_TRIES),           # unknown outcomes used the bound up
    ("HTTP 403", CPA_TEXT_TRIES + 3, CPA_TEXT_TRIES),
])
def test_state_record_that_is_not_a_channel_failure_or_is_out_of_budget_stays_stopped(tmp_path, monkeypatch, reason,
                                                                                      attempts, budget):
    ctx, steps, _, remote, _ = tcr._start(tmp_path, monkeypatch)
    _failed_event(ctx, reason, attempts, budget)
    before = len(remote.requests)
    outcome = run_clip(ctx, steps)
    assert outcome.stopped_at == 9 and outcome.reason == "CPA_CALL_FAILED" and len(remote.requests) == before


def test_the_bound_is_the_clients_budget_not_a_reset_by_the_resume():
    assert may_resume_focused({"reason": "ERROR TimeoutError", "attempts": 9, "budget_attempts": CPA_TEXT_TRIES - 1})
    assert not may_resume_focused({"reason": "ERROR TimeoutError", "attempts": 9, "budget_attempts": CPA_TEXT_TRIES})
    assert not may_resume_focused({"reason": "ERROR TimeoutError", "attempts": 99, "budget_attempts": 99})


# ---- the remote out.json of a call whose state was not saved -------------------------------------------------------------
def _crash_with_refusal(tmp_path, monkeypatch, code=403, body=QUOTA_BODY):
    """The focused call is refused (out.json = the failed record), then the process dies before the state saves it."""
    monkeypatch.setattr(tcr, "SseRemote", RefusingRemote)
    RefusingRemote.plan = [None, (code, body)]                         # the main review is answered, the focused call refused
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    doc = json.loads(remote.files["/r/clip/cpa/review-held.out.json"])
    assert doc["complete"] is False and doc["reason"].startswith("CPA_QUOTA_REFUSED")
    assert not any(c.get("call_id") == "review-held" and "rc" in c for c in ctx.state.data["review"]["cpa"])
    return ctx, steps, remote


def test_remote_out_json_of_a_refusal_is_not_reused_when_the_channel_is_back(tmp_path, monkeypatch):
    ctx, steps, remote = _crash_with_refusal(tmp_path, monkeypatch)
    asked = len(remote.requests)
    for path in pfc.window_dir().glob("*"):                            # the refusal's window ran out: the balance is back
        path.unlink()
    outcome = run_clip(ctx, steps)
    assert outcome.stopped_at is None, outcome
    assert len(remote.requests) == asked + 1 and remote.requests[-1]["model"] == "gpt-6.2-sol"
    assert json.loads(remote.files["/r/clip/cpa/review-held.out.json"])["complete"] is True


def test_an_open_window_still_stops_the_request_the_resume_wants_to_send(tmp_path, monkeypatch):
    ctx, steps, remote = _crash_with_refusal(tmp_path, monkeypatch)
    asked = len(remote.requests)
    assert pfc.window_until(pfc.channel_key("cpa", "gpt-6.2-sol")) is not None
    run_clip(ctx, steps)
    assert all(r["model"] != "gpt-6.2-sol" for r in remote.requests[asked:])       # nothing went to the closed channel
    doc = json.loads(remote.files["/r/clip/cpa/review-held.out.json"])
    assert doc["complete"] is False and "channel window open" in doc["reason"] and doc["reason"].endswith("not asked")
    for path in pfc.window_dir().glob("*"):
        path.unlink()
    asked = len(remote.requests)
    assert run_clip(ctx, steps).stopped_at is None
    assert [r["model"] for r in remote.requests[asked:]] == ["gpt-6.2-sol"]


def test_an_empty_remote_out_json_is_asked_again(tmp_path, monkeypatch):
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    remote.files["/r/clip/cpa/review-held.out.json"] = b""
    before = len(remote.requests)
    assert run_clip(ctx, steps).stopped_at is None and len(remote.requests) == before + 1


@pytest.mark.parametrize("mutation", [{"complete": False}, {"text": "  "}, {"complete": False, "reason": "HTTP 503"}])
def test_a_matching_out_json_that_is_not_a_whole_answer_is_asked_again(tmp_path, monkeypatch, mutation):
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    path = "/r/clip/cpa/review-held.out.json"
    remote.files[path] = json.dumps({**json.loads(remote.files[path]), **mutation}, ensure_ascii=False).encode()
    before = len(remote.requests)
    assert run_clip(ctx, steps).stopped_at is None and len(remote.requests) == before + 1


def test_control_a_whole_terminal_is_still_reused_without_a_request(tmp_path, monkeypatch):
    ctx, steps, _, remote, _ = _start(tmp_path, monkeypatch)
    before = len(remote.requests)
    assert run_clip(ctx, steps).stopped_at is None and len(remote.requests) == before    # recovered, nothing asked


# ---- the clients' own reuse of an earlier out.json ---------------------------------------------------------------------
def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("doc", "reused"), [
    ({"complete": True, "text": "答"}, True),
    ({"complete": True, "text": " "}, False),
    ({"complete": True, "text": None}, False),
    ({"complete": False, "text": "", "reason": "CPA_QUOTA_REFUSED: HTTP 403"}, False),
    ({"complete": False, "text": "半截", "reason": "ERROR TimeoutError"}, False),
    ({"complete": False, "text": "", "reason": "CPA_QUOTA_REFUSED: channel window open (balance) until x, not asked"}, False),
])
def test_every_reader_of_an_out_json_agrees_what_is_terminal(tmp_path, monkeypatch, doc, reused):
    import hashlib
    cpa_text = _load(adapters.CPA_TEXT_SCRIPT, "cpa_text_rr")
    agy_cli = _load(adapters.AGY_CLI_SCRIPT, "agy_cli_rr")
    prompt_text = "问题\n"
    prompt, out, journal = tmp_path / "p.txt", tmp_path / "o.json", tmp_path / "j"
    journal.mkdir()
    prompt.write_text(prompt_text, encoding="utf-8")
    full = {"model": "gpt-6.2-sol", "effort": "medium", "stream": True, "max_output_tokens": 16000,
            "prompt_sha256": hashlib.sha256(prompt_text.encode()).hexdigest(), "attempts": 0, "http_log": [], **doc}
    out.write_text(json.dumps(full), encoding="utf-8")
    assert is_terminal_answer(full) is reused
    assert (agy_cli._matches_previous_terminal(out, prompt_text, model="gpt-6.2-sol", effort="medium",
                                               max_tokens=16000) is not None) is reused
    asked = []

    def urlopen(req, timeout):
        asked.append(req)
        event = {"type": "response.completed", "response": {"status": "completed", "output_text": "完整"}}
        return io.BytesIO(("data: " + json.dumps(event) + "\n").encode())

    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(cpa_text.time, "sleep", lambda _s: None)
    args = [str(prompt), str(out), "--model", "gpt-6.2-sol", "--effort", "medium", "--stream",
            "--journal-dir", str(journal), "--logical-id", "a" * 64]
    assert cpa_text.main(args) == 0
    assert (not asked) is reused


def test_the_client_asks_again_over_an_empty_out_json(tmp_path, monkeypatch):
    cpa_text = _load(adapters.CPA_TEXT_SCRIPT, "cpa_text_rr_empty")
    prompt, out, journal = tmp_path / "p.txt", tmp_path / "o.json", tmp_path / "j"
    journal.mkdir()
    prompt.write_text("问题\n", encoding="utf-8")
    out.write_text("", encoding="utf-8")
    asked = []

    def urlopen(req, timeout):
        asked.append(req)
        event = {"type": "response.completed", "response": {"status": "completed", "output_text": "完整"}}
        return io.BytesIO(("data: " + json.dumps(event) + "\n").encode())

    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", urlopen)
    args = [str(prompt), str(out), "--model", "gpt-6.2-sol", "--effort", "medium", "--stream",
            "--journal-dir", str(journal), "--logical-id", "b" * 64]
    assert cpa_text.main(args) == 0 and len(asked) == 1
    assert Path(out).read_text() and json.loads(out.read_text())["complete"] is True
