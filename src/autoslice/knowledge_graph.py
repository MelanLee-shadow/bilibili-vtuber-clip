"""Channel knowledge graph: one node per entity, typed edges between nodes.

Files (UTF-8, one JSON object per line, sorted by id, fixed key order, final newline):
  assets/<profile>/knowledge/nodes.jsonl   assets/<profile>/knowledge/edges.jsonl
Node keys: id "<kind>:<display name at creation>" (never renamed), kind, names, aliases,
  summary (may be ""), status, sources, optional valid, optional subtitle, optional pronoun
  (他 / 她 / 它: how captions refer to this entity; the pronoun rule lists the accepted ones).
  kind: person group project event term work character game community
  names: display (required) plus optional subtitle / official / tag = the spelling used for
    captions / the official account name / the upload tag. Different uses of one entity are
    different spellings of the same node, not different canonical names.
  aliases: legitimate other names. status: accepted | candidate | retired; only accepted
    nodes and edges may change caption spelling, candidates are hints only.
  sources: list of {kind: owner|official|crawler|search|ledger, ref, at (nullable)}.
  valid: {from, until}, each nullable. subtitle: object holding the remaining fields of
    this entity's row in the proper-noun table (see scripts/build_knowledge_graph.py).
Edge keys: id "<from>|<type>|<to>", type, from, to, optional note, status, sources, optional valid.
  type: member_of founded participates_in fan_name_of character_of alias_of related_to pairing_of
    (pairing_of: a CP / group name made of its members' names -> each member; the name is written with the
    members' own characters, never as a common word that sounds the same)
One spelling may belong to only one accepted node, unless the nodes are linked by alias_of.
"""
from __future__ import annotations

import json
from pathlib import Path

from .knowledge.knowledge_graph import JsonValue as JsonValue, EDGE_TYPES as EDGE_TYPES, NAME_USES as NAME_USES, NODE_KEYS as NODE_KEYS, EDGE_KEYS as EDGE_KEYS, NODE_OPTIONAL as NODE_OPTIONAL, EDGE_OPTIONAL as EDGE_OPTIONAL, NODES_FILE as NODES_FILE, EDGES_FILE as EDGES_FILE, GraphError as GraphError, Source as Source, Node as Node, Edge as Edge, _key as _key, Graph as Graph, validate_graph as validate_graph, load_graph as load_graph  # noqa: F401


def _validate(graph: Graph, node_ids: list[str], edge_ids: list[str]) -> None:
    validate_graph(graph, node_ids, edge_ids)


def _source_json(source: Source) -> dict[str, JsonValue]:
    return {"kind": source.kind, "ref": source.ref, "at": source.at}


def _valid_json(valid: dict[str, str | None] | None) -> JsonValue:
    if valid is None:
        return None
    out: dict[str, JsonValue] = {k: v for k, v in valid.items()}
    return out


def _ordered(keys: tuple[str, ...], values: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {k: values[k] for k in keys if k in values}


def _row(text_keys: tuple[str, ...], optional: tuple[str, ...], values: dict[str, JsonValue]) -> str:
    kept = {k: v for k, v in values.items() if k not in optional or v not in (None, "")}
    return json.dumps(_ordered(text_keys, kept), ensure_ascii=False) + "\n"


def dump_graph(graph: Graph, profile_root: Path) -> None:
    node_text = "".join(_row(NODE_KEYS, NODE_OPTIONAL, {
        "id": n.id, "kind": n.kind, "names": _ordered(NAME_USES, dict(n.names)), "aliases": list(n.aliases),
        "summary": n.summary, "status": n.status, "sources": [_source_json(s) for s in n.sources],
        "valid": _valid_json(n.valid), "subtitle": n.subtitle, "pronoun": n.pronoun}) for n in graph.nodes.values())
    edge_text = "".join(_row(EDGE_KEYS, EDGE_OPTIONAL, {
        "id": e.id, "type": e.type, "from": e.from_id, "to": e.to_id, "note": e.note, "status": e.status,
        "sources": [_source_json(s) for s in e.sources], "valid": _valid_json(e.valid)}) for e in graph.edges)
    root = Path(profile_root)
    (root / NODES_FILE).parent.mkdir(parents=True, exist_ok=True)
    (root / NODES_FILE).write_text(node_text, encoding="utf-8")
    (root / EDGES_FILE).write_text(edge_text, encoding="utf-8")
