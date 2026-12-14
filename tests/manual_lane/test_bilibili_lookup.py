"""Bilibili's own search is a layer of every in-circle lookup (bilibili_lookup): NOT_FOUND is concluded only after it was
asked, and when it fails the conclusion is FAILED (查询失败), never NOT_FOUND.  Hermetic: the Bilibili HTTP client is a
replay of responses recorded from the public search API (tests/fixtures/bilibili_lookup; the rows are the
live rows, in the minimal {code, data: {result, numResults}} envelope) and the WBI route answers with the recorded
data.v_voucher challenge, as the live API did, so the real PublicBilibili.search fallback route is on the path."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, FakeSearch, context_answer, make_ctx, srt
from test_circle_context import ITEM, _answer, _cand, _context, _merge

from src.autoslice.knowledge_graph import Graph, Node, Source
from src.autoslice.manual_lane import circle_context as cc
from src.autoslice.manual_lane import graph_context as gc
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import work_lookup as wl
from src.autoslice.manual_lane.runner import StepOutcome
from src.autoslice.timely_term_crawler import CachedResponse
from tests.test_external_duplicate_check import NOW

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
RECORDED = FIXTURES / "bilibili_lookup"
NAV = json.loads((FIXTURES / "external_duplicate_check/protocol_cases.json").read_text())["nav"]
VOUCHER = json.loads((FIXTURES / "external_duplicate_check/recorded_search_voucher.json").read_text())
DUET = json.loads((RECORDED / "search_limo_zhouyi_duet.json").read_text())        # 「礼墨 轴伊 合唱」
PAIR = json.loads((RECORDED / "search_limo_zhouyi_pair.json").read_text())        # 「礼墨 轴伊」: the two members' names
CAT = json.loads((RECORDED / "search_limi_cat_loving.json").read_text())          # 「李豆沙 米汀 Cat Loving」
EMPTY = json.loads((RECORDED / "search_empty.json").read_text())                  # a query Bilibili has nothing for
GRAPH: wl.TopicGraph = {"entities": []}
WITNESS_BV = "BV1FDyWzaEwd"                                                      # コネクト/羁绊 【礼墨x轴伊】
CAT_BV = "BV1Zp1szYEDC"                                                          # 【米汀×李豆沙】「キャットラビング」


class RecordedBilibili:
    """BoundedHttpClient replay: the nav (WBI key) and the WBI search (a v_voucher challenge, as recorded) are always
    answered; the other public search answers `answers[keyword]` for the first keyword the query contains, else EMPTY.
    `broken` makes every request fail."""

    def __init__(self, answers=None, *, broken: Exception | None = None):
        self.answers, self.broken, self.urls = dict(answers or {}), broken, []

    def fetch(self, url, *, headers=None):
        self.urls.append(url)
        if self.broken is not None:
            raise self.broken
        assert "Cookie" not in (headers or {})
        if "/nav" in url:
            payload = NAV
        elif "/wbi/search/type" in url:
            payload = VOUCHER
        else:
            assert "/search/type?" in url, url
            keyword = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["keyword"][0]
            payload = next((p for k, p in self.answers.items() if k in keyword), EMPTY)
        return CachedResponse(json.dumps(payload).encode(), "application/json", NOW)


class CircleOnlyWeb(wl.WebLookup):
    """The real WebLookup (its Bilibili layer included) with the other network layers answering "nothing": moegirl,
    Baidu and a general search do not index the circle's duets , and no search router is configured."""

    def bangumi(self, query, *, limit=5):
        return []

    def zhwiki(self, query, *, limit=3):
        return []

    def baike(self, query):
        return []


def _web(client: RecordedBilibili) -> CircleOnlyWeb:
    return CircleOnlyWeb(search_mcp_url="", bilibili_client=lambda: client)


def _videos(out: wl.LookupResult) -> list[str]:
    return [str(row["url"]) for row in out["results"] if row.get("layer") == "bilibili"]


# ----- work_lookup.lookup: the doubt lane's lookup ----------------------------------------------------------------
def test_a_duet_that_exists_only_on_bilibili_is_found_by_the_bilibili_layer():
    out = wl.lookup("礼墨 轴伊 合唱", GRAPH, web=_web(RecordedBilibili({"礼墨": DUET})))
    assert out["status"] == "FOUND" and out["source"] == "bilibili"
    assert f"https://www.bilibili.com/video/{WITNESS_BV}" in _videos(out)
    row = next(r for r in out["results"] if WITNESS_BV in str(r["url"]))
    assert row["title"] == "コネクト/羁绊 【礼墨x轴伊】" and "礼墨Sumi" in str(row["snippet"]) and "2026-11-20" in str(row["snippet"])


def test_an_unseen_pairing_enters_through_the_same_layer():
    out = wl.lookup("李豆沙 米汀 Cat Loving", GRAPH, web=_web(RecordedBilibili({"Cat Loving": CAT})))
    assert out["status"] == "FOUND" and any(CAT_BV in url for url in _videos(out))


def test_not_found_is_concluded_only_after_bilibili_answered_empty():
    client = RecordedBilibili()
    out = wl.lookup("某某并不存在的联动", GRAPH, web=_web(client))
    assert out["status"] == "NOT_FOUND" and out["results"] == []
    layer = next(x for x in out["layers"] if x["layer"] == "bilibili")
    assert layer["n"] == 0 and "error" not in layer
    assert any("/search/type?" in url and "keyword=" in url for url in client.urls)           # it really asked Bilibili


@pytest.mark.parametrize("broken", [OSError("HTTP 412"), None], ids=["network", "challenge-on-both-routes"])
def test_a_bilibili_failure_is_a_failed_lookup_not_a_not_found(broken):
    client = RecordedBilibili({"某": VOUCHER}) if broken is None else RecordedBilibili(broken=broken)
    out = wl.lookup("某某并不存在的联动", GRAPH, web=_web(client))
    layer = next(x for x in out["layers"] if x["layer"] == "bilibili")
    assert "PUBLIC_SEARCH_UNAVAILABLE" in layer["error"] and out["status"] == "FAILED" and out["results"] == []


def test_a_topic_graph_hit_answers_without_asking_bilibili():
    graph: wl.TopicGraph = {"entities": [{"canonical_zh": "礼墨", "entity_id": "p:1", "kind": "person"}]}
    client = RecordedBilibili()
    assert wl.lookup("礼墨", graph, web=_web(client))["status"] == "FOUND" and client.urls == []


def test_the_process_line_of_a_doubt_lookup_says_failed_not_none_found():
    from src.autoslice.manual_lane import step3_adjudicate as sa

    failed = wl.lookup("某某并不存在的联动", GRAPH, web=_web(RecordedBilibili(broken=OSError("HTTP 412"))))
    missing = wl.lookup("某某并不存在的联动", GRAPH, web=_web(RecordedBilibili()))
    assert "查询失败" in sa._lookup_process({"甲": failed})[0] and "没找到" not in sa._lookup_process({"甲": failed})[0]
    assert "没找到" in sa._lookup_process({"乙": missing})[0]


# ----- circle_context: the title step's lookup of a reference, through step 6 -------------------------------------
def _title_step(tmp_path, adapter, item, found: dict[str, tuple[str, list[str]]] | None = None):
    cpa = FakeCpa([_answer(_cand("她半分钟后真的破防了"))], merges=[_merge(item)],
                  context=lambda prompt: context_answer(prompt, found))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = adapter
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    return ctx, cpa, _context(ctx)["terms"][0]


def test_the_title_step_finds_a_reference_on_bilibili_when_no_web_search_is_configured(tmp_path):
    item = {"term": "Cat Loving", "cues": [2], "why": "笑点靠它才看得懂"}
    url = f"https://www.bilibili.com/video/{CAT_BV}"
    ctx, cpa, term = _title_step(tmp_path, _web(RecordedBilibili({"Cat Loving": CAT})), item,
                                 {"Cat Loving": ("米汀和李豆沙合唱的キャットラビング", [url])})
    assert term["status"] == "FOUND" and term["sources"] == [url]
    assert {q["layer"] for q in term["queries"]} == {"bilibili"} and "title-context" in cpa.calls


def test_a_bare_cp_name_that_bilibili_does_not_index_stays_not_found_but_the_readers_guess_with_members_finds_it(tmp_path):
    """Recorded live Bilibili's search for the bare CP name 「幽墨小轴」 returns nothing; the duet is found by the
    members' names.  The subtitle path (references.for_subtitles) passes the reader's guess (`likely`) to the same look_up."""
    url = f"https://www.bilibili.com/video/{WITNESS_BV}"
    cpa = FakeCpa([], context=lambda prompt: context_answer(prompt, {"幽墨小轴": ("礼墨与轴伊的合唱《羁绊》", [url])}))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = _web(RecordedBilibili({"礼墨": DUET}))

    def asked(likely: str) -> cc.TermContext:
        item = cc.TermContext(term="幽墨小轴", cues=[2], why="x", queries=[], status="", note="", sources=[], reason="")
        if likely:
            item["likely"] = likely
        cc.look_up(ctx, [item], {2: "2 幽墨小轴好甜"}, [])
        return item

    bare = asked("")
    assert [q["query"] for q in bare["queries"]] == ["幽墨小轴", "幽墨小轴 李豆沙"] and bare["status"] == "UNCONFIGURED"
    guessed = asked("礼墨 轴伊 合唱")
    assert guessed["status"] == "FOUND" and guessed["sources"] == [url]


def test_the_title_step_concludes_not_found_only_with_bilibili_asked_and_empty(tmp_path):
    client = RecordedBilibili()
    _, cpa, term = _title_step(tmp_path, _web(client), {"term": "某某并不存在的联动", "cues": [2], "why": "x"})
    assert term["status"] == "UNCONFIGURED"                       # no web search entry; Bilibili was asked and had nothing
    assert term["queries"] and all(q["layer"] == "bilibili" and q["error"] == "" for q in term["queries"])
    assert any("/search/type?" in url for url in client.urls) and "title-context" not in cpa.calls
    _, _, term = _title_step(_mk(tmp_path / "web"), CircleOnlyWebConfigured(client), ITEM)
    assert term["status"] == "NOT_FOUND" and term["reason"] == "检索没有返回结果"


class CircleOnlyWebConfigured(CircleOnlyWeb):
    """The same, with a search router that is configured and finds nothing."""

    def __init__(self, client):
        super().__init__(search_mcp_url="https://router.invalid/mcp", bilibili_client=lambda: client)

    def web(self, query, *, limit=5, timeout=None):
        return []


@pytest.mark.parametrize("web_configured", [False, True])
def test_a_bilibili_failure_is_a_failed_reference_never_not_found(tmp_path, web_configured):
    client = RecordedBilibili(broken=OSError("HTTP 412"))
    adapter = CircleOnlyWebConfigured(client) if web_configured else _web(client)
    _, cpa, term = _title_step(tmp_path, adapter, ITEM)
    assert term["status"] == "FAILED" and "PUBLIC_SEARCH_UNAVAILABLE" in term["reason"]
    assert all(q["error"] for q in term["queries"] if q.get("layer") == "bilibili") and "title-context" not in cpa.calls


def test_a_model_that_finds_nothing_after_a_bilibili_failure_is_still_a_failed_reference(tmp_path):
    rows = [{"title": "联盟简介", "url": "https://wiki.example.org/union", "snippet": "几位主播组成的企划"}]
    search = FakeSearch(configured=True, default=rows, bilibili_raises=RuntimeError("PUBLIC_SEARCH_UNAVAILABLE: x"))
    _, cpa, term = _title_step(tmp_path, search, ITEM)             # the model is asked and answers "found: false"
    assert "title-context" in cpa.calls
    assert term["status"] == "FAILED" and "PUBLIC_SEARCH_UNAVAILABLE" in term["reason"]
    _, _, term = _title_step(_mk(tmp_path / "ok"), FakeSearch(configured=True, default=rows), ITEM)
    assert term["status"] == "NOT_FOUND"                           # the control: Bilibili answered (empty), model found nothing


def test_the_ordinary_lookup_provider_has_the_bilibili_layer():
    """The guard: a provider without a Bilibili layer is not a lookup provider, so no member can skip it."""
    assert "bilibili" in vars(wl.LookupProvider) and "bilibili" in vars(cc.Searcher)   # 3.11 has no __protocol_attrs__
    assert callable(wl.WebLookup.bilibili)


def _mk(path: Path) -> Path:
    path.mkdir()
    return path


# ----- the title path: the clip's own clues (people named beside the term) become a Bilibili query -----------------
def _person(name):
    return Node(f"person:{name}", "person", {"display": name}, (), f"{name}是虚拟主播", "accepted",
                (Source("ledger", "assets/x.json", None),), None, None)


def _knowing(monkeypatch, *names):
    graph = gc.GraphContext(gc.COMBINED, "", Graph([_person(n) for n in names], []))
    monkeypatch.setattr(gc, "read", lambda ctx, texts, chat=(): graph)


def _title_step_with_chat(tmp_path, adapter, item, chat, found=None):
    cpa = FakeCpa([_answer(_cand("她半分钟后真的破防了"))], merges=[_merge(item)],
                  context=lambda prompt: context_answer(prompt, found))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = adapter
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir()
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(chat, ensure_ascii=False), encoding="utf-8")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    return ctx, cpa, _context(ctx)["terms"][0]


CP = {"term": "幽墨小轴", "cues": [2], "why": "笑点靠它才看得懂"}
CHAT = [{"t_s": 3.0, "text": "默肯定是礼墨吧"}, {"t_s": 5.0, "text": "轴伊也在吧"}, {"t_s": 300.0, "text": "远处说到李豆沙"}]


def test_the_title_path_finds_the_witness_duet_by_the_names_said_beside_the_cp_name(tmp_path, monkeypatch):
    """Witness (clip 1533470): the title step asks about the bare CP name 「幽墨小轴」, which Bilibili does not index; the chat
    near its cue names 礼墨 and 轴伊, whom the graph knows."""
    _knowing(monkeypatch, "礼墨", "轴伊", "米汀")
    url = f"https://www.bilibili.com/video/{WITNESS_BV}"
    client = RecordedBilibili({"礼墨 轴伊": PAIR})
    _, cpa, term = _title_step_with_chat(tmp_path, _web(client), CP, CHAT, {"幽墨小轴": ("礼墨与轴伊的合唱《羁绊》", [url])})
    assert term["clues"] == ["礼墨", "轴伊"]                       # nearest chat first; the far line and 米汀 are not clues
    assert [q["query"] for q in term["queries"]] == ["幽墨小轴", "礼墨 轴伊", "幽墨小轴 李豆沙"]   # <= 4 Bilibili searches
    assert term["status"] == "FOUND" and term["sources"] == [url] and "title-context" in cpa.calls


def test_a_term_with_no_clue_names_still_asks_bilibili_and_stays_not_found_on_empty(tmp_path, monkeypatch):
    _knowing(monkeypatch, "礼墨", "轴伊")
    client = RecordedBilibili({"礼墨 轴伊": PAIR})
    chat = [{"t_s": 3.0, "text": "好甜好甜"}, {"t_s": 300.0, "text": "礼墨轴伊"}]        # the names are said, but far from the cue
    _, _, term = _title_step_with_chat(tmp_path, CircleOnlyWebConfigured(client), CP, chat)
    assert "clues" not in term or term["clues"] == []
    assert [q["query"] for q in term["queries"] if q.get("layer") == "bilibili"] == ["幽墨小轴", "幽墨小轴 李豆沙"]
    assert term["status"] == "NOT_FOUND" and term["reason"] == "检索没有返回结果"


def test_the_host_and_an_unknown_name_are_not_clue_names(tmp_path, monkeypatch):
    _knowing(monkeypatch, "李豆沙", "礼墨")
    chat = [{"t_s": 3.0, "text": "李豆沙你看礼墨又来了"}, {"t_s": 4.0, "text": "还有一个路人甲"}]
    _, _, term = _title_step_with_chat(tmp_path, _web(RecordedBilibili()), CP, chat)
    assert term["clues"] == ["礼墨"]
