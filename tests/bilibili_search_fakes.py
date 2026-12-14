"""A fake HTTP client for the shared Bilibili search (src/autoslice/public_bilibili_search.py).  No test using it reaches
the network: every request is answered from the lists given, route by route, in order."""

from __future__ import annotations

import datetime as dt
import json

from src.autoslice.bounded_http import CachedResponse

NOW = dt.datetime(2026, 12, 5, 6, 17, tzinfo=dt.timezone.utc)
VOUCHER = {'code': 0, 'message': 'OK', 'data': {'v_voucher': 'voucher_recorded'}}


def nav_payload() -> dict:
    return {'code': -101, 'data': {'wbi_img': {
        'img_url': 'https://i0.hdslb.com/bfs/wbi/' + 'a' * 32 + '.png',
        'sub_url': 'https://i0.hdslb.com/bfs/wbi/' + 'b' * 32 + '.png'}}}


def page(rows: list[dict], *, pages: int = 1) -> dict:
    return {'code': 0, 'data': {'numResults': len(rows), 'numPages': pages, 'result': rows}}


class RouteClient:
    """`wbi` and `plain` are the answers of the signed route and of the plain route, in order: a dict is a 200 body, an
    Exception is raised.  `max_requests` (optional) gives the client a request budget like BoundedHttpClient."""

    def __init__(self, wbi=(), plain=(), *, max_requests: int | None = None, now: dt.datetime = NOW) -> None:
        self.wbi, self.plain = list(wbi), list(plain)
        self.now = now
        self.requests_made = 0
        self.cache_hits = 0
        self.stale_hits = 0
        self.urls: list[str] = []
        if max_requests is not None:
            self.max_requests = max_requests

    @property
    def search_urls(self) -> list[str]:
        return [url for url in self.urls if '/search/type?' in url]

    def fetch(self, url: str, *, headers=None, **_kwargs) -> CachedResponse:
        self.urls.append(url)
        self.requests_made += 1
        if '/x/web-interface/nav' in url:
            return CachedResponse(json.dumps(nav_payload()).encode(), 'application/json', self.now)
        queue = self.wbi if '/wbi/search/type?' in url else self.plain
        if not queue:
            raise AssertionError('unexpected request: ' + url)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return CachedResponse(json.dumps(answer).encode(), 'application/json', self.now)


class Clock:
    """A fake monotonic clock whose sleep advances it, so spacing is checked without waiting."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.now += seconds
