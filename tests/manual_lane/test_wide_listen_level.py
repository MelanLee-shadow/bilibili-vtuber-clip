"""Post-review wide listening through the ordinary runner and focused CPA path."""

from __future__ import annotations

import hashlib
import json

import pytest
from test_review_doubt_authority import _answer, _focused, _row, _runner

from src.autoslice.manual_lane import doubt_policy, stage_package as sp, step3_evidence as evidence, step_io
from src.autoslice.manual_lane.runner import run_clip


def _cue(cid, start, end):
    return {"id": cid, "start_s": start, "end_s": end, "text": f"句子{cid}"}


def _providers(monkeypatch):
    calls = []

    def asr(_ctx, label, windows, providers, *, stats_out):
        calls.append((label, tuple(providers), [w["audio"] for w in windows]))
        stats_out.update(requested=len(windows) * len(providers), new=len(windows) * len(providers))
        return [{"win": w["win"], "provider": p, "status": "OK", "reused": False,
                 "segments": [{"start_ms": 100, "end_ms": 500, "text": f"整窗{p}"}]}
                for w in windows for p in providers]

    def listen(_ctx, label, windows, models, *, prompt, stats):
        calls.append((label, tuple(m["slug"] for m in models), [w["audio"] for w in windows]))
        assert prompt == "listen_wide.md"
        stats.update(requested=len(windows), new=len(windows))
        return [{"win": w["win"], "model": m["name"], "slug": m["slug"], "status": "OK",
                 "lines": [{"start_s": 0.3, "text": f"整窗{m['slug']}"}]}
                for w in windows for m in models]

    monkeypatch.setattr(evidence, "_asr_window_pass", asr)
    monkeypatch.setattr(evidence, "_listen_pass", listen)
    return calls


def test_window_clipping_seams_no_chaining_and_identical_sharing():
    cues = [_cue(1, .2, 1), _cue(2, 2, 4), _cue(3, 5, 6), _cue(4, 9.5, 10.1),
            _cue(5, 10.5, 11.5), _cue(6, 17, 18)]
    windows = evidence.wide_listen_windows(cues, {2, 3, 4, 5}, 20, [(0, 10), (10, 20)])
    assert [(w["audio"], w["cue_ids"]) for w in windows] == [
        ([0.0, 7.0], [2]), ([2.0, 10], [3]), ([5.0, 10], [4]), ([10, 18.0], [5])]
    same = evidence.wide_listen_windows([_cue(1, 0, 1), _cue(2, 1, 2)], {1, 2}, 2, [(0, 2)])
    assert len(same) == 1 and same[0]["cue_ids"] == [1, 2]
    with pytest.raises(ValueError, match="no compilation piece"):
        evidence.wide_listen_windows(cues, {6}, 20, [(0, 10)])


def test_no_hold_has_no_new_listening(tmp_path, monkeypatch):
    calls = _providers(monkeypatch)
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, _focused())
    assert run_clip(ctx, steps).stopped_at is None
    assert calls == [] and cpa.calls == ["review"] and "wide_held" not in ctx.state.data["review"]


@pytest.mark.parametrize("audio_available", [True, False])
def test_vote_name_conflict_cannot_be_decided_before_usable_wide_audio(tmp_path, monkeypatch, audio_available):
    calls = _providers(monkeypatch)
    if not audio_available:
        monkeypatch.setattr(evidence, "_asr_window_pass", lambda *_a, **_kw: [])
        monkeypatch.setattr(evidence, "_listen_pass", lambda *_a, **_kw: [])
    decision = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "合成裁决"}
    fix = {"subtitles": [{"cue_id": 1, "text": "我们能成为幽默小丑吗"}]}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([decision], fixes=fix), text="我们能成为幽默小轴吗")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(vote_pending=True, runs_same=3, confidence="高", affects_meaning=False,
                   candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]}
                               for t in ("幽默小轴", "幽默小丑")])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    # The main review's text-only fix is rejected. A wide review can resolve only with a nonempty audio witness.
    cpa.responses.extend([_answer([decision]), _answer([decision])])
    report = run_clip(ctx, steps)
    assert report.stopped_at is None
    assert "幽默小轴" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    prompt = (ctx.clip_dir / "cpa/review-wide-held-1.prompt.txt").read_text(encoding="utf-8")
    assert "幽默小轴" in prompt and "幽默小丑" in prompt
    assert cpa.calls[:2] == ["review", "review-wide-held-1"]
    assert doubt_policy.is_hold(_row(ctx)) is not audio_available
    assert ("attest" in fmr) is audio_available
    if audio_available:
        assert calls and not _row(ctx)["vote_pending"]
    else:
        assert len(ctx.state.data["review"]["wide_held"]["rounds"]) == 1


@pytest.mark.parametrize("confidence", ["高", "低"])
def test_vote_candidate_can_change_only_after_a_clear_audio_decision(tmp_path, monkeypatch, confidence):
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "只看文字"}
    wide = {**main, "confidence": confidence, "reason": "结合宽窗听写"}
    fix = {"subtitles": [{"cue_id": 1, "text": "我们能成为幽默小丑吗"}]}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main], fixes=fix), text="我们能成为幽默小轴吗")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(vote_pending=True, candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]}
                                                 for t in ("幽默小轴", "幽默小丑")])
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide], fixes=fix), _answer([wide], fixes=fix)])
    assert run_clip(ctx, steps).stopped_at is None
    final = (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert ("幽默小丑" in final) is (confidence == "高")
    assert doubt_policy.is_hold(_row(ctx)) is (confidence == "低")
    assert ("attest" in fmr) is (confidence == "高")


@pytest.mark.parametrize("remains", [False, True])
def test_review_rounds_stop_at_resolution_or_one(tmp_path, monkeypatch, remains):
    calls = _providers(monkeypatch)
    initial = _focused(affects=True)
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, initial)
    cpa.responses.append(_focused(affects=remains))
    report = run_clip(ctx, steps)
    assert report.stopped_at is None, (report.reason, (ctx.clip_dir / "error-step9.txt").read_text()
                                               if (ctx.clip_dir / "error-step9.txt").exists() else "")
    assert cpa.calls == ["review", "review-wide-held-1"]
    assert [c[1] for c in calls] == [('mai', 'moss'), ('38m',)]
    assert doubt_policy.is_hold(_row(ctx)) is remains
    assert ("attest" in fmr) is not remains
    before = ctx.clip_dir / "listen/wide-held/before"
    assert (before / "subs/final.srt").is_file() and (before / "subs/doubts.json").is_file()
    assert "复审后宽窗汇总" in (ctx.clip_dir / "PROCESS.md").read_text()


def test_readings_are_per_doubt_context_and_do_not_enter_votes(tmp_path, monkeypatch):
    calls = _providers(monkeypatch)
    decisions = [{'id': did, 'confidence': '低', 'affects_meaning': True, 'reason': '未定'}
                 for did in ('d493', 'd982')]
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, _answer(decisions))
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text())
    rows[0]["readings"] = {"ordinary": "普通读法"}
    rows.append({"id": "d982", "start_s": 3.0, "end_s": 5.0, "state": "ADOPT", "final_text": "木舟等雨停",
                 "confidence": "低", "affects_meaning": True, "readings": {"ordinary": "另一普通读法"}})
    path.write_text(json.dumps(rows, ensure_ascii=False))
    cpa.responses.extend([_answer([{**d, 'confidence': '高'} for d in decisions])])
    assert run_clip(ctx, steps).stopped_at is None
    prompt = (ctx.clip_dir / "cpa/review-wide-held-1.prompt.txt").read_text()
    material = json.loads(prompt.split("## 加长窗口的新听写\n", 1)[1].split("\n", 1)[1])
    assert {b["id"] for b in material} == {"d493", "d982"}
    assert all({r["channel"] for r in b["readings"]} == {"mai", "moss", "38m"} for b in material)
    assert all("window_s" in b and "target_s" in b for b in material)
    for block in material:
        mai = next(r for r in block["readings"] if r["channel"] == "mai")
        assert mai["segments"][0]["start_s"] == pytest.approx(block["window_s"][0] + 0.1)
    assert len(calls[0][2]) == 2
    after = json.loads(path.read_text())
    assert [r["readings"] for r in after] == [{"ordinary": "普通读法"}, {"ordinary": "另一普通读法"}]
    assert not any("整窗" in json.dumps(r, ensure_ascii=False) for r in after)


def test_interrupted_adoption_reuses_all_requests_and_rebuilds_once(tmp_path, monkeypatch):
    calls = _providers(monkeypatch)
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, _focused(affects=True))
    cpa.responses.append(_focused(fixes={"subtitles": [{"cue_id": 1, "text": "纸伞落在南边"}]}))
    original = sp.apply_fixes
    interrupted = False

    def crash_after_wide(c, answer, **kwargs):
        nonlocal interrupted
        result = original(c, answer, **kwargs)
        if answer.get("fixes", {}).get("subtitles") and not interrupted:
            interrupted = True
            raise RuntimeError("synthetic interruption after file writes")
        return result

    monkeypatch.setattr(sp, "apply_fixes", crash_after_wide)
    first = run_clip(ctx, steps)
    assert first.stopped_at == 9 and interrupted
    original_call = next(c for c in ctx.state.data["review"]["cpa"] if c["call_id"] == "review-wide-held-1")
    assert not original_call.get("cached")
    resumed = run_clip(ctx, steps)
    assert resumed.stopped_at is None and len(calls) == 2
    assert cpa.calls == ["review", "review-wide-held-1"]
    assert "纸伞落在南边" in (ctx.clip_dir / "subs/final.srt").read_text()
    assert len(ctx.state.data["review"]["wide_held"]["rounds"]) == 1
    saved_call = next(c for c in ctx.state.data["review"]["cpa"] if c["call_id"] == "review-wide-held-1")
    assert not saved_call.get("cached")
    assert not ctx.state.data["review"]["wide_held"]["rounds"][0]["cpa_cached"]
    assert run_clip(ctx, steps).stopped_at is None and len(calls) == 2 and len(cpa.calls) == 2


def test_failed_window_tool_preserves_failure_and_does_not_ask_cpa(tmp_path, monkeypatch):
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, _focused(affects=True))
    def tool_failed(*_args, **_kwargs):
        raise evidence.AsrWindowToolFailed("wide-held-1", 1, "")     # what _asr_window_pass raises after its second try
    monkeypatch.setattr(evidence, "_asr_window_pass", tool_failed)
    report = run_clip(ctx, steps)
    assert report.stopped_at == 9 and report.reason == "ASR_WINDOW_TOOL_FAILED"
    assert cpa.calls == ["review"] and doubt_policy.is_hold(_row(ctx))


def test_ordinary_step3_ladder_windows_and_cache_keys_equal_base():
    # the wide level (11-06) left ordinary windows (so their cache keys) as at its base f2e01effb: `old` is what that
    # base's listen_windows returned for these cues, written out so the check needs no git history (the CI tree has none)
    cues = [_cue(1, .2, 1.1), _cue(2, 2.2, 4.2), _cue(3, 8, 9.5)]
    old = [{"win": "C000", "core": [0.2, 1.1], "audio": [0.0, 1.6500000000000001], "cue_ids": [1], "tempo": 1.0},
           {"win": "C001", "core": [2.2, 4.2], "audio": [1.6500000000000001, 5.7], "cue_ids": [2], "tempo": 1.0},
           {"win": "C002", "core": [8.0, 9.5], "audio": [6.5, 10], "cue_ids": [3], "tempo": 1.0}]
    new = evidence.listen_windows(cues, 10)
    assert old == new
    from assets.manual_lane.remote.listen_windows import key_for, prompt_for
    prompt = (step_io.PROMPTS / "listen_blind.md").read_text()
    for a, b in zip(old, new, strict=True):
        for model in evidence.LISTEN_MODELS:
            keys = [key_for(w["audio"], w["tempo"], model["name"], model["slug"], prompt_for(w, prompt))
                    for w in (a, b)]
            assert hashlib.sha256(keys[0].encode()).digest() == hashlib.sha256(keys[1].encode()).digest()


@pytest.mark.parametrize("corrected", [True, False])
def test_final_self_reference_notice_survives_high_confidence_without_holding(tmp_path, monkeypatch, capsys, corrected):
    from argparse import Namespace
    from src.autoslice.manual_lane import channel_facts, cli

    _providers(monkeypatch)
    monkeypatch.setattr(channel_facts, "self_references", lambda: ("青禾", "小秋禾"))
    decision = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "合成裁决"}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([decision]), text="秋禾又忘带书啦")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text())
    rows[0]["noun_questions"] = [{"kind": "person", "text": "秋禾", "why": "可能是自称"}]
    assert channel_facts.mark_self_references(ctx, rows) == [("d493", "秋禾", "青禾")]
    path.write_text(json.dumps(rows))
    fix = {"subtitles": [{"cue_id": 1, "text": "青禾又忘带书啦"}]} if corrected else {}
    cpa.responses.append(_answer([decision], fixes=fix))
    report = run_clip(ctx, steps)
    assert report.stopped_at is None and "seal" in fmr
    assert not _row(ctx)["vote_pending"] and _row(ctx)["confidence"] == "高"
    assert ("青禾又忘带书啦" in (ctx.clip_dir / "subs/final.srt").read_text()) == corrected
    notices = ctx.state.self_reference_notices()
    assert len(notices) == (0 if corrected else 1)
    if notices:
        assert "终稿「秋禾」" in notices[0] and "登记「青禾」" in notices[0]
        assert notices[0] in (ctx.clip_dir / "PROCESS.md").read_text()
    assert cli._finish_run("clip", ctx, report) == 0
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result.get("self_reference_notices", []) == notices
    for cid in ("clip", None):
        assert cli.cmd_status(Namespace(task_dir=tmp_path, cid=cid)) == 0
        assert ("自称提醒" in capsys.readouterr().out) != corrected


@pytest.mark.parametrize("affects_meaning", [False, True], ids=["non-meaning-released", "meaning-affecting-held"])
def test_wide_audio_non_meaning_vote_pending_releases_only_when_not_affecting_meaning(
    tmp_path, monkeypatch, affects_meaning
):
    """After wide-window listening, a low-confidence `affects_meaning=False` decision with no blocked text rewrite
    clears `vote_pending` (e.g. gift-thanks nickname differences per HOLD_RULE), while `affects_meaning=True` stays held."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": affects_meaning, "reason": "初审未听宽窗"}
    wide = {"id": "d493", "confidence": "低", "affects_meaning": affects_meaning, "reason": "宽窗复听后确认"}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="谢谢不爱王棒棒糖")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["不爱王", "不玩王"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("不爱王", "不玩王")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide]), _answer([wide])])

    assert run_clip(ctx, steps).stopped_at is None
    assert cpa.calls[:2] == ["review", "review-wide-held-1"]
    row = _row(ctx)
    assert row["vote_pending"] is affects_meaning
    assert doubt_policy.is_hold(row) is affects_meaning
    assert ("attest" in fmr) is (not affects_meaning)


def test_review_decision_allowed_vote_pending_boundaries():
    from src.autoslice.manual_lane import playbook_vote as pv

    base = {
        "id": "d028",
        "state": "KEEP",
        "final_text": "谢谢不爱王棒棒糖",
        "confidence": "低",
        "affects_meaning": True,
        "vote_pending": True,
        "vote_conflicts": [{"candidates": ["不爱王", "不玩王"], "phonetic": "near"}],
    }
    # 1. Unheard `vote_needs_audio` row cannot be cleared even when `affects_meaning=False`.
    unheard = dict(base)
    skipped: list[str] = []
    assert pv.review_decision_allowed(unheard, "d028", "低", set(), skipped, affects_meaning=False) is False
    assert unheard["vote_pending"] is True and skipped

    # 2. Heard row with `affects_meaning=False` and no blocked edit clears `vote_pending`.
    heard_ok = dict(base)
    skipped = []
    assert pv.review_decision_allowed(heard_ok, "d028", "低", {"d028"}, skipped, affects_meaning=False) is True
    assert heard_ok["vote_pending"] is False and not skipped

    # 3. Heard row with `affects_meaning=True` keeps `vote_pending=True`.
    heard_meaning = dict(base)
    assert pv.review_decision_allowed(heard_meaning, "d028", "低", {"d028"}, skipped, affects_meaning=True) is True
    assert heard_meaning["vote_pending"] is True

    # 4. Heard row with blocked subtitle edit is rejected unconditionally; empty `final_text` keeps `vote_pending=True`.
    heard_blocked = dict(base)
    skipped = []
    assert pv.review_decision_allowed(
        heard_blocked, "d028", "低", {"d028"}, skipped, affects_meaning=False, edit_blocked=True
    ) is False
    assert heard_blocked["vote_pending"] is True and skipped

    heard_empty = dict(base, final_text="")
    skipped = []
    assert pv.review_decision_allowed(heard_empty, "d028", "低", {"d028"}, skipped, affects_meaning=False) is True
    assert heard_empty["vote_pending"] is True

    # 5. Intentionally dropped row (`is_dropped`) with empty `final_text` is allowed to clear `vote_pending`.
    heard_dropped = dict(base, state="ADOPT", dropped=True, final_text="")
    assert pv.review_decision_allowed(heard_dropped, "d028", "低", {"d028"}, skipped, affects_meaning=False) is True
    assert heard_dropped["vote_pending"] is False

    # 6. `state == "UNRESOLVED"` cannot clear via low-confidence `affects_meaning=False`, or via high-confidence
    # `affects_meaning=False` when there is no standing final text (and not `is_dropped`).
    unresolved = dict(base, state="UNRESOLVED")
    skipped = []
    assert pv.review_decision_allowed(unresolved, "d028", "低", {"d028"}, skipped, affects_meaning=False) is False
    assert unresolved["vote_pending"] is True and skipped

    unresolved_empty = dict(base, state="UNRESOLVED", final_text="")
    skipped = []
    assert pv.review_decision_allowed(
        unresolved_empty, "d028", "高", {"d028"}, skipped, affects_meaning=False, selected_text=""
    ) is False
    assert unresolved_empty["vote_pending"] is True and skipped


def test_wide_review_unsure_mark_rejected_keeps_vote_pending_and_blocks_attest(tmp_path, monkeypatch):
    """[B-P0-1] When `listen_mark_entry.settle_edits` rejects a `（?）` rewrite, `vote_pending` stays True and `attest` is blocked."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide = {"id": "d493", "confidence": "高", "affects_meaning": True, "reason": "宽窗复听"}
    bad_fix = {"subtitles": [{"cue_id": 1, "text": "我们能成为幽默小丑（?）吗"}]}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="我们能成为幽默小轴吗")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["幽默小轴", "幽默小丑"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("幽默小轴", "幽默小丑")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide], fixes=bad_fix), _answer([wide], fixes=bad_fix)])

    assert run_clip(ctx, steps).stopped_at is None
    assert "幽默小轴" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    row = _row(ctx)
    assert row["vote_pending"] is True
    assert doubt_policy.is_hold(row) is True
    assert "attest" not in fmr


@pytest.mark.parametrize("confidence", ["高", "低"])
def test_wide_review_gift_near_sound_rejected_keeps_vote_pending_and_blocks_attest(tmp_path, monkeypatch, confidence):
    """[B-P0-1] When `gift_names.settle_edits` rejects an ambiguous gift rewrite, `vote_pending` stays True and `attest` is blocked."""
    from types import SimpleNamespace
    from src.autoslice.manual_lane import gift_names

    _providers(monkeypatch)
    monkeypatch.setattr(
        gift_names,
        "scan",
        lambda *_a, **_kw: SimpleNamespace(fixes=[], holds=[("棒棒糖", ("棒棒糖", "泡泡糖"))]),
    )
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide = {"id": "d493", "confidence": confidence, "affects_meaning": False, "reason": "宽窗复听"}
    gift_fix = {"subtitles": [{"cue_id": 1, "text": "谢谢阿明送的棒棒糖"}]}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="谢谢阿明送的泡泡糖")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["泡泡糖", "棒棒糖"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("泡泡糖", "棒棒糖")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide], fixes=gift_fix), _answer([wide], fixes=gift_fix)])

    assert run_clip(ctx, steps).stopped_at is None
    assert "泡泡糖" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    row = _row(ctx)
    assert row["vote_pending"] is True
    assert doubt_policy.is_hold(row) is True
    assert "attest" not in fmr


def test_wide_review_same_round_hold_wins_over_non_meaning_doubt_decision(tmp_path, monkeypatch):
    """[B-P0-1] Explicit same-round `holds` must override `doubt_decisions(affects_meaning=False)` and keep the cue held."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide_decision = {"id": "d493", "confidence": "低", "affects_meaning": False, "reason": "昵称不改句意"}
    wide_holds = [{"cue_id": 1, "reason": "后半句关键动词听不清，影响句意"}]
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="谢谢不爱王棒棒糖")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["不爱王", "不玩王"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("不爱王", "不玩王")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    wide_payload = json.loads(_answer([wide_decision]))
    wide_payload["holds"] = wide_holds
    wide_ans = json.dumps(wide_payload, ensure_ascii=False)
    cpa.responses.extend([wide_ans, wide_ans])

    assert run_clip(ctx, steps).stopped_at is None
    row = _row(ctx)
    assert row["vote_pending"] is True
    assert row["affects_meaning"] is True
    assert row["confidence"] == "低"
    assert str(row.get("review_note") or "").startswith("复审：")
    assert doubt_policy.is_hold(row) is True
    assert "attest" not in fmr


def test_wide_review_unresolved_state_cannot_clear_via_low_confidence_non_meaning(tmp_path, monkeypatch):
    """[B-P1-2] `state == 'UNRESOLVED'` must never clear via low-confidence `affects_meaning=False` or slip past `attest`."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide = {"id": "d493", "confidence": "低", "affects_meaning": False, "reason": "昵称不改句意"}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="谢谢不爱王棒棒糖")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        state="UNRESOLVED",
        final_text="谢谢不爱王棒棒糖",
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["不爱王", "不玩王"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("不爱王", "不玩王")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide]), _answer([wide])])

    assert run_clip(ctx, steps).stopped_at is None
    row = _row(ctx)
    assert row["state"] == "UNRESOLVED"
    assert row["vote_pending"] is True
    assert doubt_policy.is_hold(row) is True
    assert sp.grade_of(row) == "D"
    assert sp.grade_of({"id": "d493", "state": "UNRESOLVED", "affects_meaning": False, "confidence": "低", "final_text": "有字"}) == "D"
    assert "attest" not in fmr


@pytest.mark.parametrize("bad_affects", [None, "false", 0], ids=["none", "str-false", "int-zero"])
def test_affects_meaning_invalid_values_never_release_vote_pending(tmp_path, monkeypatch, bad_affects):
    """Non-boolean `affects_meaning` values (None / 'false' / 0) must never release `vote_pending` or pass `attest`."""
    from src.autoslice.manual_lane import playbook_vote as pv

    unit_row = {
        "id": "d028",
        "state": "KEEP",
        "final_text": "谢谢不爱王棒棒糖",
        "confidence": "低",
        "affects_meaning": True,
        "vote_pending": True,
        "vote_conflicts": [{"candidates": ["不爱王", "不玩王"], "phonetic": "near"}],
    }
    assert pv.review_decision_allowed(unit_row, "d028", "低", {"d028"}, [], affects_meaning=bad_affects) is True
    assert unit_row["vote_pending"] is True

    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide = {"id": "d493", "confidence": "低", "affects_meaning": bad_affects, "reason": "宽窗复听"}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="谢谢不爱王棒棒糖")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["不爱王", "不玩王"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("不爱王", "不玩王")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide]), _answer([wide])])

    assert run_clip(ctx, steps).stopped_at is None
    row = _row(ctx)
    assert row["vote_pending"] is True
    assert doubt_policy.is_hold(row) is True
    assert "attest" not in fmr


def test_wide_review_writing_canon_idempotent_normalization_lifts_hold_and_attests(tmp_path, monkeypatch):
    """[P0-1] `writing_canon.settle_edits` normalizing `Mujica -> mujica` back to current text is idempotent, not a rejection."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "宽窗复听确认是mujica"}
    canon_fix = {"subtitles": [{"cue_id": 1, "text": "今天玩Mujica真开心"}]}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="今天玩mujica真开心")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["mujica", "木吉他"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("mujica", "木吉他")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide], fixes=canon_fix), _answer([wide], fixes=canon_fix)])

    assert run_clip(ctx, steps).stopped_at is None
    assert "今天玩mujica真开心" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    row = _row(ctx)
    assert row["vote_pending"] is False
    assert doubt_policy.is_hold(row) is False
    assert "attest" in fmr


def test_wide_review_gift_names_idempotent_correction_lifts_hold_and_attests(tmp_path, monkeypatch):
    """[P0-1] `gift_names.settle_edits` correcting `邦邦糖 -> 棒棒糖` back to current text is idempotent, not a rejection."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "宽窗复听确认是棒棒糖"}
    gift_fix = {"subtitles": [{"cue_id": 1, "text": "谢谢阿明送的邦邦糖"}]}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="谢谢阿明送的棒棒糖")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["棒棒糖", "邦邦糖"], "phonetic": "near"}],
        candidates=[{"text": t, "source": "multi_run", "sources": ["multi_run"]} for t in ("棒棒糖", "邦邦糖")],
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide], fixes=gift_fix), _answer([wide], fixes=gift_fix)])

    assert run_clip(ctx, steps).stopped_at is None
    assert "谢谢阿明送的棒棒糖" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    row = _row(ctx)
    assert row["vote_pending"] is False
    assert doubt_policy.is_hold(row) is False
    assert "attest" in fmr


def test_wide_review_mixed_homophone_vote_and_typo_unsure_rejected_never_attests(tmp_path, monkeypatch):
    """[P0-2] Rejected `（?）` rewrite with low-confidence `affects_meaning=False` must not write `affects_meaning=False` or attest."""
    _providers(monkeypatch)
    wide = {"id": "d493", "confidence": "低", "affects_meaning": False, "reason": "改完小丑后只剩同音不影响句意"}
    bad_fix = {"subtitles": [{"cue_id": 1, "text": "谢谢小琳的幽默小丑（?）"}]}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([]), text="谢谢小琳的幽默小轴")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        vote_pending=True,
        confidence="低",
        affects_meaning=True,
        vote_conflicts=[{"candidates": ["小琳", "小霖"], "phonetic": "same"}],
        readings={"asr:mai": "谢谢小琳的幽默小丑", "asr:moss": "谢谢小琳的幽兰小筑"},
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide], fixes=bad_fix), _answer([wide], fixes=bad_fix)])

    assert run_clip(ctx, steps).stopped_at is None
    assert "幽默小轴" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    row = _row(ctx)
    assert row["affects_meaning"] is True
    assert row["vote_pending"] is True
    assert doubt_policy.is_hold(row) is True
    assert "attest" not in fmr


def test_wide_review_unresolved_without_owned_cue_cannot_clear_via_high_confidence_non_meaning(tmp_path, monkeypatch):
    """[P0-3] Unowned `state == 'UNRESOLVED'` (empty `selected_text`, not `is_dropped`) cannot clear via high-confidence `affects_meaning=False`."""
    _providers(monkeypatch)
    main = {"id": "d493", "confidence": "低", "affects_meaning": True, "reason": "初审未定"}
    wide = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "背景杂音无需出字幕"}
    ctx, steps, cpa, _, fmr = _runner(tmp_path, monkeypatch, _answer([main]), text="紫伞借给北风")
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(
        cue_id=99,
        start_s=10.0,
        end_s=12.0,
        state="UNRESOLVED",
        final_text="",
        dropped=False,
        confidence="低",
        affects_meaning=True,
    )
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cpa.responses.extend([_answer([wide]), _answer([wide])])

    assert run_clip(ctx, steps).stopped_at is None
    row = _row(ctx)
    assert row["state"] == "UNRESOLVED"
    assert row["affects_meaning"] is True
    assert doubt_policy.is_hold(row) is True
    assert sp.grade_of(row) == "D"
    assert "attest" not in fmr
