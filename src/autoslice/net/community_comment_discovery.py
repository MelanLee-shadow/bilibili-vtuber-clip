"""搬自旧模块 autoslice.community_comment_discovery：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/net.json)。"""

from __future__ import annotations
import json
from src.autoslice.net.bilibili_wbi import WbiProtocolError, mixin_key as bilibili_wbi_mixin_key
from src.autoslice.net.bounded_http import BILIBILI_USER_AGENT, BoundedHttpClient, CrawlError


def fetch_wbi_mixin_key(
    client: BoundedHttpClient, *, endpoint: str
) -> tuple[str, bool]:
    """Fetch Bilibili's public daily signing material; no account cookie is used."""

    response = client.fetch(
        endpoint,
        headers={"User-Agent": BILIBILI_USER_AGENT, "Referer": "https://www.bilibili.com/"},
    )
    try:
        payload = json.loads(response.body)
    except json.JSONDecodeError as exc:
        raise CrawlError("Bilibili WBI bootstrap returned invalid JSON") from exc
    try:
        return bilibili_wbi_mixin_key(payload), not response.stale
    except WbiProtocolError as exc:
        raise CrawlError(str(exc)) from exc
