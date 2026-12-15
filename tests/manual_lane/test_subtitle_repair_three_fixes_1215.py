"""Regression tests for cross-run work-lookup carryover, full-clip chat selection, and single-source edge curse holds."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from src.autoslice.manual_lane import (
    context_hotwords,
    curse_rule,
    doubt_policy as dp,
    name_consistency as nc,
    name_match,
    spelling_evidence as se,
    step3_doubts,
    work_lookup,
)


class _StubWeb:
    web_configured = False

    def __init__(self, bili_map: dict[str, list[dict[str, str]]]):
        self.bili_map = bili_map
        self.calls: list[tuple[str, str]] = []

    def bangumi(self, q: str):
        self.calls.append(("bangumi", q))
        return []

    def zhwiki(self, q: str):
        self.calls.append(("zhwiki", q))
        return []

    def baike(self, q: str):
        self.calls.append(("baike", q))
        return []

    def bilibili(self, q: str):
        self.calls.append(("bilibili", q))
        return list(self.bili_map.get(q, []))

    def web(self, q: str, *, limit: int = 5, snippet_max: int = 200):
        self.calls.append(("web", q))
        return []


def test_work_lookup_host_fallback_cross_run_carryover_and_meaning_preservation(tmp_path: Path, monkeypatch) -> None:
    web = _StubWeb({
        "青禾星": [],
        "青禾星 测试主播": [{"title": "【测试主播】找青禾星商量工装设计", "url": "https://example.invalid/video/BV1Test00001"}],
    })
    res = work_lookup.lookup("青禾星", {"entities": []}, web=web, host_name="测试主播")
    assert res["status"] == "FOUND"
    assert ("bilibili", "青禾星 测试主播") in web.calls

    clip_dir = tmp_path / "clip"
    (clip_dir / "danmaku").mkdir(parents=True)
    chat_rows = (
        [{"t_s": 5.0, "text": f"开场闲聊弹幕{i}"} for i in range(420)]
        + [{"t_s": 171.0, "text": "qhx审美挺专业"}]
    )
    (clip_dir / "danmaku/lines.json").write_text(json.dumps(chat_rows, ensure_ascii=False), encoding="utf-8")
    bcut = [
        {"id": 1, "start_s": 166.0, "end_s": 168.0, "text": "刚才清河星给了建议"},
        {"id": 2, "start_s": 168.5, "end_s": 172.0, "text": "清河星今晚来"},
    ]
    run_a = [
        {"id": "d001", "state": "UNRESOLVED", "final_text": "刚才清河星给了建议", "drop": False,
         "confidence": "低", "affects_meaning": False, "reason": "弹幕qhx指同一人，全写待核",
         "noun_questions": [{"text": "清河星", "kind": "person", "why": "全写待核", "affects_meaning": False}]},
        {"id": "d002", "state": "UNRESOLVED", "final_text": "清河星今晚来", "drop": False,
         "confidence": "低", "affects_meaning": True, "reason": "是否带否定词没听清",
         "noun_questions": [{"text": "清河星", "kind": "person", "why": "全写待核", "affects_meaning": False}]},
    ]
    run_b = [
        {"id": "d001", "state": "FIT_CONTEXT", "final_text": "刚才青禾星给了建议", "drop": False,
         "confidence": "高", "affects_meaning": False, "reason": "检索标题证实青禾星"},
        {"id": "d002", "state": "FIT_CONTEXT", "final_text": "青禾星今晚来", "drop": False,
         "confidence": "低", "affects_meaning": True, "reason": "是否带否定词没听清"},
    ]
    seen_prompts: list[str] = []

    def _ask(_ctx, _call_id, prompt, **_kwargs):
        seen_prompts.append(prompt)
        return {
            "rc": 0,
            "response_text": json.dumps([
                {"group": "g01", "is_name": True, "spelling": "青禾星",
                 "places": ["p001", "p002"], "reason": "统一为已查证检索标题"}
            ], ensure_ascii=False),
        }

    ctx = SimpleNamespace(
        clip_dir=clip_dir,
        session={"participants": [["测试主播"]]},
        state=SimpleNamespace(data={"clip": {"start_ms": 0, "end_ms": 180000, "hook": ""}}),
        adapters=SimpleNamespace(lookup=None),
    )
    agent_a = SimpleNamespace(
        ctx=ctx, bcut=bcut, calls=[], unreleasable=lambda _r: [], unreadable=lambda _r: [],
        trace={"events": []},
        decisions=lambda ans: ({r["id"]: r for r in ans}, [
            step3_doubts.decided_doubt(
                {"id": r["id"], "cue_id": idx, "current": bcut[idx - 1]["text"],
                 "readings": ({"bcut": bcut[idx - 1]["text"], "jianying": "清河星今晚不来"} if idx == 2 else {"bcut": bcut[idx - 1]["text"]}), "danmaku": [], "candidates": []},
                dp.decide(r, bcut[idx - 1]["text"], maintained=False), r,
            )
            for idx, r in enumerate(ans, 1)
        ]),
    )
    agent_b = SimpleNamespace(
        trace={"events": [
            {"event": "tool_result", "request": {"tool": "work", "query": "qhx 测试主播"},
             "result": {"query": "qhx 测试主播", "status": "FOUND", "source": "bilibili", "layers": [],
                        "results": [{"title": "【测试主播】找青禾星商量工装设计", "url": "https://example.invalid/video/BV1Test00001", "layer": "bilibili"}]}}
        ]},
    )
    import src.autoslice.manual_lane.step_io as step_io
    monkeypatch.setattr(step_io, "_ask_cpa", _ask)

    settled, _ = nc.settle_playbook_rows(agent_a, run_a, drafts=[(agent_a, run_a), (agent_b, run_b)])
    assert [r["final_text"] for r in settled] == ["刚才青禾星给了建议", "青禾星今晚来"]
    assert "BV1Test00001" in seen_prompts[0] and "qhx审美挺专业" in seen_prompts[0]
    assert settled[0]["confidence"] == "低" and settled[0]["affects_meaning"] is False
    assert settled[1]["confidence"] == "低" and settled[1]["affects_meaning"] is True
    _, final_doubts = agent_a.decisions(settled)
    assert not dp.is_hold(final_doubts[0])
    assert dp.is_hold(final_doubts[1])
    assert "青禾星" in context_hotwords.dynamic_mai_hotwords(ctx)


def test_clip_chat_selection_avoids_head_truncation_and_exposes_lookup_to_review(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(name_match, "table_rows", lambda: ())
    clip_dir = tmp_path / "clip"
    (clip_dir / "danmaku").mkdir(parents=True)
    rows = (
        [{"t_s": -120.0, "type": "sc", "text": "远前 SC 提问园艺剪枝"}]
        + [{"t_s": float(i % 20), "text": "哈哈哈"} for i in range(120)]
        + [{"t_s": 215.0, "text": "这套园艺修枝装备太专业了"}]
        + [{"t_s": 250.0, "text": "含林岚关键词的远处弹幕"}]
    )
    (clip_dir / "danmaku/lines.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    track = [
        {"start_s": 100.0, "end_s": 105.0, "text": "林岚说话"},
        {"start_s": 203.0, "end_s": 206.0, "text": "你看这套是不是一剪一个的那种"},
    ]
    doubts = [
        {"id": "d001", "state": "KEEP", "confidence": "低", "affects_meaning": False,
         "current": "林岚说话", "final_text": "林岚说话",
         "noun_questions": [{"text": "林岚", "kind": "person", "affects_meaning": False}]},
        {"id": "d002", "state": "KEEP", "confidence": "高", "affects_meaning": False,
         "current": "你看这套是不是一剪一个的那种", "final_text": "你看这套是不是一剪一个的那种"},
    ]
    section = se.clip_chat_section(SimpleNamespace(clip_dir=clip_dir), doubts, {"d001": [1], "d002": [2]}, track)
    assert "远前 SC 提问园艺剪枝" in section
    assert "这套园艺修枝装备太专业了" in section
    assert "含林岚关键词的远处弹幕" in section
    assert "哈哈哈" not in section

    (clip_dir / "subs").mkdir()
    (clip_dir / "subs/name_consistency.json").write_text(json.dumps({
        "groups": [], "changes": [], "undecided": [], "refused": [],
        "lookup": [{"spelling": "林岚", "query": "林兰", "title": "外部词条标题", "url": "https://example.invalid/item"}],
    }, ensure_ascii=False), encoding="utf-8")
    rev_txt = se.for_review(SimpleNamespace(clip_dir=clip_dir), doubts, {"d001": [1], "d002": [2]}, track)
    assert "专名检索证据" in rev_txt and "外部词条标题" in rev_txt
    assert "与本片明确场景或弹幕实词证据矛盾的高频泛化同音字，按语境定形" in dp.SETTLE_RULE


def test_single_free_asr_edge_curse_held_without_hurting_corroborated_or_compound_words(tmp_path: Path) -> None:
    clip_dir = tmp_path / "clip"
    (clip_dir / "asr").mkdir(parents=True)
    (clip_dir / "subs").mkdir(parents=True)
    (clip_dir / "asr/bcut.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\n好怕同事说帅\n\n"
        "2\n00:00:02,000 --> 00:00:02,600\n操\n\n"
        "3\n00:00:03,000 --> 00:00:05,000\n今天早上起来做操\n",
        encoding="utf-8",
    )
    (clip_dir / "asr/jianying.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,600\n好怕同事说帅\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\n今天早上起来做操\n",
        encoding="utf-8",
    )
    (clip_dir / "subs/final.srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,600\n好怕同事说帅。操。\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\n今天早上起来。做操。\n",
        encoding="utf-8",
    )
    (clip_dir / "subs/doubts.json").write_text(json.dumps([
        {"id": "d001", "cue_id": 1, "start_s": 1.0, "end_s": 2.6, "state": "ADOPT",
         "current": "好怕同事说帅", "final_text": "好怕同事说帅。操。",
         "confidence": "高", "affects_meaning": False, "readings": {"bcut": "好怕同事说帅", "jianying": "好怕同事说帅"}},
        {"id": "d003", "cue_id": 3, "start_s": 3.0, "end_s": 5.0, "state": "KEEP",
         "current": "今天早上起来做操", "final_text": "今天早上起来。做操。",
         "confidence": "高", "affects_meaning": False, "readings": {"bcut": "今天早上起来做操", "jianying": "今天早上起来做操"}},
    ], ensure_ascii=False), encoding="utf-8")

    items = curse_rule.settle(clip_dir, start_ms=0, host="主播", exempt=frozenset())
    assert len(items) == 1 and items[0].n == 1 and items[0].verdict.kind == "hold"
    doubts = json.loads((clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    assert dp.is_hold(doubts[0]) and not dp.is_hold(doubts[1])

    (clip_dir / "witness").mkdir()
    (clip_dir / "witness/mai.json").write_text(json.dumps({
        "status": "OK",
        "segments": [{"start_ms": 1000, "end_ms": 2600, "text": "好怕同事说帅操"}],
    }, ensure_ascii=False), encoding="utf-8")
    items_corroborated = curse_rule.settle(clip_dir, start_ms=0, host="主播", exempt=frozenset())
    assert items_corroborated == []
