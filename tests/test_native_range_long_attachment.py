"""Real encoding on the ordinary long-range fallback; provider transport stub only."""

import pytest

from src.autoslice import entity_audio_verifier as audio


@pytest.mark.parametrize('start,end',[(1000,1000),(-1,1000),(1000,0)])
def test_renderer_keeps_invalid_interval_guards(tmp_path,start,end):
    assert audio._render_black_frame_audio(source_media=tmp_path/'missing.wav',
        audio_path=tmp_path/'out.mp4',start_ms=start,end_ms=end)[0] is False
