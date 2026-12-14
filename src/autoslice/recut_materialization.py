"""Transactional recut materialization, subtitle burn, and artifact binding.

This leaf module owns media-side effects and their fail-closed hash/stream
contracts. Discovery and editorial review remain outside it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Mapping

from .branding_intro import BrandingIntroError, prepend_branding_intro
from .channel_profile import load_channel_profile
from .cover_generation import _profile_fontsdir
from .shadow_review import _sha256
from .subtitle_rendering import (
    _escape_ffmpeg_filter_path,
    _write_sapphire_ass_from_srt,
)

ROOT = Path(__file__).resolve().parents[2]
CHANNEL_PROFILE = load_channel_profile(ROOT)
PROFILE_ID = CHANNEL_PROFILE.profile_id


MATERIALIZED_RECUT_SCHEMA_VERSION = "materialized-recut.v2"


SONG_STREAM_CONTRACT_SCHEMA_VERSION = "song-av-stream-contract.v1"

def _sha256_prefixed(path: Path) -> str:
    return "sha256:" + _sha256(path)

def _canonical_existing_path(path: Path | str) -> str:
    return str(Path(path).resolve(strict=True))

def _song_stream_contract() -> dict[str, object]:
    return {
        "schema_version": SONG_STREAM_CONTRACT_SCHEMA_VERSION,
        "input_video_stream_index": 0,
        "input_audio_stream_index": 0,
        "ffmpeg_maps": ["0:v:0", "0:a:0"],
        "output_stream_types": ["video", "audio"],
        "allow_additional_streams": False,
        "allow_subtitle_streams": False,
        "allow_data_streams": False,
        "allow_attachment_streams": False,
    }

def _write_bound_materialized_manifest(path: Path, payload: Mapping[str, object]) -> str:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return _sha256_prefixed(path)

def _video_dimensions(path: Path) -> tuple[int | None, int | None]:
    completed = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    parts = completed.stdout.strip().split(",")
    try:
        return int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return None, None


_BURN_REVISION_PATTERN = re.compile(r"^r[0-9a-f]{16}$")


def _versioned_burn_path(path: Path, burn_revision: str) -> Path:
    """Return a deterministic sibling for a typed successor burn.

    The unversioned names are the established first-burn contract.  A caller
    that is re-entering after a real text mutation opts into this namespace so
    that the historical ASS/video remain immutable and the existing-output
    guard still protects a repeated render of the same revision.
    """

    if _BURN_REVISION_PATTERN.fullmatch(burn_revision) is None:
        raise ValueError(f"invalid burn revision: {burn_revision!r}")
    return path.with_name(f"{path.stem}.burn-{burn_revision}{path.suffix}")

def _subtitle_fontsdir(media_path: Path | None) -> Path | None:
    lane_fonts = ROOT / "assets" / "manual_lane" / "fonts"
    if (lane_fonts / "ResourceHanRoundedCN-Heavy.ttf").is_file():
        return lane_fonts
    return _profile_fontsdir(media_path)


def _burn_preview_subtitles(
    materialized_recut: dict[str, object] | None,
    *,
    run_ffmpeg: bool,
    branding_intro: Mapping[str, object] | None = None,
    burn_revision: str | None = None,
) -> dict[str, object] | None:
    """Burn the recut subtitles into a preview render (shadow artifact, never published).

    ``branding_intro`` is the resolved delivery-time intro context from
    ``src.autoslice.branding_intro.require_branding_intro``.  Delivery entry
    points must pass it so the burned artifact — the exact bytes every later
    hash binding and upload manifest freezes — already carries the mandatory
    opening.  Preview/shadow callers leave it None.
    """

    if not materialized_recut or materialized_recut.get("status") != "MATERIALIZED":
        return materialized_recut
    media_path = Path(str(materialized_recut["media_path"]))
    subtitle_path = Path(str(materialized_recut["subtitle_path"]))
    record = dict(materialized_recut)
    strict_song_output = record.get("subtitle_source") == "external_lrc_global_shift"
    prebuilt_ass_value = record.get("subtitle_ass_path")
    if isinstance(prebuilt_ass_value, str) and prebuilt_ass_value:
        ass_path = Path(prebuilt_ass_value)
        burned_path = media_path.with_suffix(".burned-final-speaker.mp4")
        subtitle_style = str(
            record.get("subtitle_style")
            or f"{PROFILE_ID}-speaker-sapphire-host-white-guest-v2"
        )
    else:
        ass_path = media_path.with_suffix(".final-sapphire72.ass")
        burned_path = media_path.with_suffix(".burned-final-sapphire72.mp4")
        subtitle_style = f"{PROFILE_ID}-final-sapphire72"
    base_ass_path = ass_path
    base_burned_path = burned_path
    if burn_revision is not None:
        ass_path = _versioned_burn_path(base_ass_path, burn_revision)
        burned_path = _versioned_burn_path(base_burned_path, burn_revision)
    # A resumed render may read media from a historical run. Never let the
    # derived sibling paths replace that run's accepted or failed artifacts.
    # Callers must stage the media in their own fresh output directory first.
    generated_ass = not (isinstance(prebuilt_ass_value, str) and prebuilt_ass_value)
    existing_outputs = [
        path
        for path in (
            burned_path,
            *((ass_path,) if generated_ass or burn_revision is not None else ()),
        )
        if path.exists() or path.is_symlink()
    ]
    if existing_outputs:
        record["burned_preview"] = {
            "status": "FAILED",
            "path": str(burned_path),
            "ass_path": str(ass_path),
            "reason_code": "BURN_OUTPUT_ALREADY_EXISTS_PRESERVE_BASELINE",
            "existing_outputs": [str(path) for path in existing_outputs],
            **({"burn_revision": burn_revision} if burn_revision is not None else {}),
        }
        return record
    if not generated_ass:
        expected_ass_sha = (record.get("artifact_hashes") or {}).get("ass_sha256")
        actual_ass_sha = "sha256:" + _sha256(base_ass_path) if base_ass_path.is_file() else None
        if (
            actual_ass_sha is None
            or not isinstance(expected_ass_sha, str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", expected_ass_sha) is None
            or expected_ass_sha != actual_ass_sha
        ):
            record["burned_preview"] = {
                "status": "FAILED",
                "path": str(burned_path),
                "ass_path": str(ass_path),
                "reason_code": "PREBUILT_ASS_MISSING_OR_HASH_MISMATCH",
                **({"burn_revision": burn_revision} if burn_revision is not None else {}),
            }
            return record
        if burn_revision is not None:
            shutil.copyfile(base_ass_path, ass_path)
    else:
        _write_sapphire_ass_from_srt(subtitle_path, ass_path)
    if not run_ffmpeg:
        burned_path.write_bytes(b"dry-run burned preview placeholder\n")
        record["burned_preview"] = {
            "status": "DRY_RUN",
            "path": str(burned_path),
            "ass_path": str(ass_path),
            **({"burn_revision": burn_revision} if burn_revision is not None else {}),
        }
        if branding_intro is not None:
            record["burned_preview"]["branding_intro"] = {
                "status": "DRY_RUN_SKIPPED",
                "intro_id": str(branding_intro.get("intro_id") or ""),
            }
        return record
    escaped_subtitle = _escape_ffmpeg_filter_path(ass_path)
    fontsdir = _subtitle_fontsdir(media_path)
    sub = f"subtitles='{escaped_subtitle}'"
    if fontsdir is not None:
        sub += f":fontsdir='{_escape_ffmpeg_filter_path(fontsdir)}'"
    w, h = _video_dimensions(media_path)
    vertical = w is not None and h is not None and h > w
    if vertical:
        # Vertical stream (e.g. 1080x1920) → horizontal 1920x1080 for Bilibili:
        # center the vertical video, fill the sides with a scaled + blurred
        # copy of itself (pillarbox), then burn subtitles on the 16:9 frame so
        # the subtitle is sized/positioned for 1920x1080.
        fc = (
            ("[0:v:0]" if strict_song_output else "[0:v]") + "split=2[bg][fg];"
            "[bg]scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,gblur=sigma=24,eq=brightness=-0.06[bgb];"
            "[fg]scale=-2:1080[fgs];"
            "[bgb][fgs]overlay=(W-w)/2:0[pad];"
            f"[pad]{sub}[v]"
        )
        stream_args = (
            [
                "-map", "[v]", "-map", "0:a:0",
                "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1",
            ]
            if strict_song_output
            else ["-map", "[v]", "-map", "0:a?"]
        )
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(media_path),
            "-filter_complex", fc, *stream_args,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "copy", str(burned_path),
        ]
    else:
        stream_args = (
            [
                "-map", "0:v:0", "-map", "0:a:0",
                "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1",
            ]
            if strict_song_output
            else []
        )
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(media_path),
            "-vf", sub, *stream_args,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "copy", str(burned_path),
        ]
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    if completed.returncode != 0 or not burned_path.is_file():
        record["burned_preview"] = {
            "status": "FAILED",
            "path": str(burned_path),
            "ass_path": str(ass_path),
            "stderr_tail": completed.stderr[-500:],
            **({"burn_revision": burn_revision} if burn_revision is not None else {}),
        }
        return record
    branding_intro_binding: dict[str, object] | None = None
    if branding_intro is not None:



        try:
            branding_intro_binding = prepend_branding_intro(
                context=branding_intro,
                main_path=burned_path,
                work_dir=burned_path.parent / (burned_path.name + ".intro-work"),
            )
        except (BrandingIntroError, subprocess.TimeoutExpired) as exc:
            record["burned_preview"] = {
                "status": "FAILED",
                "path": str(burned_path),
                "ass_path": str(ass_path),
                "reason_code": "BRANDING_INTRO_FAILED",
                "error": f"{type(exc).__name__}: {exc}",
                **({"burn_revision": burn_revision} if burn_revision is not None else {}),
            }
            return record
    burned_sha = "sha256:" + _sha256(burned_path)
    record["burned_preview"] = {
        "status": "BURNED",
        "path": str(burned_path),
        "ass_path": str(ass_path),
        "burned_sha256": burned_sha,
        "subtitle_style": subtitle_style,
        "pillarbox_16_9": bool(vertical),
        "command": command,
        "stream_contract": _song_stream_contract() if strict_song_output else None,
        "branding_intro": branding_intro_binding,
        **({"burn_revision": burn_revision} if burn_revision is not None else {}),
    }
    hashes = dict(record.get("artifact_hashes") or {})
    hashes["burned_video_sha256"] = burned_sha
    hashes["ass_sha256"] = "sha256:" + _sha256(ass_path)
    record["artifact_hashes"] = hashes
    if strict_song_output:
        manifest_value = record.get("manifest_path")
        manifest_path = Path(str(manifest_value)) if isinstance(manifest_value, str) else None
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path is not None else None
        except (OSError, ValueError):
            manifest = None
        binding = dict(record.get("verified_output_binding") or {})
        binding_artifacts = dict(binding.get("artifacts") or {})
        if not isinstance(manifest, dict) or manifest.get("schema_version") != MATERIALIZED_RECUT_SCHEMA_VERSION or not binding:
            record["status"] = "RETRY_INFRA"
            record["reason_codes"] = list(dict.fromkeys([*(record.get("reason_codes") or []), "SONG_RECUT_MANIFEST_UPDATE_FAILED"]))
            record["burned_preview"] = {
                **dict(record["burned_preview"]),
                "status": "FAILED",
                "reason_code": "SONG_RECUT_MANIFEST_UPDATE_FAILED",
            }
            return record
        binding_artifacts.update(
            {
                "burned_media_path": _canonical_existing_path(burned_path),
                "burned_media_sha256": burned_sha,
                "ass_path": _canonical_existing_path(ass_path),
                "ass_sha256": hashes["ass_sha256"],
            }
        )
        binding["artifacts"] = binding_artifacts
        binding["burn_transform"] = {
            "schema_version": "song-subtitle-burn-transform.v1",
            "command": command,
            "subtitle_style": subtitle_style,
            "pillarbox_16_9": bool(vertical),
        }
        if branding_intro_binding is not None:
            binding["branding_intro"] = {
                "intro_id": branding_intro_binding["intro_id"],
                "intro_media_sha256": branding_intro_binding["intro_media_sha256"],
                "intro_offset_ms": branding_intro_binding["intro_offset_ms"],
                "method": branding_intro_binding["method"],
            }
        record["verified_output_binding"] = binding
        manifest["artifact_hashes"] = hashes
        manifest["burned_preview"] = dict(record["burned_preview"])
        manifest["verified_output_binding"] = binding
        record["manifest_sha256"] = _write_bound_materialized_manifest(manifest_path, manifest)
    return record


def _accurate_reencode_recut_command(
    *,
    source_video: Path,
    output_media: Path,
    start_ms: int,
    duration_ms: int,
    coarse_preroll_ms: int = 10_000,
    strict_song_streams: bool = False,
) -> list[str]:
    # Two-stage seek: live-captured MPEG-TS has no reliable seek index, so a
    # pure input-side -ss can land *after* the requested point (byte-position
    # estimation) and the head goes missing.  Coarse input seek well before the
    # target, then decode-and-drop precisely on the output side.
    coarse_ms = max(0, start_ms - coarse_preroll_ms)
    fine_ms = start_ms - coarse_ms
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        f"{coarse_ms / 1000:.3f}",
        "-i",
        str(source_video),
        "-ss",
        f"{fine_ms / 1000:.3f}",
        "-t",
        f"{duration_ms / 1000:.3f}",
        *(
            [
                "-map", "0:v:0",
                "-map", "0:a:0",
                "-sn",
                "-dn",
                "-map_metadata", "-1",
                "-map_chapters", "-1",
            ]
            if strict_song_streams
            else []
        ),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(output_media),
    ]
