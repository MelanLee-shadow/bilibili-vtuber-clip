"""The channel's basic facts are read in one place by every step that judges her words (owner)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from src.autoslice.manual_lane import channel_facts, speaker_v8, spelling_evidence, title_understanding

TEXT = ("# 标题行\n\n- 身份：主播。\n- 封面形象规则：不加帽子。\n- 粉丝文化：观众叫某某。\n"
        "## 封面表情/角色映射\n- 默认表情：软萌。\n\n## 切片中积累的已审定特质\n- 形态：两种。 <!-- pf:pf-abc@r1 -->\n")


def test_the_title_reads_the_whole_file_without_the_cover_expression_section():
    basics = channel_facts.basics(TEXT)
    assert "默认表情" not in basics and "封面形象规则" in basics and "形态：两种。 <!-- pf:pf-abc@r1 -->" in basics
    assert title_understanding.persona_basics(TEXT) == basics


def test_a_reader_of_her_speech_gets_no_cover_rule_and_no_ledger_marker():
    spoken = channel_facts.spoken(TEXT)
    assert spoken.splitlines() == ["- 身份：主播。", "- 粉丝文化：观众叫某某。", "## 切片中积累的已审定特质", "- 形态：两种。"]
    assert channel_facts.fans(TEXT) == "粉丝文化：观众叫某某。" and channel_facts.fans("- 身份：主播。\n") == ""


def test_the_subtitle_agent_reads_the_same_file_as_the_title():
    block = channel_facts.for_subtitles()
    assert block.startswith(channel_facts.SUBTITLE_NOTE) and "不是语音证据" in block
    for line in channel_facts.spoken().splitlines():
        assert line in block and line.split(" <!--")[0] in title_understanding.persona_basics()


def test_review_sees_a_disputed_self_name_change_without_rewriting_it(tmp_path, monkeypatch):
    monkeypatch.setattr(channel_facts, "self_references", lambda: ("青禾", "阿禾"))
    ctx = SimpleNamespace(clip_dir=tmp_path)
    draft = {"action": "draft", "rows": [{"id": "d005", "final_text": "青禾又忘带书啦", "reason": "同场自述"}]}
    trace = {"events": [{"event": "cpa_result", "response": json.dumps(draft)}]}
    (tmp_path / "subs").mkdir()
    (tmp_path / "subs/agent-trace.json").write_text(json.dumps(trace))

    def review(word="轻禾", why="主播自称，听写只有一字相同", speaker=speaker_v8.HOST, **extra):
        row = {"id": "d005", "final_text": f"{word}又忘带书啦", "confidence": "低", "affects_meaning": False,
               "noun_questions": [{"kind": "person", "text": word.strip("「」"), "why": why}], **extra}
        original = json.dumps(row)
        cue = {"speaker": speaker, "text": row["final_text"], "start_s": 2.0, "end_s": 4.0}
        block = spelling_evidence.for_review(ctx, [row], {"d005": [1]}, [cue])
        assert json.dumps(row) == original
        return block

    block = review()
    assert '"初稿": "青禾"' in block and '"当前": "轻禾"' in block and "同场自述" in block
    assert review("阿禾") == review("「轻禾」") == review(why="这是同学的姓名，不是主播自称") == ""
    assert review(speaker=speaker_v8.GUEST_LABEL) == review(read_aloud=True) == review("青禾") == ""
    (tmp_path / "danmaku").mkdir()
    chat = tmp_path / "danmaku/lines.json"
    chat.write_text(json.dumps([{"t_s": 1, "type": "comment", "text": "轻禾又忘带书啦"}]))
    assert review() == ""
    chat.write_text(json.dumps([{"t_s": 5, "type": "comment", "text": "轻禾又忘带书啦"}]))
    assert review() == block
    (tmp_path / "subs/agent-vote.json").write_text(json.dumps({"runs": [{"status": "REFUSED", "tag": ""}]}))
    assert review() == ""


def test_the_core_attractions_are_the_metric_tier_section_up_to_the_next_heading():
    text = "# m\n\n> 说明\n\n## 优先级分层（硬序）\n\n- 第一层：撒娇\n- 第二层：普通\n\n## 七维量化表\n- 分\n"
    assert channel_facts.core_attractions(text) == "## 优先级分层（硬序）\n\n- 第一层：撒娇\n- 第二层：普通"
    assert channel_facts.core_attractions("## 优先级分层\n- 只有这层\n") == "## 优先级分层\n- 只有这层"
    real = channel_facts.core_attractions()
    assert "第一层" in real and "撒娇" in real and "百合" in real and "标题落点" in real and "## 七维量化表" not in real
