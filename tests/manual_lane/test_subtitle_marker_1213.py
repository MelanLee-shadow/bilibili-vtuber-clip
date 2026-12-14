"""Nothing internal or editorial reaches the audience as subtitle text (41 step: UNRESOLVED_BY_AUDIO, 「听不清」 as a note):
the audience check runs where the lane writes final.srt and again at the start of the package step, and a line that is only one
bracketed note (the brackets hold no words she said) is refused.  Her own spoken 「我听不清」 stays."""
from __future__ import annotations

import pytest
from fakes import FakeRemote, IdCpa, make_ctx
from test_fmr_calls import Recorder, _patch
from test_package_guards import FINAL, _clip

from src.autoslice.text.audience_text import assert_audience_text, assert_subtitle_cues
from src.autoslice.contract_rejection import ContractRejection
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.step3_doubts import decided_cues, write_subtitles

NOTES = ["（听不清）", "（含糊不清）", "（这里实在听不清）", "（嘟囔）", "（笑）", "(嘟囔)", "【含糊】", "（）", "（听不清）。", "（嘟囔）…"]
SPOKEN = ["我听不清", "我听不清你在说什么", "我听不清啊，你再说一遍", "她嘟囔了一句（笑）就走了", "（笑）哈哈哈", "[兔兔岛_睡觉]",
          "他说（不是这个）然后走了", "一（二）"]


@pytest.mark.parametrize("text", NOTES)
def test_a_line_that_is_one_bracketed_note_is_refused(text):
    with pytest.raises(ContractRejection) as err:
        assert_audience_text(text, surface="subtitle")
    assert err.value.reason_code.startswith("AUDIENCE_") and err.value.reason_code.endswith(":subtitle")


@pytest.mark.parametrize("text", SPOKEN)
def test_spoken_words_and_brackets_with_speech_around_them_pass(text):
    assert assert_audience_text(text, surface="subtitle") == text


def test_a_second_display_line_that_is_only_a_note_is_refused():
    with pytest.raises(ContractRejection):
        assert_audience_text("你好呀\n（嘟囔）", surface="subtitle")


def test_the_note_rule_is_for_subtitles_only():
    assert assert_audience_text("【李豆沙】", surface="title") == "【李豆沙】"


def test_the_leaked_recogniser_mark_stays_refused():
    with pytest.raises(ContractRejection):
        assert_audience_text("有小号连封机制（？）", surface="subtitle")


def test_the_file_door_names_the_cue_and_its_text():
    with pytest.raises(ContractRejection) as err:
        assert_subtitle_cues(["你好", "我听不清", "（含糊不清）"])
    assert "第 3 句" in err.value.detail and "（含糊不清）" in err.value.detail


def _cues(*texts):
    return [{"id": i, "start_s": 2.0 * i, "end_s": 2.0 * i + 1.5, "text": t} for i, t in enumerate(texts)]


def _rows(bcut, finals):
    return [{"id": f"c{c['id']}", "cue_id": c["id"], "current": c["text"], "final_text": t, "state": "ADOPT",
             "reason": "", "maintenance": {"maintained": False}} for c, t in zip(bcut, finals, strict=True)]


@pytest.mark.parametrize("note", ["（听不清）", "（含糊不清）", "（这里实在听不清）", "（嘟囔）"])
def test_the_final_write_refuses_a_note_and_leaves_no_final_srt(tmp_path, note):
    bcut = _cues("你好呀今天怎么样", "她小声说了一句")
    final = _rows(bcut, ["你好呀今天怎么样", note])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=IdCpa())
    with pytest.raises(ContractRejection) as err:
        write_subtitles(ctx, bcut, final, decided=decided_cues(bcut, final)[0])
    assert err.value.reason_code.startswith("AUDIENCE_") and note in err.value.detail
    assert not (ctx.clip_dir / "subs/final.srt").exists()


def test_the_final_write_keeps_her_spoken_words(tmp_path):
    bcut = _cues("你好呀今天怎么样", "我听不清你说什么")
    final = _rows(bcut, ["你好呀今天怎么样", "我听不清你说什么"])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=IdCpa())
    _, path, _ = write_subtitles(ctx, bcut, final, decided=decided_cues(bcut, final)[0])
    assert "我听不清你说什么" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("note", ["（听不清）", "（含糊不清）", "（这里实在听不清）", "（嘟囔）", "有小号连封机制（？）"])
def test_the_package_step_refuses_a_note_before_building_anything(tmp_path, monkeypatch, note):
    ctx = _clip(tmp_path, [*FINAL, (12.0, 14.0, note)], [(0.0, 2.0, "第一句"), (7.0, 9.0, "第二句")])
    rec = Recorder()
    _patch(monkeypatch, rec)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason.startswith("AUDIENCE_") and note in out.note
    assert rec.calls == [] and not (ctx.clip_dir / "pkg/final.mp4").exists()


def test_the_package_step_does_not_refuse_her_own_words(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, [*FINAL, (12.0, 14.0, "我听不清")], [(0.0, 2.0, "第一句"), (7.0, 9.0, "第二句")])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert not (out.reason or "").startswith("AUDIENCE_")
