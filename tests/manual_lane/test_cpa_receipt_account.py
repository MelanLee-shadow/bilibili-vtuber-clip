"""Every CPA text call's receipt carries a per-clip salted tag of the upstream account that answered and the model the
upstream reported; the raw account segment is recorded nowhere (44-models.md; the last test walks every receipt the lane makes,
text and vision); none of it enters the request identity or the journal's reuse key."""
import hashlib
import importlib.util
import io
import itertools
import json
import re
import shlex
import threading
import urllib.error

import pytest

from assets.manual_lane.remote import cpa_text, listen_windows as lw
from fakes import FakeRemote, make_ctx
from src.autoslice import cpa_gemini_client, provider_failure_class as pfc
from src.autoslice.manual_lane import adapters, cost_receipts, step3_evidence, step3_materials, step_io, subtitle_models

PROMPT, MODEL = "合成问题\n两格  留着", "gemini-4-neon"
# What main computes for this call: sha256 of [call_id, model, effort, material hash].  Neither option may change it.
MAIN_REQUEST_ID = "2ae1713e56f8f233c30419700d7ca640d24d142f1d2a6c6844a078e58947b42a"
RAW = "0123456789abcdef"
REPORTED = "gemini-4-neon-2026-12"
TAG = hashlib.sha256(f"clip\n{RAW}".encode()).hexdigest()[:8]
LISTEN_MODEL = "Gemini 4 Hydrogen (Low)"
HEARD = {"promptTokenCount": 1689, "candidatesTokenCount": 106, "promptTokensDetails": [
    {"modality": "TEXT", "tokenCount": 1278}, {"modality": "AUDIO", "tokenCount": 411}]}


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


def test_every_text_call_carries_the_clips_salt_and_never_asks_for_the_raw_segment(mode):
    _event, command = _ask(_receipt())
    assert command.count("--route-salt") == 1 and command[command.index("--route-salt") + 1] == "clip"
    assert RAW not in command and not any("auth" in word for word in command)      # 44-models.md: the raw account segment is not recorded, in any mode


def test_salt_is_the_clip_directory_name_the_same_within_a_clip_and_different_between_clips(mode):
    salts = [_ask(_receipt(), remote_dir=d)[1] for d in ("/w/2026-12-07/clip-a", "/w/2026-12-07/clip-a", "/w/2026-12-07/clip-b")]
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
    assert cpa_text.main(args) == 0                                           # an older receipt: no salt
    keys = sorted(p.name for p in journal.iterdir())
    assert cpa_text.main(args + ["--route-salt", "clip"]) == 0                # the same request, now with it
    assert sorted(p.name for p in journal.iterdir()) == keys
    assert MAIN_REQUEST_ID + ".json" in keys and len(sent) == 1               # reused, not asked again


def test_event_returned_to_the_caller_carries_the_tag_and_the_reported_model_from_the_receipt(mode):
    log = [{"attempt": 1, "status": "FINISHED", "http": 503, "route_tag": "ffffffff"},
           {"attempt": 2, "status": "FINISHED", "http": 200, "complete": True, "route_tag": TAG, "reported_model": REPORTED}]
    event, _command = _ask(_receipt(http_log=log))
    assert (event["route_tag"], event["reported_model"]) == (TAG, REPORTED)
    assert "auth_index" not in event                                          # a lane command never asks for the raw segment


def test_an_older_receipt_that_carries_the_raw_segment_still_loads_and_the_event_does_not_pass_it_on(mode):
    log = [{"attempt": 1, "status": "FINISHED", "http": 200, "complete": True, "auth_index": RAW, "route_tag": TAG}]
    event, _command = _ask(_receipt(http_log=log))
    assert event["route_tag"] == TAG and "auth_index" not in event
    assert cost_receipts.receipt_attribution(_receipt(http_log=log)) == {"route_tag": TAG}      # the cost projection leaves the old field behind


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
    text2, row = _run(tmp_path, "f")
    assert {"route_tag", "auth_index", "reported_model"}.isdisjoint(row) and RAW not in text2          # no salt: no route at all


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
    assert pfc.route_tag("clip", {}) == "UNKNOWN" and pfc.route_tag("clip", {"X-CPA-TRACE-ID": "tr-xyz-end"}) == "UNKNOWN"
    _env(monkeypatch, lambda _request, timeout: _reply(None))
    assert _run(tmp_path, "g", "--route-salt", "clip")[1]["route_tag"] == "UNKNOWN"


def test_a_receipt_from_the_real_client_reaches_the_cost_projection(tmp_path, monkeypatch):
    _env(monkeypatch, lambda _request, timeout: _reply(RAW))
    cpa = tmp_path / "2026-12-07" / "clip" / "cpa"
    cpa.mkdir(parents=True)
    (cpa / "c-001.prompt.txt").write_text("test\n")
    assert cpa_text.main([str(cpa / "c-001.prompt.txt"), str(cpa / "c-001.out.json"), "--stream",
                          "--route-salt", "clip"]) == 0
    row = cost_receipts._collect(tmp_path, {"2026-12-07/clip": ["c-001"]})["2026-12-07/clip"]["c-001"][0]
    assert (row["route_tag"], row["reported_model"]) == (TAG, REPORTED) and "auth_index" not in row


def _everywhere(value):
    """Every key and every string inside a nested record or command line."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _everywhere(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _everywhere(item)
    elif isinstance(value, str):
        yield value


def test_no_lane_receipt_route_attempt_or_command_line_carries_the_raw_account_segment(mode, tmp_path, monkeypatch):
    """44-models.md: the lane records a route only as the per-clip salted tag.  Walks what the lane's ordinary paths make, text
    (the command it builds, the receipt the real client writes from that command, the event handed back) and vision (the
    environment its command exports, the route_attempts the real client records, ok and refused)."""
    seen = []
    event, command = _ask(_receipt(http_log=[{"attempt": 1, "status": "FINISHED", "http": 200, "complete": True,
                                              "route_tag": TAG, "reported_model": REPORTED}]))
    seen += [command, event]
    _env(monkeypatch, lambda _request, timeout: _reply(RAW))
    salt = command[command.index("--route-salt") + 1]
    seen.append(json.loads(_run(tmp_path, "lock", "--route-salt", salt)[0]))

    monkeypatch.setenv("MANUAL_LANE_SUBTITLE_HYBRID", "1")                    # the vision route that records route_attempts
    exports = step3_materials.hybrid_vision_command("run-vision", "/w/2026-12-07/clip").rsplit(";", 1)[0]
    for assignment in (w for part in exports.split(";") for w in shlex.split(part)[1:]):
        monkeypatch.setenv(*assignment.split("=", 1))
    module = importlib.util.module_from_spec(spec := importlib.util.spec_from_file_location("lock_pick_frame", step_io.REMOTE_TOOLS / "pick_frame.py"))
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_agy_ask", lambda *_: None)
    monkeypatch.setattr(module, "MODEL", "gemini-4-hydrogen")
    monkeypatch.setattr(module, "FALLBACK_MODEL", "")
    answered = {"status": "completed", "output_text": "看清", "model": REPORTED, "usage": {"total_tokens": 3}}
    for failure in (None, urllib.error.HTTPError("https://cpa.invalid", 400, "bad", {"X-CPA-TRACE-ID": f"tr-{RAW}-end"}, io.BytesIO(b"{}"))):
        def respond(_request, timeout, failure=failure):
            if failure:
                raise failure
            reply = io.BytesIO(json.dumps(answered).encode())
            reply.headers = {"X-CPA-TRACE-ID": f"tr-{RAW}-end"}
            return reply
        monkeypatch.setattr(module.urllib.request, "urlopen", respond)
        try:
            module.ask("https://cpa.invalid/v1", "test-only", "image", "q", kind="lock")
        except (RuntimeError, urllib.error.HTTPError):        # the refused call raises: its route attempt is recorded all the same
            pass
    seen.append(module.CALLS)

    assert not [w for w in _everywhere(seen) if RAW in w or "auth_index" in w or "capture-auth" in w]
    attempts = [row for call in module.CALLS for row in call["route_attempts"]]
    assert len(attempts) == 2 and {row["route_tag"] for row in attempts} == {TAG}


def _listen_flags(tmp_path, remote_dir="/r/clip"):
    """The option words the lane's own listening step puts on the command it sends to the media host."""
    remote = FakeRemote(on_script=lambda *_: adapters.RemoteResult(0, "", ""))
    ctx = make_ctx(tmp_path, remote=remote, cpa=None, remote_dir=remote_dir)
    step3_evidence._listen_once(ctx, "L2", [{"win": "C000", "audio": [0.0, 8.0], "core": [0.5, 7.5], "tempo": 1.0}],
                                [{"name": LISTEN_MODEL, "slug": "38m"}])
    body = next(body for name, body in remote.scripts if name == "s3-listen-L2")
    command = next(line for line in body.splitlines() if "listen_windows.py" in line)
    return re.findall(r"\s(--[\w=-]+)", command.split("listen_windows.py", 1)[1])


def test_the_native_gemini_listening_channel_records_no_raw_account_segment(tmp_path, monkeypatch):
    """44-models.md for the channel that asks Gemini with the clip's audio (cpa_gemini_client, through listen_windows): the
    options the lane puts on the media-host command go through listen_windows.main and run unchanged; the ledger rows (an
    answer and refusals) and the listen receipt the real client writes keep the billing tier (read in process) and the clip's
    salted tag, not the segment or the trace id."""
    flags = _listen_flags(tmp_path / "ctx")
    assert flags == ["--route-salt=clip"]
    for name, value in {cpa_gemini_client.ENABLE_ENV: "1", "CPA_BASE_URL": "https://fake-cpa.invalid", "CPA_API_KEY": "synthetic-token",
                        "AUTOSLICE_CPA_GEMINI_LEDGER": str(tmp_path / "ledger.jsonl"),
                        "AUTOSLICE_CPA_GEMINI_AUTH_TIERS": json.dumps({RAW: "paid"})}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(lw, "_load_agy_cli", lambda: None)                    # the CPA leg only
    monkeypatch.setattr(lw.time, "sleep", lambda _s: None)
    trace = {"X-CPA-TRACE-ID": f"1765-{RAW}-request"}
    refusals = itertools.repeat(urllib.error.HTTPError("https://fake-cpa.invalid", 503, "busy", trace, io.BytesIO(b"{}")))
    answers = itertools.chain([None], refusals)                               # the first request is answered, the rest refused
    lock = threading.Lock()

    def respond(_request, **_kw):
        with lock:
            failure = next(answers)
        if failure:
            raise failure
        reply = io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": '{"lines": [{"start_s": 0.4, "text": "好"}]}'}]}}],
                                       "usageMetadata": HEARD, "modelVersion": "gemini-4-hydrogen"}).encode())
        reply.status, reply.headers = 200, trace
        return reply

    monkeypatch.setattr(cpa_gemini_client, "_open", respond)
    out, real_run = tmp_path / "out", lw.run

    def excerpt(win, _cut, audio_dir):
        mp3 = audio_dir / f"{win['win']}.mp3"
        mp3.write_bytes(b"\xff\xf3fake-mp3-frames")
        return mp3

    monkeypatch.setattr(lw, "run", lambda *a, **k: real_run(*a, excerpt_fn=excerpt, probe_ask=lambda _name: None, **k))
    files = {"windows": [{"win": w, "audio": [0.0, 8.0], "core": [0.5, 7.5], "tempo": 1.0} for w in ("C000", "C001")],
             "models": [{"name": LISTEN_MODEL, "slug": "38m"}]}
    for name, value in files.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    (tmp_path / "prompt.md").write_text("听")
    lw.main(["listen_windows.py", *(str(tmp_path / n) for n in ("windows.json", "cut.mp4")), str(out),
             str(tmp_path / "prompt.md"), str(tmp_path / "models.json"), *flags])
    ledger = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    receipts = [json.loads(p.read_text()) for p in sorted((out / "audio").glob("*.receipt.json"))]
    assert not [w for w in _everywhere([ledger, receipts]) if RAW in w or "auth_index" in w or "trace_id" in w or "1765-" in w]
    terminal = [row for row in ledger if row["status"] != "DISPATCH_RESERVED"]
    assert {row["status"] for row in terminal} == {"RESPONDED", "HTTP_ERROR"}
    assert {(row["key_tier"], row["route_tag"]) for row in terminal} == {("paid", TAG)}   # the tier is still computed in process
    assert [r["route_tag"] for r in receipts] == [TAG]                        # a refusal leaves no listen receipt, only its ledger row


def test_a_call_without_the_clips_salt_records_the_tier_and_no_route(tmp_path):
    env = {cpa_gemini_client.ENABLE_ENV: "1", "CPA_BASE_URL": "https://fake-cpa.invalid", "CPA_API_KEY": "synthetic-token",
           "AUTOSLICE_CPA_GEMINI_LEDGER": str(tmp_path / "ledger.jsonl"), "AUTOSLICE_CPA_GEMINI_AUTH_TIERS": json.dumps({RAW: "free"})}
    reply = io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": "好"}]}}]}).encode())
    reply.status, reply.headers = 200, {"X-CPA-TRACE-ID": f"1765-{RAW}-request"}
    cpa_gemini_client.generate(prompt="q", model="gemini-4-hydrogen", purpose="offline", environment=env, opener=lambda *_a, **_k: reply)
    row = json.loads((tmp_path / "ledger.jsonl").read_text().splitlines()[-1])
    assert row["key_tier"] == "free" and "route_tag" not in row                  # same rule as the text path: no salt, no route
    assert not [w for w in _everywhere(row) if RAW in w or "auth_index" in w or "trace_id" in w]


def test_an_older_ledger_row_and_listen_receipt_that_carry_the_raw_fields_still_load(tmp_path):
    old = {"schema_version": "cpa-gemini-attempt.v1", "status": "RESPONDED", "http_status": 200, "key_tier": "paid",
           "auth_index": RAW, "trace_id": f"1765-{RAW}-request", "usage": HEARD}
    stem = tmp_path / "audio" / "C000.0123456789ab"
    stem.parent.mkdir()
    stem.with_name(stem.name + ".receipt.json").write_text(json.dumps(old))
    assert pfc.receipt_audio_check(old, seconds=8.0, prompt_text="x")["verdict"] != pfc.NOT_CONSUMED
    assert lw._read(stem.with_name(stem.name + ".receipt.json"))["key_tier"] == "paid"
