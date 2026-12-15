"""Offline billing attribution, cash pricing and physical-call identity. Spend is recorded, never alerted."""
from __future__ import annotations

import json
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
    # List price is the comparison column; the relay pool's cash is far lower (CNY 0.102 = 0.014167 USD at 7.2).
    assert all(c.day == PAID and c.cost_usd == Decimal(".375") for c in calls)
    assert all(c.tokens == cost.Tokens(100000, 60000, 5000, 1000, 105000) for c in calls)
    assert {(c.channel, c.paid_usd) for c in calls} == {
        ("cpa_gemini_relay", Decimal("0.014167")), ("cpa_gemini_paid_key", Decimal(".375")),
        ("cpa_gemini_free", 0), ("cpa_gemini_unknown", None)}
    table = cost.render_process_cost_section(calls)
    assert ("| audio | cpa_gemini_relay | gemini-4-neon | 1 | 100,000 | 60,000 | 5,000 | 60.0% "
            "| ¥0.102 | ¥0.00 | ¥0.102 | ¥0.00 | 0 | $0.375 |") in table
    assert "现金 ¥2.802（回执实付 ¥0.00，付费估算 ¥2.802）" in table   # relay 0.102 + paid key 0.375 USD x 7.2
    assert "未知档按通道上限另计 ¥0.102" in table and "缓存命中率 60.0%" in table
    assert "按通道：cpa_gemini_free 1 次 ¥0.00；cpa_gemini_paid_key 1 次 ¥2.70；" in table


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
    assert next(c for c in calls if c.tokens.input == 11).channel == "cpa_sol_moeai"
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
    assert body.count(cost.HEADING) == 3 and body.count("| 现金未知次数 | 牌价 USD |") == 2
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


def test_over_the_former_threshold_makes_no_alert_and_no_paid_warning(tmp_path, monkeypatch, caplog):
    # Owner's requirement (section 8): no paid alert. Spend is only recorded: USD 4.00 on one UTC day, twice the old limit.
    today = cost.datetime.now(cost.timezone.utc).date().isoformat()
    state_file(tmp_path, "s", [sol("big", 57_600_000, billing_tier="moeai")], today)
    state_file(tmp_path, "t", [sol("other-clip", 5000, billing_tier="paid")], today)
    assert not hasattr(cost, "check_daily_paid_alert") and not hasattr(auto_run, "round_paid_warning")
    monkeypatch.setattr(auto_run, "_states", lambda _task: {})
    monkeypatch.setattr(auto_run, "pending", lambda *_a, **_kw: ([], []))
    result = auto_run.auto_round(tmp_path, discover_days=lambda: {}, run_clips=lambda _: 0, upload=False)
    assert result["status"] == "ROUND_DONE" and result["run_exit_code"] == 0 and "paid_warning" not in result
    assert not list((tmp_path / "auto").glob("paid-alert-*")) and not (tmp_path / "auto/alerts").exists()
    # the same spend is still accounted: in the clips' summaries and in one plain log line at the end of a clip
    with caplog.at_level("INFO"):
        ctx = make_ctx(tmp_path / "control", remote=FakeRemote(), cpa=FakeCpa([]))
        s = Step(3, "subtitles", "subtitle", lambda _: StepOutcome(True, cpa=[sol("p", 1_100_000, billing_tier="paid")]))
        report = run_clip(ctx, [s])
    assert report.passed == [3] and report.stopped_at is None
    line = next(r.getMessage() for r in caplog.records if "付费合计" in r.getMessage())
    assert "¥15.84" in line and "告警" not in line and "超过" not in line
    assert not (tmp_path / "control/auto").exists()
    assert "付费估算 ¥15.84" in cost.render_process_cost_section(cost.summarize_clip(ctx.state.data, ctx.clip_dir))


def test_daily_line_failure_never_stops_a_clip(tmp_path, monkeypatch, caplog):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    def failing(*_a, **_kw):
        raise OSError("fixture")
    monkeypatch.setattr(cost, "daily_paid_line", failing)
    s = Step(3, "subtitles", "subtitle", lambda _: StepOutcome(True, cpa=[sol("p", 10)]))
    report = run_clip(ctx, [s])
    assert report.passed == [3] and report.stopped_at is None and "当日付费合计未记录" in caplog.text


def test_daily_line_sums_by_utc_day_across_clips_and_respects_the_subscription_cutoff(tmp_path, monkeypatch):
    state_file(tmp_path, "a", [sol("same", 17_280_000)], PAID)      # moeai enterprise CNY 8.64 = USD 1.20
    state_file(tmp_path, "b", [sol("same", 11_664_000, recorded_at="2026-12-04T20:30:00-05:00"),
                               sol("past", 9_000_000, at=SUB)], SUB)
    unknown = {"model": "gemini-4-hydrogen", "transport": "cpa_gemini_native",
               "usage": {"input_tokens": 4_000_000, "output_tokens": 0}}
    write(tmp_path / "clips/a/listen/receipts/gem.json", {**unknown, "recorded_at": PAID})
    assert "付费合计 ¥0.00" in cost.daily_paid_line(tmp_path, today_utc=SUB)
    monkeypatch.setenv("MANUAL_LANE_SOL_PAID_AFTER", PAID)
    assert "付费合计 ¥0.00" in cost.daily_paid_line(tmp_path, today_utc=PAID)
    monkeypatch.delenv("MANUAL_LANE_SOL_PAID_AFTER")
    assert "付费合计 ¥14.472" in cost.daily_paid_line(tmp_path, today_utc=PAID)
    tomorrow = "2026-12-06"
    assert "付费合计 ¥0.00" in cost.daily_paid_line(tmp_path, today_utc=tomorrow)
    write(tmp_path / "clips/b/listen/receipts/paid.json",
          {**unknown, "usage": {"input_tokens": 20_000_000, "output_tokens": 0},   # relay Hydrogen CNY 15 = USD 2.083333
           "at": tomorrow, "key_tier": "paid_relay", "request_id": "listen"})
    assert "付费合计 ¥15.00" in cost.daily_paid_line(tmp_path, today_utc=tomorrow)
    assert not (tmp_path / "auto").exists()


def test_cutoff_is_strict_and_undated_records_do_not_acquire_the_scan_date(tmp_path):
    for when in (SUB, "2026-12-04"):
        state_file(tmp_path, "s", [sol("s", 2_000_000)], when)
        assert "付费合计 ¥0.00" in cost.daily_paid_line(tmp_path, today_utc=when)
    write(tmp_path / "state/archive.json", {"updated_at": PAID, "retitle_attempts": [
        {"id": "r", "at": PAID, "archived_cpa": [sol("historical", 20_000_000)]}]})
    assert "付费合计 ¥0.00" in cost.daily_paid_line(tmp_path, today_utc=PAID)


def test_paid_receipt_in_two_clips_and_distinct_request_ids(tmp_path):
    seen = sol("same-logical-name", 23_040_000, request_id="physical-1")   # CNY 11.52 = USD 1.60
    state_file(tmp_path, "a", [seen], PAID)
    state_file(tmp_path, "b", [seen], PAID)
    assert "付费合计 ¥11.52" in cost.daily_paid_line(tmp_path, today_utc=PAID)
    state_file(tmp_path, "b", [seen, {**seen, "request_id": "physical-2"}], PAID)
    assert "付费合计 ¥23.04" in cost.daily_paid_line(tmp_path, today_utc=PAID)


def test_retained_billing_amount_and_invalid_sol_cache_counter(tmp_path):
    rows = [sol("bill", 100_000, cache=150_000, billing_tier="paid", cost_usd=0.13),
            sol("attempt", 2_000_000, status="DISPATCH_RESERVED")]
    [call] = cost.summarize_clip({"steps": {"text": step(rows, SUB)}}, tmp_path)
    assert (call.cost_usd, call.paid_usd, call.payment) == (Decimal(".2"), Decimal(".13"), "recorded")


def test_existing_pre_cutoff_receipts_are_summed_by_utc_day_without_tier(tmp_path):
    # Records already on disk, including an older receipt without a route tag.
    when = "2026-12-01T19:15:00-05:00"
    paid = sol("charged", 100_000, cost_usd="1.50", request_id="existing", recorded_at=when)
    state_file(tmp_path, "a-estimate", [sol("copy", 100_000, billing_tier="moeai", request_id="existing")], SUB)
    state_file(tmp_path, "b-receipts", [paid, sol("new", 7_344_000, billing_tier="moeai"),
                                       sol("unattributed", 10_000_000),
                                       sol("subscription", 10_000_000, billing_tier="subscription")], SUB)
    assert "付费合计 ¥0.00" in cost.daily_paid_line(tmp_path, today_utc="2026-12-01")
    line = cost.daily_paid_line(tmp_path, today_utc=SUB)
    assert "付费合计 ¥14.472" in line and "回执实付 ¥10.80，付费估算 ¥3.672，现金未知 1 次" in line


def test_duplicate_projection_supplies_missing_billing_evidence(tmp_path):
    raw = {"request_id": "x", "model": "gemini-4-neon", "key_tier": "UNKNOWN",
           "call_id": "review", "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}
    record = {"steps": {"review": step([raw], SUB)}, "review": {"cpa": [{**raw, "key_tier": "paid"}]}}
    [call] = cost.summarize_clip(record, tmp_path)
    assert call.channel == "cpa_gemini_paid_key" and call.paid_usd == 3 and call.day == SUB


# --- the cash price table: one sample per channel, million-token usage 1M input / 400k cached / 100k output ---
def use(**fields):
    return {"input_tokens": 1_000_000, "output_tokens": 100_000, "total_tokens": 1_100_000,
            "input_tokens_details": {"cached_tokens": 400_000}, **fields}


def native(model, **fields):
    usage = {"promptTokenCount": 1_000_000, "cachedContentTokenCount": 400_000, "candidatesTokenCount": 60_000,
             "thoughtsTokenCount": 40_000, "totalTokenCount": 1_100_000}
    return {"transport": "cpa_gemini_native", "wire_model": model, "usage": usage, "recorded_at": PAID, **fields}


def text(model, **fields):
    return {"call_id": "c", "model": model, "usage": use(), "recorded_at": PAID, **fields}


@pytest.mark.parametrize(("row", "channel", "payment", "cny"), [
    # codex subscription, free tiers, AGY and local OCR are free
    (text("gpt-6.2-sol", billing_tier="subscription"), "cpa_gpt_sub", "zero", "0"),
    (native("gemini-4-neon", key_tier="free"), "cpa_gemini_free", "zero", "0"),
    ({**text("gemini-4-neon-low"), "transport": "agy_cli", "agy_model": "gemini-4-neon-low"}, "agy", "zero", "0"),
    # historical moeai (..07) and current sudocode (+ U738: Codex-Plus active on CPA, Codex-Pro 0.4x)
    (text("gpt-6.2-sol", billing_tier="moeai_plus"), "cpa_sol_plus", "estimated", "0.224"),
    (text("gpt-6.2-sol", billing_tier="moeai_enterprise"), "cpa_sol_moeai", "estimated", "0.56"),
    (text("gpt-6.2-sol", billing_tier="moeai"), "cpa_sol_moeai", "estimated", "0.56"),
    (text("gpt-6.2-sol"), "cpa_sol_moeai", "estimated", "0.56"),
    (text("gpt-6.2-sol", recorded_at="2026-12-08"), "cpa_sol_paid", "estimated", "0.448"),
    (text("gpt-6.2-sol", billing_tier="sudocode_plus"), "cpa_sol_paid", "estimated", "0.448"),
    (text("gpt-6.2-sol", billing_tier="sudocode_pro"), "cpa_sol_sudocode_pro", "estimated", "0.896"),
    # an official key is the USD list price (Sol 2 / 0.10 / 10) at 7.2: cached input has its own price
    (text("gpt-6.2-sol", billing_tier="paid"), "cpa_sol_paid_key", "estimated", "16.128"),
    # Gemini relay pool: Hydrogen 0.75 / 0.0375 / 3.75, Neon 1.5 / 0.075 / 7.5; thinking tokens are output
    (native("gemini-4-hydrogen", key_tier="paid_relay"), "cpa_gemini_relay", "estimated", "0.84"),
    (native("gemini-4-neon", key_tier="relay"), "cpa_gemini_relay", "estimated", "1.68"),
    (native("gemini-4-neon", key_tier="paid_backup"), "cpa_gemini_paid_key", "estimated", "32.4"),
    # a recorded receipt amount is evidence (USD x 7.2)
    (text("gpt-6.2-sol", billing_tier="moeai", cost_usd="0.5"), "cpa_sol_moeai", "recorded", "3.6"),
])
def test_cash_by_channel_price_table(tmp_path, row, channel, payment, cny):
    [call] = cost.summarize_clip({"steps": {"s": step([row], PAID)}}, tmp_path)
    assert (call.channel, call.payment, call.cash_cny) == (channel, payment, Decimal(cny))


def test_unknown_evidence_is_not_cash_but_shows_the_channel_cap(tmp_path):
    old = text("gpt-6.2-sol", recorded_at=SUB)           # before the subscription cutoff, no tier
    gemini = native("gemini-4-hydrogen", key_tier="UNKNOWN")
    [a, b] = cost.summarize_clip({"steps": {"s": step([old, {**gemini, "request_id": "g"}], SUB)}}, tmp_path)
    assert (a.payment, a.paid_usd, a.cash_cny) == ("unknown", None, Decimal("0.448"))       # active sudocode_plus cap
    assert (b.payment, b.paid_usd, b.cash_cny) == ("unknown", None, Decimal("0.84"))        # relay cap
    section = cost.render_process_cost_section([a, b])
    assert "现金 ¥0.00（回执实付 ¥0.00，付费估算 ¥0.00），未知档按通道上限另计 ¥1.288" in section
    assert "cpa_gemini_unknown 1 次 ¥0.00（未知档上限 ¥0.84）" in section
    # the daily total counts evidence only: a cap is never an observed payment
    state_file(tmp_path, "s", [old, native("gemini-4-neon", key_tier="UNKNOWN", recorded_at=SUB)], SUB)
    assert "付费合计 ¥0.00" in cost.daily_paid_line(tmp_path, today_utc=SUB)


def test_unpriced_models_and_missing_usage_stay_unknown(tmp_path):
    rows = [native("gemini-3.8-flash", key_tier="relay"), text("image-new"),
            {**text("gpt-6.2-sol", billing_tier="moeai"), "usage": None}]
    calls = cost.summarize_clip({"steps": {"s": step(rows, PAID)}}, tmp_path)
    assert {(c.payment, c.cash_cny) for c in calls} == {("unknown", None)}


def test_cache_hit_rate_ignores_impossible_counters(tmp_path):
    rows = [text("gpt-6.2-sol", billing_tier="moeai"),
            {**text("gpt-6.2-sol", call_id="bad", billing_tier="moeai"),
             "usage": use(input_tokens=100_000, input_tokens_details={"cached_tokens": 150_000})}]
    calls = cost.summarize_clip({"steps": {"s": step(rows, PAID)}}, tmp_path)
    section = cost.render_process_cost_section(calls)
    assert "缓存命中率 36.4%" in section        # 400k of 1.1M input; the counter above its own input counts as none
    assert "| 400,000 |" not in section        # the raw cached column still sums what the receipts say
    assert "550,000" in section


def test_price_table_is_checked_where_it_is_read(tmp_path, monkeypatch):
    table = json.loads(cost.TABLE_FILE.read_text(encoding="utf-8"))
    table["channels"]["agy"] = "no-such-route"
    bad = write(tmp_path / "price.json", table)
    monkeypatch.setattr(cost, "TABLE_FILE", bad)
    cost.price_table.cache_clear()
    try:
        with pytest.raises(ValueError, match="known route"):
            cost.price_table()
    finally:
        cost.price_table.cache_clear()


def _priced_model_tables(source: str) -> list[int]:
    """Lines of dict literals that price a model by name: {"gemini-4-neon": (3, 15), ...} or [in, out] with numbers."""
    import ast

    def number(node):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("Decimal", "float", "int") and node.args:
            node = node.args[0]
        return isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str)) and \
            str(node.value).replace(".", "", 1).isdigit()

    return [node.lineno for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Dict)
            and any(isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value.startswith(("gemini-", "gpt-"))
                    and isinstance(v, (ast.Tuple, ast.List)) and len(v.elts) >= 2 and all(map(number, v.elts))
                    for k, v in zip(node.keys, node.values))]


def test_the_price_table_json_is_the_only_definition_of_a_models_price():
    """One definition: no module keeps its own model-price dict (the former cost_summary.LIST_RATES); list_rate reads
    the table's list_route."""
    from pathlib import Path

    assert _priced_model_tables('R = {"gemini-4-neon": (Decimal(3), Decimal(15))}') == [1]    # the scan sees one
    assert _priced_model_tables('R = {"gemini-4-neon": ["3", "15"], "x": 1}') == [1]
    assert _priced_model_tables('R = {"gemini-4-neon": "neon", "y": (1, 2)}') == []
    root = Path(cost.TABLE_FILE).parents[2]
    found = {str(path.relative_to(root)): lines for base in ("src", "assets", "scripts")
             for path in (root / base).rglob("*.py") if (lines := _priced_model_tables(path.read_text("utf-8")))}
    assert found == {}, f"model prices belong in assets/manual_lane/price_table.v1.json only: {found}"
    assert not hasattr(cost, "LIST_RATES")
    table = cost.price_table()
    for family, rate in table.routes[table.list_route].items():
        model = {"sol": "gpt-6.2-sol", "astra": "gpt-6.3-astra"}.get(family, f"gemini-4-{family}")
        assert cost.list_rate(model) == (rate.input, rate.output)
    assert cost.list_rate("gemini-4-neon") == (Decimal(3), Decimal(15))
    assert cost.list_rate("some-unknown-model") is None


def test_every_route_of_the_price_table_names_its_source_and_cash_rate_follows_the_unknown_pool_routes():
    doc = json.loads(cost.TABLE_FILE.read_text(encoding="utf-8"))
    assert all(str(route.get("source", "")).strip() for route in doc["routes"].values())
    assert "source" in doc["fx"] and "planning rate" in doc["fx"]["source"]
    # the route a model's paid calls take when the pool is not recorded, in CNY (no price number of its own)
    assert cost.cash_rate("gpt-6.2-sol") == (Decimal("0.4"), Decimal("2"))
    assert cost.cash_rate("gpt-6.3-astra") == (Decimal("1.6"), Decimal("8"))
    assert cost.cash_rate("gemini-4-hydrogen") == (Decimal("0.75"), Decimal("3.75"))
    assert cost.cash_rate("gemini-4-neon") == (Decimal("1.5"), Decimal("7.5"))
    assert cost.cash_rate("some-unknown-model") is None
