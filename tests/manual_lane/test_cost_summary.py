"""Offline billing attribution, physical-call identity and alert delivery."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx

from src.autoslice.manual_lane import auto_run, cost_summary as cost
from src.autoslice.manual_lane.runner import Step, StepOutcome, run_clip, write_process

SUB = "2026-12-02"
PAID = "2026-12-05"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def sol(call_id, inputs, outputs=0, cache=0, **fields):
    return {"call_id": call_id, "model": "gpt-6.2-sol", "purpose": "subtitle-agent",
            "usage": {"input_tokens": inputs, "input_tokens_details": {"cached_tokens": cache},
                      "output_tokens": outputs, "output_tokens_details": {"reasoning_tokens": outputs // 2},
                      "total_tokens": inputs + outputs}, **fields}


def step(calls, when):
    return {"status": "DONE", "reason": "", "products": {}, "cpa": calls, "note": "", "at": when}


def state_file(task, cid, calls, when):
    return write(task / "state" / (cid + ".json"), {"steps": {"subtitles": step(calls, when)}})


@pytest.fixture(autouse=True)
def default_cutoff(monkeypatch):
    monkeypatch.delenv("MANUAL_LANE_SOL_PAID_AFTER", raising=False)


def test_dec2_clip_snapshot_and_cross_source_dedup(tmp_path):
    # Synthetic manual-lane-clip.v2, shaped like the retained 12-02 subtitle/review and AG receipt records.
    text = sol("agent-001", 1000, 100, 500, effort="high", stream=True, rc=0, complete=True, attempts=1,
               requests=1, file="/clip/cpa/agent-001", prompt_sha256="aa", response_sha256="bb")
    review = sol("review", 100, purpose="review", fallback_from="gpt-6.2-astra", rc=0)
    vision = {"call_id": "speaker-look-1", "kind": "vision", "purpose": "subtitle-frame",
              "model": "gemini-4-neon", "rc": 0, "elapsed_s": 1, "usage": {"input_tokens": 100,
              "output_tokens": 20, "input_tokens_details": {"cached_tokens": 60}}}
    listen = {"transport": "agy_cli", "agy_model": "gemini-4-hydrogen-low", "requested_model": "Gemini 4 Hydrogen",
              "agy_conversation_id": "conv-one", "status": "RESPONDED", "duration_seconds": 8,
              "usage": {"input_tokens": 400, "cache_read_tokens": 900, "output_tokens": 30,
                        "thinking_tokens": 20, "total_tokens": 430}}
    name = "AG0001.38m.json"
    write(tmp_path / "listen/receipts" / name, listen)
    write(tmp_path / "listen/receipts/copy.json", listen)
    write(tmp_path / "listen/receipts/reuse.json", {**listen, "agy_conversation_id": "copy", "shared_cache": True})
    local = {"call_id": "ocr1", "purpose": "speaker-screen", "kind": "local_ocr", "model": "ocr-engine"}
    old = sol("older-title", 12, model="gpt-6.1-sol", purpose="title")
    unknown = {"call_id": "image-edit", "model": "image-new", "usage": {"input_tokens": 3, "output_tokens": 5}}
    state = {"schema": "manual-lane-clip.v2", "clip": {"cid": "sample"}, "released": [], "reviewer_labels": {},
             "created_at": SUB, "updated_at": "2026-12-08", "steps": {"subtitles": step([
                 text, text, {**text, "call_id": "cached2", "cached": True}, vision,
                 {"call_id": "hear1", "receipt": "/old/root/listen/receipts/" + name}], SUB + "T08:30:00Z"),
                 "speaker": step([local], SUB), "review": step([review], SUB)},
             "review": {"call": "review", "cpa": [review], "applied": {}, "pending_rewind": []},
             "retitle_attempts": [{"id": "r", "cpa": [unknown], "archived_cpa": [old, review]}]}
    write(tmp_path / "subs/agent-trace.json", {"status": "COMPLETE", "total_tokens": 999999, "events": [
        {"event": "cpa_result", "call_id": "agent-001", "usage": text["usage"]},
        {"event": "listen_result", "result": {"receipt": "/old/root/listen/receipts/" + name,
         "usage": listen["usage"], "record": {"status": "OK"}}},
        {"event": "tool_result", "request": {"tool": "frame"}, "result": {"cpa": [vision]}},
        {"event": "listen_reused", "result": {"shared_cache": True, "usage": None}}]})
    calls = cost.summarize_clip(state, tmp_path)
    assert len(calls) == 7
    by_purpose = {c.purpose: c for c in calls}
    sub = by_purpose["subtitle-agent"]
    assert (sub.channel, sub.day, sub.tokens.cached, sub.tokens.reasoning) == ("cpa_gpt_unknown", SUB, 500, 50)
    assert (sub.cost_usd, sub.paid_usd, sub.payment) == (Decimal("0.00205"), None, "unknown")
    agy = next(c for c in calls if c.channel == "agy")
    assert (agy.tokens.input, agy.tokens.cached, agy.tokens.reasoning, agy.tokens.total) == (400, 900, 20, 430)
    assert (agy.cost_usd, agy.paid_usd) == (Decimal("0.000825"), 0)
    assert by_purpose["subtitle-frame"].channel == "gemini_unknown_channel"
    assert by_purpose["subtitle-frame"].paid_usd is None
    assert by_purpose["subtitle-frame"].cost_usd == Decimal("0.0006")
    assert by_purpose["retitle"].cost_usd is None and by_purpose["title"].day == ""
    assert by_purpose["speaker-screen"].cost_usd == 0
    section = cost.render_process_cost_section(calls)
    assert "共 7 次" in section and "本地 OCR 1 次" in section and "unknown" in section


def test_native_gemini_tiers_pricing_and_utc(tmp_path):
    usage = {"promptTokenCount": 100_000, "cachedContentTokenCount": 60_000, "candidatesTokenCount": 4_000,
             "thoughtsTokenCount": 1_000, "totalTokenCount": 105_000}
    for name, tier in (("p", "relay"), ("f", "free"), ("u", "UNKNOWN"), ("d", "paid_backup")):
        row = {"transport": "cpa_gemini_native", "wire_model": "gemini-4-neon", "request_id": name,
               "purpose": "audio", "status": "RESPONDED", "key_tier": tier, "usage": usage,
               "recorded_at": "2026-12-04T20:30:00-05:00"}
        write(tmp_path / "listen/receipts" / (name + ".json"), row)
    calls = cost.summarize_clip({}, tmp_path)
    assert len(calls) == 4
    assert all(c.day == PAID and c.cost_usd == Decimal(".375") for c in calls)
    assert all(c.tokens == cost.Tokens(100000, 60000, 5000, 1000, 105000) for c in calls)
    assert {(c.channel, c.paid_usd) for c in calls} == {
        ("cpa_gemini_relay", Decimal(".375")), ("cpa_gemini_paid_key", Decimal(".375")),
        ("cpa_gemini_free", 0), ("cpa_gemini_unknown", None)}
    table = cost.render_process_cost_section(calls)
    assert "| audio | cpa_gemini_relay | gemini-4-neon | 1 | 100,000 | 60,000 | 5,000 | $0.375 | $0.00 | $0.375 | 0 |" in table
    assert "回执实付 $0.00，付费估算 $0.75，现金未知 1 次" in table


def test_attempt_identities_partial_trace_and_unknown_usage(tmp_path):
    text = sol("judge", 200, 10)
    rejected = [{"attempt": 1, "usage": {"input_tokens": 10, "output_tokens": 1}}]
    # Multiple physical replies for a re-ask, a different step with a reused logical name, and a retained trace.
    state = {"steps": {"a": step([{**text, "rejected_answers": rejected},
                                  {**text, "rejected_answers": rejected}], SUB), "b": step([text], SUB)}}
    trace = {"events": [{"event": "cpa_result", **sol("agent-009", 11), "at": PAID},
                        {"event": "tool_result", "request": {"tool": "frame"}, "result": {"cpa": [
                            {"call_id": "frame-0", "model": "gemini-4-neon", "usage": None}]}},
                        {"event": "cpa_result", **sol("cached", 9999, cached=True)}]}
    write(tmp_path / "subs/agent-trace.b.json", trace)
    calls = cost.summarize_clip(state, tmp_path)
    assert len(calls) == 5
    assert sorted(c.tokens.input for c in calls if c.tokens.input is not None) == [10, 11, 200, 200]
    assert next(c for c in calls if c.tokens.input == 11).channel == "cpa_sol_paid"
    assert next(c for c in calls if c.tokens.input is None).cost_usd is None


def test_write_process_appends_changed_snapshot_from_latest_disk_state(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    s = Step(3, "subtitles", "字幕", lambda _: StepOutcome(True))
    path = ctx.clip_dir / "PROCESS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = f"旧步骤日志\r\n\n{cost.HEADING}\n旧表\n{cost.END}\n".encode()
    path.write_bytes(legacy)
    ctx.state.record(s.key, ok=True, reason="", products={}, cpa=[sol("a", 10)], note="")
    write_process(ctx, s, StepOutcome(True, note="first step"))
    assert path.read_bytes().startswith(legacy) and "共 1 次" in path.read_text()
    with path.open("ab") as f:
        f.write("\n## 独立操作\n保留这条记录\r\n".encode())
    unchanged = path.read_bytes()
    cost.refresh_process(ctx.state.path, ctx.clip_dir)
    assert path.read_bytes() == unchanged
    fresh = type(ctx.state).load(ctx.state.path)
    fresh.record(s.key, ok=True, reason="", products={}, cpa=[sol("a", 10), sol("b", 20)], note="")
    write_process(ctx, s, StepOutcome(True, note="second step"))
    updated = path.read_bytes()
    assert updated.startswith(unchanged)
    body = updated.decode()
    assert body.count(cost.HEADING) == 3 and body.count("牌价 USD | 回执实付 USD") == 2
    assert "共 2 次，30 tokens" in body and body.endswith(cost.END + "\n")
    assert body.index("first step") < body.index("保留这条记录") < body.index("second step") < body.rindex(cost.HEADING)
    # A previously interrupted write leaves a partial section. The last complete table still controls idempotence.
    with path.open("ab") as f:
        f.write(f"\n{cost.HEADING}\n不完整的快照".encode())
    partial = path.read_bytes()
    cost.refresh_process(ctx.state.path, ctx.clip_dir)
    assert path.read_bytes() == partial


def test_runner_appends_one_cost_snapshot_when_it_stops_after_two_steps(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    steps = [Step(3, "subtitles", "字幕", lambda _: StepOutcome(True, cpa=[sol("a", 10)])),
             Step(4, "speaker", "说话人", lambda _: StepOutcome(False, reason="FAILED", cpa=[sol("b", 20)]))]
    report = run_clip(ctx, steps)
    process = (ctx.clip_dir / "PROCESS.md").read_text()
    assert report.passed == [3] and report.stopped_at == 4
    assert process.count(cost.HEADING) == 1 and "共 2 次，30 tokens" in process
    assert process.rindex("停止（FAILED）") < process.index(cost.HEADING)


def test_local_ocr_reads_existing_frame_results_without_recharging_vision(tmp_path):
    write(tmp_path / "speaker/screen-readings.json", {"ocr_model": "cpu-ocr", "ocr_frames": 1, "vision_frames": 1,
          "calls": [{"model": "gemini-4-neon"}], "frames": [{"id": "p1", "t": 1, "source": "local_ocr"},
                                                           {"id": "p2", "t": 3, "source": "vision"}]})
    calls = cost.summarize_clip({}, tmp_path)
    assert len(calls) == 1 and calls[0].model == "cpu-ocr" and calls[0].paid_usd == 0


def test_exact_boundary_concurrent_clip_checks_and_round_summary(tmp_path, monkeypatch):
    today = cost.datetime.now(cost.timezone.utc).date().isoformat()
    # Explicit tier works both before and after the subscription cutoff.
    for amount in (199, 200):
        state_file(tmp_path, "s", [sol("first", amount * 5000, billing_tier="moeai")], today)
        assert cost.check_daily_paid_alert(tmp_path) is None
        assert not (tmp_path / "auto").exists()
    state_file(tmp_path, "t", [sol("other-clip", 5000, billing_tier="paid")], today)
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _: cost.check_daily_paid_alert(tmp_path), range(8)))
    [message] = [r for r in replies if r]
    assert "$2.01" in message
    report = next((tmp_path / "auto/alerts/reports").glob("ALERT_*.txt"))
    assert len(report.read_text().splitlines()) == 1
    receipt = tmp_path / "auto" / f"paid-alert-{today}.json"
    assert json.loads(receipt.read_text())["paid_usd"] == 2.01
    monkeypatch.setattr(auto_run, "_states", lambda _task: {})
    monkeypatch.setattr(auto_run, "pending", lambda *_a, **_kw: ([], []))
    result = auto_run.auto_round(tmp_path, discover_days=lambda: {}, run_clips=lambda _: 0, upload=False)
    assert result["status"] == "ROUND_DONE" and result["run_exit_code"] == 0 and result["paid_warning"] == message
    assert len(report.read_text().splitlines()) == 1


def test_post_cutoff_cross_clip_sum_day_reset_and_prior_subscription(tmp_path, monkeypatch):
    state_file(tmp_path, "a", [sol("same", 600_000)], PAID)
    state_file(tmp_path, "b", [sol("same", 405_000, recorded_at="2026-12-04T20:30:00-05:00"),
                               sol("past", 9_000_000, at=SUB)], SUB)
    unknown = {"model": "gemini-4-hydrogen", "transport": "cpa_gemini_native",
               "usage": {"input_tokens": 4_000_000, "output_tokens": 0}}
    write(tmp_path / "clips/a/listen/receipts/gem.json", {**unknown, "recorded_at": PAID})
    assert cost.check_daily_paid_alert(tmp_path, today_utc=SUB) is None
    monkeypatch.setenv("MANUAL_LANE_SOL_PAID_AFTER", PAID)
    assert cost.check_daily_paid_alert(tmp_path, today_utc=PAID) is None
    monkeypatch.delenv("MANUAL_LANE_SOL_PAID_AFTER")
    elsewhere = tmp_path / "operator"
    warning = cost.check_daily_paid_alert(tmp_path, today_utc=PAID, alert_dir=elsewhere)
    assert "$2.01" in warning and "未知档牌价 $6.00" in warning
    assert cost.check_daily_paid_alert(tmp_path, today_utc=PAID, alert_dir=elsewhere) is None
    tomorrow = "2026-12-06"
    assert cost.check_daily_paid_alert(tmp_path, today_utc=tomorrow, alert_dir=elsewhere) is None
    write(tmp_path / "clips/b/listen/receipts/paid.json",
          {**unknown, "at": tomorrow, "key_tier": "paid_relay", "request_id": "listen"})
    warning = cost.check_daily_paid_alert(tmp_path, today_utc=tomorrow, alert_dir=elsewhere)
    assert "$6.00" in warning and tomorrow in warning
    assert len(list((elsewhere / "reports").glob("ALERT_*.txt"))) == 2
    assert len(list((tmp_path / "auto").glob("paid-alert-*.json"))) == 2


def test_cutoff_is_strict_and_undated_records_do_not_acquire_the_scan_date(tmp_path):
    for when in (SUB, "2026-12-04"):
        state_file(tmp_path, "s", [sol("s", 2_000_000)], when)
        assert cost.check_daily_paid_alert(tmp_path, today_utc=when) is None
    write(tmp_path / "state/archive.json", {"updated_at": PAID, "retitle_attempts": [
        {"id": "r", "at": PAID, "archived_cpa": [sol("historical", 20_000_000)]}]})
    assert cost.check_daily_paid_alert(tmp_path, today_utc=PAID) is None


def test_delivery_io_error_preserves_clip_and_is_retried(tmp_path, monkeypatch, caplog):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    s = Step(3, "subtitles", "subtitle", lambda _: StepOutcome(True, cpa=[sol("s", 1_100_000, billing_tier="paid")]))
    marker = Step(4, "speaker", "speaker", lambda _: StepOutcome(True))
    def failing(*_args):
        raise OSError("fixture delivery error")
    with monkeypatch.context() as patch:
        patch.setattr(cost.runner_alerts, "write_alert", failing)
        report = run_clip(ctx, [s, marker])
    assert report.passed == [3, 4] and report.stopped_at is None and "下次重试" in caplog.text
    assert not list((tmp_path / "auto").glob("paid-alert-*.json"))
    assert "$2.20" in cost.check_daily_paid_alert(tmp_path)
    assert cost.check_daily_paid_alert(tmp_path) is None


def test_recover_append_before_atomic_receipt_without_double_delivery(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import step_io
    state_file(tmp_path, "s", [sol("s", 2_000_000)], PAID)
    def failing(*_args):
        raise PermissionError("fixture acknowledgement error")
    with monkeypatch.context() as patch:
        patch.setattr(step_io, "_write_atomic", failing)
        assert "下次重试" in cost.check_daily_paid_alert(tmp_path, today_utc=PAID)
    assert "$4.00" in cost.check_daily_paid_alert(tmp_path, today_utc=PAID)
    report = next((tmp_path / "auto/alerts/reports").glob("ALERT_*.txt"))
    assert len(report.read_text().splitlines()) == 1


def test_paid_receipt_in_two_clips_and_distinct_request_ids(tmp_path):
    seen = sol("same-logical-name", 800_000, request_id="physical-1")
    state_file(tmp_path, "a", [seen], PAID)
    state_file(tmp_path, "b", [seen], PAID)
    assert cost.check_daily_paid_alert(tmp_path, today_utc=PAID) is None
    state_file(tmp_path, "b", [seen, {**seen, "request_id": "physical-2"}], PAID)
    assert "$3.20" in cost.check_daily_paid_alert(tmp_path, today_utc=PAID)


def test_retained_billing_amount_and_invalid_sol_cache_counter(tmp_path):
    rows = [sol("bill", 100_000, cache=150_000, billing_tier="paid", cost_usd=0.13),
            sol("attempt", 2_000_000, status="DISPATCH_RESERVED")]
    [call] = cost.summarize_clip({"steps": {"text": step(rows, SUB)}}, tmp_path)
    assert (call.cost_usd, call.paid_usd, call.payment) == (Decimal(".2"), Decimal(".13"), "recorded")


def test_existing_pre_cutoff_receipts_contribute_to_utc_alert_without_tier(tmp_path):
    # Records already on disk at the first alert check, including an older receipt without a route tag.
    when = "2026-12-01T19:15:00-05:00"
    paid = sol("charged", 100_000, cost_usd="1.50", request_id="existing", recorded_at=when)
    state_file(tmp_path, "a-estimate", [sol("copy", 100_000, billing_tier="moeai", request_id="existing")], SUB)
    state_file(tmp_path, "b-receipts", [paid, sol("new", 255_000, billing_tier="moeai"),
                                       sol("unattributed", 10_000_000),
                                       sol("subscription", 10_000_000, billing_tier="subscription")], SUB)
    assert cost.check_daily_paid_alert(tmp_path, today_utc="2026-12-01") is None
    warning = cost.check_daily_paid_alert(tmp_path, today_utc=SUB)
    assert "付费合计 $2.01" in warning
    assert "回执实付 $1.50，付费估算 $0.51，现金未知 1 次" in warning
    receipt = json.loads((tmp_path / "auto" / f"paid-alert-{SUB}.json").read_text())
    assert (receipt["recorded_paid_usd"], receipt["estimated_paid_usd"]) == (1.50, .51)
    assert cost.check_daily_paid_alert(tmp_path, today_utc=SUB) is None


def test_duplicate_projection_supplies_missing_billing_evidence(tmp_path):
    raw = {"request_id": "x", "model": "gemini-4-neon", "key_tier": "UNKNOWN",
           "call_id": "review", "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}
    record = {"steps": {"review": step([raw], SUB)}, "review": {"cpa": [{**raw, "key_tier": "paid"}]}}
    [call] = cost.summarize_clip(record, tmp_path)
    assert call.channel == "cpa_gemini_paid_key" and call.paid_usd == 3 and call.day == SUB
