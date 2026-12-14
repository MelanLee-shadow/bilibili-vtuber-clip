"""The game or work a clip is about reaches its tags through the knowledge graph (12-06: 「深空当铺」 was in the room title, in two chat
lines and on the game's pages, never in the subtitles, and the three clips of the session were tagged without its name).

Fakes only: no model, no network.  The search rows are the titles the Search Router gave for the 12-06 room title.
The guards fail on the code before session_work (the reading had no line for the work); the controls hold on both."""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import FakeRemote, FakeSearch, make_ctx

from src.autoslice.knowledge.knowledge_graph import Graph, Node, Source
from src.autoslice.knowledge_graph import dump_graph      # the writer stays in the old module: the new package keeps only what the lane reads
from src.autoslice.manual_lane import graph_context as gc
from src.autoslice.manual_lane import knowledge_observe, persona_observe, step7_tags, subtitle_track

TITLE = "深空当铺初见"
HEADER = ('<?xml version="1.0" encoding="utf-8"?>\n<i>\n<BililiveRecorderRecordInfo roomid="22966160" '
          f'name="主播" title="{TITLE}" areaNameParent="虚拟主播" areaNameChild="虚拟Singer" start_time="2026-12-06T14:00:33"/>\n</i>\n')
PAGES = [
    {"title": "深空当铺可能是偷的卖冰水流派玩法攻略_逗游网", "url": "https://www.doyo.cn/article/550660", "snippet": "卖冰水"},
    {"title": "新手攻略 - 深空当铺：可能是偷的", "url": "https://probably-stolen.org/zh-CN/beginner-guide/", "snippet": "第一周"},
    {"title": "顾客回访- 深空当铺（Probably Stolen）攻略- BWIKI", "url": "https://wiki.biligame.com/probablystolen/x", "snippet": "回访"},
    {"title": "Guide :: 【深空当铺】中文100%全成就攻略", "url": "https://steamcommunity.com/sharedfiles/filedetails/?id=3829981165", "snippet": "成就"},
]
LEDGER = (Source("ledger", "assets/x.json", None),)
OTHER = Node("person:乙某", "person", {"display": "乙某"}, (), "乙某是虚构的人物", "accepted", LEDGER)
EVENT = Node("event:丁大会", "event", {"display": "丁大会"}, (), "丁大会是爬虫读到的活动", "candidate",
             (Source("search", "https://news.example.net/a/1", "2026-10-05T01:02:03+00:00"),))


class Lookup(FakeSearch):
    """work_lookup's provider: the free layers know nothing, the Search Router answers `rows` (a query to its rows)."""

    def __init__(self, rows=None, **kw):
        super().__init__(configured=True, rows=rows or {}, **kw)

    def bangumi(self, query, **_kw):
        return []

    def zhwiki(self, query, **_kw):
        return []

    def baike(self, query):
        return []


class Cpa:
    """One scripted answer per ask; the prompts are kept (the title read of session_work)."""

    def __init__(self, *answers):
        self.answers, self.prompts, self.models, self.efforts = list(answers), [], [], []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, max_output_tokens=None):
        self.prompts.append(prompt_text)
        self.models.append(model)
        self.efforts.append(effort)
        text = json.dumps(self.answers.pop(0), ensure_ascii=False) if self.answers else ""
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0 if text else 1, "elapsed_s": 0.1,
                "stderr_tail": "", "response_text": text}


def _world(tmp_path, monkeypatch, *, title=TITLE, rows=None, cpa=None, nodes=(OTHER,), edges=()):
    root = tmp_path / "repo"
    dump_graph(Graph(list(nodes), list(edges)), root)
    monkeypatch.setattr(gc, "load_channel_profile", lambda _root: SimpleNamespace(asset_root=root))
    ctx = make_ctx(tmp_path / "ctx", remote=FakeRemote(), cpa=cpa or Cpa())
    ctx.adapters.lookup = Lookup({title: PAGES} if rows is None else rows)
    if title:
        _chat_file(ctx, "danmaku/recording.xml", HEADER.replace(TITLE, title))
    return ctx


def _chat_file(ctx, rel, text):
    (ctx.clip_dir / rel).parent.mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / rel).write_text(text, encoding="utf-8")


def _chat(ctx, *lines, session=()):
    _chat_file(ctx, "danmaku/lines.json", json.dumps([{"t_s": float(i), "text": t} for i, t in enumerate(lines)], ensure_ascii=False))
    _chat_file(ctx, "danmaku/session.json", json.dumps([{"t_s": float(i), "text": t} for i, t in enumerate([*lines, *session])],
                                                      ensure_ascii=False))


def _subtitles(ctx, *lines):
    cues = [{"start_s": float(i), "end_s": i + 0.9, "text": text, "speaker": None} for i, text in enumerate(lines)]
    (ctx.clip_dir / "subs").mkdir(exist_ok=True, parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text(subtitle_track.format_blocks(cues, labels=False), encoding="utf-8")


def _second_clip(ctx, cid):
    """Another clip of the same task (same lane directory, same session)."""
    task = persona_observe.task_of(ctx)
    other = replace(ctx, clip_dir=task / "clips" / cid)
    other.state.data["clip"]["cid"] = cid
    _chat_file(other, "danmaku/recording.xml", (ctx.clip_dir / "danmaku/recording.xml").read_text(encoding="utf-8"))
    return other


def _graph_text(ctx):
    return (step7_tags.reading_for_tags(ctx) or {}).get("graph", "")


# ----- guards: the work reaches the tags' reading -------------------------------------------------------------------------
def test_a_work_the_room_title_names_reaches_the_tags_reading_though_no_subtitle_says_it(tmp_path, monkeypatch):
    ctx = _world(tmp_path, monkeypatch)
    _subtitles(ctx, "按0键开始", "哪个是0键啊", "哦，按O键")
    verified, clues = _graph_text(ctx).split("\n\n")                       # the accepted lines first, then the clue block
    assert verified.startswith("知识图里这片提到的词条") and "0/1（词条）" in verified
    assert clues.startswith(gc.STREAM_HEAD) and gc.CLUES_HEAD not in _graph_text(ctx)    # its own provenance head, never the crawler's
    [row] = [r for r in clues.splitlines() if r.startswith("- ")]
    assert row.startswith("- 深空当铺（游戏）：本场直播的房间标题「深空当铺初见」点名了它")
    assert "（出处：probably-stolen.org" in row or "（出处：steamcommunity.com" in row or "（出处：wiki.biligame.com" in row
    assert ctx.adapters.cpa.prompts == []                                # the lookup named it: no model was asked
    title_view = gc.read(ctx, ["按0键开始"]).block()                      # the title chain's block: the same line under the same head
    assert f"{gc.STREAM_HEAD}\n{row}" in title_view and gc.CLUES_HEAD not in title_view


def test_the_process_line_names_the_stream_lines_only_when_there_are_some_and_reads_an_older_record(tmp_path, monkeypatch):
    ctx = _world(tmp_path, monkeypatch)
    record = gc.read(ctx, ["按0键开始"]).record()
    assert "1 行已认可、1 行本场点名、0 行线索" in gc.process_line(record)
    older = {**record, "lines": {"verified": 1, "clues": 2}}                   # a record kept before the stream count existed
    assert "行本场点名" not in gc.process_line(older) and "1 行已认可、2 行线索" in gc.process_line(older)


def test_the_stream_head_says_where_the_name_came_from_and_does_not_call_it_the_crawlers():
    head = gc.STREAM_HEAD
    for said in ("逐字", "房间标题", "画面文字栏", "作品站页面", "页面的标题", "不在已认可的图里", "不据此改字幕写法", "本名的写法"):
        assert said in head, said
    assert "爬虫" not in head and "仅供理解" not in head and "只能帮助理解" not in head and "不得作为" not in head
    assert head != gc.CLUES_HEAD and "爬虫" in gc.CLUES_HEAD            # the crawler's head stays as it was


def test_the_work_is_kept_once_with_its_sources_and_the_reviewer_can_commit_it(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import session_work

    ctx = _world(tmp_path, monkeypatch)
    _chat(ctx, "这界面像那个边境检察官", "深空当铺好玩", session=("深空当铺好玩吗",))
    context = gc.read(ctx, ["按0键开始"], chat=["深空当铺好玩"])
    [node] = [n for n in context.graph.nodes.values() if n.id == "game:深空当铺"]
    assert (node.kind, node.status) == ("game", "candidate")
    assert [(s.kind, s.ref) for s in node.sources][0] == ("ledger", f"clip:clip#{TITLE}")
    assert node.sources[1].kind == "search" and node.sources[1].ref.startswith("https://")
    task = persona_observe.task_of(ctx)
    [row] = knowledge_observe.load(task)
    assert (row["type"], row["name"], row["kind"]) == ("entity", "深空当铺", "game") and "quotes" not in row
    assert row["witnesses"] == [{"cid": "clip", "recording_date": "2026-10-24", "quotes": [TITLE]}]
    assert row["evidence"]["kind"] == "search" and row["evidence"]["ref"] == node.sources[1].ref
    entry = json.loads((task / session_work.FILE).read_text(encoding="utf-8"))["sessions"]["2026-10-24"][TITLE]
    assert entry["danmaku"] == 2 and entry["via"] == "lookup" and entry["name"] == "深空当铺"      # the chat bore it out, it was not the source
    assert session_work.report(task, "2026-10-24") == {"entries": 1, "names": ["深空当铺"], "lookups": 1, "model_reads": 0,
                                                       "channels": [entry["channel"]]}


def test_the_session_is_looked_up_once_and_the_clip_that_reveals_the_work_sees_it(tmp_path, monkeypatch):
    first = _world(tmp_path, monkeypatch)
    _subtitles(first, "按0键开始")
    assert "深空当铺" in _graph_text(first)                              # the first clip: before its title and its tags
    searched = list(first.adapters.lookup.queries)
    later = _second_clip(first, "clip2")
    _subtitles(later, "别的话题")
    assert "深空当铺" in _graph_text(later) and "深空当铺" in gc.read(later, ["别的话题"]).block()
    assert first.adapters.lookup.queries == searched == [TITLE]          # one search for the session, not one per clip or per reader


def test_every_consumer_of_the_graph_reads_the_work_through_graph_context_read(tmp_path, monkeypatch):
    """The consumers that show a clip's graph lines, and the one function the work enters through (no lookup of their own)."""
    lane = Path(gc.__file__).parent
    consumers = ("step6_title.py", "step7_tags.py", "references.py")
    # graph_context.for_clip is `read` over a finished clip's subtitles and chat: the title chain, the tags and step 9's review
    # (stage_package) take it (h1212-v3-finish-4); step 3's references call read itself
    for name in (*consumers, "stage_package.py"):
        calls = [n for n in ast.walk(ast.parse((lane / name).read_text(encoding="utf-8"))) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr in ("read", "for_clip", "review_section")
                 and getattr(n.func.value, "id", "") == "graph_context"]
        assert calls, f"{name} does not read the graph through graph_context.read"
    for_clip = next(n for n in ast.walk(ast.parse((lane / "graph_context.py").read_text(encoding="utf-8")))
                    if isinstance(n, ast.FunctionDef) and n.name == "for_clip")
    assert any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "read" for n in ast.walk(for_clip))
    assert "session_work" in (lane / "graph_context.py").read_text(encoding="utf-8")
    users = {p.name for p in lane.glob("*.py") if "session_work" in p.read_text(encoding="utf-8")}
    assert users == {"graph_context.py", "session_work.py"}              # one definition: nobody else turns evidence into a work
    ctx = _world(tmp_path, monkeypatch)
    title_view = gc.read(ctx, ["按0键开始"])                              # what step 6 and the subtitle references call
    assert "深空当铺" in title_view.block() and title_view.record()["lines"] == {"verified": 1, "stream": 1, "clues": 0}
    # one selector and one rendering for the lines of the names the stream wrote: no consumer picks them by kind or by its own head
    src = {name: (lane / name).read_text(encoding="utf-8") for name in (*consumers, "title_understanding.py")}
    assert "stream_block()" in src["step7_tags.py"] and "block()" in src["step6_title.py"] + src["title_understanding.py"]
    for name, text in src.items():
        assert "STREAM_HEAD" not in text and "WORK_KINDS" not in text and "work_clues" not in text, name
    assert "STREAM_SOURCE" in src["references.py"]
    assert not hasattr(gc, "WORK_KINDS") and not hasattr(gc.GraphContext, "work_clues")


OPEN_READERS: dict[str, str] = {}


def test_no_module_but_graph_context_builds_the_graph_lines_of_a_clip_except_the_listed_open_readers():
    """A reader that loads the graph layers or builds background lines on its own sees no work the stream names.  A new one turns
    this red: it reads through graph_context.read, or it is listed here with its owner."""
    import re

    lane = Path(gc.__file__).parent
    readers = {p.name for p in lane.glob("*.py") if p.name != "graph_context.py"
               and re.search(r"\bload_layers\(|\bbackground\(", p.read_text(encoding="utf-8"))}
    assert readers == set(OPEN_READERS), f"readers of the graph that bypass graph_context.read: {sorted(readers - set(OPEN_READERS))}"


def test_the_model_is_asked_only_when_the_lookup_names_nothing_and_its_name_must_stand_in_the_title(tmp_path, monkeypatch):
    title = "月台旅馆初见"
    cpa = Cpa({"name": "月台旅馆", "kind": "game"})
    ctx = _world(tmp_path, monkeypatch, title=title, rows={title: [], "月台旅馆": [PAGES[1] | {"title": "月台旅馆 on Steam",
                                                                                              "snippet": "月台旅馆是一个游戏"}]},
                 cpa=cpa)
    _subtitles(ctx, "别的话题")
    text = _graph_text(ctx)
    assert "月台旅馆（游戏）" in text and len(cpa.prompts) == 1 and "月台旅馆初见" in cpa.prompts[0]
    gc.read(_second_clip(ctx, "clip2"), ["别的话题"])
    assert len(cpa.prompts) == 1                                         # once per session
    from src.autoslice.manual_lane import session_work

    assert session_work.report(persona_observe.task_of(ctx), "2026-10-24")["model_reads"] == 1
    assert session_work.report(persona_observe.task_of(ctx), "2026-10-24")["lookups"] == 2        # the title, then the name's page


def test_the_title_read_is_made_under_its_own_registered_use_on_the_cheapest_model(tmp_path, monkeypatch):
    """TASK-3: the read of the room title is the use `session-work` (cpa.model, low; U764), counted under its own name."""
    from src.autoslice.manual_lane import session_work, step_io
    from src.autoslice.manual_lane.lane_rules import rules

    assert session_work.READ_PURPOSE == "session-work" and session_work.READ_PURPOSE in rules("effort")["purposes"]
    assert session_work.READ_PURPOSE in rules("veto")["purposes"]
    assert step_io._cpa_settings_of("session-work")[:2] == (rules("cpa")["model"], "low") and step_io._cpa_settings_of("session-work")[3] == ""
    title = "月台旅馆初见"
    cpa = Cpa({"name": "月台旅馆", "kind": "game"})
    ctx = _world(tmp_path, monkeypatch, title=title, rows={title: [], "月台旅馆": []}, cpa=cpa)
    gc.read(ctx, [])
    assert len(cpa.prompts) == 1 and (cpa.models, cpa.efforts) == ([rules("cpa")["model"]], ["low"])


def test_a_model_answer_that_is_not_text_of_the_title_is_no_name(tmp_path, monkeypatch):
    title = "咳咳咳"
    cpa = Cpa({"name": "原神", "kind": "game"})                           # a guess: the title does not say it
    ctx = _world(tmp_path, monkeypatch, title=title, rows={}, cpa=cpa)
    assert gc.read(ctx, []).lines == () and len(cpa.prompts) == 1
    assert not [n for n in gc.read(ctx, []).graph.nodes.values() if n.kind in ("game", "work")]
    assert knowledge_observe.load(persona_observe.task_of(ctx)) == []


def test_the_router_is_asked_itself_when_the_lookup_stopped_at_the_hosts_own_videos(tmp_path, monkeypatch):
    """12-07 live: the lookup stops at the Bilibili videos that carry the series name (「深空当铺初见」 of 12-04 to 12-06), so the
    Search Router never answers inside it; the room title is then searched at the router itself."""
    videos = [{"title": "2026年12月6号19点 深空当铺初见", "url": "https://www.bilibili.com/video/BV17KCVzZE3z"},
              {"title": "《深空当铺：可能是偷的》初见实况｜太空当铺开张", "url": "https://www.bilibili.com/video/BV1MokWz6EAg"}]
    ctx = _world(tmp_path, monkeypatch)
    ctx.adapters.lookup = Lookup({TITLE: PAGES}, bilibili_rows={TITLE: videos})
    [row] = [r for r in gc.read(ctx, ["别的话题"]).block().splitlines() if "深空当铺（游戏）" in r]
    assert ctx.adapters.lookup.queries == [TITLE]                          # asked once, by the room title, and not by the lookup
    from src.autoslice.manual_lane import session_work

    assert session_work.report(persona_observe.task_of(ctx), "2026-10-24")["lookups"] == 2 and ctx.adapters.cpa.prompts == []


def test_the_stores_own_wording_around_a_title_is_not_part_of_the_name():
    from src.autoslice.manual_lane import session_work

    assert "深空当铺" in session_work._segments("Steam 上的 深空当铺：可能是偷的")
    assert "月台旅馆" in session_work._segments("月台旅馆 on Steam") and "Spider-Man" in session_work._segments("Spider-Man")
    rows = [{"title": "Steam 上的 深空当铺：可能是偷的", "url": "https://store.steampowered.com/app/4348910/"}, PAGES[2]]
    assert session_work._pick(TITLE, rows)[0] == "深空当铺"


def test_a_series_name_that_no_work_page_carries_is_not_a_work_without_the_model_saying_so(tmp_path, monkeypatch):
    """The host's series names are on her own videos and on posts, not on pages about a work; the model read decides, and says no."""
    title = "午间充电站3D版"
    rows = [{"title": "午间充电站 - 直播回放", "url": "https://www.bilibili.com/video/BV1"},
            {"title": "午间充电站_主播的日常", "url": "https://zhuanlan.zhihu.com/p/1"},
            {"title": "午间充电站：今日安排", "url": "https://weibo.com/1/x"}]
    cpa = Cpa({"name": "", "kind": ""})
    ctx = _world(tmp_path, monkeypatch, title=title, rows={title: rows}, cpa=cpa)
    assert not [n for n in gc.read(ctx, ["别的话题"]).graph.nodes.values() if n.kind in ("game", "work")]
    assert len(cpa.prompts) == 1 and "午间充电站3D版" in cpa.prompts[0]


# ----- guards: the evidence rule ------------------------------------------------------------------------------------------
def test_a_viewers_comparison_in_the_chat_never_becomes_the_clips_game(tmp_path, monkeypatch):
    """676820: 「像那个边境检察官」 was a viewer's comparison; the clip's game is the one the room title and the pages name."""
    ctx = _world(tmp_path, monkeypatch)
    _chat(ctx, "这界面像那个边境检察官", "边境检察官也是这样", session=("边境检察官",))
    names = {n.names["display"] for n in gc.read(ctx, ["按0键开始"], chat=["这界面像那个边境检察官"]).graph.nodes.values()}
    assert "深空当铺" in names and "边境检察官" not in names
    quiet = _world(tmp_path / "q", monkeypatch, title="咳咳咳", rows={}, cpa=Cpa({"name": "", "kind": ""}))
    _chat(quiet, "这界面像那个边境检察官", session=("边境检察官",) * 5)
    assert not [n for n in gc.read(quiet, [], chat=["边境检察官"]).graph.nodes.values() if n.kind in ("game", "work")]


def test_the_screen_text_column_names_a_work_without_any_page(tmp_path, monkeypatch):
    ctx = _world(tmp_path, monkeypatch, title="")
    _chat_file(ctx, "work/context.json", json.dumps({"status": "BANNER_ONLY", "banner": "正在玩：月台旅馆", "work": "月台旅馆",
                                                    "subject": None, "characters": [], "names": [], "reason": "", "cpa": []}))
    context = gc.read(ctx, ["别的话题"])
    assert [(n.id, n.kind) for n in context.graph.nodes.values() if n.kind == "work"] == [("work:月台旅馆", "work")]
    assert "本场直播的画面文字栏「正在玩：月台旅馆」点名了它" in context.block() and ctx.adapters.cpa.prompts == []
    none = _world(tmp_path / "n", monkeypatch, title="")
    _chat_file(none, "work/context.json", json.dumps({"status": "NONE", "banner": "", "work": "", "subject": None}))
    assert gc.read(none, ["别的话题"]).lines == ()


def test_the_room_title_and_the_screen_text_naming_one_work_make_one_node(tmp_path, monkeypatch):
    ctx = _world(tmp_path, monkeypatch)
    _chat_file(ctx, "work/context.json", json.dumps({"status": "BANNER_ONLY", "banner": "正在玩：深空当铺", "work": "深空当铺",
                                                    "subject": None, "characters": [], "names": [], "reason": "", "cpa": []}))
    context = gc.read(ctx, ["别的话题"])
    assert [n.id for n in context.graph.nodes.values() if n.kind in ("game", "work")] == ["game:深空当铺"]
    assert context.record()["lines"]["stream"] == 1


def test_a_read_that_failed_is_said_and_not_remembered_as_none(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import session_work

    ctx = _world(tmp_path, monkeypatch, rows={})
    ctx.adapters.lookup = Lookup(raises=OSError("net down"))               # every layer fails: absence is not shown
    context = gc.read(ctx, ["别的话题"])
    assert "没有读成" in context.reason and context.lines == () and ctx.adapters.cpa.prompts == []
    assert not (persona_observe.task_of(ctx) / session_work.FILE).exists()
    calls = len(ctx.adapters.lookup.calls)
    gc.read(ctx, ["别的话题"])
    assert len(ctx.adapters.lookup.calls) == calls                         # not asked again on every read of the same clip


# ----- controls: what must not change -------------------------------------------------------------------------------------
def test_a_clip_with_no_work_evidence_reads_exactly_as_before(tmp_path, monkeypatch):
    ctx = _world(tmp_path, monkeypatch, title="", nodes=(OTHER,))
    _subtitles(ctx, "乙某今天来了")
    reading = step7_tags.reading_for_tags(ctx)
    expect = "知识图里这片提到的词条（" + gc.VERIFIED_HEAD + "）：\n- 乙某（人物）：乙某是虚构的人物"
    assert reading == {"graph": expect}
    assert ctx.adapters.cpa.prompts == [] and not (persona_observe.task_of(ctx) / "knowledge").exists()
    assert gc.read(ctx, ["乙某今天来了"]).reason == gc.read(ctx, ["乙某今天来了"]).reason                  # no failure line added


def test_a_room_title_that_names_no_work_changes_nothing_in_the_reading(tmp_path, monkeypatch):
    plain = _world(tmp_path / "a", monkeypatch, title="", nodes=(OTHER,))
    titled = _world(tmp_path / "b", monkeypatch, title="咳咳咳", rows={}, cpa=Cpa({"name": "", "kind": ""}), nodes=(OTHER,))
    for ctx in (plain, titled):
        _subtitles(ctx, "乙某今天来了")
    assert step7_tags.reading_for_tags(titled) == step7_tags.reading_for_tags(plain)
    assert [n.id for n in gc.read(titled, []).graph.nodes.values()] == [n.id for n in gc.read(plain, []).graph.nodes.values()]


def test_clue_lines_of_other_kinds_stay_out_of_the_tags_reading(tmp_path, monkeypatch):
    ctx = _world(tmp_path, monkeypatch, title="", nodes=(OTHER, EVENT))
    _subtitles(ctx, "丁大会开始了", "乙某来了")
    assert "丁大会" in gc.read(ctx, ["丁大会开始了"]).block()               # the title chain shows it as a clue ...
    assert "丁大会" not in _graph_text(ctx) and gc.CLUES_HEAD not in _graph_text(ctx)    # ... the tags reading does not


CRAWLED_KINDS = ["game", "work", "event", "term", "person", "group", "project", "character", "community"]


def _crawled(tmp_path, monkeypatch, kind):
    crawled = Node(f"{kind}:戊戊", kind, {"display": "戊戊"}, (), "戊戊是爬虫读到的条目", "candidate",
                   (Source("search", "https://news.example.net/a/2", "2026-10-05T01:02:03+00:00"),))
    ctx = _world(tmp_path, monkeypatch, title="", nodes=(OTHER, crawled))
    _subtitles(ctx, "戊戊开始了", "乙某来了")
    return ctx


@pytest.mark.parametrize("kind", CRAWLED_KINDS)
def test_control_a_crawlers_candidate_of_any_kind_no_stream_evidence_named_stays_a_crawler_clue(tmp_path, monkeypatch, kind):
    """Provenance, not kind, decides: a crawler's game is as much a crawler clue as its event.  It stays under the crawler head
    in the title chain's block and out of the tags reading, as it did before (this holds on the code before session_work too)."""
    ctx = _crawled(tmp_path, monkeypatch, kind)
    block = gc.read(ctx, ["戊戊开始了"]).block()
    assert block.endswith(f"{gc.CLUES_HEAD}\n- 戊戊（{gc.KIND[kind]}）：戊戊是爬虫读到的条目（出处：news.example.net，2026-10-05）")
    assert "戊戊" not in _graph_text(ctx) and gc.CLUES_HEAD not in _graph_text(ctx)


@pytest.mark.parametrize("kind", CRAWLED_KINDS)
def test_a_crawlers_candidate_is_no_stream_line_whatever_its_kind(tmp_path, monkeypatch, kind):
    ctx = _crawled(tmp_path, monkeypatch, kind)
    context = gc.read(ctx, ["戊戊开始了"])
    assert context.stream_lines() == [] and context.stream_block() == "" and gc.STREAM_HEAD not in context.block()
    assert gc.STREAM_HEAD not in _graph_text(ctx)


def test_an_event_node_the_graph_holds_and_the_screen_text_names_reaches_the_tags_reading_under_the_stream_head(tmp_path, monkeypatch):
    """11-23: 「正在：女大矿工 with …」 on the screen named an event the crawler had put in the graph; it is the stream's name, so
    it goes under its own head to every consumer, while the crawler's edges around it stay crawler clues of the title chain."""
    from src.autoslice.knowledge.knowledge_graph import Edge

    around = Edge("person:乙某|participates_in|event:丁大会", "participates_in", "person:乙某", "event:丁大会", "candidate",
                  (Source("search", "https://news.example.net/a/3", "2026-10-05T01:02:03+00:00"),))
    ctx = _world(tmp_path, monkeypatch, title="", nodes=(OTHER, EVENT), edges=(around,))
    _chat_file(ctx, "work/context.json", json.dumps({"status": "BANNER_ONLY", "banner": "正在：丁大会 with 乙某", "work": "丁大会",
                                                    "subject": None, "characters": [], "names": [], "reason": "", "cpa": []}))
    _subtitles(ctx, "别的话题", "乙某来了")
    tags_graph = _graph_text(ctx)
    assert gc.STREAM_HEAD in tags_graph and gc.CLUES_HEAD not in tags_graph
    assert tags_graph.endswith(f"{gc.STREAM_HEAD}\n- 丁大会（事件）：丁大会是爬虫读到的活动（出处：news.example.net，2026-10-05）")
    block = gc.read(ctx, ["别的话题", "乙某来了"]).block()
    assert f"{gc.STREAM_HEAD}\n- 丁大会（事件）" in block                               # the same line under the same head
    assert "乙某参与了丁大会" in block.split(gc.CLUES_HEAD)[1] and "乙某参与了丁大会" not in block.split(gc.CLUES_HEAD)[0]
    assert "参与了" not in _graph_text(ctx)                                             # the crawler's edge stays out of the tags reading
    assert knowledge_observe.load(persona_observe.task_of(ctx)) == []                   # the graph has it: nothing new to commit
    assert gc.read(ctx, ["别的话题"]).covers("丁大会") is False                           # a stream line is never an accepted cover


def test_a_stream_line_is_not_cut_by_the_clue_caps_that_cut_the_crawlers(tmp_path, monkeypatch):
    crowd = [Node(f"event:大会{i}", "event", {"display": f"大会{i}"}, (), f"大会{i}是爬虫读到的活动", "candidate",
                  (Source("search", f"https://news.example.net/a/{i}", f"2026-10-{10 + i}T01:02:03+00:00"),)) for i in range(gc.CLUES_PER_CLIP + 3)]
    ctx = _world(tmp_path, monkeypatch, nodes=(OTHER, *crowd))
    _subtitles(ctx, *[f"大会{i}开始了" for i in range(gc.CLUES_PER_CLIP + 3)])
    context = gc.read(ctx, [f"大会{i}开始了" for i in range(gc.CLUES_PER_CLIP + 3)])
    assert [x.text.split("：")[0] for x in context.stream_lines()] == ["深空当铺（游戏）"]
    assert context.record()["lines"]["clues"] == gc.CLUES_PER_CLIP         # the crawler's lines are still capped, the stream's is extra
    assert gc.STREAM_HEAD in _graph_text(ctx) and "大会" not in _graph_text(ctx)


def test_the_subtitle_references_label_a_name_the_stream_wrote_apart_from_the_crawlers(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import references

    ctx = _world(tmp_path, monkeypatch, nodes=(OTHER, EVENT))
    context = gc.read(ctx, ["深空当铺好玩", "丁大会开始了"])
    row = {"term": "深空当铺", "cues": []}
    assert references._graph_clue(context, row, "深空当铺")["sources"] == [gc.STREAM_SOURCE]
    assert references._graph_clue(context, {"term": "丁大会", "cues": []}, "丁大会")["sources"] == ["知识图（未核实候选）"]
    assert references._graph_clue(context, row, "深空当铺")["wording"] == ""        # a clue never gives a caption its spelling


def test_control_an_accepted_node_keeps_its_tag_form_and_no_stream_line_is_added(tmp_path, monkeypatch):
    form = SimpleNamespace(node="person:乙某", tags=("乙某梗", "乙某"))
    monkeypatch.setattr(step7_tags, "load_selected_upload_tag_policy", lambda: SimpleNamespace(node_tag_forms=(form,)))
    ctx = _world(tmp_path, monkeypatch, title="")
    _subtitles(ctx, "乙某今天来了")
    assert _graph_text(ctx) == ("知识图里这片提到的词条（" + gc.VERIFIED_HEAD + "）：\n- 乙某（人物）：乙某是虚构的人物　标签写法：乙某梗、乙某")


def test_a_node_with_a_tag_form_keeps_it_and_a_work_clue_has_none(tmp_path, monkeypatch):
    form = SimpleNamespace(node="person:乙某", tags=("乙某梗", "乙某"))
    monkeypatch.setattr(step7_tags, "load_selected_upload_tag_policy", lambda: SimpleNamespace(node_tag_forms=(form,)))
    ctx = _world(tmp_path, monkeypatch)
    _subtitles(ctx, "乙某今天来了")
    verified, clues = _graph_text(ctx).split("\n\n")
    assert verified.endswith("标签写法：乙某梗、乙某") and "标签写法" not in clues and "深空当铺" in clues


def test_a_work_the_graph_already_knows_is_read_from_its_own_node_and_nothing_is_added(tmp_path, monkeypatch):
    known = Node("game:深空当铺：可能是偷的", "game", {"display": "深空当铺：可能是偷的"}, ("深空当铺",), "一款当铺经营游戏", "accepted", LEDGER)
    ctx = _world(tmp_path, monkeypatch, nodes=(OTHER, known))
    _subtitles(ctx, "别的话题")
    text = _graph_text(ctx)
    assert text.startswith("知识图里这片提到的词条") and "深空当铺：可能是偷的（游戏）：一款当铺经营游戏" in text and gc.CLUES_HEAD not in text
    assert knowledge_observe.load(persona_observe.task_of(ctx)) == []     # the graph has it: nothing for the reviewer to commit


def test_no_stream_evidence_means_no_lookup_no_model_and_no_work_even_when_the_chat_names_one(tmp_path, monkeypatch):
    ctx = _world(tmp_path, monkeypatch, title="", cpa=Cpa({"name": "边境检察官", "kind": "game"}))
    _chat(ctx, "这界面像那个边境检察官", "边境检察官", session=("边境检察官",) * 4)
    context = gc.read(ctx, ["别的话题"], chat=["边境检察官"])
    assert context.lines == () and ctx.adapters.cpa.prompts == [] and ctx.adapters.lookup.calls == []
    assert not (persona_observe.task_of(ctx) / "knowledge").exists()


@pytest.mark.parametrize("name", ["深空当铺", "月台旅馆"])
def test_the_name_is_text_of_the_stream_never_the_pages_whole_title(tmp_path, monkeypatch, name):
    title = f"{name}初见"
    rows = [{"title": f"新手攻略 - {name}：可能是偷的", "url": "https://store.steampowered.com/app/1"},
            {"title": f"【{name}】全成就攻略", "url": "https://wiki.biligame.com/x/y"}]
    ctx = _world(tmp_path, monkeypatch, title=title, rows={title: rows})
    [node] = [n for n in gc.read(ctx, []).graph.nodes.values() if n.status == "candidate" and n.kind in ("game", "work")]
    assert node.names["display"] == name and name in title
