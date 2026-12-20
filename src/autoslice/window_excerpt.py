"""The one cut of a doubt window's audio, shared by the two media-host tools that listen to windows
(assets/manual_lane/remote/listen_windows.py and witness_windows.py).

Several callers (the MAI and MOSS witnesses of one pass, which run at the same time) share one OUTDIR/audio/<win>.mp3.  A file
that ffmpeg writes under its final name is empty until ffmpeg has written it, so a reader (a sha256, an upload) can meet
an empty or half-written file, and a result heard from it is stored under the wrong audio.  The cut is therefore written to
a name only this call knows and renamed onto the final name (os.replace is atomic: a reader sees the whole old file or the
whole new one), and a cut that comes out empty is an error the caller records for that window, never an audio to send.
"""
from __future__ import annotations

import os
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import TypedDict

EXCERPT_EMPTY = "EXCERPT_EMPTY"


class Window(TypedDict):
    """What the cut reads of a doubt window: its name and its [start, end] in seconds of the clip."""
    win: str
    audio: Sequence[float]


class EmptyExcerpt(RuntimeError):
    """ffmpeg succeeded but wrote no audio (the window lies outside the cut)."""
    reason_code = EXCERPT_EMPTY


def excerpt(win: Window, cut: Path, audio_dir: Path, *, tempo: float = 1.0) -> Path:
    """Cut win["audio"] of `cut` to mono 16 kHz 64k mp3 as audio_dir/<win>.mp3 and return that path."""
    a, b = win["audio"]
    out = audio_dir / f"{win['win']}.mp3"
    tmp = audio_dir / f".{win['win']}.{os.getpid()}.{uuid.uuid4().hex}.mp3"     # the suffix tells ffmpeg the format
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}",
           "-i", str(cut), "-vn", "-ac", "1", "-ar", "16000"]
    if tempo != 1.0:
        cmd += ["-af", f"atempo={tempo}"]
    cmd += ["-b:a", "64k", str(tmp)]
    try:
        subprocess.run(cmd, check=True)
        if not tmp.exists() or tmp.stat().st_size == 0:
            raise EmptyExcerpt(f"{win['win']}: ffmpeg wrote no audio for {a:.3f}-{b:.3f} s of {cut}")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
