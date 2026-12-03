"""Match retained usage to its original text receipt without consulting a provider."""
from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import sys
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx

from src.autoslice.manual_lane import adapters, cost_receipts, cost_summary
from src.autoslice.manual_lane.runner import Step, StepOutcome, write_process

DAY = "2026-10-24"
USAGE = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}
HTTP = {"completion": {"complete": True}, "http_log": [{"status": "FINISHED", "http": 200, "complete": True}]}
AGY = {"transport": "agy_cli", "agy_model": "gemini-4-neon-high", "agy_conversation_id": "conv-123"}


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def stored(call, prompt, *, response="合成回答", **attrs):
    return {"call_id": call, "model": "gemini-4-neon", "effort": "high", "usage": USAGE,
            "prompt_sha256": digest(prompt), "response_sha256": digest(response), **attrs}


def terminal(folder, call, prompt, *, response="合成回答", **attrs):
    folder.mkdir(parents=True, exist_ok=True)
    wire = prompt + "\n"
    (folder / f"{call}.prompt.txt").write_bytes(wire.encode())
    fields = {"model": "gemini-4-neon", "effort": "high", "usage": USAGE, "complete": True,
              "text": response, "prompt_sha256": digest(wire.replace("\r\n", "\n")), **attrs}
    (folder / f"{call}.out.json").write_text(json.dumps(fields))


def setup(tmp_path, monkeypatch):
    root = tmp_path / "media"
    monkeypatch.setattr(cost_summary, "layout", lambda: SimpleNamespace(work_root=str(root)))
    ctx = make_ctx(tmp_path / "control", remote=FakeRemote(), cpa=FakeCpa([]),
                   remote_dir=str(root / DAY / "clip"))
    return ctx, root / DAY / "clip" / "cpa"


def test_process_and_utc_alert_recover_positive_amount_and_provider_from_wrongly_projected_state(tmp_path, monkeypatch):
    ctx, media = setup(tmp_path, monkeypatch)
    ctx.adapters.remote = adapters.LocalRemote(scripts_dir=str(media / "not-used"))
    prompt = "deck\r\nanswer"
    terminal(media, "agy-answer", prompt, **AGY)
    terminal(media, "spend--fallback--reply-3", prompt, cost_usd="2.13", billing_tier="paid_relay",
             recorded_at="2026-12-01T19:50:00-05:00", **HTTP)
    terminal(media, "cpa-no-cost", prompt, **HTTP)
    terminal(media, "unproven", prompt)
    step = Step(7, "title_cover", "标题封面", lambda _: StepOutcome(True))
    rows = [stored("agy-answer", prompt), stored("spend", prompt, fallback_from="gpt-6.2-sol", usage=None),
            stored("cpa-no-cost", prompt), stored("unproven", prompt)]
    ctx.state.record(step.key, ok=True, reason="", products={}, cpa=rows, note="")
    ctx.state.data["steps"][step.key]["at"] = "2026-12-03T00:14:00Z"
    ctx.state.save()
    write_process(ctx, step, StepOutcome(True))
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert "| title_cover | agy | gemini-4-neon-high |" in process
    assert "| title_cover | cpa_gemini_unknown |" in process
    assert "| title_cover | gemini_unknown_channel |" in process
    assert "回执实付 $2.13，付费估算 $0.00" in process
    calls = cost_summary.summarize_clip(ctx.state.data, ctx.clip_dir)
    paid, = [call for call in calls if call.payment == "recorded"]
    assert (paid.paid_usd, paid.tokens.total, paid.day) == (Decimal("2.13"), 150, "2026-12-02")
    alert = cost_summary.check_daily_paid_alert(ctx.state.path.parent.parent, today_utc="2026-12-02")
    assert "回执实付 $2.13" in alert
    assert cost_summary.check_daily_paid_alert(ctx.state.path.parent.parent, today_utc="2026-12-03") is None
    assert not (media / "not-used").exists()


def test_stale_prompt_conflicting_usage_ambiguous_retries_and_cross_clip_path_stay_unknown(tmp_path, monkeypatch):
    ctx, media = setup(tmp_path, monkeypatch)
    prompt = "current"
    terminal(media, "stale-prompt", "older", **AGY)
    terminal(media, "wrong-usage", prompt, usage={**USAGE, "input_tokens": 101}, **AGY)
    terminal(media, "ambiguous", prompt, **AGY)
    terminal(media, "ambiguous--reply-2", prompt, **{**AGY, "agy_conversation_id": "conv-retry"})
    other = media.parent.parent / "other-clip" / "cpa"
    terminal(other, "symlink", prompt, **AGY)
    for suffix in (".prompt.txt", ".out.json"):
        (media / ("symlink" + suffix)).symlink_to(other / ("symlink" + suffix))
    rows = [stored(name, prompt, file=str(other / name))
            for name in ("stale-prompt", "wrong-usage", "ambiguous", "symlink")]
    ctx.state.record("title", ok=True, reason="", products={}, cpa=rows, note="")
    calls = cost_summary.summarize_clip(ctx.state.data, ctx.clip_dir)
    assert len(calls) == 4 and {c.channel for c in calls} == {"gemini_unknown_channel"}
    assert {c.payment for c in calls} == {"unknown"}
    ctx.state.data["clip"]["remote_dir"] = str(other.parent)
    assert cost_receipts.clip_key(ctx.state.data, ctx.clip_dir, media.parents[2]) is None


def test_matching_current_receipt_does_not_merge_same_reply_from_an_old_prompt(tmp_path, monkeypatch):
    ctx, media = setup(tmp_path, monkeypatch)
    terminal(media, "judge", "new", **HTTP)
    rows = [stored("judge", "old", usage={**USAGE, "input_tokens": 101}),
            stored("judge", "new", transport="UNKNOWN")]
    ctx.state.record("review", ok=True, reason="", products={}, cpa=rows, note="")
    assert {(call.channel, call.tokens.input) for call in cost_summary.summarize_clip(ctx.state.data, ctx.clip_dir)} == {
        ("gemini_unknown_channel", 101), ("cpa_gemini_unknown", 100)}


def test_detached_reader_returns_only_usage_evidence_and_no_prompt_or_answer(tmp_path, monkeypatch):
    ctx, media = setup(tmp_path, monkeypatch)
    terminal(media, "judge", "private-input", response="private-answer", **AGY)
    called = []

    def ssh(host, command, *, timeout, input_bytes):
        called.append(host)
        args = shlex.split(command)
        assert args[1:3] == ["-B", "-c"]
        assert b"private-input" not in input_bytes and b"private-answer" not in input_bytes
        result = subprocess.run([sys.executable, *args[1:]], input=input_bytes, capture_output=True, check=True)
        assert b"private-input" not in result.stdout and b"private-answer" not in result.stdout
        return adapters.RemoteResult(result.returncode, result.stdout.decode(), "")

    monkeypatch.setattr(adapters, "_ssh", ssh)
    ctx.state.record("title", ok=True, reason="", products={},
                     cpa=[stored("judge", "private-input", response="private-answer")], note="")
    remote = adapters.SshRemote(host="receipt-fixture", scripts_dir="/not-used")
    call, = cost_summary.summarize_clip(ctx.state.data, ctx.clip_dir, remote=remote)
    assert call.channel == "agy" and called == ["receipt-fixture"]


@pytest.mark.parametrize(("attribution", "transport"), [(AGY, "agy_cli"), (HTTP, "cpa_responses"), ({}, None)])
def test_adapter_persists_transport_from_verified_payload(attribution, transport):
    payload = {"complete": True, "text": "sample", "usage": USAGE, "cost_usd": "0.19", **attribution}
    answer = adapters._decode_cpa_result(call_id="title", prompt_text="question", model="gemini-4-neon",
                                         effort="high", payload=payload, rc=0, elapsed_s=2.0, stderr="")
    assert answer.get("transport") == transport
    assert answer["cost_usd"] == "0.19" and answer["usage"] == USAGE
