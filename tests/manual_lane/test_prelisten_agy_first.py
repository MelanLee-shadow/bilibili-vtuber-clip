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




def _jpeg() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (320, 180), (9, 9, 9)).save(buf, format="JPEG")
    return buf.getvalue()


