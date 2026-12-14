"""Guest recording searches page through the broadcast window and supplement keywords with public space replays."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from bilibili_search_fakes import NOW, RouteClient, page
from fakes import FakeRemote, make_ctx

from src.autoslice.external_duplicate_check import PublicBilibili
from src.autoslice.manual_lane import arrival
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.net.public_bilibili_search import PublicBilibiliSearch

DAY = 1795377600.0       # the broadcast day's start


def _script():
    spec = importlib.util.spec_from_file_location("guest_recording_audio", ROOT / "scripts" / "guest_recording_audio.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _row(n, pubdate, title="【录播】【礼墨】别的游戏【2026.12.01-20:00】", duration="200:00"):
    return {"bvid": f"BV{n}", "title": title, "author": "礼墨录播组", "pubdate": pubdate, "duration": duration}


WANTED = _row("WANTED", DAY + 20 * 3600, "【录播】【礼墨】黄金矿工三人组！【2026.11.23-20:00】", "274:25")


def _pages(match_place):
    """Newest first: later days' recordings fill the first pages, the wanted one is at `match_place` (1-based)."""
    rows = [_row(i, DAY + 30 * 86400 - i * 3600) for i in range(1, match_place)] + [WANTED] + [_row(f"old{i}", DAY - i * 3600) for i in range(1, 30)]
    chunks = [rows[i:i + 20] for i in range(0, len(rows), 20)]
    return [page(chunk, pages=len(chunks)) for chunk in chunks]


def test_a_recording_past_the_first_twenty_results_is_found_and_the_window_is_read_to_its_start():
    client = RouteClient(wbi=_pages(25))
    rows, covered = _script().find(PublicBilibili(client, now=NOW), "礼墨Sumi", DAY, "20261123")
    assert [r["bvid"] for r in rows] == ["BVWANTED"] and covered
    assert len(client.search_urls) == 2          # page 2 reached back before the day's start: no page 3


def test_a_search_that_runs_out_of_pages_before_the_window_says_so():
    client = RouteClient(wbi=[page([_row(i, DAY + 86400 * 9 - i) for i in range(20)], pages=9)] * 2)        # every page newer than the window
    api = PublicBilibili(client, now=NOW)
    found, covered = api.search_window("礼墨 录播", since=DAY, max_pages=2)
    assert len(found) == 20 and not covered


def test_the_search_window_stops_when_the_search_has_no_more():
    api = PublicBilibiliSearch(RouteClient(wbi=[page([_row(1, DAY + 3600)])]), now=NOW)
    assert api.search_window("x", since=DAY)[1] is True


def _collections(*, series=(), seasons=()):
    return {"code": 0, "data": {"items_lists": {
        "series_list": [{"meta": {"series_id": id_, "name": name}} for id_, name in series],
        "seasons_list": [{"meta": {"season_id": id_, "name": name}} for id_, name in seasons],
    }}}


def _archive(bvid, *, published=DAY + 3600, title="【直播回放】联动 2026年11月23日20点场", duration=7200):
    return {"bvid": bvid, "title": title, "pubdate": published, "duration": duration}


def _archives(*rows, total=None):
    return {"code": 0, "data": {"archives": list(rows), "page": {"total": total if total is not None else len(rows)}}}


def test_space_series_finds_the_guest_when_keyword_search_is_empty(monkeypatch, tmp_path, capsys):
    tool = _script()
    site = RouteClient(wbi=[page([])])
    space = RouteClient(plain=[
        _collections(series=[(70, "直播回放"), (71, "短视频")]),
        _archives(*[_archive(f"BV{n:010d}", published=DAY + 8 * 86400 - n) for n in range(30)], total=90),
        _archives(_archive("BV0000000100"), _archive("BV0000000101", published=DAY - 1), total=90),
    ])
    apis = iter([PublicBilibili(site, now=NOW), PublicBilibili(space, now=NOW)])
    monkeypatch.setattr(tool, "PublicBilibili", lambda *args, **kwargs: next(apis))
    monkeypatch.setattr(tool, "resolve_guest_mids", lambda name, notes: (12345,))
    fetched = []

    def fetch(api, now, bvid, directory):
        fetched.append(bvid)
        return [{"bvid": bvid}]

    monkeypatch.setattr(tool, "fetch", fetch)
    monkeypatch.setattr(sys, "argv", ["guest_recording_audio.py", "--date", "2026-11-23", "--out-dir", str(tmp_path),
                                      "--guest", "青岚Aoi"])
    assert tool.main() == 0
    index = json.loads(capsys.readouterr().out.removeprefix("GUEST_AUDIO "))
    guest = index["guests"]["青岚Aoi"]
    assert fetched == ["BV0000000100"]
    assert guest["files"] == [{"bvid": "BV0000000100"}]
    assert guest["videos"][0]["uploader"] == "青岚Aoi"
    assert guest["window_covered"] and not guest["space_notes"]
    assert parse_qs(urlsplit(site.search_urls[0]).query)["keyword"] == ["青岚 录播"]
    assert [parse_qs(urlsplit(url).query)["pn"] for url in space.urls[1:]] == [["1"], ["2"]]


@pytest.mark.parametrize(("space_answers", "reason"), [
    ([{"code": -352}], "BILIBILI_CODE_-352"),
    ([OSError("connection reset")], "connection reset"),
    ([_collections()], "no replay collections"),
    ([_collections(series=[(70, "直播回放")]), {"code": -412}], "BILIBILI_CODE_-412"),
    ([_collections(series=[(70, "直播回放")]), _archives()], "no replay matching the broadcast day"),
])
def test_space_failure_or_empty_listing_preserves_fan_recording(space_answers, reason):
    site = PublicBilibili(RouteClient(wbi=[page([WANTED])]), now=NOW)
    space = PublicBilibili(RouteClient(plain=space_answers), now=NOW)
    notes = []
    rows, covered = _script().find(site, "礼墨Sumi", DAY, "20261123", mids=(12345,), space_api=space, notes=notes)
    assert rows == [WANTED] and covered
    assert any(reason in note for note in notes)


def test_space_is_still_searched_if_both_keyword_routes_fail():
    refusal = {"code": -352}
    site = PublicBilibili(RouteClient(wbi=[refusal], plain=[refusal]), now=NOW)
    space = PublicBilibili(RouteClient(plain=[_collections(series=[(70, "直播回放")]),
                                             _archives(_archive("BV0000000100"))]), now=NOW)
    notes = []
    rows, covered = _script().find(site, "青岚Aoi", DAY, "20261123", mids=(12345,), space_api=space, notes=notes)
    assert [r["bvid"] for r in rows] == ["BV0000000100"]
    assert not covered and "site-wide search: SearchUnavailable" in notes[0]


def test_season_uses_wanted_filters_and_merges_bvids_with_official_replay_first():
    tool = _script()
    official = _archive("BV0000000100", published=DAY + tool.WINDOW_H * 3600, duration=tool.MIN_MINUTES * 60)
    duplicate = _row("0000000100", DAY + 3600, "【录播】【礼墨】同一稿件", "99:00")
    site = PublicBilibili(RouteClient(wbi=[page([duplicate, WANTED])]), now=NOW)
    archives = _archives(
        _archive("BV0000000101", published=DAY + tool.WINDOW_H * 3600 + 1),
        official,
        _archive("BV0000000102", title="录播 2026.11.24"),
        _archive("BV0000000103", duration=tool.MIN_MINUTES * 60 - 1),
        _archive("BV0000000104", published=DAY - 1),
        {**_archive("BV0000000105"), "owner": {"name": "另一位"}},
    )
    client = RouteClient(plain=[_collections(seasons=[(71, "录播合集")]), archives])
    space = PublicBilibili(client, now=NOW)
    rows, covered = tool.find(site, "礼墨Sumi", DAY, "20261123", mids=(12345,), space_api=space)
    assert [r["bvid"] for r in rows] == ["BV0000000100", "BVWANTED"] and covered
    assert rows[0]["title"] == official["title"]
    assert tool.wanted(rows[0], ("礼墨Sumi", "礼墨"), DAY, "20261123")
    assert "/seasons_archives_list?" in client.urls[-1]
    assert parse_qs(urlsplit(client.urls[-1]).query)["season_id"] == ["71"]


def test_mid_resolution_combines_reviewed_registry_runtime_registry_and_knowledge(monkeypatch, tmp_path):
    tool = _script()
    assets = tmp_path / "assets"
    sources = assets / "streamer_registry_sources.v1.json"
    nodes = assets / "knowledge" / "nodes.jsonl"
    nodes.parent.mkdir(parents=True)
    runtime = tmp_path / "runtime"
    registry = runtime / "state" / "streamer_registry.json"
    registry.parent.mkdir(parents=True)
    profile = SimpleNamespace(asset_root=assets, asset_files={"streamer_registry_sources": sources})
    monkeypatch.setattr(tool, "load_channel_profile", lambda root: profile)
    monkeypatch.setenv("AUTOSLICE_BASE", str(runtime))
    monkeypatch.setenv("AUTOSLICE_PROFILE", "example")
    sources.write_text(json.dumps({"reviewed_accounts": [{
        "canonical": "青岚", "account_name": "青岚Aoi", "official_mid": 12345,
        "homepage": "https://space.bilibili.com/12345", "affiliation": "example", "verified_at": "2020-01-01T00:00:00Z",
        "profile_evidence": {"source_bvid": "BV0000000100", "page_state_sha256": "a" * 64, "affiliation_excerpt": "example"},
        "historical_events": [],
    }]}), encoding="utf-8")
    registry.write_text(json.dumps({"members": [{"aliases": ["青岚AOI"], "official_mid": 12346}]}), encoding="utf-8")
    nodes.write_text(json.dumps({
        "id": "person:青岚", "kind": "person", "names": {"display": "青岚"}, "aliases": [], "status": "accepted",
        "summary": "", "sources": [{"kind": "search", "ref": "https://space.bilibili.com/12347/", "at": None}],
    }) + "\n", encoding="utf-8")

    notes = []
    assert tool.resolve_guest_mids("青岚aOi", notes, root=tmp_path) == (12345, 12346, 12347)
    assert notes == []
    assert tool.resolve_guest_mids("别的嘉宾", notes, root=tmp_path) == ()
    assert notes == ["no public Bilibili MID for guest"]


def test_mid_resolution_without_a_profile_or_assets_degrades(monkeypatch, tmp_path):
    tool = _script()
    notes = []
    monkeypatch.delenv("AUTOSLICE_PROFILE", raising=False)
    assert tool.resolve_guest_mids("青岚Aoi", notes, root=tmp_path) == ()
    assert notes == ["AUTOSLICE_PROFILE unset; guest space lookup skipped"]
    monkeypatch.setenv("AUTOSLICE_PROFILE", "example")
    monkeypatch.delenv("AUTOSLICE_BASE", raising=False)
    monkeypatch.setattr(tool, "load_channel_profile", lambda root: SimpleNamespace(asset_root=root, asset_files={}))
    notes.clear()
    assert tool.resolve_guest_mids("青岚Aoi", notes, root=tmp_path) == ()
    assert notes == ["no readable guest account assets"]


def _host(index):
    def script(name, body, remote):
        return RemoteResult(0, "GUEST_AUDIO " + json.dumps({"guests": index}) + "\n", "") if name == "s4-guest-audio" else RemoteResult(0, "", "")
    return FakeRemote(on_script=script)


TRIO = {"recording_date": "2026-11-23", "speaker_mode": "uniform_host", "enablement_evidence": None,
        "participants": [["李豆沙"], ["安晚awa"], ["礼墨Sumi"]], "own_uploader_mids": [1]}


def test_step_4_says_when_the_search_found_nothing_and_when_it_could_not_finish(tmp_path):
    for n, (index, tail) in enumerate((({"礼墨Sumi": {"files": []}}, "），"),
                                       ({"礼墨Sumi": {"files": [], "window_covered": False}}, "礼墨Sumi：搜索没翻到当天"),
                                       ({"礼墨Sumi": {"files": [], "error": "SearchUnavailable: x"}}, "SearchUnavailable: x"))):
        ctx = make_ctx(tmp_path / str(n), remote=_host(index), cpa=None, session=TRIO)
        ctx.remote_dir = "/r/clip"
        evidence, line = arrival.for_clip(ctx, [])
        assert evidence is None and line.startswith("到达时间证据：无（搜索未找到") and tail in line and line.endswith("说话人照旧按声纹")
