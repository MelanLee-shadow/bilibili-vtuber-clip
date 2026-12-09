"""Regression tests for 2010-06-12 vote calibration, dynamic MAI-2.5 relistening hotwords, emote strip, and review/upload guards."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import FakeRemote, make_ctx
from src.autoslice import mai_hotwords
from src.autoslice.manual_lane import (
    doubt_policy as dp,
    normalize,
    playbook_evidence as pe,
    playbook_listen as pl,
    playbook_vote as pv,
    spelling_doubts as sd,
    step10_check,
    step3_doubts,
    step3_evidence,
    trim,
)


def _row(cue: int, text: str, *, conf: str = "高", reason: str = "依据", state: str = "ADOPT", **more) -> dict:
    return {"id": f"d{cue:03d}", "final_text": text, "drop": False, "state": state,
            "confidence": conf, "affects_meaning": True, "reason": reason, **more}


def test_situation_two_all_low_runs_hold_even_when_wording_agrees_and_survive_trim():
    a = [_row(1, "小绿不想努力了", conf="低"), _row(2, "小李不想努力了", conf="低")]
    b = [_row(1, "小绿不想努力了", conf="低"), _row(2, "小李不想努力了", conf="高")]
    c = [_row(1, "小绿不想努力了", conf="低"), _row(2, "小梨不想努力了", conf="低")]
    merged, _ = pv.merge([a, b, c])
    assert merged[0]["runs_same"] == 3 and merged[0]["runs_high"] == 0
    assert merged[1]["runs_same"] == 2 and merged[1]["runs_high"] == 1

    d1 = dp.decide(merged[0], "小绿不想努力了", maintained=False)
    d2 = dp.decide(merged[1], "小绿不想努力了", maintained=False)
    # Situation 2: 3/3 same text, 0/3 high confidence, <2 independent vendors -> HELD for relistening
    assert dp.is_hold(d1) is True
    # Two independent vendors agreeing releases Situation 2
    assert dp.is_hold({**d1, "current": "别的", "readings": {"asr:mai": "小绿不想努力了", "audio:38m@w1": "小绿不想努力了"}}) is False
    # 2/3 same text with >=1 high confidence -> NOT held
    assert dp.is_hold(d2) is False

    # Trim preserves the hold instead of laundering confidence to high
    cues = [{"id": 1, "start_s": 0.0, "end_s": 2.0, "text": "小绿不想努力了"},
            {"id": 2, "start_s": 5.0, "end_s": 7.0, "text": "谢谢小花的灯牌"},
            {"id": 3, "start_s": 10.0, "end_s": 12.0, "text": "小李不想努力了"}]
    kept_cues = [cues[0], {"id": 2, "start_s": 5.0, "end_s": 7.0, "text": "小李不想努力了"}]
    full_doubts = [
        {**d1, "id": "d001", "cue_id": 1, "current": "小绿不想努力了"},
        {**d2, "id": "d003", "cue_id": 3, "current": "小绿不想努力了"},
    ]
    trimmed = trim.carried_doubts(full_doubts, final_cues=cues, bcut_cues=cues, clip_start_ms=0, spans=[(2, 2)], windows=[(0.0, 3.0), (9.0, 13.0)], new_cues=kept_cues, shift_s=0.0)
    assert dp.is_hold(trimmed[0]) is True
    assert dp.is_hold(trimmed[1]) is False


def test_1_1_1_high_confidence_proper_noun_is_flagged_for_relistening_not_auto_adopted():
    a = [_row(1, "请问说会退订", conf="低", reason="听不清")]
    b = [_row(1, "给我说会退订", conf="低", reason="模糊")]
    c = [_row(1, "kmx说会TD", conf="高", reason="命中专名kmx与TD")]
    merged, _ = pv.merge([a, b, c])
    # Wording is NOT blindly overwritten on a 1:1:1 tie, but vote_conflicts captures the high-prior proper noun
    assert merged[0]["final_text"] != "kmx说会TD"
    conflicts = merged[0].get("vote_conflicts") or []
    assert any(cf.get("high_prior") in ("kmx", "TD") for cf in conflicts)
    marked = pv.mark_doubt({"id": "d001", "state": "ADOPT", "final_text": merged[0]["final_text"],
                            "confidence": "高", "affects_meaning": False, "candidates": []}, merged[0])
    assert marked.get("vote_pending") is True and dp.is_hold(marked) is True
    assert any("高把握专名候选" in r for r in marked.get("reasons") or [])


def test_majority_patch_syncs_donor_reason_and_high_confidence():
    lead = [_row(1, "我们去立街吧", conf="低", reason="底稿低把握")]
    b = [_row(1, "我们去梨街吧", conf="高", reason="语境与弹幕确认梨街")]
    c = [_row(1, "我们去梨街吧", conf="低", reason="听感偏梨")]
    merged, _ = pv.merge([lead, b, c])
    assert merged[0]["final_text"] == "我们去梨街吧"
    assert merged[0]["confidence"] == "高"
    assert "语境与弹幕确认梨街" in merged[0]["reason"]


def test_bilibili_sticker_codes_strip_only_at_subtitle_display_canon():
    raw_chat = [{"t_s": 1.0, "text": "kmx可爱[兔兔岛_睡觉]"}]
    cleaned, hits = normalize.canon_text("她说kmx可爱[兔兔岛_睡觉]")
    assert cleaned == "她说kmx可爱" and hits[0]["authority"] == "bilibili-sticker-strip"
    # Raw chat passed into evidence keeps [兔兔岛_睡觉] untouched while still echoing kmx
    echoes = pe.chat_confirmed_noun_echoes(
        {1: ["请问熊可爱"]}, raw_chat, [("kmx", ["kimo熊"])], {"请问": [{"standard": "kmx", "known_mishearing": "请问熊"}]}
    )
    assert raw_chat[0]["text"] == "kmx可爱[兔兔岛_睡觉]"
    assert echoes == {1: [{"standard": "kmx", "heard_prefix": "请问", "known_mishearing": "请问熊"}]}


def test_dynamic_mai_hotwords_and_step3_window_mai_co_listener(tmp_path, monkeypatch):
    base = ("李豆沙", "Kimo熊")
    merged = mai_hotwords.merge_context_hotwords(
        base, ["莉可丽丝", "小室", "礼墨Sumi", "TD", "Cat Loving"], never=frozenset({"小室", "礼墨Sumi"})
    )
    assert merged == ("李豆沙", "Kimo熊", "莉可丽丝", "Cat Loving")

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 2.0, "text": "今天聊《魔法少女的魔女审判》和莉可丽丝[李豆沙_大笑]"}], ensure_ascii=False),
        encoding="utf-8",
    )
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/doubts.json").write_text(
        json.dumps([{"id": "d001", "confidence": "高", "final_text": "我们唱《Cat Loving》吧"}], ensure_ascii=False),
        encoding="utf-8",
    )
    front_hw = step3_evidence.dynamic_mai_hotwords(ctx, include_settled_subtitles=False)
    back_hw = step3_evidence.dynamic_mai_hotwords(ctx, include_settled_subtitles=True)
    assert "魔法少女的魔女审判" in front_hw
    assert "Cat Loving" not in front_hw and "Cat Loving" in back_hw

    # Step 3 `listen` attaches MAI-2.5 window recognition when Hydrogen succeeds
    win = {"win": "AG0001", "audio": [0.0, 2.0]}
    suffix = __import__("hashlib").sha256(b"Gemini 4 Hydrogen (Low)").hexdigest()[:12]
    ctx.adapters.remote.files[f"{ctx.remote_dir}/listen/out/audio/AG0001.{suffix}.receipt.json"] = b'{"usage":{"totalTokenCount":10}}'

    class DummyAgent:
        def __init__(self):
            self.ctx = ctx
            self.trace = {"events": []}

        def event(self, kind, **data):
            self.trace["events"].append({"event": kind, **data})

        def usage_known(self, _u):
            return True

        def charge(self, _u):
            return ""

        def window_mai_recogniser(self, _w):
            return [{"recogniser": "mai", "status": "OK", "text": "MAI重听结果"}]

    res, prob = pl.heard(DummyAgent(), win, {"name": "Gemini 4 Hydrogen (Low)"}, "38m", [{"win": "AG0001", "status": "OK", "lines": []}])
    assert not prob and res["other_recognisers"] == [{"recogniser": "mai", "status": "OK", "text": "MAI重听结果"}]


def test_review_pronunciation_guard_and_step10_doubts_recheck(tmp_path, monkeypatch):
    track = [{"start_s": 0.0, "end_s": 2.0, "text": "有吗"}]
    doubts = [{"id": "d001", "cue_id": 1, "start_s": 0.0, "end_s": 2.0, "state": "ADOPT", "final_text": "有吗",
               "readings": {"bcut": "有吗", "audio:38m@w1": "有吗"}, "confidence": "高", "affects_meaning": False}]
    edited = {1: {"start_s": 0.0, "end_s": 2.0, "text": "哟吗"}}
    skipped: list[str] = []
    esc = sd.guard_unheard_review_edits(edited, track, (doubts, {"d001": [1]}), frozenset(), skipped)
    assert 1 not in edited and esc == ["d001"] and skipped
    # Homophone / polyphone edit passes without audio
    edited_homo = {1: {"start_s": 0.0, "end_s": 2.0, "text": "友吗"}}
    assert sd.guard_unheard_review_edits(edited_homo, track, (doubts, {"d001": [1]}), frozenset(), []) == []
    assert 1 in edited_homo

    # Step 10 upload re-check stops a previously sealed package that holds under current rules
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    ctx.state.record("review", ok=True, reason="", products={}, cpa=[], note="sealed")
    pkg = ctx.clip_dir / "pkg"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "review_manifest.json").write_text("{}", encoding="utf-8")
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n小绿不想努力了\n", encoding="utf-8")
    (ctx.clip_dir / "subs/doubts.json").write_text(json.dumps([{
        "id": "d001", "cue_id": 1, "start_s": 0.0, "end_s": 2.0, "state": "FIT_CONTEXT",
        "final_text": "小绿不想努力了", "confidence": "低", "affects_meaning": True,
        "runs_same": 3, "runs_high": 0, "readings": {"audio:38m@w1": "小绿不想努力了"},
    }], ensure_ascii=False), encoding="utf-8")
    with pytest.raises(step10_check.Stop) as exc:
        step10_check.sealed(ctx, pkg)
    assert exc.value.reason == step10_check.DOUBTS_HELD
