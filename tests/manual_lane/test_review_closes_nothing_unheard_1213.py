"""The whole-package review does not close an unheard doubt with high confidence (Fable h1213-context-decide 补记十七 §二.2;
h1213-review-gate).

Sentence 26 of 1587650 (final 「等我嚼完」): step 3 left it held with a guess (「都嚼完」); the sources heard it differently; the
whole-package review wrote 「按语境定为现稿」 with high confidence and no word change, and the doubt never reached the wide
window (62 runs, 52 such closings).  The rule: a held doubt that is not a pure spelling doubt is not closed with high confidence
by the review before the wide window has heard it, whether or not the review changed its words; neither the decision nor the
words are written, and the doubt goes on to the wide window, where the focused review may release it by context as before.

Every path that can turn a held doubt into a closed one without listening (the scan this lock stands for):
  stopped   stage_package._apply_doubt_decisions (the one writer of the review's decisions) -> playbook_vote.review_decision_allowed
  stopped   stage_package.apply_fixes review word changes -> playbook_vote.protect_review_edits (same predicate, same answer)
  stopped   the focused review before the wide window (review-held): the same apply_fixes, no audio ids yet
  stopped   an imported doubt table at step 9: the rows arrive held and go through the same two calls
  stopped   successor trim / revise (trim.carry): a held row is carried held (低, affects), `vote_pending` only as before
  open      a decision that stays low (also those that only judge "affects meaning" as no) and its word changes
  open      a low decision on a held doubt that two vendors already wrote as the chosen words (doubt_policy.is_hold, `agreeing_vendors`):
            that evidence was heard at step 3; the review adds none and its confidence stays low
  open      a pure spelling doubt (spelling_doubts.is_homophone): listening cannot tell it, it never waits for audio
  open      step_import._import_meaning: a text judgement of "affects meaning" on the low rows of a hand push, made at import,
            before step 9 and not by the review; the rows it leaves held are stopped at step 9
  open      name_consistency / noun_settle / gift_names: they write words or open entity questions, never a doubt's confidence
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from test_review_doubt_authority import _answer, _row, _runner
from test_wide_listen_level import _providers

from src.autoslice.manual_lane import doubt_policy as dp
from src.autoslice.manual_lane import playbook_vote as pv
from src.autoslice.manual_lane import step3_evidence as evidence
from src.autoslice.manual_lane.runner import run_clip

TEXT = "他说都嚼完"
SOUNDS = ("他说都嚼完", "他说等我嚼完", "他说冻脚啊")        # three readings that do not sound alike
FIX = {"subtitles": [{"cue_id": 1, "text": "他说等我嚼完"}]}


def _held(*, texts=SOUNDS, **extra) -> dict:
    """A doubt step 3 left held (低, affects the meaning), with readings that sound different; not a vote conflict."""
    row = {"id": "d035", "cue_id": 1, "state": "ADOPT", "final_text": TEXT, "current": TEXT, "confidence": "低",
           "affects_meaning": True, "source": "CPA",
           "candidates": [{"text": t, "source": "asr", "sources": ["asr"]} for t in texts], **extra}
    return row


def _decision(confidence="高", affects=False, did="d035") -> dict:
    return {"id": did, "confidence": confidence, "affects_meaning": affects, "reason": "按语境定"}


# ----- the one predicate ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("row", "confidence", "heard", "stopped"), [
    (_held(), "高", (), True),                                              # the sentence-26 case: no vote_pending mark
    (_held(vote_pending=True, vote_conflicts=[{"candidates": ["都嚼完", "冻脚啊"]}]), "高", (), True),
    (_held(), "高", ("d035",), False),                                       # heard: the focused review may release it
    (_held(), "低", (), False),                                              # a decision that stays low is not stopped
    (_held(texts=("他说都嚼完",)), "高", (), True),                          # one reading only is no spelling doubt (is_homophone needs two)
    (_held(texts=("他说看见他", "他说看见她"), final_text="他说看见他", current="他说看见他"), "高", (), False),   # same sound
    (_held(confidence="高", affects_meaning=False), "高", (), False),         # not held by step 3: nothing is pending
    (_held(affects_meaning=False), "高", (), False),                         # low and "does not affect the meaning": released
], ids=["pending", "vote-pending", "heard", "low-decision", "one-reading", "same-sound", "not-held", "no-meaning"])
def test_closes_unheard_is_held_not_pure_spelling_and_not_heard(row, confidence, heard, stopped):
    assert pv.closes_unheard(row, "d035", confidence, set(heard)) is stopped
    skipped: list[str] = []
    allowed = pv.review_decision_allowed(dict(row), "d035", confidence, set(heard), skipped)
    assert allowed is (not stopped) and bool(skipped) is stopped


def test_the_stopped_doubts_are_exactly_the_wide_window_targets():
    """One definition: what the review may not close unheard is what the wide window listens to (`audio_holds`)."""
    rows = [_held(id="d001"), _held(id="d002", confidence="高", affects_meaning=False),
            _held(id="d003", texts=("他说看见他", "他说看见她"), final_text="他说看见他"),
            _held(id="d004", vote_pending=True, vote_conflicts=[{"candidates": ["都嚼完", "冻脚啊"]}])]
    assert [d["id"] for d in dp.audio_holds(rows)] == [d["id"] for d in rows if pv.closes_unheard(d, d["id"], "高", set())]


# ----- the words go with the decision -----------------------------------------------------------------------------------
@pytest.mark.parametrize(("decisions", "heard", "kept"), [
    ([_decision("高")], (), False),                  # decision and words are one: neither is written
    ([_decision("低", True)], (), True),             # a decision that stays low: its word change is not stopped
    ([_decision("低", False)], (), True),
    ([], (), True),                                 # no decision at all: the doubt stays held anyway
    ([_decision("高")], ("d035",), True),            # heard
])
def test_the_review_words_of_a_closed_unheard_doubt_are_not_written(decisions, heard, kept):
    edited, skipped = {1: {"text": "他说等我嚼完"}}, []
    pv.protect_review_edits(edited, ([_held()], {"d035": [1]}), set(heard), skipped, decisions, set(heard))
    assert (edited == {1: {"text": "他说等我嚼完"}}) is kept
    assert bool(skipped) is (not kept) and (kept or "awaits wide-window listening" in skipped[0])


# ----- through the ordinary runner: the doubt goes to the wide window and is decided there ----------------------------------
def _pending(ctx, **extra):
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(_held(id="d493", **extra))
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def _run(tmp_path, monkeypatch, answers, *, fixes=None):
    ctx, steps, cpa, _, _ = _runner(tmp_path, monkeypatch, answers[0], text=TEXT)
    _pending(ctx)
    cpa.responses.extend(answers[1:])
    assert run_clip(ctx, steps).stopped_at is None
    return ctx, cpa


def test_a_high_confidence_close_with_no_word_change_goes_to_the_wide_window_first(tmp_path, monkeypatch):
    calls = _providers(monkeypatch)
    close = {**_decision("高"), "id": "d493"}
    ctx, cpa = _run(tmp_path, monkeypatch, [_answer([close]), _answer([close])])
    assert cpa.calls[:2] == ["review", "review-wide-held-1"]                    # not closed at the first answer
    wide = ctx.state.data["review"]["wide_held"]
    assert [t["id"] for t in wide["targets"]] == ["d493"] and calls              # held, and listened to
    assert not dp.is_hold(_row(ctx)) and _row(ctx)["confidence"] == "高"          # released by the focused review after hearing
    assert any("awaits wide-window listening" in s for s in ctx.state.data["review"].get("skipped", [])
               + [s for r in wide["rounds"] for s in r.get("skipped", [])] + [str(ctx.state.data["review"])])


def test_a_closing_with_words_writes_neither_before_the_wide_window_has_heard_it(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import wide_held

    _providers(monkeypatch)
    seen: list[tuple[str, dict]] = []
    real = wide_held.collect

    def collect(ctx, wide, held_ids, number):
        seen.append(((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"), _row(ctx)))
        return real(ctx, wide, held_ids, number)

    monkeypatch.setattr(wide_held, "collect", collect)
    close = {**_decision("高"), "id": "d493"}
    ctx, cpa = _run(tmp_path, monkeypatch, [_answer([close], fixes=FIX), _answer([close], fixes=FIX), _answer([close], fixes=FIX)])
    track, row = seen[0]                                        # what the wide window starts from: the review wrote nothing
    assert TEXT in track and "等我嚼完" not in track and (row["confidence"], row["affects_meaning"]) == ("低", True)
    assert (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8").count("等我嚼完") == 1   # written once, after hearing


def test_the_doubt_stays_held_when_no_round_hears_it_and_no_fallback_writes_it(tmp_path, monkeypatch):
    _providers(monkeypatch)
    monkeypatch.setattr(evidence, "_asr_window_pass", lambda *_a, **_kw: [])
    monkeypatch.setattr(evidence, "_listen_pass", lambda *_a, **_kw: [])
    close = {**_decision("高"), "id": "d493"}
    ctx, cpa = _run(tmp_path, monkeypatch, [_answer([close], fixes=FIX), _answer([close], fixes=FIX), _answer([close], fixes=FIX)])
    assert dp.is_hold(_row(ctx)) and len(ctx.state.data["review"]["wide_held"]["rounds"]) == 1
    assert "等我嚼完" not in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


def test_a_decision_that_stays_low_is_released_and_rewritten_as_before(tmp_path, monkeypatch):
    calls = _providers(monkeypatch)
    low = {**_decision("低", False), "id": "d493"}
    ctx, cpa = _run(tmp_path, monkeypatch, [_answer([low], fixes=FIX)])
    assert cpa.calls == ["review"] and not calls and "wide_held" not in ctx.state.data["review"]
    assert not dp.is_hold(_row(ctx)) and "等我嚼完" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


# ----- the scan: nobody else closes a doubt with the review's decision ------------------------------------------------------
def test_the_two_review_writers_are_each_called_from_one_place():
    root = Path(pv.__file__).parent
    sources = {p.name: p.read_text(encoding="utf-8") for p in root.glob("*.py")}
    callers = lambda name: sorted(f for f, s in sources.items() if re.search(rf"\b{name}\(", s) and f"def {name}" not in s)
    assert callers("review_decision_allowed") == ["stage_package.py"]
    assert callers("protect_review_edits") == ["stage_package.py"]
