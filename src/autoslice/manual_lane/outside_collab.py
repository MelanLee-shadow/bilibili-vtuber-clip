"""Collaborators from outside the group who keep turning up in titles, room names and chat (维护者).

The community-name crawler reads the group's roster only, so a friend who streams with the host from outside it (and the
nicknames the viewers call them) was never looked up.  A person the observer saw, who the graph does not have, whose name a
stream title or the chat typed in at least `typed.min_sessions` live sessions, is a collaborator worth looking up: they go
to the crawler's seeds (references.offer_seeds), kind `collab_target`, and the news crawler takes their encyclopedia aliases
and the titles and comments of the clips they share with the host.  Generic: no channel words here.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from . import name_evidence

COLLAB_KIND = "collab_target"


def collab_targets(rows: Iterable[Mapping[str, Any]], *, in_graph: Iterable[str] = (), least: int = 2) -> list[str]:
    """The names of observed people outside the graph that titles or chat typed in at least `least` different sessions."""
    known = {n.casefold() for n in in_graph}
    out = []
    for row in rows:
        name = str(row.get("name") or "")
        if row.get("type") != "entity" or row.get("kind") != "person" or not name or name.casefold() in known:
            continue
        sessions = {t.session for t in name_evidence.typed_from(row.get("typed") or ()) if t.kind in ("title", "chat") and not t.own}
        if len(sessions) >= least and name not in out:
            out.append(name)
    return out


def seeded(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """The names of the crawler's seed rows (references.offer_seeds) that were offered as collaborators, newest first."""
    mine = [r for r in rows if isinstance(r, Mapping) and r.get("kind") == COLLAB_KIND and isinstance(r.get("name"), str) and r["name"].strip()]
    return list(dict.fromkeys(r["name"].strip() for r in sorted(mine, key=lambda r: str(r.get("seen") or ""), reverse=True)))
