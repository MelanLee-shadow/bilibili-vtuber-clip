"""Tags of a clip of a kind the channel's same-genre peers also make (U406/U634): the peers' clips of that kind are searched, and
the tags they really carry are offered as candidates to the tag tool's one content call.  Hermetic: the search is a fake that
answers rows in the shape of the live search (probe `mid`, `author`, `title` with markup, comma-joined `tag`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx
from test_review_once import RD, _srt

from src.autoslice.manual_lane import channel, peer_tag_candidates as pc
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.net.bounded_http import CrawlError
from src.autoslice.upload_tag_policy import load_selected_upload_tag_policy
from src.autoslice.upload_tag_prompt_blocks import reading_prompt_block

BASE = list(load_selected_upload_tag_policy().base_tags)
CUTE = {"main_line": "李豆沙连问四声「好嘛」撒娇讨许可再聊一会儿", "landings": [], "who_is_who": [], "side_topics": []}
OTHER = {"main_line": "和安晚聊 CP 名怎么拼", "landings": [{"quote": "豆晚", "why": "CP 名", "picked": True}], "who_is_who": [], "side_topics": []}


def row(mid, bvid, title, tags, author="某人"):
    return {"mid": mid, "bvid": bvid, "author": author, "title": f'<em class="keyword">{title}</em>', "tag": ",".join(tags)}


ROWS = {
    "枝堇 撒娇": [
        row(1, "BV1", "枝堇 撒娇", ["可爱", "养", "妈妈", "枝堇Sumire", "虚拟主播", "vtuber", "路人甲"], author="甲"),
        row(2, "BV2", "【枝堇】撒娇切片", ["可爱", "养", "小粉螈", "路人甲"], author="路人甲"),
        row(2, "BV3", "枝堇 撒娇二", ["养", "萌宠"], author="路人甲"),               # the same uploader again: still one
        row(3, "BV4", "撒娇的人", ["可爱", "养"], author="丙"),                       # names no peer
        row(5, "BV5", "枝堇 日常", ["可爱", "萌宠"], author="戊"),                    # not of the kind (no 撒娇)
    ],
    "瑞娅 撒娇": [
        row(4, "BV6", "瑞娅 撒娇", ["可爱", "李豆沙", "南町", "瑞娅Rhea"], author="丁"),
        row(2, "BV2", "【枝堇】撒娇切片", ["可爱", "养", "小粉螈", "路人甲"], author="路人甲"),   # the same row found twice: once
    ],
}


class Search:
    def __init__(self, rows=ROWS, error=None):
        self.rows, self.error, self.asked = rows, error, []

    def __call__(self, query):
        self.asked.append(query)
        if self.error is not None:
            raise self.error
        return self.rows.get(query, [])


def clip(tmp_path):
    return tmp_path / "clip"


def counted(record):
    return {c["tag"]: c["uploaders"] for g in record["groups"] for c in g["candidates"]}


def test_a_clip_of_the_kind_gets_the_tags_peers_use_counted_by_different_uploaders(tmp_path):
    search = Search()
    record = pc.for_clip(clip(tmp_path), CUTE, search=search, sleep=lambda s: None)
    assert search.asked == ["枝堇 撒娇", "枝堇 养", "瑞娅 撒娇", "瑞娅 养"]
    assert counted(record) == {"可爱": 3, "养": 2}              # 养: uploaders 1 and 2 (2 twice is one), 可爱: 1, 2, 4
    [group] = record["groups"]
    assert group["status"] == "OK" and group["peers"] == ["枝堇", "瑞娅"] and group["rows_used"] == 4


def test_names_and_noise_are_never_candidates(tmp_path):
    rows = {"枝堇 撒娇": [row(m, f"BV{m}", "枝堇 撒娇", ["妈妈", "枝堇Sumire", "小粉螈", "虚拟主播", "vtuber", "南町", "李豆沙", "路人甲", "瑞世糖",
                                                        "枝堇的小藤尾巴", "只一人用"][: 10 + (m == 1)], author="路人甲") for m in (1, 2)]}
    record = pc.for_clip(clip(tmp_path), CUTE, search=Search(rows), sleep=lambda s: None)
    # peer names/aliases (枝堇Sumire, 枝堇的小藤尾巴), fan names, graph persons, base tags, the channel's exclude list, the uploader's own name
    assert counted(record) == {} and record["groups"][0]["status"] == "NO_RESULT"
    assert "没有合格候选" in pc.process_lines(record)[0]


def test_another_kind_of_clip_asks_nothing_and_gets_nothing(tmp_path):
    search = Search()
    assert pc.for_clip(clip(tmp_path), OTHER, search=search) is None
    assert pc.for_clip(clip(tmp_path), None, search=search) is None
    assert search.asked == [] and not (clip(tmp_path) / pc.STORED).exists()


def test_a_channel_without_peer_sources_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(channel, "asset", lambda name: tmp_path / "no-such-asset.json")
    search = Search()
    assert pc.for_clip(clip(tmp_path), CUTE, search=search) is None and search.asked == []


def test_a_failed_search_is_recorded_and_said_and_asked_again_next_time(tmp_path):
    first = Search(error=CrawlError("PUBLIC_SEARCH_UNAVAILABLE"))
    record = pc.for_clip(clip(tmp_path), CUTE, search=first, sleep=lambda s: None)
    [group] = record["groups"]
    assert group["status"] == "FAILED" and len(group["failed"]) == 4 and group["candidates"] == []
    assert "没查到" in pc.process_lines(record)[0] and "PUBLIC_SEARCH_UNAVAILABLE" in pc.process_lines(record)[0]
    second = Search()
    assert counted(pc.for_clip(clip(tmp_path), CUTE, search=second, sleep=lambda s: None)) == {"可爱": 3, "养": 2}
    assert second.asked == ["枝堇 撒娇", "枝堇 养", "瑞娅 撒娇", "瑞娅 养"]


def test_one_peer_failing_keeps_the_other_peers_candidates_and_says_so(tmp_path):
    class Half(Search):
        def __call__(self, query):
            if query.startswith("瑞娅"):
                raise OSError("timed out")
            return super().__call__(query)

    record = pc.for_clip(clip(tmp_path), CUTE, search=Half(), sleep=lambda s: None)
    assert record["groups"][0]["status"] == "OK" and [f["query"] for f in record["groups"][0]["failed"]] == ["瑞娅 撒娇", "瑞娅 养"]
    assert any("有查询失败" in line for line in pc.process_lines(record))


def test_the_answer_is_kept_with_the_clip_and_not_asked_again(tmp_path):
    first = pc.for_clip(clip(tmp_path), CUTE, search=Search(), sleep=lambda s: None)
    again = Search(rows={})
    assert pc.for_clip(clip(tmp_path), CUTE, search=again) == first and again.asked == []


def test_a_group_row_that_names_no_accepted_graph_node_is_refused(tmp_path):
    source = json.loads(Path(channel.asset(pc.ASSET)).read_text(encoding="utf-8"))
    source["groups"][0]["peers"][0]["node"] = "person:没有这个人"
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    from src.autoslice.knowledge_graph import load_graph

    with pytest.raises(pc.PeerSourcesError):
        pc.load_groups(load_graph(channel.ASSETS), path)
    source["groups"][0]["peers"][0] = {"node": "person:枝堇Sumire", "search": "不是她的名字"}
    path.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(pc.PeerSourcesError):
        pc.load_groups(load_graph(channel.ASSETS), path)


def test_the_prompt_block_lists_candidates_as_reference_and_only_when_there_are_some(tmp_path):
    record = pc.for_clip(clip(tmp_path), CUTE, search=Search(), sleep=lambda s: None)
    text = reading_prompt_block({**CUTE, "peers": record})
    assert "养（2 位投稿者）" in text and "可爱（3 位投稿者）" in text and "养神类同行（枝堇、瑞娅）" in text
    assert "不要因谨慎把内容位空着" in text and "同行常用不是理由" in text
    assert '"peers"' not in text and "queried_at" not in text            # the record is not dumped as the clip's reading
    empty = pc.for_clip(tmp_path / "other", CUTE, search=Search(rows={}), sleep=lambda s: None)
    assert "同类同行" not in reading_prompt_block({**CUTE, "peers": empty})


# ----- step 7's own path: the reading carries the candidates to the tool, the record comes back with the tags ---------------
def _step7_ctx(tmp_path, monkeypatch, reading, search):
    monkeypatch.setattr(pc, "BilibiliSearch", lambda: type("S", (), {"raw": staticmethod(search)})())
    monkeypatch.setattr(pc.time, "sleep", lambda s: None)
    seen = {}

    def tool(name, body, remote):
        if name == "s7-tags":
            seen["reading"] = json.loads(remote.files[f"{RD}/tags/reading.json"]) if f"{RD}/tags/reading.json" in remote.files else None
            tags = [*BASE, "撒娇"]
            remote.files[f"{RD}/tags/tags.json"] = json.dumps({"status": "OK", "final_tags": tags, "final_tag_line": ",".join(tags)},
                                                                 ensure_ascii=False).encode()
        return RemoteResult(0, "", "")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=tool), cpa=FakeCpa([]))
    for sub in ("title", "subs"):
        (ctx.clip_dir / sub).mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】标题\n", encoding="utf-8")
    (ctx.clip_dir / "subs/final.srt").write_text(_srt([(0, 2, "好嘛好嘛")]), encoding="utf-8")
    if reading is not None:
        (ctx.clip_dir / "title/candidates.json").write_text(json.dumps({"understanding": {"merged": reading}}, ensure_ascii=False), encoding="utf-8")
    return ctx, seen


def test_step_7_hands_the_candidates_to_the_tool_and_keeps_the_record_with_the_tags(tmp_path, monkeypatch):
    ctx, seen = _step7_ctx(tmp_path, monkeypatch, CUTE, Search())
    out = si.step7_tags(ctx)
    assert out.ok, out.note
    assert {c["tag"]: c["uploaders"] for c in seen["reading"]["peers"]["groups"][0]["candidates"]} == {"可爱": 3, "养": 2}
    kept = json.loads((ctx.clip_dir / "tags/tags.json").read_text(encoding="utf-8"))
    assert kept["peer_tag_candidates"] == seen["reading"]["peers"] and kept["final_tags"] == [*BASE, "撒娇"]
    assert any("同类同行候选" in line and "养（2 位投稿者）" in line for line in out.process)


def test_step_7_completes_and_says_so_when_the_peers_could_not_be_searched(tmp_path, monkeypatch):
    ctx, seen = _step7_ctx(tmp_path, monkeypatch, CUTE, Search(error=CrawlError("PUBLIC_SEARCH_UNAVAILABLE")))
    out = si.step7_tags(ctx)
    assert out.ok, out.note
    assert json.loads((ctx.clip_dir / "tags/tags.json").read_text(encoding="utf-8"))["peer_tag_candidates"]["groups"][0]["status"] == "FAILED"
    assert any("没查到" in line for line in out.process)


def test_step_7_of_another_kind_of_clip_is_what_it_was(tmp_path, monkeypatch):
    search = Search()
    ctx, seen = _step7_ctx(tmp_path, monkeypatch, OTHER, search)
    out = si.step7_tags(ctx)
    assert out.ok and search.asked == []
    assert "peers" not in (seen["reading"] or {}) and "peer_tag_candidates" not in json.loads((ctx.clip_dir / "tags/tags.json").read_text(encoding="utf-8"))
    assert not any("同类同行" in line for line in out.process)
