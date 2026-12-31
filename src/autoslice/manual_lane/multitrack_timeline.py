"""Data-driven multi-track waveform timeline subtitle review generator."""

from __future__ import annotations

import array
import base64
import hashlib
import html
import json
import math
import re
import shutil
import struct
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict, TypeGuard

INPUT_SCHEMA = "timeline-input.v1"
EXPORT_SCHEMA = "multitrack-timeline-v1"
TRUTH_SCHEMA = "timeline-truth-v1"
AUDIO_MODE_SEPARATED = "separated"
AUDIO_MODE_SHARED_MIX = "shared_mix"
VALID_AUDIO_MODES = (AUDIO_MODE_SEPARATED, AUDIO_MODE_SHARED_MIX)
MIN_TRACKS = 2
MAX_TRACKS = 5
DEFAULT_SEGMENT_S = 15.0
PEAKS_PER_SEC = 160
FFMPEG_SAMPLE_RATE = 16000

DEFAULT_MIX_COLOR = "#123c49"
DEFAULT_TRACK_COLORS: tuple[str, ...] = ("#b84a1f", "#5b3ca8", "#0c7a64", "#1d5ec4", "#a83264")
TEMPLATE_PATH = (
    Path(__file__).resolve().parents[3] / "assets" / "manual_lane" / "multitrack_timeline.html"
)

_AUDIO_TAG_RE = re.compile(r"<audio\b[^>]*>", re.IGNORECASE)
_PRELOAD_NONE_RE = re.compile(r"""\bpreload\s*=\s*["']none["']""", re.IGNORECASE)
_BAD_PRELOAD_RE = re.compile(r"""\bpreload\s*=\s*["']?(?:auto|metadata)["']?""", re.IGNORECASE)
_AUTOPLAY_RE = re.compile(r"""\bautoplay\b""", re.IGNORECASE)
_CDN_TAG_RE = re.compile(r"""<(?:script|link)\b[^>]*(?:src|href)\s*=\s*["']https?://""", re.I)
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class CandidateOption:
    """Single Step-3 ASR word/phrase candidate attached to a cue."""

    text: str
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class TrackSpec:
    """Single audio or speaker subtitle track definition for the timeline."""

    id: str
    name: str
    audio_path: Path | None = None
    color: str = ""
    is_mix: bool = False


@dataclass(frozen=True)
class CueLine:
    """Single prefilled subtitle cue bound to a speaker track."""

    id: str
    track_id: str
    start_s: float
    end_s: float
    text: str
    flags: tuple[str, ...] = ()
    note: str = ""
    candidates: tuple[CandidateOption, ...] = ()
    readings: dict[str, str] = field(default_factory=dict)
    danmaku: tuple[str, ...] = ()
    doubt_id: str | None = None


@dataclass(frozen=True)
class TimelineManifest:
    """Validated input manifest for building a multi-track review page."""

    title: str
    tracks: tuple[TrackSpec, ...]
    subtitle: str = ""
    segment_s: float = DEFAULT_SEGMENT_S
    mix_track: TrackSpec | None = None
    cues: tuple[CueLine, ...] = ()
    storage_key: str = ""
    offset_s: float = 0.0
    duration_s: float | None = None
    audio_source_mode: str = ""


def safe_json_for_script(obj: object) -> str:
    """Serialize JSON safely for inline HTML <script> embedding."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _quantize_peaks(raw_peaks: list[float]) -> bytes:
    """Normalize raw peak floats in [0, 1] into gamma-scaled uint8 bytes."""
    if not raw_peaks:
        return b""
    positive = sorted(p for p in raw_peaks if p > 0.0)
    if not positive:
        return bytes(len(raw_peaks))
    ref = positive[min(len(positive) - 1, int(len(positive) * 0.998))] or positive[-1]
    return bytes(int(round((min(1.0, max(0.0, v / ref)) ** 0.6) * 255.0)) for v in raw_peaks)


def _chunk_peak_pcm(frames: bytes, sampwidth: int, nchannels: int) -> float:
    """Return max normalized amplitude in [0, 1] for a PCM frame chunk."""
    if not frames:
        return 0.0
    if sampwidth == 2:
        samples = array.array("h")
        samples.frombytes(frames)
        return min(1.0, max(abs(min(samples)), abs(max(samples))) / 32768.0)
    if sampwidth == 1:
        return min(1.0, max(abs(b - 128) for b in frames) / 128.0)
    if sampwidth == 4:
        samples_i32 = array.array("i")
        samples_i32.frombytes(frames)
        return min(1.0, max(abs(min(samples_i32)), abs(max(samples_i32))) / 2147483648.0)
    if sampwidth == 3:
        peak = max(
            (
                abs(int.from_bytes(frames[idx : idx + 3], "little", signed=True))
                for idx in range(0, len(frames) - 2, 3)
            ),
            default=0,
        )
        return min(1.0, peak / 8388608.0)
    raise ValueError(f"Unsupported PCM sample width: {sampwidth} (channels={nchannels})")


def _peaks_from_s16le(pcm_bytes: bytes, sample_rate: int, peaks_per_sec: int) -> tuple[bytes, float]:
    """Extract normalized peak envelope from mono 16-bit signed LE PCM bytes."""
    total_samples = len(pcm_bytes) // 2
    if total_samples <= 0 or sample_rate <= 0:
        return b"", 0.0
    duration_s = total_samples / float(sample_rate)
    bin_count = max(1, round(duration_s * peaks_per_sec))
    samples = array.array("h")
    samples.frombytes(pcm_bytes[: total_samples * 2])
    raw_peaks: list[float] = []
    for i in range(bin_count):
        start = int(i * total_samples / bin_count)
        end = max(start + 1, int((i + 1) * total_samples / bin_count))
        chunk = samples[start:end]
        raw_peaks.append(min(1.0, max(abs(min(chunk)), abs(max(chunk))) / 32768.0) if chunk else 0.0)
    return _quantize_peaks(raw_peaks), duration_s


def extract_wav_peaks(audio_path: Path, peaks_per_sec: int = PEAKS_PER_SEC) -> tuple[bytes, float]:
    """Extract waveform peak bytes and duration from an uncompressed PCM WAV."""
    if not audio_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")
    with wave.open(str(audio_path), "rb") as wf:
        if wf.getcomptype() != "NONE":
            raise ValueError(f"Compressed WAV not supported by stdlib wave: {audio_path}")
        framerate, nframes = wf.getframerate(), wf.getnframes()
        sampwidth, nchannels = wf.getsampwidth(), wf.getnchannels()
        if nframes <= 0 or framerate <= 0:
            return b"", 0.0
        duration_s = nframes / float(framerate)
        bin_count = max(1, round(duration_s * peaks_per_sec))
        raw_peaks: list[float] = []
        consumed = 0
        for i in range(bin_count):
            target_end = nframes if i == bin_count - 1 else round((i + 1) * nframes / bin_count)
            to_read = max(0, target_end - consumed)
            if to_read <= 0:
                raw_peaks.append(0.0)
                continue
            chunk = wf.readframes(to_read)
            consumed += to_read
            raw_peaks.append(_chunk_peak_pcm(chunk, sampwidth, nchannels))
    return _quantize_peaks(raw_peaks), duration_s


def extract_audio_peaks(audio_path: Path, peaks_per_sec: int = PEAKS_PER_SEC) -> tuple[bytes, float]:
    """Extract lightweight peak envelope via stdlib WAV or ffmpeg fallback."""
    if not audio_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")
    if audio_path.suffix.lower() == ".wav":
        try:
            return extract_wav_peaks(audio_path, peaks_per_sec=peaks_per_sec)
        except (wave.Error, ValueError, struct.error):
            pass
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError(f"ffmpeg is required to decode non-PCM audio: {audio_path}")
    cmd = [
        ffmpeg_bin, "-v", "error", "-i", str(audio_path),
        "-f", "s16le", "-ac", "1", "-ar", str(FFMPEG_SAMPLE_RATE), "-",
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True)
    return _peaks_from_s16le(proc.stdout, FFMPEG_SAMPLE_RATE, peaks_per_sec)


def _srt_ts_to_seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600.0 + int(m) * 60.0 + int(s) + int(ms) / 1000.0


def parse_srt_cues(
    srt_path: Path,
    default_track_id: str,
    track_name_to_id: dict[str, str] | None = None,
) -> list[CueLine]:
    """Parse an SRT file into CueLine records, optionally matching speaker prefixes."""
    raw = srt_path.read_text(encoding="utf-8-sig")
    blocks = re.split(r"\r?\n\s*\r?\n", raw.strip())
    cues: list[CueLine] = []
    name_map = track_name_to_id or {}
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        ts_idx = next((idx for idx, ln in enumerate(lines) if _SRT_TIME_RE.search(ln)), -1)
        if ts_idx < 0:
            continue
        match = _SRT_TIME_RE.search(lines[ts_idx])
        if match is None:
            continue
        start_s = _srt_ts_to_seconds(*match.groups()[:4])
        end_s = max(start_s + 0.05, _srt_ts_to_seconds(*match.groups()[4:]))
        text = " ".join(lines[ts_idx + 1 :]).strip()
        track_id = default_track_id
        for name, tid in name_map.items():
            matched_prefix = next(
                (p for p in (f"[{name}]", f"【{name}】", f"{name}:", f"{name}：") if text.startswith(p)),
                "",
            )
            if matched_prefix:
                track_id = tid
                text = text[len(matched_prefix) :].strip()
                break
        cues.append(
            CueLine(f"cue-{len(cues) + 1}", track_id, round(start_s, 3), round(end_s, 3), text)
        )
    return cues


def _resolve_audio_path(raw_path: str, base_dir: Path) -> Path:
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else (base_dir / candidate).resolve()


def _parse_track_entry(
    raw: object,
    base_dir: Path,
    *,
    is_mix: bool = False,
    require_audio: bool = True,
) -> TrackSpec:
    if not isinstance(raw, dict):
        raise ValueError("Each track entry must be a JSON object.")
    tid = str(raw.get("id", "")).strip()
    name = str(raw.get("name", "")).strip()
    audio_raw = str(raw.get("audio_path") or "").strip()
    color = str(raw.get("color", "")).strip()
    if not tid or not name:
        raise ValueError("Track entries require non-empty id and name.")
    if require_audio and not audio_raw:
        raise ValueError(f"Track {tid!r} requires a non-empty audio_path.")
    if color and not _HEX_COLOR_RE.match(color):
        raise ValueError(f"Track {tid!r} has invalid hex color: {color!r}")
    return TrackSpec(
        id=tid,
        name=name,
        audio_path=_resolve_audio_path(audio_raw, base_dir) if audio_raw else None,
        color=color,
        is_mix=is_mix or bool(raw.get("is_mix", False)),
    )


def _parse_candidates(raw_cands: object, cid: str) -> tuple[CandidateOption, ...]:
    if raw_cands is None:
        return ()
    if not isinstance(raw_cands, list):
        raise ValueError(f"Cue {cid!r} candidates must be a list.")
    out: list[CandidateOption] = []
    for item in raw_cands:
        if isinstance(item, str) and item.strip():
            out.append(CandidateOption(text=item.strip()))
        elif isinstance(item, dict):
            text = str(item.get("text", "")).strip()
            if not text:
                continue
            raw_srcs = item.get("sources", [])
            srcs = (
                tuple(str(s).strip() for s in raw_srcs if str(s).strip())
                if isinstance(raw_srcs, list)
                else ()
            )
            out.append(CandidateOption(text=text, sources=srcs))
    return tuple(out)


def _parse_cue_entry(raw: object, valid_track_ids: set[str], idx: int) -> CueLine:
    if not isinstance(raw, dict):
        raise ValueError(f"Cue #{idx + 1} must be a JSON object.")
    cid = str(raw.get("id", f"cue-{idx + 1}")).strip() or f"cue-{idx + 1}"
    track_id = str(raw.get("track_id", "")).strip()
    if track_id not in valid_track_ids:
        raise ValueError(f"Cue {cid!r} references unknown track_id {track_id!r}.")
    start_s, end_s = float(raw["start_s"]), float(raw["end_s"])
    if not (math.isfinite(start_s) and math.isfinite(end_s)) or start_s < 0 or end_s < start_s:
        raise ValueError(f"Cue {cid!r} has invalid range [{start_s}, {end_s}].")
    raw_flags = raw.get("flags", [])
    if not isinstance(raw_flags, list):
        raise ValueError(f"Cue {cid!r} flags must be a list.")
    flags = tuple(str(f).strip() for f in raw_flags if str(f).strip())
    raw_readings = raw.get("readings")
    readings = (
        {str(k).strip(): str(v) for k, v in raw_readings.items() if str(k).strip()}
        if isinstance(raw_readings, dict)
        else {}
    )
    raw_danmaku = raw.get("danmaku", [])
    danmaku = (
        tuple(str(d).strip() for d in raw_danmaku if str(d).strip())
        if isinstance(raw_danmaku, list)
        else ()
    )
    doubt_raw = raw.get("doubt_id")
    doubt_id = str(doubt_raw).strip() if doubt_raw is not None and str(doubt_raw).strip() else None
    return CueLine(
        id=cid,
        track_id=track_id,
        start_s=round(start_s, 3),
        end_s=round(end_s, 3),
        text=str(raw.get("text", "")),
        flags=flags,
        note=str(raw.get("note", "")),
        candidates=_parse_candidates(raw.get("candidates"), cid),
        readings=readings,
        danmaku=danmaku,
        doubt_id=doubt_id,
    )


def resolve_audio_source_mode(manifest: TimelineManifest) -> str:
    """Resolve and validate whether a manifest uses separated or shared_mix audio."""
    explicit = manifest.audio_source_mode.strip()
    if explicit and explicit not in VALID_AUDIO_MODES:
        raise ValueError(f"Unsupported audio_source_mode {explicit!r}; expected {VALID_AUDIO_MODES}.")
    all_have_audio = all(t.audio_path is not None for t in manifest.tracks)
    mode = explicit or (AUDIO_MODE_SEPARATED if all_have_audio else AUDIO_MODE_SHARED_MIX)
    if mode == AUDIO_MODE_SEPARATED:
        if not all_have_audio:
            raise ValueError("separated mode requires audio_path on every speaker track.")
    elif manifest.mix_track is None or manifest.mix_track.audio_path is None:
        raise ValueError("shared_mix mode requires a mix_track (or shared_audio_path) with audio_path.")
    return mode


def load_manifest(manifest_path: Path) -> TimelineManifest:
    """Load and validate a timeline-input.v1 JSON manifest."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Manifest root must be a JSON object.")
    schema = data.get("schema", INPUT_SCHEMA)
    if schema != INPUT_SCHEMA:
        raise ValueError(f"Unsupported manifest schema {schema!r}; expected {INPUT_SCHEMA!r}.")
    title = str(data.get("title", "")).strip()
    if not title:
        raise ValueError("Manifest requires a non-empty title.")
    segment_s = float(data.get("segment_s", DEFAULT_SEGMENT_S))
    if not math.isfinite(segment_s) or segment_s <= 0:
        raise ValueError("Manifest segment_s must be positive.")
    base_dir = manifest_path.parent
    mix_raw = data.get("mix_track")
    shared_audio_raw = str(data.get("shared_audio_path") or "").strip()
    mix_track = _parse_track_entry(mix_raw, base_dir, is_mix=True) if mix_raw else None
    if mix_track is None and shared_audio_raw:
        mix_track = TrackSpec(
            id="mix",
            name="共享混音",
            audio_path=_resolve_audio_path(shared_audio_raw, base_dir),
            color=DEFAULT_MIX_COLOR,
            is_mix=True,
        )
    raw_tracks = data.get("tracks")
    if not isinstance(raw_tracks, list) or not (MIN_TRACKS <= len(raw_tracks) <= MAX_TRACKS):
        raise ValueError(f"Manifest must provide {MIN_TRACKS}..{MAX_TRACKS} speaker tracks.")
    allow_missing_audio = mix_track is not None
    tracks = tuple(
        _parse_track_entry(item, base_dir, require_audio=not allow_missing_audio)
        for item in raw_tracks
    )
    track_ids = [t.id for t in tracks]
    if len(set(track_ids)) != len(track_ids):
        raise ValueError("Track IDs must be unique.")
    raw_cues = data.get("cues", [])
    if not isinstance(raw_cues, list):
        raise ValueError("Manifest cues must be a list.")
    cues = tuple(_parse_cue_entry(item, set(track_ids), idx) for idx, item in enumerate(raw_cues))
    duration_raw = data.get("duration_s")
    manifest = TimelineManifest(
        title=title,
        subtitle=str(data.get("subtitle", "")).strip(),
        segment_s=segment_s,
        tracks=tracks,
        mix_track=mix_track,
        cues=cues,
        storage_key=str(data.get("storage_key", "")).strip(),
        offset_s=float(data.get("offset_s", 0.0)),
        duration_s=float(duration_raw) if duration_raw is not None else None,
        audio_source_mode=str(data.get("audio_source_mode", "")).strip(),
    )
    resolve_audio_source_mode(manifest)
    return manifest


def assert_html_audio_invariants(html_text: str) -> None:
    """Mechanically verify preload='none', zero autoplay, and zero external CDN links."""
    audio_tags = _AUDIO_TAG_RE.findall(html_text)
    if not audio_tags:
        raise AssertionError("Rendered HTML must contain at least one <audio> element.")
    for tag in audio_tags:
        if not _PRELOAD_NONE_RE.search(tag):
            raise AssertionError(f"<audio> tag missing preload='none': {tag}")
        if _AUTOPLAY_RE.search(tag):
            raise AssertionError(f"<audio> tag must not enable autoplay: {tag}")
    if _BAD_PRELOAD_RE.search(html_text):
        raise AssertionError("Rendered HTML contains forbidden preload='auto' or preload='metadata'.")
    if _CDN_TAG_RE.search(html_text):
        raise AssertionError("Rendered HTML must not load external CDN scripts or stylesheets.")


class TrackAsset(TypedDict):
    id: str
    name: str
    color: str
    is_mix: bool
    audio_src: str
    duration_s: float
    peaks_b64: str


class BuildSummary(TypedDict):
    out_dir: str
    index_html: str
    audio_dir: str
    audio_source_mode: str
    track_count: int
    has_mix: bool
    cue_count: int
    duration_s: float
    segment_count: int
    storage_key: str


def _prepare_track_asset(
    track: TrackSpec,
    audio_dir: Path,
    prefix: str,
    fallback_color: str,
    *,
    copy_audio: bool,
) -> tuple[TrackAsset, float]:
    if track.audio_path is None:
        raise ValueError(f"Track {track.id!r} is missing audio_path.")
    peaks_bytes, duration_s = extract_audio_peaks(track.audio_path, peaks_per_sec=PEAKS_PER_SEC)
    slug = _SAFE_ID_RE.sub("_", track.id).strip("_") or prefix
    filename = f"{prefix}_{slug}{track.audio_path.suffix.lower() or '.wav'}"
    dest = audio_dir / filename
    if copy_audio and track.audio_path.resolve() != dest.resolve():
        shutil.copy2(track.audio_path, dest)
    entry: TrackAsset = {
        "id": track.id, "name": track.name, "color": track.color or fallback_color,
        "is_mix": track.is_mix, "audio_src": f"audio/{filename}",
        "duration_s": round(duration_s, 3),
        "peaks_b64": base64.b64encode(peaks_bytes).decode("ascii"),
    }
    return entry, duration_s


def _compute_content_hash(manifest: TimelineManifest, audio_mode: str) -> str:
    fingerprint = {
        "title": manifest.title,
        "audio_source_mode": audio_mode,
        "segment_s": manifest.segment_s,
        "tracks": [(t.id, t.name) for t in manifest.tracks],
        "cues": [(c.id, c.track_id, c.start_s, c.end_s, c.text) for c in manifest.cues],
    }
    encoded = json.dumps(fingerprint, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class CandidatePayload(TypedDict):
    text: str
    sources: list[str]


class CuePayload(TypedDict, total=False):
    id: str
    track_id: str
    start_s: float
    end_s: float
    text: str
    overlap: bool
    unclear: bool
    deleted: bool
    note: str
    candidates: list[CandidatePayload]
    readings: dict[str, str]
    danmaku: list[str]
    doubt_id: str


def _serialize_cue_for_payload(c: CueLine) -> CuePayload:
    entry: CuePayload = {
        "id": c.id,
        "track_id": c.track_id,
        "start_s": round(c.start_s, 3),
        "end_s": round(c.end_s, 3),
        "text": c.text,
        "overlap": "overlap" in c.flags,
        "unclear": "unclear" in c.flags,
        "deleted": "deleted" in c.flags,
        "note": c.note,
    }
    if c.candidates:
        entry["candidates"] = [
            {"text": opt.text, "sources": list(opt.sources)} for opt in c.candidates
        ]
    if c.readings:
        entry["readings"] = dict(c.readings)
    if c.danmaku:
        entry["danmaku"] = list(c.danmaku)
    if c.doubt_id:
        entry["doubt_id"] = c.doubt_id
    return entry


def build_timeline_site(
    manifest: TimelineManifest,
    out_dir: Path,
    *,
    template_path: Path | None = None,
    copy_audio: bool = True,
) -> BuildSummary:
    """Generate a self-contained static directory (index.html + audio/) for review."""
    if not (MIN_TRACKS <= len(manifest.tracks) <= MAX_TRACKS):
        raise ValueError(f"Expected {MIN_TRACKS}..{MAX_TRACKS} tracks, got {len(manifest.tracks)}.")
    audio_mode = resolve_audio_source_mode(manifest)
    out_dir.mkdir(parents=True, exist_ok=True)
    audio_dir = out_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    durations: list[float] = []
    mix_entry: TrackAsset | None = None
    mix_dur = 0.0
    if manifest.mix_track is not None:
        mix_entry, mix_dur = _prepare_track_asset(
            manifest.mix_track, audio_dir, "mix", DEFAULT_MIX_COLOR, copy_audio=copy_audio
        )
        durations.append(mix_dur)

    track_entries: list[TrackAsset] = []
    for idx, track in enumerate(manifest.tracks):
        fallback_color = DEFAULT_TRACK_COLORS[idx % len(DEFAULT_TRACK_COLORS)]
        if audio_mode == AUDIO_MODE_SHARED_MIX:
            track_entries.append({
                "id": track.id, "name": track.name, "color": track.color or fallback_color,
                "is_mix": False, "audio_src": "", "duration_s": round(mix_dur, 3), "peaks_b64": "",
            })
        else:
            entry, dur = _prepare_track_asset(
                track, audio_dir, f"track{idx + 1}", fallback_color, copy_audio=copy_audio
            )
            track_entries.append(entry)
            durations.append(dur)

    total_duration_s = max(
        manifest.duration_s or 0.0,
        max(durations, default=0.0),
        max((c.end_s for c in manifest.cues), default=0.0),
        manifest.segment_s,
    )
    content_hash = _compute_content_hash(manifest, audio_mode)
    storage_key = manifest.storage_key or f"{EXPORT_SCHEMA}-{content_hash[:12]}"
    cue_entries = [
        _serialize_cue_for_payload(c)
        for c in sorted(manifest.cues, key=lambda c: (c.start_s, c.end_s, c.id))
    ]
    payload = {
        "schema": EXPORT_SCHEMA, "audio_source_mode": audio_mode,
        "title": manifest.title, "subtitle": manifest.subtitle,
        "storage_key": storage_key, "content_hash": content_hash,
        "segment_s": round(manifest.segment_s, 3), "duration_s": round(total_duration_s, 3),
        "offset_s": round(manifest.offset_s, 3), "peaks_per_sec": PEAKS_PER_SEC,
        "mix_track": mix_entry, "tracks": track_entries, "cues": cue_entries,
    }
    audio_entries = [
        e for e in (([mix_entry] if mix_entry is not None else []) + track_entries)
        if e["audio_src"]
    ]
    audio_pool = "\n".join(
        f'<audio id="aud-{idx}" preload="none" src="{html.escape(str(e["audio_src"]), quote=True)}"></audio>'
        for idx, e in enumerate(audio_entries)
    )
    tpl = (template_path or TEMPLATE_PATH).read_text(encoding="utf-8")
    rendered = (
        tpl.replace("__PAGE_TITLE__", html.escape(manifest.title, quote=True))
        .replace("<!--__AUDIO_POOL__-->", audio_pool)
        .replace("/*__PAYLOAD_JSON__*/null", safe_json_for_script(payload))
    )
    assert_html_audio_invariants(rendered)
    index_path = out_dir / "index.html"
    index_path.write_text(rendered, encoding="utf-8")
    return {
        "out_dir": str(out_dir),
        "index_html": str(index_path),
        "audio_dir": str(audio_dir),
        "audio_source_mode": audio_mode,
        "track_count": len(track_entries),
        "has_mix": mix_entry is not None,
        "cue_count": len(cue_entries),
        "duration_s": round(total_duration_s, 3),
        "segment_count": max(1, math.ceil(total_duration_s / manifest.segment_s)),
        "storage_key": storage_key,
    }


def _is_finite_number(val: object) -> TypeGuard[int | float]:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _validate_row_dict(
    row: object,
    valid_track_ids: set[str],
    prefix: str,
    errors: list[str],
) -> None:
    if not isinstance(row, dict):
        errors.append(f"{prefix}: must be a JSON object")
        return
    if not isinstance(row.get("id"), str) or not row["id"].strip():
        errors.append(f"{prefix}: missing non-empty string 'id'")
    tid = row.get("track_id")
    if not isinstance(tid, str) or tid not in valid_track_ids:
        errors.append(f"{prefix}: invalid track_id {tid!r}")
    start_s, end_s = row.get("start_s"), row.get("end_s")
    if not _is_finite_number(start_s) or not _is_finite_number(end_s):
        errors.append(f"{prefix}: start_s and end_s must be finite numbers")
    elif start_s < 0 or end_s < start_s:
        errors.append(f"{prefix}: invalid range start_s={start_s}, end_s={end_s}")
    if not isinstance(row.get("text"), str):
        errors.append(f"{prefix}: 'text' must be a string")
    errors.extend(
        f"{prefix}: {flag!r} must be a boolean"
        for flag in ("deleted", "overlap", "unclear")
        if not isinstance(row.get(flag), bool)
    )
    if "note" in row and not isinstance(row["note"], str):
        errors.append(f"{prefix}: 'note' must be a string")
    parts = row.get("parts")
    if parts is not None:
        if not isinstance(parts, list) or len(parts) < 2:
            errors.append(f"{prefix}: 'parts' must be a list of at least 2 rows")
        else:
            for p_idx, part_row in enumerate(parts):
                _validate_row_dict(part_row, valid_track_ids, f"{prefix}.parts[{p_idx}]", errors)


def _validate_tracks_and_segments(
    tracks: object, segments: object, errors: list[str]
) -> set[str]:
    valid_track_ids: set[str] = set()
    if not isinstance(tracks, list) or not (MIN_TRACKS <= len(tracks) <= MAX_TRACKS):
        errors.append(f"'tracks' must be a list of {MIN_TRACKS}..{MAX_TRACKS} objects")
    else:
        for idx, tr in enumerate(tracks):
            if not isinstance(tr, dict):
                errors.append(f"tracks[{idx}]: must be an object")
                continue
            tid, name = tr.get("id"), tr.get("name")
            if not isinstance(tid, str) or not tid.strip():
                errors.append(f"tracks[{idx}]: missing non-empty 'id'")
            elif tid in valid_track_ids:
                errors.append(f"tracks[{idx}]: duplicate track id {tid!r}")
            else:
                valid_track_ids.add(tid)
            if not isinstance(name, str) or not name.strip():
                errors.append(f"tracks[{idx}]: missing non-empty 'name'")
    if not isinstance(segments, list) or not segments:
        errors.append("'segments' must be a non-empty list")
    else:
        for idx, seg in enumerate(segments):
            if not isinstance(seg, dict):
                errors.append(f"segments[{idx}]: must be an object")
                continue
            s0, s1 = seg.get("start_s"), seg.get("end_s")
            if not _is_finite_number(s0) or not _is_finite_number(s1) or s0 < 0 or s1 <= s0:
                errors.append(f"segments[{idx}]: invalid start_s/end_s")
            if not isinstance(seg.get("complete"), bool) or not isinstance(seg.get("touched"), bool):
                errors.append(f"segments[{idx}]: 'complete' and 'touched' must be booleans")
    return valid_track_ids


def validate_export_payload(payload: object) -> list[str]:
    """Validate an exported multitrack-timeline-v1 JSON object; return error list."""
    if not isinstance(payload, dict):
        return ["Export root must be a JSON object"]
    errors: list[str] = []
    if payload.get("schema") != EXPORT_SCHEMA:
        errors.append(f"schema must be {EXPORT_SCHEMA!r}, got {payload.get('schema')!r}")
    if not isinstance(payload.get("storage_key"), str) or not payload["storage_key"].strip():
        errors.append("missing non-empty string 'storage_key'")
    audio_mode = payload.get("audio_source_mode")
    if audio_mode is not None and audio_mode not in VALID_AUDIO_MODES:
        errors.append(f"invalid audio_source_mode {audio_mode!r}; expected {VALID_AUDIO_MODES}")
    valid_track_ids = _validate_tracks_and_segments(
        payload.get("tracks"), payload.get("segments"), errors
    )
    rows = payload.get("rows")
    if not isinstance(rows, list):
        errors.append("'rows' must be a list")
    else:
        for idx, row in enumerate(rows):
            _validate_row_dict(row, valid_track_ids, f"rows[{idx}]", errors)
    return errors


def validate_export_file(export_path: Path) -> tuple[bool, list[str]]:
    """Read and validate an exported multitrack-timeline-v1 JSON file."""
    try:
        payload = json.loads(export_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, [f"Failed to read JSON: {exc}"]
    errors = validate_export_payload(payload)
    return not errors, errors
