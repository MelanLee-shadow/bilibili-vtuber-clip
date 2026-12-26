"""The reading of the title chain (title-read-1) is given its background, built in one place (title_understanding.reading_background): the knowledge graph's
meaning of the circle words the subtitles and the chat use, and what the chat said while the clip ran.  The chat is a
signal of why a moment is a draw, never a source of words: the writer and the title/cover quotes stay with the final
subtitles.

Offline fakes only: no network, no SSH, no paid API calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import READING, FakeCpa, FakeRemote, make_ctx

from src.autoslice import title_quote_check
from src.autoslice.manual_lane import graph_context, name_consistency, title_understanding
from src.autoslice.manual_lane import stage_impl as si

SENTINEL = "BACKGROUND-ONE-DEFINITION"
SUBTITLES = ["按0键开始，按0键", "哪个是0键啊", "0键，哦，按O键", "kmx，我恨你", "打开卷帘门"]
CHAT = [{"t_s": -40.0, "text": "先学徒"},                       # before the cut: the lead-in's, not the clip's
        {"t_s": 5.0, "text": "这是0吗？"}, {"t_s": 6.0, "text": "你对0太敏感了"}, {"t_s": 6.5, "text": "[李豆沙_大笑]"},
        {"t_s": 7.0, "text": "[李豆沙_大笑]"}, {"t_s": 8.0, "text": "直播间只认0"}, {"t_s": 9.0, "text": "打call"},
        {"t_s": 9.5, "type": "sc", "sender": "某人", "text": "SC的话不是弹幕"}]


def _srt(lines: list[str]) -> str:
    return "\n\n".join(f"{i}\n{si.fmt_ts((i - 1) * 3.0)} --> {si.fmt_ts(i * 3.0)}\n{t}" for i, t in enumerate(lines, 1)) + "\n"


def _clip(tmp_path: Path, cpa):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(_srt(SUBTITLES), encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(CHAT, ensure_ascii=False), encoding="utf-8")
    return ctx


def _reading_prompts(cpa):
    return {c: p for c, p in zip(cpa.calls, cpa.prompts, strict=True) if c.startswith(("title-read", "title-merge"))}


def test_the_reading_call_takes_its_background_from_the_one_definition(tmp_path, monkeypatch):
    monkeypatch.setattr(title_understanding, "reading_background", lambda ctx, graph, peers=(): f"{SENTINEL}\n\n")
    cpa = FakeCpa([json.dumps({"candidates": [{"title_body": "她把O看成了0", "on_stage": ["李豆沙"], "landing": 1}],
                               "recommended": 0, "cover_lines": ["看成0", "甩锅"]}, ensure_ascii=False)] * 4)
    si.pick_title(_clip(tmp_path, cpa))
    prompts = _reading_prompts(cpa)
    assert list(prompts) == ["title-read-1"]
    for call, prompt in prompts.items():
        assert f"{SENTINEL}\n\n全片字幕（序号 时间 [说话人] 文字）：" in prompt, call


def test_the_reading_gets_the_circle_meaning_and_the_chat_of_the_same_stretch(tmp_path):
    from src.autoslice.manual_lane import chat_window

    cpa = FakeCpa([json.dumps({"candidates": [{"title_body": "她把O看成了0", "on_stage": ["李豆沙"], "landing": 1}],
                               "recommended": 0, "cover_lines": ["看成0", "甩锅"]}, ensure_ascii=False)] * 4)
    si.pick_title(_clip(tmp_path, cpa))
    prompts = _reading_prompts(cpa)
    assert prompts
    for call, prompt in prompts.items():
        assert "0＝受" in prompt and title_understanding.GRAPH_INTRO in prompt, call    # the graph's meaning of 0
        assert chat_window.READING_HEAD in prompt, call
        assert "这是0吗？" in prompt and "直播间只认0" in prompt, call                    # what the chat said in the clip
        assert "先学徒" not in prompt and "SC的话不是弹幕" not in prompt and "打call" not in prompt, call
        assert "刷得最多：[李豆沙_大笑]×2" in prompt, call                                # the repeats count emotes too
    # the writer is the title's: it never sees the chat (quotes come from the final subtitles only)
    assert cpa.title_prompts and not any("这是0吗？" in t or "直播间只认0" in t for t in cpa.title_prompts)


def test_a_clip_without_chat_gets_the_graph_part_only(tmp_path):
    from src.autoslice.manual_lane import chat_window

    cpa = FakeCpa([json.dumps({"candidates": [{"title_body": "她把O看成了0", "on_stage": ["李豆沙"], "landing": 1}],
                               "recommended": 0, "cover_lines": ["看成0", "甩锅"]}, ensure_ascii=False)] * 4)
    ctx = _clip(tmp_path, cpa)
    (ctx.clip_dir / "danmaku/lines.json").unlink()
    si.pick_title(ctx)
    assert all("0＝受" in p and chat_window.READING_HEAD not in p for p in _reading_prompts(cpa).values())


def test_a_title_cannot_quote_the_chat_only_the_final_subtitles():
    srt = _srt(SUBTITLES)
    from_subtitles = title_quote_check.check_title_quotes("【李豆沙】她说“哪个是0键啊”", srt, unidentified=(), people=["李豆沙"])
    from_chat = title_quote_check.check_title_quotes("【李豆沙】观众说“你对0太敏感了”", srt, unidentified=(), people=["李豆沙"])
    assert from_subtitles["status"] == "PASS"
    assert from_chat["status"] != "PASS"


def test_the_chat_is_selections_items_clip_clock_and_counted_only(tmp_path):
    from src.autoslice.manual_lane import chat_window

    items = chat_window.items(_clip(tmp_path, FakeCpa([])).clip_dir)
    assert [i.text for i in items] == ["这是0吗？", "你对0太敏感了", "[李豆沙_大笑]", "[李豆沙_大笑]", "直播间只认0"]
    assert [i.offset_ms for i in items][:2] == [5000, 6000]


def test_one_read_of_the_file_serves_the_spelling_pool_the_circle_clues_and_the_reading(tmp_path):
    from src.autoslice.manual_lane import chat_window

    clip = _clip(tmp_path, FakeCpa([])).clip_dir
    assert name_consistency.danmaku_pool(clip) == chat_window.texts(clip)
    assert "SC的话不是弹幕" in chat_window.texts(clip) and "某人" in chat_window.texts(clip)
    assert chat_window.timed(clip)[1] == (5.0, "这是0吗？")
    assert chat_window.rows(clip / "nowhere") == [] and chat_window.reading_block(clip / "nowhere") == ""


def test_the_chat_part_is_capped(tmp_path):
    from src.autoslice.manual_lane import chat_window

    clip = tmp_path / "clip"
    (clip / "danmaku").mkdir(parents=True)
    (clip / "danmaku/lines.json").write_text(json.dumps(
        [{"t_s": float(i) / 10, "text": f"弹幕{i:03d}"} for i in range(300)], ensure_ascii=False), encoding="utf-8")
    block = chat_window.reading_block(clip)
    assert block.count("弹幕") - 0 <= chat_window.CHAT_SAMPLES + 5


def test_a_bare_zero_is_named_alone_not_inside_a_number():
    from src.autoslice.combined_knowledge_graph import load_layers
    graph = load_layers([graph_context.SHARED_ROOT])
    names = lambda text: [n.id for n in graph_context.mentions(graph, [text])]
    assert names("按0键开始") == ["term:0/1"] and names("你对0太敏感了") == ["term:0/1"]
    assert names("2020年10点0.5倍") == [] and names("第0.4秒") == []


@pytest.mark.parametrize(("phrase", "cue", "expect_link"), [
    ("脑袋晕乎乎", 2, True), ("你要是不管小李的话 / 小李就会脑袋晕乎乎", 2, True),
    ("脑袋会晕乎乎的 / 小李就会脑袋晕乎乎", 2, True),
    ("小李就会脑袋晕乎乎 / 脑袋会晕乎乎的", 2, True),
    ("脑袋会晕乎乎的", 2, False),
    ("", 2, False), ("脑袋晕乎乎", 1, False), ("脑袋晕乎乎", 0, False),
    ("脑袋晕乎乎", 3, False), ("晕乎乎", 2, False),
])
def test_only_the_writer_gets_a_reply_for_a_meme_played_in_the_cited_subtitle(tmp_path, phrase, cue, expect_link):
    from src.autoslice.manual_lane import cover_blind_read

    words = "小李就会脑袋晕乎乎"
    reading = json.loads(READING)
    reading["landings"] = [dict(quote="你要是不管小李的话\n" + words, who="李豆沙", cues=[cue], meme=phrase, why="撒娇")]
    answer = {"candidates": [dict(title_body="你不能不管小李的呀", on_stage=["李豆沙"], landing=1)],
              "recommended": 0, "cover_lines": [words]}
    cpa = FakeCpa([json.dumps(answer, ensure_ascii=False)], readings=json.dumps(reading, ensure_ascii=False))
    ctx = _clip(tmp_path, cpa)
    (ctx.clip_dir / "subs/final.srt").write_text(_srt(["你要是不管小李的话", words]), encoding="utf-8")
    si.pick_title(ctx)
    read = _reading_prompts(cpa)["title-read-1"]
    write = cpa.title_prompts[0]
    reply = "深呼吸，头晕是正常的"
    assert "脑袋会晕乎乎的" in read and "脑袋会晕乎乎的" in write
    assert reply not in read and reply not in cover_blind_read.glossary([words])
    assert (reply in write) is expect_link
    for kind in ("cover-blind-read", "title-blind-read"):
        blind = [p for call, p in zip(cpa.calls, cpa.prompts, strict=True) if call.startswith(kind)]
        assert blind and all(reply not in prompt for prompt in blind)


def test_meme_variations_are_meanings_without_turning_ordinary_words_into_proper_names():
    graph = graph_context.load_repo().graph
    terms = {"term:坏大果", "term:我很可爱，请给我钱", "term:深呼吸，头晕是正常的"}
    played = ["《Bad Apple!!》，坏大果。", "我很可爱，把你的吃的都给我", "深呼吸头晕是正常的"]
    plain = ["唱《Bad Apple!!》", "我在吃苹果", "我很可爱", "先深呼吸", "把钱给我"]
    assert {n.id for n in graph_context.meant(graph, played)} >= terms
    assert terms.isdisjoint(n.id for n in graph_context.meant(graph, plain))
    assert terms.isdisjoint(n.id for n in graph_context.mentions(graph, played))
