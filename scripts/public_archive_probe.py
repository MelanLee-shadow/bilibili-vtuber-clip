#!/usr/bin/env python3
"""One public Bilibili archive from outside: its declared type, and where it shows in the video search.  Anonymous, read-only.

For looking at a newly posted archive (docs/pipeline/90-publish.md: a new archive is posted without a declared type):

    python3 scripts/public_archive_probe.py BVxxxxxxxxxx --keyword "标题里连续的几个字" --keyword "另一组词" \
        [--sessions 3] [--json out.json]

It prints the archive's `copyright` (1 自制, 2 转载, 3 未声明), `rights.no_reprint`, `tid`, `state` and the first line of its
description; then, for every keyword, whether the archive is on the first page of the video search and at which place, under
最新发布 (`order=pubdate`) and under the default order (`order=totalrank`).

Nothing is logged in and no credential is read: every session starts with one visit to the home page, for the visitor cookie the
search asks for, and sends nothing else of its own.  Requests are at least `--interval` seconds apart (1.5 by default, never
under 1).  The places of the default order move from one visitor session to the next and those of 最新发布 do not, so
`--sessions N` repeats the searches in N fresh sessions.  From a datacenter address Bilibili answers anonymous reads with HTTP
412: run it from an ordinary connection.

Exit code: 0 when everything was read; 1 when a request failed or the archive is not public (what was read is still printed)."""

from __future__ import annotations

import argparse
import datetime as dt
import http.cookiejar
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autoslice.bounded_http import CachedResponse, CrawlError
from src.autoslice.public_bilibili_search import PublicBilibiliSearch

HOME = "https://www.bilibili.com/"
VIEW = "https://api.bilibili.com/x/web-interface/view?"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
ORDERS = (("pubdate", "最新发布"), ("totalrank", "默认排序"))
TYPES = {1: "自制", 2: "转载", 3: "未声明"}
BVID = re.compile(r"BV[0-9A-Za-z]{10}")
MIN_INTERVAL = 1.0

Fetch = Callable[[str], bytes]


class Visitor:
    """One anonymous visitor: its own cookie jar, the home page first, and never two requests closer than `interval`."""

    def __init__(self, interval: float, *, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        opener.addheaders = [("User-Agent", USER_AGENT), ("Referer", HOME)]
        self._open, self._interval, self._sleep, self._clock = opener.open, interval, sleep, clock
        self._last: float | None = None
        self.read(HOME)

    def read(self, url: str) -> bytes:
        if self._last is not None and (wait := self._interval - (self._clock() - self._last)) > 0:
            self._sleep(wait)
        try:
            with self._open(url, timeout=30) as response:
                return response.read()
        finally:
            self._last = self._clock()


class _VisitorClient:
    """The shared search (public_bilibili_search) reads through the visitor: its cookie jar and its spacing."""

    def __init__(self, who: Any) -> None:
        self._who = who

    def fetch(self, url: str, *, headers: dict[str, str] | None = None) -> CachedResponse:
        return CachedResponse(self._who.read(url), "application/json", dt.datetime.now(dt.timezone.utc))


def archive_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """What the public page says of the archive; `public` False (and the code and message) when it is not public."""
    data = payload.get("data")
    if payload.get("code") != 0 or not isinstance(data, dict):
        return {"public": False, "code": payload.get("code"), "message": payload.get("message")}
    rights = data.get("rights")
    desc = data.get("desc")
    return {"public": True, "copyright": data.get("copyright"),
            "no_reprint": rights.get("no_reprint") if isinstance(rights, dict) else None, "tid": data.get("tid"),
            "state": data.get("state"), "desc_first_line": desc.split("\n", 1)[0] if isinstance(desc, str) else None,
            "title": data.get("title"), "pubdate": data.get("pubdate")}


def place(payload: dict[str, Any], bvid: str) -> dict[str, Any]:
    """Where `bvid` is on the first page of one search answer: `place` counts from 1, None when it is not there."""
    data = payload.get("data")
    rows = data.get("result") if isinstance(data, dict) else None
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    found = [i for i, row in enumerate(rows, 1) if row.get("bvid") == bvid]
    return {"code": payload.get("code"), "results": data.get("numResults") if isinstance(data, dict) else None,
            "first_page": len(rows), "place": found[0] if found else None}


def probe(bvid: str, keywords: list[str], *, sessions: int, visitor: Callable[[], Any]) -> tuple[dict[str, Any], list[str]]:
    """({archive, searches}, the requests that failed)."""
    failures: list[str] = []
    out: dict[str, Any] = {"bvid": bvid, "archive": None, "searches": []}

    def read(who: Any, url: str, what: str) -> dict[str, Any] | None:
        try:
            value = json.loads(who.read(url))
        except (OSError, ValueError) as exc:
            failures.append(f"{what}: {type(exc).__name__}: {exc}")
            return None
        if not isinstance(value, dict):
            failures.append(f"{what}: the answer is not a JSON object")
            return None
        return value

    for number in range(1, sessions + 1):
        try:
            who = visitor()
        except OSError as exc:
            failures.append(f"session {number}: home page: {type(exc).__name__}: {exc}")
            continue
        if out["archive"] is None and (view := read(who, VIEW + urllib.parse.urlencode({"bvid": bvid}), "archive")) is not None:
            out["archive"] = archive_fields(view)
        # The one shared Bilibili video search: the routes, the typed failures, a signing key per visitor session.
        search = PublicBilibiliSearch(_VisitorClient(who), now=dt.datetime.now(dt.timezone.utc))
        for keyword in keywords:
            for order, _name in ORDERS:
                try:
                    data = search.search_data(keyword, 1, order=order)
                except (OSError, ValueError, CrawlError) as exc:
                    failures.append(f"session {number} search {keyword!r} {order}: {type(exc).__name__}: {exc}")
                    continue
                out["searches"].append({"session": number, "keyword": keyword, "order": order,
                                        **place({"code": 0, "data": data}, bvid)})
    return out, failures


def render(result: dict[str, Any]) -> list[str]:
    archive = result["archive"]
    if archive is None:
        lines = [f"{result['bvid']}：稿件信息没有读到"]
    elif not archive["public"]:
        lines = [f"{result['bvid']}：现在不是公开状态（code={archive['code']} {archive['message']}）"]
    else:
        kind = archive["copyright"]
        lines = [f"{result['bvid']}：{archive['title']}",
                 f"  copyright={kind!r}（{TYPES.get(kind, '不认识的值')}） no_reprint={archive['no_reprint']!r} "
                 f"tid={archive['tid']!r} state={archive['state']!r}",
                 f"  简介首行：{archive['desc_first_line']!r}"]
    names = dict(ORDERS)
    for row in result["searches"]:
        where = f"第 {row['place']} 位" if row["place"] else "不在第一页"
        lines.append(f"  会话{row['session']} 「{row['keyword']}」 {names[row['order']]}：{where}"
                     f"（code={row['code']} 共 {row['results']} 条，第一页 {row['first_page']} 条）")
    return lines


def _bvid(value: str) -> str:
    if not BVID.fullmatch(value):
        raise argparse.ArgumentTypeError(f"不是 BV 号：{value!r}")
    return value


def _interval(value: str) -> float:
    seconds = float(value)
    if seconds < MIN_INTERVAL:
        raise argparse.ArgumentTypeError(f"请求间隔不能小于 {MIN_INTERVAL:g} 秒")
    return seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="匿名读一条公开稿件的投稿类型，和它在视频搜索第一页的位置（只读）")
    parser.add_argument("bvid", type=_bvid)
    parser.add_argument("--keyword", action="append", default=[], help="一组搜索词；可给多次")
    parser.add_argument("--sessions", type=int, default=1, help="搜索重复几个全新的匿名会话（默认 1）")
    parser.add_argument("--interval", type=_interval, default=1.5, help="两次请求至少隔几秒（默认 1.5，不小于 1）")
    parser.add_argument("--json", help="把结果另写成这个 JSON 文件")
    args = parser.parse_args(argv)
    if args.sessions < 1:
        parser.error("--sessions 至少是 1")
    result, failures = probe(args.bvid, args.keyword, sessions=args.sessions, visitor=lambda: Visitor(args.interval))
    print("\n".join(render(result)))
    for failure in failures:
        print(f"没读到：{failure}", file=sys.stderr)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump({**result, "failures": failures}, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    return 1 if failures or not (result["archive"] or {}).get("public") else 0


if __name__ == "__main__":
    raise SystemExit(main())
