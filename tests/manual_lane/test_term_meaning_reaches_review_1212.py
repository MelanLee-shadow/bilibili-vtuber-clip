"""A term's meaning reaches step 9's review from the same read the title chain uses (h1212-v3-finish-4 item 2).

h1212-v3-finish-3 §7 finding 2: the review prompt had no knowledge-graph block; it saw what 钢镚 means only second-hand,
through a doubt's reason.  The title chain (reading and writer) and the tags read the clip's background through
`graph_context.read` over the final subtitles and the chat; the review now gets that very block (`graph_context.for_clip`,
`GraphContext.block`), so its objection about 「谢谢天蓝青钢镚」 is made knowing the word is a low SC, not a name.

Locked the way test_term_meaning_reaches_title_1212 locks the title chain: the rendered review prompt carries the node's
summary, and its section is the title chain's block for the same clip, byte for byte.  Offline fakes only."""
from __future__ import annotations

from test_review_once import _package, _review, _srt

from src.autoslice.manual_lane import graph_context, subtitle_track
from src.autoslice.manual_lane import stage_package as sp

MEANING = "低额 SC 的玩梗称法"      # term:钢镚's summary (assets/lidousha/knowledge/nodes.jsonl, source glossary.txt:78)
LINES = [(0, 2, "谢谢天蓝青钢镚"), (2, 4, "就要吃，就要吃panda"), (4, 6, "松口松口")]


def test_the_review_prompt_carries_what_gangbeng_means(tmp_path, monkeypatch):
    ctx, cpa, _ = _package(tmp_path, monkeypatch, _review(verdict="PASS"), final=_srt(LINES), doubts=[])
    assert sp.step9_review(ctx).ok
    prompt = cpa.prompts[0]
    assert graph_context.REVIEW_HEAD in prompt and MEANING in prompt
    section = prompt.split(graph_context.REVIEW_HEAD, 1)[1].split("\n## ", 1)[0]
    assert MEANING in section                     # in the background section, not only inside a doubt's reason


def test_the_review_section_is_the_title_chains_block_for_the_same_clip(tmp_path, monkeypatch):
    ctx, _, _ = _package(tmp_path, monkeypatch, _review(verdict="PASS"), final=_srt(LINES), doubts=[])
    track = subtitle_track.read_track(ctx.clip_dir)
    block = graph_context.for_clip(ctx, track).block()          # what step 6's reading and writer prompts are given
    assert MEANING in block
    assert f"{graph_context.REVIEW_HEAD}\n{block}" in sp.review_prompt(ctx)


def test_a_clip_whose_words_the_graph_does_not_hold_gets_no_empty_section(tmp_path, monkeypatch):
    ctx, _, _ = _package(tmp_path, monkeypatch, _review(verdict="PASS"), final=_srt([(0, 2, "今天天气很好")]), doubts=[])
    monkeypatch.setattr(graph_context, "for_clip", lambda *_a: graph_context.GraphContext(graph_context.NONE, "test: no graph"))
    assert graph_context.REVIEW_HEAD not in sp.review_prompt(ctx)
