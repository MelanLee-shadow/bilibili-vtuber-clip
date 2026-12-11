"""搬自旧模块 autoslice.knowledge_graph：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/knowledge.json)。"""

from __future__ import annotations
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path


JsonValue = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]


NODE_KINDS = ("person", "group", "project", "event", "term", "work", "character", "game", "community")


EDGE_TYPES = ("member_of", "founded", "participates_in", "fan_name_of", "character_of", "alias_of",
              "related_to", "pairing_of")


STATUSES = ("accepted", "candidate", "retired")


SOURCE_KINDS = ("owner", "official", "crawler", "search", "ledger")


NAME_USES = ("display", "subtitle", "official", "tag")


NODE_KEYS = ("id", "kind", "names", "aliases", "summary", "status", "sources", "valid", "subtitle", "pronoun")


PRONOUNS = ("他", "她", "它")


EDGE_KEYS = ("id", "type", "from", "to", "note", "status", "sources", "valid")


NODE_OPTIONAL = ("valid", "subtitle", "pronoun")


EDGE_OPTIONAL = ("note", "valid")


NODES_FILE = "knowledge/nodes.jsonl"


EDGES_FILE = "knowledge/edges.jsonl"


class GraphError(ValueError):
    """The graph files violate the format defined in the module docstring."""


@dataclass(frozen=True)
class Source:
    kind: str
    ref: str
    at: str | None = None


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    names: dict[str, str]
    aliases: tuple[str, ...]
    summary: str
    status: str
    sources: tuple[Source, ...]
    valid: dict[str, str | None] | None = None
    subtitle: dict[str, JsonValue] | None = None
    pronoun: str | None = None

    def surfaces(self) -> tuple[str, ...]:
        return (*self.names.values(), *self.aliases)


@dataclass(frozen=True)
class Edge:
    id: str
    type: str
    from_id: str
    to_id: str
    status: str
    sources: tuple[Source, ...]
    note: str | None = None
    valid: dict[str, str | None] | None = None


def _key(surface: str) -> str:
    return surface.casefold() if surface.isascii() else surface


class Graph:
    def __init__(self, nodes: Iterable[Node], edges: Iterable[Edge]) -> None:
        self.nodes = {node.id: node for node in sorted(nodes, key=lambda n: n.id)}
        self.edges = tuple(sorted(edges, key=lambda e: e.id))
        self._index: dict[str, list[Node]] = defaultdict(list)
        for node in self.nodes.values():
            for surface in dict.fromkeys(_key(s) for s in node.surfaces()):
                self._index[surface].append(node)

    def find(self, surface: str) -> list[Node]:
        return list(self._index.get(_key(surface), ()))

    def neighbors(self, node_id: str, *, types: Sequence[str] | None = None,
                  status: Sequence[str] = ("accepted",)) -> list[tuple[Edge, Node]]:
        found = []
        for edge in self.edges:
            if node_id not in (edge.from_id, edge.to_id) or edge.status not in status:
                continue
            if types is not None and edge.type not in types:
                continue
            other = self.nodes[edge.to_id if edge.from_id == node_id else edge.from_id]
            if other.status in status:
                found.append((edge, other))
        return found

    def name(self, node_id: str, use: str) -> str:
        if use not in NAME_USES:
            raise ValueError(f"unknown name use: {use!r}")
        names = self.nodes[node_id].names
        return names.get(use) or names["display"]

    def _accepted_alias_pairs(self) -> list[tuple[str, str]]:
        return [(e.from_id, e.to_id) for e in self.edges
                if e.type == "alias_of" and e.status == "accepted"
                and self.nodes[e.from_id].status == "accepted" and self.nodes[e.to_id].status == "accepted"]

    def shared_nicknames(self) -> dict[str, tuple[str, ...]]:
        """The nicknames several different people use: {the nickname's node id: the people's node ids}.  Each
        nickname-to-person link is settled; only the literal is shared (维护者)."""
        return alias_structure(self.nodes, self._accepted_alias_pairs())[1]

    def alias_groups(self) -> list[list[str]]:
        """Connected components of accepted nodes linked by accepted alias_of edges.  A shared nickname (alias_of to
        several people who are not one person) joins none of them: it is a group of its own, the people stay apart."""
        parent = alias_structure(self.nodes, self._accepted_alias_pairs())[0]
        groups: dict[str, list[str]] = defaultdict(list)
        for node_id in self.nodes:
            groups[parent[node_id]].append(node_id)
        return sorted(groups.values())

    def referents(self, surface: str) -> list[Node]:
        """The accepted people (principal node of each alias group) a spelling stands for: one for an ordinary name or
        alias, several for a shared nickname.  Nothing here chooses among them (see nickname_pick)."""
        group_of = {i: g for g in self.alias_groups() for i in g}
        alias_from = {a for a, _ in self._accepted_alias_pairs()}
        shared = self.shared_nicknames()
        found: dict[str, Node] = {}
        for node in self.find(surface):
            if node.status != "accepted":
                continue
            for owner in (shared.get(node.id) or (node.id,)):
                members = group_of[owner]
                head = min((m for m in members if m not in alias_from), default=members[0])
                found[head] = self.nodes[head]
        return sorted(found.values(), key=lambda n: n.id)

    def nodes_surfaces(self) -> set[str]:
        """Every spelling any live node of the graph carries."""
        return {s for n in self.nodes.values() if n.status != "retired" for s in n.surfaces()}

    def names_of(self, node_id: str) -> tuple[str, ...]:
        """Every accepted spelling of one person: the node's own and those of the nodes that are an alias of it,
        shared nicknames included."""
        via = [self.nodes[a] for a, b in self._accepted_alias_pairs() if b == node_id]
        return tuple(dict.fromkeys(s for n in (self.nodes[node_id], *via) for s in n.surfaces()))


def alias_structure(node_ids: Iterable[str], pairs: Sequence[tuple[str, str]]) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """(union-find root of every node, shared nicknames) for accepted alias_of `pairs` (from, to).  A node with one
    target joins it.  A node with several targets joins them only when they are one person already (tied by the
    single-target links); otherwise it is a shared nickname: it ties nobody, and {it: its targets} is reported."""
    parent = {i: i for i in node_ids}

    def root(i: str) -> str:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    targets: dict[str, list[str]] = defaultdict(list)
    for a, b in pairs:
        targets[a].append(b)
    for a, bs in targets.items():
        if len(set(bs)) == 1:
            parent[root(a)] = root(bs[0])
    shared: dict[str, tuple[str, ...]] = {}
    for a, bs in sorted(targets.items()):
        people = sorted({root(b) for b in bs})
        if len(set(bs)) > 1 and len(people) == 1:
            parent[root(a)] = people[0]
        elif len(people) > 1:
            shared[a] = tuple(sorted(set(bs)))
    return {i: root(i) for i in parent}, shared


def _fail(where: str, message: str) -> GraphError:
    return GraphError(f"{where}: {message}")


def _text(value: object, where: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or not (value or empty):
        raise _fail(where, "must be a non-empty string")
    return value


def _choice(value: object, allowed: tuple[str, ...], where: str) -> str:
    text = _text(value, where)
    if text not in allowed:
        raise _fail(where, f"{text!r} not in {allowed}")
    return text


def _record(line: str, where: str, keys: tuple[str, ...], optional: tuple[str, ...]) -> dict[str, JsonValue]:
    raw = json.loads(line)
    if not isinstance(raw, dict):
        raise _fail(where, "must be a JSON object")
    missing = [k for k in keys if k not in optional and k not in raw]
    unknown = [k for k in raw if k not in keys]
    if missing or unknown:
        raise _fail(where, f"missing keys {missing}, unknown keys {unknown}")
    return raw


def _sources(value: JsonValue, where: str) -> tuple[Source, ...]:
    if not isinstance(value, list) or not value:
        raise _fail(where, "sources must be a non-empty list")
    out = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"kind", "ref", "at"}:
            raise _fail(where, "each source needs exactly kind, ref, at")
        at = None if item["at"] is None else _text(item["at"], where)
        out.append(Source(_choice(item["kind"], SOURCE_KINDS, where), _text(item["ref"], where), at))
    return tuple(out)


def _valid(value: JsonValue, where: str) -> dict[str, str | None] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"from", "until"}:
        raise _fail(where, "valid needs exactly from, until")
    return {k: None if v is None else _text(v, where) for k, v in value.items()}


def _node(line: str, where: str) -> Node:
    raw = _record(line, where, NODE_KEYS, NODE_OPTIONAL)
    names = raw["names"]
    if not isinstance(names, dict) or "display" not in names or not set(names) <= set(NAME_USES):
        raise _fail(where, "names needs display and only display/subtitle/official/tag")
    aliases = raw["aliases"]
    if not isinstance(aliases, list):
        raise _fail(where, "aliases must be a list")
    subtitle = raw.get("subtitle")
    if subtitle is not None and not isinstance(subtitle, dict):
        raise _fail(where, "subtitle must be an object")
    return Node(
        id=_text(raw["id"], where), kind=_choice(raw["kind"], NODE_KINDS, where),
        names={k: _text(v, where) for k, v in names.items()},
        aliases=tuple(_text(a, where) for a in aliases), summary=_text(raw["summary"], where, empty=True),
        status=_choice(raw["status"], STATUSES, where), sources=_sources(raw["sources"], where),
        valid=_valid(raw.get("valid"), where), subtitle=subtitle,
        pronoun=_choice(raw["pronoun"], PRONOUNS, where) if "pronoun" in raw else None)


def _edge(line: str, where: str) -> Edge:
    raw = _record(line, where, EDGE_KEYS, EDGE_OPTIONAL)
    note = raw.get("note")
    return Edge(
        id=_text(raw["id"], where), type=_choice(raw["type"], EDGE_TYPES, where),
        from_id=_text(raw["from"], where), to_id=_text(raw["to"], where),
        status=_choice(raw["status"], STATUSES, where), sources=_sources(raw["sources"], where),
        note=None if note is None else _text(note, where), valid=_valid(raw.get("valid"), where))


def _lines(path: Path) -> list[tuple[str, str]]:
    return [(f"{path.name}:{n}", line) for n, line in enumerate(path.read_text("utf-8").splitlines(), 1)
            if line.strip()]


def read_nodes(path: Path) -> list[Node]:
    """Read and parse all node records from a JSONL file."""
    return [_node(line, where) for where, line in _lines(path)]


def read_edges(path: Path) -> list[Edge]:
    """Read and parse all edge records from a JSONL file."""
    return [_edge(line, where) for where, line in _lines(path)]


def check_unique_ids(kind: str, ids: Sequence[str]) -> None:
    """Raise GraphError if `ids` contains any duplicate id within one source."""
    seen: set[str] = set()
    dups: set[str] = set()
    for item in ids:
        if item in seen:
            dups.add(item)
        else:
            seen.add(item)
    if dups:
        raise GraphError(f"duplicate {kind} ids: {sorted(dups)}")


def validate_edge_id(edge: Edge) -> None:
    """Raise GraphError if `edge.id` does not match `<from>|<type>|<to>`."""
    if edge.id != f"{edge.from_id}|{edge.type}|{edge.to_id}":
        raise _fail(edge.id, "edge id must be <from>|<type>|<to>")


def validate_graph(
    graph: Graph,
    node_ids: Sequence[str] | None = None,
    edge_ids: Sequence[str] | None = None,
) -> None:
    """Validate id uniqueness, edge id/endpoints, and accepted spelling uniqueness."""
    check_unique_ids("node", list(graph.nodes) if node_ids is None else node_ids)
    check_unique_ids("edge", [e.id for e in graph.edges] if edge_ids is None else edge_ids)
    for edge in graph.edges:
        validate_edge_id(edge)
        for end in (edge.from_id, edge.to_id):
            if end not in graph.nodes:
                raise _fail(edge.id, f"endpoint {end!r} is not a node")
        if edge.type == "character_of" and (
            graph.nodes[edge.from_id].kind != "character" or graph.nodes[edge.to_id].kind != "work"
        ):
            raise _fail(edge.id, "character_of edge must go from character to work")
    group_of = {nid: i for i, group in enumerate(graph.alias_groups()) for nid in group}
    clashes = []
    for surface, nodes in graph._index.items():
        accepted = [n for n in nodes if n.status == "accepted"]
        if len({group_of[n.id] for n in accepted}) > 1:
            clashes.append(f"{surface!r}: {[n.id for n in accepted]}")
    if clashes:
        raise GraphError("one spelling in several accepted nodes without alias_of: " + "; ".join(clashes))


def load_graph(profile_root: Path) -> Graph:
    node_rows = read_nodes(Path(profile_root) / NODES_FILE)
    edge_rows = read_edges(Path(profile_root) / EDGES_FILE)
    graph = Graph(node_rows, edge_rows)
    validate_graph(graph, [n.id for n in node_rows], [e.id for e in edge_rows])
    return graph
