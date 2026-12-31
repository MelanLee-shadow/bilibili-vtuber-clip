"""Verification suite for PR 1: window_mai proper-noun sub-window gate,
static 0-1 knapsack budget, and transparent audio_asr MAI billing."""

from __future__ import annotations

import itertools
import json
import random
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover
    class _StStub:
        def __getattr__(self, _name: str):
            return lambda *_a, **_k: None

    st = _StStub()  # type: ignore[assignment]

    def given(*_a, **_k):  # type: ignore[misc]
        return pytest.mark.skip(reason="hypothesis not installed")

    def settings(*_a, **_k):  # type: ignore[misc]
        return lambda fn: fn

from src.autoslice.manual_lane import call_budget, cost_summary, lane_rules, playbook_listen

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1. Poison Pill P4: All 6 permutations of 3-agent block request order
# ---------------------------------------------------------------------------

def test_poison_pill_p4_all_6_block_permutations_byte_identical(tmp_path, monkeypatch):
    cues = [
        {"id": 1, "start_s": 1.0, "end_s": 2.5, "text": "a", "tier": 3},
        {"id": 2, "start_s": 4.0, "end_s": 5.2, "text": "b", "tier": 2},
        {"id": 3, "start_s": 10.0, "end_s": 12.0, "text": "c", "tier": 0},
        {"id": 4, "start_s": 31.0, "end_s": 33.0, "text": "d", "tier": 1},
        {"id": 5, "start_s": 45.0, "end_s": 47.0, "text": "e", "tier": 3},
        {"id": 6, "start_s": 62.0, "end_s": 64.5, "text": "f", "tier": 2},
        {"id": 7, "start_s": 78.0, "end_s": 81.0, "text": "g", "tier": 3},
    ]
    b1 = {"win": "AG1", "audio": [0.0, 28.0], "core": [0.0, 28.0], "cue_ids": [1, 2, 3]}
    b2 = {"win": "AG2", "audio": [28.0, 56.0], "core": [28.0, 56.0], "cue_ids": [4, 5]}
    b3 = {"win": "AG3", "audio": [56.0, 84.0], "core": [56.0, 84.0], "cue_ids": [6, 7]}
    blocks = [b1, b2, b3]

    monkeypatch.setenv("MANUAL_LANE_WINDOW_MAI_MODE", "proper_noun_only")
    monkeypatch.setenv("MANUAL_LANE_WINDOW_MAI_MAX_S", "18.0")

    from src.autoslice.manual_lane import playbook_step3 as pb

    snapshots: list[str] = []
    for perm in itertools.permutations(blocks):
        plan = playbook_listen.plan_clip_window_mai(perm, cues, max_s=18.0, mode="proper_noun_only")
        dispatched: dict[str, list[dict]] = {}

        def fake_pass(_ctx, _label, wins, providers, stats_out=None):
            assert providers == ("mai",)
            for w in wins:
                dispatched[w["win"]] = w
            return [{"provider": "mai", "status": "OK", "win": w["win"], "segments": [{"text": "ok"}]} for w in wins]

        monkeypatch.setattr(pb, "_asr_window_pass", fake_pass)
        ctx = SimpleNamespace(clip_dir=tmp_path)
        agent = SimpleNamespace(ctx=ctx, others={}, other_recognisers=lambda _w: [], window_mai_plan=plan)
        for blk in perm:
            playbook_listen.window_mai(agent, blk)
        ordered_wins = [dispatched[k] for k in sorted(dispatched)]
        total_ms = sum(round((w["audio"][1] - w["audio"][0]) * 1000) for w in ordered_wins)
        assert total_ms <= 18_000
        snapshots.append(json.dumps({"wins": ordered_wins, "total_ms": total_ms}, sort_keys=True))

    assert len(snapshots) == 6
    assert len(set(snapshots)) == 1


def test_window_mai_off_and_whole_mai_zero_calls(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import playbook_step3 as pb

    calls = 0

    def fail_if_called(*_a, **_kw):
        nonlocal calls
        calls += 1
        raise AssertionError("MAI must not be called")

    monkeypatch.setattr(pb, "_asr_window_pass", fail_if_called)
    ctx = SimpleNamespace(clip_dir=tmp_path)
    win = {"win": "AG1", "audio": [0.0, 20.0], "core": [0.0, 20.0], "cue_ids": [1]}

    # Mode = off -> 0 calls
    monkeypatch.setenv("MANUAL_LANE_WINDOW_MAI_MODE", "off")
    agent_off = SimpleNamespace(ctx=ctx, others={}, other_recognisers=lambda _w: [], window_mai_plan={(1,): [win]})
    assert playbook_listen.window_mai(agent_off, win) == []

    # Whole-clip MAI already in agent.others -> 0 calls even when mode = proper_noun_only
    monkeypatch.setenv("MANUAL_LANE_WINDOW_MAI_MODE", "proper_noun_only")
    agent_whole = SimpleNamespace(ctx=ctx, others={"mai": [{"text": "already"}]}, other_recognisers=lambda _w: [],
                                  window_mai_plan={(1,): [win]})
    assert playbook_listen.window_mai(agent_whole, win) == []
    assert calls == 0


def test_window_mai_config_defaults_and_env_overrides(monkeypatch):
    monkeypatch.delenv("MANUAL_LANE_WINDOW_MAI_MODE", raising=False)
    monkeypatch.delenv("MANUAL_LANE_WINDOW_MAI_MAX_S", raising=False)
    cfg = lane_rules.window_mai_config()
    assert cfg.mode == "proper_noun_only"
    assert cfg.max_s == 25.0
    assert cfg.margin_s == 1.5
    assert cfg.merge_gap_s == 1.0

    monkeypatch.setenv("MANUAL_LANE_WINDOW_MAI_MODE", "all")
    monkeypatch.setenv("MANUAL_LANE_WINDOW_MAI_MAX_S", "42.5")
    cfg2 = lane_rules.window_mai_config()
    assert cfg2.mode == "all" and cfg2.max_s == 42.5

    monkeypatch.setenv("MANUAL_LANE_WINDOW_MAI_MODE", "bogus")
    with pytest.raises(ValueError, match="window_mai_mode"):
        lane_rules.window_mai_config()


# ---------------------------------------------------------------------------
# 2. Poison Pill P5: 3-source overlap deduplication + call_budget + PROCESS.md
# ---------------------------------------------------------------------------

def test_poison_pill_p5_three_source_mai_dedup_and_call_budget(tmp_path, monkeypatch):
    monkeypatch.delenv("MANUAL_LANE_MAI_USD_PER_HOUR", raising=False)
    clip_dir = tmp_path / "clips" / "c001"
    witness = clip_dir / "witness"
    cache = witness / "win" / "cache"
    cache.mkdir(parents=True)

    hw_sha = "a" * 16
    audio_sha = "b" * 64
    model = "mai-transcribe-2.5"

    # Source 1: witness/win/cache/mai-<model>-<hw>-<sha>.json
    (cache / f"mai-{model}-{hw_sha}-{audio_sha}.json").write_text(json.dumps({
        "status": "OK",
        "model": model,
        "hotwords_sha256": hw_sha,
        "billed": {"duration_ms": 18500},
    }), encoding="utf-8")

    # Source 2: result-windows-AG1.json (reused=False)
    (witness / "result-windows-AG1.json").write_text(json.dumps([{
        "win": "AGMAI-000001000-000019500",
        "provider": "mai",
        "model": model,
        "hotwords_sha256": hw_sha,
        "audio_sha256": audio_sha,
        "excerpt_ms": 18500,
        "status": "OK",
        "reused": False,
        "billed": {"duration_ms": 18500},
    }]), encoding="utf-8")

    # Source 3: result-windows-AG2.json (reused=True)
    (witness / "result-windows-AG2.json").write_text(json.dumps([{
        "win": "AGMAI-000001000-000019500",
        "provider": "mai",
        "model": model,
        "hotwords_sha256": hw_sha,
        "audio_sha256": audio_sha,
        "excerpt_ms": 18500,
        "status": "OK",
        "reused": True,
        "billed": {"duration_ms": 18500},
    }]), encoding="utf-8")

    state = {"steps": {"subtitles": {"completed_at": "2026-12-25T10:00:00Z"}}}
    calls = cost_summary.summarize_clip(state, clip_dir, text_receipts={})
    mai_calls = [c for c in calls if c.channel == "azure_mai"]
    assert len(mai_calls) == 1
    assert mai_calls[0].audio_ms == 18500
    assert mai_calls[0].purpose == "window-mai"
    assert mai_calls[0].step == "subtitles"
    expected_cny = cost_summary.mai_audio_charge_cny(18500, Decimal("0.10"), Decimal("7.2"))
    assert mai_calls[0].cash_cny == expected_cny

    # call_budget excludes azure_mai from LLM step call-count caps
    assert call_budget.step_counts(calls) == {}

    # PROCESS.md and daily_paid_line include 100% of MAI cash spend
    rendered = cost_summary.render_process_cost_section(calls)
    assert "azure_mai 1 次" in rendered
    assert "window-mai" in rendered

    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "c001.json").write_text(json.dumps(state), encoding="utf-8")
    daily = cost_summary.daily_paid_line(tmp_path, today_utc="2026-12-25")
    assert "¥0.0037" in daily

    # Env override MANUAL_LANE_MAI_USD_PER_HOUR changes billed rate immediately
    monkeypatch.setenv("MANUAL_LANE_MAI_USD_PER_HOUR", "1.00")
    calls_2027 = cost_summary.summarize_clip(state, clip_dir, text_receipts={})
    assert len(calls_2027) == 1
    assert calls_2027[0].cash_cny == expected_cny * Decimal("10")


# ---------------------------------------------------------------------------
# 3. Property tests: 1-homogeneity & fixed point of mai_audio_charge_cny,
#    budget & off-mode invariants of plan_clip_window_mai
# ---------------------------------------------------------------------------

@given(
    duration_ms=st.integers(min_value=0, max_value=3_600_000),
    rate_cents=st.integers(min_value=0, max_value=500),
    k=st.integers(min_value=1, max_value=20),
)
@settings(max_examples=80, deadline=None)
def test_law_mai_audio_charge_cny_homogeneous_and_zero_fixed_point(duration_ms, rate_cents, k):
    rate = Decimal(rate_cents) / Decimal(100)
    fx = Decimal("7.2")
    base = cost_summary.mai_audio_charge_cny(duration_ms, rate, fx)
    assert base >= Decimal(0)
    assert (duration_ms == 0 or rate == Decimal(0)) == (base == Decimal(0))
    # 1-homogeneity in duration_ms
    assert cost_summary.mai_audio_charge_cny(k * duration_ms, rate, fx) == Decimal(k) * base
    # 1-homogeneity in usd_per_hour
    assert cost_summary.mai_audio_charge_cny(duration_ms, Decimal(k) * rate, fx) == Decimal(k) * base


@given(
    max_s=st.floats(min_value=0.0, max_value=40.0, allow_nan=False, allow_infinity=False),
    mode=st.sampled_from(["off", "proper_noun_only", "all"]),
    tiers=st.lists(st.integers(min_value=0, max_value=3), min_size=1, max_size=8),
)
@settings(max_examples=80, deadline=None)
def test_law_plan_clip_window_mai_budget_and_off_invariants(max_s, mode, tiers):
    cues = [{"id": i + 1, "start_s": float(i * 4), "end_s": float(i * 4 + 2), "tier": t} for i, t in enumerate(tiers)]
    blocks = [{"cue_ids": [c["id"] for c in cues], "audio": [0.0, float(len(cues) * 4)]}]
    plan = playbook_listen.plan_clip_window_mai(blocks, cues, max_s, mode)
    total_s = sum(w["audio"][1] - w["audio"][0] for ws in plan.values() for w in ws)
    assert total_s <= max_s + 1e-6
    if mode == "off":
        assert all(len(ws) == 0 for ws in plan.values())


# ---------------------------------------------------------------------------
# 4. 240-case Python-vs-Haskell --oracle differential test
# ---------------------------------------------------------------------------

def test_haskell_diff_oracle_240_cases(tmp_path):
    spec_path = ROOT / "specs" / "AsrSlotAndWindowMaiSpec.hs"
    assert spec_path.is_file(), f"missing Haskell spec: {spec_path}"
    ghc = shutil.which("ghc")
    if not ghc:
        pytest.skip("ghc not installed")
    exe = tmp_path / "AsrSlotAndWindowMaiSpec"
    build = subprocess.run(
        [ghc, "-Wall", "-Werror", "-O0", "-outputdir", str(tmp_path), "-o", str(exe), str(spec_path)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert build.returncode == 0, build.stderr

    rng = random.Random(20261225)
    modes = ["off", "proper_noun_only", "all"]
    oracle_lines: list[str] = []
    py_expected: list[str] = []

    for _ in range(240):
        mode = rng.choice(modes)
        max_ds = rng.choice([0, 30, 60, 120, 200, 250, 400])
        margin_ms = rng.choice([500, 1000, 1500])
        gap_ms = rng.choice([500, 1000, 1500])
        n_blocks = rng.randint(1, 4)
        blocks_py: list[dict] = []
        cues_py: list[dict] = []
        blocks_hs_parts: list[str] = []
        cid = 1
        cursor = 0
        for _b in range(n_blocks):
            b_lo = cursor
            b_len = rng.randint(10000, 28000)
            b_hi = b_lo + b_len
            cursor = b_hi
            n_cues = rng.randint(1, 5)
            b_cids: list[int] = []
            cue_hs: list[str] = []
            t = b_lo + 500
            for _c in range(n_cues):
                if t + 1000 >= b_hi:
                    break
                dur = rng.randint(600, 2500)
                e = min(b_hi, t + dur)
                c3 = rng.random() < 0.15
                c2 = rng.random() < 0.20
                c1 = rng.random() < 0.25
                tier = playbook_listen.cue_signal_tier(c3, c2, c1)
                cues_py.append({"id": cid, "start_s": t / 1000.0, "end_s": e / 1000.0, "tier": tier})
                b_cids.append(cid)
                cue_hs.append(f"{cid}:{t}:{e}:{int(c3)}:{int(c2)}:{int(c1)}")
                cid += 1
                t = e + rng.randint(200, 3500)
            blocks_py.append({"cue_ids": b_cids, "audio": [b_lo / 1000.0, b_hi / 1000.0]})
            blocks_hs_parts.append(f"{b_lo},{b_hi}" + ((";" + ";".join(cue_hs)) if cue_hs else ""))

        rng.shuffle(blocks_py)
        plan = playbook_listen.plan_clip_window_mai(
            blocks_py, cues_py, max_ds / 10.0, mode, margin_s=margin_ms / 1000.0, merge_gap_s=gap_ms / 1000.0
        )
        flat = sorted(
            (w for ws in plan.values() for w in ws),
            key=lambda w: (round(w["audio"][0] * 1000), round(w["audio"][1] * 1000), tuple(w["cue_ids"])),
        )
        if not flat:
            py_expected.append("EMPTY")
        else:
            py_expected.append(";".join(
                f"{round(w['audio'][0] * 1000)},{round(w['audio'][1] * 1000)},{w['weight']},{'+'.join(map(str, w['cue_ids']))}"
                for w in flat
            ))
        oracle_lines.append(f"WMAI\t{mode}\t{max_ds}\t{margin_ms}\t{gap_ms}\t{'|'.join(blocks_hs_parts)}")

    run = subprocess.run(
        [str(exe), "--oracle"],
        input="\n".join(oracle_lines) + "\n",
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert run.returncode == 0, run.stderr
    hs_got = [line for line in run.stdout.splitlines() if line]
    assert len(hs_got) == len(py_expected) == 240
    for idx, (got, exp) in enumerate(zip(hs_got, py_expected, strict=True)):
        assert got == exp, f"case {idx} mismatch: hs={got!r} vs py={exp!r}\nline={oracle_lines[idx]}"


# ---------------------------------------------------------------------------
# 5. Subprocess test verifying zero-dep fallback when icontract is absent
# ---------------------------------------------------------------------------

def test_icontract_absent_fallback_shim_enforces_contracts():
    code = (
        "import sys\n"
        "sys.modules['icontract'] = None\n"
        "from decimal import Decimal\n"
        "from src.autoslice.manual_lane import cost_summary, playbook_listen\n"
        "assert cost_summary.mai_audio_charge_cny(0, Decimal('0.10'), Decimal('7.2')) == Decimal(0)\n"
        "assert cost_summary.mai_audio_charge_cny(3600000, Decimal('0.10'), Decimal('7.2')) == Decimal('0.72')\n"
        "try:\n"
        "    cost_summary.mai_audio_charge_cny(-1, Decimal('0.10'), Decimal('7.2'))\n"
        "    raise SystemExit('expected precondition failure for negative duration')\n"
        "except AssertionError:\n"
        "    pass\n"
        "cues = [{'id': 1, 'start_s': 1.0, 'end_s': 2.0, 'tier': 3}]\n"
        "plan = playbook_listen.plan_clip_window_mai([{'cue_ids': [1], 'audio': [0.0, 10.0]}], cues, 5.0, 'proper_noun_only')\n"
        "assert len(plan[(1,)]) == 1\n"
        "try:\n"
        "    playbook_listen.plan_clip_window_mai([], [], -1.0, 'proper_noun_only')\n"
        "    raise SystemExit('expected precondition failure for negative max_s')\n"
        "except AssertionError:\n"
        "    pass\n"
        "print('FALLBACK_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT), capture_output=True, text=True, timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "FALLBACK_OK" in proc.stdout


# ---------------------------------------------------------------------------
# 6. Real 2026 ($0.10/h) and 2027 ($0.54/h, $1.00/h) cost-bound <= ¥0.50/clip
# ---------------------------------------------------------------------------

def test_2026_and_2027_clip_cost_bound_under_half_yuan():
    fx = cost_summary.price_table().usd_cny
    cpa_baseline = Decimal("0.3564")  # Step 3 CPA ¥0.2964 + other steps ¥0.0600
    doc = json.loads(cost_summary.TABLE_FILE.read_text(encoding="utf-8"))
    mai_cfg = doc["audio_asr"]["mai"]
    rates = [
        Decimal(str(mai_cfg["usd_per_hour"])),
        Decimal(str(mai_cfg["usd_per_hour_2027_standard"])),
        Decimal(str(mai_cfg["usd_per_hour_2027_ceiling"])),
    ]
    assert rates == [Decimal("0.10"), Decimal("0.54"), Decimal("1.00")]

    for rate in rates:
        # At hard cap 25.0s
        mai_cap = cost_summary.mai_audio_charge_cny(25_000, rate, fx)
        assert cpa_baseline + mai_cap <= Decimal("0.50")
        # Even with extra 15.0s Step 9 wide_held MAI call (40.0s total)
        mai_with_wide = cost_summary.mai_audio_charge_cny(40_000, rate, fx)
        assert cpa_baseline + mai_with_wide <= Decimal("0.50")


# ---------------------------------------------------------------------------
# 7. P0-1 & P0-2 Blind-Review R1 Counterexample Regression Tests
# ---------------------------------------------------------------------------

def test_p0_1_agreed_mandarin_no_starvation_and_lowercase_runtime_candidate(tmp_path, monkeypatch):
    pytest.importorskip("pypinyin")
    from src.autoslice.manual_lane import candidate_recall, context_hotwords, name_match

    clip_dir = tmp_path / "task" / "clips" / "c001"
    clip_dir.mkdir(parents=True)
    ctx = SimpleNamespace(clip_dir=clip_dir, session={"participants": []})

    # Weak graph nodes include "九十九" (near "就是我") and runtime candidate ["DLsite", []].
    monkeypatch.setattr(
        candidate_recall,
        "step3_graph_entries",
        lambda _ctx: [("九十九", ()), ("DLsite", ())],
    )
    # Actual MAI hotwords include "Steam" (ASCII) and a 3-char Han hotword near common words.
    monkeypatch.setattr(context_hotwords, "channel_hotwords", lambda _root: ["Steam", "不以为然"])
    monkeypatch.setattr(context_hotwords, "dynamic_mai_hotwords", lambda _ctx: ["刚刚好"])

    names, han_hotwords, _strong, _pairs = playbook_listen._collect_proper_noun_entries(ctx, ctx.session, {})
    assert isinstance(names, name_match.NameEntries)
    han_terms = {hw for hw, _ in han_hotwords}
    assert "九十九" not in han_terms

    # 50s 7-cue clip: cues 1-5 are agreed ordinary Mandarin, cue 6 is Steam vs 平台, cue 7 is lowercase dlsite vs 网站.
    bcut = [
        {"id": 1, "start_s": 1.0, "end_s": 4.0, "text": "刚刚就是我说的那个事情"},
        {"id": 2, "start_s": 8.0, "end_s": 11.0, "text": "大家不以为意地继续聊天"},
        {"id": 3, "start_s": 16.0, "end_s": 19.0, "text": "刚刚就是我们平常聊的天"},
        {"id": 4, "start_s": 24.0, "end_s": 27.0, "text": "大家不以为意也没有多想"},
        {"id": 5, "start_s": 32.0, "end_s": 35.0, "text": "今天天气还不错呢"},
        {"id": 6, "start_s": 40.0, "end_s": 42.0, "text": "我在steam上买的这个游戏"},
        {"id": 7, "start_s": 46.0, "end_s": 48.0, "text": "我在dlsite上买的这个作品"},
    ]
    jy_map = {
        1: "刚刚就是我说的那个事情",
        2: "大家不以为意地继续聊天",
        3: "刚刚就是我们平常聊的天",
        4: "大家不以为意也没有多想",
        5: "今天天气还不错呢",
        6: "我在平台上买的这个游戏",
        7: "我在网站上买的这个作品",
    }
    jy = SimpleNamespace(text=lambda cid: jy_map.get(cid, ""))
    agent = SimpleNamespace(ctx=ctx, bcut=bcut, jy=jy, work={}, chat=lambda: ([], []))

    signals = playbook_listen.extract_clip_proper_noun_signals(agent)
    for cid in (1, 2, 3, 4, 5):
        assert signals[cid] == 0, f"cue {cid} false positive: {signals}"
    assert signals[6] >= 1
    assert signals[7] >= 1

    blocks = [
        {"cue_ids": [1, 2, 3], "audio": [0.0, 22.0]},
        {"cue_ids": [4, 5, 6, 7], "audio": [22.0, 50.0]},
    ]
    plan = playbook_listen.plan_clip_window_mai(
        blocks, bcut, max_s=12.0, mode="proper_noun_only", signals=signals,
    )
    picked_cues = {cid for ws in plan.values() for w in ws for cid in w["cue_ids"]}
    assert picked_cues == {6, 7}


def test_p0_2_remote_separated_reused_only_result_window_billed_once(tmp_path, monkeypatch):
    monkeypatch.delenv("MANUAL_LANE_MAI_USD_PER_HOUR", raising=False)
    clip_dir = tmp_path / "clips" / "c002"
    witness = clip_dir / "witness"
    witness.mkdir(parents=True)
    # Intentionally NO witness/win/cache/ directory (remote-separated deployment).
    (witness / "result-windows-AG001.json").write_text(json.dumps([
        {
            "win": "AGMAI-000001000-000019500",
            "provider": "mai",
            "model": "mai-transcribe-2.5",
            "hotwords_sha256": "a" * 16,
            "audio_sha256": "b" * 64,
            "excerpt_ms": 18500,
            "status": "OK",
            "reused": True,
            "billed": {"duration_ms": 18500},
        },
        {
            "win": "AGMAI-000020000-000025000",
            "provider": "mai",
            "model": "mai-transcribe-2.5",
            "hotwords_sha256": "a" * 16,
            "audio_sha256": "c" * 64,
            "excerpt_ms": 5000,
            "status": "MISSING",
            "reused": True,
            "billed": {"duration_ms": 5000},
        },
        {
            "win": "AGMAI-000026000-000030000",
            "provider": "mai",
            "model": "mai-transcribe-2.5",
            "hotwords_sha256": "a" * 16,
            "audio_sha256": "",
            "excerpt_ms": 4000,
            "status": "OK",
            "reused": True,
            "billed": {"duration_ms": 4000},
        },
    ]), encoding="utf-8")

    state = {"steps": {"subtitles": {"completed_at": "2026-12-25T10:00:00Z"}}}
    calls = cost_summary.summarize_clip(state, clip_dir, text_receipts={})
    mai_calls = [c for c in calls if c.channel == "azure_mai"]
    assert len(mai_calls) == 1
    assert mai_calls[0].audio_ms == 18500
    assert mai_calls[0].purpose == "window-mai"
    assert mai_calls[0].step == "subtitles"
