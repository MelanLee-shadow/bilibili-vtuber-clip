"""The pre-profile public lookup is evidence for an agent, never a write to channel assets."""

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


def test_room_without_search_returns_sources_and_agent_queries(monkeypatch, capsys, tmp_path):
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
    assert len(result["agent_queries"]) == 3 and not result["warnings"]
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
    assert len(result["warnings"]) == 2 and len(result["agent_queries"]) == 2
    assert "sensitive endpoint" not in str(result)
    assert result["search_results"][0]["rows"][0]["snippet"] == "我爱唱歌"


def test_uid_mismatch_stops_before_collecting_other_account():
    api = PublicAPI(uid=99)
    with pytest.raises(channel.CrawlError, match="UID"):
        channel.research(api, uid=52, search=None)
    assert len(api.calls) == 1
