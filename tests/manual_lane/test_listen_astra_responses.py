"""gpt-6.3-astra `/v1/responses` audio listening transport, audio-consumption gate, pool-400 retry, and pricing."""
from __future__ import annotations

from decimal import Decimal
import hashlib
import io
import json
import threading
import urllib.error

from assets.manual_lane.remote import listen_windows as lw
from scripts import probe_models
from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import cost_summary as cost, step3_evidence

ASTRA = "gpt-6.3-astra"
LEVEL = {"name": ASTRA, "slug": "38m"}
LINES = '{"lines": [{"start_s": 0.4, "text": "朝の風が吹いたら"}]}'
RAW_SEG = "1e06d3019bc3abcd"
PROMPT = "听" * 260 + "a" * 80


class _FakeResp(io.BytesIO):
    def __init__(self, payload: dict, status: int = 200, trace_seg: str = RAW_SEG):
        super().__init__(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.status = status
        self.headers = {"X-CPA-TRACE-ID": f"1765553213-{trace_seg}-request"}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def _make_window(tmp_path, name="W001", audio=(10.0, 22.0)):
    (tmp_path / "audio").mkdir(exist_ok=True)
    mp3 = tmp_path / "audio" / f"{name}.mp3"
    mp3.write_bytes(b"\xff\xf3fake-mp3-audio-bytes")
    return {"win": name, "audio": list(audio), "core": [audio[0] + 0.4, audio[1] - 0.4], "tempo": 1.0, "mp3": str(mp3)}


def test_astra_is_default_production_38m_and_priced_across_all_gpt_routes():
    assert step3_evidence.m38_model() == {"name": "gpt-6.3-astra", "slug": "38m"}
    assert cost.list_rate("gpt-6.3-astra") == (Decimal("8"), Decimal("40"))
    assert cost.cash_rate("gpt-6.3-astra") == (Decimal("1.6"), Decimal("8"))
    table = cost.price_table()
    assert table.routes["moeai_plus"]["astra"].input == Decimal("0.96")
    assert table.routes["moeai_plus"]["astra"].output == Decimal("4.8")
    assert table.routes["sudocode_plus"]["astra"].input == Decimal("1.6")
    assert table.routes["sudocode_pro"]["astra"].input == Decimal("3.2")


def test_astra_responses_audio_dispatches_data_url_records_salted_tag_and_reuses_heard_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("CPA_BASE_URL", "https://fake-cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "sk-secret-cpa-token-value-1234567890")
    monkeypatch.setenv("AUTOSLICE_CPA_GPT_AUTH_TIERS", json.dumps({RAW_SEG: "moeai_plus"}))
    monkeypatch.setattr(lw, "_load_agy_cli", lambda: None)

    seen_bodies = []

    def fake_open(req, *, timeout):
        assert req.full_url == "https://fake-cpa.invalid/v1/responses"
        seen_bodies.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp({
            "id": "resp_123",
            "status": "completed",
            "model": "gpt-6.3-astra",
            "output": [{"type": "message", "status": "completed", "content": [{"type": "output_text", "text": LINES}]}],
            "usage": {"input_tokens": 560, "output_tokens": 95, "total_tokens": 655,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 48}},
        })

    monkeypatch.setattr(lw, "_responses_open", fake_open)
    win = _make_window(tmp_path)
    state = {"exhausted": {}, "lock": threading.Lock(), "route_salt": "clip_1215"}
    _, status1 = lw.one((dict(win), LEVEL), outdir=tmp_path, prompt_tpl=PROMPT, state=state)
    assert status1 == "OK" and len(seen_bodies) == 1
    sent = seen_bodies[0]
    assert sent["model"] == "gpt-6.3-astra" and sent["reasoning"] == {"effort": "low"}
    assert sent["instructions"] == lw.RESPONSES_AUDIO_INSTRUCTIONS
    parts = sent["input"][0]["content"]
    assert parts[0]["type"] == "input_text" and parts[1]["type"] == "input_audio"
    assert parts[1]["audio_url"].startswith("data:audio/mpeg;base64,")

    suffix = hashlib.sha256(ASTRA.encode()).hexdigest()[:12]
    receipt = json.loads((tmp_path / "audio" / f"W001.{suffix}.receipt.json").read_text())
    assert receipt["transport"] == "cpa_responses"
    assert receipt["audio_check"]["verdict"] == pfc.CONSUMED
    assert receipt["key_tier"] == "moeai_plus"
    assert receipt["route_tag"] == hashlib.sha256(f"clip_1215\n{RAW_SEG}".encode()).hexdigest()[:8]
    assert RAW_SEG not in json.dumps(receipt)

    # Second call reuses cached record because receipt passes heard() audio check
    _, status2 = lw.one((dict(win), LEVEL), outdir=tmp_path, prompt_tpl=PROMPT, state=state)
    assert status2 == "reused" and len(seen_bodies) == 1


def test_astra_responses_audio_not_consumed_becomes_stall_and_pending_never_ok(tmp_path, monkeypatch):
    monkeypatch.setenv("CPA_BASE_URL", "https://fake-cpa.invalid")
    monkeypatch.setenv("CPA_API_KEY", "sk-secret-cpa-token-value-1234567890")
    monkeypatch.setattr(lw, "_load_agy_cli", lambda: None)
    monkeypatch.setattr(lw.time, "sleep", lambda _s: None)

    calls = []

    def dropped_audio_open(_req, *, timeout):
        calls.append(timeout)
        return _FakeResp({
            "status": "completed",
            "model": "gpt-6.3-astra",
            "output_text": LINES,
            "usage": {"input_tokens": 270, "output_tokens": 60, "total_tokens": 330},
        })

    monkeypatch.setattr(lw, "_responses_open", dropped_audio_open)
    win = _make_window(tmp_path)
    state = {"exhausted": {}, "lock": threading.Lock()}
    _, status = lw.one((dict(win), LEVEL), outdir=tmp_path, prompt_tpl=PROMPT, state=state)
    assert status == "PENDING"
    assert len(calls) == 2  # initial STALL + one immediate retry -> PENDING
    rec = json.loads((tmp_path / "W001.38m.json").read_text())
    assert all(pfc.AUDIO_NOT_CONSUMED in t["error"] for t in rec["tried"])

    suffix = hashlib.sha256(ASTRA.encode()).hexdigest()[:12]
    receipt = json.loads((tmp_path / "audio" / f"W001.{suffix}.receipt.json").read_text())
    assert receipt["status"] == pfc.AUDIO_NOT_CONSUMED
    assert receipt["audio_check"]["verdict"] == pfc.NOT_CONSUMED


def test_astra_retries_transient_400_audio_unsupported_and_succeeds(tmp_path, monkeypatch):
    monkeypatch.setenv("CPA_BASE_URL", "https://fake-cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "sk-secret-cpa-token-value-1234567890")
    monkeypatch.setattr(lw, "_load_agy_cli", lambda: None)
    slept = []
    monkeypatch.setattr(lw.time, "sleep", lambda s: slept.append(s))

    attempts = [0]

    def flaky_pool_open(req, *, timeout):
        attempts[0] += 1
        if attempts[0] < 3:
            err_body = io.BytesIO(json.dumps({"error": {"message": "invalid_request，当前模型或分组暂不支持音频输入"}}).encode("utf-8"))
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, err_body)
        return _FakeResp({
            "status": "completed",
            "model": "gpt-6.3-astra",
            "output_text": LINES,
            "usage": {"input_tokens": 580, "output_tokens": 80, "total_tokens": 660},
        })

    monkeypatch.setattr(lw, "_responses_open", flaky_pool_open)
    win = _make_window(tmp_path)
    state = {"exhausted": {}, "lock": threading.Lock()}
    _, status = lw.one((dict(win), LEVEL), outdir=tmp_path, prompt_tpl=PROMPT, state=state)
    assert status == "OK" and attempts[0] == 3 and len(slept) == 2


def test_probe_models_listening_slot_verifies_astra_responses_audio(monkeypatch):
    def ok_open(req, *, timeout):
        assert req.full_url.endswith("/v1/responses")
        body = json.loads(req.data.decode("utf-8"))
        assert body["model"] == "gpt-6.3-astra"
        assert body["input"][0]["content"][1]["audio_url"].startswith("data:audio/wav;base64,")
        return _FakeResp({
            "status": "completed",
            "model": "gpt-6.3-astra",
            "output_text": '{"lines": []}',
            "usage": {"input_tokens": 42, "output_tokens": 12, "total_tokens": 54},
        })

    monkeypatch.setattr(probe_models.cg, "_open", ok_open)
    ok_res = probe_models.probe_listening_slot("https://fake-cpa.invalid", "sk-test", "gpt-6.3-astra")
    assert ok_res["ok"] is True and ok_res["audio_check"]["verdict"] == pfc.CONSUMED

    def dropped_open(_req, *, timeout):
        return _FakeResp({
            "status": "completed",
            "model": "gpt-6.3-astra",
            "output_text": '{"lines": []}',
            "usage": {"input_tokens": 8, "output_tokens": 12, "total_tokens": 20},
        })

    monkeypatch.setattr(probe_models.cg, "_open", dropped_open)
    bad_res = probe_models.probe_listening_slot("https://fake-cpa.invalid", "sk-test", "gpt-6.3-astra")
    assert bad_res["ok"] is False


def test_astra_retries_inflated_input_tokens_and_accepts_normal_usage(tmp_path, monkeypatch):
    monkeypatch.setenv("CPA_BASE_URL", "https://fake-cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "sk-secret-cpa-token-value-1234567890")
    monkeypatch.setattr(lw, "_load_agy_cli", lambda: None)
    monkeypatch.setattr(lw.time, "sleep", lambda _s: None)

    attempts = [0]

    def z_then_clean(_req, *, timeout):
        attempts[0] += 1
        if attempts[0] == 1:
            return _FakeResp({
                "status": "completed",
                "model": "gpt-6.3-astra",
                "output_text": "  " + LINES,
                "usage": {"input_tokens": 98000, "output_tokens": 20000, "total_tokens": 118000},
            })
        return _FakeResp({
            "status": "completed",
            "model": "gpt-6.3-astra",
            "output_text": LINES,
            "usage": {"input_tokens": 580, "output_tokens": 80, "total_tokens": 660},
        })

    monkeypatch.setattr(lw, "_responses_open", z_then_clean)
    win = _make_window(tmp_path)
    state = {"exhausted": {}, "lock": threading.Lock()}
    _, status = lw.one((dict(win), LEVEL), outdir=tmp_path, prompt_tpl=PROMPT, state=state)
    assert status == "OK" and attempts[0] == 2
