"""Outside collaborators as crawl members of the community-name crawler and of the wiki reader (维护者).

The crawler's members are the group's roster, and a roster member needs an official-account source.  A friend who streams
with the host from outside the group has none, so their nicknames were never looked up.  The lane already decides who is a
collaborator worth looking up (manual_lane.outside_collab: an observed person, in at least `typed.min_sessions` sessions of
human-typed titles or chat) and offers them as crawler seeds of kind `collab_target`.  Here those names become members:

    members = roster members  ∪  collaborators (marked, never added to the roster)

A collaborator row has the roster member's shape so the crawler's search, comment and judge code reads it unchanged.  It
carries `collab: True` and an `entity_id` of `collab:<name>`; it has no official account (`official_mid` None, no
official sources), and `hosts` lists the host's names: only a video naming the host as well is evidence for the nickname,
so a stranger who happens to share the name is no source.  The roster itself is never touched: its hash, its member
count and its snapshot stay what the official-account crawler wrote.  Generic: no channel words here.
"""
from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TypedDict, cast

from src.autoslice.knowledge_graph import Graph, JsonValue

Roster = Sequence[Mapping[str, JsonValue]]
PREFIX = "collab:"
MAX_COLLABORATORS = 8       # per run: the newest seeds; the rest wait for the next run


class Collaborator(TypedDict):
    """A roster member's shape (what the crawler reads), without an official account, and marked."""
    entity_id: str
    canonical: str
    official_surfaces: list[str]
    aliases: list[str]
    official_mid: None
    affiliations: list[str]
    official_sources: list[str]
    collab: bool
    hosts: list[str]


def _spellings(member: Mapping[str, JsonValue]) -> list[str]:
    """A roster member's canonical name, official surfaces and aliases."""
    out: list[str] = []
    for field in ("canonical", "official_surfaces", "aliases"):
        value = member.get(field)
        out.extend(str(x) for x in (value if isinstance(value, list) else [value]) if x)
    return out


def key(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if unicodedata.category(c)[0] in {"L", "N"})


def is_collaborator(member: Mapping[str, JsonValue]) -> bool:
    return bool(member.get("collab"))


def names_from_seeds(path: Path | None) -> list[str]:
    """The collaborators the lane offered (its seeds file); [] when there is no file or it cannot be read."""
    from src.autoslice.manual_lane import outside_collab

    try:
        rows = json.loads(path.read_text(encoding="utf-8")) if path is not None else []
    except (OSError, ValueError):
        return []
    return outside_collab.seeded(rows) if isinstance(rows, list) else []


def members(names: Iterable[str], roster: Roster, hosts: Sequence[str], *, limit: int = MAX_COLLABORATORS) -> list[Collaborator]:
    """Collaborator rows for `names`, leaving out whoever the roster already has (a roster member is crawled as one) and the host."""
    if not [h for h in hosts if key(h)]:
        return []           # a collaborator is somebody the host streams with: no host name, nobody to look up
    taken = {key(s) for m in roster for s in _spellings(m)} | {key(h) for h in hosts}
    out: dict[str, Collaborator] = {}
    for name in names:
        if len(key(name)) >= 2 and key(name) not in taken and key(name) not in out and len(out) < limit:
            out[key(name)] = {"entity_id": PREFIX + name, "canonical": name, "official_surfaces": [name], "aliases": [], "official_mid": None,
                              "affiliations": [], "official_sources": [], "collab": True, "hosts": list(hosts)}
    return list(out.values())


def with_collaborators(roster: Mapping[str, JsonValue], collaborators: Sequence[Collaborator]) -> dict[str, JsonValue]:
    """The roster's snapshot with the collaborators after its members: the crawler's working view, never written back."""
    members = roster["members"]
    return {**roster, "members": [*(members if isinstance(members, list) else ()), *cast("list[JsonValue]", collaborators)]}


def host_names(owner: str, graph: Graph) -> list[str]:
    """The host's names: the profile's display name and every spelling of the graph's person (and alias group) it names."""
    nodes = [n for n in graph.find(owner) if n.status != "retired"]
    grouped = {i for g in graph.alias_groups() if any(n.id in g for n in nodes) for i in g}
    spellings = [owner, *(s for n in [*nodes, *(graph.nodes[i] for i in sorted(grouped))] for s in n.surfaces())]
    return list(dict.fromkeys(s for s in spellings if key(s)))


def for_host(seeds: Path | None, roster: Roster, owner: str, asset_root: Path, *, limit: int = MAX_COLLABORATORS) -> list[Collaborator]:
    """The collaborators to crawl beside `roster` for the host `owner`: the lane's seeds file (default: where the lane leaves
    it, which needs the lane's layout on this host: ImportError/OSError/ValueError say it is not) and the host's graph names."""
    from src.autoslice.knowledge.knowledge_graph import load_graph

    if seeds is None:
        from src.autoslice.manual_lane.references import seeds_path

        seeds = seeds_path()
    return members(names_from_seeds(seeds), roster, host_names(owner, load_graph(asset_root)), limit=limit)
