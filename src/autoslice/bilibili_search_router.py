"""The Search Router side of the shared Bilibili search: the one supplementary `site:bilibili.com` query it makes when its
circuit opens (public_bilibili_search.PublicBilibiliSearch.router).

The router is the same Search Router MCP the lookup layer uses (manual_lane.work_lookup.WebLookup.web, address written once
in the profile's manual_lane.json).  It is built lazily: a crawler on a host with no router configured still runs, and the
search report then says `failed: RuntimeError ... not configured` instead of silently skipping the supplement."""

from __future__ import annotations

from collections.abc import Sequence

from src.autoslice.public_bilibili_search import Json, RouterSearch

from .net.bilibili_search_router import ROWS_ASKED as ROWS_ASKED


def router_search(lookup: object | None = None) -> RouterSearch:
    """A RouterSearch over `lookup.web` (a WebLookup; the default one is built on the first call)."""
    holder: list[object] = [] if lookup is None else [lookup]

    def search(query: str) -> Sequence[dict[str, Json]]:
        if not holder:
            from src.autoslice.manual_lane.work_lookup import WebLookup
            holder.append(WebLookup())
        found = getattr(holder[0], 'web')(query, limit=ROWS_ASKED)
        return [dict(row) for row in found]

    return search
