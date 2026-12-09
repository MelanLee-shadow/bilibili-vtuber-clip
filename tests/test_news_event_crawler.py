"""News/event crawler: seeds from existing data, CPA-judged findings as candidate graph, failures reported.

No network, no real CPA: the search client and the CPA callable are fakes (the suite blocks the real CPA channel).
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

from src.autoslice import news_event_crawler as crawler
from src.autoslice import news_event_graph as store
from src.autoslice import news_event_judge as judge
from src.autoslice.knowledge_graph import (
    Edge, Graph, GraphError, Node, Source, dump_graph, load_graph)
from src.autoslice.llm_client import LlmCallError
from src.autoslice.news_event_seeds import derive_seeds, dynamics_texts

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2010, 5, 6, 21, 0, tzinfo=dt.timezone.utc)
STAMP = "2010-05-06T21:00:00Z"
OWNER = "李豆沙"
LEDGER = (Source("ledger", "test", None),)


def _node(kind, name, aliases=(), status="accepted"):
    return Node(f"{kind}:{name}", kind, {"display": name}, tuple(aliases), "", status, LEDGER)


def _edge(a, kind, b):
    return Edge(f"{a}|{kind}|{b}", kind, a, b, "accepted", LEDGER)


@pytest.fixture
def repo(tmp_path):
    """A small accepted graph: the owner (with an alias node), two people, a project and a group."""
    nodes = [_node("person", OWNER, ["小李"]), _node("person", "豆沙"), _node("person", "安晚"),
             _node("person", "礼墨"), _node("project", "女大夜谈"), _node("group", "矮人联盟"),
             _node("term", "kmx")]
    edges = [_edge("person:豆沙", "alias_of", f"person:{OWNER}"),
             _edge("person:安晚", "participates_in", "project:女大夜谈")]
    root = tmp_path / "repo"
    dump_graph(Graph(nodes, edges), root)
    return root


def _registry(*members):
    return {"members": [{"canonical": c, "official_surfaces": [c], "aliases": [], "affiliations": a}
                        for c, a in members]}


def _dynamics(*texts):
    """Owner dynamics posted before crawler.POST_DAYS: seeds for the web search, not results of their own (those are
    tested with `_post` below)."""
    return {"items": [{"dynamic_id": str(i), "published_at": "2010-04-13T00:00:00Z", "text": t} for i, t in enumerate(texts)]}


# ---- seeds ---------------------------------------------------------------------------------------------------------

def test_seeds_come_from_owner_dynamics_graph_and_rotating_roster(repo):
    graph = load_graph(repo)
    registry = _registry((OWNER, ["psplive"]), ("甲", ["psplive"]), ("乙", ["psplive"]), ("丙", ["psplive"]),
                         ("丁", ["virtuareal"]))
    dynamics = _dynamics("今晚和安晚[安晚_爱心]一起，小李也来，礼墨[礼墨_x]不在", "豆沙豆沙")
    seeds = derive_seeds(owner=OWNER, graph=graph, registry=registry, dynamics=dynamics,
                         extracted=["塔露拉航天"], day=0, limit=8)
    by_name = {s.name: s.origin for s in seeds}
    assert seeds[0].name == OWNER and seeds[0].origin == "owner"
    assert by_name["安晚"] == "dynamics" and by_name["塔露拉航天"] == "dynamics"
    assert by_name["女大夜谈"] == "graph" and by_name["矮人联盟"] == "graph"
    assert "豆沙" not in by_name and "小李" not in by_name, "the owner's own names are not seeds"
    assert "kmx" not in by_name, "a term node is not an event source"
    assert "丁" not in by_name, "a roster member of another affiliation is not related to the owner"
    assert len({s.name for s in seeds}) == len(seeds)
    # the emote tag [礼墨_x] is not text: 礼墨 is mentioned only in the prose, which does name her
    assert by_name["礼墨"] == "dynamics"
    assert "礼墨" not in dynamics_texts(_dynamics("好[礼墨_x]"))[0]


def test_roster_window_rotates_with_the_day_and_limit_is_hard(repo):
    graph = load_graph(repo)
    members = [(OWNER, ["psplive"])] + [(f"成员{i}", ["psplive"]) for i in range(6)]
    registry = _registry(*members)
    picked = []
    for day in range(3):
        seeds = derive_seeds(owner=OWNER, graph=graph, registry=registry, dynamics=None, day=day, limit=6)
        assert len(seeds) == 6
        picked.append({s.name for s in seeds if s.origin == "roster"})
    assert len(picked[0] | picked[1] | picked[2]) > len(picked[0])
    assert all(len(p) == 3 for p in picked)  # owner + 2 graph seeds leave 3 of the 6 slots to the roster


def test_missing_inputs_still_give_the_owner_and_graph_seeds(repo):
    seeds = derive_seeds(owner=OWNER, graph=load_graph(repo), registry=None, dynamics=None, day=1, limit=10)
    assert [s.origin for s in seeds] == ["owner", "graph", "graph"]


# ---- judge contract -------------------------------------------------------------------------------------------------

ROWS = [("安晚", [{"title": "t1", "url": "https://x.test/1", "snippet": "s"},
                  {"title": "t2", "url": "https://x.test/2", "snippet": "s"}])]


def _answer(*items):
    return json.dumps({"items": list(items)}, ensure_ascii=False)


def _item(url="https://x.test/1", **fields):
    base = {"url": url, "kind": "event", "name": "新企划", "valid_from": "2010-05-01", "date_basis": "11月8日",
            "participants": [{"name": "东爱璃", "kind": "person", "relation": "participates_in"}]}
    return base | fields


def test_judgement_keeps_contract_items_and_counts_the_rest():
    raw = _answer(_item(), _item(url="https://made.up/"), _item(kind="rumour"),
                  _item(participants=[{"name": "x", "kind": "person", "relation": "loves"}]),
                  _item(url="https://x.test/2", valid_from="2010-04-13"), _item(url="https://x.test/2",
                                                                                  valid_from="soon"))
    found, rejected = judge.parse_judgement(raw, ROWS)
    assert [f.url for f in found] == ["https://x.test/1", "https://x.test/2"]
    assert found[1].valid_from == "2010-04-13" and found[0].seed == "安晚"
    assert sum(rejected.values()) == 4
    assert "url is not one of the search results" in rejected


@pytest.mark.parametrize("raw", ["not json at all", '{"items": "nope"}', "[]"])
def test_a_malformed_envelope_raises(raw):
    with pytest.raises((judge.JudgeError, LlmCallError)):
        judge.parse_judgement(raw, ROWS)


def test_mentions_must_occur_in_the_text():
    texts = ["今晚和安晚玩塔露拉航天"]
    got = judge.parse_mentions(json.dumps({"mentions": ["安晚", "塔露拉航天", "编造的人", "安晚"]},
                                          ensure_ascii=False), texts)
    assert got == ["安晚", "塔露拉航天"]


# ---- candidate graph ------------------------------------------------------------------------------------------------

def _cands(findings, graph, *, now):
    return store.candidates_from(findings, graph, {e.id for e in graph.edges}, now=now)


def _finding(**fields):
    found, _ = judge.parse_judgement(_answer(_item(**fields)), ROWS)
    return found[0]


def test_known_nodes_are_referenced_and_new_ones_become_candidates(repo):
    graph = load_graph(repo)
    finding = _finding(kind="project", id="project:女大夜谈", name="女大夜话", participants=[
        {"name": "安晚", "kind": "person", "relation": "participates_in"},   # edge already accepted
        {"name": "礼墨", "kind": "person", "id": "person:礼墨", "relation": "participates_in"},
        {"name": "东爱璃", "kind": "person", "relation": "participates_in"}])
    (nodes, edges), left_out = _cands([finding], graph, now=STAMP)
    assert left_out == 0
    assert set(nodes) == {"person:东爱璃"}, "the project and the people the graph knows are not copied"
    assert set(edges) == {"person:礼墨|participates_in|project:女大夜谈", "person:东爱璃|participates_in|project:女大夜谈"}
    for item in (*nodes.values(), *edges.values()):
        assert item.status == "candidate"
        assert item.sources == (Source("search", "https://x.test/1", STAMP),)


def test_new_event_with_a_known_and_a_new_participant(repo):
    graph = load_graph(repo)
    finding = _finding(name="女高夜谈", aliases=["女高夜话"], summary="三人新企划", valid_from="2010-04-13",
                       participants=[{"name": "安晚", "kind": "person", "relation": "founded"},
                                     {"name": "新人甲", "kind": "person", "relation": "participates_in"}])
    (nodes, edges), _ = _cands([finding], graph, now=STAMP)
    assert set(nodes) == {"event:女高夜谈", "person:新人甲"}
    assert nodes["event:女高夜谈"].aliases == ("女高夜话",)
    assert nodes["event:女高夜谈"].valid == {"from": "2010-04-13", "until": None}
    assert set(edges) == {"person:安晚|founded|event:女高夜谈", "person:新人甲|participates_in|event:女高夜谈"}


def test_output_validates_with_the_repository_graph_but_not_alone(tmp_path, repo):
    graph = load_graph(repo)
    finding = _finding(kind="project", id="project:女大夜谈", name="女大夜谈",
                       participants=[{"name": "东爱璃", "kind": "person", "relation": "participates_in"},
                                     {"name": "礼墨", "kind": "person", "relation": "founded"}])
    candidates, _ = _cands([finding], graph, now=STAMP)
    runtime = tmp_path / "runtime"
    combined = store.write_runtime_graph(repo, runtime, candidates, {"ok": True})
    assert "person:礼墨|founded|project:女大夜谈" in {e.id for e in combined.edges}
    assert store.load_combined(repo, runtime).nodes["person:东爱璃"].status == "candidate"
    assert json.loads((runtime / store.REPORT_FILE).read_text()) == {"ok": True}
    with pytest.raises(GraphError):  # an edge points at an accepted node that lives in the repository graph
        load_graph(runtime)


def test_a_failed_validation_leaves_the_previous_output_untouched(tmp_path, repo, monkeypatch):
    graph = load_graph(repo)
    first, _ = _cands([_finding(name="旧企划")], graph, now=STAMP)
    runtime = tmp_path / "runtime"
    store.write_runtime_graph(repo, runtime, first, {"run": 1})
    before = (runtime / "knowledge/nodes.jsonl").read_bytes()

    def broken(*_args, **_kwargs):
        raise GraphError("bad")

    monkeypatch.setattr(store, "load_combined", broken)
    second, _ = _cands([_finding(name="新企划")], graph, now=STAMP)
    with pytest.raises(GraphError):
        store.write_runtime_graph(repo, runtime, second, {"run": 2})
    assert (runtime / "knowledge/nodes.jsonl").read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["repo", "runtime"], "no staging directory is left behind"


def test_accumulation_merges_sources_and_drops_stale_items(repo):
    graph = load_graph(repo)
    old_stamp = "2009-08-08T00:00:00Z"
    stale, _ = _cands([_finding(name="过期企划")], graph, now=old_stamp)
    kept, _ = _cands([_finding(name="常青企划")], graph, now=old_stamp)
    again, _ = _cands([_finding(name="常青企划", url="https://x.test/2")], graph, now=STAMP)
    merged = store.accumulate((stale[0] | kept[0], stale[1] | kept[1]), again, repo=graph, now=STAMP)
    assert "event:过期企划" not in merged[0] and "event:常青企划" in merged[0]
    assert {s.ref for s in merged[0]["event:常青企划"].sources} == {"https://x.test/1", "https://x.test/2"}
    assert all("过期企划" not in key for key in merged[1]), "edges of a dropped node go with it"
    assert any("常青企划" in key for key in merged[1])


# ---- the run --------------------------------------------------------------------------------------------------------

class FakeLookup:
    def __init__(self, rows=None, fail=()):
        self.queries, self.rows, self.fail = [], rows or {}, set(fail)

    def web(self, query, limit=5):
        self.queries.append(query)
        if any(word in query for word in self.fail):
            raise RuntimeError("search router down")
        for word, rows in self.rows.items():
            if word in query:
                return rows
        return []


def _search(lookup, **kw):
    return crawler.RouterSearch(lookup, deadline=10**9, sleep=lambda s: None, **kw)


def _cpa(answer=None, mentions=(), error=None):
    calls = []

    def call(prompt):
        calls.append(prompt)
        if error:
            raise error
        if "只输出 JSON：{\"mentions\"" in prompt:
            return json.dumps({"mentions": list(mentions)}, ensure_ascii=False)
        return answer(prompt) if callable(answer) else answer or _answer()

    call.calls = calls
    return call


def _run(tmp_path, repo, lookup, llm, **kw):
    kwargs = dict(owner=OWNER, repo_root=repo, runtime_root=tmp_path / "runtime",
                  registry=kw.pop("registry", _registry((OWNER, ["psplive"]), ("甲", ["psplive"]))),
                  dynamics=kw.pop("dynamics", _dynamics("和安晚一起玩塔露拉航天")), search=_search(lookup),
                  llm_call=llm, now=NOW, max_seeds=10)
    return crawler.crawl(**(kwargs | kw))


RESULT = {"title": "女高夜谈开播", "url": "https://x.test/1", "snippet": "李豆沙、安晚、东爱璃的新夜谈企划"}


def test_a_run_turns_judged_results_into_a_validated_candidate_graph(tmp_path, repo):
    lookup = FakeLookup({"塔露拉航天": [RESULT]})
    llm = _cpa(_answer(_item(url=RESULT["url"], kind="project", name="女高夜谈", participants=[
        {"name": "安晚", "kind": "person", "relation": "founded"},
        {"name": "东爱璃", "kind": "person", "relation": "participates_in"}])), mentions=["塔露拉航天", "编造"])
    report = _run(tmp_path, repo, lookup, llm)
    assert any("塔露拉航天" in q for q in lookup.queries) and not any("编造" in q for q in lookup.queries)
    assert report.search["ok"] == report.search["attempted"] and report.cpa["judge_ok"] == 1
    assert report.new_nodes == ["person:东爱璃", "project:女高夜谈"]
    combined = store.load_combined(repo, tmp_path / "runtime")
    assert {n.id for n in combined.nodes.values() if n.status == "candidate"} == {"person:东爱璃", "project:女高夜谈"}
    assert all(s.kind == "search" and s.at == STAMP for n in combined.nodes.values() if n.status == "candidate"
               for s in n.sources)
    assert "安晚" in llm.calls[-1] and "person:安晚" in llm.calls[-1], "CPA is told the known nodes by id"
    # a second day with no new hit keeps what was found
    again = _run(tmp_path, repo, FakeLookup(), _cpa(), now=NOW + dt.timedelta(days=1))
    assert again.candidates == report.candidates


def test_partial_failure_is_counted_and_the_run_still_delivers(tmp_path, repo):
    lookup = FakeLookup({"塔露拉航天": [RESULT]}, fail=("甲",))
    llm = _cpa(_answer(_item(url=RESULT["url"], name="女高夜谈")), mentions=["塔露拉航天"])
    report = _run(tmp_path, repo, lookup, llm)
    assert report.search["failed"] == 1 and report.search["ok"] >= 1
    assert any("search '甲'" in e for e in report.errors)
    assert (tmp_path / "runtime/knowledge/nodes.jsonl").is_file()


def test_no_search_succeeding_is_a_failure_and_writes_nothing(tmp_path, repo):
    with pytest.raises(crawler.NewsEventError) as caught:
        _run(tmp_path, repo, FakeLookup(fail=(OWNER, "甲", "安晚", "塔露拉航天", "女大夜谈", "矮人联盟")), _cpa())
    assert caught.value.code == "sources_unavailable"
    assert not (tmp_path / "runtime").exists()


def test_cpa_answering_nothing_is_a_failure(tmp_path, repo):
    lookup = FakeLookup({OWNER: [RESULT]})
    with pytest.raises(crawler.NewsEventError) as caught:
        _run(tmp_path, repo, lookup, _cpa(error=LlmCallError("budget exhausted")))
    assert caught.value.code == "cpa_unavailable"
    assert caught.value.report.cpa["judge_failed"] >= 1 and not (tmp_path / "runtime").exists()


def test_unreadable_previous_graph_is_discarded_loudly(tmp_path, repo):
    broken = tmp_path / "runtime/knowledge"
    broken.mkdir(parents=True)
    (broken / "nodes.jsonl").write_text("{not json\n")
    (broken / "edges.jsonl").write_text("")
    report = _run(tmp_path, repo, FakeLookup({OWNER: [RESULT]}), _cpa())
    assert report.previous_discarded
    assert load_graph(repo) and store.load_combined(repo, tmp_path / "runtime")


# ---- rate limits ----------------------------------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def _http_429(retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("http://router", 429, "Too Many Requests", headers, io.BytesIO(b""))


class Flaky:
    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    def web(self, query, limit=5):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return [{"url": "https://x.test/1", "title": "t", "snippet": "s"}]


def test_a_429_is_waited_out_with_retry_after_and_the_gap_adapts():
    clock = Clock()
    flaky = Flaky([_http_429("30"), _http_429()])
    search = crawler.RouterSearch(flaky, deadline=1000, clock=clock, sleep=clock.sleep, jitter=lambda: 0.0)
    assert search.search("q") and flaky.calls == 3 and search.waits == 2
    assert clock.slept[0] == 30.0 and clock.slept[1] == 4.0  # Retry-After first, then 2**2 backoff
    assert search.interval == pytest.approx(3.2)  # 1 -> 2 -> 4 after two 429s, then x0.8 on success
    search.search("q2")  # the next search keeps the pace gap
    assert clock.slept[-1] > 0


def test_a_router_error_message_with_429_also_counts_as_rate_limited():
    clock = Clock()
    flaky = Flaky([RuntimeError("MCP error: upstream 429 too many requests")])
    search = crawler.RouterSearch(flaky, deadline=1000, clock=clock, sleep=clock.sleep, jitter=lambda: 0.0)
    assert search.search("q") and search.waits == 1


def test_rate_limit_gives_up_after_the_attempt_cap_and_other_errors_are_not_retried():
    clock = Clock()
    flaky = Flaky([_http_429() for _ in range(crawler.RATE_LIMIT_ATTEMPTS)])
    search = crawler.RouterSearch(flaky, deadline=10**6, clock=clock, sleep=clock.sleep, jitter=lambda: 0.0)
    with pytest.raises(urllib.error.HTTPError):
        search.search("q")
    assert flaky.calls == crawler.RATE_LIMIT_ATTEMPTS
    other = Flaky([RuntimeError("boom")])
    with pytest.raises(RuntimeError):
        crawler.RouterSearch(other, deadline=1000, clock=clock, sleep=clock.sleep).search("q")
    assert other.calls == 1


def test_the_wait_never_overruns_the_runs_deadline():
    clock = Clock()
    flaky = Flaky([_http_429("500")])
    search = crawler.RouterSearch(flaky, deadline=60, clock=clock, sleep=clock.sleep, jitter=lambda: 0.0)
    with pytest.raises(crawler.NewsEventError) as caught:
        search.search("q")
    assert caught.value.code == "runtime_budget_exhausted" and clock.slept == []


# ---- entry point ----------------------------------------------------------------------------------------------------

def _script():
    spec = importlib.util.spec_from_file_location("crawl_news_events", ROOT / "scripts/crawl_news_events.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_entry_point_help_parses():
    done = subprocess.run([sys.executable, str(ROOT / "scripts/crawl_news_events.py"), "--help"], cwd=ROOT,
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def _snapshots(tmp_path):
    registry, dynamics = tmp_path / "registry.json", tmp_path / "dynamics.json"
    members = [{"entity_id": f"psplive:{i}", "canonical": name, "official_surfaces": [name], "aliases": [],
                "official_mid": None, "affiliations": ["psplive"],
                "official_sources": [{"kind": "k", "url": "https://x.test/"}]}
               for i, name in enumerate([OWNER] + [f"成员{n}" for n in range(25)])]
    registry.write_text(json.dumps({
        "schema_version": "vtuber-slice.streamer-registry.v1", "status": "fresh", "members": members,
        "generated_at": STAMP, "expires_at": "2010-07-19T00:00:00+00:00", "sources": [],
        "occurrence_policy": "ENTITY_EXISTENCE_ONLY_NOT_CUE_OCCURRENCE_EVIDENCE", "authority": "x"}))
    dynamics.write_text("{}")  # invalid on purpose: one bad input is a note, not the end of the run
    return registry, dynamics


def test_entry_point_exit_codes(tmp_path, monkeypatch, capsys):
    script = _script()
    registry, dynamics = _snapshots(tmp_path)
    runtime = tmp_path / "graph"
    lookup = FakeLookup({OWNER: [RESULT]})
    llm = _cpa(_answer(_item(url=RESULT["url"], kind="group", name="新联盟")))
    monkeypatch.setattr(script, "WebLookup", lambda: lookup)
    monkeypatch.setattr(script, "build_llm_call", lambda config: llm)
    monkeypatch.setattr(script, "read_peer_posts", lambda notes: {})
    argv = ["--registry", str(registry), "--dynamics", str(dynamics), "--write-root", str(runtime),
            "--max-seeds", "6", "--now", STAMP]
    assert script.main(argv) == 0
    summary = capsys.readouterr().err
    assert "dynamics unavailable" in json.loads((runtime / store.REPORT_FILE).read_text())["errors"][0]
    assert '"new_nodes": 1' in summary
    candidates = store.load_combined(script.PROFILE.asset_root, runtime)  # the real repository graph + the output
    assert candidates.nodes["group:新联盟"].status == "candidate"

    monkeypatch.setattr(script, "WebLookup", lambda: FakeLookup(fail=("",)))
    assert script.main(argv) == 2
    assert "sources_unavailable" in capsys.readouterr().err
    monkeypatch.setattr(script, "WebLookup", lambda: lookup)
    monkeypatch.setattr(script, "build_llm_call", lambda config: _cpa(error=LlmCallError("CPA quota exhausted")))
    assert script.main(argv) == 2
    assert "cpa_unavailable" in capsys.readouterr().err


# ---- the accounts' own dynamics (the channel's request) --------

POSTS_NOW = dt.datetime(2010, 5, 26, 2, 0, tzinfo=dt.timezone.utc)


def _post(ident, at, text):
    return {"dynamic_id": ident, "published_at": at, "text": text}


def test_recent_dynamics_of_the_owner_and_the_peers_are_results_of_their_own():
    owner = {"items": [_post("11", "2010-05-23T13:22:00+00:00", "我们明天晚上八点的女大矿工见噢[脸红]"),
                       _post("10", "2010-05-17T15:13:00+00:00", "晚安小熊")]}
    peers = {"安晚awa": [_post("21", "2010-05-24T17:10:00+00:00", "晚安矿工是对的但我要晕倒了!"),
                        _post("x", "2010-05-24T15:00:00+00:00", "坏行"), _post("22", "2010-05-24T16:00:00", "无时区"),
                        _post("23", "2010-05-24T16:00:00+00:00", "")],
             "礼墨Sumi": [], OWNER: [_post("99", "2010-05-24T00:00:00+00:00", "主播的动态只取快照里的")]}
    got = crawler.post_batches(OWNER, owner, peers, POSTS_NOW)
    assert [seed for seed, _ in got] == ["B站动态·李豆沙", "B站动态·安晚awa"]
    (_, mine), (_, hers) = got
    assert mine == [{"title": "李豆沙 自己发的 B 站动态（发布于 2010-05-23）", "url": "https://www.bilibili.com/opus/11",
                     "snippet": "我们明天晚上八点的女大矿工见噢"}], "older than POST_DAYS left out, emotes removed"
    assert hers == [{"title": "安晚awa 自己发的 B 站动态（发布于 2010-05-26）", "url": "https://www.bilibili.com/opus/21",
                     "snippet": "晚安矿工是对的但我要晕倒了!"}], "the date is Beijing's; bad id, naive time, no text left out"


def test_a_collab_the_host_announces_and_her_guest_posts_about_becomes_news(tmp_path, repo):
    owner = {"items": [_post("11", "2010-05-23T13:22:00+00:00", "我们明天晚上八点的女大矿工见噢")]}
    peers = {"安晚": [_post("21", "2010-05-24T15:33:00+00:00", "晚安矿工是对的但我要晕倒了!")]}

    def answer(prompt):
        if "B站动态·" not in prompt.split("检索材料：", 1)[-1]:
            return _answer()
        return _answer(
            _item(url="https://www.bilibili.com/opus/11", name="女大矿工", valid_from="2010-05-23",
                  date_basis="发布于 2010-05-23", participants=[{"name": OWNER, "kind": "person", "relation": "founded"}]),
            _item(url="https://www.bilibili.com/opus/21", name="女大矿工", valid_from="2010-05-24",
                  date_basis="发布于 2010-05-24", participants=[{"name": "安晚", "kind": "person",
                                                                 "relation": "participates_in"}]))
    llm = _cpa(answer)
    report = _run(tmp_path, repo, FakeLookup(), llm, dynamics=owner, peer_posts=peers, now=POSTS_NOW)
    asked = [p for p in llm.calls if "B站动态·" in p.split("检索材料：", 1)[-1]]
    assert len(asked) == 1 and "女大矿工见噢" in asked[0] and "矿工是对的" in asked[0], "both accounts in one call"
    assert report.search["post_rows"] == 2 and report.per_seed["B站动态·安晚"] == {"rows": 1, "findings": 1}
    assert report.inputs["peer_posts"] is True
    combined = store.load_combined(repo, tmp_path / "runtime")
    event = next(n for n in combined.nodes.values() if n.names["display"] == "女大矿工")
    assert event.status == "candidate"
    assert {s.ref for s in event.sources} == {"https://www.bilibili.com/opus/11", "https://www.bilibili.com/opus/21"}
    assert {(e.from_id, e.type) for e in combined.edges if e.to_id == event.id} == {
        (f"person:{OWNER}", "founded"), ("person:安晚", "participates_in")}


def test_peer_dynamics_are_read_for_the_registry_accounts_and_a_refusal_is_a_note(monkeypatch):
    script = _script()
    from src.autoslice.manual_lane import collab_guests, dynamics_feed

    monkeypatch.setattr(collab_guests, "accounts", lambda: {"安晚awa": 1, "礼墨Sumi": 2})

    def recent(uid):
        if uid == 2:
            raise dynamics_feed.FeedError("uid 2: empty first page (risk control)")
        return [_post("21", "2010-05-24T15:33:00+00:00", "矿工")]
    monkeypatch.setattr(dynamics_feed, "recent", recent)
    notes = []
    assert script.read_peer_posts(notes) == {"安晚awa": [_post("21", "2010-05-24T15:33:00+00:00", "矿工")]}
    assert notes == ["peer dynamics 礼墨Sumi: FeedError: uid 2: empty first page (risk control)"]


# ---- one thing, one node ---------------------------------------------------------------------------------------------

def test_a_later_spelling_of_a_found_candidate_joins_it_instead_of_adding_a_twin(tmp_path, repo):
    graph = load_graph(repo)
    first, _ = _cands([_finding(name="女高夜谈", summary="旧")], graph, now="2010-04-13T00:00:00Z")
    known = store.with_candidates(graph, first)
    variants = [_finding(name="女高夜话", id="event:女高夜谈", url="https://x.test/2", summary="新"),
                _finding(name="女高夜谈", url="https://x.test/2")]  # same spelling, no id: found by name
    (nodes, _), left_out = _cands(variants, known, now=STAMP)
    assert left_out == 0 and set(nodes) == {"event:女高夜谈", "person:东爱璃"}  # the participant is re-confirmed too
    merged = store.accumulate(first, (nodes, {}), repo=graph, now=STAMP)
    node = merged[0]["event:女高夜谈"]
    assert "女高夜话" in node.aliases and node.summary == "新" and node.names == {"display": "女高夜谈"}
    assert {s.ref for s in node.sources} == {"https://x.test/1", "https://x.test/2"}


def test_a_spelling_shared_by_an_accepted_node_and_a_candidate_resolves_to_the_accepted_one(repo):
    graph = load_graph(repo)
    twin = Node("event:女大夜谈", "event", {"display": "女大夜谈"}, (), "", "candidate", (Source("search", "u", STAMP),))
    known = store.with_candidates(graph, ({twin.id: twin}, {}))
    (nodes, edges), _ = _cands([_finding(kind="project", name="女大夜谈", participants=[
        {"name": "东爱璃", "kind": "person", "relation": "participates_in"}])], known, now=STAMP)
    assert set(nodes) == {"person:东爱璃"} and list(edges) == ["person:东爱璃|participates_in|project:女大夜谈"]


def test_later_batches_and_later_days_are_shown_what_was_already_found(tmp_path, repo, monkeypatch):
    monkeypatch.setattr(crawler, "SEEDS_PER_JUDGE_CALL", 1)
    lookup = FakeLookup({"": [RESULT]})
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return _answer(_item(url=RESULT["url"], name="新企划")) if len(prompts) == 1 else _answer()

    _run(tmp_path, repo, lookup, _cpa(answer), dynamics=None)
    assert len(prompts) >= 2
    assert "event:新企划" not in prompts[0] and "event:新企划" in prompts[1]
    later = []
    _run(tmp_path, repo, lookup, _cpa(lambda p: later.append(p) or _answer()), dynamics=None,
         now=NOW + dt.timedelta(days=1))
    assert later and all("event:新企划" in p for p in later)


def test_a_seed_is_searched_with_the_owner_and_nothing_else():
    assert crawler._query("安晚", OWNER) == "安晚 李豆沙"
    assert OWNER in crawler._query(OWNER, OWNER) and "安晚" not in crawler._query(OWNER, OWNER)


def test_a_seed_no_result_mentions_is_searched_once_more():
    seen = []

    class Lookup:
        def web(self, query, limit=5):
            seen.append(query)
            hit = "联动 企划" in query
            return [{"url": "https://x.test/2" if hit else "https://x.test/1", "title": "安晚的夜谈" if hit else "无关",
                     "snippet": ""}]

    report = crawler.Report(STAMP, OWNER, {})
    rows = crawler._search_seed(_search(Lookup()), report, crawler.Seed("安晚", "graph"), OWNER)
    assert seen == ["安晚 李豆沙", "安晚 联动 企划"] and report.search["asked_again"] == 1
    assert [r["url"] for r in rows] == ["https://x.test/1", "https://x.test/2"]
    seen.clear()
    done = {"": [{"url": "u", "title": "安晚来了", "snippet": ""}]}
    assert crawler._search_seed(_search(FakeLookup(done)), report, crawler.Seed("安晚", "graph"), OWNER)
    assert report.search["asked_again"] == 1


# ---- time as news (owner 2010-05-16: window -9/+6 months; each item its own validity) ------------------------------

def test_an_item_needs_a_start_read_from_the_result_and_an_end_not_before_it():
    raw = _answer(_item(valid_from=None), _item(date_basis=None), _item(valid_until="2010-04-13"),
                  _item(url="https://x.test/2", valid_until="2010-05-21"))
    found, rejected = judge.parse_judgement(raw, ROWS)
    assert [(f.valid_from, f.valid_until) for f in found] == [("2010-05-01", "2010-05-21")]
    assert {"valid_from is required", "valid_until is before valid_from"} <= set(rejected)


def test_a_run_keeps_only_news_whose_time_overlaps_nine_months_back_and_six_ahead(tmp_path, repo):
    rows = [{"title": f"t{i}", "url": f"https://x.test/{i}", "snippet": "s"} for i in range(4)]
    llm = _cpa(_answer(
        _item(url=rows[0]["url"], name="国庆七天乐", valid_from="2008-10-04", valid_until="2008-10-22"),   # long over
        _item(url=rows[1]["url"], name="跨年夜谈", valid_from="2010-07-18", valid_until="2010-07-29"),
        _item(url=rows[2]["url"], kind="group", name="老联盟", valid_from="2006-04-10"),                  # still going
        _item(url=rows[3]["url"], name="明年夏祭", valid_from="2011-05-19", valid_until="2011-05-30")),   # too far ahead
        mentions=["塔露拉航天"])
    report = _run(tmp_path, repo, FakeLookup({"塔露拉航天": rows}), llm)
    assert report.rejected["outside the 9-month-back / 6-month-ahead window"] == 2
    names = {n.names["display"] for n in store.load_combined(repo, tmp_path / "runtime").nodes.values()
             if n.status == "candidate"}
    assert {"跨年夜谈", "老联盟"} <= names and not {"国庆七天乐", "明年夏祭"} & names


def test_items_collected_without_a_time_are_dated_or_dropped(tmp_path, repo):
    from src.autoslice.knowledge_graph import Graph, Node, dump_graph
    src = (Source("search", "https://x.test/2010/03/08/qi", "2010-05-02T00:00:00Z"),)
    old = [Node(id=f"event:{name}", kind="event", names={"display": name}, aliases=(), summary="国庆活动",
                status="candidate", sources=src) for name in ("七天乐", "某活动")]
    dump_graph(Graph(old, []), tmp_path / "runtime")

    def answer(prompt):
        if "当时没有记下时效" in prompt:
            return json.dumps({"items": [{"id": "event:七天乐", "valid_from": "2010-03-08", "valid_until": "2010-03-25",
                                          "date_basis": "2010/03/08"}]}, ensure_ascii=False)
        return _answer()
    report = _run(tmp_path, repo, FakeLookup(), _cpa(answer))
    assert report.cpa["dated"] == 1 and report.cpa["undatable_dropped"] == 1
    kept = store.load_combined(repo, tmp_path / "runtime").nodes
    assert kept["event:七天乐"].valid == {"from": "2010-03-08", "until": "2010-03-25"} and "event:某活动" not in kept


def test_load_previous_shadows_candidates_later_promoted_to_repo(tmp_path, repo):
    from src.autoslice.knowledge_graph import Edge, Graph, Node, Source, dump_graph
    src = (Source("search", "https://x.test/promoted", STAMP),)
    runtime = tmp_path / "runtime"
    dump_graph(Graph([
        Node("person:安晚", "person", {"display": "安晚"}, ("晚晚",), "低层简介", "candidate", src),
        Node("event:新活动", "event", {"display": "新活动"}, (), "未进仓活动", "candidate", src),
    ], [
        Edge("person:安晚|participates_in|project:女大夜谈", "participates_in", "person:安晚", "project:女大夜谈", "candidate", src),
        Edge("person:安晚|participates_in|event:新活动", "participates_in", "person:安晚", "event:新活动", "candidate", src),
    ]), runtime)

    combined = store.load_combined(repo, runtime)
    assert combined.nodes["person:安晚"].status == "accepted"
    assert combined.shadowed_nodes == ("person:安晚",)
    assert combined.shadowed_edges == ("person:安晚|participates_in|project:女大夜谈",)
    prev_nodes, prev_edges = store.load_previous(repo, runtime)
    assert set(prev_nodes) == {"event:新活动"}
    assert set(prev_edges) == {"person:安晚|participates_in|event:新活动"}


# ---- yuri work seeds (part B) ---------------------------------------------------------------------------------------

def test_yuri_work_seeds_produce_candidate_work_and_character_nodes(tmp_path, repo):
    nodes = [
        _node("person", OWNER),
        _node("work", "已收录作品"),
        _node("character", "已有角色"),
    ]
    edges = [_edge("character:已有角色", "character_of", "work:已收录作品")]
    dump_graph(Graph(nodes, edges), repo)
    seeds_doc = {
        "schema_version": "vtuber-slice.work-seeds.v1",
        "category": "yuri",
        "description": "Synthetic test work seeds.",
        "works": [
            {"name": "测试百合作品", "aliases": ["测百"]},
            {"name": "已收录作品", "aliases": []},
        ],
    }
    (repo / "yuri_work_seeds.json").write_text(json.dumps(seeds_doc, ensure_ascii=False), encoding="utf-8")
    work_url = "https://bangumi.tv/subject/999999"
    lookup = FakeLookup({"测试百合作品": [{"title": "测试百合作品", "url": work_url, "snippet": "角色 角色甲 角色乙"}]})

    def answer(prompt):
        if "作品及其主要角色" in prompt:
            return json.dumps({
                "work": {"name": "测试百合作品", "aliases": ["测百"], "summary": "测试百合 ADV。", "url": work_url},
                "characters": [
                    {"name": "角色甲", "aliases": ["甲"], "summary": "主角之一", "pronoun": "她", "url": work_url},
                    {"name": "角色乙", "aliases": [], "summary": "主角之一", "pronoun": "她", "url": work_url},
                ],
            }, ensure_ascii=False)
        return _answer()

    report = _run(tmp_path, repo, lookup, _cpa(answer), registry=None, dynamics=None)
    assert any("测试百合作品" in q for q in lookup.queries)
    assert not any("已收录作品" in q for q in lookup.queries)
    assert report.works is not None and report.works["skipped_covered"] == 1
    combined = store.load_combined(repo, tmp_path / "runtime")
    for nid in ("work:测试百合作品", "character:角色甲", "character:角色乙"):
        assert combined.nodes[nid].status == "candidate"
        assert combined.nodes[nid].valid is None
        assert combined.nodes[nid].sources == (Source("search", work_url, STAMP),)
    assert combined.nodes["character:角色甲"].pronoun == "她"
    edge_ids = {e.id for e in combined.edges if e.status == "candidate"}
    assert {"character:角色甲|character_of|work:测试百合作品", "character:角色乙|character_of|work:测试百合作品"} <= edge_ids


def test_repo_yuri_work_seeds_file_loads_and_includes_witness_work():
    from src.autoslice.news_event_seeds import load_work_seeds

    seeds = load_work_seeds(ROOT / "assets/lidousha")
    names = [s.name for s in seeds]
    assert len(names) == len(set(names))
    assert "魔法少女的魔女审判" in names
    for known in ("少女歌剧", "莉可丽丝", "与你相恋到生命尽头", "安达与岛村"):
        assert known in names


def test_work_and_character_resolution_checks_node_kind_and_seed_identity():
    from src.autoslice import knowledge_graph as kg

    real = load_graph(ROOT / "assets/lidousha")
    edge_ids = {e.id for e in real.edges}
    url = "https://example.test/search-result"
    for work, character in (("莉可丽丝", "一号角色"), ("BanG Dream! It's MyGO!!!!!", "椎名立希")):
        rows = [judge.Row(title=work, url=url, snippet=character)]
        raw = json.dumps({
            "work": {"name": work, "url": url},
            "characters": [{"name": character, "url": url}],
        }, ensure_ascii=False)
        parsed, rejected = judge.parse_work_judgement(raw, rows, seed_name=work, known=real)
        assert parsed is not None and not rejected
        added, left_out = store.candidates_from_work(parsed, real, edge_ids, now=STAMP)
        assert left_out == 0
        combined = store.with_candidates(real, added)
        kg._validate(combined, [*real.nodes, *added[0]], [*edge_ids, *added[1]])
        assert f"work:{work}" in added[0]
        assert f"character:{character}" in added[0]
        assert f"character:{character}|character_of|work:{work}" in added[1]
        assert "character:一号角色|character_of|term:莉可丽丝" not in added[1]
        assert "term:椎名立希|character_of|work:BanG Dream! It's MyGO!!!!!" not in added[1]
        assert crawler._work_is_covered(crawler.WorkSeed(work), combined)

    rows = [judge.Row(title="莉可丽丝", url=url, snippet="无关作品")]
    wrong_name = json.dumps({"work": {"name": "无关作品", "url": url}, "characters": []}, ensure_ascii=False)
    parsed_wrong, rejected_wrong = judge.parse_work_judgement(wrong_name, rows, seed_name="莉可丽丝", known=real)
    assert parsed_wrong is None and rejected_wrong["work name does not match requested seed"] == 1

    wrong_id = json.dumps({"work": {"id": "term:莉可丽丝", "name": "莉可丽丝", "url": url}, "characters": []}, ensure_ascii=False)
    parsed_id, rejected_id = judge.parse_work_judgement(wrong_id, rows, seed_name="莉可丽丝", known=real)
    assert parsed_id is None and rejected_id["work id is not a work node"] == 1

    bad_edge = Edge("character:黑部奈叶香|character_of|term:莉可丽丝", "character_of",
                    "character:黑部奈叶香", "term:莉可丽丝", "candidate", (Source("search", url, STAMP),))
    bad_graph = Graph([*real.nodes.values()], [*real.edges, bad_edge])
    with pytest.raises(GraphError, match="character_of"):
        kg._validate(bad_graph, list(real.nodes), [e.id for e in bad_graph.edges])


def test_malformed_work_seed_file_does_not_block_news_write(tmp_path, repo):
    (repo / "yuri_work_seeds.json").write_text("{", encoding="utf-8")
    lookup = FakeLookup({"塔露拉航天": [RESULT]})
    llm = _cpa(_answer(_item(url=RESULT["url"], kind="event", name="今日联动探针", participants=[])), mentions=["塔露拉航天"])
    report = _run(tmp_path, repo, lookup, llm)
    combined = store.load_combined(repo, tmp_path / "runtime")
    assert "event:今日联动探针" in combined.nodes
    assert report.works is not None and "error" in report.works
    assert any("work_seeds:" in e for e in report.errors)


def test_work_seed_flow_runs_after_older_checks_and_uses_own_budget(tmp_path, repo):
    seeds_doc = {
        "schema_version": "vtuber-slice.work-seeds.v1",
        "category": "yuri",
        "description": "Budget test.",
        "works": [
            {"name": "测试作品甲", "aliases": [], "note": "test"},
            {"name": "测试作品乙", "aliases": [], "note": "test"},
        ],
    }
    (repo / "yuri_work_seeds.json").write_text(json.dumps(seeds_doc, ensure_ascii=False), encoding="utf-8")
    now_t = [0.0]

    def clock():
        return now_t[0]

    clip_url = "https://example.test/clip"
    work_url = "https://example.test/work"
    lookup = FakeLookup({
        "塔露拉航天": [RESULT],
        "某待核名": [{"title": "某待核名", "url": clip_url, "snippet": "介绍"}],
        "测试作品甲": [{"title": "测试作品甲", "url": work_url, "snippet": "角色"}],
        "测试作品乙": [{"title": "测试作品乙", "url": work_url, "snippet": "角色"}],
    })
    seen_order = []

    def answer(prompt):
        if "作品及其主要角色" in prompt:
            seen_order.append("work")
            now_t[0] += 6.0
            return json.dumps({"work": None, "characters": []}, ensure_ascii=False)
        if "联动" not in prompt and "某待核名" in prompt:
            seen_order.append("clip_names")
            return json.dumps({"items": []}, ensure_ascii=False)
        return _answer(_item(url=RESULT["url"], kind="event", name="今日联动探针", participants=[]))

    search = crawler.RouterSearch(lookup, deadline=10.0, clock=clock, sleep=lambda _s: None)
    report = _run(tmp_path, repo, lookup, _cpa(answer, mentions=["塔露拉航天"]),
                  search=search, clock=clock, clip_names=("某待核名",), work_budget_s=5.0)
    assert "clip_names" in seen_order and "work" in seen_order
    assert seen_order.index("clip_names") < seen_order.index("work")
    assert report.works is not None and report.works["attempted"] == 1
    combined = store.load_combined(repo, tmp_path / "runtime")
    assert "event:今日联动探针" in combined.nodes
    assert report.clip_names is not None


def test_work_seed_rotation_persists_cursor_and_reaches_all_14_seeds_at_one_per_day(tmp_path, repo):
    works = [{"name": f"百合作品{i:02d}", "aliases": [], "note": "test"} for i in range(14)]
    (repo / "yuri_work_seeds.json").write_text(json.dumps({
        "schema_version": "vtuber-slice.work-seeds.v1",
        "category": "yuri",
        "description": "Rotation test.",
        "works": works,
    }, ensure_ascii=False), encoding="utf-8")
    now_t = [0.0]

    def clock():
        return now_t[0]

    class BudgetLookup:
        def __init__(self):
            self.work_queries = []

        def web(self, query, limit=5):
            if "角色 登场人物" in query:
                self.work_queries.append(query)
                now_t[0] += 2.0
                return [{"title": query, "url": f"https://example.test/{len(self.work_queries)}", "snippet": "s"}]
            return []

    lookup = BudgetLookup()
    runtime = tmp_path / "runtime"
    for day in range(14):
        now_t[0] = 0.0
        search = crawler.RouterSearch(lookup, deadline=100.0, clock=clock, sleep=lambda _s: None)
        report = crawler.crawl(
            owner=OWNER, repo_root=repo, runtime_root=runtime, registry=None, dynamics=None,
            search=search, llm_call=_cpa('{"work":null,"characters":[]}'),
            now=NOW + dt.timedelta(days=day), max_seeds=1, clock=clock, work_budget_s=1.0,
        )
        assert report.works is not None
        assert report.works["attempted"] == 1
        assert report.works["next_cursor"] == (day + 1) % 14
    queried_names = {q.split(" 角色")[0] for q in lookup.work_queries}
    assert queried_names == {w["name"] for w in works}


def test_work_prompt_does_not_assert_every_work_is_yuri():
    prompt = judge.work_prompt("yuri", "测试作品", [], [], [])
    assert "以百合题材为主，具体题材以检索结果为准" in prompt
    assert "「yuri」题材作品" not in prompt


def test_work_seed_identity_rejects_model_alias_spoofing_and_id_name_mismatch(tmp_path):
    from src.autoslice.news_event_seeds import load_work_seeds

    real_dir = ROOT / "assets/lidousha"
    real = load_graph(real_dir)
    seeds = load_work_seeds(real_dir)
    mygo_seed = next(s for s in seeds if s.name == "BanG Dream! It's MyGO!!!!!")
    kageki_seed = next(s for s in seeds if s.name == "少女歌剧")
    edge_ids = {e.id for e in real.edges}
    url = "https://example.test/result"

    # Case 1: model names another work ("mujica") while placing the seed in its returned aliases
    mygo_resolved = store.resolve_work_seed(real, name=mygo_seed.name, aliases=mygo_seed.aliases)
    assert mygo_resolved is None
    rows_mygo = [judge.Row(title="MyGO and Mujica", url=url, snippet="椎名立希")]
    spoof_alias = json.dumps({
        "work": {"name": "mujica", "aliases": ["MyGO"], "url": url},
        "characters": [{"name": "椎名立希", "url": url}],
    }, ensure_ascii=False)
    parsed1, rejected1 = judge.parse_work_judgement(
        spoof_alias, rows_mygo, seed_name=mygo_seed.name, seed_aliases=mygo_seed.aliases,
        resolved_work_id=None, known=real,
    )
    assert parsed1 is None and rejected1["work name does not match requested seed"] == 1

    # Case 2: model returns the resolved seed's own id ("work:少女歌剧") paired with another work's name ("mujica")
    kageki_resolved = store.resolve_work_seed(real, name=kageki_seed.name, aliases=kageki_seed.aliases)
    assert kageki_resolved is not None and kageki_resolved.id == "work:少女歌剧"
    rows_kageki = [judge.Row(title="少女歌剧", url=url, snippet="神乐光")]
    mismatch_id_name = json.dumps({
        "work": {"id": "work:少女歌剧", "name": "mujica", "url": url},
        "characters": [{"name": "神乐光", "url": url}],
    }, ensure_ascii=False)
    parsed2, rejected2 = judge.parse_work_judgement(
        mismatch_id_name, rows_kageki, seed_name=kageki_seed.name, seed_aliases=kageki_seed.aliases,
        resolved_work_id=kageki_resolved.id, known=real,
    )
    assert parsed2 is None and rejected2["work name does not match requested seed"] == 1

    # End-to-end crawl() with Case 1 leaves work:mujica untouched and MyGO uncovered, recording the rejection
    repo_copy = tmp_path / "repo"
    dump_graph(real, repo_copy)
    (repo_copy / "yuri_work_seeds.json").write_text(json.dumps({
        "schema_version": "vtuber-slice.work-seeds.v1",
        "category": "yuri",
        "description": "Seed identity test.",
        "works": [{"name": mygo_seed.name, "aliases": list(mygo_seed.aliases), "note": "test"}],
    }, ensure_ascii=False), encoding="utf-8")
    runtime = tmp_path / "runtime"
    lookup = FakeLookup({"BanG Dream! It's MyGO!!!!!": list(rows_mygo)})
    report = crawler.crawl(
        owner=OWNER, repo_root=repo_copy, runtime_root=runtime, registry=None, dynamics=None,
        search=crawler.RouterSearch(lookup, deadline=100.0, clock=lambda: 0.0, sleep=lambda _s: None),
        llm_call=_cpa(lambda p: spoof_alias if "作品及其主要角色" in p else _answer()),
        now=NOW, max_seeds=1, clock=lambda: 0.0,
    )
    combined = store.load_combined(repo_copy, runtime)
    assert not any(e.to_id == "work:mujica" for e in combined.edges)
    assert not crawler._work_is_covered(mygo_seed, combined)
    assert report.works is not None and report.works["rejected"]["work name does not match requested seed"] == 1

    # Accepted alias answer attaches characters to the seed's own canonical work node, never to a spoofed node
    alias_ok = json.dumps({
        "work": {"name": "MyGO", "summary": "乐队企划", "url": url},
        "characters": [{"name": "千早爱音", "url": url}],
    }, ensure_ascii=False)
    parsed_ok, rej_ok = judge.parse_work_judgement(
        alias_ok, rows_mygo, seed_name=mygo_seed.name, seed_aliases=mygo_seed.aliases, known=real,
    )
    assert parsed_ok is not None and not rej_ok
    (cand_nodes, cand_edges), left_out = store.candidates_from_work(
        parsed_ok, real, edge_ids, now=STAMP,
        seed_name=mygo_seed.name, seed_aliases=mygo_seed.aliases, resolved_work=mygo_resolved,
    )
    assert left_out == 0
    assert f"work:{mygo_seed.name}" in cand_nodes and "work:MyGO" not in cand_nodes
    assert f"character:千早爱音|character_of|work:{mygo_seed.name}" in cand_edges


def test_work_seed_pass_has_independent_wallclock_budget_and_forwards_timeouts(tmp_path, repo):
    seeds_doc = {
        "schema_version": "vtuber-slice.work-seeds.v1",
        "category": "yuri",
        "description": "Independent budget test.",
        "works": [
            {"name": "测试作品甲", "aliases": [], "note": "test"},
            {"name": "测试作品乙", "aliases": [], "note": "test"},
        ],
    }
    (repo / "yuri_work_seeds.json").write_text(json.dumps(seeds_doc, ensure_ascii=False), encoding="utf-8")
    now_t = [0.0]

    def clock():
        return now_t[0]

    search_timeouts = []
    llm_timeouts = []

    class TimedLookup:
        def __init__(self):
            self.queries = []

        def web(self, query, *, limit=5, timeout=None):
            self.queries.append(query)
            if "角色 登场人物" in query:
                search_timeouts.append(timeout)
                return [{"title": query, "url": "https://example.test/work", "snippet": "角色"}]
            return [RESULT]

    def timed_llm(prompt, *, timeout_seconds=None):
        if "只输出 JSON：{\"mentions\"" in prompt:
            return json.dumps({"mentions": ["塔露拉航天"]}, ensure_ascii=False)
        if "作品及其主要角色" in prompt:
            llm_timeouts.append(timeout_seconds)
            now_t[0] += 35.0
            return json.dumps({"work": None, "characters": []}, ensure_ascii=False)
        # Advance clock past the news deadline (10.0) when finishing the news stage
        now_t[0] = 11.0
        return _answer(_item(url=RESULT["url"], kind="event", name="今日联动探针", participants=[]))

    lookup = TimedLookup()
    search = crawler.RouterSearch(lookup, deadline=10.0, clock=clock, sleep=lambda _s: None)
    report = crawler.crawl(
        owner=OWNER, repo_root=repo, runtime_root=tmp_path / "runtime",
        registry=None, dynamics=None, search=search, llm_call=timed_llm,
        now=NOW, max_seeds=1, clock=clock, work_budget_s=30.0,
    )
    # Even though clock() == 11.0 > news search.deadline == 10.0, work pass ran under its own [11.0, 41.0] budget
    assert report.works is not None and report.works["attempted"] == 1
    assert any("测试作品甲" in q for q in lookup.queries)
    assert not any("测试作品乙" in q for q in lookup.queries)
    assert search_timeouts == [pytest.approx(30.0)]
    assert llm_timeouts and 0 < llm_timeouts[0] <= 30.0


def test_work_seed_drops_model_aliases_and_candidate_aliases_never_capture_other_seeds(tmp_path):
    from src.autoslice.news_event_seeds import WorkSeed, load_work_seeds

    real = load_graph(ROOT / "assets/lidousha")
    seeds = {s.name: s for s in load_work_seeds(ROOT / "assets/lidousha")}
    a = "BanG Dream! It's MyGO!!!!!"
    b = "BanG Dream! YUME∞MITA"
    seed_a, seed_b = seeds[a], seeds[b]
    url = "https://example.test/r"

    # Cases 1 & 2 (reviewer repros through crawl()): A's answer returns B's alias ("梦限大"), with or without chars
    for idx, first_chars in enumerate(([], [{"name": "千早爱音", "url": url}])):
        repo_dir = tmp_path / f"repo_{idx}"
        runtime_dir = tmp_path / f"runtime_{idx}"
        dump_graph(real, repo_dir)
        (repo_dir / "yuri_work_seeds.json").write_text(json.dumps({
            "schema_version": "vtuber-slice.work-seeds.v1",
            "category": "yuri",
            "description": "Cross-seed alias test.",
            "works": [
                {"name": seed_a.name, "aliases": list(seed_a.aliases), "note": "test"},
                {"name": seed_b.name, "aliases": list(seed_b.aliases), "note": "test"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        queries = []

        class CrossLookup:
            def web(self, query, *, limit=5, timeout=None):
                queries.append(query)
                if "角色 登场人物" in query and (a in query or b in query):
                    return [{"title": query, "url": url, "snippet": "角色"}]
                return []

        def ask(prompt, *, timeout_seconds=None):
            if f"目标作品：「{a}」" in prompt:
                return json.dumps({"work": {"name": a, "aliases": ["梦限大"], "url": url},
                                   "characters": first_chars}, ensure_ascii=False)
            if f"目标作品：「{b}」" in prompt:
                return json.dumps({"work": {"name": b, "url": url},
                                   "characters": [{"name": "测试梦限大角色", "url": url}]}, ensure_ascii=False)
            return '{"work":null,"characters":[]}'

        report = crawler.crawl(
            owner=OWNER, repo_root=repo_dir, runtime_root=runtime_dir,
            registry=None, dynamics=None,
            search=crawler.RouterSearch(CrossLookup(), deadline=10**9, clock=lambda: 0.0, sleep=lambda _s: None),
            llm_call=ask, now=NOW, max_seeds=1, clock=lambda: 0.0,
        )
        assert report.works is not None and report.works["skipped_covered"] == 0
        assert sum(b in q for q in queries) == 1
        combined = store.load_combined(repo_dir, runtime_dir)
        assert "梦限大" not in combined.nodes[f"work:{a}"].aliases
        assert set(combined.nodes[f"work:{a}"].aliases) == set(seed_a.aliases)
        assert f"character:测试梦限大角色|character_of|work:{b}" in {e.id for e in combined.edges}
        assert f"character:测试梦限大角色|character_of|work:{a}" not in {e.id for e in combined.edges}

    # Case 3: a persisted candidate work node carrying a legacy foreign alias does not capture another seed on reload
    repo3 = tmp_path / "repo_persisted"
    runtime3 = tmp_path / "runtime_persisted"
    dump_graph(real, repo3)
    (repo3 / "yuri_work_seeds.json").write_text(json.dumps({
        "schema_version": "vtuber-slice.work-seeds.v1",
        "category": "yuri",
        "description": "Persisted legacy candidate alias test.",
        "works": [
            {"name": seed_a.name, "aliases": list(seed_a.aliases), "note": "test"},
            {"name": seed_b.name, "aliases": list(seed_b.aliases), "note": "test"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    src_prev = (Source("search", url, STAMP),)
    persisted_nodes = [
        Node(f"work:{a}", "work", {"display": a}, ("梦限大",), "old", "candidate", src_prev),
        Node("character:千早爱音", "character", {"display": "千早爱音"}, (), "", "candidate", src_prev),
    ]
    persisted_edges = [
        Edge(f"character:千早爱音|character_of|work:{a}", "character_of",
             "character:千早爱音", f"work:{a}", "candidate", src_prev),
    ]
    dump_graph(Graph(persisted_nodes, persisted_edges), runtime3)
    (runtime3 / store.REPORT_FILE).write_text(json.dumps({"works": {"next_cursor": 0}}), encoding="utf-8")
    preloaded = store.load_combined(repo3, runtime3)
    assert store.resolve_work_seed(preloaded, name=seed_b.name, aliases=seed_b.aliases) is None
    assert not crawler._work_is_covered(WorkSeed(seed_b.name, seed_b.aliases), preloaded)

    queries3 = []

    class Lookup3:
        def web(self, query, *, limit=5, timeout=None):
            queries3.append(query)
            if "角色 登场人物" in query and b in query:
                return [{"title": query, "url": url, "snippet": "角色"}]
            return []

    def ask3(prompt, *, timeout_seconds=None):
        if f"目标作品：「{b}」" in prompt:
            return json.dumps({"work": {"name": b, "url": url},
                               "characters": [{"name": "测试梦限大角色", "url": url}]}, ensure_ascii=False)
        return '{"work":null,"characters":[]}'

    report3 = crawler.crawl(
        owner=OWNER, repo_root=repo3, runtime_root=runtime3,
        registry=None, dynamics=None,
        search=crawler.RouterSearch(Lookup3(), deadline=10**9, clock=lambda: 0.0, sleep=lambda _s: None),
        llm_call=ask3, now=NOW, max_seeds=1, clock=lambda: 0.0,
    )
    assert report3.works is not None and report3.works["skipped_covered"] == 1
    assert sum(b in q for q in queries3) == 1
    combined3 = store.load_combined(repo3, runtime3)
    assert f"character:测试梦限大角色|character_of|work:{b}" in {e.id for e in combined3.edges}
