"""Every CPA text call's receipt carries a per-clip salted tag of the upstream account that answered and the model the
upstream reported; the raw account segment is recorded only in the hybrid subtitle steps; none of it enters the request
identity or the journal's reuse key."""
import hashlib
import io
import json
import shlex
import urllib.error

import pytest

from assets.manual_lane.remote import cpa_text
from fakes import FakeRemote
from src.autoslice.manual_lane import adapters, cost_receipts, subtitle_models

PROMPT, MODEL = "合成问题\n两格  留着", "gemini-4-neon"
# What main computes for this call: sha256 of [call_id, model, effort, material hash].  Neither option may change it.
MAIN_REQUEST_ID = "2ae1713e56f8f233c30419700d7ca640d24d142f1d2a6c6844a078e58947b42a"
RAW = "0123456789abcdef"
REPORTED = "gemini-4-neon-2026-12"
TAG = hashlib.sha256(f"clip\n{RAW}".encode()).hexdigest()[:8]


def _receipt(**extra):
    wire = PROMPT + "\n"
    return {"complete": True, "text": "{}", "model": MODEL, "effort": "high", "stream": True,
            "prompt_sha256": hashlib.sha256(wire.encode()).hexdigest(), **extra}


def _ask(receipt, remote_dir="/r/clip"):
    def run(name, _body, _remote):
        return adapters.RemoteResult(0, json.dumps(receipt) if name == "cpa-read-fixed-001" else "", "")

    remote = FakeRemote(on_script=run)
    event = adapters.SshCpaJudge(remote).ask(call_id="fixed-001", prompt_text=PROMPT, model=MODEL, effort="high",
                                             remote_dir=remote_dir)
    script = next(body for name, body in remote.scripts if name == "cpa-fixed-001")
    wrapper = next(line for line in script.splitlines() if " --logical-id " in line and "cpa_text.py" in line)
    return event, shlex.split(shlex.split(wrapper)[-1])


@pytest.fixture(params=["always-on", "off", "hybrid-subtitle-step"])
def mode(request, monkeypatch):
    """Whatever subtitle_models.active() answers, and whichever way the hybrid switch is set."""
    if request.param == "hybrid-subtitle-step":
        monkeypatch.setenv("MANUAL_LANE_SUBTITLE_HYBRID", "1")
        with subtitle_models.running("subtitles"):
            yield request.param
        return
    monkeypatch.setattr(subtitle_models, "active", lambda: request.param == "always-on")
    yield request.param


def test_every_text_call_carries_the_clips_salt_and_the_raw_segment_only_in_the_hybrid_mode(mode):
    _event, command = _ask(_receipt())
    assert command.count("--route-salt") == 1 and command[command.index("--route-salt") + 1] == "clip"
    assert command.count("--capture-auth-index") == (0 if mode == "off" else 1)


def test_salt_is_the_clip_directory_name_the_same_within_a_clip_and_different_between_clips(mode):
    salts = [_ask(_receipt(), remote_dir=d)[1] for d in ("/w/2010-06-11/clip-a", "/w/2010-06-11/clip-a", "/w/2010-06-11/clip-b")]
    values = [c[c.index("--route-salt") + 1] for c in salts]
    assert values == ["clip-a", "clip-a", "clip-b"]


def test_request_identity_is_what_main_computes_and_ignores_both_options(mode):
    ids = {c[c.index("--logical-id") + 1] for c in (_ask(_receipt(), remote_dir=d)[1] for d in ("/r/clip", "/r/other"))}
    assert ids == {MAIN_REQUEST_ID}


def test_the_options_change_neither_the_journal_key_nor_the_reuse_of_a_terminal_answer(tmp_path, monkeypatch):
    sent = []

    def respond(_request, timeout):
        sent.append(1)
        return _reply(RAW)

    _env(monkeypatch, respond)
    prompt, out, journal = tmp_path / "prompt", tmp_path / "out.json", tmp_path / "journal"
    prompt.write_text("test")
    args = [str(prompt), str(out), "--stream", "--journal-dir", str(journal), "--logical-id", MAIN_REQUEST_ID]
    assert cpa_text.main(args) == 0                                           # an older receipt: neither option
    keys = sorted(p.name for p in journal.iterdir())
    assert cpa_text.main(args + ["--route-salt", "clip", "--capture-auth-index"]) == 0       # the same request, now with both
    assert sorted(p.name for p in journal.iterdir()) == keys
    assert MAIN_REQUEST_ID + ".json" in keys and len(sent) == 1               # reused, not asked again


def test_event_returned_to_the_caller_carries_the_tag_and_the_reported_model_from_the_receipt(mode):
    log = [{"attempt": 1, "status": "FINISHED", "http": 503, "route_tag": "ffffffff"},
           {"attempt": 2, "status": "FINISHED", "http": 200, "complete": True, "route_tag": TAG, "reported_model": REPORTED}]
    event, _command = _ask(_receipt(http_log=log))
    assert (event["route_tag"], event["reported_model"]) == (TAG, REPORTED)
    assert "auth_index" not in event                                          # the raw segment is carried only where it was recorded


def test_unknown_stays_unknown_and_no_other_field_is_invented():
    log = [{"attempt": 1, "status": "FINISHED", "http": 200, "complete": True,
            "route_tag": "UNKNOWN", "reported_model": "UNKNOWN", "auth_index": "UNKNOWN"}]
    event, _command = _ask(_receipt(http_log=log))
    assert {"route_tag", "reported_model", "auth_index"}.isdisjoint(event)
    assert {"billing_tier", "key_tier", "channel"}.isdisjoint(event)
    assert cost_receipts.receipt_attribution(_receipt(http_log=[{**log[0], "route_tag": TAG, "complete": False}])) == {}


def _reply(raw, model=REPORTED):
    event = {"type": "response.completed", "response": {"status": "completed", "model": model, "output_text": "完成",
                                                        "usage": {"total_tokens": 7}}}
    reply = io.BytesIO(("data: " + json.dumps(event) + "\n").encode())
    reply.headers = {"X-CPA-TRACE-ID": f"tr-{raw}-end"} if raw else {}
    return reply


def _env(monkeypatch, respond):
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", respond)


def _run(tmp_path, name, *options):
    prompt, out = tmp_path / f"{name}.prompt", tmp_path / f"{name}.out.json"
    prompt.write_text("test\n")
    assert cpa_text.main([str(prompt), str(out), "--stream", *options]) == 0
    return out.read_text(), json.loads(out.read_text())["http_log"][-1]


def test_tag_is_stable_per_salt_differs_between_salts_and_the_receipt_holds_no_raw_segment(tmp_path, monkeypatch):
    _env(monkeypatch, lambda _request, timeout: _reply(RAW))
    (text1, row1), (_t, row2) = _run(tmp_path, "a", "--route-salt", "clip"), _run(tmp_path, "b", "--route-salt", "clip")
    _t, other = _run(tmp_path, "c", "--route-salt", "other-clip")
    assert row1["route_tag"] == row2["route_tag"] == TAG != other["route_tag"]
    assert RAW not in text1 and "auth_index" not in row1                     # only --route-salt: no raw segment anywhere
    assert row1["reported_model"] == REPORTED
    text2, row = _run(tmp_path, "d", "--route-salt", "clip", "--capture-auth-index")
    assert row["auth_index"] == RAW and row["route_tag"] == TAG
    text3, row = _run(tmp_path, "e", "--capture-auth-index")
    assert "route_tag" not in row and row["auth_index"] == RAW
    text4, row = _run(tmp_path, "f")
    assert {"route_tag", "auth_index", "reported_model"}.isdisjoint(row)


def test_tag_is_written_on_error_rows_and_unknown_when_the_segment_is(tmp_path, monkeypatch):
    def refuse(_request, timeout):
        raise urllib.error.HTTPError("https://cpa.invalid", 400, "bad request", {"X-CPA-TRACE-ID": f"tr-{RAW}-end"},
                                     io.BytesIO(b'{"error": {"code": "invalid_request"}}'))

    _env(monkeypatch, refuse)
    prompt, out = tmp_path / "p", tmp_path / "o.json"
    prompt.write_text("test\n")
    assert cpa_text.main([str(prompt), str(out), "--stream", "--route-salt", "clip"]) == 1
    row = json.loads(out.read_text())["http_log"][0]
    assert row["http"] == 400 and row["route_tag"] == TAG and "auth_index" not in row
    assert cpa_text.route_tag("clip", "UNKNOWN") == "UNKNOWN"
    _env(monkeypatch, lambda _request, timeout: _reply(None))
    assert _run(tmp_path, "g", "--route-salt", "clip")[1]["route_tag"] == "UNKNOWN"


def test_a_receipt_from_the_real_client_reaches_the_cost_projection(tmp_path, monkeypatch):
    _env(monkeypatch, lambda _request, timeout: _reply(RAW))
    cpa = tmp_path / "2010-06-11" / "clip" / "cpa"
    cpa.mkdir(parents=True)
    (cpa / "c-001.prompt.txt").write_text("test\n")
    assert cpa_text.main([str(cpa / "c-001.prompt.txt"), str(cpa / "c-001.out.json"), "--stream",
                          "--route-salt", "clip"]) == 0
    row = cost_receipts._collect(tmp_path, {"2010-06-11/clip": ["c-001"]})["2010-06-11/clip"]["c-001"][0]
    assert (row["route_tag"], row["reported_model"]) == (TAG, REPORTED) and "auth_index" not in row
