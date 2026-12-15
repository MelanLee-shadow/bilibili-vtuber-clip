"""Offline tests for the optional replay command. No account or yt-dlp install needed."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fetch_replay.py"
spec = importlib.util.spec_from_file_location("fetch_replay", SCRIPT)
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)
BV = "BV" + "0" * 10


def test_page_needs_unambiguous_match():
    pages = [{"page": 2, "cid": 20}, {"page": 1, "cid": 10}]
    bv, part = replay.source(f"https://www.bilibili.com/video/{BV}/?p=2&t=5")
    assert bv == BV
    assert replay.select_page(pages, part, 20)["cid"] == 20
    assert replay.select_page(pages, None, 10)["page"] == 1
    for part, cid in [(None, None), (2, 10), (3, None)]:
        with pytest.raises(ValueError):
            replay.select_page(pages, part, cid)
    for url in [f"https://www.bilibili.com/video/{BV}?p=1&p=2", f"https://example.org/video/{BV}"]:
        with pytest.raises(ValueError):
            replay.source(url)


def test_source_limit_does_not_download_a_smaller_track(tmp_path):
    with pytest.raises(ValueError, match="匿名视频列表没有"):
        replay.fetch({"video": [{"width": 1280, "height": 720}]}, "", 0, 12, tmp_path, {})


def test_media_retries_are_per_track_and_do_not_log_urls(monkeypatch, tmp_path):
    track = dict(id=80, codecs="avc", baseUrl="https://upos-example.akamaized.net/main",
                 backupUrl=["file:///bad", "https://cdn.bilivideo.com/spare?temporary=1"])
    requests = []

    def run(command, **kwargs):
        assert "https:" not in str(command)
        if "input" in kwargs:
            manifest = kwargs["input"].decode()
            requests.append(manifest)
            if len(requests) == 1:
                return subprocess.CompletedProcess(command, 1, stderr=b"HTTP error 403")
        return subprocess.CompletedProcess(command, 0, stderr=b"")

    monkeypatch.setattr(replay.subprocess, "run", run)
    monkeypatch.setattr(replay, "probe", lambda *args: {"video": {"width": 1920}})
    attempts = []
    replay.fetch_track("video", [track], "https://www.bilibili.com/", 7, 12, tmp_path / "v.mp4", attempts)
    assert len(requests) == 2
    assert "/main" in requests[0] and "/spare" in requests[1]
    assert all("inpoint 7\noutpoint 19" in m for m in requests)
    assert attempts[0]["failure"] == "HTTP 403" and "failure" not in attempts[1]
    assert "https" not in json.dumps(attempts)


@pytest.mark.parametrize("width,start,length", [(1280, "0", "12"), (1920, "1", "12"), (1920, "0", "6")])
def test_probe_rejects_low_res_shift_or_truncation(monkeypatch, width, start, length):
    stream = dict(codec_type="video", width=width, height=1080, start_time=start, duration=length,
                  avg_frame_rate="30/1", codec_name="h264")
    monkeypatch.setattr(replay.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
        [], 0, stdout=json.dumps({"streams": [stream]})))
    with pytest.raises(ValueError):
        replay.probe("sample.mp4", 12)


def test_existing_directory_is_never_reused(tmp_path):
    original = tmp_path / "replay.mp4"
    original.write_bytes(b"fixed")
    result = subprocess.run([sys.executable, SCRIPT, BV, "--out", tmp_path], capture_output=True)
    assert result.returncode != 0 and original.read_bytes() == b"fixed"
    assert not (tmp_path / "source.json").exists()
