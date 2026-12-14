"""Entity settlement: the gender lookup asks the Search Router the question itself, not only the name.

work_lookup.lookup answers "what is this name" and stops at the first layer that names it.  On 12-05 that ended every
gender lookup of 礼墨Sumi / 礼墨 / 礼墨墨 before the Search Router was asked: a Baike card that says who she is and not which
gender, a Qing-dynasty homonym, a Jinjiang author.  The Search Router, asked 「礼墨Sumi 性别」, gives pages that say it.

Synthetic names and rows only.
"""

from __future__ import annotations

import json
import re

from test_entity_lookup import DEFAULTS, NEW, ScriptCpa
from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import entity_lookup as el
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import work_lookup

HOMONYM = {"title": "某某", "abstract": "某某，清代官员。", "url": "https://baike.test/homonym"}
SAYS_IT = {"title": "某某 - 百科", "url": "https://wiki.test/mm", "snippet": "某某是一名虚拟主播。" + "设定 " * 80 + "真实身份是怯生少女。"}


class Web:
    """Free layers: Baike gives a homonym that names the query (which ends work_lookup's chain).  The Search Router
    answers only the question 「<name> 性别」 with `asked`."""

    def __init__(self, *, configured=True, asked=(SAYS_IT,), router_down=False):
        self.web_configured, self.asked_rows, self.router_down = configured, list(asked), router_down
        self.web_calls: list[tuple[str, dict]] = []

    def bangumi(self, q):
        return []

    def bangumi_characters(self, _id):
        return []

    def zhwiki(self, q):
        return []

    def baike(self, q):
        return [dict(HOMONYM)] if q == "某某" else []

    def bilibili(self, q, **_kw):
        raise AssertionError("work_lookup stops before Bilibili: Baike named the query")

    def web(self, q, **kw):
        self.web_calls.append((q, kw))
        if self.router_down:
            raise OSError("router down")
        return [dict(r) for r in self.asked_rows] if q == el.ATTR_QUERY.format(name="某某") else []


def model(prompt):
    """Reads the rows like the prompt asks: a gender only with a quote from the row that says it."""
    if "查证：这个名字" not in prompt:
        return NEW
    for n, row in re.findall(r"^\[(\d+)\] (.*)$", prompt, flags=re.M):
        if "少女" in row:
            return {"about": True, "gender": "F", "source": int(n), "quote": "真实身份是怯生少女", "why": "设定"}
    return {"about": False, "gender": "U", "why": "同名的另一个人"}


def run(tmp_path, web):
    cpa = ScriptCpa(model)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = web
    return ctx, es.settle(ctx, ["某某来了，他笑了"], [], DEFAULTS, lookup=el.make(ctx))


def test_a_name_whose_lookup_stops_at_a_homonym_is_found_by_asking_the_router_the_question(tmp_path):
    web = Web()
    ctx, res = run(tmp_path, web)
    assert res.texts == ["某某来了，她笑了"]
    obj = res.record["objects"][0]
    assert obj["looked_up"] == "found" and obj["evidence"][0]["ref"] == "https://wiki.test/mm"
    assert web.web_calls == [("某某 性别", {"limit": el.ROWS_KEPT, "snippet_max": el.ATTR_SNIPPET})]
    prompt = next(p for p in ctx.adapters.cpa.prompts if "查证：这个名字" in p)
    assert prompt.index("https://wiki.test/mm") < prompt.index("https://baike.test/homonym")      # the question's rows first


def test_a_failed_router_leaves_not_found_unproven(tmp_path):
    _ctx, res = run(tmp_path, Web(router_down=True))
    assert res.texts == ["某某来了，他笑了"] and res.record["objects"][0]["looked_up"] == "failed"


def test_control_no_router_configured_is_the_lookup_alone_and_a_homonym_finds_nothing(tmp_path):
    web = Web(configured=False)
    _ctx, res = run(tmp_path, web)
    assert web.web_calls == [] and res.record["objects"][0]["looked_up"] == "not_found"
    assert res.texts == ["某某来了，他笑了"]


def test_control_a_router_row_that_does_not_name_the_person_is_not_read(tmp_path):
    other = {"title": "别人", "url": "https://wiki.test/other", "snippet": "她是怯生少女"}
    ctx, res = run(tmp_path, Web(asked=(other,)))
    assert res.record["objects"][0]["looked_up"] == "not_found"
    assert all("https://wiki.test/other" not in p for p in ctx.adapters.cpa.prompts)


def test_the_router_keeps_as_much_of_a_result_as_the_caller_reads():
    body = json.dumps({"result": {"structuredContent": {"results": [{"title": "t", "url": "u", "snippet": "字" * 900}]}}})
    assert len(work_lookup._mcp_results(body)[0]["snippet"]) == work_lookup.SNIPPET_MAX
    assert len(work_lookup._mcp_results(body, snippet_max=el.ATTR_SNIPPET)[0]["snippet"]) == el.ATTR_SNIPPET
