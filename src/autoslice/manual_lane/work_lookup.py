"""Work and proper-name lookup for a doubt (TASK-5 item 5; TASK-6 C).

CPA names the work or proper name a sentence is about (`work_query`).  The lookup goes through the layers in order and
returns every result and every failure as evidence; a failing layer is recorded and the next layer runs; nothing here
ever blocks a doubt.

1. topic_entity_graph (this channel's own entity graph): a match answers the query, no network.
2. Bangumi public subject search.
3. Chinese Wikipedia search.
4. Baidu Baike lemma card, exact lemma only: the query itself first, then the formal names found by layers 2-3.
5. Bilibili in-site search (bilibili_lookup; PublicBilibili.search, newest uploads first), only when no result of layers
   1-4 names the query itself.  Streamer duets, collabs and clips mostly exist only there.  Needs no configuration.
6. Web search fallback, only when no result of layers 1-5 names the query itself (fuzzy engines return something for
   almost any keyword): the Search Router MCP, only when
   the profile's manual_lane.json sets search_mcp_url or MANUAL_LANE_SEARCH_MCP_URL does (the address is written once,
   in the profile's manual_lane.json).  CPA's /responses with a
   web_search tool was probed and did not search (no web_search_call, no cited URL), so it is not a layer.

`LookupResult.status` is the conclusion: FOUND (some layer gave results), FAILED ("查询失败": nothing found and some layer
raised or was rate limited, so absence is not shown) or NOT_FOUND ("没找到": nothing found, every layer that was asked
answered, and the Bilibili layer was among them).  A consumer must not read FAILED as NOT_FOUND.

Every network layer goes through `WebLookup` (adapters.lookup): a timeout and a User-Agent on every request.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict, cast

from .. import provider_failure_class as pfc
from . import bilibili_lookup, channel, parallel
from . import text_overlap
from .layout import layout

if TYPE_CHECKING:
    from pathlib import Path

    from src.autoslice.base.cpa_gemini_client import JsonValue

    GRAPH_PATH: Path

BANGUMI_SEARCH_URL = "https://api.bgm.tv/v0/search/subjects"
BANGUMI_SUBJECT_URL = "https://api.bgm.tv/v0/subjects"
BANGUMI_CHARACTER_URL = "https://api.bgm.tv/v0/characters"
CHARACTER_RELATIONS = ("主角", "配角")
CHARACTER_LIMIT = 12
ZHWIKI_SEARCH_URL = "https://zh.wikipedia.org/w/api.php"
BAIKE_CARD_URL = "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"
FOUND, NOT_FOUND, FAILED = "FOUND", "NOT_FOUND", "FAILED"
SEARCH_MCP_ENV = "MANUAL_LANE_SEARCH_MCP_URL"
SNIPPET_MAX = 200                   # characters of a Search Router result kept by default
USER_AGENT = "vtuber-slice-manual-lane/1.0 (subtitle doubt lookup)"
TIMEOUT_S = 15.0
PAGE_MAX = 200_000                   # characters kept of a page read through the router
_DYN_SLOTS: dict[str, pfc.DynamicAttrSlot] = {}
_DYN_SLOTS.update(
    pfc.install_dynamic_attrs(
        {"GRAPH_PATH": lambda: channel.asset("topic_entity_graph.json")}
    )
)


class TopicEntity(TypedDict, total=False):
    canonical_zh: str
    native_names: list[str]
    aliases: list[str]
    readings: list[str]
    entity_id: str
    kind: str


class TopicGraph(TypedDict, total=False):
    entities: list[TopicEntity]


class LookupRow(TypedDict, total=False):
    id: str | int | None
    type: int | None
    name: str | None
    name_cn: str | None
    summary: str
    entity_id: str | None
    kind: str | None
    matched: str
    title: str | None
    snippet: str
    abstract: str
    url: str | None
    layer: str


class CharacterRow(TypedDict):
    id: int
    relation: str
    name: str | None
    names_cn: list[str]


class SpokenNames(TypedDict):
    names_cn: list[str]


class LookupAttempt(TypedDict, total=False):
    query: str
    error: str


class LookupLayer(TypedDict):
    layer: str
    results: list[LookupRow]
    query: NotRequired[str]
    error: NotRequired[str]
    skipped: NotRequired[str]
    also_tried: NotRequired[list[LookupAttempt]]


class LayerSummary(TypedDict, total=False):
    layer: str
    query: str
    error: str
    skipped: str
    also_tried: list[LookupAttempt]
    n: int


class LookupResult(TypedDict):
    query: str
    status: str                       # FOUND, NOT_FOUND or FAILED (module note)
    source: str
    results: list[LookupRow]
    layers: list[LayerSummary]


class RpcRequest(TypedDict, total=False):
    jsonrpc: str
    id: int
    method: str
    params: dict[str, JsonValue]


class LookupProvider(Protocol):
    web_configured: bool

    def bangumi(self, query: str) -> list[LookupRow]: ...
    def bangumi_characters(self, subject_id: int) -> list[CharacterRow]: ...
    def zhwiki(self, query: str) -> list[LookupRow]: ...
    def baike(self, query: str) -> list[LookupRow]: ...
    def bilibili(self, query: str) -> list[LookupRow]: ...
    def web(self, query: str, *, limit: int = ..., snippet_max: int = ...) -> list[LookupRow]: ...


def topic_hits(query: str, graph: TopicGraph) -> list[LookupRow]:
    """Entities whose Chinese name, native names, aliases or readings match the query (either contains the other)."""
    q = text_overlap.key(query)
    if len(q) < 2:
        return []
    hits: list[LookupRow] = []
    for entity in graph.get("entities", []):
        surfaces = [entity.get("canonical_zh", ""), *entity.get("native_names", []), *entity.get("aliases", []),
                    *entity.get("readings", [])]
        for surface in surfaces:
            s = text_overlap.key(str(surface))
            if len(s) >= 2 and (s == q or s in q or q in s):
                hits.append({"name": entity.get("canonical_zh"), "entity_id": entity.get("entity_id"),
                             "kind": entity.get("kind"), "matched": str(surface)})
                break
    return hits


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", str(text or ""))


def _chinese_spellings(infobox: object) -> list[str]:
    """The Chinese spellings of a Bangumi character page: the value of 简体中文名, and the values of the 别名 entries
    keyed 第二中文名 or any key containing 中文; de-duplicated, in page order."""
    names: list[str] = []
    for item in infobox if isinstance(infobox, list) else []:
        key, value = item.get("key"), item.get("value")
        if key == "简体中文名" and isinstance(value, str):
            names.append(value.strip())
        elif key == "别名" and isinstance(value, list):
            names += [str(v.get("v") or "").strip() for v in value
                      if isinstance(v, dict) and "中文" in str(v.get("k") or "")]
    return list(dict.fromkeys(n for n in names if n))


_NAME_SPLIT = re.compile(r"[·・•\s]+")
_HAN_RUN = re.compile(r"[一-鿿]")


def spoken_names(characters: Sequence[SpokenNames]) -> list[str]:
    """The names a speaker could say for these characters: each Chinese spelling whole and each part of it split at
    ·、・、•、space; only those with two or more Chinese characters; de-duplicated, in order."""
    out: list[str] = []
    for character in characters:
        for spelling in character.get("names_cn") or []:
            for candidate in (spelling, *_NAME_SPLIT.split(spelling)):
                candidate = candidate.strip()
                if len(_HAN_RUN.findall(candidate)) >= 2 and candidate not in out:
                    out.append(candidate)
    return out


class WebLookup:
    """The network side of the lookup (adapters.lookup).  Each method raises on a network error; lookup() records it."""

    def __init__(self, *, timeout: float = TIMEOUT_S, search_mcp_url: str | None = None,
                 bilibili_client: bilibili_lookup.ClientFactory | None = None) -> None:
        self.timeout = timeout
        self._bilibili = bilibili_lookup.BilibiliSearch(bilibili_client)
        self.search_mcp_url = search_mcp_url if search_mcp_url is not None else layout().search_mcp_url

    def _open(self, req: urllib.request.Request, *, timeout: float | None = None) -> tuple[http.client.HTTPMessage, str]:
        effective = self.timeout if timeout is None else min(self.timeout, timeout)
        if effective <= 0:
            raise TimeoutError("search budget exhausted")
        req.add_header("User-Agent", USER_AGENT)
        with parallel.slot("lookup"):                          # one request in flight, the place the gate counts
            try:
                with urllib.request.urlopen(req, timeout=effective) as resp:
                    return resp.headers, resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as exc:
                if exc.code in (408, 429) or exc.code >= 500:  # the public API is pushing back: the lookup gate slows down
                    parallel.note_pressure("lookup", parallel.retry_after_seconds(exc.headers.get("Retry-After")))
                raise

    def bangumi(self, query: str, *, limit: int = 5) -> list[LookupRow]:
        body = json.dumps({"keyword": query, "sort": "match", "filter": {"type": [2, 1]}}).encode("utf-8")
        _h, text = self._open(urllib.request.Request(BANGUMI_SEARCH_URL, data=body, method="POST",
                                                     headers={"Content-Type": "application/json"}))
        data = json.loads(text)
        return [{"id": item.get("id"), "name": item.get("name"), "name_cn": item.get("name_cn"),
                 "summary": str(item.get("summary") or "")[:160], "type": item.get("type")}
                for item in (data.get("data") or [])[:limit]]

    def bangumi_characters(self, subject_id: int, *, limit: int = CHARACTER_LIMIT) -> list[CharacterRow]:
        """The subject's lead and supporting characters (at most `limit`, in the order Bangumi returns them), each with
        the Chinese spellings its character page carries."""
        _h, text = self._open(urllib.request.Request(f"{BANGUMI_SUBJECT_URL}/{int(subject_id)}/characters"))
        related = [row for row in json.loads(text) if row.get("relation") in CHARACTER_RELATIONS][:limit]
        out: list[CharacterRow] = []
        for row in related:
            _h, detail = self._open(urllib.request.Request(f"{BANGUMI_CHARACTER_URL}/{int(row['id'])}"))
            out.append({"id": row["id"], "relation": row["relation"], "name": row.get("name"),
                        "names_cn": _chinese_spellings(json.loads(detail).get("infobox"))})
        return out

    def zhwiki(self, query: str, *, limit: int = 3) -> list[LookupRow]:
        params = urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": query, "format": "json",
                                         "srlimit": limit})
        _h, text = self._open(urllib.request.Request(f"{ZHWIKI_SEARCH_URL}?{params}"))
        data = json.loads(text)
        return [{"title": row.get("title"), "snippet": _strip_html(row.get("snippet"))[:160]}
                for row in (data.get("query") or {}).get("search", [])[:limit]]

    def baike(self, query: str) -> list[LookupRow]:
        """Exact lemma only: the card's title must be the query itself."""
        params = urllib.parse.urlencode({"scope": 103, "format": "json", "appid": 379020, "bk_key": query,
                                         "bk_length": 300})
        _h, text = self._open(urllib.request.Request(f"{BAIKE_CARD_URL}?{params}"))
        data = json.loads(text) if text.strip() else {}
        title = str(data.get("title") or data.get("key") or "")
        if not title or text_overlap.key(title) != text_overlap.key(query):
            return []
        return [{"title": title, "abstract": str(data.get("abstract") or "")[:300], "url": data.get("url")}]

    def bilibili(self, query: str, *, limit: int = bilibili_lookup.ROWS_KEPT) -> list[LookupRow]:
        """Bilibili's own search, newest uploads first (bilibili_lookup).  Needs no configuration; raises when the
        public search is unavailable (the caller records that as a failed layer, never as an empty one)."""
        return self._bilibili.search(query, limit=limit)

    def web(self, query: str, *, limit: int = 5, timeout: float | None = None,
            snippet_max: int = SNIPPET_MAX) -> list[LookupRow]:
        """Search Router MCP free_search.  Only when configured; the caller checks `web_configured` first.  `snippet_max`:
        how much of each result's text is kept (a caller that reads a fact out of the text needs more than a caller
        that only sees which pages name a term)."""
        return _mcp_results(self._tool("free_search", {"query": query}, timeout=timeout), snippet_max=snippet_max)[:limit]

    def page(self, url: str, about: str, *, timeout: float | None = None,
             allowed_hosts: Sequence[str] | None = None) -> str:
        """The text of one page, through the router's web_fetch (name_initials.listed opens the page a sign points to).
        The whole page is asked for; an engine that answers with excerpts chooses them by `about`."""
        args = {"urls": [url], "objective": about, "full_content": True}
        response = self._tool("web_fetch", args) if timeout is None else self._tool("web_fetch", args, timeout=timeout)
        return _mcp_page(response, allowed_hosts=allowed_hosts)[:PAGE_MAX]

    def _tool(self, name: str, arguments: dict[str, object], *, timeout: float | None = None) -> str:
        """One tools/call over streamable HTTP: initialize, keep Mcp-Session-Id, notifications/initialized, the call."""
        if not self.search_mcp_url:
            raise RuntimeError(f"{SEARCH_MCP_ENV} not configured")
        base = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        deadline = time.monotonic() + timeout if timeout is not None else None

        def post(payload: RpcRequest, session: str | None) -> tuple[http.client.HTTPMessage, str]:
            headers = dict(base, **({"Mcp-Session-Id": session} if session else {}))
            remaining = deadline - time.monotonic() if deadline is not None else None
            return self._open(urllib.request.Request(self.search_mcp_url, data=json.dumps(payload).encode("utf-8"),
                                                     method="POST", headers=headers), timeout=remaining)

        headers, _ = post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                      "clientInfo": {"name": "vtuber-slice-manual-lane", "version": "1.0"}}}, None)
        session = headers.get("Mcp-Session-Id") or headers.get("mcp-session-id")
        post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
        _h, text = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                        session)
        return text

    @property
    def web_configured(self) -> bool:
        return bool(self.search_mcp_url)


def _mcp_page(text: str, *, allowed_hosts: Sequence[str] | None = None) -> str:
    """The first document of a web_fetch result (a JSON body or an SSE stream): its content and its excerpts, whichever
    the engine gave; "" when there is none."""
    for raw in [line[5:].strip() for line in text.splitlines() if line.startswith("data:")] or [text]:
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if "error" in msg:
            raise RuntimeError(f"MCP error: {str(msg['error'])[:200]}")
        result = msg.get("result") or {}
        doc = result.get("structuredContent")
        if not isinstance(doc, dict):
            for item in result.get("content") or []:
                if item.get("type") == "text":
                    try:
                        doc = json.loads(item["text"])
                    except ValueError:
                        return str(item["text"])
        documents = doc.get("documents") if isinstance(doc, dict) else None
        first = documents[0] if documents and isinstance(documents[0], dict) else {}
        if allowed_hosts is not None:
            for field in ("url", "final_url", "source_url"):
                value = first.get(field)
                if isinstance(value, str) and value:
                    parsed = urllib.parse.urlsplit(value)
                    if (parsed.scheme != "https" or parsed.hostname not in allowed_hosts or parsed.username
                            or parsed.password or parsed.port is not None):
                        raise RuntimeError(f"web_fetch returned a non-whitelisted {field}")
        excerpts = first.get("excerpts") if isinstance(first.get("excerpts"), list) else []
        return "\n".join(str(part) for part in (first.get("content"), *excerpts) if part)
    return ""


def _mcp_results(text: str, *, snippet_max: int = SNIPPET_MAX) -> list[LookupRow]:
    """The tools/call result, from a JSON body or an SSE stream: [{title, url, snippet}] where the tool gives them."""
    payloads = []
    for line in text.splitlines():
        if line.startswith("data:"):
            payloads.append(line[5:].strip())
    if not payloads:
        payloads = [text]
    for raw in payloads:
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if "error" in msg:
            raise RuntimeError(f"MCP error: {str(msg['error'])[:200]}")
        result = msg.get("result") or {}
        rows: list[LookupRow] = []
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            rows = structured.get("results") or []
        if not rows:
            for item in result.get("content") or []:
                if item.get("type") == "text":
                    try:
                        inner = json.loads(item["text"])
                        rows = cast(list[LookupRow], inner.get("results") if isinstance(inner, dict) else inner)
                    except ValueError:
                        rows = [{"snippet": item["text"][:300]}]
        return [{"title": r.get("title"), "url": r.get("url"), "snippet": str(r.get("snippet") or r.get("content")
                                                                                 or "")[:snippet_max]}
                for r in rows if isinstance(r, dict)]
    return []


def _formal_names(layers: Sequence[LookupLayer]) -> list[str]:
    names: list[str] = []
    for layer in layers:
        for row in layer.get("results") or []:
            for k in ("name_cn", "name", "title"):
                v = str(row.get(k) or "").strip()
                if v and v not in names:
                    names.append(v)
    return names[:4]


def lookup(query: str, graph: TopicGraph, *, web: LookupProvider, host_name: str = "") -> LookupResult:
    """{query, source, results, layers}: `layers` records every layer tried (results or error); `source` names the
    layers that found something; `results` is their union, each row tagged with its layer."""
    layers: list[LookupLayer] = []
    hits = topic_hits(query, graph)
    layers.append({"layer": "topic_entity_graph", "results": hits})
    if not hits:
        calls: list[tuple[str, Callable[[], list[LookupRow]]]] = [
            ("bangumi", lambda: web.bangumi(query)), ("zhwiki", lambda: web.zhwiki(query))]
        for name, call in calls:
            layers.append(_try(name, query, call))
        baike = _try("baike", query, lambda: web.baike(query))
        if not baike["results"]:
            for formal in _formal_names(layers):
                def try_baike(f: str = formal) -> list[LookupRow]:
                    return web.baike(f)

                again = _try("baike", formal, try_baike)
                baike.setdefault("also_tried", []).append(cast(LookupAttempt,
                    {"query": formal, **{k: v for k, v in again.items() if k in ("error",)}}))
                if again["results"]:
                    baike["results"] = again["results"]
                    break
        layers.append(baike)
        if not any(_mentions(query, row) for layer in layers for row in layer["results"]):
            bili = _try("bilibili", query, lambda: web.bilibili(query))
            h = host_name.strip()
            if h and h not in query and not any(_mentions(query, row) for row in bili["results"]):
                paired = f"{query} {h}"
                extra = _try("bilibili", paired, lambda: web.bilibili(paired))
                attempt: LookupAttempt = {"query": paired}
                if extra.get("error"):
                    attempt["error"] = str(extra["error"])
                bili.setdefault("also_tried", []).append(attempt)
                if extra["results"]:
                    bili["results"] = [*bili["results"], *extra["results"]]
                elif not bili.get("error") and extra.get("error"):
                    bili["error"] = extra["error"]
            layers.append(bili)
        if not any(_mentions(query, row) for layer in layers for row in layer["results"]):
            if getattr(web, "web_configured", False):
                layers.append(_try("search_router", query, lambda: web.web(query)))
            else:
                layers.append({"layer": "search_router", "results": [], "skipped": f"{SEARCH_MCP_ENV} 未配置"})
    found = [layer for layer in layers if layer["results"]]
    return {"query": query, "status": _status(layers), "source": "+".join(layer["layer"] for layer in found) or "none",
            "results": [cast(LookupRow, dict(row, layer=layer["layer"]))
                        for layer in found for row in layer["results"]],
            "layers": [cast(LayerSummary, {k: v for k, v in layer.items() if k != "results"}
                            | {"n": len(layer["results"])}) for layer in layers]}


def _status(layers: Sequence[LookupLayer]) -> str:
    """FOUND when a layer gave results; else FAILED when any layer raised (absence is not shown); else NOT_FOUND, which
    the layers' order makes mean that Bilibili was asked: nothing names the query, so the Bilibili layer ran."""
    if any(layer["results"] for layer in layers):
        return FOUND
    return FAILED if any(layer.get("error") for layer in layers) else NOT_FOUND


def _mentions(query: str, row: LookupRow) -> bool:
    """A result names the query itself (in any text field).  Fuzzy search engines return something for almost any
    keyword; only a result that carries the query's own words counts as found for the web fallback decision."""
    q = text_overlap.key(query)
    return bool(q) and any(q in text_overlap.key(str(v)) for v in row.values() if isinstance(v, str))


def _try(name: str, query: str, call: Callable[[], list[LookupRow]]) -> LookupLayer:
    try:
        return {"layer": name, "query": query, "results": list(call() or [])}
    except Exception as exc:  # noqa: BLE001 - recorded as evidence; the next layer runs, the doubt is never blocked
        return {"layer": name, "query": query, "results": [], "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


def draft_titles(agents: Sequence[object]) -> list[tuple[str, str]]:
    """Collect (title, url) provenance from every completed `work` call across all step-3 runs, including losing drafts."""
    titles: dict[tuple[str, str], None] = {}
    for agent in agents:
        trace = getattr(agent, "trace", None)
        events = trace.get("events", ()) if isinstance(trace, Mapping) else ()
        if not isinstance(events, Sequence):
            continue
        for event in events:
            if not isinstance(event, Mapping) or event.get("event") != "tool_result":
                continue
            req = event.get("request")
            if not isinstance(req, Mapping) or req.get("tool") != "work":
                continue
            result = event.get("result")
            if not isinstance(result, Mapping) or result.get("status") != FOUND:
                continue
            hits = result.get("results")
            if not isinstance(hits, Sequence):
                continue
            for hit in hits:
                if not isinstance(hit, Mapping):
                    continue
                raw_t = hit.get("title") or hit.get("name_cn") or hit.get("name")
                if isinstance(raw_t, str) and raw_t.strip():
                    raw_u = hit.get("url")
                    titles[(raw_t.strip(), raw_u.strip() if isinstance(raw_u, str) else "")] = None
    return list(titles)
