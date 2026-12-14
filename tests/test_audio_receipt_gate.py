"""An audio call whose own receipt shows the audio was not consumed is not an answer (h1212-audio-receipt-gate).

The step-3 listening family is tested end to end in tests/manual_lane/test_listen_audio_receipt.py.  Here: every other
CPA Gemini caller that sends audio or video without saying how long it is (agy_gemini_client.generate_content, the legacy
transcription scripts) goes through the same transport, where an answer whose receipt carries no AUDIO count is
AUDIO_NOT_CONSUMED; and the MAI / MOSS witnesses, whose receipts are the seconds the provider billed."""
import io
import json
from pathlib import Path

import pytest

from assets.manual_lane.remote import witness_asr, witness_windows
from src.autoslice import cpa_gemini_client as cpa, provider_failure_class as pfc

ROOT = Path(__file__).resolve().parents[1]


class Answer(io.BytesIO):
    def __init__(self, usage):
        super().__init__(json.dumps({'candidates': [{'content': {'parts': [{'text': '{"ok": true}'}]}}],
                                     'usageMetadata': usage}).encode())
        self.status = 200
        self.headers = {}


@pytest.fixture
def environment(tmp_path):
    return {cpa.ENABLE_ENV: '1', 'CPA_BASE_URL': 'https://fake-cpa.invalid', 'CPA_API_KEY': 'synthetic-gateway-token',
            'AUTOSLICE_CPA_GEMINI_LEDGER': str(tmp_path / 'ledger.jsonl')}


@pytest.mark.parametrize('mime', ['audio/mpeg', 'video/mp4'])
def test_an_undeclared_length_answer_without_an_audio_count_is_not_taken(environment, mime):
    """12-12 MoeAPI's pool answered with promptTokenCount 312 and no promptTokensDetails; every official answer carries the
    per-modality count (18 of 18 probes that day)."""
    with pytest.raises(cpa.CpaGeminiError) as caught:
        cpa.generate(prompt='听这段', model='gemini-4-hydrogen', purpose='generate_content', inline_parts=[(b'\xff\xf3', mime)],
                     environment=environment, opener=lambda *_a, **_k: Answer(
                         {'candidatesTokenCount': 7916, 'promptTokenCount': 312, 'totalTokenCount': 8228}))
    assert caught.value.reason_code == pfc.AUDIO_NOT_CONSUMED and caught.value.code == 200
    row = json.loads(Path(environment['AUTOSLICE_CPA_GEMINI_LEDGER']).read_text().splitlines()[-1])
    assert row['status'] == pfc.AUDIO_NOT_CONSUMED and caught.value.receipt == row
    assert row['audio_check']['verdict'] == pfc.UNDETERMINED and row['usage']['promptTokenCount'] == 312
    assert pfc.classify_text(str(caught.value)) == pfc.STALL


def test_an_answer_whose_audio_count_is_zero_is_not_taken_and_a_counted_one_is(environment):
    zero = {'promptTokenCount': 312, 'promptTokensDetails': [{'modality': 'TEXT', 'tokenCount': 312}]}
    with pytest.raises(cpa.CpaGeminiError, match=pfc.AUDIO_NOT_CONSUMED):
        cpa.generate(prompt='听这段', model='gemini-4-hydrogen', purpose='generate_content',
                     inline_parts=[(b'\xff\xf3', 'audio/mpeg')], environment=environment, opener=lambda *_a, **_k: Answer(zero))
    heard = {'promptTokenCount': 372, 'promptTokensDetails': [{'modality': 'TEXT', 'tokenCount': 312},
                                                             {'modality': 'AUDIO', 'tokenCount': 60}]}
    done = cpa.generate(prompt='听这段', model='gemini-4-hydrogen', purpose='generate_content',
                        inline_parts=[(b'\xff\xf3', 'audio/mpeg')], environment=environment, opener=lambda *_a, **_k: Answer(heard))
    assert done.text == '{"ok": true}' and done.receipt['audio_check']['verdict'] == pfc.CONSUMED


@pytest.fixture
def repo_env(monkeypatch):
    monkeypatch.setenv(witness_windows.REPO_ENV, str(ROOT))


@pytest.mark.usefixtures('repo_env')
def test_a_window_witness_that_billed_no_audio_is_not_no_speech(tmp_path, monkeypatch):
    """MOSS answered three windows NO_SPEECH with duration 0 (production, cached for good); a heard reply bills the
    excerpt (MOSS usage.input_audio_seconds, MAI durationMilliseconds: 1:1 on 1,794 production windows)."""
    def excerpt(win, _cut, audio_dir):
        path = audio_dir / f"{win['win']}.mp3"
        path.write_bytes(b'\xff\xf3' + win['win'].encode())
        return path
    monkeypatch.setattr(witness_windows, 'excerpt', excerpt)
    replies = {'moss': {'status': 'NO_SPEECH', 'native_segments': [], 'http_status': 200, 'raw_response': {'duration': 0}}}
    monkeypatch.setattr(witness_windows, '_provider_fn', lambda name: lambda _mp3, **_kw: replies[name])
    out = tmp_path / 'out'
    (out / 'audio').mkdir(parents=True)
    (out / 'cache').mkdir()
    win = {'win': 'W-1', 'audio': [10.0, 13.0]}
    rec = witness_windows.run_one(win, 'moss', Path('cut.mp4'), out, False, ())
    assert rec['status'] == 'AUDIO_NOT_CONSUMED' and rec['audio_check']['heard'] == 0.0
    assert not list((out / 'cache').iterdir())
    replies['moss'] = {'status': 'OK', 'http_status': 200, 'raw_response': {'usage': {'input_audio_seconds': 3.0}},
                       'native_segments': [{'start_ms': 0, 'end_ms': 900, 'text': '你好'}]}
    rec = witness_windows.run_one(win, 'moss', Path('cut.mp4'), out, False, ())
    assert rec['status'] == 'OK' and len(list((out / 'cache').iterdir())) == 1


@pytest.mark.usefixtures('repo_env')
def test_a_whole_clip_witness_that_billed_no_audio_is_unavailable_and_asked_again(tmp_path):
    calls = []

    def mai(_audio, _duration_ms):
        calls.append(1)
        return {'segments': [{'start_ms': 0, 'end_ms': 1000, 'text': '你好'}], 'http_status': 200,
                'raw_response': {'durationMilliseconds': 0 if len(calls) == 1 else 60000}}
    audio = tmp_path / 'audio.mp3'
    audio.write_bytes(b'\xff\xf3')
    first = witness_asr.record('mai', mai, audio, tmp_path, 60000, 'sha', ())
    assert first['status'] == 'UNAVAILABLE' and first['reason_code'] == pfc.AUDIO_NOT_CONSUMED and first['segments'] == []
    second = witness_asr.record('mai', mai, audio, tmp_path, 60000, 'sha', ())
    assert len(calls) == 2 and second['status'] == 'OK' and second['segment_count'] == 1
    assert witness_asr.record('mai', mai, audio, tmp_path, 60000, 'sha', ())['status'] == 'OK' and len(calls) == 2


def test_the_production_receipt_rates_sit_either_side_of_the_floor():
    """The floor (MIN_HEARD_FRACTION of GEMINI_AUDIO_TOKENS_PER_S, 8 tokens a second) against 12-12's exact AUDIO counts
    (30.0 a second) and the no-audio witness (0); an ASR bill of half the excerpt (MAI's lowest in production) passes."""
    assert pfc.MIN_HEARD_FRACTION * pfc.GEMINI_AUDIO_TOKENS_PER_S == 8.0
    for seconds, audio in ((2.0, 60), (5.0, 151), (9.0, 271), (12.0, 360)):
        usage = {'promptTokensDetails': [{'modality': 'TEXT', 'tokenCount': 1256}, {'modality': 'AUDIO', 'tokenCount': audio}]}
        assert pfc.gemini_audio_check(usage, seconds=seconds)['verdict'] == pfc.CONSUMED
    assert pfc.asr_audio_check('mai', {'durationMilliseconds': 8280}, seconds=16.2)['verdict'] == pfc.CONSUMED
    assert pfc.asr_audio_check('mai', {}, seconds=16.2)['verdict'] == pfc.UNDETERMINED
