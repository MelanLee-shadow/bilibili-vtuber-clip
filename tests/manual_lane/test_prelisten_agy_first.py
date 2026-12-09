"""The early screen scout asks Antigravity before CPA, like every other vision call (维护者 U666/U667, REQUIREMENTS §8):
the command the lane sends must not switch agy off, and with the environment it does send, the shared pick_frame
reaches the official `agy` CLI first, falls back to CPA on a refusal, and reads and writes the one cooldown table."""

from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice.manual_lane import prelisten_screen
from src.autoslice.manual_lane.adapters import RemoteResult
from tests.manual_lane.fakes import FakeRemote, make_ctx
from tests.manual_lane.test_agy_first_fallback import REAL_QUOTA_STDOUT, REMOTE_DIR, _fake_agy, _load, _runs

SUCCESS_STDOUT = json.dumps({"conversation_id": "c1", "status": "SUCCESS", "response": "AGY_SAYS", "usage": {},
                             "duration_seconds": 1, "finished_reason": "stop"})


def _worker_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The exports of the command `prepare` sends to the media host, as the remote shell would see them."""
    monkeypatch.delenv("MANUAL_LANE_AGY_FIRST", raising=False)      # the suite guard; the lane process does not set it in production
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=SimpleNamespace())
    monkeypatch.setattr(prelisten_screen.speaker_v8, "people", lambda _: 1)
    monkeypatch.setattr(prelisten_screen, "participant_names", lambda *_a, **_kw: [prelisten_screen.channel.HOST])
    monkeypatch.setattr(prelisten_screen, "_windows", lambda *_: [{"start": 0., "end": 1., "text": "文字", "cue_ids": [1], "times": [.5]}])
    monkeypatch.setattr(prelisten_screen, "_timed_words", lambda *_: [])
    monkeypatch.setattr(prelisten_screen, "_chat", lambda *_: [])
    monkeypatch.setattr(prelisten_screen, "vision_models", lambda: ("gemini-4-neon", "gemini-4-hydrogen", "low"))
    bodies: list[str] = []

    def run(_ctx, _name, body, **_kwargs):
        bodies.append(body)
        return RemoteResult(1, "", "not dispatched in test")

    monkeypatch.setattr(prelisten_screen, "_run_remote", run)
    prelisten_screen.prepare(ctx, [], [], ctx.state.data["clip"], 2.)
    assert len(bodies) == 1
    env: dict[str, str] = {}
    for group in re.findall(r"export ((?:\w+=[^\s;]*\s*)+)", bodies[0]):
        env.update(pair.split("=", 1) for pair in group.split())
    assert env["MANUAL_LANE_VISION_MODEL"] == "gemini-4-neon"
    return env


def test_scout_command_does_not_switch_antigravity_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _worker_env(tmp_path, monkeypatch)
    agy_cli = _load("agy_cli")
    assert "MANUAL_LANE_AGY_FIRST" not in env
    assert agy_cli.is_enabled({"MANUAL_LANE_REMOTE_REPO": "/opt/bilive/autoslice/current/repo", **env}) is True


def test_scout_asks_antigravity_first_then_cpa_with_the_lane_cooldown_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _worker_env(tmp_path / "ctx", monkeypatch)
    sys.path.insert(0, str(REMOTE_DIR))
    pick_frame = _load("pick_frame")
    agy_cli = _load("agy_cli")
    state_dir = tmp_path / "agy-state"
    monkeypatch.setattr(pick_frame, "_load_agy_cli", lambda: agy_cli)
    for key, value in {"MANUAL_LANE_REMOTE_REPO": "/opt/bilive/autoslice/current/repo", **env}.items():
        if key.startswith("MANUAL_LANE_AGY_") or key == "MANUAL_LANE_REMOTE_REPO":
            monkeypatch.setenv(key, value)
    monkeypatch.setenv(agy_cli.STATE_DIR_ENV, str(state_dir))
    image = base64.b64encode(_jpeg()).decode("ascii")
    cpa_calls: list[str] = []
    monkeypatch.setattr(pick_frame, "_send_vision", lambda *a, **_kw: cpa_calls.append(a[2]) or pytest.fail("CPA asked"))

    (tmp_path / "ok").mkdir()
    (tmp_path / "quota").mkdir()
    answered, count = _fake_agy(tmp_path / "ok", stdout=SUCCESS_STDOUT, rc=0)
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(answered))
    call: dict[str, object] = {}
    assert pick_frame._agy_ask(image, "q?", "gemini-4-neon", "low", call) == "AGY_SAYS"
    assert call["transport"] == "agy_cli" and _runs(count) == 1 and cpa_calls == []

    refusing, count2 = _fake_agy(tmp_path / "quota", stdout=REAL_QUOTA_STDOUT, rc=3)
    monkeypatch.setenv("MANUAL_LANE_AGY_BIN", str(refusing))
    def channels():            # the one order of the channels (pfc.agy_first): a refused or cooling agy goes on to CPA
        return pick_frame.pfc.agy_first(lambda: pick_frame._agy_ask(image, "q?", "gemini-4-neon", "low", {}),
                                         lambda: "CPA_LEG", label="gemini-4-neon", tag="AGY_VISION_FALLBACK_TO_CPA")

    assert channels() == "CPA_LEG"                                                     # refused: the caller goes on to CPA
    table = json.loads((state_dir / "agy-cooldown.json").read_text())                  # the table text, listening and covers share
    assert "neon" in table and _runs(count2) == 1
    assert channels() == "CPA_LEG"
    assert _runs(count2) == 1                                                          # cooling: agy not started again


def _jpeg() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (320, 180), (9, 9, 9)).save(buf, format="JPEG")
    return buf.getvalue()


def test_scout_fallback_model_comes_from_lane_rules_and_asks_antigravity_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The scout worker no longer empties pick_frame's fallback: Neon refused on Antigravity and on CPA moves to the
    lane_rules fallback (Hydrogen), which again asks Antigravity before CPA."""
    import importlib
    import io
    import urllib.error

    env = _worker_env(tmp_path / "ctx", monkeypatch)
    assert "MANUAL_LANE_FALLBACK_MODEL" not in env
    for name, module in list(sys.modules.items()):                  # a fresh import under the command's environment
        if str(getattr(module, "__file__", "") or "").startswith(str(REMOTE_DIR)):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(str(REMOTE_DIR))
    monkeypatch.setenv("MANUAL_LANE_REMOTE_REPO", "/opt/bilive/autoslice/current/repo")
    monkeypatch.setenv("MANUAL_LANE_VISION_MODEL", env["MANUAL_LANE_VISION_MODEL"])
    monkeypatch.delenv("MANUAL_LANE_FALLBACK_MODEL", raising=False)
    monkeypatch.delenv("MANUAL_LANE_AGY_FIRST", raising=False)
    worker = importlib.import_module("prelisten_screen_frames")
    pick_frame, agy_cli = sys.modules["pick_frame"], importlib.import_module("agy_cli")
    order: list[str] = []

    def ask_vision(_q, _images, model, *, effort, timeout=None):
        order.append(f"agy {model}")
        raise agy_cli.AgyFallbackError("quota", "Individual quota reached")

    def send(_base, _key, model, _effort, _image, _question, _max, **_kw):
        order.append(f"cpa {model}")
        if model == "gemini-4-neon":
            raise urllib.error.HTTPError("https://cpa.invalid", 403, "quota", {}, io.BytesIO(json.dumps(
                {"error": {"code": "insufficient_user_quota", "type": "permission_error"}}).encode()))
        return {"status": "completed", "output_text": "CPA_HYDROGEN",
                "output": [{"type": "message", "status": "completed", "content": [{"text": "CPA_HYDROGEN"}]}]}

    monkeypatch.setattr(agy_cli, "ask_vision", ask_vision)
    monkeypatch.setattr(pick_frame, "_send_vision", send)
    seen: dict[str, object] = {}

    def run(*_a, **_kw):
        seen["fallback"] = pick_frame.FALLBACK_MODEL
        seen["answer"] = pick_frame.ask("https://cpa.invalid/v1", "k", base64.b64encode(_jpeg()).decode("ascii"), "q?")
        return {"status": "complete", "evidence": []}

    monkeypatch.setattr(worker, "run", run)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"stamp": "s"}), encoding="utf-8")
    assert worker.main(["prelisten_screen_frames.py", str(tmp_path / "cut.mp4"), str(tmp_path), str(request), str(tmp_path / "out.json")]) == 0
    assert seen == {"fallback": "gemini-4-hydrogen", "answer": "CPA_HYDROGEN"}
    assert order == ["agy gemini-4-neon", "cpa gemini-4-neon", "agy gemini-4-hydrogen", "cpa gemini-4-hydrogen"]
    assert pick_frame.FALLBACK_MIN_TOKENS == worker.SCOUT_OUTPUT_TOKENS      # the probe's small budget stays
