"""The lookup of circle references (people, works, jokes) the subtitles and the title need but nothing the lane has explains.

The knowledge graph comes first (graph_context): a reference the graph knows, and whose background is already in the
prompt, is not searched.  For the others `look_up` (called by references.py, the one lookup of a reference whichever step
asks) searches the web through the lookup adapter's Search Router (work_lookup.WebLookup, only when
MANUAL_LANE_SEARCH_MCP_URL is configured) and Bilibili's own search, asks one model call (purpose `title-context`) to
write the background from the results alone, and keeps only sources that really are among the results.  Every reference
ends in one status:

- FOUND: a note with at least one source;
- NOT_FOUND: searched, and the results do not explain it; only after Bilibili's own search (the in-site layer, where
  the circle's duets, collabs and clips mostly live) was asked and answered;
- UNCONFIGURED: no web search entry is configured and Bilibili gave nothing;
- FAILED ("查询失败"): the search or the model call failed, Bilibili's search included; absence is then not shown.

No status stops the step.  The title chain itself searches nothing: it gives the writer the graph's background only; the
FOUND notes of a lookup are help to read references and jokes only, every fact is still the subtitles'.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import NotRequired, TYPE_CHECKING, Protocol, TypedDict, cast

from src.autoslice.text import name_initials
from src.autoslice.profile.channel_envelope import HOST_NAME

from .adapters import AdapterNotConfigured
from .runner import Ctx
from .step_io import _render, ask_json

if TYPE_CHECKING:
    from .state import CpaEvent

PURPOSE = "title-context"
CALL_ID = "title-context"
RESULTS_KEPT = 8
SNIPPET_MAX = 300
NEIGHBOURS = 2                      # subtitle sentences kept before and after a cue
NOT_A_NAME = ("作品", "现成说法")      # the reader's kinds (reference_spot.md) that are not looked up as somebody's other name
CUES_KEPT = 3                       # cues per reference whose neighbourhood goes to the model
BILIBILI_QUERIES_MAX = 4            # per reference: the term, the reader's guess, the term beside the host
SHAPE_REASON = "TITLE_CONTEXT_SHAPE"
FOUND, NOT_FOUND, UNCONFIGURED, FAILED = "FOUND", "NOT_FOUND", "UNCONFIGURED", "FAILED"
BILIBILI = "bilibili"


class Hit(TypedDict):
    title: str
    url: str
    snippet: str


class Query(TypedDict):
    query: str
    results: list[Hit]            # the first RESULTS_KEPT results
    error: str                    # "" when the search ran
    layer: NotRequired[str]       # BILIBILI for a query asked of Bilibili's own search; absent for the web search


class TermContext(TypedDict):
    term: str
    cues: list[int]
    why: str
    queries: list[Query]
    status: str                   # FOUND, NOT_FOUND, UNCONFIGURED or FAILED
    note: str                     # only when FOUND
    sources: list[str]            # only when FOUND; each is the url of a kept result
    reason: str                   # why the status is not FOUND ("" when FOUND)
    likely: NotRequired[str]      # what the reader of the draft guessed it stands for: a search lead, never a fact
    wording: NotRequired[str]     # FOUND: the reference's canonical writing, when the results give one (a saying, a title, a name)
    kind: NotRequired[str]
    same_initials: NotRequired[list[str]]   # names the graph has whose pinyin first letters are the term's (name_initials)
    stage: NotRequired[str]       # the step that first asked for it (references.remember)


class ModelRow(TypedDict, total=False):
    """One item of the model's answer (prompts/title_context.md), after _answer_problem."""
    term: str
    found: bool
    note: str
    sources: list[str]
    why_not: str
    wording: str


class Searcher(Protocol):
    """The lookup adapter's web search (work_lookup.WebLookup.web): the Search Router's rows with title, url, snippet."""
    web_configured: bool

    def web(self, query: str, *, limit: int) -> object: ...
    def bilibili(self, query: str, *, limit: int) -> object: ...


def _neighbourhood(numbered: dict[int, str], cues: Sequence[int]) -> list[str]:
    wanted = sorted({n for cue in cues[:CUES_KEPT] for n in range(cue - NEIGHBOURS, cue + NEIGHBOURS + 1)} & numbered.keys())
    return [numbered[n] for n in wanted]


def _hits(rows: object) -> list[Hit]:
    return [Hit(title=str(row.get("title") or ""), url=str(row.get("url") or ""),
                snippet=str(row.get("snippet") or "")[:SNIPPET_MAX])
            for row in (rows if isinstance(rows, list) else [])[:RESULTS_KEPT] if isinstance(row, dict)]


def _mark(item: TermContext, status: str, reason: str = "", note: str = "", sources: Sequence[str] = ()) -> None:
    item["status"], item["reason"], item["note"], item["sources"] = status, reason, note, list(sources)


def _bilibili_failed(item: TermContext) -> str:
    """The errors of the term's Bilibili queries ("" when none failed): while one failed, absence is not shown."""
    return "；".join(dict.fromkeys(q["error"] for q in item["queries"] if q.get("layer") == BILIBILI and q["error"]))


def _not_found(item: TermContext, reason: str) -> None:
    """NOT_FOUND, unless Bilibili's search failed: then FAILED, because "没找到" was not established."""
    failed = _bilibili_failed(item)
    if failed:
        _mark(item, FAILED, f"B站站内检索失败，不能断定没有：{failed}")
    else:
        _mark(item, NOT_FOUND, reason)


def _search_bilibili(provider: Searcher, item: TermContext) -> list[Query]:
    """The term asked of Bilibili's own search (newest uploads first): as written; as the reader guessed it; and beside the
    host (a duet or a clip of the host's is found by the two names together; a bare phrase drowns in newer uploads).  At
    most BILIBILI_QUERIES_MAX queries: each is up to three requests to an endpoint that rate limits, and they are the
    same reference's one question spelled differently.  A search that raises is recorded on its query."""
    term, likely = item["term"], item.get("likely", "").strip()
    wanted = [term, likely, f"{term} {HOST_NAME}"]
    out: list[Query] = []
    for text in list(dict.fromkeys(t for t in wanted if t))[:BILIBILI_QUERIES_MAX]:
        try:
            out.append(Query(query=text, results=_hits(provider.bilibili(text, limit=RESULTS_KEPT)), error="", layer=BILIBILI))
        except AdapterNotConfigured:
            return out                # no lookup adapter at all: nothing was asked, which look_up reports as UNCONFIGURED
        except Exception as exc:  # noqa: BLE001 - recorded on the query; the step is never blocked by a search
            out.append(Query(query=text, results=[], error=f"{type(exc).__name__}: {str(exc)[:200]}", layer=BILIBILI))
    return out


def _search(provider: Searcher, item: TermContext, *, web: bool = True) -> list[Query]:
    """The term's queries: beside the host's name, as a streamer, and (unless it is a work or a saying) as one of
    somebody's other names (name_initials.ALIAS_QUERY: a nickname is found on the page that lists it, not beside the
    host); beside a known name with the same first letters; and the guessed wording alone when there is one (a saying
    or a title is found under its own words), then the same names in Bilibili's own search.  A search that raises is
    recorded on its query and the others still run.  `web` False (no web search configured) asks Bilibili only."""
    term, likely = item["term"], item.get("likely", "")
    out: list[Query] = []
    texts = [f"{term} {HOST_NAME}", f"{term} 虚拟主播",
             *([name_initials.ALIAS_QUERY.format(name=term)] if item.get("kind", "") not in NOT_A_NAME else []),
             *(f"{term} {name}" for name in item.get("same_initials", [])[:1]),
             *([likely] if likely.strip() and likely.strip() != term else [])]
    for text in dict.fromkeys(texts if web else []):
        try:
            rows = name_initials.listed(term, lambda q: provider.web(q, limit=RESULTS_KEPT), getattr(provider, "page", None)) \
                if text == name_initials.ALIAS_QUERY.format(name=term) else provider.web(text, limit=RESULTS_KEPT)
            out.append(Query(query=text, results=_hits(rows), error=""))
        except Exception as exc:  # noqa: BLE001 - recorded on the query; the step is never blocked by a search
            out.append(Query(query=text, results=[], error=f"{type(exc).__name__}: {str(exc)[:200]}"))
    return [*out, *_search_bilibili(provider, item)]


def _results(item: TermContext) -> list[Hit]:
    """The term's kept results of both queries, one per url."""
    seen: dict[str, Hit] = {}
    for query in item["queries"]:
        for hit in query["results"]:
            seen.setdefault(hit["url"] or f"{len(seen)}:{hit['title']}", hit)
    return list(seen.values())


def _answer_problem(value: object, terms: Sequence[str]) -> str:
    """Why a model answer is not usable, or "": a list with one object per asked term (found true/false, the optional
    note and why_not strings, sources a list of strings)."""
    if not isinstance(value, list):
        return "not a list"
    for row in value:
        if not (isinstance(row, dict) and isinstance(row.get("term"), str) and isinstance(row.get("found"), bool)
                and isinstance(row.get("note", ""), str) and isinstance(row.get("why_not", ""), str)
                and isinstance(row.get("wording", ""), str)
                and isinstance(row.get("sources", []), list)
                and all(isinstance(u, str) for u in row.get("sources", []))):
            return "each item must be an object with term, found (true/false), note, sources (strings) and why_not"
    answered = [row["term"] for row in value]
    if sorted(answered) != sorted(terms):
        return f"the terms answered {answered} are not the terms asked {list(terms)}"
    return ""


def _settle(item: TermContext, row: ModelRow) -> None:
    """Take the model's row for one term: FOUND only with a note and a source that is really among the results."""
    allowed = {hit["url"] for hit in _results(item) if hit["url"]}
    sources = [u for u in dict.fromkeys(row.get("sources", [])) if u in allowed]
    note = row.get("note", "").strip()
    if row["found"] and note and sources:
        _mark(item, FOUND, note=note, sources=sources)
        item["wording"] = str(row.get("wording") or "").strip()
    elif row["found"]:
        _not_found(item, "模型说查到了，但没有说明或没有出处在检索结果里")
    else:
        _not_found(item, row.get("why_not", "").strip() or "检索结果说明不了")


def _initials(item: TermContext) -> dict[str, object]:
    """The mechanical signs of name_initials: the results that write the term in another spelling of the same sound
    (the other script, a homophone), and, when the term has letters, the letters, the results that show them (written
    out, or a title name with the same letters) and the graph's names that share them."""
    term, want = item["term"], name_initials.letters(item["term"])
    other = [{"url": hit["url"], "as": found} for hit in _results(item)
             if (found := name_initials.written(f"{hit['title']} {hit['snippet']}", term)) and found != term.strip()]
    seen = [{"url": hit["url"], "as": found} for hit in _results(item)
            if (found := name_initials.signs(term, hit["title"], hit["snippet"]))]
    return ({"written_as": other} if other else {}) | (
        {"initials": {"letters": want.upper(), "in_results": seen, "known_names": item.get("same_initials", [])}} if want else {})


def _explain(ctx: Ctx, pending: list[TermContext], numbered: dict[int, str], cpa_calls: list[CpaEvent],
             call_id: str = CALL_ID) -> str:
    """One model call for the terms that have results; returns its call id.  A failure marks those terms FAILED."""
    items = [{"term": t["term"], "cues": t["cues"], "why": t["why"], "likely": t.get("likely", ""),
              "subtitles": _neighbourhood(numbered, t["cues"]), "results": _results(t), **_initials(t)} for t in pending]
    prompt = _render("title_context.md", items=json.dumps(items, ensure_ascii=False, indent=1))
    terms = [t["term"] for t in pending]
    answer: object = None
    try:
        answer, reason = ask_json(ctx, call_id, prompt, purpose=PURPOSE, shape=SHAPE_REASON, cpa_calls=cpa_calls,
                                  goes_on=True,
                                  problem=lambda value: _answer_problem(value, terms))
    except Exception as exc:  # noqa: BLE001 - recorded as the reason; the step is never blocked by this call
        reason = f"{type(exc).__name__}: {str(exc)[:200]}"
    if reason or not isinstance(answer, list):
        for item in pending:
            _mark(item, FAILED, reason or "no answer")
        return call_id
    rows = {str(row["term"]): cast(ModelRow, row) for row in answer}
    for item in pending:
        _settle(item, rows[item["term"]])
    return call_id


def look_up(ctx: Ctx, terms: list[TermContext], numbered: dict[int, str], cpa_calls: list[CpaEvent],
            call_id: str = CALL_ID) -> str:
    """Search the web for each term and have one model call write what the results say (the one lookup of a reference,
    whichever step asks: references.py).  Every term ends in a status; returns the model call's id ("" when none)."""
    provider: Searcher = ctx.adapters.lookup
    configured = getattr(provider, "web_configured", False) is True      # an unconfigured adapter must not read as set
    pending: list[TermContext] = []
    for item in terms:
        item["queries"] = _search(provider, item, web=configured)
        if not _results(item):
            web = [q for q in item["queries"] if q.get("layer") != BILIBILI]
            if configured and all(q["error"] for q in web):          # every web search failed: nothing was shown
                _mark(item, FAILED, "；".join(dict.fromkeys(q["error"] for q in item["queries"] if q["error"])))
            elif not any(q.get("layer") == BILIBILI for q in item["queries"]) or (not configured and not _bilibili_failed(item)):
                _mark(item, UNCONFIGURED, "未配置检索入口（B站站内检索没有结果）")
            else:
                _not_found(item, "检索没有返回结果")
            continue
        pending.append(item)
    return _explain(ctx, pending, numbered, cpa_calls, call_id) if pending else ""


def _outcome(item: TermContext) -> str:
    if item["status"] == FOUND:
        return f"已查到（出处 {len(item['sources'])} 个）"
    if item["status"] == UNCONFIGURED:
        return "未检索（未配置检索入口）"
    return f"{'检索失败' if item['status'] == FAILED else '未查清'}（{item['reason']}）"
