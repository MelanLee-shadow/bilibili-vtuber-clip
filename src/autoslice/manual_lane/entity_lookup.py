"""Entity settlement: the gender of a named person the graph does not know, found with its source.

The seam `entity_settle.settle(lookup=...)` calls for a named object that the clip does not state the gender of.  Evidence
is looked for in this order and the first that gives a gender wins:

1. the observed facts of the task (knowledge_observe.fact: an earlier clip already looked this name up);
2. the Search Router asked the question itself (ATTR_QUERY: the name and 性别), and work_lookup.lookup - the one lookup
   interface of the lane: the topic graph, Bangumi, zhwiki, Baike, the Bilibili in-site search and the Search Router.
   work_lookup.lookup answers "what is this name" and stops at the first layer that names it, so on its own it never
   reaches a page that says the gender (礼墨Sumi: a Baike card that says who she is and not which gender, and for 礼墨 /
   礼墨墨 a homonym, ended it before the Search Router was asked); the question's own rows come first.  These rows are the
   only material; one model call (prompts/entity_lookup.md, purpose entity-settle) reads them.  The model's gender
   counts only with a quote that stands letter for letter in the row it names, and the row's url is the evidence's
   source.

A found gender is kept as an observed fact with its source (knowledge_observe.add_fact) for the reviewer to commit into the
graph; nothing here changes the accepted graph.  Nothing found, or a failed lookup, is recorded on the object
(`looked_up`) and the object keeps whatever its class gives: a class with its own source its default glyph, a class
that is only the model's guess the draft glyph (`entity_settle` lists it as an open item either way).
"""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Callable, Sequence
from typing import Any, cast

from . import entity_pronoun as ep
from . import knowledge_observe, persona_observe, work_lookup
from . import entity_settle as es
from .entity_settle import PURPOSE, Evidence, Obj
from .runner import Ctx
from .srt_text import _json_from_text
from .state import utc_now
from .step_io import _cpa_ok, _render

ATTR = "gender"
ROWS_KEPT = 8
ATTR_QUERY = "{name} 性别"           # the question asked of the Search Router, not just the name
ATTR_SNIPPET = 600                  # a gender is read out of a result's text, which the default 200 characters cut off
NAMES_TRIED = 3
FIELDS = ("title", "name_cn", "name", "snippet", "abstract", "summary")
FOUND, NOT_FOUND, FAILED = "found", "not_found", "failed"


def _row_text(row: work_lookup.LookupRow) -> str:
    return " ｜ ".join(str(row[f]) for f in FIELDS if row.get(f))      # type: ignore[literal-required]


def _link(row: work_lookup.LookupRow) -> str:
    """The page a row comes from, as a link a reviewer can open: the row's own url, else the page of the free source that
    gave it (a zhwiki title, a Bangumi subject).  "" when there is none - a row nobody can follow back is no evidence."""
    url = str(row.get("url") or "")
    if url:
        return url
    layer, title, ident = row.get("layer"), row.get("title"), row.get("id")
    if layer == "zhwiki" and title:
        return f"https://zh.wikipedia.org/wiki/{urllib.parse.quote(str(title).replace(' ', '_'))}"
    if layer == "bangumi" and ident:
        return f"https://bgm.tv/subject/{ident}"
    return ""


def _material(result: work_lookup.LookupResult, name: str) -> list[tuple[str, str]]:
    """(text, link) of the rows kept, in the order the lookup gave them.  Only a row that carries the name itself can say
    something about the person (the free layers return their nearest entries for any word: the first eight rows of a
    VTuber's name were seven anime and a place, and the Bilibili rows that name them came after); a row without a link is
    left out too.  No such row: nothing to read, nothing to ask."""
    return _kept(result["results"], name)


def _kept(rows: Sequence[work_lookup.LookupRow], name: str) -> list[tuple[str, str]]:
    pairs = [(_row_text(row), _link(row)) for row in rows if work_lookup._mentions(name, row)]
    return [(text, link) for text, link in pairs if text and link][:ROWS_KEPT]


def rows_of(ctx: Ctx, name: str) -> tuple[list[tuple[str, str]], bool]:
    """(the rows `work_lookup.lookup` gives for `name` that carry the name and a link, whether the lookup failed): the one
    way the lane reads free sources for a name; the pronoun lookup below and the noun settlement (`noun_settle`) share it."""
    graph = cast("work_lookup.TopicGraph", json.loads(work_lookup.GRAPH_PATH.read_text(encoding="utf-8")))
    result = work_lookup.lookup(name, graph, web=ctx.adapters.lookup)
    return _material(result, name), result["status"] == work_lookup.FAILED


def _asked(ctx: Ctx, name: str) -> tuple[list[tuple[str, str]], bool]:
    """(the Search Router's rows for the question itself - ATTR_QUERY - that carry the name and a link, whether that
    search failed).  Nothing and no failure when no Search Router is configured."""
    web = ctx.adapters.lookup
    if getattr(web, "web_configured", False) is not True:
        return [], False
    try:
        rows = web.web(ATTR_QUERY.format(name=name), limit=ROWS_KEPT, snippet_max=ATTR_SNIPPET)
    except Exception:  # noqa: BLE001 - a failed search leaves "not found" unproven; the step is never blocked by it
        return [], True
    return _kept(rows, name), False


def _material_for(ctx: Ctx, name: str) -> tuple[list[tuple[str, str]], bool]:
    """(the rows the model reads for `name`'s gender: the question's own rows first, then the lookup's, one per link;
    whether a search failed)."""
    asked, asked_failed = _asked(ctx, name)
    named, failed = rows_of(ctx, name)
    by_link: dict[str, tuple[str, str]] = {}
    for text, link in [*asked, *named]:
        by_link.setdefault(link, (text, link))
    return list(by_link.values())[:ROWS_KEPT], failed or asked_failed


def _flat(text: str) -> str:
    return " ".join(text.split())


def _accepts(count: int) -> Callable[[object], str]:
    def check(value: object) -> str:
        if not isinstance(value, dict) or value.get("gender") not in ("F", "M", "MIXED", "U"):
            return "ENTITY_LOOKUP_ANSWER_INVALID: no gender F/M/MIXED/U"
        if value["gender"] != "U" and not (isinstance(value.get("source"), int) and 1 <= value["source"] <= count
                                            and isinstance(value.get("quote"), str) and len(value["quote"].strip()) >= 2):
            return "ENTITY_LOOKUP_ANSWER_INVALID: a gender needs a source number and a quote"
        return ""
    return check


def make(ctx: Ctx) -> Callable[[Obj, Sequence[str]], list[Evidence]]:
    """The lookup `entity_settle.settle` calls: (object, the clip's masked sentences) -> evidence.  Never raises for a
    lookup that finds nothing or fails; a model that cannot be had is the same (the object stays on its class default)."""
    task = persona_observe.task_of(ctx)
    cid = ctx.state.data["clip"]["cid"]
    witness = {"cid": cid, "recording_date": ctx.session.get("recording_date")}

    def lookup(obj: Obj, masked: Sequence[str]) -> list[Evidence]:
        """Every name the object goes by, in the model's order, until one gives a gender (a group is often named first by
        what it is - 两个电竞选手 - and only later by what it is called)."""
        names = [n for n in dict.fromkeys(obj.names) if n][:NAMES_TRIED]
        if not names:
            obj.looked_up = NOT_FOUND
            return []
        found: list[Evidence] = []
        failed = False
        for n, name in enumerate(names, 1):
            found = _lookup_name(obj, name, masked, n)
            failed = failed or obj.looked_up == FAILED
            if found or obj.looked_up == FOUND:
                return found
        obj.looked_up = FAILED if failed else NOT_FOUND      # one name that could not be asked leaves "not found" unproven
        return []

    def _lookup_name(obj: Obj, name: str, masked: Sequence[str], n: int) -> list[Evidence]:
        """`n`: the name's place in the object's names; each name's check is its own call (`-lookup-<object>-<n>`), so its
        prompt and answer files under cpa/ are its own and a later name does not write over them."""
        known = knowledge_observe.fact(task, name, ATTR)
        if known is not None:
            obj.looked_up = FOUND
            ev = known["evidence"]
            return [Evidence("observed", known["value"], ref=str(ev.get("ref") or ""), quote=str(ev.get("quote") or ""))]
        material, failed = _material_for(ctx, name)
        missed = FAILED if failed else NOT_FOUND      # a search that failed leaves "not found" unproven
        if not material:
            obj.looked_up = missed
            return []
        sentences = "\n".join(f"- {t}" for t in masked if name in t)[:1500] or "（没有直接含这个名字的句子）"
        rows = "\n".join(f"[{i}] {text}（出处：{src}）" for i, (text, src) in enumerate(material, 1))
        record = es.ask(ctx, f"{PURPOSE}-lookup-{obj.id}-{n}", _render("entity_lookup.md", name=name, sentences=sentences, rows=rows),
                      purpose=PURPOSE, json_object=True, accepts=_accepts(len(material)))
        if not _cpa_ok(record):
            obj.looked_up = FAILED
            return []
        try:
            answer = cast("dict[str, Any]", _json_from_text(record["response_text"]))
        except ValueError:
            obj.looked_up = FAILED
            return []
        if _accepts(len(material))(answer) or answer.get("about") is not True or answer["gender"] == "U":
            obj.looked_up = missed
            return []
        text, source = material[int(answer["source"]) - 1]
        quote = _flat(str(answer["quote"]).strip())
        if quote not in _flat(text):
            obj.looked_up = NOT_FOUND      # a quote that is not in the row it names is not evidence
            return []
        obj.looked_up = FOUND
        if answer["gender"] == "MIXED":
            obj.group, obj.group_reason = "mixed", {"kind": "search", "ref": source, "quote": quote}
            return []
        if obj.group in ep.GROUP_MARKERS:
            obj.group, obj.group_reason = "same_gender", {}
        evidence = {"kind": "search", "ref": source, "quote": quote, "at": utc_now()}
        knowledge_observe.add_fact(task, name=name, attr=ATTR, value=str(answer["gender"]), evidence=evidence,
                                   witness={**witness, "quotes": [quote]}, of=obj.node)
        return [Evidence("search", str(answer["gender"]), ref=source, quote=quote)]

    return lookup
