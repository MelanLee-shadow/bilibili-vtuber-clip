"""scripts/public_archive_probe.py against canned answers: what it reads of an archive, the place in a search page, the spacing
of its requests, and that it carries no account of ours.  Nothing reaches the network."""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

import pytest

from scripts import public_archive_probe as probe
from tests.bilibili_search_fakes import nav_payload

BV, OTHER = "BV1043276538", "BV1002047229"


class FakeVisitor:
    def __init__(self, pages: dict[str, list[str]]):
        self.pages, self.urls = pages, []

    def read(self, url: str) -> bytes:
        self.urls.append(url)
        if url.startswith(probe.VIEW):
            return json.dumps({"code": 0, "data": {"title": "标题", "copyright": 3, "rights": {"no_reprint": 0}, "tid": 27,
                                                   "state": 0, "desc": "第一行\n第二行", "pubdate": 1}}).encode()
        if "/x/web-interface/nav" in url:      # the shared search's signing key
            return json.dumps(nav_payload()).encode()
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        rows = self.pages.get(query["order"][0], [])
        return json.dumps({"code": 0, "data": {"numResults": len(rows), "result": [{"bvid": b} for b in rows]}}).encode()


def test_the_archive_and_its_place_under_both_orders_are_read():
    seen = []

    def visitor():
        seen.append(FakeVisitor({"pubdate": [OTHER], "totalrank": [OTHER, BV]}))
        return seen[-1]

    result, failures = probe.probe(BV, ["几个字"], sessions=2, visitor=visitor)
    assert failures == [] and result["archive"] == {
        "public": True, "copyright": 3, "no_reprint": 0, "tid": 27, "state": 0, "desc_first_line": "第一行", "title": "标题",
        "pubdate": 1}
    assert [(r["session"], r["order"], r["place"], r["results"]) for r in result["searches"]] == [
        (1, "pubdate", None, 1), (1, "totalrank", 2, 2), (2, "pubdate", None, 1), (2, "totalrank", 2, 2)]
    assert sum(url.startswith(probe.VIEW) for v in seen for url in v.urls) == 1      # the archive is read once
    text = "\n".join(probe.render(result))
    assert "copyright=3（未声明）" in text and "最新发布：不在第一页" in text and "默认排序：第 2 位" in text


def test_an_archive_that_is_not_public_or_lacks_a_field_is_said_so():
    assert probe.archive_fields({"code": 62002, "message": "稿件不可见"}) == {"public": False, "code": 62002, "message": "稿件不可见"}
    bare = probe.archive_fields({"code": 0, "data": {"title": "t"}})
    assert (bare["copyright"], bare["no_reprint"], bare["desc_first_line"]) == (None, None, None)
    assert probe.place({"code": -412}, BV) == {"code": -412, "results": None, "first_page": 0, "place": None}


def test_a_failed_request_is_reported_and_the_rest_is_still_read():
    class Broken(FakeVisitor):
        def read(self, url: str) -> bytes:
            if "order=pubdate" in url:
                raise OSError("HTTP Error 412")
            return super().read(url)

    result, failures = probe.probe(BV, ["词"], sessions=1, visitor=lambda: Broken({"totalrank": [BV]}))
    assert len(failures) == 1 and "412" in failures[0] and [r["place"] for r in result["searches"]] == [1]


def test_requests_are_never_closer_than_the_interval(monkeypatch):
    now, slept, opened = [100.0], [], []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return b"{}"

    class Opener:
        addheaders: list = []

        def open(self, url, timeout):
            opened.append(url)
            now[0] += 0.2              # a request takes a moment
            return Answer()

    monkeypatch.setattr(probe.urllib.request, "build_opener", lambda *_handlers: Opener())

    def sleep(seconds: float) -> None:
        slept.append(round(seconds, 3))
        now[0] += seconds

    visitor = probe.Visitor(1.5, sleep=sleep, clock=lambda: now[0])
    visitor.read("https://example.invalid/a")
    visitor.read("https://example.invalid/b")
    assert opened[0] == probe.HOME and slept == [1.5, 1.5]
    with pytest.raises(SystemExit):
        probe.main([BV, "--interval", "0.5"])


def test_the_script_names_no_archive_account_or_login():
    source = Path(probe.__file__).read_text(encoding="utf-8")
    assert not re.search(r"BV[0-9A-Za-z]{10}", source.replace("BVxxxxxxxxxx", ""))
    assert not re.search(r"\b\d{6,}\b", source)                    # no uid, aid or room number
    assert not re.search(r"SESSDATA|bili_jct|cookies?\.json|access_key", source)
