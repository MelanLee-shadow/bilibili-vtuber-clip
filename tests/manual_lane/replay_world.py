"""A synthetic stream for the recording-gap rescue tests: band-limited noise "speech" with a wall clock, written to real FLV/MP4 files with
ffmpeg lavfi video, plus the recorder's danmaku xml.  No real recording is used.

Wall seconds are counted from `STREAM_START` (20:00:00 Beijing).  The replay is the live signal with a lead-in and with short
fillers inserted at known places (the replay's drift and its swallowed or extra seconds), so a test knows the true offset of every second.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from src.autoslice.manual_lane.discover_media import BEIJING
from src.autoslice.manual_lane.replay_job import Job, Rec
from src.autoslice.manual_lane import replay_rescue as _rescue
from src.autoslice.manual_lane.replay_rescue_config import HostConfig, Rules, load_rules

SR = 8000
ROOM = "22966160"
DATE = "2026-12-05"
STREAM_START = dt.datetime(2026, 12, 5, 20, 0, 0, tzinfo=BEIJING).timestamp()


def rules_for_test(**overrides: float) -> Rules:
    """The shipped rules with the sizes scaled to a few minutes of synthetic media."""
    base = load_rules()
    small = {"piece_seconds": 150.0, "overlap_seconds": 5.0, "min_replay_bytes_per_second": 500.0, "duration_slack_s": 3.0,
             "min_part_seconds": 20.0, "anchor_window_s": 20.0}
    return Rules(**{**base.__dict__, **small, **overrides})


def live(seconds: float, seed: int = 11) -> np.ndarray:
    """Seconds of band-limited noise (int16, 8 kHz): crisp to correlate, unlike a tone."""
    noise = np.random.default_rng(seed).normal(0.0, 1.0, int(seconds * SR) + 8)
    smooth = np.convolve(noise, np.ones(24) / 24, mode="valid")[: int(seconds * SR)]
    return (smooth / np.abs(smooth).max() * 12000).astype(np.int16)


def replay_of(signal: np.ndarray, lead: float, inserts: tuple[tuple[float, float], ...] = ()) -> np.ndarray:
    """The replay's audio: `lead` seconds of other noise, then `signal` with `(at, seconds)` fillers of other noise inserted at live second
    `at`: the replay's position of live second t is t + lead + the fillers inserted before it."""
    other = live(lead + sum(s for _, s in inserts) + 1, seed=99)
    parts, cursor, used = [other[: int(lead * SR)]], 0, int(lead * SR)
    for at, seconds in sorted(inserts):
        parts.append(signal[cursor: int(at * SR)])
        parts.append(other[used: used + int(seconds * SR)])
        used += int(seconds * SR)
        cursor = int(at * SR)
    parts.append(signal[cursor:])
    return np.concatenate(parts)


def write_media(path: Path, audio: np.ndarray, *, fmt: str = "flv", broken: bool = False, gop: int = 10) -> Path:
    """Video (lavfi test pattern, a keyframe every `gop` frames = every gop/10 seconds: a second by default) and the audio, as `fmt`; returns `path`."""
    seconds = len(audio) / SR
    command = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds:.3f}",
               "-f", "s16le", "-ar", str(SR), "-ac", "1", "-i", "-", "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "ultrafast",
               "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest",
               "-f", fmt, "-y", str(path)]
    run = subprocess.run(command, input=audio.tobytes(), capture_output=True, check=False)
    assert run.returncode == 0, run.stderr.decode()
    if broken:
        data = bytearray(path.read_bytes())
        middle = len(data) // 2
        data[middle: middle + 4000] = bytes(range(256)) * 15 + bytes(160)
        path.write_bytes(bytes(data))
    return path


_WORLD_MEDIA = pytest.StashKey[dict[tuple[bytes, str, bool, int], Path]]()


def world_writer(request, tmp_path_factory):
    """Imported world fixtures run once per test module. Share only their private encodings within this pytest session."""
    encoded = request.session.stash.setdefault(_WORLD_MEDIA, {})

    def write(path: Path, audio: np.ndarray, *, fmt="flv", broken=False, gop=10) -> Path:
        key = (hashlib.sha256(audio.tobytes()).digest(), fmt, broken, gop)
        if key not in encoded:
            source = tmp_path_factory.mktemp("encoded") / path.name
            encoded[key] = write_media(source, audio, fmt=fmt, broken=broken, gop=gop)
        # Each module owns its files and writes its own XML, even for identical audio.
        return shutil.copyfile(encoded[key], path)

    return write


def stem_for(seconds: float) -> str:
    return f"{ROOM}_{dt.datetime.fromtimestamp(STREAM_START + seconds, BEIJING):%Y%m%d-%H-%M-%S}"


def write_xml(path: Path, start_wall: float, rows: list[tuple[float, str]]) -> Path:
    """A recorder xml opened at `start_wall` with `(relative seconds, text)` danmaku rows."""
    opened = dt.datetime.fromtimestamp(start_wall, BEIJING).isoformat(timespec="microseconds").replace("000+", "0000+")
    body = "".join(f'  <d p="{t:.5f},1,25,16777215,{int((start_wall + t) * 1000)},0,0,0" user="u" raw="[[0,1,25,16777215,{int((start_wall + t) * 1000)}]]">{text}</d>\n'
                   for t, text in rows)
    path.write_text(f'<?xml version="1.0" encoding="utf-8"?>\n<i>\n  <BililiveRecorder version="2.20.0" start_time="{opened}" />\n{body}</i>\n',
                    encoding="utf-8")
    return path


def rec(name: str, path: Path, *, seconds: float | None, fragmented: bool = False, opened: float | None = None,
        closed: float | None = None, stub: bool = False) -> Rec:
    return Rec(name, str(path), stub, fragmented, opened, closed, None if fragmented else seconds)


def job_for(tmp: Path, recordings: tuple[Rec, ...], targets: tuple[tuple[float, float], ...], *, config: HostConfig,
            rules: Rules | None = None, stream: tuple[float | None, float | None] = (STREAM_START, STREAM_START + 700.0)) -> Job:
    return Job(job_id="t1", date=DATE, room=ROOM, landing_dir=str(tmp / "landing"), work_dir=str(tmp / "work"),
               targets=tuple((STREAM_START + a, STREAM_START + b) for a, b in targets), stream=stream, min_gap_seconds=30.0,
               recordings=recordings, config=config, rules=rules or rules_for_test(), attempt=1)


BVID = "BV1testrepl1"        # twelve characters like a real upload id; the letter l keeps it out of the public exporter's real-id pattern


def listing(duration: float, bvid: str = BVID, hour: int = 20) -> list[dict]:
    return [{"bvid": bvid, "title": f"【直播回放】测试 2026年12月05日{hour}点场", "duration": int(duration)}]


def lister(entries: list[dict], *, complete: bool = True, asked: list | None = None):
    """A series lister (replay_rescue.Lister: `(series, stream_start)`) that answers `entries`; `asked` collects the calls."""
    def read(series, stop_before=0.0):
        if asked is not None:
            asked.append((series, stop_before))
        listing = getattr(_rescue, "Listing", None)         # an older tool's lister returned the bare list
        return listing(entries, complete) if listing is not None else entries
    return read


def journal(path: Path, stem: str, *, seconds: float, opened: float, closed: float) -> Path:
    """The recorder's webhook journal with one FileClosed event of `stem` (media `seconds`, opened and closed at wall seconds from STREAM_START)."""
    at = lambda t: dt.datetime.fromtimestamp(STREAM_START + t, BEIJING).isoformat(timespec="milliseconds")
    event = {"EventType": "FileClosed", "EventData": {"RoomId": int(ROOM), "RelativePath": f"{ROOM}/{DATE}/{stem}.flv", "Duration": seconds,
                                                      "FileOpenTime": at(opened), "FileCloseTime": at(closed)}}
    path.write_text(json.dumps(event) + "\n", encoding="utf-8")
    return path


def dump(path: Path, doc: object) -> Path:
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path
