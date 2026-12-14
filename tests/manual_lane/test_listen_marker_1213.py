"""The listening step's marks (（?） 【唱】) never reach the subtitle: one definition (text.listen_marks), taken out at every door
by which a listening reading becomes subtitle text, a word under （?） held as unsettled, and the exit check refusing what a new
door lets through.  One test per door: step 3 (ordinary rows, the agent's ready-made lines, a real variant-C run), step 9's
rewrites, an imported push (normalised and verbatim), the burn entry, and the exit (write, burn, package).  An empty bracket （）
is a viewer's own writing read aloud, not a mark: every door lets it through and the exit does not refuse it."""
from __future__ import annotations

import json
import re

import pytest
from fakes import FakeRemote, IdCpa, make_ctx

from src.autoslice.base.contract_rejection import ContractRejection
from src.autoslice.manual_lane import doubt_policy, listen_mark_entry
from src.autoslice.manual_lane.step3_doubts import decided_cues, write_subtitles
from src.autoslice.text import listen_marks as lm
from src.autoslice.text.audience_text import assert_audience_text, assert_subtitle_cues

UNSURE = ["（?）", "（？）", "(?)", "(？)", "（ ? ）", "( ？ )", "(？）"]
EMPTY = ["（）", "()", "（ ）", "( )"]      # not marks: what a viewer wrote in a danmaku or an SC and she read out as written
NOTES = ["【唱】", "【哼唱】", "【含糊】"]
MARKED = [f"有小号连封机制{m}" for m in (*UNSURE, *NOTES)] + ["【唱】我想和你", "有小号（？）连封机制。【哼唱】"]
VIEWERS = ["求解绑薯ki（）。求解绑。", "求解绑薯ki（）", "一个安全项，如何（）", "默肯定是礼墨吧（）", "似了会复活，好像kmx（）"]
KEPT = [*VIEWERS, *(f"晴{m}天" for m in EMPTY), "你是谁？", "有人没有（笑）", "（大声狂吠）汪汪汪汪！", "（不是kmx）", "我听不清", "[兔兔岛_睡觉]", "一（二）", "真的吗?"]


# ----- the one definition -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", MARKED)
def test_every_shape_of_mark_is_taken_out_with_its_brackets(text):
    assert lm.has(text) and not lm.has(lm.strip(text))
    assert not re.search(r"[（(]\s*[?？]\s*[）)]|【", lm.strip(text))


@pytest.mark.parametrize("text", KEPT)
def test_words_and_brackets_with_words_in_them_are_not_marks(text):
    assert not lm.has(text) and lm.strip(text) == text


def test_strip_closes_the_gap_a_mark_leaves():
    assert lm.strip("有小号（？） 连封") == "有小号 连封" and lm.strip("好（？）\n【唱】\n晴") == "好\n\n晴"
    assert lm.strip("求解绑薯ki（）。求解绑。") == "求解绑薯ki（）。求解绑。"


@pytest.mark.parametrize("text", [*UNSURE, *EMPTY])
def test_only_a_question_mark_in_the_brackets_is_an_unsettled_word(text):
    assert lm.has_unsure(f"晴{text}天") is (text in UNSURE) and lm.has(f"晴{text}天") is (text in UNSURE)


def test_the_policys_leak_pattern_is_the_same_definition():
    from src.autoslice.text.subtitle_acceptability_policy import load_policy

    assert lm.UNSURE in load_policy()["disclosure"]["developer_marker_patterns"]


def test_every_other_spelling_in_the_lane_is_built_from_it():
    from src.autoslice.manual_lane import listen_obs, playbook_evidence, score

    assert lm.UNSURE in score._LAUGH_RE.pattern and lm.NOTE in listen_obs._TAGS.pattern
    assert playbook_evidence.left_open({"status": "OK", "lines": [{"text": "晴（？）天"}]})
    assert not listen_obs.spoken({"lines": [{"text": "（？）"}, {"text": "【哼唱】"}]})


@pytest.mark.parametrize("text", [*MARKED, "你好（？）"])
def test_the_exit_never_refuses_a_stripped_line_for_a_mark(text):
    """The lock: whatever the entries make of a marked line, the exit has nothing left to refuse in it."""
    cleaned = lm.strip(text)
    assert assert_audience_text(cleaned, surface="subtitle") == cleaned or not cleaned


@pytest.mark.parametrize("text", [*(f"晴{m}天" for m in (*UNSURE, *NOTES))])
def test_the_exit_refuses_a_mark_anywhere_in_a_subtitle_line(text):
    with pytest.raises(ContractRejection) as err:
        assert_subtitle_cues(["你好", text])
    assert "第 2 句" in err.value.detail and err.value.reason_code.endswith(":subtitle")


@pytest.mark.parametrize("text", VIEWERS)
def test_the_exit_does_not_refuse_a_viewers_empty_bracket(text):
    assert assert_audience_text(text, surface="subtitle") == text
    assert_subtitle_cues(["你好", text])


def test_the_marks_are_the_subtitles_business_only():
    assert assert_audience_text("【李豆沙】 好（）", surface="title")


# ----- step 3: the rows and the lines written -----------------------------------------------------------------------
def _cues(*texts):
    return [{"id": i, "start_s": 2.0 * i, "end_s": 2.0 * i + 1.5, "text": t} for i, t in enumerate(texts)]


def _rows(bcut, finals, **extra):
    return [{"id": f"c{c['id']}", "cue_id": c["id"], "current": c["text"], "final_text": t, "state": "ADOPT", "reason": "",
             "confidence": "高", "affects_meaning": False, "maintenance": {"maintained": False}, "runs_same": 3, "runs_high": 3, **extra}
            for c, t in zip(bcut, finals, strict=True)]


def _write(tmp_path, texts, *, decided=None):
    bcut = _cues(*["你好呀今天怎么样"] * len(texts))
    final = _rows(bcut, texts)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=IdCpa())
    out = write_subtitles(ctx, bcut, final, decided=decided_cues(bcut, final)[0] if decided is None else decided)
    return ctx, final, out


def test_the_final_write_takes_the_marks_out_and_holds_only_the_unsettled_word(tmp_path):
    _ctx, final, (doubts_path, path, log) = _write(tmp_path, ["你好呀今天怎么样", "有小号连封机制（？）", "求解绑薯ki（）", "【唱】我想和你"])
    shown = path.read_text(encoding="utf-8")
    assert not re.search(r"（？）|【", shown) and "有小号连封机制" in shown and "求解绑薯ki（）" in shown
    assert [doubt_policy.is_hold(d) for d in final] == [False, True, False, False]
    held = json.loads(doubts_path.read_text(encoding="utf-8"))[1]
    assert held["final_text"] == "有小号连封机制" and held["listen_marked"] == "有小号连封机制" and "runs_same" not in held
    assert [(r["cue_id"], r["unsure"]) for r in log["listen_marks"]] == [(1, True), (3, False)]


def test_a_review_that_judges_the_held_word_settled_releases_it(tmp_path):
    _ctx, final, _ = _write(tmp_path, ["有小号连封机制（？）"])
    final[0].update(confidence="高", review_note="复审最终判断：上下文定得下")
    assert not doubt_policy.is_hold(final[0])


def test_a_line_that_was_only_a_mark_leaves_no_empty_cue(tmp_path):
    _ctx, final, (_d, path, _l) = _write(tmp_path, ["（？）"])
    assert "（" not in path.read_text(encoding="utf-8") and doubt_policy.is_hold(final[0])


def test_the_agents_ready_made_lines_are_cleaned_too(tmp_path):
    bcut = _cues("你好呀今天怎么样", "第二句话")
    final = _rows(bcut, ["你好呀今天怎么样", "第二句话"])
    lines = [{"id": 0, "start_s": 0.0, "end_s": 1.5, "text": "你好呀今天怎么样（？）"}, {"id": 1, "start_s": 2.0, "end_s": 3.5, "text": "第二句话（）"}]
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=IdCpa())
    _d, path, log = write_subtitles(ctx, bcut, final, decided=lines)
    shown = path.read_text(encoding="utf-8")
    assert "（？）" not in shown and "第二句话（）" in shown and log["listen_mark_lines"] == 1


def test_a_mark_inside_a_part_is_taken_out_of_the_part():
    rows = [{"id": "c0", "cue_id": 0, "final_text": "第一句第二句", "state": "ADOPT", "parts": [{"text": "第一句（？）"}, {"text": "第二句"}]}]
    assert listen_mark_entry.settle_doubts(rows)[0]["unsure"] and rows[0]["parts"][0]["text"] == "第一句"


@pytest.mark.usefixtures("legacy_linked_step3")
@pytest.mark.parametrize("mode", ["C", "B"])
def test_a_clip_whose_agent_writes_the_mark_ships_none_and_holds_the_line(tmp_path, monkeypatch, mode):
    """The real step 3 (B, and variant C: every batch adjudication ends in write_subtitles), only the network faked: the adjudication answers 有小号连封机制（？） and 求解绑薯ki（）, which a viewer wrote and stays as written."""
    from test_task36_name_consistency import StepCpa, final_text, run_clip

    monkeypatch.setenv("MANUAL_LANE_ADJUDICATE_MODE", mode)
    rows = ["今天也辛苦了", "有小号连封机制", "求解绑薯ki", "我们继续吧"]
    marked = {"d002": "有小号连封机制（？）", "d003": "求解绑薯ki（）"}
    change = {i: {"id": i, "state": "ADOPT", "final_text": t, "confidence": "高", "affects_meaning": False} for i, t in marked.items()}
    out, ctx, _cpa = run_clip(tmp_path, rows, StepCpa(names=[], review=[1, 2], change=change))
    text = final_text(ctx)
    assert "（？）" not in text and "有小号连封机制" in text and "求解绑薯ki（）" in text, (out.reason, out.note, text)
    doubts = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))
    assert {d["id"]: bool(d.get("listen_marked")) for d in doubts if d["id"] in marked} == {"d002": True, "d003": False}


@pytest.mark.parametrize("written, unsure", [("请给小猫系红绳（？）", True), ("【唱】请给小猫系红绳", False)])
def test_the_single_speaker_agent_path_ships_no_mark_either(tmp_path, monkeypatch, written, unsure):
    from agent_fakes import AgentCpa

    from src.autoslice.manual_lane import step3_subtitles as step

    cpa = AgentCpa([{"id": "d001", "state": "ADOPT", "final_text": written, "confidence": "高", "affects_meaning": False,
                     "reason": "听写"}], tools=[{"tool": "danmaku", "start": -10, "end": 10}])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa, danmaku_xml="<i/>".encode())
    ctx.session["participants"] = [["single test speaker"]]
    for name, text in [("bcut", "请给小猫系红绳"), ("jianying", "请给小猫系蓝绳")]:
        path = ctx.clip_dir / f"asr/{name}.srt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"1\n00:00:01,000 --> 00:00:03,000\n{text}\n")
    monkeypatch.setenv("MANUAL_LANE_ADJUDICATE_MODE", "C")
    out = step._step3_body(ctx)
    shown = (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    assert out.ok and "请给小猫系红绳" in shown and not lm.has(shown) and "（" not in shown, (out.reason, out.note, shown)
    row = json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8"))[0]
    assert bool(row.get("listen_marked")) is unsure and doubt_policy.is_hold(row) is unsure


# ----- step 9 ---------------------------------------------------------------------------------------------------------------
def _cue(text, speaker=None):
    return {"start_s": 0.0, "end_s": 1.0, "text": text, **({"speaker": speaker} if speaker else {})}


def test_a_review_rewrite_that_brings_in_an_unsure_mark_is_not_applied():
    skipped: list[str] = []
    out = listen_mark_entry.settle_edits({1: _cue("晴天（？）"), 2: _cue("别的话【唱】")}, [_cue("晴天"), _cue("别的话")], skipped)
    assert out == {} and len(skipped) == 1 and "晴天（？）" in skipped[0]


def test_a_review_rewrite_keeps_its_words_and_loses_a_corner_note():
    skipped: list[str] = []
    out = listen_mark_entry.settle_edits({1: _cue("新的话【唱】"), 2: _cue("别的话【唱】")}, [_cue("旧的话"), _cue("别的话")], skipped)
    assert out == {1: _cue("新的话")} and not skipped


def test_a_review_rewrite_with_a_viewers_empty_bracket_is_applied_as_written():
    skipped: list[str] = []
    edit = {1: _cue("求解绑薯ki（）")}
    assert listen_mark_entry.settle_edits(edit, [_cue("求解绑薯ki")], skipped) == edit and not skipped


def test_settle_review_is_the_one_door_for_review_rewrites(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import entity_lookup, entity_settle, knowledge_observe, settle_review, writing_canon

    monkeypatch.setattr(writing_canon, "settle_edits", lambda _c, e, *_a, **_k: e)
    monkeypatch.setattr(entity_settle, "settle_edits", lambda _c, e, *_a, **_k: e)
    monkeypatch.setattr(entity_lookup, "make", lambda _c: None)
    monkeypatch.setattr(knowledge_observe, "graph", lambda: None)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=IdCpa())
    changed = {"skipped": []}
    out = settle_review.settle_edits(ctx, {1: _cue("新的话【唱】"), 2: _cue("别的话（？）")}, [_cue("旧的话"), _cue("别的话")], changed)
    assert [c["text"] for c in out.values()] == ["新的话"] and len(changed["skipped"]) == 1


# ----- imports ----------------------------------------------------------------------------------------------------------------
def test_an_imported_push_loses_a_corner_note_and_is_refused_for_an_unsure_one():
    cues = [{"text": "求解绑薯ki【唱】"}, {"text": "第二句"}]
    assert listen_mark_entry.import_cues(cues, verbatim=False) == "" and cues[0]["text"] == "求解绑薯ki"
    assert "第 2 句" in listen_mark_entry.import_cues([{"text": "第一句"}, {"text": "第二句（？）"}], verbatim=False)
    assert "只有听音记号" in listen_mark_entry.import_cues([{"text": "【唱】"}], verbatim=False)


def test_a_verbatim_push_is_written_as_given_so_any_mark_refuses_it():
    assert "第 1 句" in listen_mark_entry.import_cues([{"text": "好【唱】"}], verbatim=True)
    assert "第 1 句" in listen_mark_entry.import_cues([{"text": "好（？）"}], verbatim=True)
    assert listen_mark_entry.import_cues([{"text": "好"}], verbatim=True) == ""


def test_a_viewers_empty_bracket_is_imported_as_written_verbatim_or_not(tmp_path):
    for verbatim in (True, False):
        ctx, out = _import(tmp_path / str(verbatim), "求解绑薯ki（）", verbatim=verbatim)
        assert out.ok, (verbatim, out.reason, out.note)
        assert "求解绑薯ki（）" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


def test_a_verbatim_push_carrying_an_empty_bracket_is_not_refused():
    cues = [{"text": "一个安全项，如何（）"}]
    assert listen_mark_entry.import_cues(cues, verbatim=True) == "" and cues == [{"text": "一个安全项，如何（）"}]


def _import(tmp_path, text, *, verbatim):
    from src.autoslice.manual_lane import step_import

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=IdCpa())
    base = ctx.clip_dir / step_import.IMPORT_DIR
    base.mkdir(parents=True, exist_ok=True)
    srt = f"1\n00:00:00,000 --> 00:00:01,500\n{text}\n"
    (base / "final.srt").write_text(srt, encoding="utf-8")
    rec = {"source": "owner", "from": "x", "verbatim": verbatim}
    return ctx, step_import._step3_import_verbatim(ctx, rec, __import__("src.autoslice.manual_lane.subtitle_track", fromlist=["x"]).parse_blocks(srt)) \
        if verbatim else step_import._step3_import(ctx, rec)


def test_the_import_door_refuses_a_marked_push_before_anything_is_written(tmp_path):
    for verbatim, text in ((True, "好的【唱】"), (False, "好的（？）")):
        ctx, out = _import(tmp_path / str(verbatim), text, verbatim=verbatim)
        assert not out.ok and out.reason == "IMPORT_LISTEN_MARK" and not (ctx.clip_dir / "subs/final.srt").exists()


# ----- the burn entry and the exit ----------------------------------------------------------------------------------------------
def test_the_burn_entry_refuses_a_marked_line_before_burning(tmp_path):
    from src.autoslice.manual_lane import step5_burn

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=IdCpa())
    speaker = ctx.clip_dir / "speaker/speaker.srt"
    speaker.parent.mkdir(parents=True, exist_ok=True)
    speaker.write_text("1\n00:00:00,000 --> 00:00:01,500\n[李豆沙] 好的【唱】\n", encoding="utf-8")
    out = step5_burn.step5_burn(ctx)
    assert not out.ok and out.reason == "AUDIENCE_LISTEN_MARK:subtitle"
