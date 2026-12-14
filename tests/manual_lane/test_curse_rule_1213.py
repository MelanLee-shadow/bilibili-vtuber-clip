"""A heavy curse in the host's line is written only when no source objects by syllable count (h1213-curse-rule-v3; Fable ruling
h1213-nimade-consult/RULING.md v3 section 2; 维护者 on 986580 line 23).

The saved facts are in tests/fixtures/curse_rule_986580 (986580 around 3:25, the saved recogniser files, the six saved listening
answers, the three drafts, and four of the clip's lines that carry the host's softened form).

Every path that can put a heavy word into a host line goes through one predicate (`curse_rule.judge`), applied by one function
(`curse_rule.settle`) that is run where the lines are settled (the scan this lock stands for):
  covered   step 3 write (playbook merge / adjudication / import): the lines it writes are settled at step 4, after the speakers
  covered   step 4 joins and presence drops (st.write_track): run before the settle at the end of step 4
  covered   an import (step_import, trim_run): settled at step 4 of the clip it is imported into; an owner-decided import's own
            sentences are exempt (owner_numbers), the others are settled
  covered   the whole-package review and the focused review (stage_package.apply_fixes, _write_edits): settle at the end of
            apply_fixes, the review's decisions on the held doubt included (vote_pending is put back)
  covered   the seal (_finish): settle without a rewrite, a line it would change is held (nothing writes a host line between step 4
            and step 9 but the review, which settle follows at once)
  open      noun_recheck / name_consistency / noun_settle / gift_names: they rewrite a name inside a line, never add a heavy word
  open      step10_run: reads the sealed package, writes a copy for the uploader
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from src.autoslice.manual_lane import anomaly_sheet, curse_rule, doubt_policy, spelling_doubts, subtitle_track, syllable_count
from src.autoslice.manual_lane.curse_rule import Evidence, judge

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/curse_rule_986580"
HOST = "李豆沙"
SOFT_LINES = {"捏麻麻滴": 4, "捏麻麻的": 1}
# the 12 answers of gpt-6.3-astra on 986580 line 23 (h1213-nimade-astra-listen/raw/<level>/<window>-r<k>.json, the reply sentence)
ASTRA = {("narrow", "low"): ["你什么玩意", "你有毛病", "你有完没"], ("wide", "low"): ["你妈的", "你个娃日", "你个娃日"],
         ("narrow", "high"): ["你有毛病", "你?妈嘞", "你?玩意"], ("wide", "high"): ["你妈的", "你?妈的", "你?妈的！"]}


@pytest.fixture()
def clip(tmp_path: Path) -> Path:
    out = tmp_path / "clip"
    shutil.copytree(FIXTURE, out)
    return out


def _ok(**kw) -> Evidence:
    base = dict(readings={"bcut": "你妈呢", "jianying": "你妈了", "asr:mai": "你妈的", "asr:moss": "你妈的"},
                drafts=("你妈的！",) * 3, dedicated=("你妈的",) * 3, soft={})
    base.update(kw)
    return Evidence(**base)


def _judge(line="你妈的！", ev: Evidence | None = None, seat: str | None = "a-model", **kw):
    return judge(line, ev or _ok(), seat=seat, **kw)


# ----- the one syllable counter ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("text", "n"), [
    ("捏麻麻滴", 4), ("你妈的！", 3), ("你妈的啊", 3), ("你妈的呀！", 3), ("小猫儿", 2),            # fillers and the erhua are not counted
    ("你?妈嘞", 4), ("你（?）妈的", 3), ("娘麻痹（?）！", 3),                                     # a bare ? is a syllable, a bracketed mark none
    ("就要吃，就要吃panda", 8), ("kmx 22", 6), ("你好，我是 CP", 6),
])
def test_one_counter_counts_what_a_reading_says(text, n):
    assert syllable_count.count(text) == n


def test_a_mark_is_a_bare_question_or_a_doubt_bracket_not_the_full_width_sentence_mark():
    assert syllable_count.unsure("你?妈的") and syllable_count.unsure("你妈的（?）！")
    assert not syllable_count.unsure("这是撒娇吗？") and not syllable_count.unsure("你妈的！")


# ----- which words, as words ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["妈妈", "爸爸妈妈的", "不是你妈妈", "曹操", "我操作一下", "我草莓蛋糕", "妈妈的味道", "他说你好"])
def test_word_boundaries_are_not_heavy_curses(text):
    assert curse_rule.find(text) == []


@pytest.mark.parametrize(("text", "word"), [("你妈的！", "你妈的"), ("他妈的怎么回事", "他妈的"), ("妈的，不行", "妈的"), ("卧槽", "卧槽"),
                                           ("我操！", "我操"), ("你个傻逼", "傻逼"), ("妈逼的", "妈逼")])
def test_the_heavy_words_are_found_by_word(text, word):
    assert [m.word for m in curse_rule.find(text)] == [word]


def test_a_curse_in_a_danmaku_the_host_reads_aloud_is_not_the_hosts():
    ev = _ok(read_aloud=("(-3.2s) 你妈的 太好笑了",))
    assert _judge(ev=ev).kind is None


# ----- the predicate --------------------------------------------------------------------------------------------------------
def test_the_dedicated_listening_seat_is_empty_in_the_shipped_rules_so_nothing_is_written():
    from src.autoslice.manual_lane.lane_rules import rules

    assert rules("curse_rule")["listening_model"] is None
    assert curse_rule._settings()[0] is None
    v = judge("你妈的！", _ok(), seat=curse_rule._settings()[0])
    assert v.kind == "hold" and "专门听音还没有指定模型" in v.why


def test_with_a_seat_and_everyone_agreeing_it_is_written():
    assert _judge().kind == "write"


def test_no_dedicated_answers_means_nothing_is_written_even_with_a_seat():
    assert _judge(ev=_ok(dedicated=())).kind == "hold"
    assert _judge(ev=_ok(dedicated=("你妈的", "你妈的"))).kind == "hold"


def test_one_source_with_another_syllable_count_is_an_objection():
    v = _judge(ev=_ok(readings={"bcut": "你妈呢", "asr:moss": "念麻麻的"}))
    assert v.kind == "hold" and v.objections == ("asr:moss",) and v.counts["asr:moss"] == 4


def test_a_listening_answer_with_a_question_mark_is_an_objection_whatever_its_count():
    for text in ("你妈的（?）！", "你?妈的"):
        v = _judge(ev=_ok(readings={"audio:38m@AG0001": text}))
        assert v.kind == "hold" and "audio:38m@AG0001" in v.objections
    assert _judge(ev=_ok(readings={"bcut": "你妈的？"})).kind == "write"     # a question mark in an ordinary reading is punctuation


def test_a_dedicated_answer_with_a_mark_or_another_count_blocks():
    assert _judge(ev=_ok(dedicated=("你妈的", "你?妈的", "你妈的"))).kind == "hold"
    assert _judge(ev=_ok(dedicated=("你妈的", "你个娃日", "你妈的"))).kind == "hold"


def test_a_trailing_filler_is_not_an_objection():
    assert _judge(ev=_ok(readings={"bcut": "你妈的啊", "jianying": "你妈的呀", "asr:mai": "你妈的儿"})).kind == "write"


def test_the_drafts_must_all_have_written_the_word():
    assert _judge(ev=_ok(drafts=("你妈的！", "你妈的！", "捏麻麻滴！"))).kind == "hold"
    assert _judge(ev=_ok(drafts=("你妈的！", "你妈的！"))).kind == "hold"           # a run failed: not three
    assert _judge(ev=_ok(drafts=())).kind == "hold"


def test_a_draft_does_not_hear_audio_so_its_syllable_count_is_no_reading():
    """Only a draft has 4 syllables and every source that heard the audio has 3: the softened form needs a reading that
    matches it, the drafts are not readings."""
    ev = _ok(drafts=("你妈的！", "你妈的！", "捏麻麻滴！"), soft=SOFT_LINES)
    v = _judge(ev=ev)
    assert v.kind == "hold" and "没有可写的软化说法" in v.why


def test_a_softened_form_needs_two_other_lines_and_one_reading_with_its_count():
    heard_four = _ok(readings={"bcut": "你妈呢", "asr:moss": "念麻麻的"}, soft=SOFT_LINES)
    v = _judge(ev=heard_four)
    assert (v.kind, v.form) == ("soften", "捏麻麻滴")
    assert _judge(ev=_ok(readings=heard_four.readings, soft={"捏麻麻滴": 1})).kind == "hold"               # one other line is not enough
    assert _judge(ev=_ok(readings={"bcut": "你妈呢", "asr:moss": "你妈的"}, soft=SOFT_LINES, dedicated=())).kind == "hold"   # nobody heard four
    assert _judge("他妈的！", _ok(readings={"asr:moss": "他妈的你"}, soft=SOFT_LINES)).kind == "hold"       # no softened form for this curse


def test_a_softened_form_is_matched_whichever_way_it_is_spelled():
    v = _judge(ev=_ok(readings={"asr:moss": "念麻麻的"}, soft={"捏麻麻滴": 0, "捏麻麻的": 3}))
    assert (v.kind, v.form) == ("soften", "捏麻麻的")


def test_a_curse_inside_a_longer_line_is_held_for_a_person():
    v = _judge("我跟你说，你妈的！别闹了", _ok())
    assert v.kind == "hold" and "更长的一句" in v.why


def test_a_line_that_is_the_word_with_punctuation_and_fillers_is_whole():
    for line in ("你妈的", "你妈的！", "啊，你妈的……", "你妈的啊！"):
        assert _judge(line).kind == "write"


def test_no_heavy_word_is_no_case():
    assert _judge("宝宝你骂人像撒娇").kind is None


# ----- the saved facts of 986580 line 23 ------------------------------------------------------------------------------------
def test_the_saved_readings_of_986580_line_23_are_what_the_ruling_reads(clip):
    (item,) = curse_rule.plan(clip, start_ms=0, host=HOST)
    assert item.n == 6 and item.before == "你妈的！" and item.doubt == "d048"
    r = {s: (t, syllable_count.count(t)) for s, t in item.readings.items() if not s.startswith("audio:")}
    assert r == {"bcut": ("你妈呢", 3), "jianying": ("你妈了", 3), "asr:mai": ("你妈的", 3), "asr:moss": ("念麻麻的", 4)}
    assert item.drafts == ("宝宝你骂人像撒娇\n捏麻麻滴！", "宝宝你骂人像撒娇\n你妈的！", "宝宝你骂人像撒娇\n你妈的！")
    heard = {s: syllable_count.count(t) for s, t in item.readings.items() if s.startswith("audio:")}
    assert set(heard.values()) == {3} and len(heard) == 6                      # the six saved Hydrogen Low answers all say three
    assert {s for s, t in item.readings.items() if s.startswith("audio:") and syllable_count.unsure(t)} == {
        "audio:38m@AG0024", "audio:38m@AGB0022"}                               # two of them carry a doubt mark
    assert (item.verdict.kind, item.after) == ("soften", "捏麻麻滴！")
    assert item.verdict.objections == ("asr:moss", "audio:38m@AG0024", "audio:38m@AGB0022")


def test_the_saved_astra_answers_never_let_the_curse_through_in_any_window_and_level(clip):
    """The 12 saved answers of the strongest listener tried, fed in as the dedicated listening (three per window and level)
    with every other condition met: the curse is not written in any of the four combinations."""
    (item,) = curse_rule.plan(clip, start_ms=0, host=HOST)
    others = {s: "你妈的" for s in item.readings}                            # the others agree, to isolate the dedicated listening
    for key, answers in ASTRA.items():
        assert len(answers) == 3
        ev = Evidence(others, ("你妈的！",) * 3, tuple(answers), (), {})
        assert judge("你妈的！", ev, seat="gpt-6.3-astra").kind != "write", key


# ----- settle: one function, run where the lines are settled ------------------------------------------------------------------
def _doubt(clip: Path, did: str = "d048") -> dict:
    return next(d for d in json.loads((clip / "subs/doubts.json").read_text(encoding="utf-8")) if d["id"] == did)


def test_settle_writes_the_softened_line_and_lists_it(clip):
    items = curse_rule.settle(clip, start_ms=0, host=HOST)
    assert [(i.n, i.verdict.kind) for i in items] == [(6, "soften")]
    assert subtitle_track.read_track(clip)[5]["text"] == "捏麻麻滴！"
    assert _doubt(clip)["final_text"] == "宝宝你骂人像撒娇\n捏麻麻滴！"
    assert not doubt_policy.is_hold(_doubt(clip))                               # softened, not held
    text = curse_rule.anomaly_text(clip)
    assert "改前「你妈的！」改后「捏麻麻滴！」" in text and "念麻麻的」4" in text


def test_settle_twice_changes_nothing_the_second_time(clip):
    curse_rule.settle(clip, start_ms=0, host=HOST)
    snapshot = {p.name: p.read_bytes() for p in (clip / "subs").iterdir()}
    curse_rule.settle(clip, start_ms=0, host=HOST)
    assert {p.name: p.read_bytes() for p in (clip / "subs").iterdir()} == snapshot
    assert "改后「捏麻麻滴！」" in curse_rule.anomaly_text(clip)               # the listing outlives the rewrite


def test_a_later_writer_that_writes_the_curse_back_is_caught_again(clip):
    curse_rule.settle(clip, start_ms=0, host=HOST)
    track = subtitle_track.read_track(clip)
    track[5]["text"] = "你妈的！"                                                # the whole-package review writes it back
    subtitle_track.write_track(clip, track, speakers=False)
    curse_rule.settle(clip, start_ms=0, host=HOST)
    assert subtitle_track.read_track(clip)[5]["text"] == "捏麻麻滴！"
    assert len(json.loads((clip / curse_rule.RECORD).read_text(encoding="utf-8"))["lines"]) == 1


def test_without_a_rewrite_the_line_is_held_through_the_ordinary_hold_and_the_review_cannot_close_it(clip):
    curse_rule.settle(clip, start_ms=0, host=HOST, rewrite=False)
    row = _doubt(clip)
    assert subtitle_track.read_track(clip)[5]["text"] == "你妈的！"
    assert doubt_policy.is_hold(row) and doubt_policy.needs_listening(row) and spelling_doubts.vote_needs_audio(row)
    assert "state" in row and row["state"] == "FIT_CONTEXT"                      # no new state
    row["confidence"], row["affects_meaning"], row["vote_pending"] = "高", False, False     # the review closes it with high confidence
    path = clip / "subs/doubts.json"
    rows = [row]
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    curse_rule.settle(clip, start_ms=0, host=HOST, rewrite=False)
    assert doubt_policy.is_hold(_doubt(clip))                                    # the rule put the hold back
    curse_rule.settle(clip, start_ms=0, host=HOST, rewrite=False)
    row = _doubt(clip)
    assert (len(row["vote_conflicts"]), len(row["reasons"])) == (1, 1)           # and once only


def test_a_heavy_line_with_no_doubt_row_gets_one_and_is_held(clip):
    path = clip / "subs/doubts.json"
    path.write_text("[]", encoding="utf-8")
    items = curse_rule.settle(clip, start_ms=0, host=HOST)
    row = _doubt(clip, "cr006")
    assert items[0].verdict.kind == "hold" and doubt_policy.is_hold(row) and row["source"] == "CURSE_RULE"


def test_the_hold_is_released_when_the_evidence_later_passes(clip, monkeypatch):
    curse_rule.settle(clip, start_ms=0, host=HOST, rewrite=False)
    assert doubt_policy.is_hold(_doubt(clip))
    (clip / "listen/curse_listen.json").write_text(json.dumps({"d048": ["你妈的"] * 3}), encoding="utf-8")
    monkeypatch.setattr(curse_rule, "_settings", lambda: ("a-model", 3, 2, 3))
    # moss now agrees, the doubt marks go, the curse stays as written and is listed for a person
    moss = clip / "witness/moss.json"
    doc = json.loads(moss.read_text(encoding="utf-8"))
    for seg in doc["segments"]:
        seg["text"] = seg["text"].replace("念麻麻的", "你妈的")
    moss.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    listen = clip / "listen/readings.json"
    recs = json.loads(listen.read_text(encoding="utf-8"))
    for rec in recs:
        for ln in rec["lines"]:
            ln["text"] = ln["text"].replace("（?）", "").replace("娘麻痹", "你妈的")
    listen.write_text(json.dumps(recs, ensure_ascii=False), encoding="utf-8")
    trace = clip / "subs/agent-trace.json"
    t = json.loads(trace.read_text(encoding="utf-8"))
    t["final_rows"][0]["final_text"] = "宝宝你骂人像撒娇\n你妈的！"
    trace.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
    items = curse_rule.settle(clip, start_ms=0, host=HOST, rewrite=False)
    assert [i.verdict.kind for i in items] == ["write"]
    assert not doubt_policy.is_hold(_doubt(clip)) and "curse_rule" not in _doubt(clip)
    assert "按规则放行" in curse_rule.anomaly_text(clip)


def test_the_owners_own_sentences_are_not_touched(clip):
    for exempt in (None, frozenset({6})):
        assert curse_rule.settle(clip, start_ms=0, host=HOST, exempt=exempt) == []
        assert subtitle_track.read_track(clip)[5]["text"] == "你妈的！"
        assert not (clip / curse_rule.RECORD).exists()


def test_a_guest_line_is_not_the_hosts(clip):
    track = subtitle_track.read_track(clip)
    for cue in track:
        cue["speaker"] = HOST if cue["text"] != "你妈的！" else "嘉宾"
    subtitle_track.write_track(clip, track, speakers=True)
    assert curse_rule.plan(clip, start_ms=0, host=HOST) == []


def test_reading_the_four_recognisers_changes_no_other_doubt_row(clip):
    rows = json.loads((clip / "subs/doubts.json").read_text(encoding="utf-8"))
    other = {"id": "d049", "cue_id": 49, "current": "这是撒娇吗", "abs_start_ms": 206730, "abs_end_ms": 207600, "state": "KEEP",
             "final_text": "这是撒娇吗", "confidence": "高", "readings": {"bcut": "这是撒娇吗"}}
    (clip / "subs/doubts.json").write_text(json.dumps([*rows, other], ensure_ascii=False), encoding="utf-8")
    curse_rule.settle(clip, start_ms=0, host=HOST, rewrite=False)
    assert _doubt(clip, "d049") == other


def test_a_clip_with_no_heavy_line_is_not_read_at_all(clip, tmp_path):
    track = subtitle_track.read_track(clip)
    track[5]["text"] = "你好呀"
    subtitle_track.write_track(clip, track, speakers=False)
    for name in ("asr", "witness", "listen"):
        shutil.rmtree(clip / name)
    (clip / "subs/doubts.json").unlink()
    assert curse_rule.settle(clip, start_ms=0, host=HOST) == []


def test_the_anomaly_page_carries_one_section_whoever_wrote_it_last(clip):
    (clip / "pkg").mkdir()
    page = clip / "pkg/ANOMALY.md"
    page.write_text("# 全片异常面\n\n没有。\n", encoding="utf-8")
    curse_rule.settle(clip, start_ms=0, host=HOST)
    curse_rule.settle(clip, start_ms=0, host=HOST)
    assert page.read_text(encoding="utf-8").count("### 重脏话") == 1 and "没有。" in page.read_text(encoding="utf-8")
    page.unlink()
    (clip / "pkg").mkdir(exist_ok=True)
    body = anomaly_sheet.review_section(clip, linked=False)          # the review's materials and the page are written by this one
    assert body.count("### 重脏话") == 1 and page.read_text(encoding="utf-8").count("### 重脏话") == 1


# ----- where it is run ---------------------------------------------------------------------------------------------------------
LANE = Path(__file__).resolve().parents[2] / "src/autoslice/manual_lane"


def test_the_rule_is_settled_after_the_speakers_and_again_before_the_seal():
    package = (LANE / "stage_package.py").read_text(encoding="utf-8")
    speaker = (LANE / "step4_speaker.py").read_text(encoding="utf-8")
    assert speaker.count("curse_rule.settle_ctx(ctx, rewrite=True)") == 1
    assert package.count("curse_rule.settle_ctx(ctx, rewrite=True)") == 1        # apply_fixes: the review's words and decisions
    assert package.count("curse_rule.settle_ctx(ctx, rewrite=False)") == 1      # the seal
    body = package.split("def apply_fixes", 1)[1].split("\ndef ", 1)[0]
    assert "curse_rule.settle_ctx" in body and body.index("curse_rule.settle_ctx") > body.index("_apply_doubt_decisions")


def test_the_words_are_the_profiles_and_the_code_names_none():
    assert not re.search(r"你妈的|捏麻麻", (LANE / "curse_rule.py").read_text(encoding="utf-8").split('"""', 2)[2])
    from src.autoslice.manual_lane import channel

    data = channel.heavy_curse()
    assert {"你妈的", "他妈的", "妈的", "卧槽", "我操", "我草", "傻逼", "妈逼"} == {w["word"] for w in data["words"]}
    assert data["softened"] == [{"curse": "你妈的", "forms": ["捏麻麻滴", "捏麻麻的"]}]


# ----- through the ordinary runner: step 9 -----------------------------------------------------------------------------------
def _through_step9(tmp_path, monkeypatch, *, text="你妈的！", decisions=(), fixes=None):
    from test_review_doubt_authority import _answer, _row, _runner

    from src.autoslice.manual_lane import stage_package as sp
    from src.autoslice.manual_lane.runner import run_clip

    monkeypatch.setattr(sp, "_finish_or_wide", lambda ctx, record, process: sp._finish(ctx, cpa=record["cpa"], process=process))
    ctx, steps, _cpa, _counts, fmr = _runner(tmp_path, monkeypatch, _answer(list(decisions), fixes=fixes), text=text)
    path = ctx.clip_dir / "subs/doubts.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0].update(confidence="高", affects_meaning=False)          # step 3 wrote the curse as settled (three drafts, 2:1)
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    assert run_clip(ctx, steps).stopped_at is None
    return ctx, _row(ctx), fmr


def test_the_review_cannot_close_a_heavy_curse_the_rule_holds(tmp_path, monkeypatch):
    """The whole-package review decides the held curse with high confidence: the rule puts the hold back, the clip is not sealed."""
    decision = {"id": "d493", "confidence": "高", "affects_meaning": False, "reason": "按语境定为现稿"}
    ctx, row, fmr = _through_step9(tmp_path, monkeypatch, decisions=[decision])
    assert doubt_policy.is_hold(row) and row["curse_rule"]
    assert (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8").count("你妈的！") == 1
    assert "seal" not in fmr and "attest" not in fmr                       # held: finished, not sealed
    assert json.loads((ctx.clip_dir / curse_rule.RECORD).read_text(encoding="utf-8"))["lines"][0]["kind"] == "hold"


def test_a_review_that_writes_the_curse_into_a_line_is_held_too(tmp_path, monkeypatch):
    ctx, row, fmr = _through_step9(tmp_path, monkeypatch, text="木舟等雨停", fixes={"subtitles": [{"cue_id": 1, "text": "他妈的！"}]})
    assert "他妈的！" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert doubt_policy.is_hold(row) and "seal" not in fmr


def test_a_clip_without_a_heavy_line_is_untouched_by_step_9(tmp_path, monkeypatch):
    ctx, row, fmr = _through_step9(tmp_path, monkeypatch, text="木舟等雨停")
    assert not doubt_policy.is_hold(row) and "curse_rule" not in row and not (ctx.clip_dir / curse_rule.RECORD).exists()


def test_a_sentence_the_owner_decided_himself_is_exempt_through_the_runner(tmp_path, monkeypatch):
    """`settle_ctx` leaves the owner's own sentences alone (an import decided by him; one that cannot tell which he edited: all)."""
    from test_review_doubt_authority import _runner

    ctx, _steps, _cpa, _counts, _fmr = _runner(tmp_path, monkeypatch, "{}", text="你妈的！")
    assert [i.verdict.kind for i in curse_rule.settle_ctx(ctx, rewrite=False)] == ["hold"]          # not his: held
    ctx.state.data["imported"] = {"decided_by": "owner"}                                           # his, and no list of what he edited
    assert curse_rule.settle_ctx(ctx, rewrite=False) == []
    assert "curse_rule" not in _doubt(ctx.clip_dir, "d493")                                         # and the rule's earlier mark is taken back
