"""Read bounded person-wiki pages and turn grounded names into community relations.

The caller supplies the Search Router and model functions; this module does not own either transport.
Its cache lives beside, not inside, the replaceable runtime graph directory.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from src.autoslice.community_name_graph import Relation
from src.autoslice.knowledge_graph import Graph, JsonValue, Node, _key

CONFIG_FILE = "community_name_wiki_sources.v1.json"
CONFIG_SCHEMA = "vtuber-slice.community-name-wiki-sources.v1"
PROMPT_FILE = "prompts/community_name_wiki.txt"
CACHE_FILE = "community_name_wiki_cache.json"
CACHE_SCHEMA = "vtuber-slice.community-name-wiki-cache.v1"
ROTATION_FILE = "community_name_wiki_rotation.json"
ROTATION_SCHEMA = "vtuber-slice.community-name-wiki-rotation.v1"
WANTED_REFRESH_DAYS = 7  # a person the clips name is read again at most once a week
_WANTED_SPLIT = re.compile(r"\s*/\s*|[（(][^）)]*[）)]")
_REVISION = re.compile(r"(?:本页面|此页面|页面)?(?:最后|上次)(?:编辑|修订|修改)于?\s*[:：]?\s*[^\n。]{4,80}")


@dataclass(frozen=True)
class Subject:
    entity_id: str
    canonical: str
    spellings: tuple[str, ...]
    priority: int


def _names(member: Mapping[str, JsonValue]) -> tuple[str, ...]:
    return tuple(str(value) for value in (member.get("canonical"), *(member.get("official_surfaces") or []),
                                          *(member.get("aliases") or [])) if value)


def subjects(owner: str, graph: Graph, people: Sequence[Mapping[str, JsonValue]]) -> list[Subject]:
    """Owner first on ties, then graph people, then registry members; do not repeat a known alias group."""
    active = [n for n in graph.nodes.values() if n.kind in ("person", "character") and n.status != "retired"]
    groups = {node_id: tuple(group) for group in graph.alias_groups() for node_id in group}
    # alias_of points from the alternate name to the person's principal node.
    aliases = {e.from_id for e in graph.edges if e.type == "alias_of" and e.status != "retired"
               and e.from_id in graph.nodes and e.to_id in graph.nodes
               and graph.nodes[e.from_id].status != "retired" and graph.nodes[e.to_id].status != "retired"
               and graph.nodes[e.to_id].kind in ("person", "character")}
    seen_groups: set[tuple[str, ...]] = set()
    seen_members: set[str] = set()
    result: list[Subject] = []

    def add(canonical: str, node: Node | None, priority: int, member: Mapping[str, JsonValue] | None = None) -> None:
        group = groups.get(node.id, (node.id,)) if node else ()
        if group and group in seen_groups:
            return
        spellings = set(node.surfaces() if node else (canonical,))
        if group:
            spellings.update(s for nid in group for s in graph.nodes[nid].surfaces())
        if member is None:
            hits = [m for m in people if spellings.intersection(_names(m))]
            member = hits[0] if len(hits) == 1 else None
        member_id = str(member.get("entity_id") or "") if member else ""
        if member_id and member_id in seen_members:
            return
        if member:
            spellings.update(_names(member))
        entity_id = member_id or (f"graph:{node.id}" if node else f"wiki:{canonical}")
        result.append(Subject(entity_id, canonical, tuple(sorted(spellings)), priority))
        if group:
            seen_groups.add(group)
        if member_id:
            seen_members.add(member_id)

    owner_hits = [n for n in graph.find(owner) if n in active]
    owner_node = next((n for n in owner_hits if n.id not in aliases), owner_hits[0] if owner_hits else None)
    add(owner, owner_node, 0)
    for node in active:
        if node.id not in aliases:
            add(node.names["display"], node, 1)
    for member in people:
        canonical = member.get("canonical")
        if isinstance(canonical, str) and canonical:
            # A registry member already represented by one graph node is the same person, not another page.
            hits = [n for n in active if set(n.surfaces()).intersection(_names(member))]
            if len({groups.get(n.id, (n.id,)) for n in hits}) == 1 and hits:
                add(hits[0].names["display"], hits[0], 2, member)
            else:
                add(canonical, None, 2, member)
    return result


def _identity(graph: Graph, node: Node) -> Node | None:
    """Follow active alias edges to a single person or character."""
    seen: set[str] = set()
    while node.id not in seen:
        seen.add(node.id)
        targets = [target for edge, target in graph.neighbors(
            node.id, types=("alias_of",), status=("accepted", "candidate")
        ) if edge.from_id == node.id and target.kind in ("person", "character")]
        if len(targets) != 1:
            return None if targets else node
        node = targets[0]
    return None


def _member(name: str, graph: Graph, people: Sequence[Mapping[str, JsonValue]], entity_id: str | None = None
            ) -> tuple[str, str, set[str]] | str:
    rows = [m for m in people if m["entity_id"] == entity_id]
    rows = rows or [m for m in people if _key(name) in {_key(s) for s in _names(m)}]
    roster = rows[0] if len(rows) == 1 else None
    registered = _names(roster) if roster is not None else []

    def hits(names: Sequence[str]) -> list[Node]:
        return [n for spelling in names for n in graph.find(spelling)
                if n.status != "retired" and n.kind in ("person", "character")]

    matches = hits((name,))
    if entity_id is not None and entity_id.startswith("graph:"):
        identified = graph.nodes.get(entity_id.removeprefix("graph:"))
        if identified is not None and identified.status != "retired" and identified.kind in ("person", "character"):
            matches = [identified]
    matches = matches or hits(registered)
    if matches:
        resolved = [_identity(graph, n) for n in matches]
        targets = {n.id: n for n in resolved if n is not None}
        if len(targets) != 1 or None in resolved:
            return f"图中姓名有歧义：{name}"
        node, = targets.values()
        group = next(ids for ids in graph.alias_groups() if node.id in ids)
        spellings = [s for match in (*matches, *(graph.nodes[i] for i in group)) for s in match.surfaces()]
        return f"graph:{node.id}", node.names["display"], set("".join((name, *registered, *spellings)))
    if len(rows) > 1:
        return f"名册姓名有歧义：{name}"
    canonical = str(roster["canonical"]) if roster is not None else name
    if f"person:{canonical}" in graph.nodes:
        return f"人物节点已占用：person:{canonical}"
    entity = str(roster["entity_id"]) if roster is not None else f"wiki:{canonical}"
    return entity, canonical, set("".join((name, *registered)))


def explicit_pair(rel: Relation, graph: Graph, people: Sequence[Mapping[str, JsonValue]]
                  ) -> tuple[Relation, Relation] | str:
    """Return one relation per named member, or why the pair cannot be folded."""
    partner = rel.get("partner")
    if not partner:
        return "缺少百科明确点名的另一位成员"
    subject = _member(rel["canonical"], graph, people, rel["entity_id"])
    other = _member(partner, graph, people)
    if isinstance(subject, str):
        return subject
    if isinstance(other, str):
        return other
    if subject[0] == other[0] or subject[1] == other[1]:
        return "另一位成员指向本人"
    written = {char for char in rel["surface"] if char.isalnum()}
    lacking = [name for name, member in ((rel["canonical"], subject), (partner, other)) if not written & member[2]]
    if lacking:
        return f"不含成员的字：{'、'.join(lacking)}"
    return (Relation(rel, entity_id=subject[0], canonical=subject[1]),
            Relation(rel, entity_id=other[0], canonical=other[1]))


def _allowed(url: str, hosts: Sequence[str]) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname in hosts and parts.port is None
                and parts.username is None and parts.password is None)
    except ValueError:
        return False


def _config(path: Path) -> tuple[list[str], int]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema_version") != CONFIG_SCHEMA:
        raise ValueError(f"{path}: invalid wiki sources schema")
    hosts, limit = doc.get("wiki_source_hosts"), doc.get("wiki_page_limit")
    if (not isinstance(hosts, list) or not hosts or any(not isinstance(h, str) or not h for h in hosts)
            or type(limit) is not int or not 0 <= limit <= 128):
        raise ValueError(f"{path}: invalid wiki hosts or page limit")
    if any(not _allowed(f"https://{h}/", hosts) for h in hosts):
        raise ValueError(f"{path}: invalid wiki host")
    return hosts, limit


def _cache(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": CACHE_SCHEMA, "pages": {}}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(doc, dict) or doc.get("schema_version") != CACHE_SCHEMA
            or not isinstance(doc.get("pages"), dict)):
        raise ValueError(f"{path}: invalid wiki cache")
    return doc


def _rotation(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": ROTATION_SCHEMA, "attempts": {}, "urls": {}, "sequence": 0}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(doc, dict) or doc.get("schema_version") != ROTATION_SCHEMA
            or any(not isinstance(doc.get(k), dict) for k in ("attempts", "urls"))
            or type(doc.get("sequence")) is not int):
        raise ValueError(f"{path}: invalid wiki rotation")
    return doc


def _save(path: Path, cache: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _answer(raw: str, page: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Reject invented quotes and names mechanically, including on a cached answer."""
    match = re.search(r"\{.*\}", raw, re.S)
    doc = json.loads(match.group(0) if match else raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("relations"), list):
        raise ValueError("wiki response has no relations list")
    accepted, rejected = [], []
    for row in doc["relations"]:
        if not isinstance(row, dict):
            rejected.append({"name": "", "why": "not a relation object"})
            continue
        name, kind, quote_text, partner = (row.get(k) for k in ("name", "kind", "quote", "partner"))
        name = name.strip() if isinstance(name, str) else ""
        partner = partner.strip() if isinstance(partner, str) else ""
        why = None
        if not name or kind not in ("pairing", "nickname") or not isinstance(quote_text, str) or not quote_text:
            why = "invalid name, kind or quote"
        elif quote_text not in page:
            why = "quote not in page"
        elif name not in quote_text:
            why = "name not in quote"
        elif kind == "pairing" and (not partner or partner not in page):
            why = "partner not in page"
        if why:
            rejected.append({"name": name, "why": why})
        else:
            item = {"name": name, "kind": kind, "quote": quote_text}
            if kind == "pairing":
                item["partner"] = partner
            accepted.append(item)
    return accepted, rejected


def _wanted_rank(subject: Subject, wanted: Sequence[str], rotation: Mapping, now: dt.datetime) -> int:
    """The position of the newest clip name that is one of the subject's spellings; len(wanted) when none is, or when
    the subject's page was tried within the refresh window (its names are already in the graph or will be retried)."""
    spellings = set(subject.spellings)
    rank = next((i for i, name in enumerate(wanted)
                 if spellings.intersection(part.strip() for part in _WANTED_SPLIT.split(name) if part.strip())), None)
    if rank is None:
        return len(wanted)
    last = rotation["attempts"].get(subject.entity_id, {}).get("at")
    if isinstance(last, str) and last:
        try:
            tried = dt.datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            return rank
        if now.astimezone(dt.timezone.utc) - tried < dt.timedelta(days=WANTED_REFRESH_DAYS):
            return len(wanted)
    return rank


def collect(*, owner: str, graph: Graph, people: Sequence[Mapping[str, JsonValue]], repo_root: Path,
            cache_path: Path, page: Callable[[str, str], str], search: Callable[[str], Sequence[Mapping]],
            ask_json: Callable[[str], str], now: dt.datetime, clock: Callable[[], float], deadline: float,
            notes: list[str], wanted: Sequence[str] = ()) -> tuple[list[Relation], dict[str, JsonValue]]:
    """Fetch at most the configured number of pages inside the caller's deadline: first the people the clips named
    (`wanted`, newest first) whose page was not tried in the last `WANTED_REFRESH_DAYS`, then the oldest attempted."""
    counts = {"pages_attempted": 0, "pages_read": 0, "cache_hits": 0, "model_calls": 0}
    observations: list[JsonValue] = []
    rejected: list[JsonValue] = []
    page_notes: list[JsonValue] = []
    report: dict[str, JsonValue] = {"counts": counts, "observations": observations, "rejected": rejected,
                                    "notes": page_notes}
    start = clock()

    def stamp() -> str:
        value = now.astimezone(dt.timezone.utc) + dt.timedelta(seconds=max(0.0, clock() - start))
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")

    def note(message: str) -> None:
        notes.append(f"community wiki: {message}")
        page_notes.append(message)

    try:
        hosts, limit = _config(repo_root / CONFIG_FILE)
        prompt = (repo_root / PROMPT_FILE).read_text(encoding="utf-8")
        cache = _cache(cache_path)
        rotation_path = cache_path.with_name(ROTATION_FILE)
        rotation = _rotation(rotation_path)
    except (OSError, ValueError) as exc:
        note(f"configuration/cache unavailable: {type(exc).__name__}: {str(exc)[:200]}")
        return [], report
    report["page_limit"] = limit
    order = subjects(owner, graph, people)
    order.sort(key=lambda s: (_wanted_rank(s, wanted, rotation, now),
                              rotation["attempts"].get(s.entity_id, {}).get("at", ""),
                              rotation["attempts"].get(s.entity_id, {}).get("seq", 0), s.priority, s.canonical))
    relations: list[Relation] = []
    for subject in order:
        if counts["pages_attempted"] >= limit or clock() >= deadline:
            break
        rotation["sequence"] += 1
        rotation["attempts"][subject.entity_id] = {"at": stamp(), "seq": rotation["sequence"]}
        url = rotation["urls"].get(subject.entity_id) or f"https://{hosts[0]}/{quote(subject.canonical, safe='')}"
        try:
            _save(rotation_path, rotation)
        except OSError as exc:
            note(f"rotation not writable: {type(exc).__name__}: {str(exc)[:200]}")
            break
        text = ""
        if _allowed(url, hosts):
            counts["pages_attempted"] += 1
            try:
                text = page(url, subject.canonical)
            except Exception as exc:  # noqa: BLE001 - one unreadable page must not block the news crawl
                note(f"page {subject.canonical!r}: {type(exc).__name__}: {str(exc)[:160]}")
        else:
            note(f"page {subject.canonical!r}: non-whitelisted URL")
        if not text and clock() < deadline:
            try:
                found = search(f"{subject.canonical} 萌娘百科")
            except Exception as exc:  # noqa: BLE001 - search is an optional fallback for this page
                note(f"search {subject.canonical!r}: {type(exc).__name__}: {str(exc)[:160]}")
                found = []
            for row in found:
                candidate = row.get("url")
                if not isinstance(candidate, str) or not _allowed(candidate, hosts) or candidate == url:
                    continue
                title = str(row.get("title") or "") + " " + unquote(urlsplit(candidate).path)
                if not any(spelling in title for spelling in subject.spellings):
                    continue
                rotation["urls"][subject.entity_id] = candidate
                _save(rotation_path, rotation)
                if counts["pages_attempted"] >= limit or clock() >= deadline:
                    break
                url = candidate
                counts["pages_attempted"] += 1
                try:
                    text = page(url, subject.canonical)
                except Exception as exc:  # noqa: BLE001 - the remaining people and news are independent
                    note(f"page {subject.canonical!r}: {type(exc).__name__}: {str(exc)[:160]}")
                if text:
                    break
        if not text:
            note(f"page {subject.canonical!r}: no page text")
            continue
        counts["pages_read"] += 1
        read_at = stamp()
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        cached = cache["pages"].get(url, {}).get(digest)
        if cached is not None and cached.get("entity_id") != subject.entity_id:
            note(f"page {subject.canonical!r}: cached page belongs to another subject")
            continue
        if cached is not None:
            try:
                accepted, bad = _answer(cached["raw"], text)
            except (KeyError, TypeError, ValueError) as exc:
                note(f"cached extraction invalid: {type(exc).__name__}: {str(exc)[:160]}")
                cached = None
        if cached is None:
            if clock() >= deadline:
                note(f"page {subject.canonical!r}: no time for extraction")
                break
            try:
                counts["model_calls"] += 1
                raw = ask_json(f"{prompt}\n\n人物：{subject.canonical}\n页面 URL：{url}\n页面文字：\n{text}")
                accepted, bad = _answer(raw, text)
            except Exception as exc:  # noqa: BLE001 - failed extraction is retried in a later round
                detail = f"{type(exc).__name__}: {str(exc)[:160]}"
                note(f"extract {subject.canonical!r}: {detail}")
                continue
            cache["pages"].setdefault(url, {})[digest] = {"entity_id": subject.entity_id, "raw": raw}
            try:
                _save(cache_path, cache)
            except OSError as exc:
                note(f"cache not writable: {type(exc).__name__}: {str(exc)[:160]}")
                break
        else:
            counts["cache_hits"] += 1
        revision = _REVISION.search(text)
        for row in bad:
            rejected.append({"of": subject.canonical, "source_url": url, **row})
            note(f"{subject.canonical!r} {row['name']!r}: {row['why']}")
        for row in accepted:
            rel = Relation(entity_id=subject.entity_id, canonical=subject.canonical, surface=row["name"],
                           kind="pairing_of" if row["kind"] == "pairing" else "alias_of",
                           first_seen_at=read_at, video_at=None, video_url=None, source_url=url,
                           source_at=read_at, quote=row["quote"])
            if row.get("partner"):
                rel["partner"] = row["partner"]
            if revision:
                rel["source_revision"] = revision.group(0)
            relations.append(rel)
            observations.append({"name": row["name"], "kind": row["kind"], "of": subject.canonical,
                                 "partner": row.get("partner"), "source_url": url})
    return relations, report
