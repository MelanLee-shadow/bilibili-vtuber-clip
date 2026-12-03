"""Offline acceptance of encyclopedia names through the ordinary news crawl."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import pytest

from src.autoslice import community_name_graph as names
from src.autoslice import news_event_crawler as crawler
from src.autoslice import news_event_graph as store
from src.autoslice.knowledge_graph import Edge, Graph, Node, Source, dump_graph, load_graph

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc)
OWNER = "李豆沙"
YUA = "悠亚Yua"
JOI = "轴伊Joi"
WIKI_HOST = "zh.moegirl.org.cn"
OWNER_PAGE = f"https://{WIKI_HOST}/{quote(OWNER)}"
JOI_PAGE = f"https://{WIKI_HOST}/{quote(JOI)}"
CP_QUOTE = "该cp名为悠豆沙，或者悠李"
NICK_QUOTE = "昵称：小轴、幽默小轴"
CONFIG = "community_name_wiki_sources.v1.json"
PROMPT = "prompts/community_name_wiki.txt"
CACHE = "community_name_wiki_cache.json"
VIDEO_URL = "https://www.bilibili.com/video/BVTEST01/"
NEWS_URL = "https://www.bilibili.com/opus/42"


def _member(entity_id, canonical, *surfaces):
    return {"entity_id": entity_id, "canonical": canonical, "official_surfaces": [canonical, *surfaces],
            "aliases": [], "affiliations": ["psplive"]}


MEMBERS = (
    _member("bilibili:1", OWNER, "豆沙"),
    _member("bilibili:666726799", YUA, "悠亚"),
    _member("bilibili:3", JOI, "轴伊"),
)


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _owner_page(quote=CP_QUOTE):
    return f"{OWNER}和悠亚是好友。{quote}。"


class FakeClock:
    def __init__(self):
        self.seconds = 0.0

    def __call__(self):
        return self.seconds

    def sleep(self, seconds):
        self.seconds += seconds


class FakeRouter:
    def __init__(self, pages):
        self.pages = pages
        self.web_calls = []
        self.page_calls = []
        self.news_rows = []
        self.extra_rows = []
        self.on_page = None

    def web(self, query, *, limit=5, timeout=None):
        self.web_calls.append((query, timeout))
        if WIKI_HOST not in query and "百科" not in query:
            return self.news_rows[:limit]
        for url in self.pages:
            subject = unquote(urlsplit(url).path.rsplit("/", 1)[1])
            if subject in query:
                rows = [*self.extra_rows, {"url": url, "title": f"{subject} - 萌娘百科", "snippet": subject}]
                return rows[:limit]
        return self.extra_rows[:limit]

    def page(self, url, about, *, timeout=None):
        self.page_calls.append((url, timeout))
        if self.on_page is not None:
            self.on_page(timeout)
        page = self.pages.get(url, "")
        if isinstance(page, Exception):
            raise page
        return page


class FakeModel:
    def __init__(self, answers):
        self.answers = answers
        self.wiki_calls = []
        self.news_items = []

    def __call__(self, prompt, *, timeout_seconds=None):
        if "一位人物和一份人物百科页" not in prompt:
            return json.dumps({"items": self.news_items}, ensure_ascii=False)
        self.wiki_calls.append((prompt, timeout_seconds))
        found = next((relations for text, relations in self.answers.items() if text in prompt), [])
        if isinstance(found, Exception):
            raise found
        if isinstance(found, str):
            return found
        return json.dumps({"relations": found}, ensure_ascii=False)


def _pair(name, quote=CP_QUOTE, partner="悠亚"):
    return {"name": name, "kind": "pairing", "partner": partner, "quote": quote}


def _nick(name):
    return {"name": name, "kind": "nickname", "quote": NICK_QUOTE}


def _make_repo(repo):
    owner = Node(f"person:{OWNER}", "person", {"display": OWNER}, ("豆沙",), "", "accepted",
                 (Source("ledger", "test"),))
    dump_graph(Graph([owner], []), repo)


@pytest.fixture
def roots(tmp_path):
    repo = tmp_path / "repo"
    _make_repo(repo)
    (repo / "prompts").mkdir()
    (repo / PROMPT).write_bytes((ROOT / "assets/lidousha" / PROMPT).read_bytes())
    _write_json(repo / CONFIG, {"schema_version": "vtuber-slice.community-name-wiki-sources.v1",
                                "wiki_source_hosts": [WIKI_HOST], "wiki_page_limit": 4})
    return repo, tmp_path / "runtime"


def _crawl(roots, router, model, *, members=MEMBERS, relations=(), state=None, day=0, budget=60, clock=None,
           community_enabled=True, origin_limit=0, clip_names=()):
    repo, runtime = roots
    snapshot = repo / "community_names.json"
    _write_json(snapshot, {"schema_version": names.SNAPSHOT_SCHEMA, "relations": list(relations)})
    community = names.load(snapshot, state, runtime.parent / names.ORIGINS_FILE, [], people=members) \
        if community_enabled else None
    clock = clock or FakeClock()
    search = crawler.RouterSearch(router, deadline=clock() + budget, clock=clock, sleep=clock.sleep)
    crawler.crawl(owner=OWNER, repo_root=repo, runtime_root=runtime, registry={"members": list(members)},
                  dynamics=None, search=search, llm_call=model, now=NOW + dt.timedelta(days=day),
                  community=community, clock=clock, max_seeds=1, origin_limit=origin_limit,
                  clip_names=list(clip_names))
    return store.load_combined(repo, runtime), json.loads((runtime / store.REPORT_FILE).read_text(encoding="utf-8"))


def _edges(graph, source, kind):
    return [edge for edge in graph.edges if edge.from_id == source and edge.type == kind]


def _sources(item):
    return {(source.kind, source.ref) for source in item.sources}


@pytest.fixture
def bilibili_pair(tmp_path):
    relation = {"entity_id": "bilibili:1", "canonical": OWNER, "surface": "悠豆沙",
                "relation_kind": "pairing_of", "first_seen_at": "2026-12-01T00:00:00Z"}
    state = tmp_path / "community_name_state.json"
    _write_json(state, {"schema_version": names.STATE_SCHEMA, "mappings": [
        {"entity_id": "bilibili:1", "surface": "悠豆沙",
         "evidence": [{"published_at": "2026-11-22T00:00:00Z", "url": VIDEO_URL}]}]})
    return {"relations": [relation], "state": state}


def test_person_pages_add_all_cp_names_and_registry_only_nicknames(roots):
    router = FakeRouter({OWNER_PAGE: _owner_page() + "\n本页面最后编辑于2026年11月30日。",
                         JOI_PAGE: f"{JOI}\n{NICK_QUOTE}"})
    model = FakeModel({CP_QUOTE: [_pair("悠豆沙"), _pair("悠李")],
                       NICK_QUOTE: [_nick("小轴"), _nick("幽默小轴")]})

    graph, _ = _crawl(roots, router, model)

    for name in ("悠豆沙", "悠李"):
        term, = graph.find(name)
        assert term.kind == "term" and term.status == "candidate" and term.valid is None
        edges = _edges(graph, term.id, "pairing_of")
        assert {graph.nodes[e.to_id].names["display"] for e in edges} == {OWNER, YUA}
        assert all(("search", OWNER_PAGE) in _sources(edge) for edge in edges)
        assert all(CP_QUOTE in (edge.note or "") for edge in edges)
        assert all("2026年11月30日" in (edge.note or "") for edge in edges)
        assert all(any(s.kind == "search" and s.ref == OWNER_PAGE and s.at.startswith("2026-12-02T")
                       for s in edge.sources) for edge in edges)
    yua, = graph.find(YUA)
    assert yua.kind == "person" and yua.status == "candidate"
    assert _sources(yua) >= {
        ("official", "https://space.bilibili.com/666726799"), ("search", OWNER_PAGE)}
    for name in ("小轴", "幽默小轴"):
        alias, = graph.find(name)
        edge, = _edges(graph, alias.id, "alias_of")
        assert graph.nodes[edge.to_id].names["display"] == JOI
        assert ("search", JOI_PAGE) in _sources(edge)
    assert len(model.wiki_calls) == 2
    assert all(timeout is not None and 0 < timeout <= 60 for _, timeout in model.wiki_calls)


def test_wiki_source_also_runs_when_the_bilibili_snapshot_is_unavailable(roots):
    graph, _ = _crawl(roots, FakeRouter({OWNER_PAGE: _owner_page()}),
                      FakeModel({CP_QUOTE: [_pair("悠豆沙")]}), community_enabled=False)
    term, = graph.find("悠豆沙")
    assert {graph.nodes[e.to_id].names["display"] for e in _edges(graph, term.id, "pairing_of")} == {OWNER, YUA}


def test_wiki_requires_allowed_host_original_quote_and_resolved_per_member_spelling(roots):
    unknown_quote = f"{OWNER}与某某的CP名为某豆沙。"
    fake_quote = f"{OWNER}与悠亚的CP名为悠沙。"
    missing_character_quote = f"{OWNER}与悠亚的CP名为豆沙团。"
    missing_partner_quote = f"{OWNER}这对的CP名为月豆沙。"
    punctuation_quote = f"{OWNER}与甲-乙的CP名为豆沙-。"
    fallback_page = f"https://{WIKI_HOST}/wiki/{quote(OWNER)}"
    foreign_page = f"https://{WIKI_HOST}.unauthorized.test/{quote(OWNER)}"
    router = FakeRouter({
        fallback_page: "\n".join((_owner_page(), unknown_quote, missing_character_quote, missing_partner_quote,
                                    punctuation_quote)),
    })
    router.extra_rows = [
        {"url": foreign_page, "title": f"{OWNER} - 萌娘百科", "snippet": OWNER},
    ]
    model = FakeModel({CP_QUOTE: [
        _pair("悠豆沙"), _pair("某豆沙", quote=unknown_quote, partner="某某"),
        _pair("悠沙", quote=fake_quote), _pair("豆沙团", quote=missing_character_quote),
        _pair("月豆沙", quote=missing_partner_quote, partner="月月"),
        _pair("豆沙-", quote=punctuation_quote, partner="甲-乙"),
    ]})

    graph, report = _crawl(roots, router, model)

    fetched_urls = {url for url, _ in router.page_calls}
    assert fallback_page in fetched_urls and foreign_page not in fetched_urls
    assert graph.find("悠豆沙")
    new_partner, = graph.find("某某")
    assert new_partner.kind == "person" and new_partner.status == "candidate"
    assert ("search", fallback_page) in _sources(new_partner)
    new_term, = graph.find("某豆沙")
    assert {graph.nodes[e.to_id].names["display"] for e in _edges(graph, new_term.id, "pairing_of")} == {OWNER, "某某"}
    assert not any(graph.find(name) for name in ("悠沙", "豆沙团", "月豆沙", "月月", "豆沙-", "甲-乙"))
    wiki = report["community"]["wiki"]
    rejected = {item["name"]: item["why"] for item in wiki["rejected"]}
    assert "quote not in page" in rejected["悠沙"]
    assert "partner not in page" in rejected["月豆沙"]
    assert "不含成员的字" in rejected["豆沙团"]
    assert "不含成员的字" in rejected["豆沙-"]


def test_cache_reuses_unchanged_page_and_reextracts_changed_page(roots):
    changed_quote = "李豆沙与悠亚的CP名为悠豆。"
    router = FakeRouter({OWNER_PAGE: _owner_page()})
    model = FakeModel({CP_QUOTE: [_pair("悠豆沙")], changed_quote: [_pair("悠豆", quote=changed_quote)]})

    first, _ = _crawl(roots, router, model)
    assert first.find("悠豆沙")
    assert (roots[1].parent / CACHE).is_file()
    assert len(model.wiki_calls) == 1

    # A fresh graph root with the shared cache shows that observations are replayed from cache.
    other_roots = roots[0], roots[1].parent / "other-runtime"
    unchanged, _ = _crawl(other_roots, router, model, day=1)
    term, = unchanged.find("悠豆沙")
    assert len(_edges(unchanged, term.id, "pairing_of")) == 2
    assert len(model.wiki_calls) == 1

    router.pages[OWNER_PAGE] = _owner_page(changed_quote)
    changed, _ = _crawl(roots, router, model, day=2)
    assert changed.find("悠豆")
    assert len(model.wiki_calls) == 2


def test_cached_answer_is_checked_again_against_page_text(roots):
    router = FakeRouter({OWNER_PAGE: _owner_page()})
    model = FakeModel({CP_QUOTE: [_pair("悠沙", quote="页面上没有这句悠沙")]})
    _, first = _crawl(roots, router, model, members=MEMBERS[:1])
    _, second = _crawl(roots, router, model, members=MEMBERS[:1], day=1)
    for report in (first, second):
        assert any(row["name"] == "悠沙" and row["why"] == "quote not in page"
                   for row in report["community"]["wiki"]["rejected"])
    assert len(model.wiki_calls) == 1


def test_wiki_page_limit_rotates_to_people_least_recently_read(roots):
    roster = (*MEMBERS, *(_member(f"bilibili:{i}", name) for i, name in
                         enumerate(("暮雨", "春藤", "竹星"), start=4)))
    pages = {f"https://{WIKI_HOST}/{quote(m['canonical'])}": m["canonical"] for m in roster}
    router = FakeRouter(pages)
    model = FakeModel({})

    _crawl(roots, router, model, members=roster)
    first = [url for url, _ in router.page_calls]
    assert len(first) == len(set(first)) == 4

    router.page_calls.clear()
    _crawl(roots, router, model, members=roster, day=1)
    second = [url for url, _ in router.page_calls]
    assert len(second) == len(set(second)) == 4
    assert (set(pages) - set(first)) <= set(second)


def test_people_the_clips_name_are_read_before_the_rotation_reaches_them(roots):
    roster = (*MEMBERS, *(_member(f"bilibili:{i}", name) for i, name in
                         enumerate(("暮雨", "春藤", "竹星", "云杉", "白桦"), start=4)))
    pages = {f"https://{WIKI_HOST}/{quote(m['canonical'])}": m["canonical"] for m in roster}
    router = FakeRouter(pages)
    model = FakeModel({})
    wanted_page = f"https://{WIKI_HOST}/{quote('竹星')}"

    _crawl(roots, router, model, members=roster)
    assert wanted_page not in [url for url, _ in router.page_calls]  # the plain rotation leaves it for a later day

    router.page_calls.clear()
    _crawl(roots, router, model, members=roster, day=1, clip_names=["竹星 / 竹心", "无关的梗"])
    assert [url for url, _ in router.page_calls][0] == wanted_page

    router.page_calls.clear()
    _crawl(roots, router, model, members=roster, day=2, clip_names=["竹星 / 竹心"])
    assert wanted_page not in [url for url, _ in router.page_calls]  # read yesterday: the rotation goes on


def test_same_cp_from_bilibili_and_wiki_keeps_both_sources(roots, bilibili_pair):
    graph, _ = _crawl(roots, FakeRouter({OWNER_PAGE: _owner_page()}),
                      FakeModel({CP_QUOTE: [_pair("悠豆沙")]}), **bilibili_pair)

    term, = graph.find("悠豆沙")
    assert term.valid == {"from": "2026-11-22", "until": None}
    evidence = {("crawler", VIDEO_URL), ("search", OWNER_PAGE)}
    edges = _edges(graph, term.id, "pairing_of")
    assert len(edges) == 2
    assert {graph.nodes[e.to_id].names["display"] for e in edges} == {OWNER, YUA}
    assert all(_sources(edge) >= evidence for edge in edges)


def test_existing_accepted_pair_is_reported_without_completing_or_changing_it(roots):
    repo, _ = roots
    original = load_graph(repo)
    term = Node("term:悠豆沙", "term", {"display": "悠豆沙"}, (), "已确认的CP", "accepted",
                (Source("ledger", "original"),))
    owner_id = f"person:{OWNER}"
    edge = Edge(f"{term.id}|pairing_of|{owner_id}", "pairing_of", term.id, owner_id, "accepted",
                (Source("ledger", "original"),), note="原注释")
    dump_graph(Graph([*original.nodes.values(), term], [edge]), repo)
    before = load_graph(repo)
    router = FakeRouter({OWNER_PAGE: _owner_page()})
    model = FakeModel({CP_QUOTE: [_pair("悠豆沙")]})

    result, report = _crawl(roots, router, model)
    assert result.nodes == before.nodes and result.edges == before.edges
    assert load_graph(repo).nodes == before.nodes and load_graph(repo).edges == before.edges
    wiki = report["community"]["wiki"]
    assert [item["name"] for item in wiki["observations"]] == ["悠豆沙"]
    assert [item["name"] for item in wiki["already_known"]] == ["悠豆沙"]
    assert wiki["folded"] == []


def test_existing_candidate_pair_is_reported_without_changing_it(roots):
    router = FakeRouter({OWNER_PAGE: _owner_page()})
    model = FakeModel({CP_QUOTE: [_pair("悠豆沙")]})
    before, _ = _crawl(roots, router, model)
    term, = before.find("悠豆沙")
    assert term.status == "candidate"
    assert len(_edges(before, term.id, "pairing_of")) == 2

    router.pages[OWNER_PAGE] += "\n本页面最后编辑于2026年12月3日。"
    result, report = _crawl(roots, router, model, day=1)

    assert result.nodes == before.nodes and result.edges == before.edges
    wiki = report["community"]["wiki"]
    assert [item["name"] for item in wiki["observations"]] == ["悠豆沙"]
    assert [item["name"] for item in wiki["already_known"]] == ["悠豆沙"]
    assert wiki["folded"] == []


def test_existing_candidate_nickname_is_reported_without_changing_it(roots):
    router = FakeRouter({JOI_PAGE: f"{JOI}\n{NICK_QUOTE}"})
    model = FakeModel({NICK_QUOTE: [_nick("幽默小轴")]})
    before, _ = _crawl(roots, router, model)
    alias, = before.find("幽默小轴")
    assert alias.status == "candidate" and len(_edges(before, alias.id, "alias_of")) == 1
    result, report = _crawl(roots, router, model, day=1)
    assert result.nodes == before.nodes and result.edges == before.edges
    wiki = report["community"]["wiki"]
    assert [item["name"] for item in wiki["already_known"]] == ["幽默小轴"]
    assert wiki["folded"] == []


def _cached_pages(roots):
    path = roots[1].parent / CACHE
    return json.loads(path.read_text(encoding="utf-8"))["pages"] if path.exists() else {}


@pytest.mark.parametrize(
    "failed_answer, diagnostic",
    [(RuntimeError("fake extraction failure"), "fake extraction failure"),
     ("malformed response", "JSONDecodeError")],
    ids=["model-error", "malformed-json"],
)
def test_failed_model_answer_retries_unchanged_page(roots, failed_answer, diagnostic):
    router = FakeRouter({OWNER_PAGE: _owner_page()})
    model = FakeModel({CP_QUOTE: failed_answer})
    first, report = _crawl(roots, router, model, members=MEMBERS[:1])

    assert not first.find("悠豆沙")
    assert any(diagnostic in error for error in report["errors"])
    assert not _cached_pages(roots)
    assert len(model.wiki_calls) == 1

    model.answers[CP_QUOTE] = [_pair("悠豆沙")]
    second, report = _crawl(roots, router, model, members=MEMBERS[:1], day=1)

    assert second.find("悠豆沙")
    assert len(model.wiki_calls) == 2
    assert model.wiki_calls[0][0] == model.wiki_calls[1][0]
    assert report["community"]["wiki"]["counts"]["cache_hits"] == 0


def test_failed_page_fetch_is_retried_next_round(roots):
    router = FakeRouter({OWNER_PAGE: RuntimeError("fake page failure")})
    model = FakeModel({CP_QUOTE: [_pair("悠豆沙")]})
    first, report = _crawl(roots, router, model, members=MEMBERS[:1])

    assert not first.find("悠豆沙")
    assert any("fake page failure" in error for error in report["errors"])
    assert not _cached_pages(roots)
    assert len(router.page_calls) == 1
    assert not model.wiki_calls

    router.pages[OWNER_PAGE] = _owner_page()
    second, _ = _crawl(roots, router, model, members=MEMBERS[:1], day=1)

    assert second.find("悠豆沙")
    assert [url for url, _ in router.page_calls] == [OWNER_PAGE, OWNER_PAGE]
    assert len(model.wiki_calls) == 1


def test_changed_page_model_failure_does_not_modify_success_cache(roots):
    router = FakeRouter({OWNER_PAGE: _owner_page()})
    model = FakeModel({CP_QUOTE: [_pair("悠豆沙")]})
    _crawl(roots, router, model, members=MEMBERS[:1])
    cache_path = roots[1].parent / CACHE
    saved = cache_path.read_bytes()
    router.pages[OWNER_PAGE] += "\n新内容。"
    model.answers[CP_QUOTE] = RuntimeError("temporary model failure")
    _crawl(roots, router, model, members=MEMBERS[:1], day=1)
    assert cache_path.read_bytes() == saved
    model.answers[CP_QUOTE] = [_pair("悠豆沙")]
    _crawl(roots, router, model, members=MEMBERS[:1], day=2)
    assert len(model.wiki_calls) == 3
    assert cache_path.read_bytes() != saved


def test_legacy_cached_failure_is_ignored_and_retried(roots):
    import hashlib

    page = _owner_page()
    digest = hashlib.sha256(page.encode("utf-8")).hexdigest()
    _write_json(roots[1].parent / CACHE, {
        "schema_version": "vtuber-slice.community-name-wiki-cache.v1",
        "pages": {OWNER_PAGE: {digest: {"entity_id": "bilibili:1", "error": "old failure"}}},
        "attempts": {}, "urls": {}, "sequence": 0,
    })
    router = FakeRouter({OWNER_PAGE: page})
    model = FakeModel({CP_QUOTE: [_pair("悠豆沙")]})
    graph, _ = _crawl(roots, router, model, members=MEMBERS[:1])
    assert graph.find("悠豆沙") and len(model.wiki_calls) == 1
    stored = _cached_pages(roots)[OWNER_PAGE][digest]
    assert "raw" in stored and "error" not in stored


def test_successful_empty_extraction_is_cached_for_unchanged_page(roots):
    router = FakeRouter({OWNER_PAGE: _owner_page()})
    model = FakeModel({})
    first, _ = _crawl(roots, router, model, members=MEMBERS[:1])

    assert not first.find("悠豆沙")
    assert OWNER_PAGE in _cached_pages(roots)
    assert len(model.wiki_calls) == 1

    second, report = _crawl(roots, router, model, members=MEMBERS[:1], day=1)

    assert not second.find("悠豆沙")
    assert [url for url, _ in router.page_calls] == [OWNER_PAGE, OWNER_PAGE]
    assert len(model.wiki_calls) == 1
    assert report["community"]["wiki"]["counts"]["cache_hits"] == 1


def test_router_rejects_redirect_metadata_to_a_non_wiki_host():
    from src.autoslice.manual_lane.work_lookup import WebLookup

    lookup = WebLookup(search_mcp_url="http://fake.test/mcp")
    lookup._tool = lambda name, args, **kwargs: json.dumps({"result": {"structuredContent": {"documents": [
        {"url": "https://elsewhere.test/page", "content": "not a wiki page"}]}}})
    with pytest.raises(RuntimeError, match="non-whitelisted"):
        lookup.page(OWNER_PAGE, OWNER, timeout=1, allowed_hosts=[WIKI_HOST])


def test_failed_wiki_pages_do_not_add_origin_model_calls_to_bilibili_path(roots):
    class TrackingModel(FakeModel):
        def __init__(self):
            super().__init__({})
            self.origins = []

        def __call__(self, prompt, *, timeout_seconds=None):
            if '"origins"' in prompt:
                self.origins.append(prompt)
                return '{"origins": []}'
            return super().__call__(prompt, timeout_seconds=timeout_seconds)

    repo, runtime = roots
    disabled = runtime.parent / "no-wiki"
    _make_repo(disabled)
    relation = {"entity_id": "bilibili:1", "canonical": OWNER, "surface": "豆小李",
                "relation_kind": "alias_of", "first_seen_at": "2026-12-01T00:00:00Z"}
    old_model, new_model = TrackingModel(), TrackingModel()
    old, old_report = _crawl((disabled, runtime.parent / "baseline-runtime"), FakeRouter({}), old_model,
                             relations=[relation], origin_limit=1)
    new, new_report = _crawl((repo, runtime), FakeRouter({}), new_model, relations=[relation], origin_limit=1)
    assert len(old_model.origins) == len(new_model.origins) == 1
    assert old.nodes == new.nodes and old.edges == new.edges
    assert old_report["community"]["origins"] == new_report["community"]["origins"]


def test_wiki_timeout_stops_optional_pass_without_changing_bilibili_results(roots, bilibili_pair):
    repo, runtime = roots
    disabled = runtime.parent / "no-wiki"
    _make_repo(disabled)
    clock = FakeClock()
    budget = 5
    router = FakeRouter({OWNER_PAGE: TimeoutError("test page deadline"), JOI_PAGE: NICK_QUOTE})
    router.news_rows = [{"url": NEWS_URL, "title": "李豆沙参加冬日歌会", "snippet": "12月2日冬日歌会"}]
    model = FakeModel({NICK_QUOTE: [_nick("小轴")]})
    model.news_items = [{"url": NEWS_URL, "kind": "event", "name": "冬日歌会",
                         "valid_from": "2026-12-02", "date_basis": "12月2日",
                         "participants": [{"name": OWNER, "kind": "person", "relation": "participates_in"}]}]

    baseline, _ = _crawl((disabled, runtime.parent / "baseline-runtime"), router, model, **bilibili_pair)

    web_calls_at_timeout = []

    def spend_remaining_time(timeout):
        assert timeout is not None and 0 < timeout <= budget - clock()
        clock.sleep(timeout)
        web_calls_at_timeout.append(len(router.web_calls))

    router.on_page = spend_remaining_time
    graph, report = _crawl((repo, runtime), router, model, clock=clock, budget=budget, **bilibili_pair)

    assert len(router.page_calls) == 1 and router.page_calls[0][0] == OWNER_PAGE
    assert web_calls_at_timeout == [len(router.web_calls)]
    assert not model.wiki_calls
    assert graph.nodes == baseline.nodes and graph.edges == baseline.edges
    assert graph.find("悠豆沙") and graph.find("冬日歌会")
    assert any("test page deadline" in error for error in report["errors"])
