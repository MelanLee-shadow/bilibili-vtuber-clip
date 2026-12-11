"""搬自旧模块 autoslice.public_bilibili_search：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/net.json)。"""

from __future__ import annotations
import datetime as dt
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
import re
import time
from typing import TypeAlias, cast
import urllib.parse
import weakref
from src.autoslice.net.bilibili_wbi import signed_params
from src.autoslice.net.bounded_http import (
    BILIBILI_USER_AGENT,
    BoundedHttpClient,
    CrawlError,
    FetchLimitError,
)
from src.autoslice.net.community_comment_discovery import fetch_wbi_mixin_key


Json: TypeAlias = 'None | bool | int | float | str | list[Json] | dict[str, Json]'


JsonMap: TypeAlias = dict[str, Json]


RouterSearch: TypeAlias = Callable[[str], Sequence[Mapping[str, Json]]]


API = 'https://api.bilibili.com'


ROUTES = ('public_wbi_api', 'public_search_api')


ROUTER_SOURCE = 'search_router:site:bilibili.com'


DEFAULT_INTERVAL_SECONDS = 10.0
WINDOW_MAX_PAGES = 10


DEFAULT_BREAKER_THRESHOLD = 2


RISK_KINDS = frozenset({'verification_required', 'rate_limited'})


_RISK_CODES = {-352: 'verification_required', -412: 'rate_limited', -429: 'rate_limited'}


_HTTP_RISK = re.compile(r'\bHTTP(?: Error)? (412|429)\b')


_BVID = re.compile(r'BV[0-9A-Za-z]{10}')


def obj(value: Json, label: str) -> JsonMap:
    if not isinstance(value, dict):
        raise ValueError(f'{label}: expected object')
    return value


class SearchFailure(CrawlError):
    """A failed Bilibili read; `kind` names why, so callers never parse messages."""
    kind = 'unavailable'


class VerificationRequired(SearchFailure):
    kind = 'verification_required'


class RateLimited(SearchFailure):
    kind = 'rate_limited'


class BadShape(SearchFailure):
    kind = 'bad_shape'


class SearchUnavailable(SearchFailure):
    """Both routes failed.  `attempts` is the per-route record; `kind` is the most serious cause among them."""

    def __init__(self, attempts: Sequence[JsonMap]) -> None:
        self.attempts = [dict(attempt) for attempt in attempts]
        self.circuit_opened = False
        kinds = [str(attempt.get('kind') or 'network') for attempt in self.attempts]
        order = ('verification_required', 'rate_limited', 'bad_shape', 'budget', 'stale', 'network')
        self.kind = next((kind for kind in order if kind in kinds), 'network')
        super().__init__('PUBLIC_SEARCH_UNAVAILABLE: ' + '; '.join(str(a.get('error')) for a in self.attempts))

    @property
    def risk_controlled(self) -> bool:
        return any(a.get('kind') in RISK_KINDS for a in self.attempts)


class SearchCircuitOpen(SearchFailure):
    kind = 'circuit_open'


def classify(exc: BaseException) -> str:
    """The failure kind of one route's exception (typed ones say it themselves)."""
    if isinstance(exc, SearchFailure):
        return exc.kind
    status = getattr(exc, 'code', None)
    if status in (412, 429) or _HTTP_RISK.search(str(exc)):
        return 'rate_limited'
    if isinstance(exc, FetchLimitError):
        return 'budget'
    if str(exc) in ('STALE_RESPONSE', 'STALE_WBI_BOOTSTRAP'):
        return 'stale'
    return 'bad_shape' if isinstance(exc, ValueError) else 'network'


def router_rows(found: Sequence[Mapping[str, Json]], query: str) -> list[JsonMap]:
    """Search Router rows for `site:bilibili.com <query>` as search-shaped rows.  Only bilibili video links count; what a
    web snippet does not carry (tag, mid, pubdate, author) stays None, never guessed."""
    rows: list[JsonMap] = []
    for item in found:
        url = str(item.get('url') or '')
        host = (urllib.parse.urlsplit(url).hostname or '').lower()
        match = _BVID.search(url)
        if not match or not (host == 'bilibili.com' or host.endswith('.bilibili.com')):
            continue
        rows.append({
            'bvid': match.group(0), 'arcurl': url, 'title': str(item.get('title') or ''),
            'description': str(item.get('snippet') or ''), 'tag': None, 'mid': None, 'pubdate': None, 'author': None,
            'source': ROUTER_SOURCE, 'source_query': 'site:bilibili.com ' + query,
        })
    return rows


class PublicBilibiliSearch:
    """The anonymous public Bilibili reads of the project: signed GET, and the video search with its fallback route.
    external_duplicate_check.PublicBilibili adds the per-video reads.  One implementation of the search: the manual
    lane's lookup layer (manual_lane/bilibili_lookup), the duplicate check and the crawlers call this one.

    `min_interval_seconds` spaces the search requests; `breaker_threshold` (None = never) opens the circuit after that
    many consecutive searches failed on both routes; `router` supplies the one supplementary web query made when it opens."""

    def __init__(self, client: BoundedHttpClient, *, now: dt.datetime, evidence_dir: Path | None = None,
                 min_interval_seconds: float = 0.0, breaker_threshold: int | None = None,
                 router: RouterSearch | None = None, mixin: str = '',
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        self.client = client
        self.now = now
        self.evidence_dir = evidence_dir
        self.mixin = mixin
        self.min_interval_seconds = min_interval_seconds
        self.breaker_threshold = breaker_threshold
        self.router = router
        self.clock, self.sleep = clock, sleep
        self.search_attempts: list[Json] = []
        self.last_fresh = True
        self.stats: Counter[str] = Counter()
        self.paced_seconds = 0.0
        self.consecutive_failures = 0
        self.circuit_open = False
        self.circuit_reason = ''
        self.supplement: list[JsonMap] = []
        self.supplement_status = 'not_triggered'
        self._last_request: float | None = None

    def get(self, url: str, *, allow_stale: bool = False) -> JsonMap:
        response = self.client.fetch(url, headers={'User-Agent': BILIBILI_USER_AGENT, 'Referer': 'https://www.bilibili.com/'})
        if response.stale:
            if not allow_stale:
                raise CrawlError('STALE_RESPONSE')
            self.last_fresh = False
        if self.evidence_dir is not None:
            self.evidence_dir.mkdir(parents=True, exist_ok=True)
            name = hashlib.sha256(url.encode()).hexdigest()
            (self.evidence_dir / f'{name}.json').write_text(json.dumps({
                'url': url, 'fetched_at': response.fetched_at.isoformat(),
                'body': response.body.decode('utf-8'), 'content_type': response.content_type,
            }, ensure_ascii=False), encoding='utf-8')
        data = obj(cast(Json, json.loads(response.body)), 'response')
        if 'code' in data and data['code'] != 0:
            code = data['code']
            kind = _RISK_CODES.get(code) if isinstance(code, int) else None
            raise {'verification_required': VerificationRequired, 'rate_limited': RateLimited}.get(
                kind, CrawlError)(f'BILIBILI_CODE_{code}')
        return data

    def ensure_mixin(self, *, allow_stale: bool = False) -> str:
        """The WBI signing key, fetched once (a request of its own, counted by the client before any search)."""
        if not self.mixin:
            self.mixin, fresh = fetch_wbi_mixin_key(self.client, endpoint=API + '/x/web-interface/nav')
            if not fresh and not allow_stale:
                self.mixin = ''
                raise CrawlError('STALE_WBI_BOOTSTRAP')
        return self.mixin

    def signed_get(self, endpoint: str, params: JsonMap, *, allow_stale: bool = False) -> JsonMap:
        self.ensure_mixin(allow_stale=allow_stale)
        return self.get(API + endpoint + '?' + urllib.parse.urlencode(signed_params(params, mixin_key=self.mixin, signed_at=self.now)),
                        allow_stale=allow_stale)

    def _pace(self) -> None:
        if self.min_interval_seconds > 0 and self._last_request is not None:
            wait = self.min_interval_seconds - (self.clock() - self._last_request)
            if wait > 0:
                self.paced_seconds += wait
                self.sleep(wait)

    def _read_route(self, route: str, params: JsonMap, attempt: JsonMap, allow_stale: bool,
                    require_result_list: bool) -> JsonMap:
        payload = (self.signed_get('/x/web-interface/wbi/search/type', params, allow_stale=allow_stale)
                   if route == 'public_wbi_api' else self.get(
                       API + '/x/web-interface/search/type?' + urllib.parse.urlencode(params), allow_stale=allow_stale))
        data = obj(payload.get('data'), 'search data')
        attempt.update({'code': payload.get('code'), 'data_fields': sorted(data)})
        # The WBI endpoint can return code=0 with only data.v_voucher.
        # Use the other public search endpoint, never solve a challenge or login.
        if data.get('v_voucher'):
            raise VerificationRequired('BILIBILI_SEARCH_VERIFICATION_REQUIRED: data.v_voucher')
        rows = data.get('result')
        # numResults 0 without a list is an empty answer for the duplicate check; a crawler that dates names asks for
        # require_result_list, because Bilibili also answers a throttled search that way (seen for a name with 43 videos).
        if rows is None and data.get('numResults') == 0 and not require_result_list:
            rows = []
        if not isinstance(rows, list):
            raise BadShape('invalid search results')
        result = [obj(row, 'search row') for row in rows]
        attempt['count'] = len(result)
        return {**data, 'result': cast(Json, result)}

    def search_data(self, query: str, page: int = 1, *, order: str = 'pubdate', page_size: int = 20,
                    allow_stale: bool = False, require_result_list: bool = False) -> JsonMap:
        """One search page as Bilibili's `data` object (`result` rows, `numPages`, `numResults`).  Raises
        SearchCircuitOpen without a request once the circuit is open, SearchUnavailable when both routes failed.
        `require_result_list`: an answer without a result list is a failed route, not an empty page."""
        if self.circuit_open:
            raise SearchCircuitOpen('PUBLIC_SEARCH_CIRCUIT_OPEN: ' + self.circuit_reason)
        params: JsonMap = {
            'search_type': 'video', 'keyword': query, 'page': page, 'page_size': page_size,
            'order': order, 'platform': 'pc', 'web_location': 1430654,
        }
        self.search_attempts = []
        self.last_fresh = True
        self.stats['searches'] += 1
        for route in ROUTES:
            attempt: JsonMap = {'route': route}
            self.search_attempts.append(attempt)
            self._pace()
            try:
                data = self._read_route(route, params, attempt, allow_stale, require_result_list)
            except (OSError, ValueError, CrawlError) as exc:
                attempt['error'], attempt['kind'] = str(exc), classify(exc)
                self.stats['route_failed:' + str(attempt['kind'])] += 1
            else:
                self.consecutive_failures = 0
                self.stats['ok'] += 1
                if route != ROUTES[0]:
                    self.stats['ok_via_fallback'] += 1
                return data
            finally:
                self._last_request = self.clock()
        failure = SearchUnavailable([obj(a, 'search attempt') for a in self.search_attempts])
        self.stats['failed'] += 1
        self.consecutive_failures += 1
        if self.breaker_threshold is not None and self.consecutive_failures >= self.breaker_threshold:
            self.circuit_open = True
            self.circuit_reason = f'{self.consecutive_failures} searches in a row failed on both routes ({failure.kind}); last: {query}'
            self._supplement(query)
            failure.circuit_opened = True
        raise failure

    def search(self, query: str, page: int = 1, *, order: str = 'pubdate', page_size: int = 20,
               allow_stale: bool = False, require_result_list: bool = False) -> list[JsonMap]:
        result = self.search_data(query, page, order=order, page_size=page_size, allow_stale=allow_stale,
                                  require_result_list=require_result_list)['result']
        return cast('list[JsonMap]', result)

    def search_window(self, query: str, *, since: float, page_size: int = 20, max_pages: int = WINDOW_MAX_PAGES,
                      allow_stale: bool = False) -> tuple[list[JsonMap], bool]:
        """Every row `query` finds that was published at or after `since` (epoch seconds), newest first: pages through the
        results until one reaches back before `since` or the search has no more.  A lookup whose filter is a time window
        must read the window, not the first relevance page (礼墨's 11-23 recording sat at place 21 of 「礼墨 录播」 on 12-11).
        Returns (rows, covered); covered is False when `max_pages` ran out with the window still open: the caller says so."""
        found: dict[str, JsonMap] = {}
        covered = False
        for page in range(1, max_pages + 1):
            data = self.search_data(query, page, order='pubdate', page_size=page_size, allow_stale=allow_stale)
            rows = cast('list[JsonMap]', data['result'])
            for row in rows:
                found.setdefault(str(row.get('bvid') or id(row)), row)
            dated = [float(row['pubdate']) for row in rows if isinstance(row.get('pubdate'), (int, float)) and row['pubdate']]
            covered = len(rows) < page_size or bool(dated and min(dated) < since) or page >= int(data.get('numPages') or 0) > 0
            if covered:
                break
        return [r for r in found.values() if not isinstance(r.get('pubdate'), (int, float)) or r['pubdate'] >= since], covered

    def _supplement(self, query: str) -> None:
        """The one Search Router query `site:bilibili.com <query>` made when the circuit opens."""
        if self.router is None:
            self.supplement_status = 'router_not_wired'
            return
        try:
            self.supplement = router_rows(self.router('site:bilibili.com ' + query), query)
        except Exception as exc:  # noqa: BLE001 - the router is an extra source; its failure is reported, not raised
            self.supplement_status = f'failed: {type(exc).__name__}: {str(exc)[:160]}'
            return
        self.supplement_status = 'ok' if self.supplement else 'no_bilibili_rows'

    def report(self) -> JsonMap:
        """What this search object did, for the crawler's log and degradation marker."""
        return {
            'searches': self.stats['searches'], 'ok': self.stats['ok'], 'ok_via_fallback': self.stats['ok_via_fallback'],
            'failed': self.stats['failed'], 'paced_seconds': round(self.paced_seconds, 1),
            'route_failures': {key.split(':', 1)[1]: count for key, count in sorted(self.stats.items())
                               if key.startswith('route_failed:')},
            'circuit_open': self.circuit_open, 'circuit_reason': self.circuit_reason,
            'router_supplement': {'status': self.supplement_status, 'source': ROUTER_SOURCE,
                                  'rows': cast(Json, self.supplement[:5])},
        }


_BY_CLIENT: weakref.WeakKeyDictionary[object, PublicBilibiliSearch] = weakref.WeakKeyDictionary()


def search_for(client: BoundedHttpClient, *, now: dt.datetime, mixin: str = '', **settings: object) -> PublicBilibiliSearch:
    """The one search object of this client: its spacing clock, circuit and report are the process's, whichever
    crawler function asks.  `settings` (min_interval_seconds, breaker_threshold, router, clock, sleep) update it when given."""
    found = _BY_CLIENT.get(client)
    if found is None:
        found = _BY_CLIENT[client] = PublicBilibiliSearch(client, now=now, mixin=mixin)
    found.now = now
    if mixin and not found.mixin:
        found.mixin = mixin
    for name, value in settings.items():
        if name not in ('min_interval_seconds', 'breaker_threshold', 'router', 'clock', 'sleep'):
            raise TypeError(f'unknown search setting: {name}')
        setattr(found, name, value)
    return found
