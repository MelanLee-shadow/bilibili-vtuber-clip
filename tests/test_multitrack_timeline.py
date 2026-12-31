"""Tests for the standalone multi-track waveform timeline review generator."""

from __future__ import annotations

import json
import math
import re
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from scripts import multitrack_timeline as timeline_cli
from src.autoslice.manual_lane.multitrack_timeline import (
    EXPORT_SCHEMA,
    INPUT_SCHEMA,
    PEAKS_PER_SEC,
    TEMPLATE_PATH,
    assert_html_audio_invariants,
    extract_wav_peaks,
    validate_export_payload,
)


def _write_synth_wav(
    path: Path,
    duration_s: float,
    *,
    sample_rate: int = 8000,
    channels: int = 1,
    amplitude: float = 0.5,
    freq_hz: float = 440.0,
    burst_window: tuple[float, float] | None = None,
) -> Path:
    nframes = int(round(duration_s * sample_rate))
    frames = bytearray()
    for i in range(nframes):
        t = i / float(sample_rate)
        amp = amplitude
        if burst_window is not None and not (burst_window[0] <= t < burst_window[1]):
            amp = 0.0
        val = int(round(max(-1.0, min(1.0, amp * math.sin(2.0 * math.pi * freq_hz * t))) * 32767))
        sample_bytes = struct.pack("<h", val)
        frames.extend(sample_bytes * channels)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _extract_inline_scripts(html_text: str) -> list[str]:
    return re.findall(r"<script\b[^>]*>(.*?)</script>", html_text, flags=re.DOTALL | re.IGNORECASE)


def test_extract_wav_peaks_precision_and_boundaries(tmp_path: Path) -> None:
    # 2.0s audio: silent [0, 1.0s), loud [1.0s, 2.0s)
    burst_wav = _write_synth_wav(
        tmp_path / "burst.wav",
        2.0,
        sample_rate=8000,
        channels=2,
        amplitude=0.8,
        burst_window=(1.0, 2.0),
    )
    peaks, dur = extract_wav_peaks(burst_wav, peaks_per_sec=PEAKS_PER_SEC)
    assert dur == pytest.approx(2.0, abs=1e-3)
    assert len(peaks) == 2 * PEAKS_PER_SEC
    first_half_max = max(peaks[: PEAKS_PER_SEC - 2])
    second_half_max = max(peaks[PEAKS_PER_SEC + 2 :])
    assert first_half_max == 0
    assert second_half_max >= 200

    # Empty 0-frame WAV
    empty_wav = _write_synth_wav(tmp_path / "empty.wav", 0.0)
    empty_peaks, empty_dur = extract_wav_peaks(empty_wav)
    assert empty_peaks == b""
    assert empty_dur == 0.0

    # Very short 0.02s WAV
    short_wav = _write_synth_wav(tmp_path / "short.wav", 0.02, amplitude=0.6)
    short_peaks, short_dur = extract_wav_peaks(short_wav)
    assert short_dur == pytest.approx(0.02, abs=1e-3)
    assert len(short_peaks) >= 1
    assert max(short_peaks) > 0


def test_build_2_tracks_with_mix_and_xss_escaping(tmp_path: Path) -> None:
    wav_a = _write_synth_wav(tmp_path / "spk_a.wav", 4.0, freq_hz=330.0)
    wav_b = _write_synth_wav(tmp_path / "spk_b.wav", 4.0, freq_hz=520.0)
    wav_mix = _write_synth_wav(tmp_path / "mix.wav", 4.0, freq_hz=440.0)

    xss_probe = "</script><img src=x onerror=alert(1)>"
    manifest_path = tmp_path / "timeline_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema": INPUT_SCHEMA,
                "title": f"Demo {xss_probe}",
                "subtitle": "2-track test",
                "segment_s": 2,
                "mix_track": {"id": "mix", "name": "Mix Bus", "audio_path": wav_mix.name},
                "tracks": [
                    {"id": "spk_a", "name": f"Speaker A {xss_probe}", "audio_path": wav_a.name},
                    {
                        "id": "spk_b",
                        "name": "Speaker B",
                        "audio_path": wav_b.name,
                        "color": "#1d5ec4",
                    },
                ],
                "cues": [
                    {
                        "id": "c1",
                        "track_id": "spk_a",
                        "start_s": 0.2,
                        "end_s": 1.4,
                        "text": f"Hello {xss_probe}",
                        "flags": ["overlap"],
                        "note": f"note {xss_probe}",
                    },
                    {
                        "id": "c2",
                        "track_id": "spk_b",
                        "start_s": 1.5,
                        "end_s": 3.2,
                        "text": "Second line",
                        "flags": ["unclear"],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    out_dir = tmp_path / "site_2trk"
    rc = timeline_cli.main(["build", "--manifest", str(manifest_path), "--out-dir", str(out_dir)])
    assert rc == 0

    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert_html_audio_invariants(index_html)
    assert len(re.findall(r"<audio\b[^>]*>", index_html)) == 3
    assert xss_probe not in index_html
    assert "\\u003c/script\\u003e" in index_html
    assert (out_dir / "audio" / "mix_mix.wav").is_file()
    assert (out_dir / "audio" / "track1_spk_a.wav").is_file()
    assert (out_dir / "audio" / "track2_spk_b.wav").is_file()


def test_quick_4_tracks_with_srt(tmp_path: Path) -> None:
    wavs = [
        _write_synth_wav(tmp_path / f"v{i}.wav", 3.0, freq_hz=240.0 + i * 70.0)
        for i in range(1, 5)
    ]
    srt_path = tmp_path / "prefill.srt"
    srt_path.write_text(
        "\n".join(
            [
                "1",
                "00:00:00,100 --> 00:00:01,200",
                "[Alpha] Opening line",
                "",
                "2",
                "00:00:01,300 --> 00:00:02,600",
                "Gamma: Reply line",
            ]
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "site_4trk"
    rc = timeline_cli.main(
        [
            "quick",
            "--out-dir",
            str(out_dir),
            "--title",
            "Four Track Session",
            "--track",
            f"Alpha={wavs[0]}",
            "--track",
            f"Beta={wavs[1]}",
            "--track",
            f"Gamma={wavs[2]}",
            "--track",
            f"Delta={wavs[3]}",
            "--srt",
            str(srt_path),
            "--segment-s",
            "15",
        ]
    )
    assert rc == 0
    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert_html_audio_invariants(index_html)
    assert len(re.findall(r"<audio\b[^>]*>", index_html)) == 4
    assert "Opening line" in index_html
    assert "Reply line" in index_html
    assert '"track_id":"track_3"' in index_html


def test_assert_html_audio_invariants_rejects_violations() -> None:
    with pytest.raises(AssertionError, match="preload='none'"):
        assert_html_audio_invariants('<audio src="audio/a.wav"></audio>')
    with pytest.raises(AssertionError, match="autoplay"):
        assert_html_audio_invariants('<audio preload="none" autoplay src="audio/a.wav"></audio>')
    with pytest.raises(AssertionError, match="preload='auto'"):
        assert_html_audio_invariants(
            '<audio preload="none" src="audio/a.wav"></audio><script>x.preload="metadata"</script>'
        )
    with pytest.raises(AssertionError, match="CDN"):
        assert_html_audio_invariants(
            '<audio preload="none" src="audio/a.wav"></audio>'
            '<script src="https://cdn.example.com/a.js"></script>'
        )


def test_validate_export_payload_and_cli(tmp_path: Path) -> None:
    valid_export = {
        "schema": EXPORT_SCHEMA,
        "title": "Sample Session",
        "storage_key": "multitrack-timeline-v1-abcdef123456",
        "tracks": [
            {"id": "t1", "name": "Speaker 1"},
            {"id": "t2", "name": "Speaker 2"},
        ],
        "segments": [
            {"index": 0, "start_s": 0.0, "end_s": 15.0, "complete": True, "touched": True},
        ],
        "rows": [
            {
                "id": "m1",
                "track_id": "t1",
                "start_s": 1.0,
                "end_s": 4.2,
                "text": "Merged sentence",
                "deleted": False,
                "overlap": False,
                "unclear": False,
                "note": "checked",
                "parts": [
                    {
                        "id": "c1",
                        "track_id": "t1",
                        "start_s": 1.0,
                        "end_s": 2.0,
                        "text": "Merged",
                        "deleted": False,
                        "overlap": False,
                        "unclear": False,
                        "note": "",
                    },
                    {
                        "id": "c2",
                        "track_id": "t1",
                        "start_s": 2.4,
                        "end_s": 4.2,
                        "text": "sentence",
                        "deleted": False,
                        "overlap": False,
                        "unclear": False,
                        "note": "",
                    },
                ],
            }
        ],
    }
    assert validate_export_payload(valid_export) == []
    good_file = tmp_path / "good.json"
    good_file.write_text(json.dumps(valid_export), encoding="utf-8")
    assert timeline_cli.main(["validate", "--export", str(good_file)]) == 0

    bad_export = json.loads(json.dumps(valid_export))
    bad_export["rows"][0]["start_s"] = 5.0
    bad_export["rows"][0]["end_s"] = 2.0
    bad_export["rows"][0]["track_id"] = "unknown_track"
    bad_export["rows"][0]["overlap"] = "yes"
    errors = validate_export_payload(bad_export)
    assert len(errors) >= 3

    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps(bad_export), encoding="utf-8")
    assert timeline_cli.main(["validate", "--export", str(bad_file)]) == 1

    wrong_schema = json.loads(json.dumps(valid_export))
    wrong_schema["schema"] = "wrong-v0"
    assert any("schema" in err for err in validate_export_payload(wrong_schema))


def test_template_inline_js_passes_node_check(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed")
    html_text = TEMPLATE_PATH.read_text(encoding="utf-8")
    scripts = _extract_inline_scripts(html_text)
    assert len(scripts) == 1
    js_file = tmp_path / "template_inline.js"
    js_file.write_text(scripts[0], encoding="utf-8")
    proc = subprocess.run([node_bin, "--check", str(js_file)], check=False, capture_output=True)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")


def test_shared_mix_single_vod_build_and_invariants(tmp_path: Path) -> None:
    mix_wav = _write_synth_wav(tmp_path / "shared_mix.wav", 5.0, freq_hz=410.0)
    manifest_path = tmp_path / "shared_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema": INPUT_SCHEMA,
                "title": "Single-VOD Shared Mix Demo",
                "subtitle": "3 speakers on 1 mix",
                "segment_s": 5,
                "shared_audio_path": mix_wav.name,
                "tracks": [
                    {"id": "host", "name": "Host"},
                    {"id": "g1", "name": "Guest One"},
                    {"id": "g2", "name": "Guest Two"},
                ],
                "cues": [
                    {
                        "id": "c1",
                        "track_id": "host",
                        "start_s": 0.2,
                        "end_s": 1.5,
                        "text": "Welcome everyone",
                    },
                    {
                        "id": "c2",
                        "track_id": "g1",
                        "start_s": 1.6,
                        "end_s": 3.0,
                        "text": "Glad to be here",
                    },
                    {
                        "id": "c3",
                        "track_id": "g2",
                        "start_s": 3.1,
                        "end_s": 4.6,
                        "text": "Let us start",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "site_shared"
    rc = timeline_cli.main(["build", "--manifest", str(manifest_path), "--out-dir", str(out_dir)])
    assert rc == 0
    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert_html_audio_invariants(index_html)
    assert len(re.findall(r"<audio\b[^>]*>", index_html)) == 1
    assert '"audio_source_mode":"shared_mix"' in index_html
    assert (out_dir / "audio" / "mix_mix.wav").is_file()


def test_from_clip_prefers_separated_tracks_then_falls_back_to_shared_mix(tmp_path: Path) -> None:
    clip_dir = tmp_path / "sample_clip"
    (clip_dir / "speaker" / "solo").mkdir(parents=True)
    (clip_dir / "subs").mkdir(parents=True)
    _write_synth_wav(clip_dir / "audio.wav", 4.0, freq_hz=300.0)
    _write_synth_wav(clip_dir / "speaker" / "solo" / "track0.wav", 4.0, freq_hz=360.0)
    _write_synth_wav(clip_dir / "speaker" / "solo" / "track1.wav", 4.0, freq_hz=520.0)

    (clip_dir / "speaker" / "single_vod_result.json").write_text(
        json.dumps(
            {
                "schema": "single-vod-result.v2",
                "host": "HostA",
                "classes_graph": ["HostA", "GuestB", "GuestC"],
                "rows": [
                    {
                        "idx": 0,
                        "start_ms": 100,
                        "end_ms": 1400,
                        "text": "Opening line",
                        "speaker": "HostA",
                        "margin": 0.92,
                        "host_llr": 3.4,
                    },
                    {
                        "idx": 1,
                        "start_ms": 1500,
                        "end_ms": 3200,
                        "text": "Mystery guest line",
                        "speaker": "__other__",
                        "margin": 0.21,
                        "host_llr": -1.8,
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (clip_dir / "speaker" / "persons.json").write_text(
        json.dumps(
            [
                {"start_s": 0.1, "end_s": 1.4, "text": "Opening line", "speaker": "主播", "person": "HostA"},
                {"start_s": 1.5, "end_s": 3.2, "text": "Mystery guest line", "speaker": "连线", "person": None},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    xss_probe = "</script><img src=x onerror=alert(1)>"
    (clip_dir / "subs" / "doubts.json").write_text(
        json.dumps(
            [
                {
                    "id": "d-1",
                    "cue_index": 0,
                    "start_s": 0.1,
                    "end_s": 1.4,
                    "final_text": "Opening line",
                    "candidates": [
                        {"text": "Opening line", "sources": ["bcut"]},
                        {"text": f"Alt {xss_probe}", "sources": ["jianying"]},
                    ],
                    "readings": {"bcut": "Opening line", "jianying": f"Alt {xss_probe}"},
                    "danmaku": [f"chat {xss_probe}"],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 1) With speaker/solo/track*.wav present -> MUST choose separated mode
    out_sep = tmp_path / "out_sep"
    rc_sep = timeline_cli.main(
        [
            "from-clip",
            "--clip-dir",
            str(clip_dir),
            "--out-dir",
            str(out_sep),
            "--people",
            "HostA,GuestB",
            "--title",
            "Multi-VOD Priority Test",
        ]
    )
    assert rc_sep == 0
    html_sep = (out_sep / "index.html").read_text(encoding="utf-8")
    assert_html_audio_invariants(html_sep)
    assert '"audio_source_mode":"separated"' in html_sep
    assert len(re.findall(r"<audio\b[^>]*>", html_sep)) == 3  # mix + 2 solo tracks
    assert xss_probe not in html_sep
    assert '"doubt_id":"d-1"' in html_sep
    assert '"readings":{' in html_sep
    assert '"danmaku":[' in html_sep

    # 2) Remove speaker/solo -> MUST fall back to shared_mix with 3 subtitle tracks
    shutil.rmtree(clip_dir / "speaker" / "solo")
    out_mix = tmp_path / "out_mix"
    rc_mix = timeline_cli.main(
        [
            "from-clip",
            "--clip-dir",
            str(clip_dir),
            "--out-dir",
            str(out_mix),
            "--people",
            "HostA,GuestB,GuestC",
            "--title",
            "Single-VOD Fallback Test",
        ]
    )
    assert rc_mix == 0
    html_mix = (out_mix / "index.html").read_text(encoding="utf-8")
    assert_html_audio_invariants(html_mix)
    assert '"audio_source_mode":"shared_mix"' in html_mix
    assert len(re.findall(r"<audio\b[^>]*>", html_mix)) == 1
    assert "未具名嘉宾，待确认" in html_mix


def test_export_srt_and_export_truth_and_speaker_label_compat(tmp_path: Path) -> None:
    from src.autoslice.manual_lane.multitrack_timeline_io import to_speaker_label_export

    review_doc = {
        "schema": EXPORT_SCHEMA,
        "audio_source_mode": "shared_mix",
        "title": "Export Test",
        "storage_key": "multitrack-timeline-v1-export123",
        "content_hash": "deadbeef1234",
        "exported_at": "2026-12-27T12:00:00Z",
        "tracks": [
            {"id": "track_1", "name": "HostAlpha"},
            {"id": "track_2", "name": "GuestBeta"},
            {"id": "track_3", "name": "GuestGamma"},
        ],
        "segments": [
            {"index": 0, "start_s": 0.0, "end_s": 15.0, "complete": True, "touched": True},
        ],
        "rows": [
            {
                "id": "r2",
                "track_id": "track_2",
                "track_name": "GuestBeta",
                "start_s": 2.5,
                "end_s": 4.0,
                "text": "Second half reassigned",
                "deleted": False,
                "overlap": True,
                "unclear": False,
                "note": "split from r1",
            },
            {
                "id": "r1",
                "track_id": "track_1",
                "track_name": "HostAlpha",
                "start_s": 1.0,
                "end_s": 2.5,
                "text": "First half host",
                "deleted": False,
                "overlap": False,
                "unclear": False,
                "note": "",
            },
            {
                "id": "r3",
                "track_id": "track_3",
                "track_name": "GuestGamma",
                "start_s": 4.2,
                "end_s": 5.0,
                "text": "Dropped noise",
                "deleted": True,
                "overlap": False,
                "unclear": False,
                "note": "system sound",
            },
        ],
    }
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(review_doc, ensure_ascii=False), encoding="utf-8")

    out_srt = tmp_path / "speaker.srt"
    out_persons = tmp_path / "persons.json"
    rc_srt = timeline_cli.main(
        [
            "export-srt",
            "--review",
            str(review_path),
            "--out-srt",
            str(out_srt),
            "--out-persons",
            str(out_persons),
            "--host",
            "HostAlpha",
        ]
    )
    assert rc_srt == 0
    srt_text = out_srt.read_text(encoding="utf-8")
    assert "[主播] First half host" in srt_text
    assert "[连线] Second half reassigned" in srt_text
    assert "Dropped noise" not in srt_text
    assert srt_text.index("First half host") < srt_text.index("Second half reassigned")

    persons = json.loads(out_persons.read_text(encoding="utf-8"))
    assert len(persons) == 2
    assert persons[0]["person"] == "HostAlpha"
    assert persons[0]["speaker"] == "主播"
    assert persons[1]["person"] == "GuestBeta"
    assert persons[1]["speaker"] == "连线"
    assert persons[1]["start_s"] == 2.5

    out_truth = tmp_path / "truth_rows.json"
    out_label = tmp_path / "label_export.json"
    rc_truth = timeline_cli.main(
        [
            "export-truth",
            "--review",
            str(review_path),
            "--cid",
            "test_clip_001",
            "--out",
            str(out_truth),
            "--out-label-export",
            str(out_label),
        ]
    )
    assert rc_truth == 0
    truth = json.loads(out_truth.read_text(encoding="utf-8"))
    assert truth["schema"] == "timeline-truth-v1"
    assert truth["cid"] == "test_clip_001"
    assert truth["audio_source_mode"] == "shared_mix"
    assert len(truth["source_review_sha256"]) == 64
    assert len(truth["rows"]) == 2
    assert truth["rows"][0]["start_ms"] == 1000
    assert truth["rows"][1]["speaker"] == "GuestBeta"
    assert truth["rows"][1]["flags"] == ["overlap"]

    compat = to_speaker_label_export(review_doc, "test_clip_001")
    assert compat["cues_version"] == "deadbeef1234"
    assert compat["exported_at"] == "2026-12-27T12:00:00Z"
    assert compat["labels"]["r1"]["in_cut"] is True
    assert compat["labels"]["r1"]["speaker"] == "HostAlpha"
    assert compat["labels"]["r3"]["in_cut"] is False
    assert json.loads(out_label.read_text(encoding="utf-8"))["labels"]["r2"]["speaker"] == "GuestBeta"
