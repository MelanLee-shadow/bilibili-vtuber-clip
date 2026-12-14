"""Anonymous public Bilibili search (WBI-signed, with a fallback route; no login, no cookie, no challenge solving).

Moved out of external_duplicate_check (which keeps the per-video reads in its PublicBilibili subclass) so that the manual
lane can use the same search without importing the old pipeline (tests/manual_lane/import_boundary.json).  The names
Json, JsonMap, API and obj are defined here and imported back by external_duplicate_check.

One definition of the Bilibili video search for the whole project (the duplicate check, the manual lane's lookup layer
and every crawler: timely-terms, community-names, news-events, streamer-registry).  What it owns:

- the two routes (WBI-signed, then the plain public search) tried in order for every query;
- typed failures (VerificationRequired for a v_voucher, RateLimited, BadShape, SearchUnavailable when both routes
  failed, SearchCircuitOpen), all of them CrawlError so older callers keep working;
- the spacing between searches (`min_interval_seconds`, one clock for the process);
- the circuit: it opens only after `breaker_threshold` searches in a row failed on BOTH routes;
- when it opens, one supplementary Search Router query `site:bilibili.com <query>`, whose rows carry their origin and
  leave empty what a web snippet cannot give (tags, uploader id, publish time);
- a report of what happened (`report()`), for the crawler's log and its degradation marker."""

from __future__ import annotations

from .net.public_bilibili_search import Json as Json, JsonMap as JsonMap, RouterSearch as RouterSearch, API as API, ROUTER_SOURCE as ROUTER_SOURCE, DEFAULT_INTERVAL_SECONDS as DEFAULT_INTERVAL_SECONDS, DEFAULT_BREAKER_THRESHOLD as DEFAULT_BREAKER_THRESHOLD, obj as obj, SearchFailure as SearchFailure, SearchUnavailable as SearchUnavailable, SearchCircuitOpen as SearchCircuitOpen, router_rows as router_rows, PublicBilibiliSearch as PublicBilibiliSearch, search_for as search_for  # noqa: F401
