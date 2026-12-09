"""Independent raw-audio forced choice for confusable subtitle entities.

The ordinary ASR/AGY/CPA transcript may already have seen nearby chat.  It is
therefore ineligible to arbitrate a conflict between that chat and a proper
name.  This module renders a short audio-only (black-frame) clip and asks a
sandboxed AGY High job to choose among canonical entities from the syllables.
Every result is hash-bound; uncertainty fails closed in the caller.
"""

from __future__ import annotations


from src.autoslice.evidence_identity import file_sha256 as _evidence_file_sha256

import hashlib
import json
import math
import os
from pathlib import Path
import stat
import subprocess

# 保留 urllib.request 导入：F21 的 fallback 单测通过
# ``monkeypatch.setattr(verifier_module.urllib.request, "urlopen", ...)``
# 打在这个模块可见的 urllib 上；真正的请求在 agy_gemini_client 里发出，
# 两边引用的是同一个 urllib.request 模块对象，所以 patch 依然生效。
import urllib.request  # noqa: F401 - keeps the F21 urlopen monkeypatch seam
from typing import Any, Mapping

from src.autoslice import agy_gemini_client  # noqa: F401
from src.autoslice.audio_cache_io import atomic_write
from src.autoslice.acoustic_witness_protocol import WITNESS_SCHEMA  # noqa: F401
from src.autoslice import entity_audio_gemini_web as _gemini_web
from src.autoslice.entity_audio_gemini_web import _EntityProviderOutcome  # noqa: F401


ENTITY_AUDIO_AGY_MODEL_ENV = "ENTITY_AUDIO_AGY_MODEL"
ENTITY_AUDIO_MODEL = os.environ.get(
    ENTITY_AUDIO_AGY_MODEL_ENV, agy_gemini_client.DEFAULT_AGY_FLASH_HIGH
)

ENTITY_AUDIO_API_MODEL_ENV = "ENTITY_AUDIO_GEMINI_API_MODEL"
ENTITY_AUDIO_API_MODEL_DEFAULT = "gemini-3.6-flash"





ENTITY_AUDIO_DISABLE_AGY_ENV = "ENTITY_AUDIO_DISABLE_AGY"

ENTITY_AUDIO_GEMINI_WEB_ENABLED_ENV = _gemini_web.ENTITY_AUDIO_GEMINI_WEB_ENABLED_ENV
ENTITY_AUDIO_GEMINI_WEB_MODEL_ENV = _gemini_web.ENTITY_AUDIO_GEMINI_WEB_MODEL_ENV
ENTITY_AUDIO_GEMINI_WEB_COMMAND_ENV = _gemini_web.ENTITY_AUDIO_GEMINI_WEB_COMMAND_ENV
ENTITY_AUDIO_GEMINI_WEB_PYTHON_ENV = _gemini_web.ENTITY_AUDIO_GEMINI_WEB_PYTHON_ENV
ENTITY_AUDIO_GEMINI_WEB_PROFILE_ENV = _gemini_web.ENTITY_AUDIO_GEMINI_WEB_PROFILE_ENV
ENTITY_AUDIO_GEMINI_WEB_BROWSER_ENV = _gemini_web.ENTITY_AUDIO_GEMINI_WEB_BROWSER_ENV
ENTITY_AUDIO_GEMINI_WEB_USER_ENV = _gemini_web.ENTITY_AUDIO_GEMINI_WEB_USER_ENV









WITNESS_PROMPT_CONTRACT = "candidate-free-toneless-pinyin-neutral-length.v3"


def _sha256(path: Path) -> str:
    digest = _evidence_file_sha256(path)
    return digest


def _json_sha256(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _write_execution_diagnostic(path: Path, payload: Mapping[str, Any]) -> None:
    """Best-effort metadata only; never a new provider or quality gate."""
    try:
        raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        if path.exists():
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                return
        atomic_write(path, raw)
    except (OSError, ValueError):
        # Original raw logs and acceptance still follow their existing contracts.
        return


def _validate_cropped_audio_media(
    audio_path: Path, *, expected_duration_ms: int,
) -> tuple[bool, str]:
    """Decode-probe the generated short attachment, without judging its speech.

    A successful FFmpeg exit can leave an empty MP4.  Positive, decodable
    audio/video frames and the requested duration are prerequisites to asking
    a witness, not evidence that any proposed subtitle is correct.  Silence
    remains valid: inaudible-target decisions depend on preserving it.
    """
    try:
        info = audio_path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
            return False, "audio witness attachment is not a nonempty regular file"
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-count_frames", "-show_entries",
                "stream=codec_type,width,height,duration,sample_rate,channels,nb_read_frames",
                "-of", "json", str(audio_path),
            ],
            check=False, capture_output=True, text=True,
            stdin=subprocess.DEVNULL, timeout=30,
        )
        if probe.returncode != 0 or probe.stderr.strip():
            return False, "audio witness attachment decode probe failed"
        payload = json.loads(probe.stdout)
        streams = payload.get("streams") if isinstance(payload, dict) else None
        if not isinstance(streams, list) or len(streams) != 2:
            return False, "audio witness attachment requires audio and black video streams"
        audio = [row for row in streams if isinstance(row, dict) and row.get("codec_type") == "audio"]
        video = [row for row in streams if isinstance(row, dict) and row.get("codec_type") == "video"]
        if len(audio) != 1 or len(video) != 1:
            return False, "audio witness attachment stream roles are invalid"
        sample_rate = int(audio[0]["sample_rate"])
        if sample_rate <= 0 or int(audio[0]["channels"]) <= 0:
            return False, "audio witness attachment has no valid audio format"
        if int(video[0]["width"]) <= 0 or int(video[0]["height"]) <= 0:
            return False, "audio witness attachment has no valid video dimensions"
        # The generated black video is 10 fps; permit at most its frame
        # quantum or two AAC frames for encoder padding, not arbitrary tails.
        tolerance_ms = max(100.0, 2 * 1024 * 1000 / sample_rate)
        for row in (audio[0], video[0]):
            duration_ms = float(row["duration"]) * 1000
            if (
                int(row["nb_read_frames"]) <= 0
                or not math.isfinite(duration_ms)
                or duration_ms <= 0
                or abs(duration_ms - expected_duration_ms) > tolerance_ms
            ):
                return False, "audio witness attachment is empty or duration-mismatched"
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        return False, "audio witness attachment validation was unavailable or malformed"
    return True, ""


def _crop_black_frame_audio(
    *,
    source_media: Path,
    audio_path: Path,
    start_ms: int,
    end_ms: int,
) -> tuple[bool, str]:
    """The narrow witness keeps its existing thirty-second request contract."""
    if not 0 < end_ms - start_ms <= 30_000:
        return False, "audio witness crop interval or output path is invalid"
    return _render_black_frame_audio(source_media=source_media, audio_path=audio_path,
                                     start_ms=start_ms, end_ms=end_ms)


def _render_black_frame_audio(
    *, source_media: Path, audio_path: Path, start_ms: int, end_ms: int,
) -> tuple[bool, str]:
    """Encode a validated range while retaining the local media validator seam."""
    from .range_audio_render import render_black_frame_audio
    return render_black_frame_audio(
        source_media=source_media, audio_path=audio_path, start_ms=start_ms, end_ms=end_ms,
        validate_media=_validate_cropped_audio_media,
    )


def _source_stat_binding(path: Path) -> tuple[int, int, int, int, int, int, int]:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("source media must be a regular non-symlink file")
    return (
        int(info.st_dev),
        int(info.st_ino),
        int(info.st_mode),
        int(info.st_uid),
        int(info.st_size),
        int(info.st_mtime_ns),
        int(info.st_ctime_ns),
    )
