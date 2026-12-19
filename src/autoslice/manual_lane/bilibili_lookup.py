"""Bilibili in-site search as a lookup layer (the layer every in-circle lookup of the lane must consult).

Streamer duets, collabs, covers and clips of the circle mostly exist only on Bilibili: moegirl, Baidu and a general web
search do not index them .
A lookup of a person, a CP name or a work/duet/collab name may therefore conclude NOT_FOUND only after this layer was
tried, and when it fails (PUBLIC_SEARCH_UNAVAILABLE, a v_voucher challenge, a network error) the conclusion is FAILED
("查询失败"), never NOT_FOUND.  work_lookup.lookup (the doubt lane's lookup) and circle_context.look_up (the title and
subtitle references) both call `WebLookup.bilibili`, which is this module.

One capability, one interface: the search itself is public_bilibili_search.PublicBilibiliSearch.search, the one the
duplicate check's PublicBilibili inherits (WBI-signed, with its fallback route; anonymous, no cookie, no challenge
solving; the newest uploads first, `order: pubdate`).  It and its bounded client live in modules of their own
(public_bilibili_search, bounded_http) because the lane may not import the old pipeline (tests/manual_lane/
import_boundary.json).  This module only builds a bounded client per call, serialises the calls (the public endpoint is
rate limited) and turns the rows into LookupRow.  Not a second search implementation.
"""

from __future__ import annotations

import datetime as dt
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from src.autoslice.net.bounded_http import BoundedHttpClient
from src.autoslice.net.public_bilibili_search import PublicBilibiliSearch

if TYPE_CHECKING:
    from .work_lookup import LookupRow

HOSTS = frozenset({"bilibili.com", "hdslb.com"})
MAX_REQUESTS = 8                      # per search: nav (WBI key), the signed search, the fallback route, and slack
ROWS_KEPT = 8
SNIPPET_MAX = 300
VIDEO_URL = "https://www.bilibili.com/video/{bvid}"

ClientFactory = Callable[[], "BoundedHttpClient"]


def default_client() -> BoundedHttpClient:
    return BoundedHttpClient(allowed_hosts=HOSTS, max_requests=MAX_REQUESTS)


def plain(text: object) -> str:
    return re.sub(r"<[^>]+>", "", str(text or "")).strip()


def row_of(found: Mapping[str, object]) -> LookupRow:
    """One search row as a lookup row: title, the video url, and a snippet that carries what the search matched on
    (uploader, date, description, tags) so `_mentions` sees a tag or a description hit as well as a title hit."""
    pubdate = found.get("pubdate")
    day = dt.datetime.fromtimestamp(float(pubdate), dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d") \
        if isinstance(pubdate, (int, float)) else ""
    parts = [f"UP主 {plain(found.get('author'))}", day, plain(found.get("description")).replace("\n", " "),
             f"标签 {plain(found.get('tag'))}" if found.get("tag") else ""]
    return {"title": plain(found.get("title")), "url": VIDEO_URL.format(bvid=found["bvid"]),
            "snippet": " ｜ ".join(p for p in parts if p)[:SNIPPET_MAX]}


class BilibiliSearch:
    """`search(query)`: the newest Bilibili uploads matching the query, as lookup rows.  Raises what PublicBilibili
    raises (CrawlError PUBLIC_SEARCH_UNAVAILABLE ...); the caller records it as a failed layer."""

    def __init__(self, client: ClientFactory | None = None) -> None:
        self._client = client or default_client
        self._lock = threading.Lock()

    def raw(self, query: str) -> list[Mapping[str, object]]:
        """The search's own rows (uploader id and name, title, comma-joined tags, bvid, pubdate ...), for a reader that needs
        more than a lookup row keeps.  `search` is built on it."""
        with self._lock:
            api = PublicBilibiliSearch(self._client(), now=dt.datetime.now(dt.timezone.utc))
            rows: Sequence[Mapping[str, object]] = api.search(query)
        return list(rows)

    def search(self, query: str, *, limit: int = ROWS_KEPT) -> list[LookupRow]:
        return [row_of(found) for found in self.raw(query) if found.get("bvid")][:limit]
