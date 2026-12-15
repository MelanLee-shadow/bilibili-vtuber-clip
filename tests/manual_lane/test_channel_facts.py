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


def test_disputed_self_names_route_homophones_to_spelling_review_and_near_sounds_to_wide_audio(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import context_hotwords, doubt_policy, step3_text_classes

    monkeypatch.setattr(channel_facts, "self_references", lambda: ("星鸦铃", "星鸦", "青禾", "阿禾"))
    monkeypatch.setattr(step3_text_classes, "spelling_rows", lambda: [{"canonical": "青禾", "variants": ["青禾"], "condition": "", "source": "test"}])
    monkeypatch.setattr(context_hotwords, "_channel_hotword_sets", lambda _root: (set(), frozenset()))
    ctx = SimpleNamespace(clip_dir=tmp_path, session={"participants": [["星鸦铃"]]}, state=SimpleNamespace(data={"clip": {"start_ms": 0}}))
    (tmp_path / "subs").mkdir()
    hw = context_hotwords.dynamic_mai_hotwords(ctx)
    assert "星鸦铃" in hw and "星鸦" in hw

    draft = {"action": "draft", "rows": [{"id": "d005", "final_text": "青禾又忘带书啦", "reason": "同场自述"}]}
    (tmp_path / "subs/agent-trace.json").write_text(json.dumps({"events": [{"event": "cpa_result", "response": json.dumps(draft)}]}))

    def check_mark(word="轻禾", why="听写只有一字相同", speaker=speaker_v8.HOST, questions=True, **extra):
        nq = [{"kind": "person", "text": word.strip("「」"), "why": why}] if questions else []
        row = {"id": "d005", "cue_id": 1, "final_text": f"{word}又忘带书啦", "confidence": "低", "affects_meaning": False,
               "end_s": 4.0, "speaker": speaker, "noun_questions": nq, **extra}
        before_text = row["final_text"]
        hits = channel_facts.mark_self_references(ctx, [row])
        assert row["final_text"] == before_text
        cue = {"speaker": speaker, "text": row["final_text"], "start_s": 2.0, "end_s": 4.0}
        return row, hits, spelling_evidence.for_review(ctx, [row], {"d005": [1]}, [cue])

    hom_row, hom_hits, block = check_mark("轻禾", questions=False)
    assert hom_hits == [("d005", "轻禾", "青禾")]
    assert not doubt_policy.is_hold(hom_row) and "青禾" in block and '"d005"' in block

    (tmp_path / "subs/agent-trace.json").write_text(json.dumps({"events": []}))
    near_row, near_hits, near_block = check_mark("香鸦", why="第一音节的韵母有分歧，写法表未登记")
    assert near_hits == [("d005", "香鸦", "星鸦")]
    assert near_row.get("vote_pending") is True and doubt_policy.is_hold(near_row) and doubt_policy.needs_listening(near_row)
    assert near_block == ""
    assert near_row["self_reference_drafts"] == []

    (tmp_path / "subs/agent-trace.json").write_text(json.dumps({"events": [{"event": "cpa_result", "response": json.dumps(draft)}]}))
    near, hits, _ = check_mark("秋禾", questions=False)
    assert hits == [("d005", "秋禾", "青禾")]
    assert "青禾又忘带书啦" in near["self_reference_drafts"][0] and "同场自述" in near["self_reference_drafts"][0]
    assert "自查后未记录" in near["self_reference_drafts"][0]

    # A second mention is context only. Neither the target nor a draft constitutes new listening.
    from src.autoslice.manual_lane import wide_held

    ctx.state.data["clip"]["end_ms"] = 9000
    (tmp_path / "subs/final.srt").write_text("1\n00:00:02,000 --> 00:00:04,000\n秋禾又忘带书啦\n")
    (tmp_path / "asr").mkdir()
    (tmp_path / "asr/bcut.srt").write_text(
        "1\n00:00:02,000 --> 00:00:04,000\n秋禾当前句\n\n2\n00:00:06,000 --> 00:00:08,000\n青禾这就去拿书\n"
    )
    progress = wide_held.prepare(ctx, [near], {"d005": [1]})
    for file in ("asr-1.json", "listen-1.json"):
        (tmp_path / wide_held.ROOT / file).write_text('{"records":[],"stats":{}}')
    text, _, heard = wide_held.collect(ctx, progress, ["d005"], 1)
    assert not heard and "青禾这就去拿书" in text and "秋禾当前句" not in text
    assert "青禾又忘带书啦" in text and "自称核对" in text and "同场自述" in text
    assert "须说明拼成" not in text and channel_facts.SELF_REFERENCE_NOTE not in text
    ordinary = {k: v for k, v in near.items() if k != "self_reference_drafts"}
    progress = wide_held.prepare(ctx, [ordinary], {"d005": [1]})
    assert "自称核对" not in wide_held.collect(ctx, progress, ["d005"], 1)[0]

    (tmp_path / "subs/agent-vote.json").write_text(json.dumps({"runs": [{"status": "COMPLETE", "tag": t} for t in ("", "b")]}))
    for tag, why, word, after in [("", "同场自述", "秋禾", "听清声母"), (".b", "称呼表", "青禾", "听音不清")]:
        draft["rows"][0]["reason"] = why
        trace = {"events": [{"event": "cpa_result", "response": json.dumps(draft)}],
                 "final_rows": [{"id": "d005", "final_text": word + "又忘带书啦", "reason": after}]}
        (tmp_path / f"subs/agent-trace{tag}.json").write_text(json.dumps(trace))
    first, second = check_mark("秋禾", questions=False)[0]["self_reference_drafts"]
    assert "同场自述" in first and "秋禾又忘带书啦" in first and "听清声母" in first
    assert "称呼表" in second and "秋禾" not in second and "听音不清" in second

    for neg in (
        check_mark("阿禾"),
        check_mark("「轻禾」"),
        check_mark("轻禾", why="这是同学的姓名，不是主播自称"),
        check_mark("轻禾", speaker=speaker_v8.GUEST_LABEL),
        check_mark("轻禾", read_aloud="轻禾"),
        check_mark("学会", questions=False),
        check_mark("笑话", questions=False),
        check_mark("喜欢", questions=False),
        check_mark("理解", questions=False),
    ):
        assert neg[1] == []
        assert "self_reference_drafts" not in neg[0]
    (tmp_path / "danmaku").mkdir()
    chat = tmp_path / "danmaku/lines.json"
    chat.write_text(json.dumps([{"t_s": 1, "type": "comment", "text": "轻禾又忘带书啦"}]))
    assert check_mark("轻禾", questions=False)[1] == []
    chat.write_text(json.dumps([{"t_s": 5, "type": "comment", "text": "轻禾又忘带书啦"}]))
    assert check_mark("轻禾", questions=False)[1] == [("d005", "轻禾", "青禾")]
    (tmp_path / "subs/agent-vote.json").write_text(json.dumps({"runs": [{"status": "REFUSED", "tag": ""}]}))
    assert check_mark("轻禾", questions=False)[1] == []


def test_the_core_attractions_are_the_metric_tier_section_up_to_the_next_heading():
    text = "# m\n\n> 说明\n\n## 优先级分层（硬序）\n\n- 第一层：撒娇\n- 第二层：普通\n\n## 七维量化表\n- 分\n"
    assert channel_facts.core_attractions(text) == "## 优先级分层（硬序）\n\n- 第一层：撒娇\n- 第二层：普通"
    assert channel_facts.core_attractions("## 优先级分层\n- 只有这层\n") == "## 优先级分层\n- 只有这层"
    real = channel_facts.core_attractions()
    assert "第一层" in real and "撒娇" in real and "百合" in real and "标题落点" in real and "## 七维量化表" not in real


def test_notice_checks_only_the_disputed_occurrence_in_current_host_subtitles(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import stage_package, subtitle_track

    monkeypatch.setattr(channel_facts, "self_references", lambda: ("青禾", "小秋禾"))
    ctx = SimpleNamespace(clip_dir=tmp_path, state=SimpleNamespace(data={"clip": {"start_ms": 0}}))
    (tmp_path / "subs").mkdir()
    row = {"id": "d1", "final_text": "秋禾", "start_s": 1, "end_s": 3,
           "vote_conflicts": [{"self_reference": "秋禾", "high_prior": "青禾"}]}
    (tmp_path / "subs/doubts.json").write_text(json.dumps([row]))

    def notices(words, speaker=speaker_v8.HOST):
        track = [{"start_s": i, "end_s": i + 1, "text": word, "speaker": speaker}
                 for i, word in enumerate(words, 1)]
        track.append({"start_s": 4, "end_s": 5, "text": "秋禾", "speaker": speaker})
        subtitle_track.write_track(tmp_path, track, speakers=True)
        return channel_facts.self_reference_notices(tmp_path, *stage_package.current_doubts(ctx))

    assert len(notices(["青禾说秋", "禾来了"])) == 1
    assert not notices(["小秋禾来了"])
    assert not notices(["青禾说「秋禾」"])
    assert not notices(["秋禾来了"], speaker=speaker_v8.GUEST_LABEL)
    assert not notices([])
