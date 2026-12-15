"""Tests for the vtuber-slice CPA quality feedback spool and wire format."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import threading
from pathlib import Path

import pytest

from assets.manual_lane.remote import cpa_quality_feedback as qf, cpa_text, listen_windows as lw

RAW_SEG = "1e06d3019bc3abcd"
EXPECTED_CPA_TAG = hashlib.sha256(("cpa-route-v1:" + RAW_SEG).encode("ascii")).hexdigest()[:24]
CLIP_SALT = "clip_1215"
EXPECTED_CLIP_TAG = hashlib.sha256(f"{CLIP_SALT}\n{RAW_SEG}".encode()).hexdigest()[:8]


def test_parse_cpa_trace_matches_cpa_collector_and_never_exposes_raw_account():
    hdrs = {"X-CPA-TRACE-ID": f"20261215123045-{RAW_SEG.upper()}-01a27b9a-1111-4000-8000-0000DEADBEEF"}
    suffix, tag = qf.parse_cpa_trace(hdrs)
    assert suffix == "deadbeef"
    assert tag == EXPECTED_CPA_TAG
    assert RAW_SEG not in (tag or "")


@pytest.fixture
def feedback(tmp_path, monkeypatch):
    spool = tmp_path / "feedback.jsonl"
    posted = []

    def fake_post(req, timeout):
        events = json.loads(req.data)["events"]
        posted.extend(events)
        return io.BytesIO(json.dumps({"inserted": len(events)}).encode())

    monkeypatch.setenv("CPA_QUALITY_SPOOL", str(spool))
    monkeypatch.setenv("CPA_QUALITY_FEEDBACK_URL", "https://feedback.invalid")
    monkeypatch.setenv("CPA_QUALITY_FEEDBACK_TOKEN", "test-only")
    monkeypatch.setattr(qf.urllib.request, "urlopen", fake_post)
    return spool, posted


@pytest.mark.parametrize("flag, value", [
    ("--trace-id", f"tr-{RAW_SEG}-deadbeef"),
    ("--route-tag", RAW_SEG),
    ("--trace-id", "nothex00"),
    ("--route-tag", "x" * 24),
    ("--kind", f"bad message {RAW_SEG}"),
    ("--model", f"tr-{RAW_SEG}-deadbeef"),
])
def test_mark_error_rejects_unsafe_values_without_echo(feedback, capsys, flag, value):
    spool, posted = feedback
    with pytest.raises(SystemExit) as exc:
        qf.main(["mark-error", "--kind", "wrong_response", flag, value])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and value not in captured.err
    assert not spool.exists() and not posted


def test_mark_error_same_safe_record_on_disk_wire_and_stdout(feedback, capsys):
    spool, posted = feedback
    assert qf.main(["mark-error", "--kind", "wrong_response", "--trace-id", "DEADBEEF",
                    "--route-tag", EXPECTED_CPA_TAG.upper(), "--work-ref", CLIP_SALT]) == 0
    event = json.loads(capsys.readouterr().out)
    assert posted == [event] and json.loads(spool.read_text()) == event
    assert event["trace_id"] == "deadbeef" and event["route_tag"] == EXPECTED_CPA_TAG
    assert "work_ref" not in event and CLIP_SALT not in spool.read_text()


def test_text_failure_keeps_category_without_provider_message(feedback):
    spool, posted = feedback
    reason = cpa_text.completion_of({"status": "failed", "error": {"message": RAW_SEG}})["reason"]
    qf.emit_text_event(headers={}, model="gpt-6.2-sol", effort="high", http_status=200,
                       complete=False, error_code=reason[:48], latency_ms=7, sent_chars=30,
                       has_images=False, usage={"input_tokens": RAW_SEG}, attempt_index=1,
                       work_ref=CLIP_SALT)
    qf._drain_inflight()
    event = json.loads(spool.read_text())
    assert posted == [event] and event["error_code"] == "STATUS"
    assert RAW_SEG not in spool.read_text() and CLIP_SALT not in spool.read_text()


def test_flush_sanitizes_legacy_rows_and_counts_rejections_once(feedback, monkeypatch):
    spool, posted = feedback
    monkeypatch.setattr(qf, "BATCH_SIZE", 1)
    row = {"schema": "cpa_quality_event.v1", "project": "vtuber-slice", "stage": "human_review",
           "status": "manual_error", "recorded_at_utc": "2026-12-15T00:00:00Z",
           "trace_id": "deadbeef", "route_tag": EXPECTED_CPA_TAG, "human_error_kind": "wrong_response"}
    legacy = [dict(row, work_ref=CLIP_SALT, prompt=RAW_SEG),
              dict(row, trace_id=f"tr-{RAW_SEG}-deadbeef"), dict(row, route_tag=RAW_SEG)]
    original = "".join(json.dumps(ev) + "\n" for ev in legacy)
    spool.write_text(original)
    with monkeypatch.context() as offline:
        def unavailable(req, timeout):
            assert json.loads(req.data)["events"] == [row]
            raise OSError("offline")

        offline.setattr(qf.urllib.request, "urlopen", unavailable)
        with pytest.raises(OSError, match="offline"):
            qf.flush_spool()
    assert qf.flush_spool() == {"sent": 1, "inserted": 1, "rejected": 2}
    assert qf.flush_spool() == {"sent": 0, "inserted": 0, "rejected": 0}
    assert posted == [row] and spool.read_text() == original


def test_astra_listen_emits_cpa_feedback_without_polluting_clip_receipt(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(sys.modules, "tiktoken", None)  # no tokenizer downloads
    spool = tmp_path / "vtuber_spool.jsonl"
    monkeypatch.setenv("CPA_QUALITY_SPOOL", str(spool))
    monkeypatch.delenv("CPA_QUALITY_FEEDBACK_URL", raising=False)
    monkeypatch.setenv("CPA_BASE_URL", "https://fake-cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "sk-secret-vtuber-key-123456")
    monkeypatch.setattr(lw, "_load_agy_cli", lambda: None)

    sent_bodies = []

    class _Resp(io.BytesIO):
        def __init__(self, payload: dict):
            super().__init__(json.dumps(payload).encode("utf-8"))
            self.status = 200
            self.headers = {"X-CPA-TRACE-ID": f"1765553213-{RAW_SEG}-01a27b9a-1111-4000-8000-0000cafe1234"}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    def fake_open(req, *, timeout):
        sent_bodies.append(json.loads(req.data.decode("utf-8")))
        return _Resp({
            "status": "completed",
            "model": "gpt-6.3-astra",
            "output": [{"type": "message", "status": "completed", "content": [{"type": "output_text", "text": '{"lines":[{"start_s":0.4,"text":"秘密歌词"}]}'}]}],
            "usage": {"input_tokens": 520, "output_tokens": 80, "total_tokens": 600, "output_tokens_details": {"reasoning_tokens": 30}},
        })

    monkeypatch.setattr(lw, "_responses_open", fake_open)
    (tmp_path / "audio").mkdir()
    mp3 = tmp_path / "audio" / "W001.mp3"
    mp3.write_bytes(b"\xff\xf3fake-mp3")
    win = {"win": "W001", "audio": [10.0, 22.0], "core": [10.4, 21.6], "tempo": 1.0, "mp3": str(mp3)}
    state = {"exhausted": {}, "lock": threading.Lock(), "route_salt": CLIP_SALT}
    _, status = lw.one((win, {"name": "gpt-6.3-astra", "slug": "38m"}), outdir=tmp_path, prompt_tpl="听写提示" * 40, state=state)
    assert status == "OK"
    assert sent_bodies[0].get("instructions") == lw.RESPONSES_AUDIO_INSTRUCTIONS

    # Existing per-clip receipt still carries only salted 8-hex tag and zero trace_id / raw account
    suffix = hashlib.sha256(b"gpt-6.3-astra").hexdigest()[:12]
    receipt_text = (tmp_path / "audio" / f"W001.{suffix}.receipt.json").read_text(encoding="utf-8")
    receipt = json.loads(receipt_text)
    assert receipt["route_tag"] == EXPECTED_CLIP_TAG
    assert "trace_id" not in receipt_text and RAW_SEG not in receipt_text

    # Spool carries CPA-aligned 24-hex route_tag + 8-hex trace_id and zero transcript/secrets
    rows = [json.loads(line) for line in spool.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    ev = rows[0]
    assert ev["project"] == "vtuber-slice" and ev["task_type"] == "audio_listen"
    assert ev["trace_id"] == "cafe1234" and ev["route_tag"] == EXPECTED_CPA_TAG
    assert ev["audio_ok"] is True and ev["audio_duration_s"] == 12.0
    dumped = spool.read_text(encoding="utf-8").lower()
    for forbidden in (RAW_SEG, CLIP_SALT, "sk-secret", "秘密歌词"):
        assert forbidden not in dumped


def test_cpa_text_emits_cpa_feedback_without_polluting_out_json(tmp_path: Path, monkeypatch):
    spool = tmp_path / "text_spool.jsonl"
    monkeypatch.setenv("CPA_QUALITY_SPOOL", str(spool))
    monkeypatch.delenv("CPA_QUALITY_FEEDBACK_URL", raising=False)
    monkeypatch.setenv("CPA_BASE_URL", "https://fake-cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "sk-secret-text-key-123456")

    def fake_urlopen(_req, timeout=None):
        event = {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "model": "gpt-6.2-sol",
                "output_text": "隐私回答",
                "usage": {"input_tokens": 18000, "output_tokens": 300, "input_tokens_details": {"cached_tokens": 15000}},
            },
        }
        reply = io.BytesIO(("data: " + json.dumps(event) + "\n").encode("utf-8"))
        reply.headers = {"X-CPA-TRACE-ID": f"tr-{RAW_SEG}-01a27b9a-1111-4000-8000-0000beef9999"}
        return reply

    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", fake_urlopen)
    prompt = tmp_path / "p.txt"
    out = tmp_path / "out.json"
    prompt.write_text("长文本字幕" * 3000, encoding="utf-8")
    assert cpa_text.main([str(prompt), str(out), "--stream", "--model", "gpt-6.2-sol", "--effort", "high", "--route-salt", CLIP_SALT]) == 0

    out_text = out.read_text(encoding="utf-8")
    out_data = json.loads(out_text)
    assert out_data["http_log"][-1]["route_tag"] == EXPECTED_CLIP_TAG
    assert "trace_id" not in out_text and RAW_SEG not in out_text

    rows = [json.loads(line) for line in spool.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    ev = rows[0]
    assert ev["project"] == "vtuber-slice" and ev["task_type"] == "long_text"
    assert ev["trace_id"] == "beef9999" and ev["route_tag"] == EXPECTED_CPA_TAG
    assert ev["cached_tokens"] == 15000 and ev["input_tokens"] == 18000
    for forbidden in (RAW_SEG, CLIP_SALT, "sk-secret", "隐私回答", "长文本字幕"):
        assert forbidden not in spool.read_text(encoding="utf-8")


def test_remote_adapters_ship_quality_feedback_module_beside_remote_tools(tmp_path: Path):
    from fakes import FakeRemote, make_ctx
    from src.autoslice.manual_lane import adapters, step3_evidence

    assert adapters.QUALITY_FEEDBACK_SCRIPT.is_file()
    remote = FakeRemote(on_script=lambda *_: adapters.RemoteResult(0, json.dumps({
        "complete": True, "text": "{}", "model": "gpt-6.2-sol", "effort": "high",
        "stream": True, "prompt_sha256": hashlib.sha256(b"q\n").hexdigest(),
    }), ""))
    adapters.SshCpaJudge(remote).ask(call_id="c1", prompt_text="q", model="gpt-6.2-sol", effort="high", remote_dir="/r/clip")
    assert "/r/clip/cpa/c1/cpa_quality_feedback.py" in remote.files

    remote_listen = FakeRemote()
    ctx = make_ctx(tmp_path, remote=remote_listen, cpa=None, remote_dir="/r/clip")
    step3_evidence.upload_listen_tools(ctx)
    assert "/r/clip/listen/cpa_quality_feedback.py" in remote_listen.files
