"""Recorded public search challenge, alternate route and fail-closed controls."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.autoslice.external_duplicate_check import PublicBilibili, check, load_package
from src.autoslice.timely_term_crawler import CachedResponse, CrawlError
from tests.test_external_duplicate_check import NOW, ReplayClient


FIXTURES = Path(__file__).parent / 'fixtures/external_duplicate_check'
VOUCHER = json.loads((FIXTURES / 'recorded_search_voucher.json').read_text())
PUBLIC = json.loads((FIXTURES / 'recorded_search_public.json').read_text())


class SearchReplay(ReplayClient):
    def __init__(self, alternate=PUBLIC, primary=VOUCHER):
        super().__init__()
        self.primary = primary
        self.alternate = alternate

    def fetch(self, url, *, headers=None):
        if '/search/type?' not in url:
            return super().fetch(url, headers=headers)
        self.urls.append(url)
        assert set(headers) == {'User-Agent', 'Referer'}
        payload = self.primary if '/wbi/' in url else self.alternate
        if isinstance(payload, Exception):
            raise payload
        return CachedResponse(json.dumps(payload).encode(), 'application/json', NOW)


def source_package(tmp_path, terms):
    (tmp_path / 'window.srt').write_text('1\n00:00:00,500 --> 00:00:02,500\n女高夜谈穿运动服\n')
    path = tmp_path / 'package.json'
    path.write_text(json.dumps(dict(candidate_id='new-source-topic', recording_date='2026-11-04',
                                   participants=[['李豆沙']], source_intervals=[dict(recording='source.flv',
                                   start_seconds=100, end_seconds=110)], duration_seconds=10,
                                   srt='window.srt', subtitle_stage='source_preview', search_terms=terms)))
    return load_package(path)


def test_recorded_code_zero_voucher_uses_public_search_and_keeps_diagnostics():
    api = PublicBilibili(SearchReplay(), now=NOW)
    rows = api.search('李豆沙 女高夜谈')
    assert rows == PUBLIC['data']['result']
    assert rows[0]['bvid'] == 'BV1Esxd69Ezb'
    assert api.search_attempts[0]['data_fields'] == ['v_voucher']
    assert 'VERIFICATION_REQUIRED' in api.search_attempts[0]['error']
    assert api.search_attempts[1]['route'] == 'public_search_api'
    assert api.search_attempts[1]['count'] == 12


def test_ordinary_source_package_topic_reaches_same_coverage_consumer(tmp_path):
    client = SearchReplay()
    result = check(source_package(tmp_path, ['女高夜谈']), PublicBilibili(client, now=NOW))
    assert result['search_status'] == 'SUCCESS'
    assert result['searches'][-1]['query'] == '李豆沙 女高夜谈'
    assert result['videos'][0]['bvid'] == 'BV1Esxd69Ezb'
    assert result['block_upload'] is False  # Search results alone never prove full coverage.


def test_successfully_empty_bounded_search_is_none_found(tmp_path):
    client = SearchReplay(alternate={'code': 0, 'data': {'numResults': 0}})
    result = check(source_package(tmp_path, ['新的源内容主题']), PublicBilibili(client, now=NOW))
    assert result['search_status'] == 'SUCCESS'
    assert result['videos'] == []
    assert all(row['count'] == 0 and 'error' not in row for row in result['searches'])
    # The bounded search ran to the start of the broadcast day and found nobody's clip: a conclusion, not UNKNOWN.
    assert result['decision'] == 'NONE_FOUND' and not result['block_upload']
    assert result['search_window_exhausted'] is True and result['overlap']['verdict'] == 'NONE_FOUND'


@pytest.mark.parametrize('alternate', [VOUCHER, {'code': 0, 'data': {'numResults': 3}},
                                      {'code': -412, 'message': 'blocked'}, OSError('network failed')])
def test_failed_alternate_never_becomes_an_empty_success(tmp_path, alternate):
    result = check(source_package(tmp_path, []), PublicBilibili(SearchReplay(alternate), now=NOW))
    assert result['search_status'] == 'UNKNOWN'
    assert result['decision'] == 'UNKNOWN' and not result['block_upload']
    assert all('error' in row and 'count' not in row for row in result['searches'])
    assert all(len(row['attempts']) == 2 for row in result['searches'])


def test_existing_successful_wbi_path_does_not_use_alternate():
    client = SearchReplay(primary=PUBLIC)
    api = PublicBilibili(client, now=NOW)
    assert api.search('different existing query') == PUBLIC['data']['result']
    assert len(api.search_attempts) == 1
    assert not any('/x/web-interface/search/type?' in url for url in client.urls)


def test_anonymous_transport_failure_can_use_other_public_endpoint():
    api = PublicBilibili(SearchReplay(primary=OSError('HTTP 412')), now=NOW)
    assert api.search('another public query') == PUBLIC['data']['result']
    assert api.search_attempts[0]['error'] == 'HTTP 412'


def test_invalid_topic_input_remains_an_error(tmp_path):
    with pytest.raises(ValueError, match='search_terms'):
        source_package(tmp_path, 'a string is not a list')


def test_empty_count_does_not_override_verification_challenge():
    challenge = {'code': 0, 'data': {'numResults': 0, 'v_voucher': 'challenge'}}
    with pytest.raises(CrawlError, match='VERIFICATION_REQUIRED'):
        PublicBilibili(SearchReplay(challenge, challenge), now=NOW).search('query')
