"""The pre-profile public lookup is evidence for an agent, never a write to channel assets."""

import datetime as dt
import json
from types import SimpleNamespace

import pytest

from scripts import research_channel as channel


class PublicAPI:
    def __init__(self, uid=52, fail_feed=False):
        self.uid = uid
        self.fail_feed = fail_feed
        self.calls = []

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        if "Room/get_info" in url:
            data = {"uid": 52}
        elif "Master/info" in url:
            data = {"info": {"uid": self.uid, "uname": "小栗"}, "room_id": 12345, "medal_name": "栗子"}
        else:
            assert "host_mid=52" in url
            if self.fail_feed:
                raise channel.CrawlError("unavailable")
            data = {"items": [{"opus_id": str(1 << 57), "content": "我喜欢听歌"}] * 2}
        return SimpleNamespace(body=json.dumps({"code": 0, "data": data}).encode())


def test_room_without_router_tries_public_videos_then_returns_missing_queries(monkeypatch, capsys, tmp_path):
    queries = []

    def videos(self, query, **kwargs):
        queries.append(query)
        if query.endswith(" 录播"):
            return [{"bvid": "BV1234567890", "title": "小栗歌回录播", "pubdate": 1735689600}]
        return [{"bvid": "BV2345678901", "title": "小栗普通歌切"}, {"bvid": "BV3456789012", "title": "另一个人联动"}]

    monkeypatch.setattr(channel.PublicBilibiliSearch, "search", videos)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(channel.SEARCH_MCP_ENV, raising=False)
    monkeypatch.setattr(channel.sys, "argv", ["research_channel.py", "--room", "12"])
    monkeypatch.setattr(channel, "BoundedHttpClient", lambda **kw: PublicAPI())
    assert channel.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["channel"]["room_id"] == "12345"
    assert result["channel"]["medal_name"] == "栗子" and "fans_name" not in result["channel"]
    assert [row["text"] for row in result["dynamics"]] == ["我喜欢听歌"]
    assert result["dynamics"][0]["url"].endswith(str(1 << 57))
    assert dt.datetime.fromisoformat(result["retrieved_at"]).tzinfo
    assert result["dynamics"][0]["published_at"] != result["retrieved_at"]
    assert set(queries) == {f"小栗 {word}" for word in ("粉丝名", "喜欢", "梗", "公告", "录播", "预告", "联动")}
    assert len(result["agent_queries"]) == 7 and len(result["warnings"]) == 1
    missing = " ".join(result["agent_queries"])
    assert all(word in missing for word in ("粉丝名", "爱好", "梗", "新闻", "直播计划", "联动对象", "别名", "联动名"))
    assert "录播" in missing and "旧视频" in result["warnings"][0]
    video, = result["search_results"]
    assert video["source"] == "bilibili" and video["topic"] == "recent_streams"
    assert video["rows"][0]["url"].endswith("BV1234567890") and "2025-01-01" in video["rows"][0]["snippet"]
    review = result["pre_recording_review"]
    assert {k for k, v in review.items() if v == "verify_source"} == {"identity", "dynamics"}
    assert {k for k, v in review.items() if v == "search_public"} == {
        "fans_name", "interests", "memes", "news", "recent_streams", "schedule", "collaborations",
    }
    assert not list(tmp_path.iterdir())


def test_news_router_still_searches_when_feed_fails():
    class Lookup:
        def web(self, query, *, limit, timeout):
            assert query.startswith("小栗 ")
            if "粉丝" in query:
                raise TimeoutError("sensitive endpoint")
            if "梗" in query:
                return []
            return [{"url": "https://example.org/interview", "snippet": "我爱唱歌"}]

    search = channel.RouterSearch(Lookup(), deadline=10, clock=lambda: 0, sleep=lambda _: None)
    result = channel.research(PublicAPI(fail_feed=True), uid=52, search=search)
    assert len(result["warnings"]) == 2 and len(result["agent_queries"]) == 3
    assert result["pre_recording_review"]["dynamics"] == "search_public"
    assert any("space.bilibili.com/52/dynamic" in query for query in result["agent_queries"])
    assert "sensitive endpoint" not in str(result)
    assert result["search_results"][0]["rows"][0]["snippet"] == "我爱唱歌"


def test_web_miss_and_unavailable_video_search_leave_followup_for_agent():
    attempts = []

    def web(query):
        if "新闻" in query:
            return [{"url": "https://example.org/news", "snippet": "公告"}]
        return []

    def unavailable(query, **kwargs):
        attempts.append(query)
        raise channel.CrawlError("sensitive endpoint")

    result = channel.research(PublicAPI(), uid=52, search=SimpleNamespace(search=web),
                              videos=SimpleNamespace(search=unavailable))
    assert len(attempts) == 1 and "sensitive endpoint" not in str(result)
    assert len(result["agent_queries"]) == 6 and len(result["warnings"]) == 1
    assert result["pre_recording_review"]["news"] == "verify_source"
    assert result["search_results"][0]["source"] == "web"


def test_configured_search_timeout_and_empty_both_try_anonymous_videos(monkeypatch):
    monkeypatch.setenv(channel.SEARCH_MCP_ENV, "https://example.org/search")
    monkeypatch.setattr(channel, "BoundedHttpClient", lambda **kw: PublicAPI())
    attempts = []

    def web(self, query):
        if "新闻" in query:
            raise TimeoutError("sensitive endpoint")
        if "联动" in query:
            return []
        return [{"title": query, "url": "https://example.org/source"}]

    def videos(self, query, **kwargs):
        attempts.append(query)
        return [{"bvid": "BV1234567890", "title": query, "pubdate": int(dt.datetime.now().timestamp())}]

    monkeypatch.setattr(channel.RouterSearch, "search", web)
    monkeypatch.setattr(channel.PublicBilibiliSearch, "search", videos)
    result = channel.lookup(uid="52")
    assert attempts == ["小栗 公告", "小栗 联动"]
    assert not result["agent_queries"] and len(result["warnings"]) == 1
    assert "sensitive endpoint" not in str(result)
    assert {r["topic"] for r in result["search_results"] if r["source"] == "bilibili"} == {"news", "collaborations"}
    assert set(result["pre_recording_review"].values()) == {"verify_source"}


def test_repeated_post_text_on_separate_dates_preserves_both_sources(monkeypatch):
    posts = [{"text": "明天联动", "published_at": f"2026-12-{day}T12:00:00Z", "dynamic_id": str(day)}
             for day in (10, 11)]
    monkeypatch.setattr(channel, "fetch_recent_dynamics", lambda *a, **kw: (posts, 0))
    result = channel.research(PublicAPI(), uid=52, search=None)
    assert [post["published_at"] for post in result["dynamics"]] == [p["published_at"] for p in posts]
    assert len({post["url"] for post in result["dynamics"]}) == 2
    assert all(post["topics"] == ["collaborations"] for post in result["dynamics"])


def test_uid_mismatch_stops_before_collecting_other_account():
    api = PublicAPI(uid=99)
    with pytest.raises(channel.CrawlError, match="UID"):
        channel.research(api, uid=52, search=None)
    assert len(api.calls) == 1
