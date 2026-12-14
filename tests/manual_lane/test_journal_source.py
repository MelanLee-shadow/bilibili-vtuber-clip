"""Where a journal record came from (task, call, cid) is written into the terminal record and the retry ledger as
metadata only: it is not part of the request key, and the identity a record is replayed against is unchanged."""

from __future__ import annotations

import importlib.util
import io
import json
import shlex
import subprocess
from pathlib import Path

import pytest

from src.autoslice.manual_lane import adapters
from src.autoslice.manual_lane.adapters import RemoteResult, SshCpaJudge

REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent
KEY = "c" * 64
SOURCE = {"task_dir": "/sandbox/task", "call_id": "title-1", "cid": "c1"}


def _load(name):
    spec = importlib.util.spec_from_file_location(f"journal_source_{name}", REMOTE_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cpa_text = _load("cpa_text")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    calls = []

    def open_response(*_a, **_k):
        calls.append(1)
        event = {"type": "response.completed", "response": {"status": "completed", "model": "m", "output_text": "好", "usage": {}}}
        return io.BytesIO(("data: " + json.dumps(event) + "\n").encode())

    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", open_response)

    def run(prompt: str, *extra: str, out: str = "out.json") -> int:
        (tmp_path / "prompt.txt").write_text(prompt, encoding="utf-8")
        return cpa_text.main([str(tmp_path / "prompt.txt"), str(tmp_path / out), "--stream", "--journal-dir", str(tmp_path / "j"),
                              "--logical-id", KEY, *extra])
    run.calls, run.dir = calls, tmp_path / "j"
    return run


def test_the_source_is_written_into_the_terminal_record_and_the_retry_ledger(client, tmp_path):
    assert client("hello", "--source", json.dumps(SOURCE)) == 0
    assert json.loads((client.dir / f"{KEY}.terminal.json").read_text())["source"] == SOURCE
    assert json.loads((client.dir / f"{KEY}.json").read_text())["source"] == SOURCE
    assert json.loads((tmp_path / "out.json").read_text())["source"] == SOURCE


def test_a_source_changes_neither_the_replay_nor_the_identity_check(client, tmp_path):
    assert client("hello", "--source", json.dumps(SOURCE)) == 0 and len(client.calls) == 1
    other = {**SOURCE, "task_dir": "/another/task"}
    assert client("hello", "--source", json.dumps(other), out="again.json") == 0     # same request: replayed, no new call
    assert len(client.calls) == 1 and json.loads((tmp_path / "again.json").read_text())["text"] == "好"
    assert client("hello", out="bare.json") == 0 and len(client.calls) == 1            # and without a source, as before
    with pytest.raises(SystemExit, match="CPA_TERMINAL_IDENTITY_MISMATCH"):            # same key, another prompt: as before
        client("a different prompt", "--source", json.dumps(SOURCE), out="x.json")
    with pytest.raises(SystemExit, match="CPA_TERMINAL_IDENTITY_MISMATCH"):
        client("a different prompt", out="y.json")


def test_a_terminal_record_made_before_the_source_existed_is_read_as_before(client, tmp_path):
    assert client("hello") == 0                                                       # no source: the old record shape
    assert "source" not in json.loads((client.dir / f"{KEY}.terminal.json").read_text())
    assert client("hello", "--source", json.dumps(SOURCE), out="again.json") == 0 and len(client.calls) == 1


def test_the_agy_transport_writes_the_same_source_into_its_terminal_record(tmp_path, monkeypatch):
    agy_cli = _load("agy_cli")
    fake_bin = tmp_path / "agy"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(fake_bin))
    monkeypatch.setenv(agy_cli.STATE_DIR_ENV, str(tmp_path / "state"))
    (tmp_path / "p.txt").write_text("hi", encoding="utf-8")

    def runner(cmd, **_k):
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": "ok",
                                                               "duration_seconds": 1.0, "usage": {}}), "")
    argv = [str(tmp_path / "p.txt"), str(tmp_path / "o.json"), "--model", "gemini-4-neon", "--effort", "high",
            "--journal-dir", str(tmp_path / "j"), "--logical-id", KEY]
    assert agy_cli.run_text_cli([*argv, "--source", json.dumps(SOURCE)], runner=runner) == 0
    assert json.loads((tmp_path / "j" / f"{KEY}.terminal.json").read_text())["source"] == SOURCE
    assert agy_cli.run_text_cli(argv, runner=lambda *a, **k: (_ for _ in ()).throw(AssertionError("replayed"))) == 0


def test_the_judge_names_task_call_and_cid_and_keeps_them_out_of_the_request_id(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "0")
    monkeypatch.setattr(adapters, "bound_task_dir", lambda: "/sandbox/task")
    monkeypatch.setattr(adapters, "root_script", lambda cmd, *, env, owned=None, **_kw: cmd.replace("'\\''", "'") + "\n")
    seen = []

    class Host:
        def put(self, *_a):
            pass

        def run_script(self, *, name, body, timeout):
            seen.append(body)
            return RemoteResult(0, "", "")
    for source in (None, {"cid": "c1"}, {"cid": "c2"}):
        SshCpaJudge(Host()).ask(call_id="t1", prompt_text="hello", remote_dir=str(tmp_path), source=source)
    first, second, third = seen[0::2]
    logical = [shlex.split(b.split("--logical-id ")[1])[0] for b in (first, second, third)]
    assert len(set(logical)) == 1
    assert json.loads(shlex.split(second.split("--source ")[1])[0]) == {"call_id": "t1", "cid": "c1", "task_dir": "/sandbox/task"}
    assert json.loads(shlex.split(first.split("--source ")[1])[0]) == {"call_id": "t1", "task_dir": "/sandbox/task"}


def test_the_source_goes_only_to_a_judge_that_names_it_not_through_a_kwargs_wrapper(tmp_path):
    """A wrapper's **kwargs does not say the judge under it takes `source`; the one real judge names it."""
    import inspect

    from src.autoslice.manual_lane.step_io import _names_kwarg

    class Plain:
        def ask(self, *, call_id, prompt_text, model, effort, remote_dir):
            return {}

    class Wrapper:
        def ask(self, **kwargs):
            return Plain().ask(**kwargs)

    assert not _names_kwarg(Plain().ask, "source") and not _names_kwarg(Wrapper().ask, "source")
    assert _names_kwarg(SshCpaJudge(None).ask, "source") and "source" in inspect.signature(SshCpaJudge.ask).parameters


def test_json_mode_and_source_travel_together_and_only_the_format_is_part_of_the_request_id(tmp_path, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "0")
    monkeypatch.setattr(adapters, "root_script", lambda cmd, *, env, owned=None, **_kw: cmd.replace("'\\''", "'") + "\n")
    seen = []

    class Host:
        def put(self, *_a):
            pass

        def run_script(self, *, name, body, timeout):
            seen.append(body)
            return RemoteResult(0, "", "")
    prompt = "return one JSON object"
    for kw in ({"json_object": True}, {"json_object": True, "source": {"cid": "c9"}}, {}, {"source": {"cid": "c9"}}):
        SshCpaJudge(Host()).ask(call_id="t1", prompt_text=prompt, remote_dir=str(tmp_path), **kw)
    cmds = seen[0::2]
    ids = [shlex.split(b.split("--logical-id ")[1])[0] for b in cmds]
    assert ids[0] == ids[1] and ids[2] == ids[3] and ids[0] != ids[2]             # the format changes the id, the source never
    assert all("--response-format" in c for c in cmds[:2]) and not any("--response-format" in c for c in cmds[2:])
    assert "--source" not in cmds[0].split("--logical-id ")[0] and "--source" in cmds[1]
