"""Why Antigravity gave nothing is kept in the call's record (12-05: Neon's Antigravity "failed in 2 seconds" and the reason
was nowhere: the stderr went to the run's process, the answer file said nothing).  agy_cli.py leaves the reason beside the
answer, cpa_text.py (asked next) carries it into the answer, adapters._decode_cpa_result into the call event; a quota failure
also writes the cooldown the next call reads.  Fakes only: no model, no network."""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import time
from pathlib import Path

from src.autoslice.manual_lane import adapters

REMOTE = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote"
QUOTA_OUT = "Error: Individual quota reached for this model. Resets in 71h58m0s."


def _load(name):
    spec = importlib.util.spec_from_file_location(f"agy_failure_{name}", REMOTE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _answer(cpa_text, monkeypatch):
    events = [{"type": "response.output_text.delta", "delta": "好"}, {"type": "response.output_text.done", "text": "好"},
              {"type": "response.completed", "response": {"status": "completed", "output_text": "好", "output": [
                  {"type": "message", "status": "completed", "content": [{"text": "好"}]}]}}]

    class Resp(io.BytesIO):
        headers: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(cpa_text.urllib.request, "urlopen",
                        lambda req, timeout: Resp(("".join(f"data: {json.dumps(e)}\n\n" for e in events)).encode()))


def test_a_spent_agy_quota_is_recorded_in_the_answer_and_the_call_event_and_cools_the_family(tmp_path, monkeypatch):
    agy_cli, cpa_text = _load("agy_cli"), _load("cpa_text")
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    env = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(tmp_path / "state")}
    prompt, out = tmp_path / "p.txt", tmp_path / "o.json"
    prompt.write_text("测试\n", encoding="utf-8")

    def quota(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 3, stdout=QUOTA_OUT, stderr="")

    argv = [str(prompt), str(out), "--model", "gemini-4-neon", "--effort", "medium"]
    assert agy_cli.run_text_cli(argv, runner=quota, env=env) == 1
    sidecar = json.loads(Path(f"{out}.agy-failure.json").read_text(encoding="utf-8"))
    assert (sidecar["category"], sidecar["kind"], sidecar["rc"]) == ("quota", "quota", 3)
    assert "Individual quota reached" in sidecar["detail"]
    assert json.loads((tmp_path / "state/agy-cooldown.json").read_text())["neon"] > time.time() + 3 * 3600

    _answer(cpa_text, monkeypatch)
    assert cpa_text.main([str(prompt), str(out), "--model", "gemini-4-neon", "--effort", "medium", "--stream"]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["agy_failure"] == sidecar
    event = adapters._decode_cpa_result(call_id="c", prompt_text="测试\n", model="gemini-4-neon", effort="medium",
                                        payload=payload, rc=0, elapsed_s=2.0, stderr="")
    assert event["agy_failure"]["category"] == "quota" and event["rc"] == 0

    # the next call is skipped while the family cools: the record says so (the 12-05 "2 seconds" of Neon)
    again = tmp_path / "o2.json"
    assert agy_cli.run_text_cli([str(prompt), str(again), "--model", "gemini-4-neon"], runner=quota, env=env) == 1
    assert json.loads(Path(f"{again}.agy-failure.json").read_text(encoding="utf-8"))["category"] == "cooldown"


def test_a_run_that_agy_answers_leaves_no_failure_behind(tmp_path):
    agy_cli = _load("agy_cli")
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    env = {"MANUAL_LANE_AGY_FIRST": "1", "MANUAL_LANE_AGY_BIN": str(fake), agy_cli.STATE_DIR_ENV: str(tmp_path / "state")}
    prompt, out = tmp_path / "p.txt", tmp_path / "o.json"
    prompt.write_text("测试\n", encoding="utf-8")
    Path(f"{out}.agy-failure.json").write_text('{"category": "stale"}', encoding="utf-8")      # an earlier run's

    def answers(cmd, **_kw):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "SUCCESS", "response": "好"}), stderr="")

    assert agy_cli.run_text_cli([str(prompt), str(out), "--model", "gemini-4-neon"], runner=answers, env=env) == 0
    assert not Path(f"{out}.agy-failure.json").exists()
    assert "agy_failure" not in json.loads(out.read_text(encoding="utf-8"))
