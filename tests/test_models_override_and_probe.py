"""Single-source-of-truth `config/models.json` override and `scripts/probe_models.py` setup tests."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import urllib.error

import pytest
from PIL import Image

from assets.manual_lane.remote import listen_windows as lw
from scripts import probe_models
from src.autoslice import cpa_model_ladder as ladder, provider_failure_class as pfc
from src.autoslice.manual_lane import lane_rules, preflight, step3_evidence, step_io

ROOT = Path(__file__).resolve().parents[1]




def test_models_override_updates_every_pipeline_reader_in_lockstep(tmp_path, monkeypatch):
    ov = tmp_path / "models.json"
    ov.write_text(json.dumps({
        "schema": "autoslice.models.v1",
        "text_model": "gpt-5.4-custom",
        "vision_model": "gpt-5.4-vision",
        "listening_model": "gemini-2.5-flash",
        "listening_probe_model": "gemini-2.5-flash-lite",
        "fallback_model": "",
        "fallback_models": {},
    }), encoding="utf-8")
    monkeypatch.setenv(pfc.MODELS_ENV, str(ov))
    monkeypatch.setenv(lw.REPO_ENV, str(ROOT))

    assert lane_rules.rules("cpa")["model"] == "gpt-5.4-custom"
    assert lane_rules.rules("cpa")["vision_model"] == "gpt-5.4-vision"
    assert lane_rules.rules("cpa")["fallback_models"] == {}
    for purpose in ("boundary", "subtitle-agent", "entity-settle", "title", "title-judge", "review"):
        assert step_io._cpa_settings_of(purpose)[0] == "gpt-5.4-custom", purpose
    assert step_io.vision_models()[0] == "gpt-5.4-vision"
    assert step3_evidence.m38_model() == {"name": "gemini-2.5-flash", "slug": "38m"}
    assert step3_evidence.listening_models()[0]["name"] == "gemini-2.5-flash"
    assert lw.probe_model_name() == "gemini-2.5-flash-lite"
    assert pfc.configured_fallback_model("gemini-4-hydrogen") == ""
    assert ladder.quota_fallback_model("gpt-5.4-custom") == ""

    rep = preflight.Report()
    preflight._models_override_check(rep)
    assert rep.problems == 0 and any("gpt-5.4-custom" in ln and "gemini-2.5-flash" in ln for ln in rep.lines)

    # Invalid schema or unknown key is caught by preflight
    bad = tmp_path / "bad-models.json"
    bad.write_text(json.dumps({"schema": "autoslice.models.v1", "typo_key": "x"}), encoding="utf-8")
    monkeypatch.setenv(pfc.MODELS_ENV, str(bad))
    bad_rep = preflight.Report()
    preflight._models_override_check(bad_rep)
    assert bad_rep.problems == 1 and any("unknown keys" in ln for ln in bad_rep.lines)


def test_probe_models_write_list_and_secret_masking(tmp_path, monkeypatch, capsys):
    secret = "sk-super-secret-token-value-1234567890abcdef"
    env_file = tmp_path / "cpa.env"
    env_file.write_text(f"CPA_BASE_URL=https://gateway.example.test/v1\nCPA_API_KEY={secret}\n", encoding="utf-8")
    out_cfg = tmp_path / "config/models.json"

    # --write without --list/--probe writes validated config offline
    rc = probe_models.main([
        "--write", "--output", str(out_cfg),
        "--text-model", "gpt-5.4", "--vision-model", "gpt-5.4",
        "--listening-model", "gemini-2.5-flash", "--listening-probe-model", "",
    ])
    assert rc == 0 and out_cfg.is_file()
    written = json.loads(out_cfg.read_text(encoding="utf-8"))
    assert written["text_model"] == "gpt-5.4" and secret not in out_cfg.read_text(encoding="utf-8")
    capsys.readouterr()

    # Fake gateway HTTP responses for --list and --probe, including an upstream error echoing the secret
    class FakeResp:
        def __init__(self, data: dict, status: int = 200):
            self._raw = json.dumps(data).encode("utf-8")
            self.status = status
            self.headers = {}

        def read(self, _n: int = -1) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def fake_urlopen(req, timeout=20):
        url = req.full_url
        if url.endswith("/v1/models"):
            return FakeResp({"data": [{"id": "gpt-5.4"}, {"id": "gemini-2.5-flash"}]})
        if url.endswith("/v1beta/models"):
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, io.BytesIO(f"bad key {secret}".encode()))
        if url.endswith("/v1/responses"):
            body = json.loads(req.data)
            if isinstance(body["input"], list):
                question, media = body["input"][0]["content"]
                if media.get("type") == "input_audio":
                    assert media["audio_url"].startswith("data:audio/wav;base64,")
                    wav_bytes = base64.b64decode(media["audio_url"].split(",", 1)[1], validate=True)
                    assert wav_bytes[:4] == b"RIFF"
                    return FakeResp({
                        "status": "completed",
                        "model": body["model"],
                        "output_text": '{"lines": []}',
                        "usage": {"input_tokens": 42, "output_tokens": 12, "total_tokens": 54},
                    })
                assert "red" not in question["text"].lower()
                data = base64.b64decode(media["image_url"].split(",", 1)[1], validate=True)
                with Image.open(io.BytesIO(data)) as image:
                    assert image.size == (64, 64) and image.getpixel((0, 0)) == (255, 0, 0)
                return FakeResp({"status": "completed", "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": '{"color":"red"}'}]}]})
            return FakeResp({"status": "completed", "model": "gpt-5.4", "output_text": "{\"ok\": true}"})
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(probe_models.cg, "_open", fake_urlopen)
    monkeypatch.setattr(
        probe_models.cg, "generate",
        lambda **kw: probe_models.cg.Completion('{"lines":[]}', {}, {
            "status": "RESPONDED", "http_status": 200, "response_model": "gemini-2.5-flash",
            "audio_check": {"verdict": "consumed"},
        }),
    )

    rc2 = probe_models.main(["--env-file", str(env_file), "--output", str(out_cfg), "--probe"])
    captured = capsys.readouterr().out
    assert rc2 == 0
    assert secret not in captured
    doc = json.loads(captured)
    assert doc["ok"] is True
    assert doc["gateway"]["models"] == ["gpt-5.4", "gemini-2.5-flash"]
    assert doc["probes"]["text"]["ok"] and doc["probes"]["vision"]["ok"] and doc["probes"]["listening"]["ok"]

    # Non-2xx, a refusal, an empty answer and a text-only reply to the colour question all fail.
    for code, answer, vision in [(503, '{"ok":true}', False), (200, "no", False),
                                 (200, "  ", False), (200, '{"ok":true}', True)]:
        monkeypatch.setattr(probe_models.cg, "_open", lambda *a, **kw: FakeResp({"output_text": answer}, code))
        result = probe_models.probe_responses_slot("https://gateway.example.test", secret, "test", with_image=vision)
        assert result["ok"] is False

    def fail_http(req, **kwargs):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(secret.encode()))

    monkeypatch.setattr(probe_models.cg, "_open", fail_http)
    for options in (["--list"], ["--write", "--probe", "--text-model", "would-overwrite"]):
        assert probe_models.main(["--env-file", str(env_file), "--output", str(out_cfg), *options]) == 1
        captured = capsys.readouterr().out
        assert secret not in captured and json.loads(captured)["ok"] is False
        assert json.loads(out_cfg.read_text()) == written


@pytest.mark.parametrize("status,text,verdict", [
    (503, '{"lines":[]}', "consumed"), (200, "", "consumed"), (200, '{"lines":[]}', "undetermined"),
])
def test_listening_requires_a_real_answer_and_consumption(monkeypatch, status, text, verdict):
    comp = probe_models.cg.Completion(text, {}, {
        "status": "RESPONDED", "http_status": status, "audio_check": {"verdict": verdict},
    })
    monkeypatch.setattr(probe_models.cg, "generate", lambda **kw: comp)
    assert probe_models.probe_listening_slot("https://gateway.example.test", "test", "gemini-test")["ok"] is False
