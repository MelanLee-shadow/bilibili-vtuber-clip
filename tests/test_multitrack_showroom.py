"""Tests for Mechanism 2: generic data-driven multi-track audio comparison showroom."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import multitrack_showroom as cli_tool
from src.autoslice.manual_lane.multitrack_showroom import (
    SCHEMA_VERSION,
    ShowroomError,
    assert_showroom_invariants,
    build_quick_manifest,
    build_showroom,
    load_manifest,
    parse_manifest,
    render_showroom_html,
)


def _sample_manifest(tmp_path: Path) -> Path:
    src_dir = tmp_path / "inputs"
    src_dir.mkdir()
    (src_dir / "raw.wav").write_bytes(b"RIFF0000WAVEfmt ")
    (src_dir / "base.wav").write_bytes(b"RIFF0001WAVEfmt ")
    (src_dir / "cand.wav").write_bytes(b"RIFF0002WAVEfmt ")
    (src_dir / "solo.mp3").write_bytes(b"ID3-solo-track")

    doc = {
        "schema": SCHEMA_VERSION,
        "title": "分离音轨对比试听台（通用样例）",
        "subtitle": "原录播 / 基线 / 候选对比",
        "notice": "示例说明横幅",
        "meta_line": "测试批次 v1",
        "mount_panels": [
            {
                "title": "回归汇总面板",
                "items": [{"label": "覆盖段落", "value": "2 段"}, {"label": "黑洞窗", "value": "0 窗"}],
            }
        ],
        "kpi_cards": [
            {"label": "通过率", "value": "2 / 2", "tone": "good"},
            {"label": "退步项", "value": "0", "tone": "default"},
        ],
        "segments": [
            {
                "id": "seg_01",
                "title": "双人重叠测试段",
                "badge": "样例 1",
                "meta": "00:05.0 – 00:12.0",
                "filter_tags": ["已修复", "重叠"],
                "listen_guide": "对比基线与候选的串音压制与人声保真。",
                "notes": [{"label": "互杀黑洞", "value": "基线 1 → 候选 0", "tone": "ok"}],
                "kpis": [{"text": "全部通过", "tone": "good"}],
                "voices": [
                    {
                        "name": "主讲人声道",
                        "summary": "原录播 -18.0 dB → 候选 -18.4 dB",
                        "tracks": [
                            {"label": "原录播", "kind": "raw", "src": "inputs/raw.wav", "metric": "-18.0 dB"},
                            {"label": "基线", "kind": "baseline", "src": "inputs/base.wav", "metric": "-22.1 dB"},
                            {"label": "候选", "kind": "candidate", "src": "inputs/cand.wav", "metric": "-18.4 dB"},
                        ],
                    }
                ],
                "checks": [
                    {
                        "name": "主讲人声保真",
                        "detail": "5.0–8.0s",
                        "baseline": "-22.1 dB",
                        "candidate": "-18.4 dB",
                        "status": "fixed",
                        "note": "候选恢复人声饱满度",
                    }
                ],
            },
            {
                "id": "seg_02",
                "title": "独立嘉宾轨试听段",
                "badge": "样例 2",
                "filter_tags": ["保持通过"],
                "voices": [
                    {
                        "name": "嘉宾声道",
                        "tracks": [{"label": "独立分离轨", "kind": "solo", "src": "inputs/solo.mp3", "metric": "-20.0 dB"}],
                    }
                ],
            },
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path


def test_build_manifest_cli_generates_portable_showroom_and_passes_js_check(tmp_path: Path, capsys):
    manifest_path = _sample_manifest(tmp_path)
    out_dir = tmp_path / "showroom_out"
    rc = cli_tool.main(["build", "--manifest", str(manifest_path), "--out-dir", str(out_dir)])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["segment_count"] == 2
    assert summary["track_count"] == 4
    assert summary["check_count"] == 1
    assert summary["verified_preload_none_audio_tags"] == 4
    assert (out_dir / "summary.json").is_file()
    copied_audio = list((out_dir / "audio").iterdir())
    assert len(copied_audio) == 4

    page = (out_dir / "index.html").read_text(encoding="utf-8")
    assert assert_showroom_invariants(page, expected_audio=4) == 4
    assert "回归汇总面板" in page and "双人重叠测试段" in page and "已修复（1）" in page
    assert "prefers-color-scheme: dark" in page and 'id="bTheme"' in page and 'id="oRate"' in page
    # Exclusive playback & Space shortcut present
    assert "document.addEventListener('play'" in page and "e.key === ' '" in page
    scripts = re.findall(r"<script>(.*?)</script>", page, flags=re.S)
    assert len(scripts) == 1
    if shutil.which("node") is None:
        pytest.skip("node binary not found in PATH")
    assert subprocess.run(["node", "--check"], input=scripts[0].encode("utf-8"), check=False).returncode == 0


def test_quick_cli_generates_solo_audition_page_without_manifest(tmp_path: Path, capsys):
    mix = tmp_path / "mix.wav"
    t0 = tmp_path / "speaker_a.wav"
    t1 = tmp_path / "speaker_b.mp3"
    mix.write_bytes(b"mix-bytes")
    t0.write_bytes(b"a-bytes")
    t1.write_bytes(b"b-bytes")
    out_dir = tmp_path / "quick_out"
    rc = cli_tool.main([
        "quick",
        "--out-dir", str(out_dir),
        "--title", "快速三轨试听",
        "--track", f"混音={mix}",
        "--track", f"嘉宾A={t0}",
        "--track", f"嘉宾B={t1}",
    ])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["segment_count"] == 1 and summary["track_count"] == 3
    page = (out_dir / "index.html").read_text(encoding="utf-8")
    assert assert_showroom_invariants(page, expected_audio=3) == 3
    assert "track-mix" in page and "track-solo" in page
    assert "快速三轨试听" in page and "嘉宾A" in page and "嘉宾B" in page


def test_audio_modes_inline_symlink_and_trim_pad(tmp_path: Path, monkeypatch):
    manifest_path = _sample_manifest(tmp_path)
    manifest = load_manifest(manifest_path)

    # symlink mode
    sym_out = tmp_path / "sym"
    build_showroom(manifest, out_dir=sym_out, base_dir=manifest_path.parent, audio_mode="symlink")
    sym_files = list((sym_out / "audio").iterdir())
    assert len(sym_files) == 4 and all(p.is_symlink() for p in sym_files)

    # inline mode
    inl_out = tmp_path / "inl"
    build_showroom(manifest, out_dir=inl_out, base_dir=manifest_path.parent, audio_mode="inline")
    assert not (inl_out / "audio").exists()
    inl_html = (inl_out / "index.html").read_text(encoding="utf-8")
    assert inl_html.count("data:audio/") == 4

    # trim_pad invokes ffmpeg when start_s/end_s are provided
    wav = tmp_path / "full.wav"
    wav.write_bytes(b"RIFF-full")
    trim_manifest = parse_manifest({
        "schema": SCHEMA_VERSION,
        "title": "裁剪测试",
        "segments": [{
            "id": "s1",
            "title": "段落1",
            "voices": [{
                "name": "主轨",
                "tracks": [{"label": "候选", "kind": "candidate", "src": str(wav), "start_s": 2.0, "end_s": 5.0}],
            }],
        }],
    })
    ffmpeg_calls: list[list[str]] = []

    def fake_run(cmd, *, check=False):
        ffmpeg_calls.append(list(cmd))
        assert check is True
        Path(cmd[-1]).write_bytes(b"trimmed-wav")

    from src.autoslice.manual_lane import multitrack_showroom as ms_mod

    monkeypatch.setattr(ms_mod.subprocess, "run", fake_run)
    trim_out = tmp_path / "trimmed"
    build_showroom(trim_manifest, out_dir=trim_out, trim_pad=0.5)
    assert len(ffmpeg_calls) == 1
    assert "-ss" in ffmpeg_calls[0] and "1.500" in ffmpeg_calls[0] and "4.000" in ffmpeg_calls[0]


def test_xss_escaping_and_preload_invariant_assertions(tmp_path: Path):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    evil = '<script>alert("xss")</script>'
    manifest = parse_manifest({
        "schema": SCHEMA_VERSION,
        "title": evil,
        "subtitle": evil,
        "notice": evil,
        "mount_panels": [{"title": evil, "items": [{"label": evil, "value": evil}]}],
        "kpi_cards": [{"label": evil, "value": evil}],
        "segments": [{
            "id": "s1",
            "title": evil,
            "badge": evil,
            "listen_guide": evil,
            "filter_tags": [evil],
            "notes": [{"label": evil, "value": evil}],
            "voices": [{
                "name": evil,
                "summary": evil,
                "tracks": [{"label": evil, "src": str(wav), "metric": evil}],
            }],
            "checks": [{"name": evil, "detail": evil, "baseline": evil, "candidate": evil, "note": evil}],
        }],
    })
    html_text = render_showroom_html(manifest)
    assert '<script>alert("xss")</script>' not in html_text
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_text

    # Mechanical invariant rejects bad preload or autoplay
    with pytest.raises(AssertionError, match="preload"):
        assert_showroom_invariants('<audio controls preload="auto" src="a.wav"></audio>')
    with pytest.raises(AssertionError, match="preload"):
        assert_showroom_invariants('<audio controls preload="metadata" src="a.wav"></audio>')
    with pytest.raises(AssertionError, match="autoplay"):
        assert_showroom_invariants('<audio controls preload="none" autoplay src="a.wav"></audio>')
    with pytest.raises(AssertionError, match="missing preload"):
        assert_showroom_invariants('<audio controls src="a.wav"></audio>')


def test_invalid_inputs_raise_clean_errors(tmp_path: Path):
    with pytest.raises(ShowroomError):
        parse_manifest({"schema": "wrong.v9", "segments": []})
    with pytest.raises(ShowroomError):
        build_quick_manifest(title="空", track_specs=[])
    assert cli_tool.main(["quick", "--out-dir", str(tmp_path / "o"), "--title", "bad", "--track", "no-equals"]) == 2
