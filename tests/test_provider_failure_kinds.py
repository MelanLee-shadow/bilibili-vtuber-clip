"""One definition of a call outcome (provider_failure_class.classify_failure) shared by the four model-calling clients, and the
channel window a refusal that will not lift leaves on disk (2010-06-09: one hour at 02:00, 444 repeats of a 403).

The fixture holds every (HTTP status, duration bucket, answer text or not, error-code strings) combination the CPA gateway
produced from 2010-06-03 to 2010-06-09 (tests/fixtures/provider_failure_combos.json, read from the gateway's own log and
usage db).  Each client turns the combination into its own failure shape; all four must give the one kind."""
from __future__ import annotations

import importlib.util
import io
import json
import urllib.error
from pathlib import Path

import pytest

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters

ROOT = Path(__file__).resolve().parents[1]
REMOTE = ROOT / "assets/manual_lane/remote"
DOC = json.loads((ROOT / "tests/fixtures/provider_failure_combos.json").read_text(encoding="utf-8"))
COMBOS = DOC["combos"]
SECONDS = {"lt10s": 2.0, "lt120s": 60.0, "ge120s": 180.0}


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"kinds_{name}", REMOTE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cpa_text, listen_windows, pick_frame, agy_cli = (_load(n) for n in ("cpa_text", "listen_windows", "pick_frame", "agy_cli"))


def expected(combo: dict) -> str:
    """The kind written out from the rules (not from the classifier): a whole answer is OK; a 402/403 or a balance/permission
    code is BALANCE; a 429 or a quota/rate code is QUOTA; no text after 120 s (not a 4xx refusal) is STALL; a 5xx/408 or an
    overload code is UPSTREAM_BUSY; an empty 200 is FILTERED; the rest is OTHER."""
    http, codes = combo["http"], {c.lower() for c in combo["codes"]}
    if combo["has_text"] and 200 <= http < 300:
        return pfc.OK
    if http in (402, 403) or codes & {"insufficient_user_quota", "permission_denied", "permission_error", "out_of_credit"}:
        return pfc.BALANCE
    if http == 429 or codes & {"resource_exhausted", "usage_limit_reached", "rate_limit_error"}:
        return pfc.QUOTA
    long = combo["bucket"] == "ge120s"
    if long and (200 <= http < 300 or http >= 500 or http in (408, 499)):
        return pfc.STALL
    if http >= 500 or http == 408 or codes & {"unavailable", "server_is_overloaded", "service_unavailable_error",
                                              "model_error", "server_error", "deadline_exceeded", "auth_unavailable"}:
        return pfc.UPSTREAM_BUSY
    if 200 <= http < 300 and not codes:
        return pfc.FILTERED
    return pfc.OTHER


def _cpa_text_row(combo: dict) -> dict:
    row = {"attempt": 1, "status": "FINISHED", "http": combo["http"], "seconds": SECONDS[combo["bucket"]],
           "chars": 40 if combo["has_text"] else 0, "complete": combo["has_text"]}
    codes = combo["codes"]
    if codes:
        row["provider_error"] = {"code": codes[0], "type": codes[1] if len(codes) > 1 else None}
        row["reason"] = f"TERMINAL response.failed: {'; '.join(codes)}"
    elif not combo["has_text"] and combo["http"] == 200:
        row["reason"] = "EMPTY_ANSWER"
    return row


def _listen_exc(combo: dict) -> Exception:
    said = f"HTTP {combo['http']} {' '.join(combo['codes'])}".strip()
    exc = RuntimeError("CpaGeminiError") if combo["http"] == 200 else RuntimeError("CPA_GEMINI_HTTP_ERROR")
    exc.said = said if combo["codes"] or combo["http"] != 200 else "empty answer"
    if combo["http"] != 200:
        exc.code = combo["http"]
    return exc


def _pick_frame_kind(combo: dict) -> str:
    body = json.dumps({"error": {"code": (combo["codes"] or [None])[0],
                                 "type": (combo["codes"] + [None, None])[1],
                                 "message": " ".join(combo["codes"])}}).encode()
    return pick_frame.failure_kind(combo["http"] if combo["http"] != 200 else None, body, SECONDS[combo["bucket"]],
                                   " ".join(combo["codes"]) or "CPA vision answer not complete")


def _agy_kind(combo: dict) -> str:
    diag = f"HTTP {combo['http']} {' '.join(combo['codes'])}" if combo["http"] != 200 else (
        " ".join(combo["codes"]) or "empty response in agy SUCCESS payload")
    return agy_cli.failure_kind(diag, SECONDS[combo["bucket"]])


def _label(combo: dict) -> str:
    return f"{combo['http']}/{combo['bucket']}/text={combo['has_text']}/{','.join(combo['codes'])}"


def test_the_fixture_covers_the_window_and_every_kind():
    assert len(COMBOS) >= 90 and DOC["window"] == "2010-06-03..2010-06-09"
    assert {expected(c) for c in COMBOS} == set(pfc.KINDS)


@pytest.mark.parametrize("combo", COMBOS, ids=_label)
def test_the_shared_classifier_gives_the_kind_the_rules_say(combo):
    assert pfc.classify_failure(combo["http"], SECONDS[combo["bucket"]], combo["has_text"], combo["codes"]) == expected(combo)


@pytest.mark.parametrize("combo", COMBOS, ids=_label)
def test_all_four_clients_classify_every_gateway_outcome_alike(combo):
    want = expected(combo)
    assert cpa_text.row_kind(_cpa_text_row(combo)) == want, "cpa_text"
    if combo["has_text"]:         # an answer is not a failure the other three clients ever see
        return
    assert listen_windows._kind(_listen_exc(combo), SECONDS[combo["bucket"]]) == want, "listen_windows"
    assert _pick_frame_kind(combo) == want, "pick_frame"
    assert _agy_kind(combo) == want, "agy_cli"


def test_combos_first_seen_on_12_04_or_later_are_classified_too():
    """Members the first design of the classifier had not been shown (the gateway's 12-04/12-05 shapes: a 403 on a Gemini key,
    PERMISSION_DENIED inside a 200 that carries no text, a spend-limit 403 on gpt-6.2-sol)."""
    late = [c for c in COMBOS if c["first"] >= "2010-06-08"]
    assert len(late) >= 8
    for combo in late:
        assert cpa_text.row_kind(_cpa_text_row(combo)) == expected(combo), _label(combo)


def test_a_balance_refusal_is_asked_once_and_every_later_call_on_the_host_is_not_asked(tmp_path, monkeypatch):
    """403 insufficient_user_quota: the first call asks once and closes the model's channel for a window; the next calls (other
    prompts, other processes) make no request at all.  The old client asked again every time."""
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    asked: list[str] = []

    def refuse(req, timeout):
        asked.append(json.loads(req.data)["model"])
        raise urllib.error.HTTPError("https://cpa.invalid/v1/responses", 403, "no", {}, io.BytesIO(json.dumps(
            {"error": {"code": "insufficient_user_quota", "type": "permission_error", "message": "用户额度不足"}}).encode()))

    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", refuse)
    for n in range(5):
        prompt, out = tmp_path / f"p{n}.txt", tmp_path / f"o{n}.json"
        prompt.write_text(f"测试{n}\n", encoding="utf-8")
        assert cpa_text.main([str(prompt), str(out), "--stream"]) == 1
        doc = json.loads(out.read_text(encoding="utf-8"))
        assert doc["reason"].startswith("CPA_QUOTA_REFUSED")
    assert asked == ["gpt-6.2-sol"]
    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", refuse)
    other = tmp_path / "other.json"
    assert cpa_text.main([str(tmp_path / "p0.txt"), str(other), "--model", "gemini-4-neon", "--stream"]) == 1
    assert asked == ["gpt-6.2-sol", "gemini-4-neon"], "another model's channel is not closed by it"


def test_a_429_that_says_the_monthly_spend_is_used_up_is_a_balance_refusal_asked_once(tmp_path, monkeypatch):
    """12-05 15:xx the official Google key answered 429 "exceeded its monthly spend": a 429 retried like a rate limit would
    ask the same spent account again and again; it is the account refusing (BALANCE), so one request and a window."""
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    asked: list[int] = []
    said = json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                                 "message": "Your project has exceeded its monthly spend cap"}}).encode()

    def refuse(req, timeout):
        asked.append(1)
        raise urllib.error.HTTPError("https://cpa.invalid/v1/responses", 429, "no", {}, io.BytesIO(said))

    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", refuse)
    for n in range(3):
        prompt, out = tmp_path / f"p{n}.txt", tmp_path / f"o{n}.json"
        prompt.write_text(f"测试{n}\n", encoding="utf-8")
        assert cpa_text.main([str(prompt), str(out), "--model", "gemini-4-neon", "--stream"]) == 1
    assert len(asked) == 1
    window = pfc.window_until(pfc.channel_key("cpa", "gemini-4-neon"))
    assert window and window["kind"] == pfc.BALANCE
    for words in ("429 exceeded its monthly spend", "organization_spend_limit_exceeded", "monthly spending cap reached"):
        assert pfc.classify_text(words) == pfc.BALANCE, words


def test_a_window_ends_and_is_one_file_per_user(tmp_path):
    until = pfc.open_window("cpa:gpt-6.2-sol", pfc.BALANCE, seconds=100, code="insufficient_user_quota", now=1000.0, root=tmp_path)
    assert until == 1100.0
    assert pfc.window_until("cpa:gpt-6.2-sol", now=1099.0, root=tmp_path)["code"] == "insufficient_user_quota"
    assert pfc.window_until("cpa:gpt-6.2-sol", now=1100.5, root=tmp_path) is None
    assert pfc.window_until("cpa:gemini-4-neon", now=1010.0, root=tmp_path) is None
    assert pfc.open_window("cpa:gpt-6.2-sol", pfc.BALANCE, seconds=10, now=1050.0, root=tmp_path) == 1100.0, "never shortened"
    assert [p.name for p in tmp_path.glob("windows-*.json")] == [f"windows-{__import__('os').getuid()}.json"]
    assert pfc.model_key("Gemini 4 Hydrogen (Low)") == pfc.model_key("gemini-4-hydrogen") == "gemini-4-hydrogen"


def test_a_normal_answer_is_unchanged_by_the_window_machinery(tmp_path, monkeypatch):
    """Zero change for a call that does not fail: one request, the answer, no window file."""
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    sent: list[dict] = []
    events = [{"type": "response.output_text.delta", "delta": "好"},
              {"type": "response.output_text.done", "text": "好"},
              {"type": "response.completed", "response": {"status": "completed", "output_text": "好", "output": [
                  {"type": "message", "status": "completed", "content": [{"text": "好"}]}]}}]

    class Resp(io.BytesIO):
        headers: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def ok(req, timeout):
        sent.append(json.loads(req.data))
        return Resp(("".join(f"data: {json.dumps(e)}\n\n" for e in events)).encode())

    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", ok)
    prompt, out = tmp_path / "p.txt", tmp_path / "o.json"
    prompt.write_text("测试\n", encoding="utf-8")
    assert cpa_text.main([str(prompt), str(out), "--stream"]) == 0
    assert len(sent) == 1 and sent[0]["model"] == "gpt-6.2-sol" and sent[0]["stream"] is True
    assert json.loads(out.read_text(encoding="utf-8"))["text"] == "好"
    assert not list(pfc.window_dir().glob("windows-*.json"))


def test_the_upload_that_carries_the_classifier_next_to_the_tools_is_the_one_module():
    assert adapters.FAILURE_CLASS_SCRIPT == ROOT / "src/autoslice/provider_failure_class.py"
    import ast
    imports = {n.names[0].name if isinstance(n, ast.Import) else n.module
               for n in ast.walk(ast.parse(adapters.FAILURE_CLASS_SCRIPT.read_text())) if isinstance(n, (ast.Import, ast.ImportFrom))}
    assert not any(str(m).startswith(("src", ".")) for m in imports), "it is uploaded alone: standard library only"


def test_listening_balance_refusal_closes_the_cpa_channel_for_the_next_clip_too(tmp_path, monkeypatch):
    """403 insufficient_user_quota on a listening window: one request, a QUOTA record that waits for the window, and the next
    clip's window (another output directory, another process) makes no CPA request.  The old tool asked it again, and again."""
    import sys
    import threading
    import types

    import src.autoslice
    asked: list[str] = []

    class Refused(RuntimeError):
        code, said = 403, "HTTP 403 insufficient_user_quota，用户额度不足"

    def generate_files(*, model, **_kw):
        asked.append(model)
        raise Refused("CPA_GEMINI_HTTP_ERROR")
    fake_cg = types.SimpleNamespace(files_body=lambda **kw: {}, generate_files=generate_files)
    monkeypatch.setattr(src.autoslice, "cpa_gemini_client", fake_cg, raising=False)
    monkeypatch.setitem(sys.modules, "src.autoslice.cpa_gemini_client", fake_cg)
    monkeypatch.setattr(listen_windows, "_load_agy_cli", lambda: None)
    monkeypatch.setenv(listen_windows.REPO_ENV, str(ROOT))
    mp3 = tmp_path / "w.mp3"
    mp3.write_bytes(b"mp3")
    model = {"name": "Gemini 4 Hydrogen (Low)", "slug": "38m"}
    results = []
    for clip in ("clipA", "clipB"):
        win = {"win": "AGC0001", "audio": [0.0, 8.0], "core": [0.2, 7.2], "tempo": 1.0, "mp3": str(mp3)}
        outdir = tmp_path / clip
        outdir.mkdir()
        state = {"exhausted": {}, "lock": threading.Lock()}
        name, status = listen_windows._ask((win, model), outdir=outdir, prompt_tpl="t", state=state)
        results.append((status, json.loads((outdir / name).read_text(encoding="utf-8"))))
    assert asked == ["Gemini 4 Hydrogen (Low)"]
    assert [s for s, _ in results] == ["QUOTA", "QUOTA"]
    assert all(r["http_status"] == 403 and r["retry_at"] > 0 for _, r in results)
    assert results[0][1]["retry_at"] == results[1][1]["retry_at"]


def test_a_bare_403_that_names_no_refusal_is_not_taken_for_a_spent_balance(tmp_path, monkeypatch):
    """The 12-05 rule of a one-model level (test_reuse_cache): a 403 whose answer says nothing of balance or quota is asked
    again and ends 待听 on that model; no channel window is opened for it (only a refusal the gateway names opens one)."""
    import threading
    monkeypatch.setattr(listen_windows.time, "sleep", lambda _s: None)
    asked: list[str] = []

    class Bare(RuntimeError):
        code = 403

    def generate(_prompt, name, _mp3, timeout=None):
        asked.append(name)
        raise Bare("CPA_GEMINI_HTTP_ERROR")
    win = {"win": "AGC0001", "audio": [0.0, 8.0], "core": [0.2, 7.2], "tempo": 1.0, "mp3": "unused"}
    name, status = listen_windows._ask((win, {"name": "Gemini 4 Hydrogen (Low)", "slug": "38m"}), outdir=tmp_path,
                                       prompt_tpl="t", state={"exhausted": {}, "lock": threading.Lock()}, generate=generate)
    assert status == "PENDING" and len(asked) == 3
    assert not pfc.window_until(pfc.channel_key("cpa", "Gemini 4 Hydrogen (Low)"))


def test_the_vision_client_does_not_ask_a_closed_channel_again(monkeypatch):
    sent: list[str] = []

    def refuse(req, timeout):
        sent.append(json.loads(req.data)["model"])
        raise urllib.error.HTTPError("https://cpa.invalid/v1/responses", 403, "no", {}, io.BytesIO(json.dumps(
            {"error": {"code": "insufficient_user_quota", "type": "permission_error"}}).encode()))

    monkeypatch.setattr(pick_frame.urllib.request, "urlopen", refuse)
    monkeypatch.setattr(pick_frame, "FALLBACK_MODEL", "")
    monkeypatch.setattr(pick_frame, "_agy_ask", lambda *a, **k: None)
    for _ in range(4):
        with pytest.raises(Exception):
            pick_frame.ask("https://cpa.invalid/v1", "k", "aGk=", "q")
    assert sent == [pick_frame.MODEL]
