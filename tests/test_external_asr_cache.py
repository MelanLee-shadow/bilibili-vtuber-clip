"""12-06: the external side of a duplicate check is transcribed once per audio, and a throttled recogniser does not end the check.

Three clips of one session re-transcribed the same two external videos every ~30 min round, were answered 429 by the free
recognisers they were hammering, and stopped at DEDUPE_TOOL_FAILED.  The transcript of an external part depends on its audio
alone: it is kept by (bvid, cid, SHA-256 of the fetched bytes) and read by every later check; our own subtitles are compared
again each time."""
from __future__ import annotations

import datetime as dt
import io
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest

import scripts.free_asr_client as free_asr
import src.autoslice.external_duplicate_check as module
from src.autoslice.external_asr_cache import SCHEMA, ExternalAsrCache
from src.autoslice.external_duplicate_check import Cue, PublicAudioASR, PublicBilibili, check
from src.autoslice.timely_term_crawler import CachedResponse
from tests.test_external_duplicate_check import NOW, OWN, ReplayClient, fixture, package

BVID, CID = 'BV1000000001', 98765
# what the recogniser hears of the external clip: our three sentences one second later, so the clip covers ours entirely
HEARD = [{'start_time': int(c.start * 1000) + 1000, 'end_time': int(c.end * 1000) + 1000, 'transcript': c.text} for c in OWN]


class World:
    """The outside of PublicAudioASR with nothing real in it: the fetched audio, ffmpeg, and the recognisers (counted)."""

    def __init__(self, monkeypatch, real_chain=False):
        self.audio = b'audio-bytes'
        self.fetch_error: Exception | None = None
        self.asr_calls = 0
        self.answer = lambda: {'provider': 'bcut', 'elapsed_s': 3.0, 'utterances': list(HEARD)}
        monkeypatch.setattr(module.BoundedHttpClient, 'fetch', self._fetch)
        monkeypatch.setattr(module.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess([], 0, stdout=b'mp3'))
        if not real_chain:
            monkeypatch.setattr(free_asr, 'transcribe', self._transcribe)

    def _fetch(self, *_a, **_k):
        if self.fetch_error is not None:
            raise self.fetch_error
        return CachedResponse(self.audio, 'audio/mp4', NOW)

    def _transcribe(self, sound, provider, **_kw):
        self.asr_calls += 1
        return self.answer()

    def api(self, data=None):
        api = PublicBilibili(ReplayClient(data), now=NOW)
        api.audio_url = lambda *a: 'https://a.bilivideo.com/audio.m4s'
        return api


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def adapter(tmp_path, name='round'):
    """A new adapter on the same cache directory: another clip, another round, another process."""
    return PublicAudioASR(work_dir=tmp_path / name / 'tmp', evidence_dir=tmp_path / name / 'evidence', cache_dir=tmp_path / 'cache')


def entry_files(tmp_path):
    return sorted((tmp_path / 'cache').glob('*.json')) if (tmp_path / 'cache').exists() else []


def test_the_same_audio_is_transcribed_once_for_every_later_check(world, tmp_path):
    cues, receipt = adapter(tmp_path, 'a').transcribe(world.api(), BVID, CID)
    assert world.asr_calls == 1 and receipt['status'] == 'TRANSCRIBED' and receipt['asr_cache_store']['status'] == 'STORED'
    again_cues, again = adapter(tmp_path, 'b').transcribe(world.api(), BVID, CID)
    assert world.asr_calls == 1                                    # a new adapter = another clip or round: no recogniser asked
    assert again_cues == cues and again['status'] == 'TRANSCRIBED' and again['provider'] == 'bcut'
    assert again['asr_cache']['status'] == 'HIT' and again['asr_cache']['transcribed_at'] == NOW.isoformat()
    assert again['sha256'] == receipt['sha256'] and again['temporary_audio_deleted'] is True
    assert not list((tmp_path / 'b' / 'tmp').glob('*'))


def test_other_audio_under_the_same_bvid_and_cid_is_transcribed_again(world, tmp_path):
    adapter(tmp_path, 'a').transcribe(world.api(), BVID, CID)
    world.audio = b'the uploader replaced the source'
    _cues, receipt = adapter(tmp_path, 'b').transcribe(world.api(), BVID, CID)
    assert world.asr_calls == 2 and receipt['asr_cache'] == {'status': 'MISS'}
    assert len(entry_files(tmp_path)) == 2
    world.audio = b'audio-bytes'                                   # the first source is back: its entry is still there
    adapter(tmp_path, 'c').transcribe(world.api(), BVID, CID)
    assert world.asr_calls == 2


def test_an_unfinished_transcription_is_never_kept(world, tmp_path):
    def throttled():
        raise free_asr.AsrBudgetExhausted('all providers failed:\n  bcut: AsrThrottled\n  jianying: HTTPError: HTTP Error 429')
    world.answer = throttled
    cues, receipt = adapter(tmp_path, 'a').transcribe(world.api(), BVID, CID)
    assert not cues and receipt['status'] == 'UNFINISHED' and 'AUDIO_ASR_TIME_LIMIT' in receipt['reason']
    assert entry_files(tmp_path) == []
    world.answer = lambda: {'provider': 'jianying', 'elapsed_s': 9.0, 'utterances': list(HEARD)}
    _cues, receipt = adapter(tmp_path, 'b').transcribe(world.api(), BVID, CID)
    assert receipt['status'] == 'TRANSCRIBED' and receipt['provider'] == 'jianying' and world.asr_calls == 2
    assert len(entry_files(tmp_path)) == 1


@pytest.mark.parametrize('answer', ['error', 'empty'])
def test_a_failed_or_empty_transcription_is_never_kept(world, tmp_path, answer):
    def failing():
        raise free_asr.AsrError('recognition failed')
    world.answer = failing if answer == 'error' else (lambda: {'provider': 'bcut', 'utterances': []})
    _cues, receipt = adapter(tmp_path).transcribe(world.api(), BVID, CID)
    assert receipt['status'] == 'UNKNOWN' and 'AUDIO_ASR_FAILED' in receipt['reason']
    assert entry_files(tmp_path) == [] and 'asr_cache_store' not in receipt


def test_audio_that_could_not_be_fetched_is_not_a_hit_even_if_an_entry_exists(world, tmp_path):
    adapter(tmp_path, 'a').transcribe(world.api(), BVID, CID)
    world.fetch_error = OSError('HTTP 412')
    cues, receipt = adapter(tmp_path, 'b').transcribe(world.api(), BVID, CID)
    assert not cues and receipt['status'] == 'UNKNOWN' and 'AUDIO_ASR_FAILED' in receipt['reason']
    assert 'asr_cache' not in receipt and world.asr_calls == 1


@pytest.mark.parametrize('damage', ['garbage', 'other_audio', 'no_transcript', 'bad_utterance'])
def test_an_entry_that_cannot_be_used_is_a_miss_with_a_receipt_line_and_is_replaced(world, tmp_path, damage):
    adapter(tmp_path, 'a').transcribe(world.api(), BVID, CID)
    (path,) = entry_files(tmp_path)
    doc = json.loads(path.read_text())
    if damage == 'garbage':
        path.write_text('{"schema": "external-asr-cache.v1", "utter')
    else:
        if damage == 'other_audio':
            doc['media_sha256'] = '0' * 64
        elif damage == 'no_transcript':
            doc['utterances'] = []
        else:
            doc['utterances'] = [{'start_time': 1, 'end_time': 2}]
        path.write_text(json.dumps(doc))
    _cues, receipt = adapter(tmp_path, 'b').transcribe(world.api(), BVID, CID)
    assert world.asr_calls == 2 and receipt['status'] == 'TRANSCRIBED'
    assert receipt['asr_cache']['status'] == 'UNUSABLE' and receipt['asr_cache']['file'] == path.name and receipt['asr_cache']['reason']
    assert receipt['asr_cache_store']['status'] == 'STORED'
    assert adapter(tmp_path, 'c').transcribe(world.api(), BVID, CID)[1]['asr_cache']['status'] == 'HIT'
    assert world.asr_calls == 2


def test_a_cache_that_cannot_be_written_is_noted_and_the_transcript_is_still_used(world, tmp_path):
    (tmp_path / 'cache').write_text('a file where the directory should be')
    cues, receipt = adapter(tmp_path).transcribe(world.api(), BVID, CID)
    assert len(cues) == 3 and receipt['status'] == 'TRANSCRIBED' and receipt['asr_cache_store']['status'] == 'STORE_FAILED'


def test_without_a_cache_directory_nothing_is_read_or_written(world, tmp_path):
    for name in ('a', 'b'):
        _cues, receipt = PublicAudioASR(work_dir=tmp_path / name).transcribe(world.api(), BVID, CID)
        assert 'asr_cache' not in receipt or receipt['asr_cache'] is None
    assert world.asr_calls == 2 and entry_files(tmp_path) == []


def test_the_entry_names_what_it_is_for(world, tmp_path):
    _cues, receipt = adapter(tmp_path).transcribe(world.api(), BVID, CID)
    (path,) = entry_files(tmp_path)
    assert path.name == f"{BVID}-{CID}-{receipt['sha256']}.json"
    doc = json.loads(path.read_text())
    assert doc['schema'] == SCHEMA and doc['provider'] == 'bcut' and doc['utterances'] == HEARD and doc['transcribed_at']
    assert not list((tmp_path / 'cache').glob('*.tmp'))
    with pytest.raises(ValueError):
        ExternalAsrCache(tmp_path / 'cache').path(BVID, CID, 'not-a-sha')


# ---- the whole check: a covered clip and the rounds that follow ----

def no_public_subtitles():
    data = fixture()
    data['player']['data']['subtitle']['subtitles'] = []
    return data


def checked(world, tmp_path, name, **changes):
    return check(package(**changes), world.api(no_public_subtitles()), audio_asr=adapter(tmp_path, name))


def test_a_clip_judged_covered_is_judged_again_from_the_cache_without_asking_a_recogniser(world, tmp_path):
    first = checked(world, tmp_path, 'round1')
    assert first['decision'] == 'FULL_DUPLICATE' and world.asr_calls == 1
    second = checked(world, tmp_path, 'round2')
    assert second['decision'] == 'FULL_DUPLICATE' and world.asr_calls == 1
    part = second['videos'][0]['parts'][0]
    assert part['transcript_source'] == 'free_audio_asr' and part['audio_receipt']['asr_cache']['status'] == 'HIT'
    assert second['videos'][0]['parts'][0]['subtitle_cues'] == first['videos'][0]['parts'][0]['subtitle_cues']


def test_another_clip_of_the_session_and_changed_final_subtitles_are_compared_again_against_the_cached_external_side(world, tmp_path):
    assert checked(world, tmp_path, 'clip-a')['decision'] == 'FULL_DUPLICATE'
    # clip B: our subtitles say something the external clip never said -> the comparison is redone, and it is not a duplicate
    own = (OWN[0], OWN[1], Cue(6.5, 8.5, '这句话外面的视频里完全没有说过'))
    other = checked(world, tmp_path, 'clip-b', candidate_id='b', cues=own)
    assert other['decision'] != 'FULL_DUPLICATE' and other['block_upload'] is False
    assert world.asr_calls == 1                                    # ...with the external side read from the cache
    assert checked(world, tmp_path, 'clip-a-again')['decision'] == 'FULL_DUPLICATE' and world.asr_calls == 1


def throttle(retry_after=None):
    headers = {} if retry_after is None else {'Retry-After': retry_after}
    return urllib.error.HTTPError('https://jy.example/x', 429, 'Too Many Requests', headers, io.BytesIO(b'too many'))


def real_chain(monkeypatch, tmp_path, *, bcut_cooling_s=0.0, jianying=()):
    """The real free_asr.transcribe in front of recognisers that are throttled as on 12-06; time is a fake clock."""
    now = [1_000_000.0]
    slept: list[float] = []
    monkeypatch.setattr(free_asr, '_now', lambda: now[0])
    monkeypatch.setattr(free_asr, '_sleep', lambda s: (slept.append(round(s, 1)), now.__setitem__(0, now[0] + s)))
    monkeypatch.setattr(free_asr, 'COOLDOWN_FILE', tmp_path / 'cooling' / 'free-asr-bcut-cooldown.json')
    monkeypatch.setattr('random.uniform', lambda a, b: 0.0)
    if bcut_cooling_s:
        free_asr._note_throttled('another clip', 'bcut', bcut_cooling_s)
    asked = {'bcut': 0, 'jianying': 0}
    todo = list(jianying)

    def jianying_asr(sound, **_kw):
        asked['jianying'] += 1
        answer = todo.pop(0) if len(todo) > 1 else todo[0]
        if isinstance(answer, Exception):
            raise answer
        return {'utterances': list(HEARD)}

    def bcut_asr(sound, **_kw):
        asked['bcut'] += 1
        raise AssertionError('bcut is cooling down and must not be asked')
    monkeypatch.setitem(free_asr.PROVIDERS, 'bcut', bcut_asr)
    monkeypatch.setitem(free_asr.PROVIDERS, 'jianying', jianying_asr)
    return slept, asked


@pytest.fixture
def real_asr(monkeypatch):
    """World, but the recognisers' chain is the real `free_asr.transcribe` (only the recognisers themselves are scripted)."""
    return World(monkeypatch, real_chain=True)


def test_witness_537130_bcut_cooling_and_jianying_429_is_a_complete_check_not_a_tool_failure(real_asr, monkeypatch, tmp_path):
    """run.log of 12-06: INCOMPLETE, unfinished_parts BV12bCwzVE4J: bcut AsrBudgetExhausted (a wait of 299s did not fit),
    jianying HTTP 429.  Now jianying is left and asked again after its own cooldown, and the answer is kept."""
    slept, asked = real_chain(monkeypatch, tmp_path, bcut_cooling_s=299.0, jianying=[throttle(), None])
    result = checked(real_asr, tmp_path, 'round1')
    assert result['complete'] is True and result['decision'] == 'FULL_DUPLICATE'
    receipt = result['videos'][0]['parts'][0]['audio_receipt']
    assert receipt['provider'] == 'jianying' and receipt['waited_s'] == slept[0] == 15.0
    assert asked == {'bcut': 0, 'jianying': 2}
    # the next round: every recogniser is throttled for a long time, and it does not matter: nobody is asked
    slept.clear()
    monkeypatch.setitem(free_asr.PROVIDERS, 'jianying', lambda sound, **_kw: (_ for _ in ()).throw(throttle('900')))
    again = checked(real_asr, tmp_path, 'round2')
    assert again['complete'] is True and again['decision'] == 'FULL_DUPLICATE' and slept == []
    assert asked == {'bcut': 0, 'jianying': 2}


def test_only_when_every_recogniser_is_throttled_beyond_the_wait_limit_the_check_is_unfinished(real_asr, monkeypatch, tmp_path):
    slept, asked = real_chain(monkeypatch, tmp_path, bcut_cooling_s=900.0, jianying=[throttle('600')])
    result = checked(real_asr, tmp_path, 'round1')
    assert result['complete'] is False and result['decision'] == 'INCOMPLETE' and result['block_upload'] is True
    assert 'AUDIO_ASR_TIME_LIMIT' in json.dumps(result['unfinished_parts'], ensure_ascii=False)
    assert slept == [] and entry_files(tmp_path) == []


def test_the_final_recheck_before_publication_reads_the_same_cache_as_step_zero():
    from src.autoslice.manual_lane import step10_commands as commands
    from src.autoslice.manual_lane.layout import layout
    job = commands.Job(route='first', bvid=None, package=Path('/work/pkg/fm'), out=Path('/work/upload'), title='t', tags='',
                       predecessor=None, authorized_by='', quote='', upload_tool=('upload.py',), audit_tool=('audit.py',))
    body = commands.recheck(job, Path('/work/pkg/package.json'), Path('/work/pkg/result.json'), manifest_sha256='0' * 64,
                            max_seconds=60, max_age_seconds=3600)
    assert f'--asr-cache-dir {layout().external_asr_cache_dir} ' in body
