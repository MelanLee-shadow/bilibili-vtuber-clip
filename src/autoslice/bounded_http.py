"""Bounded, credential-free HTTP for the project's public crawlers (moved out of timely_term_crawler so that the
manual lane can use the Bilibili search without importing the old pipeline: tests/manual_lane/import_boundary.json).

timely_term_crawler re-exports every name here; nothing about the client changed."""

from __future__ import annotations

from .net.bounded_http import BILIBILI_USER_AGENT as BILIBILI_USER_AGENT, CrawlError as CrawlError, FetchLimitError as FetchLimitError, CachedResponse as CachedResponse, HttpCache as HttpCache, WHOLE_RANGE as WHOLE_RANGE, BoundedHttpClient as BoundedHttpClient  # noqa: F401
