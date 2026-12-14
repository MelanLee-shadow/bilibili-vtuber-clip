"""A term's meaning reaches the title chain from its one definition, the knowledge-graph node's summary (h1212-v3-finish-3).

12-12 replay 1587650: the writer took 「谢谢天蓝青钢镚」 for a person's name twice in three rounds and the review stopped the clip.
The glossary said 钢镚 is a low SC (glossary.txt:78); the graph node term:钢镚 had an empty summary, and the title chain's
graph block (`graph_context.read`) skipped it anyway, because the proper-noun table marks it detection_name=false -- a flag
for name detection, not for what a word means.  Two gates, two locks:

- the generator: every accepted term with a summary whose spelling stands in the subtitles brings that summary to the
  title chain's reading and writer prompts, whatever the detection table says (`graph_context.meant`);
- step 3's references do not take a meaning-only line as spelling authority (test_references.py);
- the data: every accepted term the graph takes from the glossary (its source names glossary.txt, with a line or not) has
  a summary, or is in WAIVED with its reason; every glossary entry names something the graph holds, or is in WAIVED_LINES;
  an entry written 「词（=意思）」 names a node with a summary.  Both waiver lists only shrink.

Offline fakes only: no network, no SSH, no paid API calls."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from cover_u608_fakes import fake_cover
from fakes import FakeCpa, FakeRemote, cover_verdict, make_ctx
from test_cover_u608_flow import _title

from src.autoslice.knowledge.knowledge_graph import load_graph
from src.autoslice.manual_lane import graph_context, step6_title
from src.autoslice.manual_lane.adapters import RemoteResult

REPO = Path(__file__).resolve().parents[2]
MEANING = "低额 SC 的玩梗称法"

# Terms the graph takes from the glossary that have no summary, on purpose, by reason.  Fill a summary and take the term out;
# never add one silently (h1212-v3-finish-3).
EVERYDAY, NAME, SPELLING, OPAQUE = (
    'everyday word: a background line would mislead where it is used in its everyday sense',
    'a name: who it is belongs on its person or work node',
    'the glossary gives a spelling or mishearings, no meaning',
    'opaque by design: the glossary forbids reading a meaning into it',
)
WAIVED = {f"term:{t}": why for why, terms in (
    (EVERYDAY, ['七星', '掏兜', '咋这样', '牡丹', '柏拉图', '河粉', '塞纳河', '恰', '打call', '熊猫头', '奶油苏打', 'PSP', 'あたし', 'ありがとう', 'おめでとう', 'おれ', 'かわいい', 'すごい', 'ぼく', 'やばい', 'ワクワク', 'SC', 'Galgame', '难绷小视频', 'cream soda']),
    (NAME, 'Hime Hime1 Hina Hina1 田中姬 田中雏 铃木雏 高松灯 要乐奈 椎名立希 立希 祥子 小室 十麻乃 十麻乃orient 露蒂斯 露医生 陆医生 海月 莉可丽丝 lycoris shadowlee 恋死 恋青'.split()),
    (SPELLING, '侄女 侄女卖姬 妹感妈 吵闹小李 小N 粉丝团灯牌 姐零 年上零'.split()),
    (OPAQUE, '公公又式式'.split()),
) for t in terms}
WAIVED_MAX = 58
# Glossary entries that name nothing the graph holds, on purpose (keyed by how the entry starts, not by its line number).
WAIVED_LINES = {
    "- 精确句真值：[exact-cue] 所以你是礼1的吗": "an exact-cue subtitle truth, not a term",
    "- 精确句真值：[exact-cue] 但我觉得两个人都可以1、0吧": "an exact-cue subtitle truth, not a term",
    "- 精确句真值：[exact-cue] 都可1可0哦": "an exact-cue subtitle truth, not a term",
    "- 校正原则：": "a listening rule, not a term",
    "- 固定说法「集百家之长」": "a listening rule, not a term",
    "- 结巴重复词渲染规范": "a writing rule, not a term",
    "- **恰**（": "term:恰 holds it; one character is named as a word, not found inside another",
    "- 修复裁决时的方言优先序": "a listening rule, not a term",
    "- 本节扩词规则": "a rule for this glossary, not a term",
}
WAIVED_LINES_MAX = 9

def _channels() -> list[Path]:
    return [d for d in sorted((REPO / "assets").iterdir()) if (d / "glossary.txt").is_file() and (d / "knowledge/nodes.jsonl").is_file()]


def _glossed(node) -> bool:
    """The node is taken from the glossary: a source names glossary.txt (with a line or without), or its proper-noun row
    lists the surfaces the glossary is expected to carry (`glossary_expected_surfaces`; h1212-v3-finish-4: term:沙豆李
    cited only an owner ruling while glossary.txt:18 said what it means)."""
    return any("glossary.txt" in src.ref for src in node.sources) or bool((node.subtitle or {}).get("glossary_expected_surfaces"))


def _from_glossary(channel: Path, *, kind: str | None = "term") -> list[str]:
    """The accepted nodes (terms by default; every kind with kind=None) the graph takes from the channel's glossary."""
    return sorted(n.id for n in load_graph(channel).nodes.values()
                  if (kind is None or n.kind == kind) and n.status == "accepted" and _glossed(n))


@pytest.mark.parametrize("channel", _channels(), ids=lambda d: d.name)
def test_every_term_the_graph_takes_from_the_glossary_has_its_meaning_or_a_reason(channel):
    graph = load_graph(channel)
    missing = [i for i in _from_glossary(channel) if not graph.nodes[i].summary and i not in WAIVED]
    assert not missing, f"from {channel.name}/glossary.txt with no summary (the title chain never sees what it means): {missing}"


def test_the_waivers_are_still_true_and_only_shrink():
    channel = REPO / "assets/lidousha"
    graph, taken = load_graph(channel), set(_from_glossary(channel))
    stale = sorted(i for i in WAIVED if i not in taken or graph.nodes[i].summary)
    assert not stale, f"waived but filled or no longer from the glossary: take them out of WAIVED: {stale}"
    entries = [line for line in (channel / "glossary.txt").read_text(encoding="utf-8").splitlines() if line.startswith("- ")]
    assert all(sum(e.startswith(k) for e in entries) == 1 for k in WAIVED_LINES), "a WAIVED_LINES key matches no entry or several"
    assert len(WAIVED) <= WAIVED_MAX and len(WAIVED_LINES) <= WAIVED_LINES_MAX


@pytest.mark.parametrize("channel", _channels(), ids=lambda d: d.name)
def test_every_node_of_any_kind_taken_from_the_glossary_brings_what_it_is_to_the_background(channel):
    """Not only terms (h1212-v3-finish-3 §7 finding 6: community:kmx had no summary and rendered no line at all): every
    accepted node the graph takes from the glossary gives the title chain's background block a line saying what it is or
    means (`graph_context.background`: its summary, or a relation such as an alias's person or a member's group), unless
    it is a term waived in WAIVED."""
    graph = load_graph(channel)
    silent = [i for i in _from_glossary(channel, kind=None) if i not in WAIVED
              and not graph_context.background(graph, [graph.nodes[i]]).block()]
    assert not silent, f"from {channel.name}/glossary.txt, and the background says nothing about them: {silent}"


@pytest.mark.parametrize("channel", _channels(), ids=lambda d: d.name)
def test_every_glossary_entry_names_something_the_graph_holds(channel):
    """A new entry about a word the graph does not hold fails here: its meaning would reach no title (spellings of two or more
    characters, any status but retired)."""
    if not _from_glossary(channel):
        pytest.skip(f"{channel.name}'s graph takes nothing from its glossary yet (an empty or seed-only graph)")
    graph = load_graph(channel)
    spellings = {s for n in graph.nodes.values() if n.status != "retired" for s in n.surfaces() if len(s) >= 2}
    entries = [line for line in (channel / "glossary.txt").read_text(encoding="utf-8").splitlines() if line.startswith("- ")]
    orphan = [e[:40] for e in entries if not any(s in e for s in spellings) and not any(e.startswith(k) for k in WAIVED_LINES)]
    assert not orphan, f"{channel.name}/glossary.txt entries about nothing in the graph: {orphan}"


@pytest.mark.parametrize("channel", _channels(), ids=lambda d: d.name)
def test_a_glossary_meaning_written_with_an_equals_sign_names_a_term_with_that_summary(channel):
    """「词（=意思）」 at the head of an entry is the glossary's way of saying what a word means: the word has a node with a summary."""
    graph = load_graph(channel)
    head = re.compile(r"^- (?:[^：:（]{1,16}[：:])?\s*(?:\*\*)?([^\s*（(，,、：:]+?)(?:\*\*)?[？?]?(?:\*\*)?（[=＝]")
    for line in (channel / "glossary.txt").read_text(encoding="utf-8").splitlines():
        if m := head.match(line):
            nodes = [n for n in graph.find(m.group(1)) if n.status == "accepted"]
            assert any(n.summary for n in nodes), f"{m.group(1)}: glossed with = in the glossary, no accepted node with a summary"


def test_every_accepted_term_with_a_meaning_brings_it_whatever_the_detection_table_says():
    """The generator: graph_context.read's own selection (mentions + meant) gives each accepted term's summary its own line."""
    loaded = graph_context.load_repo()
    graph = loaded.graph
    assert graph is not None, loaded.reason
    terms = [n for n in graph.nodes.values() if n.kind == "term" and n.status == "accepted" and n.summary]
    assert any((n.subtitle or {}).get("detection_name") is False for n in terms)
    for node in terms:
        spelling = next(s for s in node.surfaces() if len(s) >= 2 or s.isascii())
        named = graph_context.mentions(graph, [spelling])
        only = [n for n in graph_context.meant(graph, [spelling]) if n.id not in {m.id for m in named}]
        block = graph_context.background(graph, [*named, *only], meaning_only={n.id for n in only}).block()
        assert node.summary in block, (node.id, spelling)


def test_step6_reading_and_writer_prompts_carry_what_gangbeng_means(tmp_path):
    """1587650's cue 27: the reading (title-read) and the writer (title) both see the graph's meaning of 钢镚."""
    def remote_script(name, body, remote):
        if name.startswith("s6-cover-job"):
            fake_cover(remote, "/r/clip", rows=[("screenshot", cover_verdict(people=("李豆沙",), face=(1250, 300, 1650, 760)))],
                       calls=[], body=body)
        return RemoteResult(0, "", "")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=remote_script), cpa=FakeCpa([_title(["谢谢SC"])]))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\n谢谢天蓝青钢镚\n\n2\n00:00:02,000 --> 00:00:04,000\n就要吃，就要吃panda\n\n"
        "3\n00:00:04,000 --> 00:00:06,000\n松口松口\n", encoding="utf-8")
    result = step6_title.step6_title_cover(ctx)
    assert result.ok, (result.reason, result.note, result.process)
    prompts = {p.name: p.read_text(encoding="utf-8") for p in (ctx.clip_dir / "cpa").glob("title*.prompt.txt")}
    reading = [n for n in prompts if n.startswith("title-read")]
    assert reading and all(MEANING in prompts[n] for n in reading), sorted(prompts)
    assert MEANING in prompts["title.prompt.txt"]
