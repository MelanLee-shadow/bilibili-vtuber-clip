"""The game or work a live session is about, read from the stream's own evidence once per session.

12-06: the host played 「深空当铺」 and three clips were tagged without its name.  Nobody says it; the room title and the
game's pages do, and the graph had no node for it.  A work reaches every clip of its session through `graph_context.read`,
the one entry every consumer of the graph uses (the title chain, the tags step, the subtitle references); no caller
passes anything and no consumer has a lookup of its own.

- Evidence is the room title the recorder wrote into the clip's chat file (`collab_guests.room_title`) and the screen-text
  column (work/context.json, `work_context`).  A name counts only when it stands, letter for letter, in one of them.  The
  chat can bear a name out (`danmaku`: how many lines of the session carry it) and is never a source: a viewer's
  「这界面像边境检察官」 is a comparison, not the clip's game.
- Room title, mechanical first: one `work_lookup.lookup` of the title, and the Search Router itself when the lookup stopped
  before it (it stops at the first layer that names the query: the Bilibili videos of the host's own series, 12-07); a name is
  a segment of a work page's title (a page on one of `WORK_HOSTS`) that stands in the title and that pages of at least
  `MIN_HOSTS` hosts carry.  Only when that finds nothing, one model read of the title (purpose `READ_PURPOSE`: the cheapest
  model of the §8 channel order); its answer must stand in the title letter for letter, so the name is always text of the
  stream, never the model's own.
- Kept once per session (task knowledge/session_works.json: recording date, evidence text) with the number of lookups, of
  model reads and the channel.  A name the graph does not spell enters the observations (`knowledge_observe.add_observed`,
  source `ledger: clip:<cid>#<text>`, the page as `search`) and the reading as an unverified clue node (`of_stream`); a
  name the graph spells is read through the graph's own node.  A clue never changes a caption's spelling.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.autoslice.knowledge.knowledge_graph import Graph, Node, Source

from . import knowledge_observe, persona_observe, text_overlap, work_lookup
from .runner import Ctx
from .srt_text import _json_object_from_text
from .state import utc_now
from .step_io import _ask_cpa, _cpa_ok, _render, failure_line

FILE = "knowledge/session_works.json"       # under the lane's task directory: what each live session's own evidence says
SCHEMA = "session-works.v1"
ROOM_TITLE, SCREEN = "room_title", "screen_text"
LABEL = {ROOM_TITLE: "房间标题", SCREEN: "画面文字栏"}
GAME, WORK = "game", "work"
CALL = "session-work"
READ_PURPOSE = "session-work"     # lane_rules effort.purposes: gemini-4-hydrogen, low (the cheapest model of the §8 channel order), its own cost line
MIN_HOSTS = 2             # a mechanical name is carried by the titles of pages of this many hosts
MIN_LETTERS = 3           # ... and has this many letters; a shorter name is the model read's to find
GAME_HOSTS = ("steampowered.com", "steamcommunity.com", "taptap.cn", "taptap.io", "biligame.com", "gamersky.com")
WORK_HOSTS = (*GAME_HOSTS, "bgm.tv", "bangumi.tv", "douban.com", "imdb.com", "wikipedia.org", "baike.baidu.com", "moegirl.org.cn",
              "fandom.com")       # sites whose pages are about a work: the mechanical name needs pages of these, never a video or a post
ROUTER_ROWS = 8           # rows asked of the Search Router itself when the lookup did not reach it
RETRY_AFTER_S = 600       # a read that failed (network, model) is asked again after this long, not on every clip's every read
SCREEN_STATUS = ("FOUND", "BANNER_ONLY", "TITLE_ONLY")        # work_context statuses that carry a work name read off the screen
_TITLE_FURNITURE = re.compile(r"\s+[-–—·]\s*|\s*[-–—·]\s+|[|｜_:：（）()\[\]【】《》「」『』“”,，、!！?？]+")   # a dash with a space on a side: 「Spider-Man」 stays whole
_STORE_WORDING = re.compile(r"^(?:Steam\s*上的|在\s*Steam\s*上购买)\s+|\s+(?:on Steam|- Steam)$", re.I)
_FAILED: dict[tuple[str, str, str], tuple[float, str]] = {}


@dataclass(frozen=True)
class StreamWork:
    graph: Graph                      # the graph, with the works the stream names and it does not know as candidate nodes
    nodes: tuple[Node, ...]           # the nodes the stream names, known or new
    why: str = ""                     # what could not be read ("" when nothing failed)


def of_stream(ctx: Ctx, graph: Graph) -> StreamWork:
    """The works this clip's session names (see the module note) as nodes of `graph`.  Never raises: a read that failed is
    `why`, and the clip's reading goes on without the work."""
    try:
        entries, failures = session_entries(ctx, graph)
    except Exception as exc:  # noqa: BLE001 - the graph read is never a reason to stop a step
        return StreamWork(graph, (), f"本场点名的作品没有读成：{type(exc).__name__}: {str(exc)[:160]}")
    nodes: dict[str, Node] = {}
    named: set[str] = set()                      # the room title and the screen text may name the same work: one node
    for entry in entries:
        name = entry.get("name")
        if not name or name in named:
            continue
        named.add(name)
        if known := [n for n in graph.find(name) if n.status != "retired"]:      # the graph's own node reads, accepted or not
            nodes.update({n.id: n for n in known})
        elif (clue := _node(entry)).id not in graph.nodes:
            nodes.setdefault(clue.id, clue)
    new = [n for n in nodes.values() if n.id not in graph.nodes]
    return StreamWork(Graph([*graph.nodes.values(), *new], graph.edges) if new else graph, tuple(nodes.values()),
                      "；".join(failures))


def _node(entry: dict[str, Any]) -> Node:
    """The clue node of a kept entry: a candidate, sourced by the clip's evidence text and the page that carries the name."""
    page, text, name = entry.get("page") or {}, entry["text"], entry["name"]
    summary = f"本场直播的{LABEL[entry['source']]}「{text}」点名了它" + (f"；检索页：{page['title'][:80]}" if page.get("title") else "")
    sources = [Source("ledger", f"clip:{entry['cid']}#{text}", entry["date"])]
    if page.get("url"):
        sources.append(Source("search", page["url"], entry["at"]))
    return Node(f"{entry['kind']}:{name}", entry["kind"], {"display": name}, (), summary, "candidate", tuple(sources))


def session_entries(ctx: Ctx, graph: Graph) -> tuple[list[dict[str, Any]], list[str]]:
    """(the entries of this clip's evidence, why some could not be read): an entry kept for the session is read from the
    file; one that is not yet is made now and kept.  A failed read is kept nowhere (the next clip asks again, after
    `RETRY_AFTER_S` in this process)."""
    evidence = _evidence(ctx)
    if not evidence:
        return [], []
    task, date = persona_observe.task_of(ctx), _date(ctx)
    doc = _load(task)
    kept = doc["sessions"].setdefault(date, {})
    entries, failures = [], []
    for source, text, preset in evidence:
        key = (str(task), date, text)
        if (entry := kept.get(text)) is None:
            if key in _FAILED and time.monotonic() - _FAILED[key][0] < RETRY_AFTER_S:
                failures.append(_FAILED[key][1])
                continue
            try:
                entry = kept[text] = _resolve(ctx, source, text, preset, graph, date)
            except Exception as exc:  # noqa: BLE001 - recorded, and asked again later
                why = f"{LABEL[source]}「{text}」没有读成：{type(exc).__name__}: {str(exc)[:160]}"
                _FAILED[key] = (time.monotonic(), why)
                failures.append(why)
                continue
            _FAILED.pop(key, None)
            _save(task, doc)
        entries.append(entry)
    return entries, failures


def report(task: Path, date: str) -> dict[str, Any]:
    """What one session spent on reading its work: lookups, model reads and the channels that answered."""
    rows = list(_load(task)["sessions"].get(date, {}).values())
    return {"entries": len(rows), "names": [r["name"] for r in rows if r.get("name")],
            "lookups": sum(r["lookups"] for r in rows), "model_reads": sum(r["model_reads"] for r in rows),
            "channels": sorted({r["channel"] for r in rows if r.get("channel")})}


# ----- evidence ------------------------------------------------------------------------------------------------------
def _date(ctx: Ctx) -> str:
    return str(ctx.state.data.get("clip", {}).get("recording_date") or ctx.session.get("recording_date") or "")


def _evidence(ctx: Ctx) -> list[tuple[str, str, dict[str, Any] | None]]:
    """(source, text, what the evidence already gives) for the session's room title and the clip's screen-text column."""
    from .collab_guests import room_title

    out: list[tuple[str, str, dict[str, Any] | None]] = []
    if title := room_title(ctx.clip_dir).strip():
        out.append((ROOM_TITLE, title, None))
    if screen := _screen(ctx):
        out.append((SCREEN, screen[0], screen[1]))
    return out


def _screen(ctx: Ctx) -> tuple[str, dict[str, Any]] | None:
    """(the screen-text column's text, the work it names and the Bangumi page when work_context found one) of a clip whose bar
    or picture gave a work; None otherwise."""
    try:
        doc = json.loads((ctx.clip_dir / "work/context.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("status") not in SCREEN_STATUS:
        return None
    work, banner = str(doc.get("work") or "").strip(), str(doc.get("banner") or "").strip()
    text = banner or work
    if len(text_overlap.letters(work)) < 2 or work not in text:
        return None
    subject = doc.get("subject") if isinstance(doc.get("subject"), dict) else None
    page = ({"title": subject.get("name_cn") or subject.get("name") or work, "url": f"https://bgm.tv/subject/{subject['id']}"}
            if subject and subject.get("id") else None)
    return text, {"name": work, "kind": WORK, "page": page}


# ----- reading one piece of evidence ---------------------------------------------------------------------------------
def _resolve(ctx: Ctx, source: str, text: str, preset: dict[str, Any] | None, graph: Graph, date: str) -> dict[str, Any]:
    counts = {"lookups": 0, "model_reads": 0}
    channel = "screen_text"
    if preset is not None:
        name, kind, page, via = preset["name"], preset["kind"], preset["page"], "screen"
    else:
        name, kind, page, via, channel = _from_title(ctx, text, counts)
    entry = {"source": source, "text": text, "name": name, "kind": kind if name else "", "via": via, "page": page,
             "danmaku": _chat_lines(ctx, name) if name else 0, "channel": channel, **counts,
             "cid": ctx.state.data["clip"]["cid"], "date": date, "at": utc_now()}
    if name and not graph.find(name):
        item = {"type": knowledge_observe.ENTITY, "name": name, "kind": kind, "quotes": [text],
                "why": f"{LABEL[source]}「{text}」点名（{via}）",
                **({"evidence": {"kind": "search", "ref": page["url"], "at": entry["at"]}} if page and page.get("url") else {})}
        knowledge_observe.add_observed(persona_observe.task_of(ctx), [item], {"cid": entry["cid"], "recording_date": date})
    return entry


def _from_title(ctx: Ctx, title: str, counts: dict[str, int]) -> tuple[str | None, str, dict[str, Any] | None, str, str]:
    """(name, kind, page, via, channel) of the work a room title names; name None when it names none."""
    rows, status = _rows_of(ctx, title, counts)
    if (picked := _pick(title, rows)) is not None:
        name, bearers = picked
        kind = GAME if any(_on(_host(row), GAME_HOSTS) for row in bearers) else WORK
        return name, kind, _page(bearers), "lookup", "work_lookup"
    if not rows and status == work_lookup.FAILED:
        raise RuntimeError("检索全部失败，不能说标题没有点名作品")
    name, kind, channel = _model_read(ctx, title, counts)
    if not name:
        return None, "", None, "model", channel
    found, _status = _rows_of(ctx, name, counts)
    return name, kind, _page([r for r in found if work_lookup._mentions(name, r)]), "model", channel


def _rows_of(ctx: Ctx, query: str, counts: dict[str, int]) -> tuple[list[work_lookup.LookupRow], str]:
    """(the rows of the lane's one lookup of a text, its status).  The channel's old topic graph is not asked: the knowledge
    graph is read by the caller.  The lookup stops at the first layer that names the query, and for a series name that is the
    host's own videos on Bilibili, so when it did not reach the Search Router the router is asked itself."""
    counts["lookups"] += 1
    web = ctx.adapters.lookup
    result = work_lookup.lookup(query, {"entities": []}, web=web)
    rows = list(result["results"])
    if not any(layer["layer"] == "search_router" for layer in result["layers"]) and getattr(web, "web_configured", False) is True:
        counts["lookups"] += 1
        try:
            rows += web.web(query, limit=ROUTER_ROWS)
        except Exception:  # noqa: BLE001 - a router that does not answer leaves the rows as they are; the model read still can name it
            pass
    return rows, result["status"]


def _segments(title: str) -> list[str]:
    """The parts of a page title between its furniture (dashes, bars, colons, brackets), and the same parts without the store's
    own wording (「Steam 上的 X」, 「X on Steam」)."""
    parts = [s.strip() for s in _TITLE_FURNITURE.split(title) if s.strip()]
    return [*parts, *(bare for part in parts if (bare := _STORE_WORDING.sub("", part).strip()) not in ("", part))]


def _host(row: work_lookup.LookupRow) -> str:
    from .entity_lookup import _link

    return (urlparse(_link(row)).hostname or "").removeprefix("www.")


def _on(host: str, sites: Sequence[str]) -> bool:
    return any(host == site or host.endswith("." + site) for site in sites)


def _pick(text: str, rows: Sequence[work_lookup.LookupRow]) -> tuple[str, list[work_lookup.LookupRow]] | None:
    """(the name, the rows that carry it): a segment of a work page's title that stands in `text` letter for letter and is
    carried by the titles of pages of `MIN_HOSTS` hosts.  The longest wins, then the one more hosts carry."""
    carried: dict[str, dict[str, work_lookup.LookupRow]] = {}
    for row in rows:
        if not _on(host := _host(row), WORK_HOSTS):
            continue
        for field in ("title", "name_cn", "name"):
            for segment in _segments(str(row.get(field) or "")):
                if len(text_overlap.letters(segment)) >= MIN_LETTERS and segment in text:
                    carried.setdefault(segment, {}).setdefault(host, row)
    named = {seg: hosts for seg, hosts in carried.items() if len(hosts) >= MIN_HOSTS}
    if not named:
        return None
    best = max(named, key=lambda seg: (len(seg), len(named[seg])))
    return best, list(named[best].values())


def _page(rows: Sequence[work_lookup.LookupRow]) -> dict[str, Any] | None:
    """The page that is the work's source: a work site's first, else any page but a video, else a video; None without a link."""
    from .entity_lookup import _link

    ranked = sorted((row for row in rows if _link(row)),
                    key=lambda row: 0 if _on(_host(row), WORK_HOSTS) else 2 if _on(_host(row), ("bilibili.com",)) else 1)
    return ({"title": str(ranked[0].get("title") or ranked[0].get("name_cn") or ranked[0].get("name") or ""), "url": _link(ranked[0])}
            if ranked else None)


def _answer_problem(value: object) -> str:
    if not isinstance(value, dict) or not isinstance(value.get("name"), str) or not isinstance(value.get("kind"), str):
        return "SESSION_WORK_ANSWER_INVALID: not an object with a name and a kind"
    return ""


def _model_read(ctx: Ctx, title: str, counts: dict[str, int]) -> tuple[str, str, str]:
    """(name, kind, channel): the one model read of the title.  The name is kept only when it stands in the title letter
    for letter; anything else is the model's own guess and is no name."""
    counts["model_reads"] += 1
    record = _ask_cpa(ctx, CALL, _render("session_work.md", title=title), purpose=READ_PURPOSE, json_object=True,
                      accepts=_answer_problem)
    channel = f"{record.get('model')}/{record.get('transport') or 'cpa'}"
    if not _cpa_ok(record):
        raise RuntimeError(f"读房间标题的模型没有回答：{failure_line(record)}")
    answer = _json_object_from_text(record["response_text"])
    name, kind = str(answer["name"]).strip(), str(answer["kind"]).strip()
    if not name or name not in title or len(text_overlap.letters(name)) < 2 or kind not in (GAME, WORK):
        return "", "", channel
    return name, kind, channel


def _chat_lines(ctx: Ctx, name: str) -> int:
    """How many lines of the whole session's chat carry the name: corroboration only, never a source."""
    try:
        rows = json.loads((ctx.clip_dir / "danmaku/session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    return sum(1 for r in rows if isinstance(r, dict) and name in str(r.get("text") or "")) if isinstance(rows, list) else 0


# ----- the session file ----------------------------------------------------------------------------------------------
def _load(task: Path) -> dict[str, Any]:
    try:
        doc = json.loads((task / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    if not isinstance(doc, dict) or not isinstance(doc.get("sessions"), dict):
        doc = {"schema": SCHEMA, "sessions": {}}
    return doc


def _save(task: Path, doc: dict[str, Any]) -> None:
    path = task / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
