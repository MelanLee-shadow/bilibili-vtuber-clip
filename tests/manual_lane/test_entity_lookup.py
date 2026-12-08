"""Entity settlement: the gender of a named person is looked up with its source, or the object stays open on the default.

The lookup is the lane's one lookup interface (work_lookup.lookup: topic graph, Bangumi, wiki, Baike, Bilibili search,
the Search Router); the model reads only the rows it returns and its quote must stand in the row it names.  A found
fact is kept with its source as an observed fact for the reviewer; the accepted graph is never written.

Synthetic names and rows only.
"""

from __future__ import annotations


from test_entity_settle import DEFAULTS, ScriptCpa
from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import entity_lookup as el
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import knowledge_observe


class Web:
    """The lookup adapter: only the Bilibili layer answers, with `rows`; `boom` makes every layer raise."""
    web_configured = False

    def __init__(self, rows=(), boom=False):
        self.rows, self.boom, self.asked = list(rows), boom, []

    def _go(self, query):
        self.asked.append(query)
        if self.boom:
            raise OSError("down")
        return []

    def bangumi(self, q):
        return self._go(q)

    def bangumi_characters(self, _id):
        return []

    def zhwiki(self, q):
        return self._go(q)

    def baike(self, q):
        return self._go(q)

    def bilibili(self, q):
        self.asked.append(q)
        if self.boom:
            raise OSError("down")
        return [dict(r) for r in self.rows]

    def web(self, q):
        return self._go(q)


ROWS = [{"title": "【某某】联动直播切片", "url": "https://www.bilibili.com/video/BV1xx", "snippet": "UP主 某某 ｜ 某某是一位女性虚拟主播"},
        {"title": "无关的条目", "url": "https://example.test/x", "snippet": "没有说性别"}]
NEW = {"objects": [{"id": "n1", "class": "NAMED", "names": ["某某"], "group": "single", "needs_lookup": True}],
       "bindings": [{"id": "p001", "object": "n1", "why": ""}]}


def answer_for(model_says):
    def answer(prompt):
        if "查证：这个名字" in prompt:
            return model_says
        return NEW
    return answer


def setup(tmp_path, web, model_says):
    cpa = ScriptCpa(answer_for(model_says))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = web
    return ctx


def run(tmp_path, web, model_says, rows=("某某来了，他笑了",)):
    ctx = setup(tmp_path, web, model_says)
    res = es.settle(ctx, list(rows), [], DEFAULTS, lookup=el.make(ctx))
    return ctx, res


def test_a_found_gender_with_its_quote_decides_and_is_kept_with_its_source(tmp_path):
    says = {"about": True, "gender": "F", "source": 1, "quote": "某某是一位女性虚拟主播", "why": "资料"}
    ctx, res = run(tmp_path, Web(ROWS), says)
    assert res.texts == ["某某来了，她笑了"]
    obj = res.record["objects"][0]
    assert obj["basis"] == "search" and obj["looked_up"] == "found"
    ev = obj["evidence"][0]
    assert ev["ref"] == "https://www.bilibili.com/video/BV1xx" and ev["quote"] == "某某是一位女性虚拟主播"
    kept = knowledge_observe.fact(ctx.clip_dir.parent.parent, "某某", "gender")
    assert kept["value"] == "F" and kept["evidence"]["ref"] == ev["ref"] and kept["witnesses"][0]["cid"] == "clip"
    assert res.record["questions"] == [] and len(es.process_lines(res.record)) == 1      # settled: no open item


def test_an_observed_fact_of_the_task_decides_without_searching_again(tmp_path):
    ctx = setup(tmp_path, Web(boom=True), {})
    knowledge_observe.add_fact(ctx.clip_dir.parent.parent, name="某某", attr="gender", value="M",
                               evidence={"kind": "search", "ref": "https://x.test/p", "quote": "他是男孩"},
                               witness={"cid": "an-earlier-clip"})
    res = es.settle(ctx, ["某某来了，她笑了"], [], DEFAULTS, lookup=el.make(ctx))
    assert res.texts == ["某某来了，他笑了"] and res.record["objects"][0]["basis"] == "observed"
    assert ctx.adapters.lookup.asked == []


def test_a_quote_that_is_not_in_the_row_is_not_evidence_and_the_object_is_open(tmp_path):
    says = {"about": True, "gender": "F", "source": 1, "quote": "她是女孩子", "why": ""}
    ctx, res = run(tmp_path, Web(ROWS), says)
    assert res.texts == ["某某来了，他笑了"]      # nobody found a gender and the class is only a guess: the draft stays
    assert res.record["objects"][0]["looked_up"] == "not_found"
    assert res.record["questions"][0]["state"] == "open"
    assert any("没有查到性别" in line for line in es.process_lines(res.record))
    assert knowledge_observe.fact(ctx.clip_dir.parent.parent, "某某", "gender") is None


def test_no_result_and_a_failed_lookup_are_both_open_and_say_which(tmp_path):
    _c, none = run(tmp_path / "n", Web(), {})
    assert none.record["objects"][0]["looked_up"] == "not_found" and none.texts == ["某某来了，他笑了"]
    _c, down = run(tmp_path / "d", Web(boom=True), {})
    assert down.record["objects"][0]["looked_up"] == "failed"
    assert any("查询失败" in line for line in es.process_lines(down.record))


def test_the_model_saying_it_is_another_person_or_unknown_finds_nothing(tmp_path):
    for says in ({"about": False, "gender": "U", "why": "同名"}, {"about": True, "gender": "U", "why": ""}):
        _c, res = run(tmp_path / str(len(str(says))), Web(ROWS), says)
        assert res.record["objects"][0]["looked_up"] == "not_found" and res.record["questions"][0]["state"] == "open"


def test_a_group_of_one_gender_is_settled_and_a_mixed_one_takes_the_mixed_glyph(tmp_path):
    group = {"objects": [{"id": "n1", "class": "NAMED", "names": ["某某组合"], "group": "unknown", "needs_lookup": True}],
             "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
    rows = [{"title": "某某组合", "url": "https://x.test/g", "snippet": "某某组合是由两位女性组成的虚拟主播组合"}]

    def go(path, says):
        cpa = ScriptCpa(lambda prompt: says if "查证：这个名字" in prompt else group)
        ctx = make_ctx(path, remote=FakeRemote(), cpa=cpa)
        ctx.adapters.lookup = Web(rows)
        return es.settle(ctx, ["某某组合来了，TA们笑了"], [], DEFAULTS, lookup=el.make(ctx))

    same = go(tmp_path / "f", {"about": True, "gender": "F", "source": 1, "quote": "由两位女性组成", "why": ""})
    assert same.texts == ["某某组合来了，她们笑了"] and same.record["objects"][0]["group"] == "same_gender"
    mixed = go(tmp_path / "m", {"about": True, "gender": "MIXED", "source": 1, "quote": "由两位女性组成", "why": ""})
    assert mixed.texts == ["某某组合来了，他们笑了"] and mixed.record["bindings"][0]["state"] == "default"
    assert mixed.record["objects"][0]["group"] == "mixed"
    assert mixed.record["objects"][0]["group_reason"]["kind"] == "search" and mixed.record["objects"][0]["group_reason"]["quote"]
    assert "group_reason" not in same.record["objects"][0]


def test_each_name_checked_is_its_own_call_and_keeps_its_own_files(tmp_path):
    """Acceptance 2010-06-09: three names of one object were checked under one call id, and each check wrote over the
    prompt and answer files of the one before; cpa/ kept one.  Each check is its own call: three checks, three pairs."""
    names = ["某甲", "某乙", "某丙"]
    three = {"objects": [{"id": "n1", "class": "NAMED", "names": names, "group": "single", "needs_lookup": True}],
             "bindings": [{"id": "p001", "object": "n1", "why": ""}]}
    rows = [{"title": "某甲 某乙 某丙", "url": "https://www.bilibili.com/video/BV1zz", "snippet": "某甲又名某乙，也叫某丙"}]
    cpa = ScriptCpa(lambda p: {"about": False, "gender": "U", "why": "同名"} if "查证：这个名字" in p else three)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = Web(rows)
    res = es.settle(ctx, ["某甲来了，他笑了"], [], DEFAULTS, lookup=el.make(ctx))
    assert res.record["objects"][0]["looked_up"] == "not_found"
    ids = [str(c["call_id"]) for c in res.cpa if "-lookup-" in str(c["call_id"])]
    assert ids == ["entity-settle-lookup-n1-1", "entity-settle-lookup-n1-2", "entity-settle-lookup-n1-3"]
    prompts = sorted((ctx.clip_dir / "cpa").glob("entity-settle-lookup-*.prompt.txt"))
    answers = sorted((ctx.clip_dir / "cpa").glob("entity-settle-lookup-*.completion.txt"))
    assert [p.name for p in prompts] == [f"{i}.prompt.txt" for i in ids] and len(answers) == 3
    assert [names[k] in prompts[k].read_text(encoding="utf-8") for k in range(3)] == [True, True, True]


def test_only_a_named_person_the_model_flags_is_looked_up(tmp_path):
    web = Web(ROWS)
    cpa = ScriptCpa(lambda p: {"objects": [{"id": "n1", "class": "ANON", "names": [], "group": "single", "needs_lookup": True}],
                               "bindings": [{"id": "p001", "object": "n1", "why": ""}]})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    ctx.adapters.lookup = web
    res = es.settle(ctx, ["他来了"], [], DEFAULTS, lookup=el.make(ctx))
    assert web.asked == [] and res.texts == ["他来了"]


# ----- a graph node that records no pronoun is looked up (admin 2010-06-09) ----------------------------------------
def graph_node_without_pronoun(tmp_path):
    import json

    from src.autoslice.knowledge_graph import load_graph
    root = tmp_path / "g"
    (root / "knowledge").mkdir(parents=True, exist_ok=True)
    node = {"id": "person:某某", "kind": "person", "names": {"display": "某某"}, "aliases": [], "summary": "", "status": "accepted",
            "sources": [{"kind": "owner", "ref": "test", "at": None}]}
    (root / "knowledge/nodes.jsonl").write_text(json.dumps(node, ensure_ascii=False) + "\n", encoding="utf-8")
    (root / "knowledge/edges.jsonl").write_text("", encoding="utf-8")
    return load_graph(root)


def test_a_graph_node_without_a_pronoun_is_looked_up_and_the_fact_is_kept_against_the_node(tmp_path):
    says = {"about": True, "gender": "F", "source": 1, "quote": "某某是一位女性虚拟主播", "why": ""}
    ctx = setup(tmp_path, Web(ROWS), says)
    rows = ["某某来了，他笑了"]
    table = es.object_table(ctx, rows, graph_node_without_pronoun(tmp_path))
    node = next(o for o in table if o.names == ["某某"])
    assert node.needs_lookup and node.node == "person:某某" and node.class_ref == "graph:person:某某"
    answer = {"bindings": [{"id": "p001", "object": node.id, "why": ""}]}
    ctx.adapters.cpa.answer = lambda p: says if "查证：这个名字" in p else answer
    res = es.settle(ctx, rows, table, DEFAULTS, lookup=el.make(ctx))
    assert res.texts == ["某某来了，她笑了"] and res.record["bindings"][0]["state"] == "settled"
    assert "search:https://www.bilibili.com/video/BV1xx" in res.record["bindings"][0]["source"]
    kept = knowledge_observe.fact(ctx.clip_dir.parent.parent, "某某", "gender")
    assert kept["of"] == "person:某某" and kept["value"] == "F"
    # the next clip reads the kept fact and asks nobody again
    ctx.adapters.lookup = Web(boom=True)
    again = es.settle(ctx, rows, es.object_table(ctx, rows, graph_node_without_pronoun(tmp_path)), DEFAULTS, lookup=el.make(ctx))
    assert again.texts == ["某某来了，她笑了"] and ctx.adapters.lookup.asked == []


def test_a_graph_node_nobody_could_look_up_stays_open_and_unchanged(tmp_path):
    ctx = setup(tmp_path, Web(), {})
    rows = ["某某来了，他笑了"]
    table = es.object_table(ctx, rows, graph_node_without_pronoun(tmp_path))
    node = next(o for o in table if o.names == ["某某"])
    ctx.adapters.cpa.answer = {"bindings": [{"id": "p001", "object": node.id, "why": ""}]}
    res = es.settle(ctx, rows, table, DEFAULTS, lookup=el.make(ctx))
    assert res.texts == rows and res.record["bindings"][0]["kept"] == "no_gender"
    assert res.record["objects"][0]["looked_up"] == "not_found"


def test_a_row_is_cited_by_a_link_a_reviewer_can_open_and_a_row_without_one_is_left_out():
    rows = [{"title": "某 某", "snippet": "x", "layer": "zhwiki"}, {"id": 5, "name": "某", "layer": "bangumi"},
            {"title": "x", "url": "https://baike.test/a", "layer": "baike"}, {"title": "图谱里的主题", "layer": "topic_entity_graph"}]
    result = {"query": "某", "status": "FOUND", "source": "", "results": rows, "layers": []}
    assert el._material(result, "某") == [("某 某 ｜ x", "https://zh.wikipedia.org/wiki/%E6%9F%90_%E6%9F%90"),
                                          ("某", "https://bgm.tv/subject/5")]      # the baike row names neither: left out
    rows[2]["title"] = "某人"
    assert el._material(result, "某")[-1] == ("某人", "https://baike.test/a")


def test_rows_that_do_not_name_the_person_are_not_read_and_the_bilibili_rows_are_not_crowded_out(tmp_path):
    near = [{"id": n, "name": f"别的作品{n}", "layer": "bangumi"} for n in range(1, 9)]      # eight nearest entries, none about 某某
    result = {"query": "某某", "status": "FOUND", "source": "", "results": near + [dict(r, layer="bilibili") for r in ROWS], "layers": []}
    got = el._material(result, "某某")
    assert [link for _t, link in got] == ["https://www.bilibili.com/video/BV1xx"]
    assert el._material({**result, "results": near}, "某某") == []
    unrelated = Web([{"title": "毫不相干", "url": "https://example.test/u", "snippet": "没有名字"}])
    ctx, res = run(tmp_path, unrelated, {})      # a lookup that finds only unrelated rows asks the model nothing about the name
    assert res.record["objects"][0]["looked_up"] == "not_found"
    assert all("查证：这个名字" not in p for p in ctx.adapters.cpa.prompts)
