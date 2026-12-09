"""Explicit MOSS/MAI exact-cue evidence for the existing foreign-script judge.

No candidate text crosses the ASR boundary. A native transcript is not an
independent language verdict or pinyin witness, and never authorizes mutation.
This capability is opt-in at the existing consumer, not a new production default.
"""

from __future__ import annotations


from concurrent.futures import Future
import os
from pathlib import Path
import subprocess
import tempfile
import threading

from src.autoslice.native_audio_budget_receipt import BudgetReceiptPersistenceError  # noqa: F401


# Share failures as well as successful acquisitions among current thread callers.
# The file lock below additionally serializes other processes' cache publishers.
_FLIGHTS_GUARD = threading.Lock()
_FLIGHTS: dict[tuple[int, str, str], Future] = {}


def _reset_flights_after_fork():
    global _FLIGHTS_GUARD, _FLIGHTS
    _FLIGHTS_GUARD, _FLIGHTS = threading.Lock(), {}


os.register_at_fork(after_in_child=_reset_flights_after_fork)


def _no_links(path: Path) -> None:
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("native witness path contains a symlink")


def _extract_exact_mp3(source: Path, output: Path, start_ms: int, end_ms: int) -> None:
    """Exact geometry, noninteractive FFmpeg and full decoded-duration check.

    The regular provider path adds acoustic padding. This explicit native path
    cannot ask a model to trim padding it never received markers for, so the
    submitted waveform is exactly the cue instead. No proportional text slicing.
    """
    _no_links(output)
    subprocess_env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "CPA_API_KEY",
            "AZURE_API_KEY",
            "AUTOSLICE_MOSS_API_KEY",
            "MOSS_API_KEY",
            "AUTOSLICE_MAI_API_KEY",
            "GEMINI_API_KEY",
            "GEMINI_API_KEY_2",
            "GEMINI_API_KEY_3",
        }
    }
    fd, name = tempfile.mkstemp(prefix=".native-exact-", suffix=".mp3", dir=output.parent)
    os.close(fd)
    temp = Path(name)
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-ss",
                f"{start_ms / 1000:.3f}",
                "-i",
                str(source),
                "-t",
                f"{(end_ms - start_ms) / 1000:.3f}",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "64k",
                "-y",
                str(temp),
            ],
            stdin=subprocess.DEVNULL,
            env=subprocess_env,
            capture_output=True,
            timeout=120,
        )
        if result.returncode:
            raise RuntimeError("WITNESS_AUDIO_EXTRACTION_FAILED")
        decoded = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(temp),
                "-f",
                "s16le",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-",
            ],
            stdin=subprocess.DEVNULL,
            env=subprocess_env,
            capture_output=True,
            timeout=30,
        )
        if (
            decoded.returncode
            or not decoded.stdout
            or abs(len(decoded.stdout) / 32 - (end_ms - start_ms)) > 50
        ):
            raise RuntimeError("WITNESS_AUDIO_EXTRACTION_FAILED: decoded target duration mismatch")
        _no_links(output)
        os.replace(temp, output)
    finally:
        temp.unlink(missing_ok=True)
