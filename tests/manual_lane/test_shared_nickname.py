"""A nickname several people use (维护者: a settled nickname that happens to have several users, not an uncertain
one), and what lets a name into the graph and into a recogniser's hint (name_evidence, name_sound).  Invented names; no
model, no network.  Each case names the old behaviour it fails on."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx

from src.autoslice import community_name_crawler as crawler
from src.autoslice.knowledge import nickname_pick
from src.autoslice.knowledge_graph import Edge, Graph, Node, Source, validate_graph
from src.autoslice.manual_lane import context_hotwords, name_evidence, name_sound, who_said_inputs
from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import graph_context as gc
from src.autoslice.manual_lane import knowledge_observe as ko

SRC = (Source("owner", "test", None),)


def node(name, kind="person", *, summary="", aliases=(), status="accepted", pronoun=None):
    return Node(f"{kind}:{name}", kind, {"display": name}, tuple(aliases), summary, status, SRC, None, None, pronoun)


def edge(a, kind, b, *, status="accepted"):
    return Edge(f"{a.id}|{kind}|{b.id}", kind, a.id, b.id, status, SRC)


A, B, F = node("甲某", summary="甲某是主播", pronoun="她"), node("乙某", summary="乙某是主播", pronoun="她"), node("丙某", summary="丙某是乙某的朋友", aliases=("丙丙",))
NICK = node("小姐")                         # the nickname both A and B go by
SOLO = node("阿乙", aliases=())             # a nickname only B goes by
PAIR = node("丙丙小姐", "term", summary="丙某和小姐的组合称呼")
G = Graph([A, B, F, NICK, SOLO, PAIR], [edge(NICK, "alias_of", A), edge(NICK, "alias_of", B), edge(SOLO, "alias_of", B),
                                        edge(B, "related_to", F), edge(PAIR, "related_to", F), edge(PAIR, "related_to", B)])


def ids(nodes):
    return [n.id for n in nodes]


# ----- the graph: shared, not merged -------------------------------------------------------------------------------
def test_a_nickname_several_people_use_is_accepted_and_the_people_stay_apart():
    """Old alias_groups tied every accepted alias_of edge: 小姐 -> 甲某 and 小姐 -> 乙某 made one person of the two."""
    validate_graph(G)
    assert {k: set(v) for k, v in G.shared_nicknames().items()} == {NICK.id: {A.id, B.id}}
    groups = {frozenset(g) for g in G.alias_groups()}
    assert frozenset({A.id}) in groups and frozenset({B.id, SOLO.id}) in groups and frozenset({NICK.id}) in groups
    assert set(ids(G.referents("小姐"))) == {A.id, B.id} and ids(G.referents("阿乙")) == [B.id]      # a query returns the set
    assert ids(G.referents("甲某")) == [A.id] and G.referents("没有") == []


def test_a_node_with_two_names_for_one_person_still_joins_them():
    one = node("丁某")
    twice = node("丁宝")
    g = Graph([one, twice, node("丁丁")], [edge(twice, "alias_of", one), edge(node("丁丁"), "alias_of", one), edge(node("丁丁"), "alias_of", twice)])
    assert g.shared_nicknames() == {} and len([grp for grp in g.alias_groups() if len(grp) == 3]) == 1


def test_a_candidate_edge_is_no_alias_at_all():
    g = Graph([A, B, NICK], [edge(NICK, "alias_of", A, status="candidate"), edge(NICK, "alias_of", B)])
    assert g.shared_nicknames() == {} and ids(g.referents("小姐")) == [B.id]


# ----- choosing who, from this clip -------------------------------------------------------------------------------
def test_the_clip_picks_who_a_shared_nickname_means():
    texts = ["小姐今天好可爱"]
    assert nickname_pick.resolve(G, texts, ["甲某"])[0].node.id == A.id          # she is in the session
    assert nickname_pick.resolve(G, ["丙某来了", *texts], [])[0].node.id == B.id   # a friend named in the line before: linked
    assert nickname_pick.resolve(G, ["丙某来了", "别的", "别的", *texts], [])[0].node is None    # too far away: the context is silent
    both = nickname_pick.resolve(G, texts, ["甲某", "乙某"])[0]
    assert both.node is None and both.why == ""                                  # two of them present: the literal stays


def test_a_pair_written_as_one_word_splits_and_the_nickname_in_it_means_the_other_person():
    [pick] = nickname_pick.resolve(G, ["今天丙丙小姐也在"], ["甲某"])       # 甲某 is in the session but the pair names its own parts
    assert (pick.surface, pick.node.id, pick.why) == ("小姐", B.id, "pair")


def test_the_literal_is_never_expanded_and_never_chosen_without_a_reason():
    assert nickname_pick.resolve(G, ["小姐来了"], [])[0].node is None
    assert nickname_pick.pick(G, "小姐", present=[], texts=[]) == (None, "")


def _repo(tmp_path, monkeypatch, graph=G):
    from src.autoslice.knowledge_graph import dump_graph

    root = tmp_path / "repo"
    dump_graph(graph, root)
    monkeypatch.setattr(gc, "load_channel_profile", lambda _root: SimpleNamespace(asset_root=root))
    monkeypatch.setattr(gc, "SHARED_ROOT", tmp_path / "none")
    ctx = make_ctx(tmp_path / "ctx", remote=FakeRemote(), cpa=FakeCpa([]))
    return ctx


def test_the_title_step_reads_the_background_of_the_person_the_nickname_means(tmp_path, monkeypatch):
    ctx = _repo(tmp_path, monkeypatch)
    ctx.session["participants"] = [["甲某"]]
    assert "甲某是主播" in gc.read(ctx, ["小姐今天好可爱"]).block() and "乙某是主播" not in gc.read(ctx, ["小姐今天好可爱"]).block()
    ctx.session["participants"] = []
    block = gc.read(ctx, ["小姐今天好可爱"]).block()
    assert "甲某是主播" not in block and "乙某是主播" not in block                # nothing chosen, nothing expanded


def test_a_shared_nickname_is_no_person_for_the_pronoun_settlement_and_binds_only_through_the_clip():
    fresh = [es.Obj("n1", "ANON", ["小姐"])]
    kept, remap = es.bind_known(fresh, [], G)
    assert [o.id for o in kept] == ["n1"] and kept[0].cls == "ANON" and remap == {}            # old code: a NAMED "person:小姐"
    fresh = [es.Obj("n1", "ANON", ["小姐"])]
    kept, _ = es.bind_known(fresh, [], G, present=["甲某"], texts=["小姐来了"])
    assert kept[0].cls == "NAMED" and kept[0].class_ref == f"graph:{A.id}" and kept[0].evidence[0].gender == "F"


def test_a_shared_nickname_names_none_of_the_people_it_is_shared_by_in_the_who_said_card(monkeypatch):
    rows = [{"id": n.id, "kind": "person", "status": "accepted", "names": n.names, "aliases": list(n.aliases)} for n in G.nodes.values()]
    edges = [{"type": "alias_of", "status": "accepted", "from": e.from_id, "to": e.to_id} for e in G.edges if e.type == "alias_of"]
    monkeypatch.setattr(who_said_inputs, "_graph", lambda: (rows, edges))
    monkeypatch.setattr(who_said_inputs, "PROPER_NOUNS", SimpleNamespace(read_text=lambda **_: "[]"))
    assert "小姐" not in who_said_inputs.names_of("甲某") and "阿乙" in who_said_inputs.names_of("乙某")


# ----- typed evidence and tiers -----------------------------------------------------------------------------------
def T(kind, session="", who="", own=False):
    return name_evidence.Typed(kind, session, who, own)


def test_only_typed_text_lets_a_name_in_and_the_subtitles_never_do():
    assert not name_evidence.enough([])
    assert name_evidence.enough([T("owner")]) and name_evidence.enough([T("title", "d1")]) and name_evidence.enough([T("wiki", "page")])
    assert not name_evidence.enough([T("chat", "d1", "u1"), T("chat", "d1", "u2")])          # one session
    assert not name_evidence.enough([T("chat", "d1", "u1"), T("chat", "d2", "u1")])          # one viewer
    assert name_evidence.enough([T("chat", "d1", "u1"), T("chat", "d2", "u2")])
    assert not name_evidence.enough([T("external", "v1", "up1"), T("external", "v2", "up1")])
    assert name_evidence.enough([T("external", "v1", "up1"), T("external", "v2", "up2")])
    assert not name_evidence.enough([T("external", "v1", "up1"), T("external", "v2", "up2", own=True)])    # our own upload
    assert name_evidence.typed_from([{"kind": "final_subtitle", "session": "d1"}]) == []


def test_the_four_tiers():
    chat2 = [T("chat", "d1", "u1"), T("chat", "d2", "u2")]
    assert name_evidence.tier(chat2) == name_evidence.HOTWORD
    assert name_evidence.tier(chat2, heard_right=True) == name_evidence.KNOWN
    assert name_evidence.tier([T("chat", "d1", "u1")]) == name_evidence.LEAD
    assert name_evidence.tier([]) == name_evidence.RETAINED


def test_emote_codes_are_no_chat():
    assert name_evidence.strip_emotes("[某某_大笑]好[某某_哭]") == "好"


# ----- the hot-word boundary ---------------------------------------------------------------------------------------
def _hotword_ctx(tmp_path, monkeypatch, rows, chat=()):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    monkeypatch.setattr(context_hotwords, "_channel_hotword_sets", lambda _root: ({"基础词汇"}, frozenset()))
    task = ctx.clip_dir.parent.parent
    (task / "knowledge").mkdir(parents=True, exist_ok=True)
    (task / ko.FILE).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps(list(chat), ensure_ascii=False), encoding="utf-8")
    return ctx


def _row(name, dates, typed=()):
    return {"type": "entity", "name": name, "kind": "term", "witnesses": [{"cid": f"c{i}", "recording_date": d, "quotes": [name]} for i, d in enumerate(dates)],
            "typed": list(typed)}


def test_observed_names_enter_the_hot_words_by_tier_and_the_session_count_reads_recording_dates(tmp_path, monkeypatch):
    """Old code counted w["session"], which no witness has: nothing observed ever became a hot word."""
    typed2 = [{"kind": "chat", "session": "d1", "who": "u1"}, {"kind": "chat", "session": "d2", "who": "u2"}]
    rows = [_row("星尘词", ["d1", "d2"], typed2),                            # enough typed evidence: a hot word
            _row("模型词", ["d1", "d2"]),                                    # only the subtitles say it: not shown
            _row("线索词", ["d1"], typed2[:1])]                              # some evidence: only where this clip's chat has it
    ctx = _hotword_ctx(tmp_path, monkeypatch, rows)
    got = context_hotwords.dynamic_mai_hotwords(ctx)
    assert "星尘词" in got and "模型词" not in got and "线索词" not in got
    ctx = _hotword_ctx(tmp_path / "b", monkeypatch, rows, chat=[{"t_s": 1.0, "text": "线索词好玩[某某_笑]"}])
    assert "线索词" in context_hotwords.dynamic_mai_hotwords(ctx)


# ----- the sound check at the moment of change ---------------------------------------------------------------------
@pytest.mark.parametrize("heard,name", [("今天米杜莎来了", "米豆沙"), ("她说李一鸣好", "李1民"), ("今天五级充电站开始", "午间充电站"),
                                          ("艾勒艾姆艾斯艾姆好", "lmsm"), ("今天米豆沙来了", "米豆沙")])
def test_a_recogniser_miss_that_sounds_near_passes(heard, name):
    assert name_sound.near_sound(heard, name)


@pytest.mark.parametrize("heard,name", [("今天天气不错", "米豆沙"), ("晚安咯", "晚安云"), ("五级发电站", "午间充电站"), ("", "米豆沙")])
def test_a_word_that_sounds_like_something_else_does_not(heard, name):
    assert not name_sound.near_sound(heard, name)


def test_only_the_ordinary_recognisers_count():
    assert name_sound.ordinary({"bcut": "a", "jianying": "b", "asr:moss": "c", "asr:mai": "d", "audio:x": "e"}) == ["a", "b", "c"]


def test_a_graph_name_is_written_over_a_word_only_where_an_ordinary_recogniser_wrote_something_near():
    """Live name_sound.gate_table_changes rejects table rewrites when only hot-word MAI heard the target sound."""
    fix = {1: [{"cue_id": 1, "from": "米杜莎", "to": "米豆沙", "place": 0, "spelling_source": "table"}]}
    kept, refused = name_sound.gate_table_changes(fix, {1: {"bcut": "米杜莎来了", "asr:mai": "米豆沙来了"}})
    assert kept == fix and refused == []
    kept2, refused2 = name_sound.gate_table_changes(fix, {1: {"bcut": "今天天气不错", "asr:mai": "米豆沙来了"}})
    assert kept2 == {} and refused2[0]["why"] == name_sound.KEPT_SOUND


# ----- the crawler ---------------------------------------------------------------------------------------------------
def test_the_channels_own_uploads_are_no_evidence_of_what_others_call_someone():
    """Old crawler normalised every search row, our own uploads included."""
    rows = [{"bvid": "BV1aaaaaaaaa", "aid": 1, "mid": 7, "pubdate": 1_800_000_000, "title": "甲某的外号"},
            {"bvid": "BV1bbbbbbbbb", "aid": 2, "mid": 9, "pubdate": 1_800_000_000, "title": "甲某的外号"}]
    seen = []

    def fake_search(*_a, **_k):
        return rows, True

    import datetime as dt
    config = {"search_endpoint": "x", "max_results": 20, "lookback_days": 9999, "own_uploader_mids": [7]}
    member = {"canonical": "甲某", "official_surfaces": [], "aliases": []}
    orig = crawler._search_rows
    crawler._search_rows = fake_search
    try:
        got, _fresh = crawler._search_and_normalize(None, config=config, member=member, query="q", order="pubdate", page=1,
                                                    now=dt.datetime.fromtimestamp(1_800_100_000, dt.timezone.utc), mixin_key="k")
    finally:
        crawler._search_rows = orig
        seen.clear()
    assert [r["uploader_mid"] for r in got] == [9]


# ----- outside collaborators ---------------------------------------------------------------------------------------
def test_an_outside_person_titles_or_chat_keep_typing_is_a_collaborator_to_look_up():
    from src.autoslice.manual_lane import outside_collab

    typed = [{"kind": "title", "session": "d1"}, {"kind": "chat", "session": "d2", "who": "u1"}]
    rows = [{"type": "entity", "kind": "person", "name": "外联某", "typed": typed},
            {"type": "entity", "kind": "person", "name": "只一场", "typed": typed[:1]},
            {"type": "entity", "kind": "person", "name": "甲某", "typed": typed},                 # the graph has her
            {"type": "entity", "kind": "work", "name": "某作品", "typed": typed},
            {"type": "entity", "kind": "person", "name": "模型词", "typed": []}]               # only the subtitles said it
    assert outside_collab.collab_targets(rows, in_graph=G.nodes_surfaces()) == ["外联某"]


# ----- guests ---------------------------------------------------------------------------------------------------------
def test_a_shared_nickname_is_no_guest_of_its_own_and_adds_its_spelling_to_no_one(monkeypatch):
    """Old streamers() made a streamer "小姐" of the nickname node (its own group) and, where the nickname ties people, merged them."""
    from src.autoslice.manual_lane import collab_guests

    host = node("主持某", aliases=("主持",))
    graph = Graph([host, A, B, NICK], [edge(NICK, "alias_of", A), edge(NICK, "alias_of", B)])
    monkeypatch.setattr(gc, "load", lambda _ctx: SimpleNamespace(graph=graph))
    monkeypatch.setattr("src.autoslice.profile.channel_envelope.load_related_streamers", lambda: {})
    got = collab_guests.streamers(None)
    assert "小姐" not in got and "甲某" in got and "乙某" in got
    assert "小姐" not in got["甲某"] and "小姐" not in got["乙某"] and "乙某" not in got["甲某"]
