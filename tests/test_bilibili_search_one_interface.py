"""One Bilibili video search for the whole project (src/autoslice/public_bilibili_search.py), and what the crawlers do with it.

Every network answer here is a recorded or canned one (tests/fixtures/external_duplicate_check/recorded_search_*.json and
tests/bilibili_search_fakes.py); nothing reaches Bilibili or the Search Router.

Why it exists (DIAG): the timely-terms crawler's Bilibili source produced nothing in all 38 logged runs.  27 of
them met a v_voucher (HTTP 200, code 0, data holds only a voucher), and the old adapter opened its circuit on the first one
and never tried the other public route that the project already had.  The other runs searched fine and still admitted
nothing; the admission funnel now says where.  The tests below fail on the code before the change (checked on the base
commit) and pass after it."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from scripts import crawl_timely_terms, slice_monitor_crawlers as monitor
from scripts.gemini_slice_jingting import TimelyTermsValidationError, validate_timely_terms_payload
from src.autoslice import community_name_graph, crawl_degradation
from src.autoslice.bounded_http import CrawlError
from src.autoslice.community_name_crawler import _search_rows
from src.autoslice.external_duplicate_check import PublicBilibili
from src.autoslice.manual_lane.bilibili_lookup import BilibiliSearch
from src.autoslice.public_bilibili_search import (
    PublicBilibiliSearch,
    SearchCircuitOpen,
    SearchUnavailable,
    router_rows,
    search_for,
)
from src.autoslice.timely_term_crawler import (
    BilibiliCommunityAdapter,
    CommunityEntityWatch,
    CrawlResult,
    CrawlWindow,
    DEFAULT_NETWORK_REQUEST_BUDGET,
    crawl,
)
from tests.bilibili_search_fakes import NOW, VOUCHER, Clock, RouteClient, page

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/external_duplicate_check'
RECORDED_VOUCHER = json.loads((FIXTURES / 'recorded_search_voucher.json').read_text())
RECORDED_ROWS = json.loads((FIXTURES / 'recorded_search_public.json').read_text())
ROW_COUNT = len(RECORDED_ROWS['data']['result'])
WINDOW = CrawlWindow.around(NOW.date())
PRODUCTION_ENDPOINT = 'https://api.bilibili.com/x/web-interface/wbi/search/type'
KEY = 'k' * 32


def adapter(*queries: str, auto: int = 0, **settings) -> BilibiliCommunityAdapter:
    return BilibiliCommunityAdapter(
        endpoint=PRODUCTION_ENDPOINT, source_hosts=frozenset({'bilibili.com'}),
        entity_watches=(CommunityEntityWatch(queries[0], queries, (), ()),), auto_query_count=auto, **settings)


class Router:
    """A fake Search Router: records the queries it was asked and answers like the router's web results."""

    def __init__(self, answer=None):
        self.queries: list[str] = []
        self.answer = answer if answer is not None else [
            {'title': '【女大夜谈】剪辑', 'url': 'https://www.bilibili.com/video/BV1Esxd69Ezb/', 'snippet': '2026-11-04 UP主'},
            {'title': '百科条目', 'url': 'https://zh.wikipedia.org/wiki/example', 'snippet': 'not a video'},
        ]

    def __call__(self, query):
        self.queries.append(query)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


# --- the shared interface ---------------------------------------------------------------------------------------

def test_v_voucher_on_the_first_route_falls_back_and_does_not_open_the_circuit():
    client = RouteClient(wbi=[RECORDED_VOUCHER], plain=[RECORDED_ROWS])
    search = PublicBilibiliSearch(client, now=NOW, breaker_threshold=2)

    rows = search.search('女大夜谈')

    assert rows == RECORDED_ROWS['data']['result']
    assert search.circuit_open is False and search.consecutive_failures == 0
    assert search.report()['ok_via_fallback'] == 1
    assert search.search_attempts[0]['kind'] == 'verification_required'


def test_two_searches_in_a_row_failed_on_both_routes_open_the_circuit_and_then_cost_no_request():
    client = RouteClient(wbi=[VOUCHER, VOUCHER], plain=[VOUCHER, VOUCHER])
    search = PublicBilibiliSearch(client, now=NOW, breaker_threshold=2)

    with pytest.raises(SearchUnavailable) as first:
        search.search('甲')
    assert first.value.kind == 'verification_required' and first.value.risk_controlled
    assert not search.circuit_open and not first.value.circuit_opened
    with pytest.raises(SearchUnavailable) as second:
        search.search('乙')
    assert search.circuit_open and second.value.circuit_opened
    requests = len(client.urls)
    with pytest.raises(SearchCircuitOpen):
        search.search('丙')
    assert len(client.urls) == requests


def test_a_success_between_failures_resets_the_count():
    client = RouteClient(wbi=[VOUCHER, RECORDED_ROWS, VOUCHER], plain=[VOUCHER, VOUCHER])
    search = PublicBilibiliSearch(client, now=NOW, breaker_threshold=2)
    with pytest.raises(SearchUnavailable):
        search.search('甲')
    assert len(search.search('乙')) == ROW_COUNT
    with pytest.raises(SearchUnavailable):
        search.search('丙')
    assert not search.circuit_open and search.consecutive_failures == 1


def test_opening_the_circuit_makes_one_router_query_and_labels_what_it_found():
    router = Router()
    client = RouteClient(wbi=[VOUCHER, VOUCHER], plain=[VOUCHER, VOUCHER])
    search = PublicBilibiliSearch(client, now=NOW, breaker_threshold=2, router=router)
    for query in ('甲', '乙'):
        with pytest.raises(SearchUnavailable):
            search.search(query)
    with pytest.raises(SearchCircuitOpen):
        search.search('丙')

    assert router.queries == ['site:bilibili.com 乙']            # once, for the search that opened it
    report = search.report()['router_supplement']
    assert report['status'] == 'ok' and report['source'] == 'search_router:site:bilibili.com'
    (row,) = search.supplement                                    # the wikipedia hit is not a Bilibili video
    assert row['bvid'] == 'BV1Esxd69Ezb' and row['source'] == 'search_router:site:bilibili.com'
    assert (row['tag'], row['mid'], row['pubdate'], row['author']) == (None, None, None, None)  # left empty, not guessed


@pytest.mark.parametrize('router, status', [
    (None, 'router_not_wired'),
    (Router(RuntimeError('SEARCH_MCP not configured')), 'failed: RuntimeError: SEARCH_MCP not configured'),
    (Router([]), 'no_bilibili_rows'),
])
def test_a_router_that_is_missing_or_fails_is_reported_not_raised(router, status):
    client = RouteClient(wbi=[VOUCHER], plain=[VOUCHER])
    search = PublicBilibiliSearch(client, now=NOW, breaker_threshold=1, router=router)
    with pytest.raises(SearchUnavailable):
        search.search('甲')
    assert search.circuit_open and search.supplement_status == status and search.supplement == []


def test_router_rows_keep_only_bilibili_videos():
    rows = router_rows([{'title': 't', 'url': 'https://example.com/video/BV1Esxd69Ezb'},
                        {'title': 't', 'url': 'https://www.bilibili.com/read/cv123'}], 'q')
    assert rows == []


def test_searches_are_spaced_by_the_interval_on_one_clock():
    clock = Clock()
    client = RouteClient(wbi=[RECORDED_ROWS, VOUCHER, RECORDED_ROWS], plain=[RECORDED_ROWS])
    search = PublicBilibiliSearch(client, now=NOW, min_interval_seconds=10.0, clock=clock, sleep=clock.sleep)
    search.search('甲')
    search.search('乙')      # the WBI route is refused, the plain route follows: also 10 s apart
    clock.now += 4.0         # some other work took 4 s: only the rest is waited
    search.search('丙')
    assert clock.slept == [10.0, 10.0, 6.0]
    assert search.report()['paced_seconds'] == 26.0


@pytest.mark.parametrize('first, kind', [
    (OSError('HTTP Error 412: Precondition Failed'), 'rate_limited'),
    ({'code': -412}, 'rate_limited'),
    ({'code': -352}, 'verification_required'),
    (VOUCHER, 'verification_required'),
    ({'code': 0, 'data': {'seid': 1}}, 'bad_shape'),
    (OSError('connection reset'), 'network'),
])
def test_failures_are_typed_not_matched_on_message_text(first, kind):
    client = RouteClient(wbi=[first], plain=[first])
    with pytest.raises(SearchUnavailable) as caught:
        PublicBilibiliSearch(client, now=NOW).search('q')
    assert caught.value.kind == kind
    assert str(caught.value).startswith('PUBLIC_SEARCH_UNAVAILABLE: ')   # the old message prefix stays


# --- timely-terms: the 38-of-38 zero ----------------------------------------------------------------------------

def test_timely_survives_the_recorded_voucher_that_stopped_every_production_run():
    # Production answer of WBI route -> v_voucher; the plain route answers (12 rows).  Old code: CrawlError
    # "all 1 Bilibili community query attempts failed" after one request, so the source produced nothing.
    source = adapter('女大夜谈')
    client = RouteClient(wbi=[RECORDED_VOUCHER], plain=[RECORDED_ROWS], max_requests=DEFAULT_NETWORK_REQUEST_BUDGET)

    source.collect(client, WINDOW, {})

    assert source.search_report['ok'] == 1 and source.search_report['ok_via_fallback'] == 1
    assert source.degradation == ()
    assert source.funnel['rows'] == ROW_COUNT


def test_a_search_that_succeeds_can_still_admit_nothing_and_the_funnel_says_where():
    # The other 11 runs: no refusal, still 0.  Real rows (a 12-row page) carry no alias family that repeats across videos
    # and uploaders under the admission rule, so the source is empty by evidence, not by failure.
    source = adapter('女大夜谈')
    client = RouteClient(wbi=[RECORDED_ROWS], max_requests=DEFAULT_NETWORK_REQUEST_BUDGET)

    assert source.collect(client, WINDOW, {}) == []

    funnel = source.diagnostics[-1]
    assert re.fullmatch(r'admission funnel: rows=12, in_window=\d+, anchored=\d+, tag_surfaces=\d+, '
                        r'eligible_surfaces=\d+, families=0, candidates=0', funnel), funnel
    assert source.funnel['anchored'] > 0 and source.funnel['eligible_surfaces'] > 0
    assert source.degradation == ()                                   # nothing failed


def test_timely_opens_its_circuit_only_after_two_searches_failed_on_both_routes_then_asks_the_router_once():
    router = Router()
    source = adapter('甲', '乙', '丙', router=router, request_interval_seconds=0.0)
    client = RouteClient(wbi=[VOUCHER, VOUCHER], plain=[VOUCHER, VOUCHER], max_requests=DEFAULT_NETWORK_REQUEST_BUDGET)

    with pytest.raises(CrawlError, match='all 2 Bilibili community query attempts failed'):
        source.collect(client, WINDOW, {})

    assert len(client.search_urls) == 4            # two refused routes for each of two queries; the third never left
    assert router.queries == ['site:bilibili.com 乙']
    assert source.search_report['circuit_open'] is True
    assert any('circuit opened' in line for line in source.degradation)
    assert any('router supplement (search_router:site:bilibili.com) ok: 1 Bilibili row(s) BV1Esxd69Ezb' in line
               for line in source.degradation)
    assert any('deferred 1 of 3' in line for line in source.degradation)


def test_timely_spaces_its_queries_with_the_shared_clock():
    clock = Clock()
    source = adapter('甲', '乙', '丙', request_interval_seconds=10.0)
    client = RouteClient(wbi=[page([]), page([]), page([])], max_requests=DEFAULT_NETWORK_REQUEST_BUDGET)
    search_for(client, now=NOW, clock=clock, sleep=clock.sleep)

    source.collect(client, WINDOW, {})

    assert clock.slept == [10.0, 10.0]


def test_a_failed_source_is_written_into_the_snapshot_as_degraded_with_its_reason():
    class Other:
        name = 'other'

        def collect(self, client, window, existing):
            from src.autoslice.timely_term_crawler import Provenance, TermCandidate
            return [TermCandidate('Known Anime', ['Known Anime'], ['KnownAnime'], [], ['Anime'], dt.date(2026, 11, 1),
                                  dt.date(2027, 3, 1), [Provenance('https://anilist.co/anime/1', dt.date(2026, 11, 1), 'AniList')],
                                  score=10)]

    source = adapter('甲', '乙', router=Router())
    client = RouteClient(wbi=[VOUCHER, VOUCHER], plain=[VOUCHER, VOUCHER], max_requests=DEFAULT_NETWORK_REQUEST_BUDGET)

    result = crawl(client=client, window=WINDOW, generated_at=NOW, adapters=[Other(), source], max_terms=10)

    (entry,) = result.snapshot['degraded']
    assert entry['source'] == 'bilibili_community' and entry['kind'] == 'failed'
    assert 'CrawlError' in entry['reason']
    assert result.errors and result.degraded == result.snapshot['degraded']
    assert validate_timely_terms_payload(result.snapshot)['degraded'] == result.snapshot['degraded']


def test_the_snapshot_validator_checks_the_degraded_marker():
    base = {'schema_version': 'lidousha-timely-terms.v1', 'generated_at': NOW.isoformat(timespec='seconds'),
            'expires_at': (NOW + dt.timedelta(days=2)).isoformat(timespec='seconds'), 'status': 'fresh',
            'terms': [{'canonical': 'Known Anime', 'readings': ['Known Anime'], 'aliases': [], 'confusables': [],
                       'topic_entities': ['Anime'], 'active_from': '2026-11-01', 'active_until': '2027-03-01',
                       'sources': [{'url': 'https://anilist.co/anime/1', 'published_at': '2026-11-01', 'publisher': 'AniList'}]}]}
    assert 'degraded' not in validate_timely_terms_payload(base)
    good = [crawl_degradation.entry('bilibili_community', 'partial', 'partial query failure: 1 of 5')]
    assert validate_timely_terms_payload({**base, 'degraded': good})['degraded'] == good
    for bad in ([{'source': 's', 'kind': 'weird', 'reason': 'r'}], [{'source': 's', 'kind': 'failed'}], 'text',
                [good[0]] * (crawl_degradation.MAX_ENTRIES + 1)):
        with pytest.raises(TimelyTermsValidationError):
            validate_timely_terms_payload({**base, 'degraded': bad})


# --- the log line, the exit code, the monitor ---------------------------------------------------------------------

def _run_script(monkeypatch, capsys, tmp_path, *, degraded, errors):
    class Source:
        search_report = {'searches': 5, 'failed': 1}
        router = None

    monkeypatch.setattr(crawl_timely_terms, 'load_source_config', lambda _path: (None, None, None, [], Source()))
    monkeypatch.setattr(crawl_timely_terms, 'HttpCache', lambda *_a, **_k: None)
    monkeypatch.setattr(crawl_timely_terms, 'BoundedHttpClient', lambda **_k: None)
    monkeypatch.setattr(crawl_timely_terms, 'SeedSnapshotAdapter', lambda _path: None)
    monkeypatch.setattr(crawl_timely_terms, 'crawl', lambda **_k: CrawlResult(
        snapshot={'terms': []}, adapter_counts={}, errors=errors, network_requests=3, cache_hits=0, stale_cache_hits=0,
        diagnostics={}, degraded=degraded))
    code = crawl_timely_terms.main(['--dry-run', '--now', '2026-12-05T06:17:01+00:00'])
    err = capsys.readouterr().err.strip().splitlines()[-1]
    return code, json.loads(err)


@pytest.mark.parametrize('degraded, errors, code', [
    ([], {}, 0),
    ([crawl_degradation.entry('bilibili_community', 'partial', 'x')], {}, 3),
    ([crawl_degradation.entry('bilibili_community', 'failed', 'y')], {'bilibili_community': 'CrawlError: y'}, 1),
])
def test_a_partial_failure_changes_the_exit_code_and_the_log_line_carries_a_utc_stamp(
        monkeypatch, capsys, tmp_path, degraded, errors, code):
    got, summary = _run_script(monkeypatch, capsys, tmp_path, degraded=degraded, errors=errors)
    assert got == code
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', summary['ts'])
    assert summary['degraded_sources'] == [row['source'] for row in degraded]
    assert summary['bilibili_search'] == {'searches': 5, 'failed': 1}


def test_the_monitor_sees_a_degraded_unit_which_it_could_not_when_the_unit_exited_zero():
    unit = 'oci3-crawl-timely-terms.service'
    assert monitor.crawler_problems({unit: ('success', '0')}) == []
    (degraded,) = monitor.crawler_problems({unit: ('exit-code', str(crawl_degradation.EXIT_DEGRADED))})
    assert degraded['id'] == 'crawler_timely-terms_degraded' and '降级运行' in degraded['msg'] and degraded['sev'] == 'WARN'
    (failed,) = monitor.crawler_problems({unit: ('exit-code', '1')})
    assert failed['id'] == 'crawler_timely-terms_failed'


# --- one interface: every consumer calls it -----------------------------------------------------------------------

def _consumers(tmp_path, monkeypatch):
    """name -> a callable that makes one Bilibili video search the way that part of the project makes it."""
    from scripts import crawl_news_events, crawl_streamer_registry, public_archive_probe
    config = json.loads((ROOT / 'assets/lidousha/streamer_registry_sources.v1.json').read_text())
    announcements = next(row for row in config['sources'] if row['kind'] == 'virtuareal_bilibili_announcements')
    monkeypatch.setattr(crawl_news_events, 'fetch_wbi_mixin_key', lambda _client, endpoint: (KEY, True))

    class Visitor:
        def read(self, url):
            if '/x/web-interface/view' in url:
                return json.dumps({'code': 0, 'data': {}}).encode()
            return RouteClient(wbi=[RECORDED_VOUCHER], plain=[RECORDED_ROWS]).fetch(url).body

    def timely(client):
        return adapter('q')._search(client, '女大夜谈', mixin_key=KEY, signed_at=NOW)

    def community_names(client):
        return _search_rows(client, endpoint=PRODUCTION_ENDPOINT, query='女大夜谈', order='pubdate', page=1,
                            max_results=20, mixin_key=KEY, signed_at=NOW)[0]

    def name_dating(client):
        return community_name_graph.probe_videos(client, endpoint=PRODUCTION_ENDPOINT, max_results=20, query='女大夜谈',
                                                 mixin_key=KEY, now=NOW)

    def news_events(client):
        names = crawl_news_events.NameVideos(tmp_path, NOW, 3)
        names.client = client
        clock = Clock()                      # the config's 10 s spacing, on a fake clock
        search_for(client, now=NOW, clock=clock, sleep=clock.sleep)
        return names('女大夜谈')

    def streamer_registry(client):
        return crawl_streamer_registry._fetch_source_payload(client, announcements, sleep=lambda _s: None)['data']['result']

    def manual_lane(client):
        return BilibiliSearch(lambda: client).search('女大夜谈')

    def duplicate_check(client):
        return PublicBilibili(client, now=NOW).search('女大夜谈')

    def archive_probe(client):
        del client
        return public_archive_probe.probe('BV1Esxd69Ezb', ['女大夜谈'], sessions=1, visitor=Visitor)[0]['searches']

    return {fn.__name__: fn for fn in (timely, community_names, name_dating, news_events, streamer_registry, manual_lane,
                                       duplicate_check, archive_probe)}


CONSUMERS = ['timely', 'community_names', 'name_dating', 'news_events', 'streamer_registry', 'manual_lane',
             'duplicate_check', 'archive_probe']


@pytest.mark.parametrize('name', CONSUMERS)
def test_every_consumer_reads_bilibili_search_through_the_one_interface(name, tmp_path, monkeypatch):
    calls = []

    def recorded(self, query, page_no=1, **kwargs):
        calls.append((type(self).__name__, query))
        return {'result': [], 'numPages': 1, 'numResults': 0}

    monkeypatch.setattr(PublicBilibiliSearch, 'search_data', recorded)
    client = RouteClient()
    try:
        _consumers(tmp_path, monkeypatch)[name](client)
    except (ValueError, CrawlError):
        pass                                      # a canned empty page may fail that consumer's own checks
    assert calls, name
    assert client.search_urls == []               # no consumer built a search request of its own


@pytest.mark.parametrize('name', CONSUMERS)
def test_the_recorded_refusal_is_survived_by_every_consumer_unseen_ones_included(name, tmp_path, monkeypatch):
    # The abstract fix, checked on every member of the class "reads the Bilibili video search", including the ones not
    # debugged one by one (the lookup layer, the duplicate check, the archive probe, the registry).
    client = RouteClient(wbi=[RECORDED_VOUCHER], plain=[RECORDED_ROWS], max_requests=DEFAULT_NETWORK_REQUEST_BUDGET)
    rows = _consumers(tmp_path, monkeypatch)[name](client)
    assert len(rows) > 0


def test_no_second_implementation_of_the_search_url_remains():
    # One definition: only public_bilibili_search builds a search/type request.
    owners = set()
    for path in [*ROOT.glob('src/**/*.py'), *ROOT.glob('scripts/**/*.py')]:
        if 'search/type' in path.read_text(encoding='utf-8'):
            owners.add(str(path.relative_to(ROOT)))
    assert owners == {'src/autoslice/net/public_bilibili_search.py'}, owners
