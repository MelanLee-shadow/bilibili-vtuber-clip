"""The time a call gets on the Antigravity subscription follows from what it has to write, and an answer agy finished writing is
used although its turn did not end (REQUIREMENTS §8, §12).  12-06 OCI3: 30 of 37 `print timeout after 4m0s` were neon-high still
writing a 200 KB-prompt answer (23.7-31.5k tokens, 111-135 tokens/s) when a fixed 240 s ran out and the call fell to a CPA the
balance refuses; 7 more had the whole answer in agy's transcript within seconds while the turn hung to the same limit.
Fakes only: no real agy, no network, no sleeping (the fake agy decides by the `--print-timeout` it is given)."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import adapters
from src.autoslice.manual_lane.adapters import RemoteResult, SshCpaJudge

ROOT = Path(__file__).resolve().parents[2]
REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent
CONV = "44c4043f-78a5-4900-ad47-568b52c5ba63"
ANSWER = json.dumps({"action": "final", "rows": [{"id": "r1", "text": "好"}]}, ensure_ascii=False)
PARTIAL = "```json\n{\n  \"action\": \"final\",\n  \"rows\": [\n    {\n      \"id\": \""
SLOW_NEEDS_S = 300       # what a 32768-token neon call needs at the measured rate: more than the 240 s of before


def _agy_cli():
    spec = importlib.util.spec_from_file_location("agy_cli_time_bound_test", REMOTE_DIR / "agy_cli.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _print_timeout(response: str, conv: str = CONV) -> str:
    return json.dumps({"conversation_id": conv, "status": "ERROR", "response": response, "duration_seconds": 37.41,
                       "error": "print timeout after 4m0s with the turn still in progress; the response is partial"},
                      ensure_ascii=False)


def _transcript(brain: Path, last: dict | None, conv: str = CONV) -> None:
    """agy's record of a conversation; `last` is its final planner step (None: no record)."""
    if last is None:
        return
    log = brain / conv / ".system_generated" / "logs" / "transcript.jsonl"
    log.parent.mkdir(parents=True)
    steps = [{"step_index": 0, "type": "USER_INPUT", "status": "DONE", "content": "read the file"},
             {"step_index": 1, "type": "GENERIC", "status": "DONE", "content": "prompt text"},
             {"step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE", **last}]
    log.write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in steps), encoding="utf-8")


DONE_ANSWER = {"status": "DONE", "content": ANSWER, "tool_calls": None}


def _fake_agy(tmp: Path, *, needs_s: float, when_late: str = "partial", brain: Path | None = None) -> tuple[Path, Path]:
    """An agy binary that needs `needs_s` seconds: answers when its `--print-timeout` is long enough, else prints what a real run
    printed when its print timeout fired (`when_late`: partial | whole-answer | silent: never returns)."""
    log = tmp / "agy-calls.jsonl"
    late = {"partial": _print_timeout(PARTIAL), "whole-answer": _print_timeout(ANSWER)}.get(when_late, "")
    script = tmp / "agy"
    script.write_text(f"""#!{sys.executable}
import json, sys, time
a = sys.argv[1:]
limit = float(a[a.index("--print-timeout") + 1].rstrip("s"))
prompt = a[a.index("-p") + 1]
small = prompt.startswith("Reply with")
open({str(log)!r}, "a").write(json.dumps({{"limit": limit, "small": small}}) + "\\n")
if small or {needs_s} <= limit:
    print(json.dumps({{"conversation_id": "c", "status": "SUCCESS", "response": {ANSWER!r} if not small else "OK", "usage": {{}}}}))
    sys.exit(0)
if {when_late!r} == "silent":
    time.sleep(3600)
print({late!r})
sys.exit(3)
""", encoding="utf-8")
    script.chmod(0o755)
    return script, log


def _limits(log: Path) -> list[float]:
    return [json.loads(line)["limit"] for line in log.read_text().splitlines() if not json.loads(line)["small"]]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MANUAL_LANE_AGY_BRAIN_DIR", str(tmp_path / "brain"))
    return tmp_path


def _text_cli(agy_cli, tmp: Path, fake: Path, *extra: str) -> tuple[int, Path]:
    (tmp / "prompt.txt").write_text("取证提示词\n", encoding="utf-8")
    out = tmp / "out.json"
    out.unlink(missing_ok=True)       # a finished answer beside it would be reused, not asked again
    import os
    os.environ["MANUAL_LANE_AGY_BIN"] = str(fake)
    rc = agy_cli.run_text_cli([str(tmp / "prompt.txt"), str(out), "--model", "gemini-4-neon", "--effort", "high", *extra])
    return rc, out


# ----- the time: guards (red on 5e6806ea8, where every call had a fixed 240 s) -----------------------------------------------------
def test_a_call_that_needs_300_seconds_is_given_them_through_the_judges_own_remote_body(env, monkeypatch):
    """SshCpaJudge.ask, the whole remote body it sends, run for real with a fake agy that needs 300 s and a CPA client that must not
    be reached.  Old: agy's limit 240 s -> the call fell to the CPA."""
    tmp = env
    fake, calls = _fake_agy(tmp, needs_s=SLOW_NEEDS_S, when_late="partial")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(fake))
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    monkeypatch.setattr(adapters, "layout", lambda: types.SimpleNamespace(cpa_journal_dir=str(tmp / "journal")))
    monkeypatch.setattr(adapters, "root_script", lambda cmd, *, env, owned=None, **_kw: f"bash -c '{cmd}'\n")
    fake_cpa = tmp / "fake_cpa_text.py"
    fake_cpa.write_text(
        "import hashlib,json,sys\na=sys.argv[1:]\nprompt=open(a[0],encoding='utf-8').read()\n"
        "opt=lambda k,d=None:(a[a.index(k)+1] if k in a else d)\n"
        "json.dump({'model':opt('--model'),'effort':opt('--effort'),'max_output_tokens':int(opt('--max-tokens',16000)),'stream':True,"
        "'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),'complete':True,'text':'CPA-ANSWER',"
        "'http_log':[{'attempt':1,'status':'FINISHED','complete':True}],'attempts':1},open(a[1],'w',encoding='utf-8'))\n",
        encoding="utf-8")
    waits: list = []

    class LocalRemote:
        def put(self, local, remote_path):
            dest = Path(remote_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((fake_cpa if Path(local).name == "cpa_text.py" else Path(local)).read_bytes())

        def run_script(self, *, name, body, timeout):
            waits.append(timeout)
            proc = subprocess.run(["bash", "-c", body], capture_output=True, text=True, timeout=120, check=False)
            return RemoteResult(proc.returncode, proc.stdout, proc.stderr)

    res = SshCpaJudge(LocalRemote()).ask(call_id="t1", prompt_text="写字幕", model="gemini-4-neon", effort="high",
                                         remote_dir=str(tmp / "clip"), max_output_tokens=32768)
    assert res["response_text"] == ANSWER, "the subscription wrote the whole answer; the CPA was not reached"
    assert all(row.get("transport") == "agy_cli" for row in res["http_log"])
    asked = _limits(calls)
    assert len(asked) == 1 and asked[0] >= SLOW_NEEDS_S, f"agy was given {asked}"
    assert asked[0] <= pfc.AGY_CEILING_S
    # what the lane waits for the whole script is never shorter than the agy leg it contains (None: it does not stop a stream)
    assert all(w is None or w >= pfc.agy_call_ceiling_seconds("neon", 32768) for w in waits if w != 120)


def test_the_time_follows_the_amount_the_call_declares_and_has_a_floor_and_a_ceiling():
    assert pfc.agy_call_seconds("neon", 32768) >= SLOW_NEEDS_S > pfc.AGY_FLOOR_S
    assert pfc.agy_call_seconds("neon", None) == pfc.agy_call_seconds("neon", pfc.DEFAULT_OUTPUT_TOKENS) == pfc.AGY_FLOOR_S, \
        "a call that declares nothing keeps the 240 s it had"
    assert pfc.agy_call_seconds("neon", 32768) > pfc.agy_call_seconds("neon", 24000) >= pfc.agy_call_seconds("neon", 16000)
    assert pfc.agy_call_seconds("neon", 10**7) == pfc.AGY_CEILING_S, "agy has no output cap: past the ceiling it is stuck, not writing"
    assert pfc.agy_call_seconds("hydrogen", 32768) < pfc.agy_call_seconds("neon", 32768), "a faster family needs less"
    assert pfc.agy_call_seconds("carbon", 32768) == pfc.agy_call_seconds("neon", 32768), "an unmeasured family is held to the slowest rate"
    assert pfc.agy_within(240) == 210 and pfc.agy_within(20) == 15


def test_the_text_cli_gives_the_declared_amount_its_time_and_an_explicit_timeout_wins(env):
    agy_cli = _agy_cli()
    fake, calls = _fake_agy(env, needs_s=SLOW_NEEDS_S)
    rc, out = _text_cli(agy_cli, env, fake, "--max-tokens", "32768")
    assert rc == 0 and json.loads(out.read_text())["text"] == ANSWER
    assert _limits(calls) == [pfc.agy_call_seconds("neon", 32768)]
    rc, _ = _text_cli(agy_cli, env, fake, "--max-tokens", "32768", "--timeout", "100")
    assert rc == 1 and _limits(calls)[-1] == 100


def _hung(env, **kw):
    """A run that never ends (no output at all): the subprocess timeouts the caller set, and the print timeout agy was told."""
    agy_cli = _agy_cli()
    seen: list[float] = []
    told: list[float] = []

    def hung(cmd, **k):
        seen.append(k["timeout"])
        told.append(float(cmd[cmd.index("--print-timeout") + 1].rstrip("s")))
        raise subprocess.TimeoutExpired(cmd, k["timeout"])

    fake = env / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    e = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(env / "state")}
    with pytest.raises(agy_cli.AgyFallbackError) as err:
        agy_cli.invoke_agy("大提示词", model="gemini-4-neon", effort="high", env=e, runner=hung, **kw)
    return err.value, seen, told


def test_a_stuck_agy_still_ends_at_its_limit_with_one_probe_and_no_endless_wait(env):
    """Control (old and new): no output at all ends the call at agy's limit plus the stop grace; one probe asks whether the family
    is stuck; nothing waits without end."""
    err, seen, told = _hung(env)
    assert err.category == "timeout" and err.kind == pfc.STALL
    assert seen[0] == told[0] + 15 and len(seen) == 2


def test_what_a_round_waits_for_the_agy_leg_is_the_sum_of_its_parts(env):
    """The ceiling the lane may count on (pfc.agy_call_ceiling_seconds) is the call's time, its stop grace and the probe."""
    _, seen, told = _hung(env, output_tokens=32768)
    assert told[0] == pfc.agy_call_seconds("neon", 32768) and seen[0] == told[0] + pfc.AGY_STOP_GRACE_S
    assert sum(seen) <= pfc.agy_call_ceiling_seconds("neon", 32768)


def test_a_window_bound_that_ends_before_agys_stop_leaves_agy_its_verdict(env):
    """listen_windows gives agy `pfc.agy_within(its own bound)`: agy's limit and stop end before the caller's thread does."""
    agy_cli = _agy_cli()
    seen: list[float] = []
    mp3 = env / "clip.mp3"
    mp3.write_bytes(b"x")
    lines = json.dumps({"lines": [{"start_s": 0.0, "text": "好"}]}, ensure_ascii=False)

    def runner(cmd, **kw):
        seen.append(kw["timeout"])
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "SUCCESS", "response": lines, "usage": {}}), "")

    fake = env / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    e = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(env / "state")}
    agy_cli.listen_audio("dictate", "gemini-4-hydrogen", mp3, timeout=pfc.agy_within(74), env=e, runner=runner)
    assert seen[0] <= 74 - pfc.AGY_STOP_GRACE_S


# ----- the answer that was finished: guards (red on 5e6806ea8) and controls -------------------------------------------------------------
def _invoke(agy_cli, tmp: Path, stdout: str, rc: int = 3, **kw):
    fake = tmp / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    e = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(tmp / "state"),
         "MANUAL_LANE_AGY_BRAIN_DIR": str(tmp / "brain")}
    runner = lambda cmd, **_k: subprocess.CompletedProcess(cmd, rc, stdout, "")
    return agy_cli.invoke_agy("取证", model="gemini-4-neon", effort="high", env=e, runner=runner, **kw)


@pytest.mark.parametrize("rc", [3, 0])
def test_an_answer_agy_finished_is_used_although_its_turn_did_not_end(env, rc):
    agy_cli = _agy_cli()
    _transcript(env / "brain", DONE_ANSWER)
    text, receipt = _invoke(agy_cli, env, _print_timeout(ANSWER), rc)
    assert text == ANSWER and json.loads(text)["action"] == "final"
    assert receipt["transport"] == "agy_cli" and receipt["status"] == "RESPONDED"
    assert receipt["turn_ended"] is False and "not ended" in receipt["note"]
    assert agy_cli._read_cooldowns(agy_cli._cooldown_path(env / "state")) == {}, "an answered call idles nothing"


def test_the_text_cli_writes_a_finished_answer_as_the_judges_terminal_answer_with_the_mark(env):
    agy_cli = _agy_cli()
    _transcript(env / "brain", DONE_ANSWER)
    fake, _ = _fake_agy(env, needs_s=10**6, when_late="whole-answer")
    rc, out = _text_cli(agy_cli, env, fake, "--max-tokens", "32768")
    payload = json.loads(out.read_text())
    assert rc == 0 and adapters.is_terminal_answer(payload) and payload["text"] == ANSWER
    assert payload["turn_ended"] is False and payload["transport"] == "agy_cli"


@pytest.mark.parametrize("name,last,response", [
    ("cut answer: the step was cancelled", {"status": "CANCELED", "content": PARTIAL}, PARTIAL),
    ("cancelled although the text looks whole", {"status": "CANCELED", "content": ANSWER}, ANSWER),
    ("done but asks for a tool: the turn goes on", {"status": "DONE", "content": ANSWER, "tool_calls": [{"name": "read_file"}]}, ANSWER),
    ("printed less than the model wrote", DONE_ANSWER, ANSWER[:20]),
    ("nothing printed", {"status": "DONE", "content": ""}, ""),
    ("no record of the conversation", None, ANSWER),
])
def test_a_cut_or_unproven_answer_is_never_an_answer_and_falls_to_the_next_channel(env, name, last, response):
    agy_cli = _agy_cli()
    _transcript(env / "brain", last)
    with pytest.raises(agy_cli.AgyFallbackError) as err:
        _invoke(agy_cli, env, _print_timeout(response))
    assert err.value.category == "timeout" and err.value.kind == pfc.STALL, name


def test_a_step_that_is_not_the_last_is_not_the_answer(env):
    agy_cli = _agy_cli()
    _transcript(env / "brain", DONE_ANSWER)
    log = env / "brain" / CONV / ".system_generated" / "logs" / "transcript.jsonl"
    log.write_text(log.read_text() + "\n" + json.dumps({"step_index": 3, "type": "GENERIC", "status": "RUNNING", "content": "tool"}),
                   encoding="utf-8")
    with pytest.raises(agy_cli.AgyFallbackError):
        _invoke(agy_cli, env, _print_timeout(ANSWER))


@pytest.mark.parametrize("stdout,category", [
    ("Error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 2h5m10s.", "quota"),
    ("You are not logged into Antigravity.", "auth"),
])
def test_quota_and_login_refusals_are_not_rescued_and_cool_as_before(env, stdout, category):
    agy_cli = _agy_cli()
    _transcript(env / "brain", DONE_ANSWER)
    with pytest.raises(agy_cli.AgyFallbackError) as err:
        _invoke(agy_cli, env, stdout)
    assert err.value.category == category
    assert agy_cli._read_cooldowns(agy_cli._cooldown_path(env / "state")), "the window of what agy said"


# ----- unseen members through their ordinary entries ---------------------------------------------------------------------------------
def test_listen_audio_takes_a_finished_answer_and_ask_vision_gets_the_derived_time(env):
    agy_cli = _agy_cli()
    mp3 = env / "clip.mp3"
    mp3.write_bytes(b"x")
    lines = json.dumps({"lines": [{"start_s": 0.0, "text": "好"}]}, ensure_ascii=False)
    _transcript(env / "brain", {"status": "DONE", "content": lines})
    fake = env / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    e = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(env / "state"),
         "MANUAL_LANE_AGY_BRAIN_DIR": str(env / "brain")}
    runner = lambda cmd, **_k: subprocess.CompletedProcess(cmd, 3, _print_timeout(lines), "")
    text, receipt = agy_cli.listen_audio("dictate", "gemini-4-hydrogen", mp3, env=e, runner=runner)
    assert json.loads(text)["lines"][0]["text"] == "好" and receipt["turn_ended"] is False

    from PIL import Image
    png = env / "frame.png"
    Image.new("RGB", (8, 8), "white").save(png)
    asked: list[str] = []

    def vision(cmd, **kw):
        asked.append(cmd[cmd.index("--print-timeout") + 1])
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "SUCCESS", "response": "是", "usage": {}}), "")

    assert agy_cli.ask_vision("这帧是什么", [(png, 64)], "gemini-4-neon", env=e, runner=vision)[0] == "是"
    assert asked == [f"{pfc.agy_call_seconds('neon')}s"]


# ----- one definition, for the members that do not exist yet --------------------------------------------------------------------------
def _agy_call_sites() -> list[tuple[str, ast.Call]]:
    sites = []
    for path in [*sorted((ROOT / "assets/manual_lane/remote").glob("*.py")), *sorted((ROOT / "src/autoslice").rglob("*.py"))]:
        if path.name == "agy_cli.py" or "agy" not in path.read_text(encoding="utf-8"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in (
                    "invoke_agy", "listen_audio", "ask_vision"):
                sites.append((f"{path.relative_to(ROOT)}:{node.lineno}", node))
    return sites


def _is_derived(value: ast.expr) -> bool:
    """A timeout the callers may pass: the one definition (pfc.agy_*), or a name/attribute that carries one; never a number."""
    return not any(isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) for n in ast.walk(value))


def test_no_caller_of_agy_writes_a_time_of_its_own():
    sites = _agy_call_sites()
    assert {s.split(":")[0] for s, _ in sites} >= {"assets/manual_lane/remote/listen_windows.py", "assets/manual_lane/remote/pick_frame.py",
                                                  "assets/manual_lane/remote/cover_vision.py"}, "the scan must see the known members"
    for where, call in sites:
        for kw in call.keywords:
            if kw.arg == "timeout":
                assert _is_derived(kw.value), f"{where}: a number written as agy's time; use provider_failure_class.agy_call_seconds / agy_within"
    for shell in (ROOT / "scripts/llm_via_cpa.sh", ROOT / "src/autoslice/manual_lane/adapters.py"):
        for line in shell.read_text(encoding="utf-8").splitlines():
            if "agy_cli.py" in line and "--timeout" in line:
                assert not re.search(r"--timeout[ =]+\d", line), f"{shell.name}: a number written as agy's time"


def test_the_guard_sees_a_time_written_beside_the_definition(tmp_path):
    """Mutation: the old call sites (`timeout=240`) are what the scan above must flag."""
    call = ast.parse("agy.ask_vision(q, images, model, effort=effort, timeout=240)").body[0].value
    assert not _is_derived(call.keywords[-1].value)
    call = ast.parse("agy.ask_vision(q, images, model, timeout=pfc.agy_call_seconds('neon'))").body[0].value
    assert _is_derived(call.keywords[-1].value)


def test_the_judge_of_a_whole_answer_is_one_definition(env):
    agy_cli = _agy_cli()
    records = [{"complete": True, "text": "x"}, {"complete": True, "text": "  "}, {"complete": False, "text": "x"},
               {"complete": True}, {"text": "x"}, {}, [], None, "x"]
    for rec in records:
        assert adapters.is_terminal_answer(rec) == pfc.is_terminal_answer(rec)
    # the reuse test of agy_cli's own terminal file applies the same judge: an incomplete or empty record is not reused
    prompt = "p"
    identity = {"prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "model": "m", "effort": "e",
                "max_output_tokens": 1, "stream": True}
    for rec in records[:5]:
        path = env / "t.json"
        path.write_text(json.dumps({**identity, **(rec if isinstance(rec, dict) else {})}), encoding="utf-8")
        reused = agy_cli._matches_previous_terminal(path, prompt, model="m", effort="e", max_tokens=1) is not None
        assert reused == pfc.is_terminal_answer({**identity, **(rec if isinstance(rec, dict) else {})})
