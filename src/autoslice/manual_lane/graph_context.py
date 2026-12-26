"""Step 6: what the channel knowledge graph already says about the entities a clip names (graph first, web second).

The repository graph (accepted) and the news crawler's runtime candidates (sources are URLs) are read together
(news_event_graph.load_combined).  An entity is "named" when one of its spellings stands in the final subtitles; its
one-hop background goes to the title prompt as accepted background and as unverified leads that help to understand a
reference but never ground a title's assertion.  An unreadable graph never stops the step: repository graph, or none.

`read` is also where the stream's own evidence names a game or work the subtitles never say (session_work: the room title,
the screen-text column): the work is one more named entity of the clip, as a clue node when the graph does not know it, so
every consumer of `read` sees its line and none has a lookup of its own.  The nodes the stream's evidence names are the ones
`read` hands to `background` as `stream`: their own lines are not the crawler's and are rendered, by every consumer, under
`STREAM_HEAD` (`GraphContext.block`, the tags reading), selected by `GraphContext.stream_lines` and by nothing else.
"""

from __future__ import annotations

import datetime as dt
import re
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict
from urllib.parse import urlparse

from src.autoslice.text import name_initials
from src.autoslice.profile.channel_profile import load_channel_profile
from src.autoslice.knowledge.knowledge_graph import (
    EDGES_FILE,
    NODES_FILE,
    Edge,
    Graph,
    Node,
    Source,
    load_graph,
)
from src.autoslice.knowledge import nickname_pick
from src.autoslice.knowledge.combined_knowledge_graph import load_layers
from src.autoslice.net.crawl_window import CrawlWindow

from . import text_overlap
from .config import participant_names
from .lane_rules import rules
from .layout import REPO_ROOT, layout

if TYPE_CHECKING:
    from .runner import Ctx

COMBINED, REPO_ONLY, NONE = "combined", "repo_only", "none"
VERIFIED_HEAD = "已认可的圈内背景（来自频道知识图；只用来看懂指代和梗，标题里的事实仍以字幕为准）"
CLUES_HEAD = ("未核实的线索（仅供理解：爬虫从网页收集、尚未核实，只能帮助理解，不得作为标题断言的依据，"
              "也不据此改字幕写法）")
STREAM_HEAD = ("本场直播自己点名的名字（名字逐字写在这场直播的房间标题或画面文字栏里；有作品站页面时，名字取自该页面的标题；"
               "这个节点还不在已认可的图里，所以不据此改字幕写法；名字照这里的写法，就是它本名的写法）")
STREAM_SOURCE = "知识图（本场点名，未核实）"       # the subtitle references' own label for a clue about a name the stream wrote
KIND = {"person": "人物", "group": "团体", "project": "企划", "event": "事件", "term": "词条", "work": "作品",
        "character": "角色", "game": "游戏", "community": "社群"}
RELATION = {"member_of": "隶属于", "founded": "创立了", "participates_in": "参与了", "fan_name_of": "是粉丝名，属于",
            "character_of": "是角色，出自", "related_to": "相关于", "pairing_of": "是CP名，成员有"}
STATUS_TEXT = {COMBINED: "仓库图加运行时候选", REPO_ONLY: "只用仓库图", NONE: "没有用图"}
CLUES_PER_ENTITY = 4             # candidate edge clues kept per entity, separate from accepted neighbours_per_entity
CLUES_PER_CLIP = 10              # candidate clue lines kept per clip, separate from accepted lines_per_clip


def _section(head: str, rows: Sequence[str]) -> str:
    return "\n".join([head, *(f"- {r}" for r in rows)]) if rows else ""


class GraphRecord(TypedDict):
    status: str                      # combined, repo_only or none
    reason: str                      # why the graph is not whole or which lower-layer ids were shadowed ("" when clean)
    shadowed: NotRequired[list[str]] # lower-layer node/edge ids shadowed by a higher-authority layer
    mentioned: list[dict[str, str]]  # graph nodes with a spelling in the subtitles: id, status
    in_prompt: list[dict[str, str]]  # the nodes the prompt lines are about: id, status
    lines: dict[str, int]            # verified / stream / clues: lines in the prompt
    skipped_search: list[str]        # unexplained references the graph covers, so no web search was made


@dataclass(frozen=True)
class Line:
    verified: bool
    own: bool                        # the entity's own summary, not a relation
    conn: int                        # how many named entities the line connects to
    newest: str                      # newest date the line carries ("" when none)
    text: str
    ids: tuple[str, ...]
    stream: bool = False             # an unverified own line of a node the stream's own evidence named (STREAM_HEAD), not a crawler clue


@dataclass(frozen=True, eq=False)
class GraphContext:
    status: str
    reason: str
    graph: Graph | None = None
    mentioned: tuple[Node, ...] = ()
    lines: tuple[Line, ...] = ()
    shadowed: tuple[str, ...] = ()

    def stream_lines(self) -> list[Line]:
        """The lines about a node the stream's own evidence named (the room title, the screen-text column), whatever its kind,
        which the graph does not accept: the one selector of what goes under `STREAM_HEAD`.  A crawler's candidate that no
        evidence of the stream named is not in it."""
        return [x for x in self.lines if x.stream]

    def stream_block(self) -> str:
        """The stream lines under `STREAM_HEAD` ("" when there are none): the one rendering of them, the title chain's block
        and the tags reading both take it."""
        return _section(STREAM_HEAD, [x.text for x in self.stream_lines()])

    def block(self) -> str:
        parts = (_section(VERIFIED_HEAD, [x.text for x in self.lines if x.verified]), self.stream_block(),
                 _section(CLUES_HEAD, [x.text for x in self.lines if not x.verified and not x.stream]))
        return "\n\n".join(filter(None, parts))

    def covers(self, term: str) -> bool:
        """The graph knows this reference via accepted material and its accepted background is in the prompt."""
        shown = {i for line in self.lines if line.verified for i in line.ids}
        return self.graph is not None and any(n.id in shown for n in self.graph.find(term.strip()) if n.status == "accepted")

    def same_initials(self, term: str) -> list[str]:
        """The graph's accepted people, characters and groups one of whose spellings has the term's pinyin first letters
        (name_initials: a circle nickname is often made from the letters of the name): leads for the lookup."""
        if self.graph is None:
            return []
        return name_initials.same_letters(term, ((n.names["display"], n.surfaces()) for n in self.graph.nodes.values()
                                                 if n.status == "accepted" and n.kind in ("person", "character", "group")))

    def record(self, skipped: Sequence[str] = ()) -> GraphRecord:
        shown = sorted({i for line in self.lines for i in line.ids})
        graph = self.graph
        return GraphRecord(
            status=self.status, reason=self.reason, shadowed=list(self.shadowed), skipped_search=list(skipped),
            mentioned=[{"id": n.id, "status": n.status} for n in self.mentioned],
            in_prompt=[{"id": i, "status": graph.nodes[i].status} for i in shown] if graph else [],
            lines={"verified": sum(x.verified for x in self.lines), "stream": len(self.stream_lines()),
                   "clues": sum(not x.verified and not x.stream for x in self.lines)})


def _why(what: str, exc: Exception) -> str:
    return f"{what}：{type(exc).__name__}: {str(exc)[:200]}"


def _shadow_detail(ids: Sequence[str]) -> str:
    if not ids:
        return ""
    shown = "、".join(ids[:10])
    tail = f" 等 {len(ids)} 项" if len(ids) > 10 else ""
    return f"低层同名由高层覆盖：{shown}{tail}"


SHARED_ROOT = REPO_ROOT / "assets" / "manual_lane"   # circle-wide terms every channel reads (U430: 嗦面 is the genre's word)


def load_repo() -> GraphContext:
    """The shared circle terms and the channel's repository graph alone (no runtime candidates, no host needed);
    never raises."""
    try:
        repo_root = load_channel_profile(REPO_ROOT).asset_root
        load_graph(repo_root)                       # the channel's own graph must read on its own
        repo = load_layers([SHARED_ROOT, repo_root])
    except Exception as exc:  # noqa: BLE001 - the step is never blocked by the graph
        return GraphContext(NONE, _why("仓库图读不到", exc))
    return GraphContext(REPO_ONLY, _shadow_detail(repo.shadowed), repo, shadowed=repo.shadowed)


def load(ctx: Ctx) -> GraphContext:
    """The shared circle terms and the channel's graph plus the runtime candidates fetched from the media host (no lines
    yet); never raises."""
    base = load_repo()
    if base.graph is None:
        return base
    repo, repo_shadow = base.graph, base.reason
    repo_root = load_channel_profile(REPO_ROOT).asset_root
    with tempfile.TemporaryDirectory(prefix="graph-context-") as tmp:
        try:
            for rel in (NODES_FILE, EDGES_FILE):
                ctx.adapters.remote.get(f"{layout().news_graph_root}/{rel}", Path(tmp) / rel)
        except Exception as exc:  # noqa: BLE001 - no runtime directory, or the host cannot be reached
            detail = _why("运行时候选图读不到", exc)
            return GraphContext(REPO_ONLY, f"{detail}；{repo_shadow}" if repo_shadow else detail,
                                repo, shadowed=base.shadowed)
        try:
            combined = load_layers([SHARED_ROOT, repo_root, Path(tmp)])
        except Exception as exc:  # noqa: BLE001 - candidate files that do not parse or do not fit the repository graph
            detail = _why("运行时候选图损坏", exc)
            return GraphContext(REPO_ONLY, f"{detail}；{repo_shadow}" if repo_shadow else detail,
                                repo, shadowed=base.shadowed)
        return GraphContext(COMBINED, _shadow_detail(combined.shadowed), combined, shadowed=combined.shadowed)


def _spelled(surface: str, text: str, least: int, common: set[str]) -> bool:
    """detection's exclusions: a Latin spelling needs `latin_min_letters` letters, is no common word and matches as a
    whole word in any case; a spelling in other scripts needs two characters and is not the seam of another word said
    twice (text_overlap.stands: 「晚安晚安」 does not name 安晚).  A spelling of digits and signs only (a circle's 「0」
    for 受) has no letters to count: it is named where it stands alone, not inside a longer number (10, 2020, 0.4)."""
    if not surface.isascii():
        return len(surface) >= 2 and text_overlap.stands(surface, text)
    if any(ch.isdigit() for ch in surface) and not any(ch.isalpha() for ch in surface):
        return re.search(rf"(?<![A-Za-z0-9.]){re.escape(surface)}(?![A-Za-z0-9]|\.\d)", text, re.ASCII) is not None
    if sum(ch.isalpha() for ch in surface) < least or surface.lower() in common:
        return False
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(surface)}(?![A-Za-z0-9])", text, re.ASCII | re.IGNORECASE) is not None


def _spelling_in(text: str, *also_in: str) -> Callable[[Node], str | None]:
    """The spelling of a node that stands in `text` (detection's exclusions, `_spelled`), or None."""
    cfg = rules("detection")
    least = int(cfg.get("latin_min_letters") or 1)
    common = {w.lower() for w in cfg.get("latin_common_words") or []}
    return lambda n: next((s for s in dict.fromkeys(n.surfaces())
                           if _spelled(s, text, least, common) and all(s in t and _spelled(s, t, least, common) for t in also_in)), None)


def spelling_in(node: Node, text: str, *also_in: str) -> str | None:
    """Find a spelling present in text and verbatim in each additional source, trying every alias."""
    return _spelling_in(text, *also_in)(node)


def named(graph: Graph, texts: Iterable[str]) -> list[tuple[Node, str]]:
    """(node, the spelling of it that the texts carry) for the graph's accepted and candidate nodes with a spelling in
    the texts, in id order.  A node the proper-noun table marks detection_name=false is left out, as it is from
    detection."""
    spelling = _spelling_in("\n".join(texts))
    return [(n, s) for n in graph.nodes.values() if n.status != "retired" and (n.subtitle or {}).get("detection_name") is not False
            and (s := spelling(n)) is not None]


def meant(graph: Graph, texts: Iterable[str]) -> list[Node]:
    """The accepted terms with a meaning of their own (summary) whose spelling stands in the texts, those the proper-noun table
    keeps out of detection included: detection_name=false keeps a word out of name detection (it may be an everyday word); it does
    not hide what the graph says the word means (h1212-v3-finish-3: 钢镚, a low SC, never reached the title chain, and the writer
    took 「谢谢天蓝青钢镚」 for a name).  The summary is the one definition of a term's meaning; `read` gives such a node its own
    line only, with its condition (`background`, `meaning_only`)."""
    spelling = _spelling_in("\n".join(texts))
    return [n for n in graph.nodes.values() if n.kind == "term" and n.status == "accepted" and n.summary and spelling(n) is not None]


def mentions(graph: Graph, texts: Iterable[str]) -> list[Node]:
    """The graph's accepted and candidate nodes with a spelling in the texts, in id order (see `named`)."""
    return [n for n, _spelling in named(graph, texts)]


def _clue(sources: Iterable[Source]) -> str:
    at, ref = max((s.at or "", s.ref) for s in sources)
    return f"（出处：{urlparse(ref).hostname or ref}，{at[:10] or '无日期'}）"


def _ranked(lines: list[Line]) -> list[Line]:
    """Most connected first, then newest, own summaries before relations, then by text (every pass is stable)."""
    lines = sorted(lines, key=lambda x: x.text)
    lines.sort(key=lambda x: not x.own)
    lines.sort(key=lambda x: x.newest, reverse=True)
    lines.sort(key=lambda x: x.conn, reverse=True)
    return lines


def _when(valid: dict[str, str | None] | None, on: dt.date | None) -> str:
    """The item's time as news, said against the clip's day: an item over by then is said to be over, one not begun
    is said to be ahead (owner a festival event is news only around its own weeks)."""
    window = valid or {}
    start, end = window.get("from"), window.get("until")
    if not start and not end:
        return ""
    text = f"（时间：{start or ''}~{end or ''}"
    if on is not None and end and dt.date.fromisoformat(end) < on:
        text += "；本片录制时已结束，不是当时的新闻"
    elif on is not None and start and dt.date.fromisoformat(start) > on:
        text += "；本片录制时还没开始"
    return text + "）"


def _placed(valid: dict[str, str | None] | None, around: CrawlWindow | None) -> bool:
    """Whether an item with this time belongs near the clip's day (nine months back, six ahead); undated items stay."""
    return around is None or not valid or around.holds(valid.get("from"), valid.get("until"))


def _edge_line(graph: Graph, edge: Edge, hub: Node, other: Node, conn: int, on: dt.date | None = None) -> Line:
    verified = edge.status == hub.status == other.status == "accepted" and edge.type != "alias_of"
    window = edge.valid or other.valid or {}
    source, target, nearby = (graph.name(i, "display") for i in (edge.from_id, edge.to_id, other.id))
    if edge.type == "alias_of":
        text = f"{source}可能是{target}的别名（未核实）" + _when(window, on)
    else:
        text = (f"{source}{RELATION[edge.type]}{target}；{nearby}（{KIND[other.kind]}）"
                + (f"：{other.summary}" if other.summary else "") + _when(window, on))
    if not verified:
        text += _clue([*edge.sources, *(s for n in (hub, other) if n.status != "accepted" for s in n.sources)])
    stamps = [s.at or "" for s in (*edge.sources, *other.sources)] + [v or "" for v in window.values()]
    return Line(verified, False, conn, max(stamps), text, (hub.id, other.id))


def _own_line(graph: Graph, hub: Node, on: dt.date | None, *, stream: bool) -> Line | None:
    """The entity's own line when it is a candidate: its summary, or for a node the stream named without one, its name; with the
    source of what the graph holds of it."""
    if hub.status != "candidate" or not (hub.summary or stream):
        return None
    text = f"{graph.name(hub.id, 'display')}（{KIND[hub.kind]}）" + (f"：{hub.summary}" if hub.summary else "") + _when(hub.valid, on)
    return Line(False, True, 1, max((s.at or "" for s in hub.sources), default=""), text + (_clue(hub.sources) if hub.sources else ""),
                (hub.id,), stream)


def background(graph: Graph, nodes: Sequence[Node], on: dt.date | None = None, stream: Iterable[str] = (),
               meaning_only: Iterable[str] = ()) -> GraphContext:
    """One-hop background of the named entities (nodes linked by accepted alias_of are one entity), as ranked, capped
    lines.  Accepted lines are selected first under `neighbours_per_entity`/`lines_per_clip` exactly as on the
    repository graph alone; candidate clue lines follow under `CLUES_PER_ENTITY`/`CLUES_PER_CLIP` and never displace
    accepted lines or change `covers`.  With the clip's day `on`, items outside nine months back / six ahead are left
    out and ended items are marked over.  `stream` are the ids of the nodes the stream's own evidence named: the own line
    of such a candidate is a stream line (`GraphContext.stream_lines`), kept whatever the clue caps cut, and the clue edges
    around it stay crawler clues.  `meaning_only` are the ids of the terms named only for what they mean (`meant`): each
    brings its own line, with the condition its spelling holds under, and no neighbours."""
    named_by_stream, only = frozenset(stream), frozenset(meaning_only)
    cfg = rules("graph_context")
    around = CrawlWindow.around(on) if on is not None else None
    nodes = [n for n in nodes if _placed(n.valid, around)]
    kinds, per_entity, cap = cfg["neighbour_kinds"], cfg["neighbours_per_entity"], cfg["lines_per_clip"]
    group_of = {i: tuple(g) for g in graph.alias_groups() for i in g}

    accepted_entities = sorted({group_of[n.id] for n in nodes if n.status == "accepted"})
    accepted_found: list[list[tuple[Edge, Node, Node]]] = []
    for group in accepted_entities:
        by_edge = {e.id: (e, hub, o) for hub in (graph.nodes[i] for i in group if i not in only)
                   for e, o in graph.neighbors(hub.id, status=("accepted",))
                   if e.type != "alias_of" and o.kind in kinds and o.id not in group
                   and _placed(e.valid, around) and _placed(o.valid, around)}
        accepted_found.append([by_edge[k] for k in sorted(by_edge)])
    accepted_conn = Counter(i for found in accepted_found for i in {o.id for _, _, o in found})
    accepted_raw: list[Line] = []
    for group, links in zip(accepted_entities, accepted_found, strict=True):
        for hub in (graph.nodes[i] for i in group):
            if hub.summary and hub.status == "accepted":
                condition = (hub.subtitle or {}).get("condition") if hub.id in only else None
                text = (f"{graph.name(hub.id, 'display')}（{KIND[hub.kind]}）：{hub.summary}{_when(hub.valid, on)}"
                        + (f"（适用：{condition}）" if condition else ""))
                accepted_raw.append(Line(True, True, 1, max(s.at or "" for s in hub.sources), text, group))
        accepted_raw.extend(_ranked([_edge_line(graph, e, hub, o, accepted_conn[o.id], on)
                                     for e, hub, o in links])[:per_entity])
    accepted_lines = _ranked(accepted_raw)[:cap]

    all_entities = sorted({group_of[n.id] for n in nodes})
    clue_found: list[list[tuple[Edge, Node, Node]]] = []
    for group in all_entities:
        by_edge = {e.id: (e, hub, o) for hub in (graph.nodes[i] for i in group if i not in only)
                   for e, o in graph.neighbors(hub.id, status=("accepted", "candidate"))
                   if (e.type == "alias_of" or o.kind in kinds) and o.id not in group
                   and not (e.status == hub.status == o.status == "accepted" and e.type != "alias_of")
                   and _placed(e.valid, around) and _placed(o.valid, around)}
        clue_found.append([by_edge[k] for k in sorted(by_edge)])
    clue_conn = Counter(i for found in clue_found for i in {o.id for _, _, o in found})
    clue_raw: list[Line] = []
    stream_raw: list[Line] = []
    for group, links in zip(all_entities, clue_found, strict=True):
        for hub in (graph.nodes[i] for i in group):
            if (own := _own_line(graph, hub, on, stream=hub.id in named_by_stream)) is not None:
                (stream_raw if own.stream else clue_raw).append(replace(own, ids=group))
        clue_raw.extend(_ranked([_edge_line(graph, e, hub, o, clue_conn[o.id], on)
                                 for e, hub, o in links])[:CLUES_PER_ENTITY])
    clue_lines = _ranked(clue_raw)[:CLUES_PER_CLIP]
    return GraphContext(COMBINED, "", graph, tuple(nodes), tuple([*accepted_lines, *_ranked(stream_raw), *clue_lines]))


def writer_term_links(context: GraphContext, played: set[str], on: dt.date | None) -> str:
    """Outgoing, confirmed term connections for the writer only. Never expand the reading or blind glossary."""
    graph = context.graph
    if graph is None:
        return ""
    around = CrawlWindow.around(on) if on else None
    rows = []
    for term in context.mentioned:
        if term.id not in played or term.kind != "term" or term.status != "accepted":
            continue
        for edge, other in graph.neighbors(term.id, types=("related_to",)):
            if edge.from_id != term.id or other.kind != "term" or not edge.note:
                continue
            if not _placed(edge.valid, around) or not _placed(other.valid, around):
                continue
            rows.append(f"{term.names['display']} → {other.names['display']}：{edge.note}")
    return _section("读片认出的梗可以这样联想（仅供看片人接话，不能当作本片台词或事实，不合语境就不用）", rows)


def clip_day(ctx: Ctx) -> dt.date | None:
    """The day the clip was recorded (the clip record's recording_date), the day its news is placed against."""
    day = ctx.state.data.get("clip", {}).get("recording_date")
    return dt.date.fromisoformat(str(day)) if day else None


def read(ctx: Ctx, texts: Iterable[str], chat: Iterable[str] = (), *, meanings: bool = True) -> GraphContext:
    """Load the graph, find the entities `texts` name and build their background (no lines when it cannot be read).
    `chat` (the clip's danmaku) brings in circle terms only: viewers name what they see (「嗦面」 when the host cries,
    U430), while the people they name are not the clip's subject.  The game or work the session's own evidence names
    (session_work: room title, screen-text column) is one more named entity, whatever the subtitles say.  `meanings`: the
    terms named only for what they mean (`meant`) come too -- the title chain and the tags; step 3's references pass False,
    because there an accepted line is spelling authority and skips the web lookup (references.for_subtitles)."""
    from . import session_work

    texts, chat = list(texts), list(chat)
    loaded = load(ctx)
    if loaded.graph is None:
        return loaded
    stream = session_work.of_stream(ctx, loaded.graph)
    graph = stream.graph
    named = mentions(graph, texts)
    named += [p.node for p in nickname_pick.resolve(graph, [ln for t in texts for ln in t.splitlines()], participant_names(ctx.session))
              if p.node is not None and p.node.id not in {n.id for n in named}]   # a shared nickname: the person this clip means
    seen = {n.id for n in named}
    named += [n for n in mentions(graph, chat) if n.kind == "term" and n.id not in seen]
    seen = {n.id for n in named}
    named += [n for n in stream.nodes if n.id not in seen]
    seen = {n.id for n in named}
    only = [n for n in meant(graph, [*texts, *chat]) if n.id not in seen] if meanings else []   # a term's meaning, whatever detection says
    built = background(graph, [*named, *only], clip_day(ctx), stream={n.id for n in stream.nodes}, meaning_only={n.id for n in only})
    reason = f"{loaded.reason}；{stream.why}" if loaded.reason and stream.why else loaded.reason or stream.why
    return replace(loaded, graph=graph, reason=reason, mentioned=built.mentioned, lines=built.lines)


def for_clip(ctx: Ctx, track: Sequence[object]) -> GraphContext:
    """THE background read of a finished clip: `read` over its final subtitles and its chat.  The title chain (reading and
    writer), the tags and step 9's review all take it from here, so a term's meaning (钢镚: a low SC, from its node's
    summary) reaches each of them the same way (h1212-v3-finish-4 item 2: the review had no such block)."""
    from .name_consistency import danmaku_pool
    from .title_authority import subtitle_text

    return read(ctx, [subtitle_text(track)], chat=danmaku_pool(ctx.clip_dir))


REVIEW_HEAD = "## 圈内背景（频道知识图，与标题链读到的同一份）"


def review_section(ctx: Ctx, track: Sequence[object]) -> str:
    """Step 9's materials section: the title chain's background block for this clip (for_clip, GraphContext.block), or ""
    when the graph gives no lines."""
    block = for_clip(ctx, track).block()
    return f"{REVIEW_HEAD}\n{block}" if block else ""


def process_line(record: GraphRecord) -> str:
    """The one PROCESS line: how the graph was read, what it brought, what it saved from the web."""
    got = record["lines"]
    text = (f"知识图：{STATUS_TEXT[record['status']]}；本片提到 {len(record['mentioned'])} 个图中实体，"
            f"进入提示 {got['verified']} 行已认可、" + (f"{got['stream']} 行本场点名、" if got.get("stream") else "") + f"{got['clues']} 行线索")   # a record kept by an older run has no `stream`
    if record["skipped_search"]:
        text += "；图里已有而免于上网：" + "、".join(record["skipped_search"])
    return text + (f"（{record['reason']}）" if record["reason"] else "")
