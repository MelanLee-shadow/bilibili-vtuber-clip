"""The CPA text bridge asks Antigravity before CPA for the Gemini 4 model of its Neon rung (维护者 U666/U667, REQUIREMENTS 8):
a definite Sol quota refusal moves to Neon, which goes through `agy_cli.py text` (same call, same cooldown table as the lane's
text judge) and only then through CPA.  Sol itself has no agy mapping and is untouched."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.manual_lane.test_agy_first_fallback import REAL_QUOTA_STDOUT, _fake_agy, _runs

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "llm_via_cpa.sh"
AGY_SUCCESS = json.dumps({"conversation_id": "c1", "status": "SUCCESS", "response": "AGY_NEON", "usage": {},
                          "duration_seconds": 1, "finished_reason": "stop"})
FAKE_CURL = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
body = json.load(open([args[i + 1][1:] for i, x in enumerate(args[:-1]) if x == "-d"][0]))
model = body["model"]
open(os.environ["CURL_MODELS"], "a").write(model + "\\n")
out = args[args.index("-o") + 1]
if model.startswith("gpt-"):
    open(out, "w").write(json.dumps({"error": {"code": "insufficient_user_quota", "type": "permission_error"}}))
    sys.stdout.write("403")
    raise SystemExit(22)
open(out, "w").write(json.dumps({"status": "completed", "output_text": "CPA_NEON", "model": model}))
sys.stdout.write("200")
"""


def _bridge(tmp_path: Path, agy: Path | None, state: Path, *, agy_first: str = "1", enable_neon_fallback: bool = True) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    curl = tools / "curl"
    curl.write_text(FAKE_CURL, encoding="utf-8")
    curl.chmod(0o755)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("return a safe completion", encoding="utf-8")
    completion = tmp_path / "completion.txt"
    completion.unlink(missing_ok=True)
    asked = tmp_path / "curl-models.txt"
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "CPA_CHAT_MODELS", "CPA_CHAT_MODEL")}
    env.update(PATH=f"{tools}{os.pathsep}{env['PATH']}", CPA_BASE_URL="https://cpa.invalid/v1", CPA_API_KEY="test-only",
               CURL_MODELS=str(asked), CPA_BACKOFF_BASE_SECONDS="0", MANUAL_LANE_AGY_FIRST=agy_first,
               MANUAL_LANE_AGY_STATE_DIR=str(state))
    if enable_neon_fallback:
        rules_doc = json.loads((SCRIPT.parents[1] / "assets/manual_lane/lane_rules.json").read_text(encoding="utf-8"))
        rules_doc["cpa"]["fallback_model"] = "gemini-4-neon"
        rf = tmp_path / "fallback_rules.json"
        rf.write_text(json.dumps(rules_doc, ensure_ascii=False), encoding="utf-8")
        env["MANUAL_LANE_RULES"] = str(rf)
    else:
        env.pop("MANUAL_LANE_RULES", None)
    if agy is not None:
        env["MANUAL_LANE_AGY_BIN"] = str(agy)
    done = subprocess.run(["bash", str(SCRIPT), str(prompt), str(completion), "gpt-6.2-sol", "medium", "1"],
                          env=env, capture_output=True, text=True, check=False)
    return done, completion, asked


def _models(path: Path) -> list[str]:
    return path.read_text().split() if path.exists() else []


def test_neon_rung_after_a_sol_quota_refusal_asks_antigravity_first(tmp_path: Path):
    agy, count = _fake_agy(tmp_path, stdout=AGY_SUCCESS, rc=0)
    done, completion, asked = _bridge(tmp_path, agy, tmp_path / "state")
    assert done.returncode == 0, done.stderr
    assert completion.read_text() == "AGY_NEON"
    assert json.loads(Path(str(completion) + ".provenance.json").read_text()) == {"answering_model": "gemini-4-neon"}
    assert _models(asked) == ["gpt-6.2-sol"]            # CPA was asked once, for Sol; Neon never reached it
    assert _runs(count) == 1


def test_antigravity_refusal_goes_on_to_cpa_neon_and_cools_the_shared_table(tmp_path: Path):
    agy, count = _fake_agy(tmp_path, stdout=REAL_QUOTA_STDOUT, rc=3)
    state = tmp_path / "state"
    done, completion, asked = _bridge(tmp_path, agy, state)
    assert done.returncode == 0, done.stderr
    assert completion.read_text() == "CPA_NEON"
    assert _models(asked) == ["gpt-6.2-sol", "gemini-4-neon"]
    assert "neon" in json.loads((state / "agy-cooldown.json").read_text())      # the table the lane's text judge reads
    assert _runs(count) == 1
    asked.unlink()
    done, completion, asked = _bridge(tmp_path, agy, state)
    assert completion.read_text() == "CPA_NEON" and _runs(count) == 1           # cooling: agy not started again


def test_agy_switched_off_keeps_the_cpa_path(tmp_path: Path):
    agy, count = _fake_agy(tmp_path, stdout=AGY_SUCCESS, rc=0)
    done, completion, asked = _bridge(tmp_path, agy, tmp_path / "state", agy_first="0")
    assert done.returncode == 0, done.stderr
    assert completion.read_text() == "CPA_NEON" and _runs(count) == 0
    assert _models(asked) == ["gpt-6.2-sol", "gemini-4-neon"]


@pytest.mark.parametrize("agy_first", ["1", "0"])
def test_sol_itself_never_goes_to_antigravity(tmp_path: Path, agy_first: str):
    agy, count = _fake_agy(tmp_path, stdout=AGY_SUCCESS, rc=0)
    tools = tmp_path / "bin"
    tools.mkdir()
    ok = tools / "curl"
    ok.write_text(FAKE_CURL.replace('if model.startswith("gpt-"):', "if False:"), encoding="utf-8")
    ok.chmod(0o755)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("hi", encoding="utf-8")
    env = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "CPA_BASE_URL": "https://cpa.invalid/v1",
           "CPA_API_KEY": "test-only", "CURL_MODELS": str(tmp_path / "m.txt"), "MANUAL_LANE_AGY_FIRST": agy_first,
           "MANUAL_LANE_AGY_BIN": str(agy), "MANUAL_LANE_AGY_STATE_DIR": str(tmp_path / "state")}
    done = subprocess.run(["bash", str(SCRIPT), str(prompt), str(tmp_path / "c.txt"), "gpt-6.2-sol", "medium", "1"],
                          env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "c.txt").read_text() == "CPA_NEON" and _runs(count) == 0


def test_default_production_rules_never_fall_back_from_sol_to_neon(tmp_path: Path):
    agy, count = _fake_agy(tmp_path, stdout=AGY_SUCCESS, rc=0)
    done, completion, asked = _bridge(tmp_path, agy, tmp_path / "state", enable_neon_fallback=False)
    assert done.returncode == 1
    assert not completion.exists()
    assert _models(asked) == ["gpt-6.2-sol"]
    assert _runs(count) == 0
