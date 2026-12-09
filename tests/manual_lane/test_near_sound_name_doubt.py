"""A near-sound spelling of a term the clip establishes is a spelling doubt on the ordinary step-3 path (行政 2010-06-08).

Witness (a clip of 2010-06-04): the clip writes 「幽默小轴」 and 「25时」 repeatedly; one sentence wrote 「幽默小丑」 and one
「25首」.  All three agent runs agree on every sentence, so the multi-run vote sees no disagreement and nothing raised
them.  Here the real step 3 (fake agent rows, no model, no network) must hold exactly those sentences for the listening
decision and must never change a word.  Synthetic texts only.
"""

from __future__ import annotations

import json
import re

import pytest

from agent_fakes import AgentCpa
from src.autoslice.manual_lane import (doubt_policy, entity_settle, name_match, near_sound_terms, noun_settle,
                                       playbook_step3 as pb, playbook_vote as vote, step3_subtitles, wide_held)
from src.autoslice.manual_lane.stage_package import current_doubts
from test_playbook_vote import _clip
from test_vote_regressions_1202 import row

WITNESS = ["大家好我们是幽默小轴", "今天要一起唱25时的歌", "那我们四个人能成为幽默小丑吗", "幽默小轴真的好开心",
           "对啊幽默小轴就是我们", "一起唱25首的歌就好了", "我最喜欢唱25时了", "今天的节目到这里"]
UNSEEN = ["稿试今天又迟到了", "你看稿试那个人好奇怪", "我觉得稿试最近很忙", "明天我们要去考试了", "今天的节目到这里"]


class _NamingCpa(AgentCpa):
    """The noun settlement's model call (entity-settle-noun) is answered the worst way for these sentences: each raised
    place IS the name the clip establishes (`names`: a piece of the masked sentence -> that name).  The model writes no
    spelling; with no SC, read-aloud record, screen text or search quote holding the name, code must not write it."""

    def __init__(self, names):
        super().__init__([])
        self.names = names

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None):
        result = super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort, remote_dir=remote_dir,
                             max_output_tokens=max_output_tokens)
        if call_id == "entity-settle-noun":
            rows = prompt_text.split("## 整片字幕", 1)[1]
            bindings = [{"id": m, "answer": "name", "why": "fake",
                         "name": next(v for k, v in self.names.items() if k in line)}
                        for line in rows.splitlines() for m in re.findall(r"〔(n\d{3})〕", line)]
            result["response_text"] = json.dumps({"bindings": bindings}, ensure_ascii=False)
        return result


def _step3(tmp_path, monkeypatch, texts, cpa=None):
    """The real step 3 over `texts` (three agent runs that all wrote exactly these sentences)."""
    ctx = _clip(tmp_path, monkeypatch, cpa or AgentCpa([]))
    rows = [row(i, t) for i, t in enumerate(texts, 1)]
    source = "\n".join(f"{i}\n00:00:{3 * (i - 1):02},000 --> 00:00:{3 * i - 1:02},000\n{t}\n" for i, t in enumerate(texts, 1))
    for name in ("bcut", "jianying"):
        (ctx.clip_dir / f"asr/{name}.srt").write_text(source, encoding="utf-8")

    def fake_execute(agent, finish=False):
        agent.trace["events"].append({"event": "cpa_result", "call_id": "fake-final"})
        agent.trace.update(status="COMPLETE", wall_seconds=0)
        return json.loads(json.dumps(rows))

    monkeypatch.setattr(pb._Agent, "execute", fake_execute)
    monkeypatch.setattr(step3_subtitles.game_sound, "settle", lambda *_args: None)
    monkeypatch.setattr(step3_subtitles.sound_events, "settle", lambda *_args: None)
    monkeypatch.setattr(step3_subtitles, "transcript_cut_mismatch", lambda *_args: None)
    result = step3_subtitles.step3_subtitles(ctx)
    assert result.ok, (result.reason, result.note)
    return ctx, json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))


def _held(doubts):
    return sorted(d["final_text"] for d in doubt_policy.audio_holds(doubts))


def _final(ctx):
    return (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


def test_the_witness_clip_holds_exactly_the_two_near_sound_sentences_and_rewrites_nothing(tmp_path, monkeypatch):
    ctx, doubts = _step3(tmp_path, monkeypatch, WITNESS)
    assert _held(doubts) == ["一起唱25首的歌就好了", "那我们四个人能成为幽默小丑吗"]
    by_text = {d["final_text"]: d for d in doubts}
    small = by_text["那我们四个人能成为幽默小丑吗"]
    assert small["vote_pending"] and small["vote_conflicts"] == [
        {"candidates": ["幽默小丑", "幽默小轴"], "repeated": "幽默小轴", "occurrences": 3, "phonetic": "near"}]
    assert "须复听裁决" in small["reasons"][-1] and {c["text"] for c in small["candidates"]} >= {"幽默小丑", "幽默小轴"}
    final = _final(ctx)
    assert "幽默小丑" in final and "25首" in final                  # the decision is the listening's, not code's
    # the consumer: step 9's wide listening takes the held doubts as its targets
    current, numbers = current_doubts(ctx)
    held = doubt_policy.audio_holds(current)
    assert len(held) == 2
    targets = wide_held.prepare(ctx, held, numbers)["targets"]
    assert sorted(t["id"] for t in targets) == sorted(d["id"] for d in held)


def test_an_unseen_pair_enters_the_same_path(tmp_path, monkeypatch):
    """Not used to design the repair: the differing syllable is the first one, the initials are g/k, the term is two
    characters with no digit run, and the sentence is not a table name's."""
    ctx, doubts = _step3(tmp_path, monkeypatch, UNSEEN)
    assert _held(doubts) == ["明天我们要去考试了"]
    assert "考试" in _final(ctx)


def test_a_table_term_established_by_the_table_alone_holds_its_near_sound_variant(tmp_path, monkeypatch):
    table = tmp_path / "proper_nouns.json"
    table.write_text(json.dumps([{"name": "幽默小轴", "aliases": [], "role": "CP", "canonical": "幽默小轴",
                                  "variants": [], "condition": "", "source": "test"}], ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(name_match, "PROPER_NOUNS", table)
    for fn in (name_match.table_rows, name_match.sound_key):
        fn.cache_clear()
    try:
        _ctx, doubts = _step3(tmp_path, monkeypatch, ["今天幽默小轴来了", "那我们四个人能成为幽默小丑吗", "今天的节目到这里"])
        assert _held(doubts) == ["那我们四个人能成为幽默小丑吗"]
        assert doubts[1]["vote_conflicts"][0]["occurrences"] == 1
    finally:
        for fn in (name_match.table_rows, name_match.sound_key):
            fn.cache_clear()


@pytest.mark.parametrize(("texts", "why"), [
    (["稿试今天又迟到了", "明天我们要去考试了", "今天的节目到这里"], "the clip never establishes the term"),
    (["幽默小轴来了", "幽默小轴好开心", "幽默小轴就是我们", "那是幽默小周吧", "今天的节目到这里"],
     "an exact-sound variant is name_consistency's, not a near-sound doubt"),
    (["李豆沙来了", "李豆沙好开心", "李豆沙就是我们", "那是李投沙吧", "今天的节目到这里"],
     "another near-sound spelling of the same off-table name is correct (REQUIREMENTS §6)"),
    (["大家好星汐来了", "星汐好开心", "星汐就是我们", "可能星期三不行", "今天的节目到这里"],
     "the variant is inside a longer ordinary word (星期三), not a spelling of the term"),
    (["小丑来了", "小丑好开心", "小丑就是我们", "幽默小轴出场", "今天的节目到这里"],
     "an ordinary word repeated establishes nothing against a name-like spelling"),
])
def test_controls_raise_nothing(tmp_path, monkeypatch, texts, why):
    ctx, doubts = _step3(tmp_path, monkeypatch, texts)
    assert _held(doubts) == [] and not any(d.get("vote_conflicts") for d in doubts), why
    assert not any(d.get("vote_pending") for d in doubts)


def test_the_listening_decision_can_keep_a_pun_and_the_words_stay(tmp_path, monkeypatch):
    ctx, doubts = _step3(tmp_path, monkeypatch, WITNESS)
    pun = next(d for d in doubts if d["final_text"] == "那我们四个人能成为幽默小丑吗")
    skipped: list[str] = []
    assert vote.review_decision_allowed(pun, pun["id"], "高", {pun["id"]}, skipped) and not skipped
    assert not pun["vote_pending"] and not doubt_policy.is_hold(pun)
    assert "幽默小丑" in _final(ctx)
    still = next(d for d in doubts if d["final_text"] == "一起唱25首的歌就好了")
    assert doubt_policy.is_hold(still)                               # a doubt nobody decided stays held


def test_a_sentence_reviewer_listened_to_is_a_witness_of_the_term_but_never_marked():
    texts = {1: "幽默小轴来了", 2: "幽默小轴好开心", 3: "那我们能成为幽默小丑吗", 4: "幽默小轴就是我们"}
    doubts = [{"id": f"d{i:03d}", "cue_id": i, "state": "KEEP", "current": t, "final_text": t, "candidates": [],
               **({"source": "REVIEWER_LISTENED"} if i == 3 else {})} for i, t in texts.items()]
    assert near_sound_terms.mark(doubts) == []
    assert not any(d.get("vote_conflicts") for d in doubts)
    marked = [dict(d) for d in doubts]
    marked[2].pop("source")
    assert [h.cue_id for h in near_sound_terms.mark(marked)] == [3]
    assert near_sound_terms.mark(marked)[0].cue_id == 3 and len(marked[2]["vote_conflicts"]) == 1   # not added twice


def test_scan_is_pure_and_names_the_term_the_variant_and_where():
    hits = near_sound_terms.scan({i: t for i, t in enumerate(WITNESS, 1)})
    assert [(h.cue_id, h.written, h.term, h.term_cues) for h in hits] == [(3, "幽默小丑", "幽默小轴", 3), (6, "25首", "25时", 2)]


def test_the_dry_run_lists_the_doubts_of_final_srt_files_without_any_call(tmp_path, capsys):
    import importlib.util
    from pathlib import Path

    path = tmp_path / "final.srt"
    path.write_text("\n".join(f"{i}\n00:00:{i:02},000 --> 00:00:{i:02},900\n{t}\n" for i, t in enumerate(WITNESS, 1)),
                    encoding="utf-8")
    spec = importlib.util.spec_from_file_location("near_sound_dry_run",
                                                  Path(__file__).resolve().parents[2] / "scripts/near_sound_name_doubts.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert script.main([str(path)]) == 0
    out = capsys.readouterr().out
    assert "2 doubt(s)" in out and "variant 「幽默小丑」" in out and "variant 「25首」" in out
    assert path.read_text(encoding="utf-8").count("幽默小丑") == 1          # nothing is written


def test_the_noun_settlement_asks_about_the_raised_places_and_cannot_overrule_the_listening(tmp_path, monkeypatch):
    """The near-sound spellings are noun questions too (noun_settle.collect: 维护者 2010-06-09, a vote's or a near-sound
    check's spellings take the same road as the pronouns).  Even a model that calls each place the clip's own name changes
    no word: the subtitles themselves are no source; a graph name that only sounds near (丑/轴) needs a second source in
    the clip (an SC, a record she reads aloud, the screen) and this clip has none; a search finds nothing.  The places stay
    open, and the held doubts stay for the listening."""
    cpa = _NamingCpa({"成为": "幽默小轴", "一起唱": "25时"})
    ctx, doubts = _step3(tmp_path, monkeypatch, WITNESS, cpa)
    assert cpa.calls.count("entity-settle-noun") == 1
    nouns = entity_settle.load(ctx.clip_dir)[noun_settle.KEY]
    assert nouns["status"] == "settled" and nouns["changes"] == []
    assert sorted((b["before"], b["state"], b["changed"], b["kept"]) for b in nouns["bindings"]) == [
        ("25首", "open", False, noun_settle.KEPT_LOOKUP), ("幽默小丑", "open", False, noun_settle.KEPT_SOUND)]
    assert _held(doubts) == ["一起唱25首的歌就好了", "那我们四个人能成为幽默小丑吗"]
    final = _final(ctx)
    assert "幽默小丑" in final and "25首" in final
