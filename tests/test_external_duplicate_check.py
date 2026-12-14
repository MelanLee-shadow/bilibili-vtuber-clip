"""Offline response replay and conservative blocking/extra-interval controls."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

import pytest

from src.autoslice.external_duplicate_check import (
    Cue, Package, PublicAudioASR, PublicBilibili, check, compare, duration_evidence, load_package, queries, same_session,
)
from src.autoslice.timely_term_crawler import BoundedHttpClient, CachedResponse, CrawlError


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / 'fixtures/external_duplicate_check'
NOW = dt.datetime(2026, 10, 25, tzinfo=dt.timezone.utc)
OWN = (Cue(.5, 2.5, '今天来聊契约恋爱'), Cue(3.5, 5.5, '我觉得这个故事很好看'), Cue(6.5, 8.5, '最后再补充一句话'))


def fixture():
    return json.loads((FIXTURES / 'protocol_cases.json').read_text())


def package(**changes):
    fields = dict(candidate_id='fixture', recording_date=dt.date(2026, 10, 24),
                  participants=(('示例主播',), ('嘉宾Guest', '嘉宾', 'Guest')),
                  source_intervals=({'recording': 'example.mp4', 'start_seconds': 100, 'end_seconds': 109},),
                  duration_seconds=9, cues=OWN, subtitle_sha256='0'*64,
                  subtitle_stage='final', own_uploader_mids=(99999,))
    fields.update(changes)
    return Package(**fields)


class ReplayClient:
    def __init__(self, payload=None, *, fail_search=False):
        self.payload = payload or fixture()
        self.urls = []
        self.fail_search = fail_search

    def fetch(self, url, *, headers=None):
        self.urls.append(url)
        assert headers is not None and set(headers) == {'User-Agent', 'Referer'}
        assert 'Cookie' not in headers and 'Authorization' not in headers
        if '/nav' in url:
            payload = self.payload['nav']
        elif '/search/type' in url:
            if self.fail_search:
                raise OSError('network unavailable')
            payload = self.payload['search']
        elif '/view?' in url:
            payload = self.payload['view']
            if self.payload.get('recorded_replay') and parse_qs(urlsplit(url).query)['bvid'][0] != payload['data']['bvid']:
                raise OSError('HTTP Error 412: Precondition Failed (recorded transport failure)')
        elif '/player/wbi/v2?' in url:
            payload = self.payload['player']
        elif url == 'https://aisubtitle.hdslb.com/bfs/subtitle/fixture.json':
            payload = self.payload['subtitle']
        else:
            raise AssertionError(f'unexpected URL {url}')
        return CachedResponse(json.dumps(payload).encode(), 'application/json', NOW)


def run(payload=None, **changes):
    client = ReplayClient(payload)
    return check(package(**changes), PublicBilibili(client, now=NOW)), client


def test_full_duplicate_single_external_clip_and_signed_credential_free_requests():
    result, client = run()
    assert result['decision'] == 'FULL_DUPLICATE'
    assert result['block_upload'] is True
    part = result['videos'][0]['parts'][0]
    assert part['coverage_ratio'] == 1
    assert part['extra_seconds'] == 0
    for url in client.urls:
        if '/wbi/' in url:
            assert {'w_rid', 'wts'} <= set(parse_qs(urlsplit(url).query))
    assert not any('playurl' in url for url in client.urls)


@pytest.mark.parametrize('duration,expected', [(10, 'FULL_DUPLICATE'), (20, 'FULL_DUPLICATE')])
def test_external_interval_equal_or_longer(duration, expected):
    data = fixture()
    data['view']['data']['pages'][0]['duration'] = duration
    assert run(data)[0]['decision'] == expected


def test_shorter_external_interval_reports_extra_sentence_and_seconds():
    data = fixture()
    data['subtitle']['body'] = data['subtitle']['body'][:2]
    data['view']['data']['pages'][0]['duration'] = 7
    result, _ = run(data)
    assert result['decision'] == 'HAS_EXTRA'
    assert result['block_upload'] is False
    part = result['videos'][0]['parts'][0]
    assert part['extra_seconds'] == 3
    assert part['extra_sentences'][0]['text'] == OWN[-1].text
    assert part['covered_sentences'] == 2


def test_extra_silent_seconds_are_not_hidden_by_identical_subtitles():
    result, _ = run(duration_seconds=12)
    assert result['decision'] == 'HAS_EXTRA'
    assert result['videos'][0]['parts'][0]['extra_seconds'] == 3


@pytest.mark.parametrize('kind', ['no_subtitles', 'search_failed', 'unmatched', 'wrong_session', 'missing_own_mid'])
def test_unknown_never_blocks(kind):
    data = fixture()
    changes = {}
    if kind == 'no_subtitles':
        data['player']['data']['subtitle']['subtitles'] = []
    elif kind == 'search_failed':
        data['search'] = {'code': -412, 'data': {}}
    elif kind == 'unmatched':
        data['subtitle']['body'][0]['content'] = '完全不同的话题内容'
    elif kind == 'wrong_session':
        data['view']['data']['desc'] = ''
        data['view']['data']['title'] = '2026-10-23 示例主播 嘉宾Guest'
    else:
        changes['own_uploader_mids'] = ()
    result, _ = run(data, **changes)
    assert result['decision'] == 'UNKNOWN'
    assert result['block_upload'] is False


def test_recorded_live_search_and_missing_public_subtitle_replay():
    recorded = json.loads((FIXTURES / 'recorded_public.json').read_text())
    data = fixture()
    data.update(recorded['responses'])
    data['recorded_replay'] = True
    result, _ = run(data, participants=(('李豆沙',), ('雾深Girimi', '雾深', 'Girimi')))
    assert result['decision'] == 'UNKNOWN'
    assert result['block_upload'] is False
    assert {v['bvid'] for v in result['videos']} == {'BV1AGHM6XEUy', 'BV14KHM6oE5E'}
    assert any('PUBLIC_SUBTITLE_UNAVAILABLE' in str(v) for v in result['videos'])
    assert any('412' in str(v) for v in result['videos'])


def test_mismatched_video_identity_cannot_block():
    data = fixture()
    data['view']['data']['bvid'] = 'BV1000000002'
    result, _ = run(data)
    assert result['decision'] == 'UNKNOWN'
    assert 'VIDEO_RESPONSE_IDENTITY_MISMATCH' in str(result)


def test_search_variants_and_guest_aliases_do_not_mutate_dialogue():
    value = package(participants=(('李豆沙',), ('雾深Girimi', '雾深', 'Girimi')))
    assert '李豆沙 雾深' in queries(value)
    assert '李豆沙 Girimi' in queries(value)
    for alias in ('雾深Girimi', '雾深', 'Girimi'):
        assert same_session(value, {'title': f'2026-10-24 李豆沙 x {alias}', 'pubdate': NOW.timestamp()})
    assert not same_session(value, {'title': '2026-10-23 李豆沙 雾深', 'pubdate': NOW.timestamp()})
    assert not same_session(value, {'title': '李豆沙 雾深', 'pubdate': NOW.timestamp()})


def test_same_day_upload_alone_and_conflicting_explicit_date_do_not_prove_same_session():
    value = package()
    assert not same_session(value, {'title': '示例主播 嘉宾Guest', 'pubdate': NOW.timestamp()})
    assert not same_session(value, {'title': '2025-10-24 示例主播 嘉宾Guest', 'pubdate': NOW.timestamp()})


def test_old_and_own_uploads_are_excluded():
    data = fixture()
    data['view']['data']['owner']['mid'] = 99999
    result, _ = run(data)
    assert result['decision'] == 'NONE_FOUND'        # only our own upload: no one else's clip
    assert result['videos'][0]['excluded'] is True
    data['search']['data']['result'][0]['pubdate'] = 1
    assert run(data)[0]['videos'] == []


def test_preview_cannot_block_even_when_subtitles_are_identical():
    result, _ = run(subtitle_stage='source_preview')
    assert result['decision'] == 'FULL_DUPLICATE'
    assert result['block_upload'] is False


def test_different_caption_segmentation_is_supported():
    external = [Cue(1.5, 6.5, OWN[0].text + '，' + OWN[1].text), Cue(7.5, 9.5, OWN[2].text)]
    assert compare(OWN, 9, external, 10).decision == 'FULL_DUPLICATE'


def test_repeated_generic_sentences_or_reused_occurrences_cannot_block():
    own = (Cue(0, 1, '好的'), Cue(2, 3, '好的'))
    external = [Cue(0, 1, '好的')]
    assert compare(own, 3, external, 3).decision == 'UNKNOWN'
    external = [Cue(1.5, 9.5, ''.join(c.text for c in OWN)), Cue(11.5, 19.5, ''.join(c.text for c in OWN))]
    assert compare(OWN, 9, external, 20).reason == 'AMBIGUOUS_REPEATED_DIALOGUE'


def test_speed_changes_or_timing_uncertainty_cannot_block():
    data = fixture()
    data['subtitle']['body'][-1]['to'] += .01
    assert run(data)[0]['decision'] == 'UNKNOWN'
    data['subtitle']['body'][-1]['to'] += .8
    assert run(data)[0]['decision'] == 'UNKNOWN'


def test_short_caption_timing_also_participates_in_complete_proof():
    own = (OWN[0], Cue(3, 3.3, '嗯'), OWN[1], OWN[2])
    external = [Cue(c.start + 1, c.end + 1, c.text) for c in own]
    external[1] = Cue(4.1, 4.4, '嗯')
    assert compare(own, 9, external, 10).decision == 'UNKNOWN'


def test_missing_caption_within_external_interval_is_not_extra_video_proof():
    data = fixture()
    data['subtitle']['body'][1]['content'] = '我觉得这个故事好看'
    assert run(data)[0]['decision'] == 'UNKNOWN'


def test_two_external_tracks_cannot_be_unioned_to_make_full_duplicate():
    data = fixture()
    data['view']['data']['pages'] *= 2
    data['subtitle']['body'] = data['subtitle']['body'][:2]
    assert run(data)[0]['decision'] == 'UNKNOWN'


def test_search_failure_retains_unknown_even_if_some_extra_is_proven():
    data = fixture()
    data['subtitle']['body'] = data['subtitle']['body'][:2]
    data['view']['data']['pages'][0]['duration'] = 7
    client = ReplayClient(data)
    api = PublicBilibili(client, now=NOW)
    original = api.search
    def partial(query, page=1):
        if '20261024' in query:
            raise OSError('one query failed')
        return original(query, page)
    api.search = partial
    result = check(package(), api)
    assert result['decision'] == 'UNKNOWN'
    assert result['videos'][0]['decision'] == 'HAS_EXTRA'


def test_no_network_on_transport_error_and_no_inferred_nonduplication():
    result = check(package(), PublicBilibili(ReplayClient(fail_search=True), now=NOW))
    assert result['decision'] == 'UNKNOWN'
    assert all('error' in query for query in result['searches'])


def test_foreign_subtitle_url_is_refused():
    data = fixture()
    data['player']['data']['subtitle']['subtitles'][0]['subtitle_url'] = 'https://example.com/track.json'
    result, client = run(data)
    assert result['decision'] == 'UNKNOWN'
    assert not any('example.com' in url for url in client.urls)
    assert 'UNSAFE_SUBTITLE_URL' in str(result)


def test_video_media_url_cannot_be_downloaded_as_a_subtitle():
    data = fixture()
    data['player']['data']['subtitle']['subtitles'][0]['subtitle_url'] = 'https://aisubtitle.hdslb.com/video.m4s'
    result, client = run(data)
    assert 'UNSAFE_SUBTITLE_URL' in str(result)
    assert not any(url.endswith('.m4s') for url in client.urls)


def test_real_empty_search_response_is_not_reported_as_a_transport_failure():
    data = fixture()
    data['search'] = {'code': 0, 'data': {'numResults': 0, 'numPages': 0}}
    result, _ = run(data)
    assert result['decision'] == 'NONE_FOUND' and result['overlap']['verdict'] == 'NONE_FOUND'
    assert all(query['count'] == 0 and 'error' not in query for query in result['searches'])


def test_package_input_and_srt_binding(tmp_path):
    srt = '\n\n'.join(f'{i}\n00:00:0{c.start:.3f}'.replace('.', ',') + ' --> ' + f'00:00:0{c.end:.3f}'.replace('.', ',') + f'\n{c.text}' for i, c in enumerate(OWN, 1))
    (tmp_path / 'final.srt').write_text(srt)
    data = {'candidate_id': 'example', 'recording_date': '2026-10-24', 'participants': [['示例主播'], ['嘉宾Guest', 'Guest']],
            'source_intervals': [{'recording': 'example.mp4', 'start_seconds': 100, 'end_seconds': 109}],
            'duration_seconds': 9, 'srt': 'final.srt', 'own_uploader_mids': [99999]}
    path = tmp_path / 'package.json'
    path.write_text(json.dumps(data))
    value = load_package(path)
    assert value.cues == OWN
    assert len(value.subtitle_sha256) == 64
    data['duration_seconds'] = 1
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='beyond'):
        load_package(path)


def test_cli_help_runs_without_credentials():
    result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/check_external_duplicate_clips.py'), '--help'], text=True, capture_output=True)
    assert result.returncode == 0
    assert '--package' in result.stdout


def test_generic_checker_and_fixtures_have_export_classification():
    from scripts.export_oss_snapshot import classify
    assert classify('src/autoslice/external_duplicate_check.py') == 'keep'
    assert classify('scripts/check_external_duplicate_clips.py') == 'keep'
    assert classify('tests/fixtures/external_duplicate_check/recorded_public.json') == 'keep'


@pytest.mark.parametrize('own,proven', [(17.999, False), (18, False), (18.002, True)])
def test_duration_speed_cap_and_margin_boundary(own, proven):
    evidence = duration_evidence(own, 10)
    assert evidence['proves_extra'] is proven
    assert evidence['external_capacity_seconds'] == 18
    result, _ = run(duration_seconds=own)
    if proven:
        assert result['decision'] == 'HAS_EXTRA'
        assert result['videos'][0]['reason'] == 'DURATION_LOWER_BOUND'


@pytest.mark.parametrize('duration', [0, -1, float('nan'), float('inf')])
def test_invalid_duration_is_not_extra_proof(duration):
    with pytest.raises(ValueError):
        duration_evidence(20, duration)


def test_search_duration_can_prove_extra_when_view_returns_412():
    api = PublicBilibili(ReplayClient(), now=NOW)
    api.view = lambda _bvid: (_ for _ in ()).throw(OSError('HTTP 412'))
    result = check(package(duration_seconds=19), api)
    assert result['decision'] == 'HAS_EXTRA'
    assert result['videos'][0]['duration_source'] == 'public_search'
    assert '412' in result['videos'][0]['metadata_error']


@pytest.mark.parametrize('decision', ['FULL_DUPLICATE', 'HAS_EXTRA', 'UNKNOWN'])
def test_missing_subtitle_audio_fallback_uses_same_comparator(decision):
    data = fixture()
    data['player']['data']['subtitle']['subtitles'] = []
    cues = [Cue(c.start + 1, c.end + 1, c.text) for c in OWN]
    if decision == 'HAS_EXTRA':
        data['view']['data']['pages'][0]['duration'] = 7
        cues = cues[:2]
    elif decision == 'UNKNOWN':
        cues = [Cue(1, 2, '不相关的内容')]
    class Audio:
        def transcribe(self, api, bvid, cid):
            return cues, {'status': 'TRANSCRIBED', 'provider': 'bcut', 'temporary_audio_deleted': True}
    result = check(package(), PublicBilibili(ReplayClient(data), now=NOW), audio_asr=Audio())
    assert result['decision'] == decision
    assert result['block_upload'] is (decision == 'FULL_DUPLICATE')
    part = result['videos'][0]['parts'][0]
    assert part['transcript_source'] == 'free_audio_asr'
    assert part['audio_receipt']['provider'] == 'bcut'


@pytest.mark.parametrize('reason', ['ASR failed', 'audio unavailable', 'HTTP 412'])
def test_audio_failure_keeps_unknown_and_reason(reason):
    data = fixture()
    data['player']['data']['subtitle']['subtitles'] = []
    class Audio:
        def transcribe(self, api, bvid, cid):
            return [], {'status': 'UNKNOWN', 'reason': reason, 'temporary_audio_deleted': True}
    result = check(package(), PublicBilibili(ReplayClient(data), now=NOW), audio_asr=Audio())
    assert result['decision'] == 'UNKNOWN'
    assert result['block_upload'] is False
    assert reason in result['videos'][0]['parts'][0]['reason']


@pytest.mark.parametrize('host', ['evil.example', 'bilivideo.com.evil.example', ''])
def test_audio_url_rejects_foreign_hosts(host):
    api = PublicBilibili(ReplayClient(), now=NOW)
    api.signed_get = lambda *a: {'data': {'dash': {'audio': [{'baseUrl': f'https://{host}/audio.m4s'}]}}}
    with pytest.raises(CrawlError, match='UNSAFE_PUBLIC_AUDIO_URL'):
        api.audio_url('BV1000000001', 98765)


def test_audio_url_selects_only_low_bandwidth_audio_not_video_or_muxed():
    api = PublicBilibili(ReplayClient(), now=NOW)
    api.signed_get = lambda *a: {'data': {'dash': {
        'audio': [{'baseUrl': 'https://a.bilivideo.com/audio.m4s', 'bandwidth': 64},
                  {'baseUrl': 'https://a.bilivideo.com/high.m4s', 'bandwidth': 128}],
        'video': [{'baseUrl': 'https://a.bilivideo.com/video.m4s'}]},
        'durl': [{'url': 'https://a.bilivideo.com/muxed.mp4'}]}}
    assert api.audio_url('BV1000000001', 98765) == 'https://a.bilivideo.com/audio.m4s'


def test_public_audio_alternate_on_allowed_cdn_is_selected_without_expanding_hosts():
    api = PublicBilibili(ReplayClient(), now=NOW)
    api.signed_get = lambda *a: {'data': {'dash': {'audio': [{
        'baseUrl': 'https://upos-hz-mirrorakam.akamaized.net/audio.m4s',
        'backupUrl': ['https://upos-sz-mirrorcosov.bilivideo.com/audio.m4s']}]}}}
    assert api.audio_url('BV1000000001', 98765) == 'https://upos-sz-mirrorcosov.bilivideo.com/audio.m4s'


@pytest.mark.parametrize('fail_at', ['success', 'download', 'transcribe', 'convert'])
def test_actual_audio_adapter_receipt_cleanup_and_cache(tmp_path, monkeypatch, fail_at):
    import scripts.free_asr_client as free_asr
    import src.autoslice.external_duplicate_check as module
    api = PublicBilibili(ReplayClient(), now=NOW)
    api.audio_url = lambda *a: 'https://a.bilivideo.com/audio.m4s'
    def fetch(*a, **kw):
        if fail_at == 'download':
            raise OSError('HTTP 412')
        return CachedResponse(b'audio-bytes', 'audio/mp4', NOW)
    monkeypatch.setattr(module.BoundedHttpClient, 'fetch', fetch)
    def convert(*a, **kw):
        if fail_at == 'convert':
            raise subprocess.CalledProcessError(1, 'ffmpeg')
        return subprocess.CompletedProcess([], 0, stdout=b'mp3-bytes')
    monkeypatch.setattr(module.subprocess, 'run', convert)
    providers = []
    def transcribe(sound, provider, **kw):
        providers.append(provider)
        assert sound == b'mp3-bytes'
        if fail_at == 'transcribe':
            raise free_asr.AsrError('recognition failed')
        return {'provider': 'bcut', 'utterances': [
            {'start_time': 1000, 'end_time': 2000, 'transcript': '示例转写'}]}
    monkeypatch.setattr(free_asr, 'transcribe', transcribe)
    adapter = PublicAudioASR(work_dir=tmp_path / 'temporary', evidence_dir=tmp_path / 'evidence')
    cues, receipt = adapter.transcribe(api, 'BV1000000001', 98765)
    assert receipt['temporary_audio_deleted'] is True
    assert not list((tmp_path / 'temporary').glob('*'))
    assert (tmp_path / 'evidence/BV1000000001-98765.json').exists()
    if fail_at == 'success':
        assert cues == [Cue(1, 2, '示例转写')]
        assert receipt['size_bytes'] == len(b'audio-bytes')
        assert len(receipt['sha256']) == 64
        assert providers == ['auto']
        assert adapter.transcribe(api, 'BV1000000001', 98765) == (cues, receipt)
        assert providers == ['auto']
    else:
        assert not cues and receipt['status'] == 'UNKNOWN'
        assert 'AUDIO_ASR_FAILED' in receipt['reason']


def test_real_bounded_audio_transport_accepts_referer_and_sends_no_credentials(tmp_path, monkeypatch):
    from email.message import Message
    import io
    import urllib.request
    import scripts.free_asr_client as free_asr
    import src.autoslice.external_duplicate_check as module
    api = PublicBilibili(ReplayClient(), now=NOW)
    api.audio_url = lambda *a: 'https://a.bilivideo.com/audio.m4s'
    class Response(io.BytesIO):
        headers = Message()
    Response.headers['Content-Type'] = 'audio/mp4'
    def open_response(self, request, **kwargs):
        assert request.get_header('Referer') == 'https://www.bilibili.com/video/BV1000000001/'
        assert not request.has_header('Cookie') and not request.has_header('Authorization')
        return Response(b'audio')
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', open_response)
    monkeypatch.setattr(module.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess([], 0, stdout=b'mp3'))
    def fail(*a, **kw):
        raise free_asr.AsrError('deliberate ASR failure after download')
    monkeypatch.setattr(free_asr, 'transcribe', fail)
    cues, receipt = PublicAudioASR(work_dir=tmp_path).transcribe(api, 'BV1000000001', 98765)
    assert not cues
    assert receipt['size_bytes'] == 5
    assert 'deliberate ASR failure' in receipt['reason']
    assert receipt['temporary_audio_deleted'] is True


class PagedApi:
    """Search answers by query and page (newest first, 20 a page as Bilibili does); every video's details say so."""

    def __init__(self, pages):
        self.pages, self.asked, self.now, self.search_attempts = pages, [], NOW, []

    def search(self, query, page=1):
        self.asked.append((query, page))
        return self.pages.get((query, page), [])

    def view(self, bvid):
        raise OSError('details not needed here')

    def pages_of(self, bvid):
        raise OSError('not needed')


def _row(bvid, title, minutes_after, duration='1:00'):
    start = dt.datetime(2026, 10, 24, 4, tzinfo=dt.timezone(dt.timedelta(hours=8))).timestamp()
    return {'bvid': bvid, 'title': title, 'pubdate': start + minutes_after * 60, 'author': 'x', 'mid': 1, 'duration': duration}


def test_the_hosts_bare_name_is_asked_first_and_paged_while_the_broadcast_day_lasts():
    """U432 (花礼 11-18): other people's clips of a stream rarely carry its date; the dated queries found none of seven."""
    value = package(participants=(('示例主播',),))
    assert queries(value)[0] == '示例主播'
    full = [_row(f'BV1{n:09d}', f'【示例主播】第{n}条', 600 - n) for n in range(20)]
    second = [_row(f'BV2{n:09d}', f'示例主播 第{n}条', 300 - n) for n in range(20)]
    third = [_row('BV3000000001', '示例主播 更早', -10)]          # before the broadcast day began: paging stops
    api = PagedApi({('示例主播', 1): full, ('示例主播', 2): second, ('示例主播', 3): third})
    result = check(value, api, max_videos=50)
    assert [a for a in api.asked if a[0] == '示例主播'] == [('示例主播', 1), ('示例主播', 2), ('示例主播', 3)]
    assert result['discovered_videos'] == 40


def test_search_rows_that_do_not_name_the_host_are_left_out():
    value = package(participants=(('花礼',),))
    rows = [_row('BV1000000011', '20261024朱一龙工作室：硕果累累', 5), _row('BV1000000012', '【花礼Harei】千舰后的一段长嗦😭', 6)]
    api = PagedApi({('花礼', 1): rows})
    result = check(value, api)
    assert result['discovered_videos'] == 1 and result['off_topic_results'] == 1
    assert [v['bvid'] for v in result['videos']] == ['BV1000000012']


def test_a_stream_recording_is_not_transcribed_and_never_counts_as_a_clip():
    data = fixture()
    data['view']['data']['duration'] = 19826
    data['view']['data']['pages'][0]['duration'] = 19826
    result, client = run(data)
    video = result['videos'][0]
    assert video['reason'] == 'LONG_VIDEO_NOT_A_CLIP' and 'parts' not in video
    assert not any('/player/wbi/v2?' in url for url in client.urls)


@pytest.mark.parametrize('value, ok', [('bytes=0-', True), ('bytes=100-', False), ('bytes=0-10', False)])
def test_only_a_whole_resource_range_is_sent(value, ok):
    """Bilibili's media CDN answers a download without Range with HTTP 567 : the whole-resource Range is allowed."""
    client = BoundedHttpClient(allowed_hosts=frozenset({'bilivideo.com'}), max_requests=1, now=NOW)
    if ok:
        assert client._validated_extra_headers({'Range': value}) == {'Range': value}
    else:
        with pytest.raises(CrawlError):
            client._validated_extra_headers({'Range': value})


def test_a_clip_naming_the_host_only_in_its_tags_is_compared():
    """11-24: three clips of the stream named the host only in their tags, their titles a group name."""
    value = package(participants=(('示例主播',),))
    rows = [dict(_row('BV1000000021', '【组合名】别人的切片', 5), tag='示例主播_Channel,虚拟主播'),
            dict(_row('BV1000000022', '无关的视频', 6), tag='别的')]
    result = check(value, PagedApi({('示例主播', 1): rows}))
    assert [v['bvid'] for v in result['videos']] == ['BV1000000021'] and result['off_topic_results'] == 1


def test_a_clip_published_before_our_moment_happened_cannot_hold_it():
    interval = {'recording': '1_20261025-01-00-00.flv', 'start_seconds': 100, 'end_seconds': 109}
    result, client = run(source_intervals=(interval,))      # the fixture clip went up at 00:00, the moment is 01:01:40
    video = result['videos'][0]
    assert video['decision'] == 'HAS_EXTRA' and video['reason'] == 'PUBLISHED_BEFORE_SOURCE_MOMENT' and video['overlap'] == 'NONE'
    assert not any('/player/wbi/v2?' in url for url in client.urls)
    assert result['decision'] == 'HAS_EXTRA' and result['overlap']['verdict'] == 'NO_OVERLAP'


def test_a_duration_proof_still_compares_the_speech_for_overlap():
    result, _ = run(duration_seconds=19)          # their 10 s at 1.5x + 3 s cannot hold our 19 s
    video = result['videos'][0]
    assert video['decision'] == 'HAS_EXTRA' and video['reason'] == 'DURATION_LOWER_BOUND'
    assert video['overlap'] == 'SOME' and video['parts'][0]['timeline_runs']
    assert result['overlap']['verdict'] == 'OVERLAP' and result['overlap']['largest']['bvid'] == 'BV1000000001'
    assert result['overlap']['largest']['outside_sentences'] == 0     # asdict keeps tuples: counted in-process too


def test_an_unfinished_name_search_is_not_none_found():
    value = package(participants=(('示例主播',),))
    full = {('示例主播', page): [_row(f'BV{page}{n:010d}', '无关', 900 - 20 * page - n) for n in range(20)] for page in (1, 2, 3)}
    result = check(value, PagedApi(full))
    assert result['decision'] == 'UNKNOWN' and 'SEARCH_WINDOW_NOT_EXHAUSTED' in result['unknown_reasons']
    assert result['overlap']['verdict'] == 'UNDETERMINED'


class ViewLog(PagedApi):
    def view(self, bvid):
        self.asked.append(('view', bvid))
        raise OSError('details not needed here')


def test_clips_published_before_our_moment_do_not_take_the_places_of_the_ones_after_it():
    """N8 review (443680): the 21st result was another stream's clip from before the moment; it filled the 20 places
    and a clip from after the moment - the ones the upload recheck is for - was the one left out (VIDEOS_TRUNCATED)."""
    interval = {'recording': '1_20261024-20-00-00.flv', 'start_seconds': 100, 'end_seconds': 109}   # the moment: 20:01:40
    value = package(participants=(('示例主播',),), source_intervals=(interval,))
    after = [_row(f'BV1{n:09d}', f'示例主播 第{n}条', 1100 - n) for n in range(20)]                  # 22:20 and later
    api = ViewLog({('示例主播', 1): [*after[:19], _row('BV2000000001', '示例主播 早上的', 60)],
                   ('示例主播', 2): after[19:]})
    result = check(value, api)
    assert result['videos_truncated'] is False and result['discovered_videos'] == 21
    early = next(v for v in result['videos'] if v['bvid'] == 'BV2000000001')
    assert early['reason'] == 'PUBLISHED_BEFORE_SOURCE_MOMENT' and early['overlap'] == 'NONE'
    assert ('view', 'BV2000000001') not in api.asked
    assert sorted(b for a, b in api.asked if a == 'view') == sorted(r['bvid'] for r in after)


class FakeClock:
    """The time budget as the code under test sees it.  Time moves only when the fake API says it waited (`sleep`), so
    whether the budget runs out depends on the script, never on how busy the machine is.  A `sleep` that reaches the armed
    deadline stops there and cuts in at once, as the real interval timer cuts into a stuck call."""

    def __init__(self):
        self.now = 0.0
        self._armed = None

    def monotonic(self):
        return self.now

    @contextlib.contextmanager
    def alarm(self, seconds, expire):
        assert self._armed is None
        self._armed = (self.now + seconds, expire)
        try:
            yield
        finally:
            self._armed = None

    def sleep(self, seconds):
        if self._armed and self.now + seconds >= self._armed[0]:
            self.now = self._armed[0]
            self._armed[1]()
        self.now += seconds


class _TwoVideoApi:
    """Two public candidates; the second can get stuck inside a single comparison."""
    now = NOW
    search_attempts = 1

    def __init__(self, slow=False, partial=False):
        self.clock = FakeClock()
        self.slow = slow
        self.partial = partial      # the public clip holds only part of ours: our clip has extra, never a full duplicate
        self.views = []

    def search(self, query, page):
        row = fixture()['search']['data']['result'][0]
        return [row, {**row, 'bvid': 'BV1000000002', 'pubdate': row['pubdate'] + 1}]

    def view(self, bvid):
        self.views.append(bvid)
        value = fixture()['view']['data']
        if self.partial:
            value = {**value, 'pages': [{**value['pages'][0], 'duration': 7}]}
        return {**value, 'bvid': bvid, 'pubdate': value['pubdate'] + (1 if bvid.endswith('2') else 0)}

    def subtitles(self, bvid, cid):
        if self.slow and bvid == 'BV1000000002':
            self.clock.sleep(2)
        return list(OWN[:2] if self.partial else OWN)


def test_recheck_persists_each_candidate_and_resumes_only_same_manifest(tmp_path, monkeypatch):
    progress = tmp_path / 'progress.json'
    first = _TwoVideoApi(slow=True)
    result = check(package(), first, progress_path=progress, manifest_sha256='a' * 64, max_age_seconds=3600, budget_seconds=0.2,
                   clock=first.clock)
    assert result['complete'] is False
    assert (result['completed_count'], result['remaining_count']) == (1, 1)
    saved = json.loads(progress.read_text())
    assert set(saved['videos']) == {'BV1000000001'}
    second = _TwoVideoApi()
    result = check(package(), second, progress_path=progress, manifest_sha256='a' * 64, max_age_seconds=3600, budget_seconds=5,
                   clock=second.clock)
    assert result['complete'] is True and second.views == ['BV1000000002']
    changed = _TwoVideoApi()
    check(package(), changed, progress_path=progress, manifest_sha256='b' * 64, max_age_seconds=3600, budget_seconds=5)
    assert changed.views == ['BV1000000001', 'BV1000000002']

    from src.autoslice import external_duplicate_check as duplicate
    monkeypatch.setattr(duplicate, 'source_moment', lambda value: fixture()['search']['data']['result'][0]['pubdate'] + 1)
    earlier_progress = tmp_path / 'earlier.json'
    stuck = _TwoVideoApi(slow=True)
    partial = check(package(), stuck, progress_path=earlier_progress, manifest_sha256='c' * 64, max_age_seconds=3600,
                    budget_seconds=.2, clock=stuck.clock)
    assert (partial['completed_count'], partial['remaining_count']) == (1, 1)
    assert json.loads(earlier_progress.read_text())['videos']['BV1000000001']['reason'] == 'PUBLISHED_BEFORE_SOURCE_MOMENT'
    rest = _TwoVideoApi()
    assert check(package(), rest, progress_path=earlier_progress, manifest_sha256='c' * 64, max_age_seconds=3600,
                 budget_seconds=5, clock=rest.clock)['complete'] is True


def test_recheck_deadline_during_candidate_is_not_unknown(tmp_path):
    api = _TwoVideoApi(slow=True, partial=True)
    result = check(package(), api, progress_path=tmp_path / 'progress.json', manifest_sha256='a' * 64, max_age_seconds=3600,
                   budget_seconds=0.2, clock=api.clock)
    assert result['complete'] is False and result['decision'] == 'INCOMPLETE'
    assert result['block_upload'] is True
    assert result['remaining_count'] == 1
    assert all(v['bvid'] != 'BV1000000002' for v in result['videos'])


def test_recheck_deadline_during_search_is_incomplete_not_no_results(tmp_path):
    import time

    class SlowSearch(_TwoVideoApi):
        def search(self, query, page):
            time.sleep(2)
            return []

    result = check(package(), SlowSearch(), progress_path=tmp_path / 'progress.json', manifest_sha256='a' * 64, max_age_seconds=3600,
                   budget_seconds=0.2)
    assert result['complete'] is False and result['decision'] == 'INCOMPLETE'
    assert result['block_upload'] is True and result['remaining_count'] is None


def test_recheck_cli_budget_includes_upload_account_lookup(tmp_path, monkeypatch, capsys):
    import time
    from scripts import check_external_duplicate_clips as cli
    from src.autoslice.lane_publish import bili
    from src.autoslice.lane_publish.common import Config

    monkeypatch.setattr(cli, 'load_package', lambda path: package())
    monkeypatch.setattr(Config, 'load', staticmethod(lambda: object()))
    monkeypatch.setattr(bili, 'account_mid', lambda config: time.sleep(2))
    monkeypatch.setattr(sys, 'argv', ['check', '--package', str(tmp_path / 'package.json'),
                                     '--output', str(tmp_path / 'result.json'), '--progress', str(tmp_path / 'progress.json'),
                                     '--manifest-sha256', 'a' * 64, '--max-age-seconds', '3600', '--max-seconds', '0.2', '--upload-account', 'required'])
    assert cli.main() == 9
    result = json.loads((tmp_path / 'result.json').read_text())
    assert result['complete'] is False and result['decision'] == 'INCOMPLETE' and result['block_upload'] is True
    assert result['remaining_count'] is None
    assert 'INCOMPLETE' in capsys.readouterr().out


class _OnlySecondApi(_TwoVideoApi):
    """The search of a later run no longer returns the first clip (search results are not stable between runs)."""

    def search(self, query, page):
        return super().search(query, page)[1:]


def _run(api, progress, sha='a' * 64, budget=5, **kwargs):
    if hasattr(api, 'clock'):
        kwargs.setdefault('clock', api.clock)         # the budget runs on the api's own script of waits
    return check(package(), api, progress_path=progress, manifest_sha256=sha, max_age_seconds=3600, budget_seconds=budget, **kwargs)


def test_a_full_duplicate_proven_in_an_earlier_run_is_never_lost(tmp_path):
    progress = tmp_path / 'progress.json'
    first = _run(_TwoVideoApi(slow=True), progress, budget=.2)            # proves BV..01 a full duplicate, then runs out of time
    assert first['complete'] is False and first['decision'] == 'FULL_DUPLICATE' and first['block_upload'] is True
    second = _run(_OnlySecondApi(slow=True), progress, budget=.2)          # BV..01 not found again, BV..02 cut by the limit again
    assert second['complete'] is False and second['decision'] == 'FULL_DUPLICATE' and second['block_upload'] is True
    third = _run(_OnlySecondApi(partial=True), progress)                   # everything compared, still without BV..01 in the search
    assert third['complete'] is True and third['decision'] == 'FULL_DUPLICATE' and third['block_upload'] is True
    assert [v['bvid'] for v in third['videos'] if v.get('carried_from_progress')] == ['BV1000000001']


class _PartsApi(_TwoVideoApi):
    """One candidate of three parts; fetching a part takes `delay` seconds."""

    def __init__(self, delay, parts=3):
        super().__init__()
        self.delay, self.parts, self.fetched = delay, parts, []

    def search(self, query, page):
        return super().search(query, page)[:1]

    def view(self, bvid):
        value = super().view(bvid)
        page = value['pages'][0]
        return {**value, 'pages': [{**page, 'cid': page['cid'] + i, 'duration': 9} for i in range(self.parts)]}

    def subtitles(self, bvid, cid):
        self.fetched.append(cid)
        self.clock.sleep(self.delay)
        return list(OWN)


def test_a_three_part_candidate_whose_parts_each_take_a_third_of_the_budget_finishes_in_two_runs(tmp_path):
    progress = tmp_path / 'progress.json'
    budget = .9
    first = _run(_PartsApi(.4), progress, budget=budget)
    assert first['complete'] is False and first['completed_count'] == 0 and first['completed_parts'] == 2
    assert 'stalled_part' not in first                                      # it was not the part alone that used the budget
    kept = json.loads(progress.read_text())['parts']
    assert len(kept) == 2 and all(set(v) <= {'cues', 'transcript_source', 'public_subtitle_error', 'audio_receipt'}
                                  for v in kept.values())                     # text only
    api = _PartsApi(.4)
    second = _run(api, progress, budget=budget)
    assert second['complete'] is True and len(api.fetched) == 1             # parts 1 and 2 came from the progress file
    assert len(second['videos'][0]['parts']) == 3
    assert json.loads(progress.read_text())['parts'] == {}                  # a finished candidate keeps no transcripts


def test_a_part_that_alone_exceeds_the_whole_budget_is_named(tmp_path):
    result = _run(_PartsApi(2), tmp_path / 'progress.json', budget=.3)
    assert result['complete'] is False
    assert result['stalled_part'] == {'bvid': 'BV1000000001', 'cid': result['stalled_part']['cid'], 'part': 1}
    assert 'BV1000000001' in result['summary'] and 'part 1' in result['summary']


def test_unknown_rows_are_compared_again_once_per_run_and_old_rows_are_compared_again(tmp_path):
    progress = tmp_path / 'progress.json'

    class Failing(_TwoVideoApi):
        def subtitles(self, bvid, cid):
            raise CrawlError('no subtitle')

    first = _run(Failing(), progress)
    assert first['complete'] is True and {v['decision'] for v in first['videos']} == {'UNKNOWN'}
    again = _TwoVideoApi(partial=True)
    second = _run(again, progress)
    assert sorted(again.views) == ['BV1000000001', 'BV1000000002']          # both UNKNOWN rows tried again, once
    assert {v['decision'] for v in second['videos']} == {'HAS_EXTRA'}
    quiet = _TwoVideoApi(partial=True)
    _run(quiet, progress)
    assert quiet.views == []                                                 # settled rows are kept ...
    data = json.loads(progress.read_text())
    for row in data['videos'].values():
        row['compared_epoch'] -= 7200
    progress.write_text(json.dumps(data))
    old = _TwoVideoApi(partial=True)
    result = _run(old, progress)
    assert sorted(old.views) == ['BV1000000001', 'BV1000000002']             # ... until older than the allowed age
    assert result['oldest_compared_epoch'] > data['videos']['BV1000000001']['compared_epoch'] + 7000


@pytest.mark.parametrize('damage', ['not json', '[]', '{"schema": "something-else"}'])
def test_a_progress_file_that_is_not_progress_is_set_aside_and_the_comparison_starts_over(tmp_path, damage):
    progress = tmp_path / 'progress.json'
    _run(_TwoVideoApi(partial=True), progress)
    progress.write_text(damage)
    again = _TwoVideoApi(partial=True)
    result = _run(again, progress)
    assert sorted(again.views) == ['BV1000000001', 'BV1000000002']          # nothing was carried over: both compared again
    aside = [f for f in tmp_path.iterdir() if f.name.startswith('progress.json.unreadable-')]
    assert len(aside) == 1 and aside[0].read_text() == damage               # the old file is kept, whole, beside the new one
    assert '进度文件不可读，已重来' in result['progress_reset'] and aside[0].name in result['progress_reset']
    assert json.loads(progress.read_text())['schema'] == 'external-recheck-progress.v2'
    quiet = _TwoVideoApi(partial=True)
    assert 'progress_reset' not in _run(quiet, progress) and quiet.views == []      # the next run needs no restart


@pytest.mark.parametrize('damage,dropped', [('wrong-time', 'BV1000000001'), ('no-decision', 'BV1000000001'),
                                            ('parts-not-a-list', 'BV1000000001'), ('row-for-another-bvid', 'BV1000000001')])
def test_a_damaged_row_is_dropped_and_named_and_the_valid_rows_stay(tmp_path, damage, dropped):
    progress = tmp_path / 'progress.json'
    _run(_TwoVideoApi(partial=True), progress)
    data = json.loads(progress.read_text())
    row = data['videos'][dropped]
    if damage == 'wrong-time':
        row['compared_epoch'] = 'yesterday'
    elif damage == 'no-decision':
        del row['decision']
    elif damage == 'parts-not-a-list':
        row['parts'] = 7
    else:
        row['bvid'] = 'BV1000000009'
    progress.write_text(json.dumps(data))
    again = _TwoVideoApi(partial=True)
    result = _run(again, progress)
    assert again.views == [dropped]                                          # only the damaged candidate is compared again
    assert result['complete'] is True and dropped in result['progress_reset'] and '已丢弃' in result['progress_reset']
    assert not [f for f in tmp_path.iterdir() if '.unreadable-' in f.name]    # a file that parses is not set aside


def test_damaged_videos_and_a_kept_part_without_cues_are_dropped_by_themselves(tmp_path):
    progress = tmp_path / 'progress.json'
    _run(_TwoVideoApi(partial=True), progress)
    data = json.loads(progress.read_text())
    data['parts'] = {'BV1000000002:1': {'transcript_source': 'public_subtitle'}}
    progress.write_text(json.dumps(data))
    quiet = _TwoVideoApi(partial=True)
    result = _run(quiet, progress)
    assert quiet.views == [] and 'BV1000000002:1' in result['progress_reset']        # both rows kept, only the part dropped
    data['videos'] = []
    progress.write_text(json.dumps(data))
    again = _TwoVideoApi(partial=True)
    _run(again, progress)
    assert sorted(again.views) == ['BV1000000001', 'BV1000000002']


def test_a_proven_full_duplicate_survives_a_malformed_kept_part_of_another_candidate_and_blocks_the_upload(tmp_path):
    class NothingFound(_TwoVideoApi):
        def search(self, query, page):
            return []

    progress = tmp_path / 'progress.json'
    first = _run(_TwoVideoApi(slow=True), progress, budget=.2)            # proves BV..01 a full duplicate, then runs out of time
    assert first['decision'] == 'FULL_DUPLICATE'
    data = json.loads(progress.read_text())
    data['parts'] = {'BV1000000002:1': {'cues': [{'start': 'x'}]}, 'BV1000000003:1': 'garbage'}
    progress.write_text(json.dumps(data))
    result = _run(NothingFound(), progress)
    assert result['decision'] == 'FULL_DUPLICATE' and result['block_upload'] is True and result['complete'] is True
    assert [v['bvid'] for v in result['videos']] == ['BV1000000001'] and 'BV1000000002:1' in result['progress_reset']


class _AudioOnlyApi(_TwoVideoApi):
    """Both candidates have no public subtitles: their speech is only known from the audio."""

    def subtitles(self, bvid, cid):
        raise CrawlError('PUBLIC_SUBTITLE_UNAVAILABLE')


class _Recognisers:
    """The first candidate's audio gets no answer in time; the second one's is `speech`."""

    def __init__(self, speech, stuck_for=1):
        self.speech, self.stuck_for, self.asked = speech, stuck_for, []

    def transcribe(self, api, bvid, cid):
        self.asked.append(bvid)
        if bvid == 'BV1000000001' and self.stuck_for:
            self.stuck_for -= 1
            return [], {'status': 'UNFINISHED', 'reason': 'AUDIO_ASR_TIME_LIMIT: no answer in time',
                        'temporary_audio_deleted': True}
        return list(self.speech), {'status': 'TRANSCRIBED', 'provider': 'jianying', 'temporary_audio_deleted': True}


@pytest.mark.parametrize('speech,decision', [([Cue(1, 2, '不相关的内容')], 'INCOMPLETE'), (list(OWN), 'FULL_DUPLICATE')])
def test_a_part_no_recogniser_answers_for_in_time_leaves_only_its_candidate_for_the_next_run(tmp_path, speech, decision):
    progress, audio = tmp_path / 'progress.json', _Recognisers(speech)
    result = _run(_AudioOnlyApi(), progress, audio_asr=audio)
    assert audio.asked == ['BV1000000001', 'BV1000000002']                  # the round went on to the other candidate
    assert result['complete'] is False and result['block_upload'] is True and result['decision'] == decision
    assert (result['completed_count'], result['remaining_count']) == (1, 1)
    assert [(v['bvid'], v['part']) for v in result['unfinished_parts']] == [('BV1000000001', 1)]
    assert 'AUDIO_ASR_TIME_LIMIT' in result['unfinished_parts'][0]['reason']
    assert set(json.loads(progress.read_text())['videos']) == {'BV1000000002'}   # not recorded as compared: no verdict was reached
    again = _run(_AudioOnlyApi(), progress, audio_asr=audio)                # the recognisers answer now
    assert audio.asked.count('BV1000000001') == 2 and again['complete'] is True and 'unfinished_parts' not in again


@pytest.mark.parametrize('speech,decision', [([Cue(1, 2, '不相关的内容')], 'UNKNOWN'), (list(OWN), 'FULL_DUPLICATE')])
def test_source_preview_retains_unknown_asr_part_and_compares_following_candidates(tmp_path, speech, decision):
    from dataclasses import replace

    progress = tmp_path / 'progress.json'
    audio = _Recognisers(speech)
    result = check(replace(package(), subtitle_stage='source_preview'), _AudioOnlyApi(), audio_asr=audio,
                   progress_path=progress, manifest_sha256='a' * 64, max_age_seconds=3600)
    assert audio.asked == ['BV1000000001', 'BV1000000002']
    assert result['complete'] is True and result['block_upload'] is False and result['decision'] == decision
    failed, compared = result['videos']
    assert failed['overlap'] == 'UNDETERMINED'
    assert failed['parts'][0]['audio_receipt']['status'] == 'UNFINISHED'
    assert compared['parts'][0]['subtitle_cues']
    assert set(json.loads(progress.read_text())['videos']) == set(audio.asked)
