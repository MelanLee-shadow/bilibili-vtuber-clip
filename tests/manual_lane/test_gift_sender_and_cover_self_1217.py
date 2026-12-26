"""Tests for C1 (360s gift context horizon, gift sender repair, and gift/guard spelling evidence) and
C2 (cover text standalone self-sufficiency gate across cover_blind_read and pair judge)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import FakeCpa, FakeRemote, make_ctx, srt
from src.autoslice import chat_context_horizons, title_editorial_method
from src.autoslice.manual_lane import (
    channel,
    cover_blind_read,
    cover_blocks,
    cover_guests,
    gift_names,
    name_consistency,
    recorder_events,
    spelling_evidence,
    stage_impl as si,
    title_authority,
)
from src.autoslice.manual_lane.runner import StepOutcome


# ----- C1.1: 360s gift context horizon ------------------------------------------------------------------------------
def test_gift_pre_context_horizon_aligned_with_gift_names_window() -> None:
    assert chat_context_horizons.GIFT_PRE_CONTEXT_MS == 120_000
    assert recorder_events.session_lookback_s("gift") == gift_names.WINDOW_S == 360.0


# ----- C1.2: gift sender name repair from stream <gift> records -----------------------------------------------------
def _clip_ctx(tmp_path: Path, rows: list[dict]) -> SimpleNamespace:
    (tmp_path / "danmaku").mkdir(parents=True, exist_ok=True)
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return SimpleNamespace(
        clip_dir=tmp_path,
        state=SimpleNamespace(data={"clip": {"start_ms": 0, "end_ms": 400_000, "hook": ""}}),
        adapters=SimpleNamespace(cpa=None),
    )


def _gift_row(t_s: float, sender: str, gift_name: str, count: int = 1) -> dict:
    return {"t_s": t_s, "type": "gift", "sender": sender, "text": "", "gift_name": gift_name, "count": count}


def _guard_row(t_s: float, sender: str, gift_name: str = "舰长", count: int = 1) -> dict:
    return {"t_s": t_s, "type": "guard", "sender": sender, "text": "", "gift_name": gift_name, "count": count, "guard_level": 3}


@pytest.mark.parametrize(
    ("line", "user", "gift_name", "expected"),
    [
        ("谢谢野菊的100个小花花", "野橘未霜", "小花花", "谢谢野橘的100个小花花"),
        ("谢谢旺旺的告白花束", "步汪汪", "告白花束", "谢谢汪汪的告白花束"),
        ("谢谢步旺旺的告白花束", "步汪汪", "告白花束", "谢谢步汪汪的告白花束"),
        ("谢谢沈万男的热可可", "十麻乃orient", "热可可", "谢谢十麻乃的热可可"),
        ("谢谢10万奶的喜欢你", "十麻乃orient", "喜欢你", "谢谢十麻乃的喜欢你"),
        ("谢谢10万奶奶的心动卡", "十麻乃orient", "心动卡", "谢谢十麻乃的心动卡"),
        ("谢谢AC的心动卡", "缝合怪AC", "心动卡", "谢谢AC的心动卡"),
        ("谢谢小红的小花花", "守密人小红", "小花花", "谢谢小红的小花花"),
    ],
)
def test_sender_repair_rewrites_misheard_senders_and_preserves_accurate_short_names(
    tmp_path: Path, line: str, user: str, gift_name: str, expected: str
) -> None:
    # Gift sent 310s before thank-you cue (after a 3-4 min song, inside the 360s horizon)
    ctx = _clip_ctx(tmp_path, [_gift_row(-280.0, user, gift_name, 100)])
    found = gift_names.scan(line, gift_names.tiers(ctx.clip_dir), start_s=30.0, recs=gift_names.records(ctx.clip_dir))
    assert not found.holds
    assert gift_names.rewritten(line, found.fixes) == expected


def test_sender_repair_refuses_when_two_near_sound_senders_sent_same_gift_and_mark_never_holds_sender(
    tmp_path: Path,
) -> None:
    ctx = _clip_ctx(
        tmp_path,
        [
            _gift_row(10.0, "野橘未霜", "心动卡"),
            _gift_row(12.0, "野菊未央", "心动卡"),
        ],
    )
    found = gift_names.scan("谢谢冶菊的心动卡", gift_names.tiers(ctx.clip_dir), start_s=30.0, recs=gift_names.records(ctx.clip_dir))
    assert not found.fixes and not found.holds

    # Single unambiguous sender fix must NOT trigger an audio relisten hold in mark() when unapplied
    ctx_single = _clip_ctx(tmp_path / "single", [_gift_row(10.0, "野橘未霜", "心动卡")])
    doubts = [
        {
            "id": "d001",
            "cue_id": 1,
            "current": "谢谢野菊的心动卡",
            "final_text": "谢谢野菊的心动卡",
            "state": "ADOPT",
            "readings": {},
            "abs_start_ms": 30_000,
            "abs_end_ms": 32_000,
        }
    ]
    assert gift_names.mark(ctx_single, doubts) == []
    assert "vote_conflicts" not in doubts[0]


def test_variable_length_sender_repair_composes_cleanly_with_name_consistency_and_playbook_parts(
    tmp_path: Path,
) -> None:
    ctx = _clip_ctx(tmp_path, [_gift_row(5.0, "十麻乃orient", "心动卡")])

    class _Agent:
        def __init__(self, c, texts):
            self.ctx, self.calls = c, []
            self.bcut = [{"id": i, "start_s": 20.0 * i, "end_s": 20.0 * i + 2.0, "text": t} for i, t in enumerate(texts, 1)]
            self.texts = texts

        def decisions(self, rows):
            final = [
                {
                    "id": r["id"],
                    "cue_id": i,
                    "current": self.texts[i - 1],
                    "state": r["state"],
                    "final_text": r["final_text"],
                    "readings": {},
                    "danmaku": [],
                    "abs_start_ms": 20_000 * i,
                    "abs_end_ms": 20_000 * i + 2_000,
                }
                for i, r in enumerate(rows, 1)
            ]
            return {d["id"]: d for d in final}, final

        def unreleasable(self, _rows):
            return []

    text = "谢谢10万奶奶送的心动卡"
    rows = [
        {
            "id": "d001",
            "state": "ADOPT",
            "final_text": text,
            "drop": False,
            "confidence": "高",
            "affects_meaning": False,
            "parts": [{"text": "谢谢10万奶奶"}, {"text": "送的心动卡"}],
        }
    ]
    out, note = name_consistency.settle_playbook_rows(_Agent(ctx, [text]), rows)
    assert out[0]["final_text"] == "谢谢十麻乃送的心动卡"
    assert out[0]["parts"] == [{"text": "谢谢十麻乃"}, {"text": "送的心动卡"}]
    assert "10万奶奶" in note and "十麻乃" in note


# ----- C1.3: spelling_evidence exposes <gift> and <guard> rows ------------------------------------------------------
def test_spelling_evidence_exposes_gift_and_guard_rows_in_clip_chat_section_and_for_review(
    tmp_path: Path, monkeypatch
) -> None:
    from src.autoslice.manual_lane import name_match

    monkeypatch.setattr(name_match, "table_rows", lambda: ())
    clip_dir = tmp_path / "clip"
    (clip_dir / "danmaku").mkdir(parents=True)
    rows = [
        _gift_row(-300.0, "十麻乃orient", "心动卡", 1),   # within 360s gift horizon before cue at 20s
        _gift_row(-250.0, "野橘未霜", "小花花", 10),      # within 360s gift horizon before cue at 20s
        _gift_row(-380.0, "远古路人", "小花花", 1),       # outside 360s horizon before cue at 20s -> excluded
        _guard_row(-200.0, "守密人小红", "舰长", 1),      # within 300s guard horizon before cue at 20s
    ]
    (clip_dir / "danmaku/lines.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    track = [{"start_s": 20.0, "end_s": 23.0, "text": "谢谢十万奶的心动卡，谢谢野菊的小花花，谢谢小红上舰"}]
    doubts = [
        {
            "id": "d001",
            "cue_id": 1,
            "state": "KEEP",
            "confidence": "低",
            "affects_meaning": False,
            "current": track[0]["text"],
            "final_text": track[0]["text"],
            "noun_questions": [{"text": "十万奶", "kind": "person", "affects_meaning": False}],
            "vote_conflicts": [
                {"candidates": ["十万奶", "十万乃"], "phonetic": "same"},
                {"candidates": ["野菊", "野橘"], "phonetic": "same"},
                {"candidates": ["小红", "晓红"], "phonetic": "same"},
            ],
        }
    ]
    ctx = SimpleNamespace(clip_dir=clip_dir, state=SimpleNamespace(data={"clip": {"start_ms": 0}}))
    section = spelling_evidence.clip_chat_section(ctx, doubts, {"d001": [1]}, track)
    assert "礼物] 十麻乃orient 送出 心动卡 ×1" in section
    assert "礼物] 野橘未霜 送出 小花花 ×10" in section
    assert "舰长] 守密人小红 送出 舰长 ×1" in section
    assert "远古路人" not in section

    rev = spelling_evidence.for_review(ctx, doubts, {"d001": [1]}, track)
    assert "十麻乃orient 送出 心动卡 ×1" in rev
    assert "野橘未霜 送出 小花花 ×10" in rev
    assert "守密人小红 送出 舰长 ×1" in rev
    assert "远古路人" not in rev


# ----- C2: cover text standalone self-sufficiency gate --------------------------------------------------------------
def test_cover_self_sufficiency_rules_present_in_blind_read_and_editorial_method() -> None:
    c_blind = channel.prompt("cover_blind_read.md")
    assert "what：" in c_blind and "fun：" in c_blind and "fun_words" in c_blind
    assert "{glossary}" in c_blind and "{items}" in c_blind

    method = title_editorial_method.load_title_editorial_method()
    assert "哪里 / 没脖子" in method.pair_rules and "小熊哪里没脖子" in method.pair_rules and "熊也好累" in method.pair_rules
    assert "哪里 / 没脖子" in method.pair_template and "division_holds" in method.pair_template     # the pair judge


def test_the_pair_judge_and_the_cover_blind_read_send_a_non_self_sufficient_cover_fragment_back(tmp_path: Path) -> None:
    verdict = title_authority.pair_verdict({"pair": {"division_holds": False, "order_ok": True,
                                                     "why": "封面「哪里 / 没脖子」遮住标题单看缺主语"}})
    assert verdict["division_holds"] is False

    # Also verify cover_blind_read lazy rejection sends non-self-sufficient cover fragment back to next round
    r0 = json.dumps(
        {
            "candidates": [{"title_body": "你们才没脖子！熊猫明明有脖子好吧！", "on_stage": ["李豆沙"], "landing": 1,
                            "cover_lines": ["哪里", "没脖子"]}],
            "recommended": 0,
            "cover_lines": ["哪里", "没脖子"],
        },
        ensure_ascii=False,
    )
    r1 = json.dumps(
        {
            "candidates": [{"title_body": "你们才没脖子！熊猫明明有脖子好吧！", "on_stage": ["李豆沙"], "landing": 1,
                            "cover_lines": ["熊猫哪里没脖子！"]}],
            "recommended": 0,
            "cover_lines": ["熊猫哪里没脖子！"],
        },
        ensure_ascii=False,
    )
    cbr_reject = json.dumps(
        {"readings": [{"index": 0, "what": False, "fun": True, "fun_words": "反驳", "why": "单看不知谁没脖子，缺主语"}]},
        ensure_ascii=False,
    )
    cbr_pass = json.dumps(
        {"readings": [{"index": 0, "what": True, "fun": True, "fun_words": "反驳", "why": "看得出熊猫反驳没脖子"}]},
        ensure_ascii=False,
    )
    cpa = FakeCpa([r0, r1], cover_blind_read=[cbr_reject, cbr_pass])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[1] == ["熊猫哪里没脖子！"]
    regen_prompts = [p for c, p in zip(cpa.calls, cpa.prompts) if c == "title-regen-1"]
    assert regen_prompts and "单看不知谁没脖子" in regen_prompts[0]


def test_reading_sees_only_channel_identity_and_terms_in_the_cover():
    text = cover_blind_read.glossary(["年度挚爱"])
    assert "熊猫头" in text and "kmx" in text and "年度挚爱" in text
    assert "脑袋会晕乎乎的" not in text
    assert "脑袋会晕乎乎的" in cover_blind_read.glossary(["我有点脑袋晕乎乎"])


def test_the_cover_alone_has_to_explain_both_the_event_and_the_appeal(tmp_path):
    answer = {"index": 0, "what": True, "fun": False, "fun_words": "", "why": "只在打招呼"}
    cpa = FakeCpa([], cover_blind_read=[json.dumps({"readings": [answer]})])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    result, warn = cover_blind_read.read_one(ctx, "cover-blind-read-r0", ["你好"], [])
    assert not warn and result["verdict"] == "REJECT" and result["why"] == answer["why"]
    assert cover_blind_read.answer_problem({"readings": [dict(answer, fun="false")]})


def test_cover_can_use_host_nickname_and_unclosed_opening_parenthesis():
    quote = ["困困熊猫头：好困"]
    assert cover_guests.attributed_lines([], {}, quote, ["李豆沙"], host_label="李豆沙") == quote
    note = {"rows": ["（目移"], "zone": "head", "punch": False}
    blocks = {"blocks": [note, {"rows": ["别看我"], "zone": "chest", "punch": True}]}
    assert not cover_blocks.shape_problem(blocks)
    note["rows"] = ["目移）"]
    assert cover_blocks.shape_problem(blocks)
