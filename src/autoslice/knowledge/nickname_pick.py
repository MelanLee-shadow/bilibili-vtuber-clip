"""Which person a shared nickname means in one clip.

A nickname several people use (Graph.shared_nicknames) is settled in the graph for each of them; which one a line means
is decided here, from this clip's own context (维护者), and nowhere else:

- the people present (the session's participants) and the people named in the same or the neighbouring lines;
- a person named there who is linked in the graph (any accepted relation) to exactly one of the people the nickname
  can mean counts for that one, but less than the person being named;
- a nickname written right next to a person's name (a person's alias written right before a nickname they share with another) is read with that name alone: the
  other part of the pair is the context.

Nothing is chosen when the context is silent or names two of them equally: the answer is None, the literal stays as it
is, it is never expanded to a real name, and nothing is blocked because of it.  Generic: no channel words here.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .knowledge_graph import Graph, Node

NEIGHBOUR_LINES = 1       # lines on each side of the line that is read


@dataclass(frozen=True)
class Pick:
    line: int                 # index into the texts given to `resolve`
    surface: str              # the shared nickname as written
    node: Node | None         # the person it means here; None: the context does not say, the literal stays
    why: str                  # "present" | "named" | "linked" | "pair" | "" (not chosen)


def _stands(name: str, text: str) -> bool:
    if len(name) < 2:
        return False
    return name.casefold() in text.casefold() if name.isascii() else name in text


def _own_names(graph: Graph, node: Node, shared_surfaces: frozenset[str]) -> tuple[str, ...]:
    return tuple(n for n in graph.names_of(node.id) if n not in shared_surfaces)


def _score(graph: Graph, node: Node, others: Sequence[Node], shared_surfaces: frozenset[str],
           present: Sequence[str], texts: Sequence[str]) -> tuple[int, str]:
    """(2, why) the person is present or named; (1, "linked") a person who is, is linked to them; (0, "") nothing."""
    own = _own_names(graph, node, shared_surfaces)
    if any(p.casefold() == n.casefold() for p in present for n in own):
        return 2, "present"
    if any(_stands(n, t) for n in own for t in texts):
        return 2, "named"
    rivals = {o.id for o in others}
    neighbours = {o.id: o for _e, o in graph.neighbors(node.id, status=("accepted",)) if o.kind == "person"
                  and o.id != node.id and o.id not in rivals}
    for other in neighbours.values():
        names = _own_names(graph, other, shared_surfaces)
        if any(p.casefold() == n.casefold() for p in present for n in names) or any(
                _stands(n, t) for n in names for t in texts):
            return 1, "linked"
    return 0, ""


def pick(graph: Graph, surface: str, *, present: Iterable[str] = (), texts: Iterable[str] = ()) -> tuple[Node | None, str]:
    """(the person `surface` means given the people `present` and the neighbouring `texts`, why); (None, "") when the
    graph does not know it as a shared nickname or the context does not decide."""
    referents = [n for n in graph.referents(surface) if n.kind == "person"]
    if len(referents) < 2:
        return (referents[0], "only") if referents else (None, "")
    shared_surfaces = frozenset(s for nid in graph.shared_nicknames() for s in graph.nodes[nid].surfaces())
    people, lines = tuple(present), tuple(texts)
    scored = [(*_score(graph, n, [o for o in referents if o is not n], shared_surfaces, people, lines), n) for n in referents]
    best = max(score for score, _why, _n in scored)
    top = [(why, n) for score, why, n in scored if score == best]
    return (top[0][1], top[0][0]) if best and len(top) == 1 else (None, "")


def _paired(graph: Graph, surface: str, text: str, shared_surfaces: frozenset[str]) -> list[str]:
    """The names of other people written right against `surface` in `text` (her alias written right before or after the nickname)."""
    people = {s for n in graph.nodes.values() if n.kind == "person" and n.status == "accepted"
              for s in graph.names_of(n.id) if s not in shared_surfaces and len(s) >= 2 and s != surface}
    return [p for p in people if p + surface in text or surface + p in text]


def resolve(graph: Graph, texts: Sequence[str], present: Iterable[str] = ()) -> list[Pick]:
    """One Pick for every shared nickname written in `texts` (a line each).  Each line is read with the neighbouring
    lines and the people present; a pair written as one word is read with its other part only."""
    shared = graph.shared_nicknames()
    surfaces = sorted({s for nid in shared for s in graph.nodes[nid].surfaces() if len(s) >= 2}, key=lambda s: (-len(s), s))
    shared_surfaces = frozenset(surfaces)
    people = tuple(present)
    out: list[Pick] = []
    for i, text in enumerate(texts):
        for surface in surfaces:
            if not _stands(surface, text):
                continue
            if mates := _paired(graph, surface, text, shared_surfaces):
                node, why = pick(graph, surface, texts=mates)
                out.append(Pick(i, surface, node, "pair" if node else ""))
                continue
            near = texts[max(0, i - NEIGHBOUR_LINES): i + NEIGHBOUR_LINES + 1]
            node, why = pick(graph, surface, present=people, texts=[_without(t, surface) for t in near])
            out.append(Pick(i, surface, node, why))
    return out


def _without(text: str, surface: str) -> str:
    """The text with the nickname taken out, so that it never counts as naming the people it is shared by."""
    return text.replace(surface, " ")
