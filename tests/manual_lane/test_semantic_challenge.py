"""Mock tests for the pre-burn semantic challenge, rewrite/explanation, and skeptical review loop."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fakes import FakeRemote, make_ctx

from src.autoslice.knowledge.knowledge_graph import Graph
from src.autoslice.manual_lane import (
    doubt_policy,
    entity_settle,
    semantic_challenge,
    subtitle_track as st,
)
from src.autoslice.manual_lane.runner import Ctx, StepOutcome


class _ScriptedCpa:
    """Deterministic mock CPA adapter recording every call_id & prompt in sequence."""

    def __init__(self, replies: list[tuple[str, dict[str, Any]]]) -> None:
        self._replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def ask(
        self,
        *,
        call_id: str,
        prompt_text: str,
        model: str,
        effort: str,
        remote_dir: str,
        tries: int | None = None,
        max_output_tokens: int | None = None,
        **kw: Any,
    ) -> dict[str, Any]:
        del remote_dir, tries, max_output_tokens, kw
        self.calls.append((call_id, prompt_text))
        assert self._replies, f"Unexpected CPA call {call_id} ({model})"
        expected_substr, payload = self._replies.pop(0)
        assert expected_substr in call_id, f"Expected call matching {expected_substr!r}, got {call_id!r}"
        txt = json.dumps(payload, ensure_ascii=False)
        return {"call_id": call_id, "model": model, "effort": effort, "elapsed_s": 0.05, "rc": 0, "response_text": txt}


def _make_ctx(
    tmp_path: Path,
    cues: list[tuple[int, int, str]],
    cpa: Any,
    *,
    doubts: list[dict[str, Any]] | None = None,
    bcut: list[dict[str, Any]] | None = None,
    es_record: dict[str, Any] | None = None,
    chat: list[dict[str, Any]] | None = None,
) -> Ctx:
    ctx = make_ctx(tmp_path, cpa=cpa, remote=FakeRemote())
    clip_dir = ctx.clip_dir
    (clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (clip_dir / "asr").mkdir(parents=True, exist_ok=True)
    (clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)

    srt_blocks = []
    for idx, (s_ms, e_ms, txt) in enumerate(cues, 1):
        def _fmt(ms: int) -> str:
            s, m = divmod(ms, 1000)
            mi, s = divmod(s, 60)
            h, mi = divmod(mi, 60)
            return f"{h:02d}:{mi:02d}:{s:02d},{m:03d}"

        srt_blocks.append(f"{idx}\n{_fmt(s_ms)} --> {_fmt(e_ms)}\n{txt}")
    (clip_dir / "subs/final.srt").write_text("\n\n".join(srt_blocks) + "\n", encoding="utf-8")

    if bcut is None:
        bcut = [{"start_ms": s, "end_ms": e, "text": t} for s, e, t in cues]
    bcut_srt_blocks = []
    for b_idx, row in enumerate(bcut, 1):
        def _bfmt(ms: int) -> str:
            s, m = divmod(ms, 1000)
            mi, s = divmod(s, 60)
            h, mi = divmod(mi, 60)
            return f"{h:02d}:{mi:02d}:{s:02d},{m:03d}"

        bcut_srt_blocks.append(f"{b_idx}\n{_bfmt(int(row['start_ms']))} --> {_bfmt(int(row['end_ms']))}\n{row['text']}")
    (clip_dir / "asr/bcut.srt").write_text("\n\n".join(bcut_srt_blocks) + "\n", encoding="utf-8")

    if doubts is not None:
        (clip_dir / "subs/doubts.json").write_text(json.dumps(doubts, ensure_ascii=False, indent=2), encoding="utf-8")
    if es_record is not None:
        entity_settle.save(clip_dir, es_record)
    if chat is not None:
        (clip_dir / "danmaku/lines.json").write_text(json.dumps(chat, ensure_ascii=False), encoding="utf-8")

    ctx.state.data["clip"]["start_ms"] = 0
    ctx.state.data["clip"]["end_ms"] = cues[-1][1] + 500
    clip_json = clip_dir / "clip.json"
    if clip_json.is_file():
        cdoc = json.loads(clip_json.read_text(encoding="utf-8"))
        cdoc["start_ms"] = 0
        cdoc["end_ms"] = cues[-1][1] + 500
        clip_json.write_text(json.dumps(cdoc, ensure_ascii=False), encoding="utf-8")
    return ctx


def test_clean_clip_makes_zero_cpa_calls_and_clears_stale_artifact(tmp_path: Path) -> None:
    cpa = _ScriptedCpa([])
    es = {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "objects": [{"id": "host", "class": "HOST", "group": "single", "names": ["雪狐"], "basis": "class_default"}],
        "bindings": [
            {"id": "p001", "cue": 1, "ordinal": 1, "before": "她", "token": "她", "object": "host",
             "state": "settled", "changed": False, "affects_meaning": False, "sentence": "她说今天先写文档"},
        ],
        "changes": [],
        "questions": [],
        "calls": [],
        "error": "",
        "human": [],
    }
    ctx = _make_ctx(tmp_path, [(0, 2500, "她说今天先写文档")], cpa, doubts=[], es_record=es)
    stale = ctx.clip_dir / "subs/semantic_challenge.json"
    stale.write_text("{}", encoding="utf-8")

    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert out.ok
    assert cpa.calls == []
    assert not stale.exists()
    assert entity_settle.unsettled(ctx) == ""


def test_xuehu_colloquial_pronouns_clear_via_verified_explanation_and_blind_review(tmp_path: Path) -> None:
    """Xuehu r3 reproduction: appositive inanimate '它' (ambiguous between two THINGs) and generic singular '他'
    sampling VIEWERS ('有一些人，他就是忘了填地址') clear before burn with verbatim quote verification."""
    es = {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "objects": [
            {"id": "o_doc", "class": "THING", "group": "single", "names": ["文档功能"], "basis": "class_default"},
            {"id": "o_app", "class": "THING", "group": "single", "names": ["飞书软件"], "basis": "class_default"},
            {"id": "o_viewers", "class": "VIEWERS", "group": "mixed", "names": ["观众"], "basis": "class_default"},
        ],
        "bindings": [
            {
                "id": "p001", "cue": 1, "ordinal": 1, "before": "它", "token": "它",
                "object": "o_doc", "also": ["o_app"], "state": "open", "kept": "ambiguous",
                "changed": False, "affects_meaning": True, "sentence": "就它这个文档处理是真的很方便",
            },
            {
                "id": "p002", "cue": 2, "ordinal": 1, "before": "他", "token": "他",
                "object": "o_viewers", "state": "open", "kept": "group",
                "changed": False, "affects_meaning": True, "sentence": "有一些人，他就是忘了填地址",
            },
        ],
        "changes": [],
        "questions": [],
        "calls": [],
        "error": "",
        "human": [],
    }
    cpa = _ScriptedCpa([
        ("semantic-challenge-answer-r1", {
            "answers": [
                {
                    "challenge_id": "ch001",
                    "action": "explain_harmless",
                    "rewritten_text": "",
                    "harmless_category": "inanimate_or_appositive",
                    "explanation": "口语同位复指紧随其后的“这个文档处理”，均指无生命软件功能，无人物混淆。",
                    "evidence": [{"kind": "cue", "cue": 1, "quote": "这个文档处理"}],
                },
                {
                    "challenge_id": "ch002",
                    "action": "explain_harmless",
                    "rewritten_text": "",
                    "harmless_category": "generic_group_member",
                    "explanation": "紧接“有一些人”之后的口语虚指单数举例，并不特指在场具体某个人。",
                    "evidence": [{"kind": "cue", "cue": 2, "quote": "有一些人"}],
                },
            ]
        }),
        ("semantic-challenge-review-r1", {
            "reviews": [
                {
                    "challenge_id": "ch001",
                    "independent_reading": {
                        "referent_or_role": "复指句内紧邻的“这个文档处理”功能",
                        "distinct_people_confusable": False,
                        "stance_changed": False,
                    },
                    "verdict": "approve",
                    "critique": "两个候选均为非人物软件对象且同句已点明“这个文档处理”，观众完全清楚。",
                },
                {
                    "challenge_id": "ch002",
                    "independent_reading": {
                        "referent_or_role": "“有一些人”群体中的任意个体虚指",
                        "distinct_people_confusable": False,
                        "stance_changed": False,
                    },
                    "verdict": "approve",
                    "critique": "标准中文口语群体虚指单数复指，不存在任何具体人物混淆。",
                },
            ]
        }),
    ])
    ctx = _make_ctx(
        tmp_path,
        [(0, 3000, "就它这个文档处理是真的很方便"), (3100, 6200, "有一些人，他就是忘了填地址")],
        cpa,
        es_record=es,
    )
    assert entity_settle.unsettled(ctx) != ""

    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert out.ok
    assert len(cpa.calls) == 2
    assert len(out.cpa) == 2
    assert entity_settle.unsettled(ctx) == ""

    # If the sentence text is altered later without re-attesting, stale attestation auto-invalidates!
    (ctx.clip_dir / "subs/final.srt").write_text(
        "1\n00:00:00,000 --> 00:00:03,000\n就它昨天也没来开会\n\n2\n00:00:03,100 --> 00:00:06,200\n有一些人，他就是忘了填地址\n",
        encoding="utf-8",
    )
    assert "句1" in entity_settle.unsettled(ctx)


def test_sumire_transient_viewer_handles_clear_without_thanked_senders_keyword_and_survive_split_cue_offset(tmp_path: Path) -> None:
    """Sumire r3 reproduction: phrasing '读下某熊机版，谢谢啊' and '读下，来到了一趟安琪小马的钢镚小费' (with shifted
    final.srt cue numbers after cue 1 split into two cues) map via doubt_finals and clear holds cleanly."""
    bcut = [
        {"start_ms": 0, "end_ms": 4000, "text": "前面这是一句很长的铺垫话，拆成了两句"},
        {"start_ms": 4200, "end_ms": 7500, "text": "读下某熊机版，谢谢啊"},
        {"start_ms": 7700, "end_ms": 11500, "text": "读下，来到了一趟安琪小马的钢镚小费"},
    ]
    # Cue 1 was split into final cues 1 & 2, so bcut[1] (d024) is final cue 3 and bcut[2] (d038) is final cue 4!
    final_cues = [
        (0, 1900, "前面这是一句很长的铺垫话"),
        (2000, 4000, "拆成了两句"),
        (4200, 7500, "读下某熊机版，谢谢啊"),
        (7700, 11500, "读下，来到了一趟安琪小马的钢镚小费"),
    ]
    doubts = [
        {
            "id": "d024", "cue_id": 2, "abs_start_ms": 4200, "abs_end_ms": 7500,
            "current": "读下某熊机版，谢谢啊", "final_text": "读下某熊机版，谢谢啊",
            "state": "KEEP", "confidence": "低", "affects_meaning": True,
            "readings": {"bcut": "读下某熊机版，谢谢啊", "gemini": "读下莫雄羁绊，谢谢啊"},
            "noun_questions": [{"text": "某熊机版", "kind": "person", "affects_meaning": True, "candidates": ["莫雄羁绊"]}],
        },
        {
            "id": "d038", "cue_id": 3, "abs_start_ms": 7700, "abs_end_ms": 11500,
            "current": "读下，来到了一趟安琪小马的钢镚小费", "final_text": "读下，来到了一趟安琪小马的钢镚小费",
            "state": "ADOPT", "confidence": "低", "affects_meaning": True,
            "readings": {"bcut": "读下来到了一趟安琪小马的钢镚小费", "gemini": "读下，来到了一趟安庆小马的钢镚小费"},
            "noun_questions": [{"text": "安琪小马", "kind": "person", "affects_meaning": True, "candidates": ["安庆小马"]}],
            "vote_conflicts": [{"candidates": ["安琪小马", "安庆小马"], "phonetic": "near", "from_noun_question": True}],
            "vote_pending": True,
        },
    ]
    cpa = _ScriptedCpa([
        ("semantic-challenge-answer-r1", {
            "answers": [
                {
                    "challenge_id": "ch001",
                    "action": "explain_harmless",
                    "rewritten_text": "",
                    "harmless_category": "transient_viewer_handle",
                    "explanation": "主播念读留言后顺口致谢过路观众网名，同音字差异不影响互动句意。",
                    "evidence": [{"kind": "cue", "cue": 3, "quote": "读下"}],
                },
                {
                    "challenge_id": "ch002",
                    "action": "explain_harmless",
                    "rewritten_text": "",
                    "harmless_category": "transient_viewer_handle",
                    "explanation": "主播念读打赏钢镚小费的过路老板昵称，安琪/安奇近音字形不改变致谢意思。",
                    "evidence": [{"kind": "cue", "cue": 4, "quote": "钢镚小费"}],
                },
            ]
        }),
        ("semantic-challenge-review-r1", {
            "reviews": [
                {
                    "challenge_id": "ch001",
                    "independent_reading": {
                        "referent_or_role": "被主播念读留言并致谢的路人观众昵称",
                        "distinct_people_confusable": False,
                        "stance_changed": False,
                    },
                    "verdict": "approve",
                    "critique": "句3确系念读观众ID致谢，网名字形不影响句意。",
                },
                {
                    "challenge_id": "ch002",
                    "independent_reading": {
                        "referent_or_role": "投喂钢镚小费的过路观众网名",
                        "distinct_people_confusable": False,
                        "stance_changed": False,
                    },
                    "verdict": "approve",
                    "critique": "句4明确为念读钢镚小费打赏ID，过路昵称近音差异无碍理解。",
                },
            ]
        }),
    ])
    ctx = _make_ctx(tmp_path, final_cues, cpa, doubts=doubts, bcut=bcut)
    (ctx.clip_dir / "subs/playbook-accounting.json").write_text(
        json.dumps({"holds": [{"id": "d024", "text": "x", "current": "x"}, {"id": "d038", "text": "y", "current": "y"}]}),
        encoding="utf-8",
    )

    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert out.ok
    saved_doubts = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    assert doubt_policy.holds(saved_doubts) == []
    acc = json.loads((ctx.clip_dir / "subs/playbook-accounting.json").read_text(encoding="utf-8"))
    assert acc["holds"] == [] and acc["semantic_challenge_cleared"] == 2


def test_pronoun_rewrite_forbids_name_substitution_and_allows_homophone_glyph_fix(tmp_path: Path) -> None:
    """Spoken-syllable fidelity test:
    - Round 1 tries to rewrite spoken pronoun '他' into proper name '小美' -> mechanically rejected by Python!
    - Round 2 fixes only the homophone pronoun glyph '他' -> '她' -> approved and re-settled cleanly."""
    es = {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "objects": [
            {"id": "o_ajie", "class": "NAMED", "group": "single", "gender": "M", "names": ["阿杰"], "basis": "search", "evidence": []},
            {"id": "o_xiaomei", "class": "COLLAB", "group": "single", "gender": "F", "names": ["小美"], "basis": "clip", "evidence": []},
        ],
        "bindings": [
            {
                "id": "p001", "cue": 2, "ordinal": 1, "before": "他", "token": "他",
                "object": "o_ajie", "also": ["o_xiaomei"], "state": "open", "kept": "ambiguous",
                "changed": False, "affects_meaning": True, "sentence": "刚才他说得太对了",
            },
        ],
        "changes": [],
        "questions": [],
        "calls": [],
        "error": "",
        "human": [],
    }
    cpa = _ScriptedCpa([
        # Round 1: Responder tries to replace spoken '他' with proper name '小美' -> rejected by universal review_same_sound invariant!
        ("semantic-challenge-answer-r1", {
            "answers": [{
                "challenge_id": "ch001",
                "action": "rewrite",
                "rewritten_text": "刚才小美说得太对了",
                "harmless_category": "",
                "explanation": "把代词改成名字小美。",
                "evidence": [],
            }]
        }),
        # Round 2: Responder keeps spoken syllable ta1 and fixes homophone glyph '他' -> '她'
        ("semantic-challenge-answer-r2", {
            "answers": [{
                "challenge_id": "ch001",
                "action": "rewrite",
                "rewritten_text": "刚才她说得太对了",
                "harmless_category": "",
                "explanation": "前句刚接女嘉宾小美发言，仅将同音代词字形修正为她。",
                "evidence": [],
            }]
        }),
        ("semantic-challenge-review-r2", {
            "reviews": [{
                "challenge_id": "ch001",
                "independent_reading": {
                    "referent_or_role": "刚发言的女嘉宾小美（同音代词字形她）",
                    "distinct_people_confusable": False,
                    "stance_changed": False,
                },
                "verdict": "approve",
                "critique": "仅做同音代词他->她修正，忠实保留口播音节且指代清晰。",
            }]
        }),
    ])
    ctx = _make_ctx(
        tmp_path,
        [(0, 2800, "小美刚才补充了一句"), (2900, 5600, "刚才他说得太对了")],
        cpa,
        es_record=es,
    )
    def _fake_es_settle(ctx_arg: Any, texts: list[str], *a: Any, **kw: Any) -> Any:
        del ctx_arg, a, kw
        from types import SimpleNamespace
        new_rec = {
            **es,
            "bindings": [{
                "id": "p001", "cue": 2, "ordinal": 1, "before": "她", "token": "她",
                "object": "o_ajie", "also": ["o_xiaomei"], "state": "open", "kept": "ambiguous", "changed": False,
                "affects_meaning": True, "sentence": texts[1],
            }],
        }
        return SimpleNamespace(texts=texts, record=new_rec, cpa=[])

    orig_settle = entity_settle.settle
    entity_settle.settle = _fake_es_settle  # type: ignore[assignment]
    try:
        out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    finally:
        entity_settle.settle = orig_settle  # type: ignore[assignment]
    assert out.ok
    assert [name for name, _ in cpa.calls] == [
        "semantic-challenge-answer-r1",
        "semantic-challenge-answer-r2",
        "semantic-challenge-review-r2",
    ]
    assert "口播音节" in cpa.calls[1][1]
    parsed = st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    assert parsed[1]["text"] == "刚才她说得太对了"
    assert entity_settle.unsettled(ctx) == ""


def test_fake_quote_unattested_syllable_and_inconsistent_reviewer_stay_safely_held(tmp_path: Path) -> None:
    """Adversarial defenses:
    1) Hallucinated new proper noun in doubt rewrite ('张伟') is mechanically rejected by _attested_in_doubt;
    2) Fake evidence quote not present in cue is mechanically rejected;
    3) Sloppy reviewer returning verdict='approve' while marking distinct_people_confusable=True is mechanically rejected."""
    doubts = [{
        "id": "d001", "cue_id": 1, "abs_start_ms": 0, "abs_end_ms": 3000,
        "current": "刚才那个谁来着", "final_text": "刚才那个谁来着",
        "state": "KEEP", "confidence": "低", "affects_meaning": True,
        "readings": {"bcut": "刚才那个谁来着", "gemini": "刚才那个水来着"},
        "noun_questions": [{"text": "那个谁", "kind": "person", "affects_meaning": True}],
    }]
    es = {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "objects": [{"id": "o_viewers", "class": "VIEWERS", "group": "mixed", "names": ["观众"], "basis": "class_default"}],
        "bindings": [{
            "id": "p001", "cue": 2, "ordinal": 1, "before": "他", "token": "他",
            "object": "o_viewers", "state": "open", "kept": "group",
            "changed": False, "affects_meaning": True, "sentence": "昨天他说还要再来",
        }],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    cpa = _ScriptedCpa([
        # Round 1: ch001 tries unattested rewrite "刚才张伟来着"; ch002 cites fake quote "根本不存在的原话" -> both mechanically rejected!
        ("semantic-challenge-answer-r1", {
            "answers": [
                {"challenge_id": "ch001", "action": "rewrite", "rewritten_text": "刚才张伟来着", "explanation": "瞎编人名"},
                {"challenge_id": "ch002", "action": "explain_harmless", "harmless_category": "generic_group_member",
                 "explanation": "瞎编引文", "evidence": [{"kind": "cue", "cue": 2, "quote": "根本不存在的原话"}]},
            ]
        }),
        # Round 2: ch001 holds honestly; ch002 gives real quote, but Reviewer marks distinct_people_confusable=True alongside approve!
        ("semantic-challenge-answer-r2", {
            "answers": [
                {"challenge_id": "ch001", "action": "hold", "rewritten_text": "", "explanation": "确实听不清是谁"},
                {"challenge_id": "ch002", "action": "explain_harmless", "harmless_category": "generic_group_member",
                 "explanation": "试着闯关", "evidence": [{"kind": "cue", "cue": 2, "quote": "昨天他说"}]},
            ]
        }),
        ("semantic-challenge-review-r2", {
            "reviews": [{
                "challenge_id": "ch002",
                "independent_reading": {
                    "referent_or_role": "特指昨天某个人，但上下文没交代是谁",
                    "distinct_people_confusable": True,
                    "stance_changed": False,
                },
                "verdict": "approve",
                "critique": "虽然勾选了approve但盲判字段承认会搞混人",
            }]
        }),
    ])
    ctx = _make_ctx(
        tmp_path,
        [(0, 3000, "刚才那个谁来着"), (3100, 6000, "昨天他说还要再来")],
        cpa,
        doubts=doubts,
        es_record=es,
    )
    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert out.ok
    saved_doubts = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    assert len(doubt_policy.holds(saved_doubts)) == 1
    assert "句2" in entity_settle.unsettled(ctx)


def test_active_bindings_supersedes_resolved_step3_pronoun_after_step9_review_edit(tmp_path: Path) -> None:
    """C6 regression: if Step 3 had a blocking pronoun on cue 1 and Step 9 review rewrote cue 1 to remove it,
    record['review'] supersedes cue 1's old binding so Step 8 unsettled(ctx) returns ''."""
    cpa = _ScriptedCpa([])
    es = {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "objects": [{"id": "o_v", "class": "VIEWERS", "group": "mixed", "names": ["观众"], "basis": "class_default"}],
        "bindings": [{
            "id": "p001", "cue": 1, "ordinal": 1, "before": "他", "token": "他",
            "object": "o_v", "state": "open", "kept": "group",
            "changed": False, "affects_meaning": True, "sentence": "他说今天不播了",
        }],
        "review": [{"cues": [1], "bindings": [], "changes": []}],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    ctx = _make_ctx(tmp_path, [(0, 2500, "弹幕说今天不播了")], cpa, es_record=es)
    assert entity_settle.unsettled(ctx) == ""


def test_mechanical_near_sound_audio_conflict_never_enters_text_only_semantic_challenge(tmp_path: Path) -> None:
    """C2 regression: mechanical near_sound_terms / split_vote conflicts (without from_noun_question=True) require
    wide-window audio listening in Step 9 and must NOT enter pure-text semantic_challenge (0 CPA calls)."""
    cpa = _ScriptedCpa([])
    doubts = [{
        "id": "d003", "cue_id": 1, "abs_start_ms": 0, "abs_end_ms": 3000,
        "current": "那我们四个人能成为幽默小丑吗", "final_text": "那我们四个人能成为幽默小丑吗",
        "state": "KEEP", "confidence": "高", "affects_meaning": False,
        "readings": {"bcut": "那我们四个人能成为幽默小丑吗"},
        "vote_conflicts": [{"candidates": ["幽默小丑", "幽默小轴"], "repeated": "幽默小轴", "occurrences": 3, "phonetic": "near"}],
        "vote_pending": True,
    }]
    ctx = _make_ctx(tmp_path, [(0, 3000, "那我们四个人能成为幽默小丑吗")], cpa, doubts=doubts)
    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert out.ok
    assert cpa.calls == []
    saved_doubts = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    assert len(doubt_policy.holds(saved_doubts)) == 1


def test_cpa_failure_suspends_with_provider_failed_event_for_auto_retry(tmp_path: Path) -> None:
    """H4 / H-POST-5.2: CPA rc!=0 returns SEMANTIC_CHALLENGE_SUSPENDED carrying the failed CpaEvent in outcome.cpa
    so auto_run.provider_failed recognizes it as transient provider wait rather than permanent clip failure."""
    from src.autoslice.manual_lane import auto_run

    class _DownCpa:
        def ask(self, *, call_id: str, model: str, effort: str, **kw: Any) -> dict[str, Any]:
            del kw
            return {"call_id": call_id, "model": model, "effort": effort, "elapsed_s": 0.1, "rc": 1,
                    "response_text": "", "stderr_tail": "CPA_HTTP_503"}

    es = {
        "schema": entity_settle.SCHEMA, "version": entity_settle.RECORD_VERSION, "status": "settled",
        "objects": [{"id": "o_v", "class": "VIEWERS", "group": "mixed", "names": ["观众"], "basis": "class_default"}],
        "bindings": [{
            "id": "p001", "cue": 1, "ordinal": 1, "before": "他", "token": "他",
            "object": "o_v", "state": "open", "kept": "group", "changed": False,
            "affects_meaning": True, "sentence": "有一些人，他忘了打卡",
        }],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    ctx = _make_ctx(tmp_path, [(0, 2500, "有一些人，他忘了打卡")], _DownCpa(), es_record=es)
    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert not out.ok and out.reason == "SEMANTIC_CHALLENGE_SUSPENDED"
    assert len(out.cpa) == 1 and out.cpa[0]["rc"] == 1
    ctx.state.data["steps"]["subtitles"] = {"status": "STOPPED", "reason": out.reason, "cpa": out.cpa}
    assert auto_run.provider_failed(ctx.state, "subtitles") is True


def test_step9_attest_review_edits_logs_cpa_without_recording_crash(tmp_path: Path) -> None:
    """C-POST-2 / H-POST-5.1: Step 9 attest_review_edits attests a newly introduced open singular pronoun with
    allow_rewrite=False and logs stripped CPA events into changed['cpa']."""
    es = {
        "schema": entity_settle.SCHEMA, "version": entity_settle.RECORD_VERSION, "status": "settled",
        "objects": [{"id": "o_v", "class": "VIEWERS", "group": "mixed", "names": ["观众"], "basis": "class_default"}],
        "bindings": [],
        "review": [{
            "cues": [1],
            "bindings": [{
                "id": "p001", "cue": 1, "ordinal": 1, "before": "他", "token": "他",
                "object": "o_v", "state": "open", "kept": "group", "changed": False,
                "affects_meaning": True, "sentence": "有一些人，他总爱熬夜",
            }],
            "changes": [],
        }],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    cpa = _ScriptedCpa([
        ("semantic-challenge-edit-1-answer-r1", {
            "answers": [{
                "challenge_id": "rvh001", "action": "explain_harmless", "rewritten_text": "",
                "harmless_category": "generic_group_member",
                "explanation": "复审改顺后的句子中“他”虚指“有一些人”里的任意观众。",
                "evidence": [{"kind": "cue", "cue": 1, "quote": "有一些人"}],
            }]
        }),
        ("semantic-challenge-edit-1-review-r1", {
            "reviews": [{
                "challenge_id": "rvh001",
                "independent_reading": {
                    "referent_or_role": "“有一些人”群体虚指个体",
                    "distinct_people_confusable": False,
                    "stance_changed": False,
                },
                "verdict": "approve",
                "critique": "口语群体虚指清晰无歧义。",
            }]
        }),
    ])
    ctx = _make_ctx(tmp_path, [(0, 2800, "有一些人，他总爱熬夜")], cpa, es_record=es)
    track = st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    changed: Any = {"cpa": [], "skipped": []}
    semantic_challenge.attest_review_edits(ctx, {1: track[0]}, track, changed)
    assert len(changed["cpa"]) == 2
    assert "response_text" not in changed["cpa"][0]
    assert entity_settle.unsettled(ctx) == ""


def test_verbatim_inheritance_refuses_ambiguous_duplicate_sentences_and_copies_unique_ones(tmp_path: Path) -> None:
    """H-POST-2 / H-POST-5.3: Verbatim trim inherits attested_harmless for uniquely attested sentences (0 CPA calls),
    but refuses blind inheritance if the parent clip had two identical sentences where one was unattested."""
    cpa = _ScriptedCpa([])
    parent_es = {
        "schema": entity_settle.SCHEMA, "version": entity_settle.RECORD_VERSION, "status": "settled",
        "objects": [{"id": "o_v", "class": "VIEWERS", "group": "mixed", "names": ["观众"], "basis": "class_default"}],
        "bindings": [
            {"id": "p001", "cue": 1, "ordinal": 1, "before": "他", "token": "他", "object": "o_v",
             "state": "open", "kept": "group", "changed": False, "affects_meaning": True,
             "sentence": "有一些人，他忘了填地址", "attested_harmless": True, "attestation": {"challenge_id": "ch001"}},
            {"id": "p002", "cue": 2, "ordinal": 1, "before": "他", "token": "他", "object": "o_v",
             "state": "open", "kept": "group", "changed": False, "affects_meaning": True,
             "sentence": "他说得对", "attested_harmless": True, "attestation": {"challenge_id": "ch002"}},
            {"id": "p003", "cue": 5, "ordinal": 1, "before": "他", "token": "他", "object": "o_v",
             "state": "open", "kept": "group", "changed": False, "affects_meaning": True,
             "sentence": "他说得对"},
        ],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    child_es = {
        "schema": entity_settle.SCHEMA, "version": entity_settle.RECORD_VERSION, "status": "settled",
        "objects": parent_es["objects"],
        "bindings": [
            {"id": "p001", "cue": 1, "ordinal": 1, "before": "他", "token": "他", "object": "o_v",
             "state": "open", "kept": "group", "changed": False, "affects_meaning": True,
             "sentence": "有一些人，他忘了填地址"},
            {"id": "p002", "cue": 2, "ordinal": 1, "before": "他", "token": "他", "object": "o_v",
             "state": "open", "kept": "group", "changed": False, "affects_meaning": True,
             "sentence": "他说得对"},
        ],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    ctx = _make_ctx(tmp_path, [(0, 2500, "有一些人，他忘了填地址"), (2600, 4500, "他说得对")], cpa, es_record=child_es)
    (ctx.clip_dir / "import").mkdir(exist_ok=True)
    (ctx.clip_dir / "import/entity_settle.json").write_text(json.dumps(parent_es, ensure_ascii=False), encoding="utf-8")

    imported_rec: Any = {"source": "trim", "from": "parent", "authority": "trim", "files": {}, "at": "now", "verbatim": True}
    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=imported_rec, graph=Graph([], []))
    assert out.ok and cpa.calls == []
    saved = json.loads((ctx.clip_dir / "subs/entity_settle.json").read_text(encoding="utf-8"))
    assert saved["bindings"][0].get("attested_harmless") is True
    assert saved["bindings"][1].get("attested_harmless") is None
    assert "句2" in entity_settle.unsettled(ctx)


def test_reviewer_labels_locked_and_merged_doubt_pronoun_rewrite_promotes_keep_to_adopt(tmp_path: Path) -> None:
    """C-POST-4 / H-POST-4 / H-POST-5.4-5:
    1) A doubt locked by ctx.state.data['reviewer_labels'] (nested 'labels' list!) is excluded from challenges;
    2) A cue carrying BOTH a doubt (state=KEEP) and a pronoun challenge can fix homophone '他' -> '她' (never inserting a name!),
       promoting doubt state KEEP -> ADOPT and clearing both holds."""
    doubts = [
        {
            "id": "d_reviewer", "cue_id": 1, "abs_start_ms": 0, "abs_end_ms": 2800,
            "current": "小美刚在麦里说完", "final_text": "小美刚在麦里说完",
            "state": "KEEP", "confidence": "低", "affects_meaning": True,
            "readings": {"bcut": "小美刚在麦里说完"},
            "noun_questions": [{"text": "小美", "kind": "person", "affects_meaning": True}],
        },
        {
            "id": "d_merged", "cue_id": 2, "abs_start_ms": 2900, "abs_end_ms": 5800,
            "current": "他说安琪小马送了小费", "final_text": "他说安琪小马送了小费",
            "state": "KEEP", "confidence": "低", "affects_meaning": True,
            "readings": {"bcut": "他说安琪小马送了小费", "gemini": "她说安琦小马送了小费"},
            "noun_questions": [{"text": "安琪小马", "kind": "person", "affects_meaning": True, "candidates": ["安琦小马"]}],
            "vote_conflicts": [{"candidates": ["安琪小马", "安琦小马"], "phonetic": "same", "from_noun_question": True}],
            "vote_pending": False,
        },
    ]
    es = {
        "schema": entity_settle.SCHEMA, "version": entity_settle.RECORD_VERSION, "status": "settled",
        "objects": [
            {"id": "o_xiaomei", "class": "COLLAB", "group": "single", "gender": "F", "names": ["小美"], "basis": "clip", "evidence": []},
        ],
        "bindings": [{
            "id": "p001", "cue": 2, "ordinal": 1, "before": "他", "token": "他",
            "object": "o_xiaomei", "state": "open", "kept": "ambiguous",
            "changed": False, "affects_meaning": True, "sentence": "他说安琪小马送了小费",
        }],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    cpa = _ScriptedCpa([
        ("semantic-challenge-answer-r1", {
            "answers": [{
                "challenge_id": "ch001",
                "action": "rewrite",
                "rewritten_text": "她说安琪小马送了小费",
                "harmless_category": "",
                "explanation": "女嘉宾小美代词同音修正为她，过路打赏ID保持原听感。",
                "evidence": [],
            }]
        }),
        ("semantic-challenge-review-r1", {
            "reviews": [{
                "challenge_id": "ch001",
                "independent_reading": {
                    "referent_or_role": "女嘉宾小美念读打赏观众安琪小马",
                    "distinct_people_confusable": False,
                    "stance_changed": False,
                },
                "verdict": "approve",
                "critique": "仅将同音代词他改为她，保留口播音节且过路打赏ID不影响句意。",
            }]
        }),
    ])
    ctx = _make_ctx(
        tmp_path,
        [(0, 2800, "小美刚在麦里说完"), (2900, 5800, "他说安琪小马送了小费")],
        cpa,
        doubts=doubts,
        es_record=es,
    )
    ctx.state.data["reviewer_labels"] = {
        "source": "REVIEWER_LISTENED",
        "export_file": "x.tsv",
        "export_sha256": "00",
        "imported_at": "2026-12-16T00:00:00Z",
        "labels": [{
            "doubt_id": "d_reviewer",
            "abs_start_ms": 0,
            "abs_end_ms": 2800,
            "current": "小美刚在麦里说完",
            "text": "小美刚在麦里说完",
        }],
    }
    def _fake_es_settle2(ctx_arg: Any, texts: list[str], *a: Any, **kw: Any) -> Any:
        del ctx_arg, a, kw
        from types import SimpleNamespace
        new_rec = {
            **es,
            "bindings": [{
                "id": "p001", "cue": 2, "ordinal": 1, "before": "她", "token": "她",
                "object": "o_ajie", "also": ["o_xiaomei"], "state": "open", "kept": "ambiguous", "changed": False,
                "affects_meaning": True, "sentence": texts[1],
            }],
        }
        return SimpleNamespace(texts=texts, record=new_rec, cpa=[])

    orig_settle = entity_settle.settle
    entity_settle.settle = _fake_es_settle2  # type: ignore[assignment]
    try:
        out = semantic_challenge.settle_step3(
            ctx,
            StepOutcome(True, "ok", process=["实体定案待定（open）：句2…；影响意思，拦发布（ENTITY_UNSETTLED）"]),
            imported=None,
            graph=Graph([], []),
        )
    finally:
        entity_settle.settle = orig_settle  # type: ignore[assignment]
    assert out.ok
    assert '"cues": [\n      1\n    ]' not in cpa.calls[0][1]
    saved_doubts = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    d2 = next(d for d in saved_doubts if d["id"] == "d_merged")
    assert d2["state"] == "ADOPT" and d2["final_text"] == "她说安琪小马送了小费"
    assert not d2.get("vote_pending")
    assert entity_settle.unsettled(ctx) == ""
    assert not any("ENTITY_UNSETTLED" in ln for ln in out.process)


def test_late_clip_chat_and_sc_not_truncated_at_80_rows(tmp_path: Path) -> None:
    """A pronoun/handle challenge at minute 3:30 still sees late SCs and +/-45s danmaku even after 150 early '哈哈哈' rows."""
    chat = [{"t_s": float(i) * 0.4, "type": "danmaku", "text": f"早期弹幕{i}"} for i in range(150)]
    chat.append({"t_s": 208.5, "type": "danmaku", "text": "后半场关键线索：怀表配件"})
    chat.append({"t_s": 211.0, "type": "sc", "text": "SC：后半场醒目留言"})
    es = {
        "schema": entity_settle.SCHEMA,
        "version": entity_settle.RECORD_VERSION,
        "status": "settled",
        "objects": [{"id": "g1", "class": "ANON", "group": "group", "names": ["弹幕配件"], "basis": "none", "evidence": []}],
        "bindings": [{
            "id": "p001", "cue": 2, "ordinal": 1, "start": 0, "end": 1,
            "before": "它", "token": "它", "object": "g1",
            "state": "open", "kept": "group", "affects_meaning": True,
            "sentence": "它挂在腰上很好看",
        }],
        "changes": [], "questions": [], "calls": [],
    }
    cpa = _ScriptedCpa([
        ("semantic-challenge-answer-r1", {
            "answers": [{
                "challenge_id": "ch001",
                "action": "explain_harmless",
                "rewritten_text": "",
                "harmless_category": "inanimate_or_appositive",
                "explanation": "句 2 的它指后半场弹幕提到的怀表配件。",
                "evidence": [{"kind": "chat", "quote": "怀表配件"}],
            }]
        }),
        ("semantic-challenge-review-r1", {
            "reviews": [{
                "challenge_id": "ch001",
                "independent_reading": {
                    "referent_or_role": "怀表配件",
                    "distinct_people_confusable": False,
                    "stance_changed": False,
                },
                "verdict": "approve",
                "critique": "后半场弹幕明确提到怀表配件，无人物混淆。",
            }]
        }),
    ])
    ctx = _make_ctx(
        tmp_path,
        [(0, 2500, "开场问好"), (208000, 213000, "它挂在腰上很好看")],
        cpa,
        es_record=es,
        chat=chat,
    )
    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert out.ok
    assert "怀表配件" in cpa.calls[0][1]
    assert "SC：后半场醒目留言" in cpa.calls[0][1]
    assert entity_settle.unsettled(ctx) == ""


def test_carbon_high_ta_glyph_and_near_sound_noun_locks_rewrite_and_mixed_acoustic_kept_out(tmp_path: Path) -> None:
    """Carbon High adversarial regressions:
    1) TA <-> 他/她/它 is accepted by review_same_sound and stamped attested_harmless even after entity_settle re-masks to OPEN;
    2) A near-sound `from_noun_question` locks `allow_rewrite=False` (preventing text-only sound mutation);
    3) A single-run cue with an unrelated acoustic disagreement outside the noun slot is excluded from text-only clearing."""
    from src.autoslice.manual_lane import spelling_doubts
    assert spelling_doubts.review_same_sound("刚才他说得对", "刚才TA说得对")
    assert spelling_doubts.review_same_sound("刚才TA说得对", "刚才她说得对")
    assert not spelling_doubts.review_same_sound("刚才他说得对", "刚才阿杰说得对")

    doubts = [
        {
            "id": "d_near", "cue_id": 1, "abs_start_ms": 0, "abs_end_ms": 2500,
            "current": "读下来到了一趟安琪小马的小费", "final_text": "读下来到了一趟安琪小马的小费",
            "state": "ADOPT", "confidence": "低", "affects_meaning": True, "runs_same": 2,
            "readings": {"bcut": "毒下来到了一趟安琪小马的消费", "jianying": "读下来到了礼堂安琪小马的小费"},
            "noun_questions": [{"text": "来到了一趟安琪小马", "kind": "person", "affects_meaning": True, "candidates": ["来到了礼堂安琪小马"]}],
            "vote_conflicts": [{"candidates": ["来到了一趟安琪小马", "来到了礼堂安琪小马"], "phonetic": "near", "from_noun_question": True}],
            "vote_pending": True,
        },
        {
            "id": "d_mixed", "cue_id": 2, "abs_start_ms": 2600, "abs_end_ms": 5200,
            "current": "今天去买苹果，谢谢安琪小马", "final_text": "今天去买苹果，谢谢安琪小马",
            "state": "KEEP", "confidence": "低", "affects_meaning": True,
            "readings": {"bcut": "今天去买苹果，谢谢安琪小马", "jianying": "明天去卖梨子，谢谢安庆小马"},
            "noun_questions": [{"text": "安琪小马", "kind": "person", "affects_meaning": True, "candidates": ["安庆小马"]}],
        },
    ]
    cpa = _ScriptedCpa([
        ("semantic-challenge-answer-r1", {
            "answers": [{
                "challenge_id": "ch001",
                "action": "rewrite",
                "rewritten_text": "读下来到了礼堂安琪小马的小费",
                "harmless_category": "",
                "explanation": "试图在纯文本阶段改近音词。",
                "evidence": [],
            }]
        }),
        ("semantic-challenge-answer-r2", {
            "answers": [{
                "challenge_id": "ch001",
                "action": "explain_harmless",
                "rewritten_text": "",
                "harmless_category": "viewer_handle",
                "explanation": "过路打赏观众网名近音微差不影响致谢句意。",
                "evidence": [{"kind": "cue", "cue": 1, "quote": "读下"}],
            }]
        }),
        ("semantic-challenge-review-r2", {
            "reviews": [{
                "challenge_id": "ch001",
                "independent_reading": {
                    "referent_or_role": "过路打赏观众网名",
                    "distinct_people_confusable": False,
                    "stance_changed": False,
                },
                "verdict": "approve",
                "critique": "过路打赏ID近音不改原意，保持原字合理。",
            }]
        }),
    ])
    ctx = _make_ctx(tmp_path, [(0, 2500, "读下来到了一趟安琪小马的小费"), (2600, 5200, "今天去买苹果，谢谢安琪小马")], cpa, doubts=doubts)
    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=None, graph=Graph([], []))
    assert out.ok
    assert '"cues": [\n      2\n    ]' not in cpa.calls[0][1]
    saved = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    held_ids = [d["id"] for d in doubt_policy.holds(saved)]
    assert held_ids == ["d_mixed"]



def test_verbatim_inheritance_skips_settled_prefix_and_rejects_trimmed_out_quote(tmp_path: Path) -> None:
    """Carbon High Finding 4:
    1) If parent had two identical sentences where the first was `settled` and the second was `OPEN + attested`,
       dst_bindings must filter by `OPEN + affects_meaning` so the settled sentence never steals the OPEN sentence's stamp.
    2) If the disambiguating `evidence` quote was trimmed out of the child clip, inheritance is refused."""
    cpa = _ScriptedCpa([])
    parent_es = {
        "schema": entity_settle.SCHEMA, "version": entity_settle.RECORD_VERSION, "status": "settled",
        "objects": [{"id": "o_a", "class": "PERSON", "group": "M", "names": ["阿杰"], "basis": "graph"}],
        "bindings": [
            {"id": "p001", "cue": 1, "ordinal": 1, "before": "他", "token": "他", "object": "o_a",
             "state": "settled", "changed": False, "affects_meaning": False, "sentence": "他说得对"},
            {"id": "p002", "cue": 3, "ordinal": 1, "before": "他", "token": "他", "object": "o_a",
             "state": "open", "kept": "ambiguous", "changed": False, "affects_meaning": True,
             "sentence": "他说得对", "attested_harmless": True,
             "attestation": {"challenge_id": "ch001", "evidence": [{"kind": "cue", "cue": 2, "quote": "还在片里的前文"}]}},
            {"id": "p003", "cue": 4, "ordinal": 1, "before": "他", "token": "他", "object": "o_a",
             "state": "open", "kept": "ambiguous", "changed": False, "affects_meaning": True,
             "sentence": "他先走了", "attested_harmless": True,
             "attestation": {"challenge_id": "ch002", "evidence": [{"kind": "cue", "cue": 9, "quote": "已被剪掉的证据句"}]}},
        ],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    child_es = {
        "schema": entity_settle.SCHEMA, "version": entity_settle.RECORD_VERSION, "status": "settled",
        "objects": parent_es["objects"],
        "bindings": [
            {"id": "p001", "cue": 1, "ordinal": 1, "before": "他", "token": "他", "object": "o_a",
             "state": "settled", "changed": False, "affects_meaning": False, "sentence": "他说得对"},
            {"id": "p002", "cue": 3, "ordinal": 1, "before": "他", "token": "他", "object": "o_a",
             "state": "open", "kept": "ambiguous", "changed": False, "affects_meaning": True, "sentence": "他说得对"},
            {"id": "p003", "cue": 4, "ordinal": 1, "before": "他", "token": "他", "object": "o_a",
             "state": "open", "kept": "ambiguous", "changed": False, "affects_meaning": True, "sentence": "他先走了"},
        ],
        "changes": [], "questions": [], "calls": [], "error": "", "human": [],
    }
    ctx = _make_ctx(
        tmp_path,
        [(0, 1500, "他说得对"), (1600, 3000, "还在片里的前文"), (3100, 4500, "他说得对"), (4600, 6000, "他先走了")],
        cpa,
        es_record=child_es,
    )
    (ctx.clip_dir / "import").mkdir(exist_ok=True)
    (ctx.clip_dir / "import/entity_settle.json").write_text(json.dumps(parent_es, ensure_ascii=False), encoding="utf-8")
    imported_rec: Any = {"source": "trim", "from": "parent", "authority": "trim", "files": {}, "at": "now", "verbatim": True}
    out = semantic_challenge.settle_step3(ctx, StepOutcome(True, "ok"), imported=imported_rec, graph=Graph([], []))
    assert out.ok and cpa.calls == []
    saved = json.loads((ctx.clip_dir / "subs/entity_settle.json").read_text(encoding="utf-8"))
    assert saved["bindings"][0].get("attested_harmless") is None
    assert saved["bindings"][1].get("attested_harmless") is True
    assert saved["bindings"][2].get("attested_harmless") is None
