"""A mishearing settled in one sentence is settled, or raised, in every sentence that heard the same sound (行政 h1212).

Witness (频道主, a clip of): the agent wrote one sentence's mis-heard 「…的」 as a Latin word from the
text being read out and adopted the next sentence, which heard the same sound, as the recognisers wrote it. Here the
real step 3 (fake agent rows, no model, no network) must hold the sibling for the listening decision and must never
change a word. Synthetic texts only; no word of any witness is in the code.
"""

from __future__ import annotations

import json

import pytest

from src.autoslice.manual_lane import playbook_step3 as pb, sibling_misheard, step3_subtitles
from agent_fakes import AgentCpa
from test_near_sound_name_doubt import _held
from test_playbook_vote import _clip
from test_vote_regressions_1202 import row

# source cue 1: both recognisers heard 丁果的, the agent wrote the Latin name the text being read out holds
BCUT = ["不要吃丁果的", "就要吃就要吃丁果啦", "今天的节目到这里"]
JIANYING = ["牙不要吃丁果的", "就要吃就要吃丁果的", "今天的节目到这里"]
FINAL = ["不要吃Dingo", "就要吃，就要吃丁果啦", "今天的节目到这里"]


def _srt(texts):
    return "\n".join(f"{i}\n00:00:{3 * (i - 1):02},000 --> 00:00:{3 * i - 1:02},000\n{t}\n" for i, t in enumerate(texts, 1))


def _step3(tmp_path, monkeypatch, bcut, jianying, final, **extra):
    ctx = _clip(tmp_path, monkeypatch, AgentCpa([]))
    rows = [row(i, t, **extra.get(i, {})) for i, t in enumerate(final, 1)]
    (ctx.clip_dir / "asr/bcut.srt").write_text(_srt(bcut), encoding="utf-8")
    (ctx.clip_dir / "asr/jianying.srt").write_text(_srt(jianying), encoding="utf-8")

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


def _final(ctx):
    return (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


def test_the_sibling_that_heard_the_same_sound_is_held_for_listening_and_no_word_changes(tmp_path, monkeypatch):
    ctx, doubts = _step3(tmp_path, monkeypatch, BCUT, JIANYING, FINAL)
    assert _held(doubts) == ["就要吃，就要吃丁果啦"]
    sibling = doubts[1]
    assert sibling["vote_pending"] and sibling["vote_conflicts"] == [
        {"candidates": ["丁果啦", "Dingo"], "repeated": "丁果的", "phonetic": "near"}]
    assert "须复听裁决" in sibling["reasons"][-1] and "第1句" in sibling["reasons"][-1]
    assert not doubts[0].get("vote_pending")                            # the settled sentence itself is not doubted
    final = _final(ctx)
    assert "丁果啦" in final and "Dingo" in final                       # the decision is the listening's, not code's


@pytest.mark.parametrize(("final", "why"), [
    (["不要吃Dingo", "就要吃，就要吃Dingo啦", "今天的节目到这里"], "the sibling settled it the same way"),
    (["不要吃Dingo", "就要吃，就要吃布丁啦", "今天的节目到这里"], "the sibling was settled to another word, not adopted as heard"),
])
def test_a_sibling_settled_either_way_is_not_raised(tmp_path, monkeypatch, final, why):
    _ctx, doubts = _step3(tmp_path, monkeypatch, BCUT, JIANYING, final)
    assert not any(d.get("vote_conflicts") for d in doubts), why


def test_a_sentence_that_never_heard_the_sound_is_not_raised(tmp_path, monkeypatch):
    bcut = [BCUT[0], "就要吃就要吃布丁啦", BCUT[2]]
    jianying = [JIANYING[0], "就要吃就要吃布丁啦", JIANYING[2]]
    _ctx, doubts = _step3(tmp_path, monkeypatch, bcut, jianying, ["不要吃Dingo", "就要吃，就要吃布丁啦", FINAL[2]])
    assert not any(d.get("vote_conflicts") for d in doubts)


def test_a_replaced_function_word_proves_nothing(tmp_path, monkeypatch):
    bcut = ["他是的", "她也是的", "今天的节目到这里"]
    _ctx, doubts = _step3(tmp_path, monkeypatch, bcut, bcut, ["他是啊", "她也是的", "今天的节目到这里"])
    assert not any(d.get("vote_conflicts") for d in doubts)


def test_recognisers_that_disagree_at_the_place_settle_nothing(tmp_path, monkeypatch):
    jianying = ["不要吃盘子的", JIANYING[1], JIANYING[2]]
    _ctx, doubts = _step3(tmp_path, monkeypatch, BCUT, jianying, FINAL)
    assert not any(d.get("vote_conflicts") for d in doubts)


def _doubt(cue, bcut, jianying, final, state="ADOPT", **extra):
    return {"id": f"d{cue:03d}", "cue_id": cue, "state": state, "current": bcut, "final_text": final, "candidates": [],
            "readings": {"bcut": bcut, "jianying": jianying}, "dropped": False, **extra}


def _rows():
    return [_doubt(1, BCUT[0], JIANYING[0], FINAL[0]), _doubt(2, BCUT[1], JIANYING[1], FINAL[1]),
            _doubt(3, BCUT[2], JIANYING[2], FINAL[2], state="KEEP")]


def test_scan_is_pure_and_names_the_source_the_sibling_and_what_it_still_writes():
    rows = _rows()
    assert [(s.cue_id, s.heard, s.written) for s in sibling_misheard.settlements(rows)] == [(1, ("丁果的",), "Dingo")]
    assert [(h.cue_id, h.source, h.written, h.kept) for h in sibling_misheard.scan(rows)] == [(2, 1, "Dingo", "丁果啦")]
    assert rows == _rows()


def test_a_sentence_reviewer_listened_to_is_a_witness_but_never_marked():
    rows = _rows()
    rows[1]["source"] = "REVIEWER_LISTENED"
    assert sibling_misheard.mark(rows) == [] and not any(r.get("vote_conflicts") for r in rows)
    reviewer_source = _rows()
    reviewer_source[0]["source"] = "REVIEWER_LISTENED"
    assert [h.cue_id for h in sibling_misheard.mark(reviewer_source)] == [2]


def test_marking_twice_adds_the_conflict_once():
    rows = _rows()
    sibling_misheard.mark(rows)
    sibling_misheard.mark(rows)
    assert len(rows[1]["vote_conflicts"]) == 1 and len(rows[1]["reasons"]) == 1


def test_a_dropped_sentence_is_neither_source_nor_sibling():
    rows = _rows()
    rows[0].update(dropped=True, final_text="")
    assert sibling_misheard.scan(rows) == []
    rows = _rows()
    rows[1].update(dropped=True, final_text="")
    assert sibling_misheard.scan(rows) == []


def test_a_sibling_that_writes_a_table_name_is_not_raised(monkeypatch):
    rows = _rows()
    monkeypatch.setattr(sibling_misheard, "_table", lambda: {"丁果啦"})
    assert sibling_misheard.scan(rows) == []


def test_a_two_character_sound_in_another_place_of_speech_is_not_the_same_place():
    """The sound recurs but the word beside it does not (红布丁 / 没布丁了): two unrelated sentences."""
    rows = [_doubt(1, "那是红布丁", "那是红布丁", "那是红Bud", state="FIT_CONTEXT"),
            _doubt(2, "那没布丁了", "那没布丁了", "那没布丁了", state="KEEP")]
    assert [s.written for s in sibling_misheard.settlements(rows)] == ["Bud"]
    assert sibling_misheard.scan(rows) == []
    rows[1] = _doubt(2, "那是红布丁了", "那是红布丁了", "那是红布丁了", state="KEEP")
    assert [h.cue_id for h in sibling_misheard.scan(rows)] == [2]
    rows = [_doubt(1, "他说管人吃", "他说管人吃", "他说grc", state="FIT_CONTEXT"),
            _doubt(2, "这管人吃", "这管人吃", "这管人吃", state="KEEP")]
    assert [h.cue_id for h in sibling_misheard.scan(rows)] == [2]          # three characters recurring are place enough
