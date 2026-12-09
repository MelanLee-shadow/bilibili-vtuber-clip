"""Exercise native ASR through the real mixed-script CPA consumer."""

from __future__ import annotations


import pytest


def srt(text: str) -> str:
    return "1\n00:00:02,000 --> 00:00:04,500\n" + text + "\n"


def test_exact_crop_no_padding_and_truncated_source_refused(tmp_path):
    import math
    import shutil
    import struct
    import subprocess
    import wave
    from src.autoslice.native_foreign_witness import _extract_exact_mp3

    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg unavailable; no media validation claim")
    source = tmp_path / "source.wav"
    # Tone outside the target, silence inside it: a padded crop leaks the tone.
    values = [
        int(12000 * math.sin(2 * math.pi * 440 * n / 16000)) if n < 16000 else 0
        for n in range(48000)
    ]
    with wave.open(str(source), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(16000)
        f.writeframes(struct.pack("<" + "h" * len(values), *values))
    output = tmp_path / "target.mp3"
    _extract_exact_mp3(source, output, 1000, 2000)
    pcm = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(output),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-",
        ],
        stdin=subprocess.DEVNULL,
        timeout=20,
    )
    assert len(pcm) == 32000
    samples = struct.unpack("<" + "h" * (len(pcm) // 2), pcm)
    assert max(abs(x) for x in samples) == 0
    with pytest.raises(RuntimeError, match="decoded target duration mismatch"):
        _extract_exact_mp3(source, tmp_path / "truncated.mp3", 2500, 4000)
    assert not (tmp_path / "truncated.mp3").exists()
