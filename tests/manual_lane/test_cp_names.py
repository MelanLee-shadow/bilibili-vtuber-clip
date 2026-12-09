"""A CP / group name is written with its members' own characters, never as a common word that sounds the same (U602,
2010-06-04: 12-02 semantictalk_0542160_1710440_12021330_m wrote 安晚 × 李豆沙's 晚豆沙 as the food 豌豆沙 in its
subtitles 14 and 18, and the title's correct 晚豆沙 was then judged a typo).  The CP name is one knowledge-graph node
with `pairing_of` edges to its members; the subtitles, the title and the cover read its writing through the proper-noun
table (writing_canon asks, per place, whether the CP is meant), and the upload tags read the same node.  Every case
runs on fakes; no test reaches the network."""

from __future__ import annotations

import json
import re

from fakes import FakeCpa, make_ctx, push_dir, writing_canon_answer

from scripts.build_knowledge_graph import project_text
from src.autoslice import community_name_crawler, community_name_graph
from src.autoslice.knowledge_graph import EDGE_TYPES, Graph, load_graph
from src.autoslice.manual_lane import graph_context as gc
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import subtitle_track as st
from src.autoslice.manual_lane import writing_canon
from src.autoslice.upload_tag_policy import REPO_ROOT, load_selected_upload_tag_policy

PROFILE = REPO_ROOT / "assets/lidousha"
# the witness clip's final subtitles 13-20 and 28-33 as they were sealed (12-02)
WITNESS = ["主播原话：晚礼服真的有人建设吗", "啊，晚礼服，晚礼服感觉不如豌豆沙诶。", "不如",
           "李豆沙和awawa的CP， 没有那种李豆沙在前面的吗？", "没有那种李豆沙在前面的吗", "一定只有豌豆沙吗？",
           "没有那种，呃……", "豆，豆，豆沙晚，豆晚。", "李豆沙跟谁的cp李豆沙在前面？", "李墨呀。", "没听过李墨呀。",
           "李晚", "豆沙，豆沙晚，豆沙，李云龙。"]
FOOD = ["今天的月饼是豌豆沙馅的", "豌豆沙比红豆沙清甜一点"]


def _pairings():
    graph = load_graph(PROFILE)
    return graph, {n.id: [o.id for e, o in graph.neighbors(n.id, types=("pairing_of",), status=("accepted",))
                          if e.from_id == n.id] for n in graph.nodes.values()}


def test_the_witness_cp_name_is_one_graph_node_of_its_two_members_and_its_table_row_comes_from_it():
    graph, members = _pairings()
    assert members["term:晚豆沙"] == ["person:安晚", "person:李豆沙"]
    assert members["term:礼豆沙"] == members["term:李墨"] == ["person:李豆沙", "person:礼墨"]
    row = next(r for r in json.loads(project_text(graph)) if r["name"] == "晚豆沙")
    assert row["canonical"] == "晚豆沙" and "豌豆沙" in row["variants"] and "食物" in row["condition"]
    assert (REPO_ROOT / "assets/manual_lane/proper_nouns.json").read_text(encoding="utf-8") == project_text(graph)


def test_every_cp_name_is_spelled_with_a_character_of_each_member():
    """The guard for CP names that do not exist yet: a pairing node none of whose spellings holds a character of each
    of its members is a sound-alike word, not the CP name.  A pun CP name passes only through a recorded spelling made
    of the members' own characters: 幽默小轴 (悠亚 × 轴伊, 维护者 2010-06-08) is also tagged 悠磨小轴."""
    graph, members = _pairings()
    assert "悠磨小轴" in graph.nodes["term:幽默小轴"].aliases
    for node_id, people in members.items():
        node = graph.nodes[node_id]
        held = [s for s in node.surfaces()
                if all(set(s) & set("".join(graph.nodes[person].surfaces())) for person in people)]
        assert held, f"no spelling of {node.names['display']} holds a character of each of {people}"


def test_only_the_sound_alike_food_word_is_a_place_to_judge_in_the_witness_subtitles():
    hits = [(n, h.written, h.canonical) for n, text in enumerate(WITNESS, 13) for h in writing_canon.find(text)
            if h.row == "晚豆沙"]
    assert hits == [(14, "豌豆沙", "晚豆沙"), (18, "豌豆沙", "晚豆沙")]
    assert all(h.row != "晚豆沙" for text in WITNESS for h in writing_canon.find(text) if h.written != "豌豆沙")


def _imported(tmp_path, texts, same):
    asked = []

    def answer(prompt):
        asked.append(prompt)
        return writing_canon_answer(prompt, same)

    cpa = FakeCpa([], writing_canon=answer)
    ctx = make_ctx(tmp_path, remote=None, cpa=cpa)
    rows = [(2.0 * i, 2.0 * i + 1.8, "李豆沙", text) for i, text in enumerate(texts)]
    si.record_import(ctx.state, ctx.clip_dir, push_dir(tmp_path, ctx.state.data["clip"], rows), source="push-test",
                     authority="human", decided_by=None)
    out = si.step3_subtitles(ctx)
    assert out.ok, (out.reason, out.note)
    final = [" ".join(c["text"].split()) for c in st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))]
    return final, [json.loads(p.split("待判的处：\n", 1)[1]) for p in asked]


def test_the_witness_places_are_put_to_the_model_with_the_cp_condition_and_rewritten_when_it_is_the_cp(tmp_path):
    final, asked = _imported(tmp_path, WITNESS, {"豌豆沙"})
    rows = [r for call in asked for r in call]
    assert [(r["这一句"], r["规范写法"]) for r in rows] == [(WITNESS[1], "晚豆沙"), (WITNESS[5], "晚豆沙")]
    assert all("CP" in r["条件"] and "食物" in r["条件"] for r in rows)
    assert any("awawa的CP" in s for s in rows[1]["前两句"])
    assert [final[1], final[5]] == ["啊，晚礼服，晚礼服感觉不如晚豆沙诶。", "一定只有晚豆沙吗？"]
    assert [t for i, t in enumerate(final) if i not in (1, 5)] == [t for i, t in enumerate(WITNESS) if i not in (1, 5)]


def test_the_food_is_kept_when_the_model_says_it_is_not_the_cp(tmp_path):
    final, asked = _imported(tmp_path, FOOD, set())
    assert [r["这一句"] for call in asked for r in call] == FOOD
    assert final == FOOD


def _tags(text):
    policy = load_selected_upload_tag_policy()
    return {t for r in policy.term_rules if any(re.search(p, text) for p in r.patterns) for t in r.tags}


def test_a_cp_name_tags_its_members_from_the_same_graph_node():
    assert "安晚awa" in _tags("和awawa一定只有晚豆沙吗")
    assert "礼墨Sumi" in _tags("你磕礼豆沙的意思是说礼就是1")          # a CP name not used to shape the repair
    assert "安晚awa" not in _tags("今天的月饼是豌豆沙馅的")
    rules = {r.name: r for r in load_selected_upload_tag_policy().term_rules}
    assert rules["pairing:晚豆沙"].tags == ("安晚awa",)                # the host is a base tag, not repeated


def test_the_title_step_has_words_for_a_cp_edge_and_every_edge_type_of_the_graph():
    """The title's graph background has words for a pairing_of edge (it had none, and looks the wording up by edge
    type); every edge type the graph allows has its wording, so a new type cannot reach the step without one."""
    graph = load_graph(PROFILE)
    edge, member = next((e, o) for e, o in graph.neighbors("term:晚豆沙", types=("pairing_of",)) if o.id == "person:安晚")
    assert gc._edge_line(graph, edge, graph.nodes["term:晚豆沙"], member, 1).text.startswith("晚豆沙是CP名，成员有安晚")
    assert set(EDGE_TYPES) - {"alias_of"} <= set(gc.RELATION)


def _rel(canonical, surface, at="2008-03-23"):
    return community_name_graph.Relation(entity_id=f"psplive:{canonical}", canonical=canonical, surface=surface,
                                         kind="pairing_of", first_seen_at="2010-06-04T06:27:00Z", video_at=at,
                                         video_url=f"https://www.bilibili.com/video/{surface}-{canonical}")


def test_the_crawler_collects_cp_names_as_one_node_of_their_members_with_source_and_time():
    """U603: the community-name crawler reports a CP name per member (relation kind pairing_of; each report passed the
    crawler's quorum of videos, uploaders and days, so a try in one stream never reaches the fold); the fold makes one
    candidate term node with a pairing_of edge to each member, dated by the earliest evidence.  When one member alone
    reported it (the 12-02 real run: 礼豆沙 from 李豆沙's side only) the other member is the one person holding the
    name's other characters, narrowed by a shared group (豆礼, 礼豆沙: 礼墨, not 花礼).  A name without a character of a member
    (豌豆沙) or whose other member cannot be told (李云龙; 町礼, where 礼墨 and 花礼 each share a group with 南町) stays out, and a CP name the graph already holds (晚豆沙, 礼豆沙) is already known."""
    assert "pairing_of" in community_name_crawler.RELATION_KINDS
    assert "pairing_of" in community_name_crawler.proposal_prompt([])
    rels = [_rel("安晚", "晚礼服", "2007-11-11"), _rel("礼墨", "晚礼服", "2008-01-28"), _rel("李豆沙", "李云龙"),
            _rel("李豆沙", "豆晚"), _rel("安晚", "豌豆沙"), _rel("李豆沙", "豌豆沙"), _rel("安晚", "晚豆沙"),
            _rel("李豆沙", "晚豆沙"), _rel("李豆沙", "礼豆沙", "2009-12-06"), _rel("李豆沙", "豆礼"), _rel("南町", "町礼")]
    (nodes, edges), report = community_name_graph.fold(rels, {}, load_graph(PROFILE), at="2010-06-04T07:00:00Z")
    cp = nodes["term:晚礼服"]
    assert cp.status == "candidate" and cp.valid == {"from": "2007-11-11", "until": None}
    assert cp.sources[0].kind == "crawler" and "bilibili.com/video/" in cp.sources[0].ref
    members = {(e.from_id, e.to_id) for e in edges.values() if e.type == "pairing_of"}
    assert members == {("term:晚礼服", "person:安晚"), ("term:晚礼服", "person:礼墨"), ("term:豆晚", "person:李豆沙"),
                       ("term:豆晚", "person:安晚"), ("term:豆礼", "person:李豆沙"), ("term:豆礼", "person:礼墨")}
    assert {o["name"] for o in report["cp_not_folded"]} == {"李云龙", "豌豆沙", "町礼"}
    assert {(k["name"], k["of"]) for k in report["already_known"]} == {
        ("晚豆沙", "安晚"), ("晚豆沙", "李豆沙"), ("礼豆沙", "李豆沙"), ("礼豆沙", "礼墨")}


def test_a_cp_partner_the_graph_lacks_enters_from_the_crawler_registry_with_the_names_source():
    """U603 12-02 (admin): 悠豆沙 was reported from 李豆沙's side and 悠亚 is not in the graph, so the CP stayed out.
    The other member may be any streamer of the crawler's registry; she enters as a candidate person with her official
    space and the CP name's evidence video.  轴豆沙 (轴伊Joi, also not in the graph) was not used to shape the repair;
    伊豆沙 stays out: 伊索尔 (graph) and 轴伊Joi (registry) both hold 伊."""
    people = [{"entity_id": "bilibili:666726799", "canonical": "悠亚Yua", "official_surfaces": ["Yua", "悠亚", "悠亚Yua"],
               "aliases": []},
              {"entity_id": "bilibili:61639371", "canonical": "轴伊Joi", "official_surfaces": ["轴伊", "轴伊Joi"],
               "aliases": []}]
    rels = [_rel("李豆沙", "悠豆沙", "2009-02-18"), _rel("李豆沙", "轴豆沙"), _rel("李豆沙", "伊豆沙")]
    now = load_graph(PROFILE)
    gone = {"person:悠亚", "person:轴伊"}   # the graph as it stood on 12-02; both entered on 12-04 (1533470)
    graph = Graph([n for n in now.nodes.values() if n.id not in gone],
                  [e for e in now.edges if not {e.from_id, e.to_id} & gone])
    (nodes, edges), report = community_name_graph.fold(rels, {}, graph, at="2010-06-04T07:00:00Z", people=people)
    members = {(e.from_id, e.to_id) for e in edges.values() if e.type == "pairing_of"}
    assert members == {("term:悠豆沙", "person:李豆沙"), ("term:悠豆沙", "person:悠亚Yua"),
                       ("term:轴豆沙", "person:李豆沙"), ("term:轴豆沙", "person:轴伊Joi")}
    yua = nodes["person:悠亚Yua"]
    assert yua.status == "candidate" and {"悠亚", "Yua"} <= set(yua.aliases)
    assert [s.ref for s in yua.sources][:1] == ["https://space.bilibili.com/666726799"]
    assert any("bilibili.com/video/" in s.ref for s in yua.sources)
    assert nodes["term:悠豆沙"].valid == {"from": "2009-02-18", "until": None}
    assert {o["name"] for o in report["cp_not_folded"]} == {"伊豆沙"}
    (_, edges), report = community_name_graph.fold(rels, {}, graph, at="2010-06-04T07:00:00Z")
    assert {e.from_id for e in edges.values() if e.type == "pairing_of"} == {"term:伊豆沙"}   # graph alone: 伊索尔
    assert {o["name"] for o in report["cp_not_folded"]} == {"悠豆沙", "轴豆沙"}
    (nodes, edges), _ = community_name_graph.fold(rels[:2], {}, now, at="2010-06-04T07:00:00Z", people=people)
    assert {(e.from_id, e.to_id) for e in edges.values() if e.type == "pairing_of"} == {
        ("term:悠豆沙", "person:李豆沙"), ("term:悠豆沙", "person:悠亚"),
        ("term:轴豆沙", "person:李豆沙"), ("term:轴豆沙", "person:轴伊")}   # once in the graph, no second person
    assert not {"person:悠亚Yua", "person:轴伊Joi"} & set(nodes)
