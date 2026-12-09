"""搬自旧模块 autoslice.branding_intro：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/profile.json)。"""

from __future__ import annotations
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from .channel_profile import load_channel_profile
from .branding_intro_one_shot import BrandingIntroError, one_shot_bindings as _one_shot_bindings


REPO_ROOT = Path(__file__).resolve().parents[3]


CHANNEL_PROFILE = load_channel_profile(REPO_ROOT)


BRANDING_INTRO_SCHEMA = f"{CHANNEL_PROFILE.profile_id}-branding-intro.v1"






BRANDING_INTRO_SCHEMA_V2 = f"{CHANNEL_PROFILE.profile_id}-branding-intro.v2"


BRANDING_INTRO_MANIFEST_RELPATH = CHANNEL_PROFILE.asset_file(
    "branding_intro_manifest"
).relative_to(REPO_ROOT)


COPY_CONCAT_DURATION_TOLERANCE_MS = 150


REENCODE_DURATION_TOLERANCE_MS = 250


def _parse_utc_timestamp(value: object, *, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise BrandingIntroError(f"{label} must be an ISO timestamp with a timezone")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise BrandingIntroError(f"{label} is not a valid ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BrandingIntroError(f"{label} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _run(command: list[str], *, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        [str(part) for part in command],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise BrandingIntroError(
            f"{command[0]} failed rc={completed.returncode}: {completed.stderr[-1200:]}"
        )
    return completed


def load_branding_intro_policy(manifest_path: Path) -> Mapping[str, object] | None:
    """Read the committed intro policy; absent or disabled means off."""

    if not manifest_path.is_file():
        return None
    try:
        policy = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BrandingIntroError(f"unreadable branding intro manifest {manifest_path}: {exc}") from exc
    if not isinstance(policy, Mapping):
        raise BrandingIntroError(f"branding intro manifest is not an object: {manifest_path}")
    schema = policy.get("schema_version")
    if schema not in (BRANDING_INTRO_SCHEMA, BRANDING_INTRO_SCHEMA_V2):
        raise BrandingIntroError(
            f"unsupported branding intro schema {policy.get('schema_version')!r} in {manifest_path}"
        )
    if policy.get("enabled") is False:
        return None
    if policy.get("enabled") is not True:
        raise BrandingIntroError(f"branding intro manifest needs an explicit enabled flag: {manifest_path}")
    intros = policy_intros(policy)
    _validate_rotation(policy, manifest_path)
    for entry in intros:
        _validate_intro_entry(entry, manifest_path)
    bindings = [binding for entry in intros for binding in _one_shot_bindings(entry)]
    if len(bindings) != len(set(bindings)):
        raise BrandingIntroError(f"branding intro manifest has duplicate one-shot clip bindings: {manifest_path}")
    if not any("one_shot" not in entry for entry in intros):
        raise BrandingIntroError(f"branding intro manifest has no rotation members: {manifest_path}")
    ids = [entry.get("intro_id") for entry in intros]
    if any(not isinstance(intro_id, str) or not intro_id for intro_id in ids):
        raise BrandingIntroError(f"branding intro manifest has an invalid intro_id: {manifest_path}")
    string_ids = [intro_id for intro_id in ids if isinstance(intro_id, str)]
    if len(set(string_ids)) != len(string_ids):
        raise BrandingIntroError(f"branding intro manifest has duplicate intro_id values: {manifest_path}")
    return policy


def policy_intros(policy: Mapping[str, object]) -> list[Mapping[str, object]]:
    """Normalize v1 (single top-level intro) and v2 (``intros`` list) manifests."""

    if policy.get("schema_version") == BRANDING_INTRO_SCHEMA_V2:
        intros = policy.get("intros")
        if not isinstance(intros, list) or not intros:
            raise BrandingIntroError("branding intro v2 manifest lists no intros")
        if not all(isinstance(entry, Mapping) for entry in intros):
            raise BrandingIntroError("branding intro v2 manifest has a non-object intro entry")
        return list(intros)
    return [policy]


def _validate_intro_entry(entry: Mapping[str, object], manifest_path: Path) -> None:
    video = entry.get("video")
    if not isinstance(video, Mapping):
        raise BrandingIntroError(f"branding intro manifest has no video binding: {manifest_path}")
    sha = str(video.get("sha256") or "").removeprefix("sha256:")
    if re.fullmatch(r"[0-9a-f]{64}", sha) is None:
        raise BrandingIntroError(f"branding intro manifest has no valid video sha256: {manifest_path}")
    duration = video.get("duration_ms", 0)
    if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
        raise BrandingIntroError(f"branding intro manifest has no positive duration: {manifest_path}")
    paths = entry.get("runtime_media_paths")
    if not isinstance(paths, list) or not paths:
        raise BrandingIntroError(f"branding intro manifest lists no runtime media paths: {manifest_path}")
    if not isinstance(entry.get("intro_id"), str) or not entry["intro_id"]:
        raise BrandingIntroError(f"branding intro manifest has no intro_id: {manifest_path}")
    if "introduced_at" in entry:
        _parse_utc_timestamp(
            entry["introduced_at"],
            label=f"branding intro {entry['intro_id']!r} introduced_at",
        )
    _one_shot_bindings(entry)


def _validate_rotation(
    policy: Mapping[str, object], manifest_path: Path
) -> dict[str, object]:
    raw_rotation = policy.get("rotation")
    if raw_rotation is None:
        return {}
    if not isinstance(raw_rotation, Mapping):
        raise BrandingIntroError(f"branding intro rotation must be an object: {manifest_path}")

    mode = raw_rotation.get("mode", "main-sha256")
    if not isinstance(mode, str) or not mode:
        raise BrandingIntroError(f"branding intro rotation mode is invalid: {manifest_path}")

    days_present = "launch_boost_days" in raw_rotation
    weight_present = "launch_weight" in raw_rotation
    if days_present != weight_present:
        raise BrandingIntroError(
            f"branding intro rotation must provide launch_boost_days and launch_weight together: {manifest_path}"
        )
    if not days_present:
        return {"mode": mode}

    launch_days = raw_rotation["launch_boost_days"]
    launch_weight = raw_rotation["launch_weight"]
    if (
        isinstance(launch_days, bool)
        or not isinstance(launch_days, int)
        or launch_days < 0
    ):
        raise BrandingIntroError(
            f"branding intro rotation launch_boost_days is invalid: {manifest_path}"
        )
    if (
        isinstance(launch_weight, bool)
        or not isinstance(launch_weight, int)
        or launch_weight <= 0
    ):
        raise BrandingIntroError(
            f"branding intro rotation launch_weight is invalid: {manifest_path}"
        )
    return {
        "mode": mode,
        "launch_boost_days": launch_days,
        "launch_weight": launch_weight,
    }


def probe_media(path: Path) -> dict[str, object]:
    completed = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,"
            "pix_fmt,sample_rate,channels,profile,level,time_base:format=duration",
            "-of",
            "json",
            str(path),
        ],
        timeout=120,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise BrandingIntroError(f"ffprobe returned invalid JSON for {path}") from exc
    video = None
    audio = None
    counts = {"video": 0, "audio": 0, "other": 0}
    for stream in payload.get("streams", []):
        kind = stream.get("codec_type")
        if kind == "video":
            counts["video"] += 1
            video = video or stream
        elif kind == "audio":
            counts["audio"] += 1
            audio = audio or stream
        else:
            counts["other"] += 1
    duration_raw = (payload.get("format") or {}).get("duration")
    try:
        duration_ms = round(float(duration_raw) * 1000)
    except (TypeError, ValueError):
        duration_ms = 0
    if video is None or audio is None or duration_ms <= 0:
        raise BrandingIntroError(f"media has no probeable video+audio+duration: {path}")
    return {"video": video, "audio": audio, "counts": counts, "duration_ms": duration_ms}


def _fps_fraction(stream: Mapping[str, object]) -> str:
    for key in ("r_frame_rate", "avg_frame_rate"):
        raw = str(stream.get(key) or "")
        match = re.fullmatch(r"(\d+)/(\d+)", raw)
        if match and int(match.group(1)) > 0 and int(match.group(2)) > 0:
            return raw
    raise BrandingIntroError(f"cannot determine target frame rate from {dict(stream)!r}")


def stream_contract(probe: Mapping[str, object]) -> dict[str, object]:
    video = probe["video"]
    audio = probe["audio"]
    return {
        "video_codec": video.get("codec_name"),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": _fps_fraction(video),
        "pix_fmt": video.get("pix_fmt"),
        "audio_codec": audio.get("codec_name"),
        "sample_rate": int(audio.get("sample_rate") or 0),
        "channels": int(audio.get("channels") or 0),
    }
