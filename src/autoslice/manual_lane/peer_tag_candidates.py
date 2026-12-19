"""Tag candidates from the same-genre peers' published clips: one input of the tag tool's single content call.

频道主/U634: the tags of a 撒娇 clip follow the peers of the same genre (枝堇, 瑞娅): 「撒娇」「养」 and the like, the words the
circle really searches, beside the clip's own attraction words, and a content slot is not left empty when a qualified candidate
exists. The model that picks the tags sees only this clip; this module reads what the peers' clips of the same kind carry and
hands it over as CANDIDATES in the tag tool's reading (step7_tags.reading_for_tags). No model call is made here or added.

- The peers are the channel's, never the code's: the optional asset `peer_tag_sources.json` names groups; a group names the
 words of the title chain's reading that make a clip "of that kind", the words searched, and its peers as nodes of the channel's
 knowledge graph (the peer's names, aliases and fan names come from the graph's own relations). A channel without the asset is
 unchanged.
- A clip is of the kind when its reading (the main line, and the picked landings) uses one of the group's words. Another kind of
 clip asks nothing and gets nothing.
- The search is the one public Bilibili search (bilibili_lookup.BilibiliSearch.raw): "<peer> <word>", one page per peer and word.
 A row counts when it names the peer and carries one of the words; a candidate is a tag of such rows, with the number of DIFFERENT uploaders
 (`mid`) whose rows carry it. A name is never a candidate: the peers' names, aliases and fan names, any person/community/group/
 character of the graph, the proper-name layer's surfaces, and the rows' uploader names.
- The answer is kept in `tags/peer_candidates.json`, and reused when the clip's tags are made again (step 7 re-run, a title edit):
 no second search, and the prompt does not drift under the model-call checkpoint. A search that failed is kept as FAILED and asked
 again next time; step 7 completes without candidates and says so (`process_lines`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from src.autoslice.knowledge_graph import Graph, load_graph
from src.autoslice.net.bounded_http import CrawlError
from src.autoslice.upload_tag_policy import UploadTagPolicy, known_proper_surfaces, load_selected_upload_tag_policy

from . import channel
from .bilibili_lookup import BilibiliSearch, plain
from .work_lookup import FAILED

ASSET = "peer_tag_sources.json"
SCHEMA = "peer-tag-sources.v1"
STORED = "tags/peer_candidates.json"
MAX_QUERIES = 6                  # searches one clip may make, over all groups
MIN_UPLOADERS = 2                # a word one uploader used is that uploader's habit, not the genre's
MAX_CANDIDATES = 10
PACE_SECONDS = 1.5               # between two searches (the public endpoint is rate limited)
NAME_KINDS = ("person", "community", "group", "character")

Search = Callable[[str], Sequence[Any]]            # the search's own rows (BilibiliSearch.raw)


class Candidate(TypedDict):
    tag: str
    uploaders: int               # how many DIFFERENT uploaders' same-kind clips carry it


class Failure(TypedDict):
    query: str
    error: str


class GroupRecord(TypedDict):
    name: str
    status: str                  # OK, NO_RESULT (asked, nothing qualified), FAILED (every search failed)
    query_words: list[str]
    peers: list[str]
    rows_used: int
    failed: list[Failure]
    candidates: list[Candidate]


class Record(TypedDict):
    queried_at: str
    groups: list[GroupRecord]


class PeerSourcesError(ValueError):
    """The channel's peer_tag_sources.json is not usable."""


@dataclass(frozen=True)
class Peer:
    search: str                  # what the search is asked with
    names: tuple[str, ...]       # every spelling of the peer and its fan names (never a candidate, nor part of one)


@dataclass(frozen=True)
class Group:
    name: str
    reading_words: tuple[str, ...]
    query_words: tuple[str, ...]
    peers: tuple[Peer, ...]
    exclude_tags: tuple[str, ...]
    digest: str                  # of the group's config row: a stored answer is only reused for the same row


def _strings(value: object, label: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if (not isinstance(value, list) or (not value and not allow_empty)
            or not all(isinstance(v, str) and v.strip() for v in value)):
        raise PeerSourcesError(f"{label} must be a list of non-empty strings")
    return tuple(v.strip() for v in value)


def _peer(row: object, graph: Graph, label: str) -> Peer:
    if not isinstance(row, dict) or set(row) != {"node", "search"}:
        raise PeerSourcesError(f"{label} must be {{node, search}}")
    node = graph.nodes.get(str(row["node"]))
    if node is None or node.status != "accepted":
        raise PeerSourcesError(f"{label}.node {row['node']!r} must be an accepted node of the channel's knowledge graph")
    names = graph.names_of(node.id)
    if row["search"] not in names:
        raise PeerSourcesError(f"{label}.search {row['search']!r} is not a spelling of {node.id}")
    fans = [s for _, fan in graph.neighbors(node.id, types=("fan_name_of",)) for s in fan.surfaces()]
    return Peer(search=str(row["search"]), names=tuple(dict.fromkeys((*names, *fans))))


def load_groups(graph: Graph, path: Path | None = None) -> tuple[Group, ...]:
    """The channel's groups; () when the channel has no such asset."""
    path = path or channel.asset(ASSET)
    if not path.is_file():
        return ()
    doc = json.loads(path.read_text(encoding="utf-8"))
    rows = doc.get("groups") if isinstance(doc, dict) else None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(rows, list) or not rows:
        raise PeerSourcesError(f"{path}: schema {SCHEMA} and a non-empty groups list")
    keys = {"name", "reading_words", "query_words", "peers", "exclude_tags"}
    groups = []
    for i, row in enumerate(rows):
        label = f"{path.name} groups[{i}]"
        if not isinstance(row, dict) or set(row) != keys or not isinstance(row["name"], str):
            raise PeerSourcesError(f"{label} needs exactly {sorted(keys)} (name a string)")
        if not isinstance(row["peers"], list) or not row["peers"]:
            raise PeerSourcesError(f"{label}.peers must be a non-empty list")
        groups.append(Group(
            name=row["name"].strip(), reading_words=_strings(row["reading_words"], f"{label}.reading_words"),
            query_words=_strings(row["query_words"], f"{label}.query_words"), peers=tuple(_peer(p, graph, f"{label}.peers[{j}]") for j, p in enumerate(row["peers"])),
            exclude_tags=_strings(row["exclude_tags"], f"{label}.exclude_tags", allow_empty=True),
            digest=hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]))
    if sum(len(g.peers) * len(g.query_words) for g in groups) > MAX_QUERIES:
        raise PeerSourcesError(f"{path.name}: more than {MAX_QUERIES} searches for one clip")
    return tuple(groups)


def _kind_text(reading: Any) -> str:
    """What the title chain read as the clip's attraction: its main line and the picked landings (not the side topics)."""
    landings = [row for row in reading.get("landings") or [] if isinstance(row, dict) and row.get("picked")]
    return "\n".join([str(reading.get("main_line") or ""), *(f"{row.get('quote', '')} {row.get('why', '')}" for row in landings)])


def applies(group: Group, reading: Any) -> bool:
    text = _kind_text(reading) if reading else ""
    return any(word in text for word in group.reading_words)


def _excluded(tag: str, group: Group, *, names: set[str], peer_names: tuple[str, ...], surfaces: Sequence[str], uploaders: set[str],
              policy: UploadTagPolicy) -> bool:
    key = tag.casefold()
    if (not tag or len(tag) > policy.max_dynamic_tag_chars or tag in policy.banned_content_tags
            or key in {t.casefold() for t in (*policy.base_tags, *group.exclude_tags)} or key in names or key in uploaders):
        return True
    if any(n.casefold() in key for n in peer_names if len(n) >= 2) or key in {n.casefold() for n in peer_names}:
        return True
    return tag not in policy.theme_allowed and any(s.casefold() in key for s in surfaces if len(s) >= 2)


def _search_group(group: Group, search: Search, sleep: Callable[[float], None], graph: Graph, policy: UploadTagPolicy,
                  first: bool) -> GroupRecord:
    peer_names = tuple(dict.fromkeys(n for p in group.peers for n in p.names))
    names = {s.casefold() for n in graph.nodes.values() if n.status == "accepted" and n.kind in NAME_KINDS for s in n.surfaces()}
    surfaces = known_proper_surfaces(policy)
    uploaders: dict[str, set[str]] = {}          # tag -> distinct uploaders
    shown: dict[str, str] = {}                   # tag key -> first spelling
    seen: set[str] = set()
    failed: list[Failure] = []
    rows_used, asked = 0, 0
    author_names: set[str] = set()
    for i, (peer, word) in enumerate((p, w) for p in group.peers for w in group.query_words):
        query = f"{peer.search} {word}"
        if i or not first:
            sleep(PACE_SECONDS)
        asked += 1
        try:
            found = search(query)
        except (CrawlError, OSError, ValueError) as exc:
            failed.append({"query": query, "error": f"{type(exc).__name__}: {exc}"[:300]})
            continue
        for row in found:
            bvid = str(row.get("bvid") or "")
            title, tag_line, author = plain(row.get("title")), plain(row.get("tag")), plain(row.get("author"))
            who = str(row.get("mid") or author)
            hay = f"{title} {tag_line} {author}".casefold()
            if (not bvid or bvid in seen or not who or not any(w.casefold() in f"{title} {tag_line}".casefold() for w in group.query_words)
                    or not any(n.casefold() in hay for n in peer.names)):
                continue
            seen.add(bvid)
            rows_used += 1
            author_names.add(author.casefold())
            for tag in dict.fromkeys(t.strip() for t in tag_line.split(",")):
                if tag:
                    shown.setdefault(tag.casefold(), tag)
                    uploaders.setdefault(tag.casefold(), set()).add(who)
    ranked = sorted((k for k, who in uploaders.items() if len(who) >= MIN_UPLOADERS
                     and not _excluded(shown[k], group, names=names, peer_names=peer_names, surfaces=surfaces,
                                       uploaders=author_names, policy=policy)),
                    key=lambda k: (-len(uploaders[k]), list(uploaders).index(k)))[:MAX_CANDIDATES]
    status = FAILED if failed and len(failed) == asked else "OK" if ranked else "NO_RESULT"
    return {"name": group.name, "status": status, "query_words": list(group.query_words), "peers": [p.search for p in group.peers],
            "rows_used": rows_used, "failed": failed, "candidates": [{"tag": shown[k], "uploaders": len(uploaders[k])} for k in ranked]}


def for_clip(clip_dir: Path, reading: Any, *, search: Search | None = None,
             sleep: Callable[[float], None] = time.sleep) -> Record | None:
    """The record for this clip's tags, or None when no group of the channel applies to it (no asset, or another kind of clip:
    nothing was asked, nothing is said).  An answer stored for the same groups is reused unless it failed."""
    if not channel.asset(ASSET).is_file():
        return None
    graph = load_graph(channel.ASSETS)
    groups = [g for g in load_groups(graph) if applies(g, reading)]
    if not groups:
        return None
    fingerprint = ",".join(g.digest for g in groups)
    stored = clip_dir / STORED
    if stored.is_file():
        old = json.loads(stored.read_text(encoding="utf-8"))
        if old.get("fingerprint") == fingerprint and all(g["status"] != FAILED for g in old["record"]["groups"]):
            record_old: Record = old["record"]
            return record_old
    policy = load_selected_upload_tag_policy()
    ask = search or BilibiliSearch().raw
    record: Record = {"queried_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                      "groups": [_search_group(g, ask, sleep, graph, policy, first=i == 0) for i, g in enumerate(groups)]}
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_text(json.dumps({"fingerprint": fingerprint, "record": record}, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def process_lines(record: Record | None) -> list[str]:
    """What step 7 says of it: the candidates offered, or that none was found and why (never silent)."""
    lines = []
    for g in record["groups"] if record else []:
        head = f"同类同行候选（{g['name']}：{'、'.join(g['peers'])} 的「{'」「'.join(g['query_words'])}」片）"
        if g["status"] == "OK":
            offered = "、".join(f"{c['tag']}（{c['uploaders']} 位投稿者）" for c in g["candidates"])
            lines.append(f"{head}：{offered}；只供参考，选不选按本片字幕")
        elif g["status"] == "NO_RESULT":
            lines.append(f"{head}：没有合格候选（取到 {g['rows_used']} 条同类片，用同一词的投稿者不足 {MIN_UPLOADERS} 位或皆为专名）")
        else:
            lines.append(f"{head}：没查到，标签照常生成（{'；'.join(f['query'] + ' ' + f['error'] for f in g['failed'])}）")
        if g["status"] != FAILED and g["failed"]:
            lines.append(f"{head}：有查询失败：{'；'.join(f['query'] + ' ' + f['error'] for f in g['failed'])}")
    return lines
