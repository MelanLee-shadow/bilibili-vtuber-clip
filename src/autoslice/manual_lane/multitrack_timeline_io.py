"""Clip auto-discovery, Step-3 doubt mounting, and SRT/truth export for multitrack timeline."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict, cast

from .multitrack_timeline import (
    AUDIO_MODE_SEPARATED,
    AUDIO_MODE_SHARED_MIX,
    DEFAULT_MIX_COLOR,
    DEFAULT_SEGMENT_S,
    MAX_TRACKS,
    MIN_TRACKS,
    TRUTH_SCHEMA,
    CandidateOption,
    CueLine,
    TimelineManifest,
    TrackSpec,
    parse_srt_cues,
    validate_export_payload,
)

_AUDIO_EXTS = (".wav", ".mp3", ".flac", ".m4a", ".ogg")
_VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".flv")
_UNNAMED_SPEAKERS = frozenset({"", "__other__", "other", "guest", "unknown", "嘉宾", "连线", "未知"})
_NORM_TEXT_RE = re.compile(r"[\s，。！？、,.!?;；:：\"'“”‘’()（）\[\]【】…—-]+")


class DoubtRow(TypedDict, total=False):
    id: str
    doubt_id: str
    cue_index: int
    cue_id: int
    idx: int
    start_ms: int | float
    end_ms: int | float
    start_s: int | float
    end_s: int | float
    final_text: str
    text: str
    bcut: str
    candidates: list[object]
    readings: dict[str, str]
    danmaku: list[object]
    danmaku_context: list[object]
    chat: list[object]


class PersonRow(TypedDict, total=False):
    start_s: float
    end_s: float
    text: str
    speaker: str
    person: str | None


class SingleVodRow(TypedDict, total=False):
    idx: int
    start_ms: int | float
    end_ms: int | float
    text: str
    speaker: str
    margin: float
    host_llr: float


class ExportTrackRow(TypedDict):
    id: str
    name: str


class ExportRow(TypedDict, total=False):
    id: str
    orig_id: str | None
    track_id: str
    track_name: str
    start_s: float
    end_s: float
    text: str
    deleted: bool
    overlap: bool
    unclear: bool
    note: str


class ExportPayload(TypedDict, total=False):
    schema: str
    audio_source_mode: str
    title: str
    storage_key: str
    content_hash: str
    exported_at: str
    tracks: list[ExportTrackRow]
    rows: list[ExportRow]


class ExportSrtSummary(TypedDict):
    out_srt: str
    out_persons: str | None
    host: str
    row_count: int


class SpeakerLabelEntry(TypedDict):
    speaker: str
    in_cut: bool
    text: str
    note: str
    start_ms: int
    end_ms: int


class SpeakerLabelExport(TypedDict):
    cid: str
    labels: dict[str, SpeakerLabelEntry]
    exported_at: str
    cues_version: str
    audio_source_mode: str


class TruthRow(TypedDict):
    id: str
    orig_id: str | None
    start_ms: int
    end_ms: int
    speaker: str
    track_id: str
    text: str
    flags: list[str]
    note: str


class ExportTruthSummary(TypedDict):
    schema: str
    cid: str
    out_truth: str
    out_label_export: str | None
    audio_source_mode: str
    source_review_sha256: str
    row_count: int


def _as_float(val: object, default: float = 0.0) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, str):
        try:
            return float(val)
        except ValueError:
            return default
    return default


def _natural_sort_key(path: Path) -> tuple[tuple[int, int | str], ...]:
    parts = re.split(r"(\d+)", path.name.lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def _norm_text(text: str) -> str:
    return _NORM_TEXT_RE.sub("", text).lower()


def _transcode_to_mp3(media_path: Path, dest: Path) -> Path:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError(f"ffmpeg is required to extract audio from video: {media_path}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin, "-y", "-v", "error", "-i", str(media_path),
        "-vn", "-ac", "1", "-ar", "24000", "-b:a", "64k", str(dest),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return dest


def _find_separated_tracks(
    clip_dir: Path,
    explicit_tracks: Sequence[tuple[str, Path]],
) -> list[tuple[str, Path]]:
    valid_explicit = [(name, p) for name, p in explicit_tracks if p.is_file()]
    if len(valid_explicit) >= MIN_TRACKS:
        return valid_explicit[:MAX_TRACKS]

    solo_dir = clip_dir / "speaker" / "solo"
    if solo_dir.is_dir():
        solo_files = sorted(
            (p for p in solo_dir.iterdir() if p.is_file() and p.name.lower().startswith("track") and p.suffix.lower() in _AUDIO_EXTS),
            key=_natural_sort_key,
        )
        if len(solo_files) >= MIN_TRACKS:
            return [(p.stem, p) for p in solo_files[:MAX_TRACKS]]

    tracks_dir = clip_dir / "speaker" / "tracks"
    if tracks_dir.is_dir():
        track_files = sorted(
            (p for p in tracks_dir.iterdir() if p.is_file() and p.suffix.lower() in _AUDIO_EXTS),
            key=_natural_sort_key,
        )
        if len(track_files) >= MIN_TRACKS:
            return [(p.stem, p) for p in track_files[:MAX_TRACKS]]

    return []


def _find_shared_media(clip_dir: Path, media_path: Path | None) -> Path | None:
    if media_path is not None:
        if not media_path.is_file():
            raise FileNotFoundError(f"Media file not found: {media_path}")
        return media_path
    direct_candidates = [
        clip_dir / "audio.mp3",
        clip_dir / "audio.wav",
        clip_dir / "audio.m4a",
        clip_dir / "cut" / "cut.mp4",
        clip_dir / "cut" / "audio.mp3",
        clip_dir / "cut" / "audio.wav",
    ]
    for cand in direct_candidates:
        if cand.is_file():
            return cand
    for folder in (clip_dir / "cut", clip_dir):
        if not folder.is_dir():
            continue
        for ext in (*_AUDIO_EXTS, *_VIDEO_EXTS):
            matches = sorted(folder.glob(f"*{ext}"), key=_natural_sort_key)
            if matches:
                return matches[0]
    return None


def _resolve_people_names(clip_dir: Path, people: Sequence[str]) -> list[str]:
    cleaned = [p.strip() for p in people if p.strip()]
    if cleaned:
        return cleaned[:MAX_TRACKS]
    sv_path = clip_dir / "speaker" / "single_vod_result.json"
    if sv_path.is_file():
        try:
            doc = json.loads(sv_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            doc = {}
        classes = doc.get("classes_graph") if isinstance(doc, dict) else None
        if isinstance(classes, list):
            inferred = [str(c).strip() for c in classes if str(c).strip() and str(c).strip() != "__other__"]
            if len(inferred) >= MIN_TRACKS:
                return inferred[:MAX_TRACKS]
    return ["主播", "嘉宾"]


def discover_clip_audio(
    clip_dir: Path,
    people: Sequence[str],
    *,
    explicit_tracks: Sequence[tuple[str, Path]] = (),
    media_path: Path | None = None,
    out_audio_dir: Path | None = None,
) -> tuple[str, tuple[TrackSpec, ...], TrackSpec | None]:
    """Auto-discover audio for a clip: strictly prefer separated multi-VOD tracks over shared_mix."""
    resolved_people = _resolve_people_names(clip_dir, people)
    separated = _find_separated_tracks(clip_dir, explicit_tracks)

    if len(separated) >= MIN_TRACKS:
        tracks: list[TrackSpec] = []
        for idx, (fallback_name, path) in enumerate(separated):
            name = (
                explicit_tracks[idx][0]
                if idx < len(explicit_tracks) and explicit_tracks[idx][1].is_file()
                else (resolved_people[idx] if idx < len(resolved_people) else fallback_name)
            )
            tracks.append(TrackSpec(id=f"track_{idx + 1}", name=name, audio_path=path))
        mix_src = _find_shared_media(clip_dir, media_path)
        mix_track: TrackSpec | None = None
        if mix_src is not None and mix_src.suffix.lower() in _AUDIO_EXTS:
            mix_track = TrackSpec(
                id="mix", name="混音总轨", audio_path=mix_src, color=DEFAULT_MIX_COLOR, is_mix=True
            )
        return AUDIO_MODE_SEPARATED, tuple(tracks), mix_track

    if not (MIN_TRACKS <= len(resolved_people) <= MAX_TRACKS):
        raise ValueError(
            f"shared_mix mode requires {MIN_TRACKS}..{MAX_TRACKS} people, got {len(resolved_people)}."
        )
    shared_src = _find_shared_media(clip_dir, media_path)
    if shared_src is None:
        raise FileNotFoundError(
            f"No separated tracks or shared audio/video found under {clip_dir}; pass --media."
        )
    audio_for_mix = shared_src
    if shared_src.suffix.lower() in _VIDEO_EXTS:
        dest_dir = out_audio_dir or (clip_dir / "audio_extracted")
        audio_for_mix = _transcode_to_mp3(shared_src, dest_dir / "mix_mix.mp3")
    mix_track = TrackSpec(
        id="mix", name="共享混音", audio_path=audio_for_mix, color=DEFAULT_MIX_COLOR, is_mix=True
    )
    subtitle_tracks = tuple(
        TrackSpec(id=f"track_{idx + 1}", name=name, audio_path=None)
        for idx, name in enumerate(resolved_people)
    )
    return AUDIO_MODE_SHARED_MIX, subtitle_tracks, mix_track


def _extract_doubt_candidates(row: DoubtRow) -> tuple[CandidateOption, ...]:
    by_text: dict[str, list[str]] = {}
    raw_cands = row.get("candidates")
    if isinstance(raw_cands, list):
        for item in raw_cands:
            if isinstance(item, str) and item.strip():
                by_text.setdefault(item.strip(), [])
            elif isinstance(item, Mapping):
                txt = str(item.get("text", "")).strip()
                if not txt:
                    continue
                srcs = by_text.setdefault(txt, [])
                raw_srcs = item.get("sources")
                if isinstance(raw_srcs, list):
                    for s in raw_srcs:
                        ss = str(s).strip()
                        if ss and ss not in srcs:
                            srcs.append(ss)
    readings = row.get("readings")
    if isinstance(readings, Mapping):
        for src_name, txt_raw in readings.items():
            txt = str(txt_raw or "").strip()
            src = str(src_name or "").strip()
            if not txt:
                continue
            srcs = by_text.setdefault(txt, [])
            if src and src not in srcs:
                srcs.append(src)
    final_text = str(row.get("final_text") or "").strip()
    if final_text:
        srcs = by_text.setdefault(final_text, [])
        if "定稿" not in srcs and not srcs:
            srcs.append("定稿")
    return tuple(CandidateOption(text=txt, sources=tuple(srcs)) for txt, srcs in by_text.items())


def _extract_doubt_danmaku(row: DoubtRow) -> tuple[str, ...]:
    for val in (row.get("danmaku"), row.get("danmaku_context"), row.get("chat")):
        if not isinstance(val, list):
            continue
        items: list[str] = []
        for entry in val:
            if isinstance(entry, str) and entry.strip():
                items.append(entry.strip())
            elif isinstance(entry, Mapping):
                txt = str(entry.get("text") or entry.get("msg") or "").strip()
                if txt:
                    items.append(txt)
        if items:
            return tuple(items[:8])
    return ()


def _doubt_time_range(row: DoubtRow) -> tuple[float, float] | None:
    if "start_ms" in row and "end_ms" in row:
        return _as_float(row["start_ms"]) / 1000.0, _as_float(row["end_ms"]) / 1000.0
    if "start_s" in row and "end_s" in row:
        return _as_float(row["start_s"]), _as_float(row["end_s"])
    return None


def load_doubts_rows(clip_dir: Path) -> list[DoubtRow]:
    """Load optional Step-3 doubts from clip_dir/subs/doubts.json."""
    doubts_path = clip_dir / "subs" / "doubts.json"
    if not doubts_path.is_file():
        return []
    try:
        raw = json.loads(doubts_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(raw, list):
        return [cast(DoubtRow, r) for r in raw if isinstance(r, dict)]
    if isinstance(raw, dict):
        for key in ("doubts", "rows", "items"):
            items = raw.get(key)
            if isinstance(items, list):
                return [cast(DoubtRow, r) for r in items if isinstance(r, dict)]
    return []


def _match_doubt_to_cue(
    cue: CueLine,
    cue_idx: int,
    doubts: Sequence[DoubtRow],
) -> DoubtRow | None:
    cue_norm = _norm_text(cue.text)
    for row in doubts:
        for raw_idx in (row.get("cue_index"), row.get("cue_id"), row.get("idx")):
            if isinstance(raw_idx, int) and raw_idx in (cue_idx, cue_idx + 1):
                return row
    for row in doubts:
        span = _doubt_time_range(row)
        if span is not None and abs(span[0] - cue.start_s) <= 0.35 and abs(span[1] - cue.end_s) <= 0.45:
            return row
    if cue_norm:
        for row in doubts:
            for raw_txt in (row.get("final_text"), row.get("text"), row.get("bcut")):
                cand = _norm_text(str(raw_txt or ""))
                if cand and (cand == cue_norm or cand in cue_norm or cue_norm in cand):
                    return row
    return None


def attach_doubts_to_cues(
    cues: Sequence[CueLine],
    doubts: Sequence[DoubtRow],
) -> list[CueLine]:
    """Attach Step-3 candidates, readings, danmaku, and doubt_id to matching CueLines."""
    if not doubts:
        return list(cues)
    enriched: list[CueLine] = []
    for idx, cue in enumerate(cues):
        matched = _match_doubt_to_cue(cue, idx, doubts)
        if matched is None:
            enriched.append(cue)
            continue
        raw_readings = matched.get("readings")
        readings = (
            {str(k).strip(): str(v) for k, v in raw_readings.items() if str(k).strip() and v is not None}
            if isinstance(raw_readings, Mapping)
            else {}
        )
        doubt_id_raw = matched.get("doubt_id") or matched.get("id")
        doubt_id = str(doubt_id_raw).strip() if doubt_id_raw is not None and str(doubt_id_raw).strip() else f"doubt-{idx + 1}"
        enriched.append(
            CueLine(
                id=cue.id,
                track_id=cue.track_id,
                start_s=cue.start_s,
                end_s=cue.end_s,
                text=cue.text,
                flags=cue.flags,
                note=cue.note,
                candidates=_extract_doubt_candidates(matched),
                readings=readings,
                danmaku=_extract_doubt_danmaku(matched),
                doubt_id=doubt_id,
            )
        )
    return enriched


def _load_persons_by_idx(clip_dir: Path) -> list[PersonRow]:
    persons_path = clip_dir / "speaker" / "persons.json"
    if not persons_path.is_file():
        return []
    try:
        data = json.loads(persons_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [cast(PersonRow, r) for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _format_sv_note(row: SingleVodRow, *, unnamed_guest: bool) -> str:
    parts: list[str] = []
    if unnamed_guest:
        parts.append("未具名嘉宾，待确认")
    speaker = str(row.get("speaker") or "").strip()
    if speaker and not unnamed_guest:
        parts.append(f"初判:{speaker}")
    margin = row.get("margin")
    if isinstance(margin, (int, float)) and not isinstance(margin, bool):
        parts.append(f"margin={margin:.2f}")
    host_llr = row.get("host_llr")
    if isinstance(host_llr, (int, float)) and not isinstance(host_llr, bool):
        parts.append(f"llr={host_llr:+.2f}")
    return " | ".join(parts)


def _cues_from_single_vod(clip_dir: Path, tracks: Sequence[TrackSpec]) -> list[CueLine]:
    sv_path = clip_dir / "speaker" / "single_vod_result.json"
    if not sv_path.is_file():
        return []
    doc = json.loads(sv_path.read_text(encoding="utf-8"))
    rows = doc.get("rows") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not rows:
        return []
    persons = _load_persons_by_idx(clip_dir)
    name_to_id = {t.name: t.id for t in tracks}
    host_id = tracks[0].id
    guest_default_id = tracks[1].id if len(tracks) >= 2 else tracks[0].id

    cues: list[CueLine] = []
    for idx, raw_row in enumerate(rows):
        if not isinstance(raw_row, dict):
            continue
        row = cast(SingleVodRow, raw_row)
        start_s = round(_as_float(row.get("start_ms")) / 1000.0, 3)
        end_s = round(max(start_s + 0.05, _as_float(row.get("end_ms")) / 1000.0), 3)
        text = str(row.get("text") or "").strip()
        person_row: PersonRow = persons[idx] if idx < len(persons) else {}
        person_name = str(person_row.get("person") or "").strip()
        sv_speaker = str(row.get("speaker") or "").strip()
        chosen_name = person_name or sv_speaker
        unnamed_guest = False
        if chosen_name in name_to_id:
            track_id = name_to_id[chosen_name]
        elif str(person_row.get("speaker") or "") == "主播":
            track_id = host_id
        else:
            track_id = guest_default_id
            unnamed_guest = chosen_name.lower() in _UNNAMED_SPEAKERS or chosen_name not in name_to_id
        cues.append(
            CueLine(
                id=f"cue-{idx + 1}",
                track_id=track_id,
                start_s=start_s,
                end_s=end_s,
                text=text,
                note=_format_sv_note(row, unnamed_guest=unnamed_guest),
            )
        )
    return cues


def load_clip_prefill_cues(clip_dir: Path, tracks: Sequence[TrackSpec]) -> list[CueLine]:
    """Load prefilled cues from single_vod_result.json, speaker.srt, or subs/final.srt."""
    cues = _cues_from_single_vod(clip_dir, tracks)
    if not cues:
        host_id = tracks[0].id
        guest_id = tracks[1].id if len(tracks) >= 2 else tracks[0].id
        name_map = {t.name: t.id for t in tracks}
        name_map.setdefault("主播", host_id)
        name_map.setdefault("连线", guest_id)
        speaker_srt = clip_dir / "speaker" / "speaker.srt"
        final_srt = clip_dir / "subs" / "final.srt"
        if speaker_srt.is_file():
            cues = parse_srt_cues(speaker_srt, default_track_id=host_id, track_name_to_id=name_map)
        elif final_srt.is_file():
            cues = parse_srt_cues(final_srt, default_track_id=host_id, track_name_to_id=name_map)
    return attach_doubts_to_cues(cues, load_doubts_rows(clip_dir))


def build_manifest_from_clip(
    clip_dir: Path,
    out_dir: Path,
    people: Sequence[str],
    *,
    title: str = "",
    subtitle: str = "",
    media_path: Path | None = None,
    explicit_tracks: Sequence[tuple[str, Path]] = (),
    segment_s: float = DEFAULT_SEGMENT_S,
) -> TimelineManifest:
    """Build a TimelineManifest from a clip directory with multi-VOD priority."""
    clip_dir = clip_dir.resolve()
    audio_mode, tracks, mix_track = discover_clip_audio(
        clip_dir,
        people,
        explicit_tracks=explicit_tracks,
        media_path=media_path,
        out_audio_dir=out_dir / "audio",
    )
    cues = load_clip_prefill_cues(clip_dir, tracks)
    mode_banner = (
        "多录播分轨优先（separated）· 点击轨头可单听每位说话人"
        if audio_mode == AUDIO_MODE_SEPARATED
        else "单录播共享混音（shared_mix）· 未检测到多录播分轨，已启用 1 混音波形 + 多人物独立字幕轨"
    )
    full_subtitle = f"{subtitle.strip()} · {mode_banner}" if subtitle.strip() else mode_banner
    return TimelineManifest(
        title=title.strip() or f"{clip_dir.name} 多轨字幕审校",
        subtitle=full_subtitle,
        segment_s=segment_s,
        tracks=tracks,
        mix_track=mix_track,
        cues=tuple(cues),
        audio_source_mode=audio_mode,
    )


def _format_srt_ts(seconds: float) -> str:
    ms_total = max(0, round(seconds * 1000))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _load_validated_review(review_path: Path) -> tuple[ExportPayload, str]:
    raw_bytes = review_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    payload = json.loads(raw_bytes.decode("utf-8"))
    errors = validate_export_payload(payload)
    if errors:
        raise ValueError("Invalid multitrack-timeline-v1 review JSON: " + "; ".join(errors))
    return cast(ExportPayload, payload), sha256


def _active_sorted_rows(payload: ExportPayload) -> tuple[list[ExportRow], dict[str, str], list[str]]:
    tracks = payload.get("tracks") or []
    track_map: dict[str, str] = {}
    people: list[str] = []
    for tr in tracks:
        tid, name = str(tr["id"]), str(tr["name"])
        track_map[tid] = name
        people.append(name)
    raw_rows = payload.get("rows") or []
    active: list[ExportRow] = [
        row
        for row in raw_rows
        if not row.get("deleted") and str(row.get("text") or "").strip()
    ]
    active.sort(key=lambda r: (_as_float(r.get("start_s")), _as_float(r.get("end_s")), str(r.get("id", ""))))
    return active, track_map, people


def export_review_to_srt(
    review_path: Path,
    out_srt: Path,
    *,
    out_persons: Path | None = None,
    host_name: str = "",
) -> ExportSrtSummary:
    """Convert an exported multitrack-timeline-v1 JSON to speaker.srt and optional persons.json."""
    payload, _ = _load_validated_review(review_path)
    active, track_map, people = _active_sorted_rows(payload)
    resolved_host = host_name.strip() or (people[0] if people else "主播")

    srt_blocks: list[str] = []
    persons_rows: list[PersonRow] = []
    for idx, row in enumerate(active, start=1):
        start_s = round(_as_float(row.get("start_s")), 3)
        end_s = round(_as_float(row.get("end_s")), 3)
        text = str(row.get("text") or "").strip()
        tid = str(row.get("track_id") or "")
        person = str(row.get("track_name") or track_map.get(tid, tid))
        role = "主播" if person == resolved_host else "连线"
        srt_blocks.append(f"{idx}\n{_format_srt_ts(start_s)} --> {_format_srt_ts(end_s)}\n[{role}] {text}\n")
        persons_rows.append(
            {"start_s": start_s, "end_s": end_s, "text": text, "speaker": role, "person": person}
        )

    out_srt.parent.mkdir(parents=True, exist_ok=True)
    out_srt.write_text("\n".join(srt_blocks), encoding="utf-8")
    if out_persons is not None:
        out_persons.parent.mkdir(parents=True, exist_ok=True)
        out_persons.write_text(json.dumps(persons_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "out_srt": str(out_srt),
        "out_persons": str(out_persons) if out_persons is not None else None,
        "host": resolved_host,
        "row_count": len(active),
    }


def to_speaker_label_export(review_doc: ExportPayload, cid: str) -> SpeakerLabelExport:
    """Convert a multitrack-timeline-v1 review dict into speaker_label_page.py compatible export."""
    errors = validate_export_payload(review_doc)
    if errors:
        raise ValueError("Invalid multitrack-timeline-v1 review JSON: " + "; ".join(errors))
    track_map = {str(tr["id"]): str(tr["name"]) for tr in (review_doc.get("tracks") or [])}
    labels: dict[str, SpeakerLabelEntry] = {}
    for row in review_doc.get("rows") or []:
        rid = str(row.get("id") or "")
        tid = str(row.get("track_id") or "")
        speaker = str(row.get("track_name") or track_map.get(tid, tid))
        labels[rid] = {
            "speaker": speaker,
            "in_cut": not bool(row.get("deleted", False)),
            "text": str(row.get("text") or ""),
            "note": str(row.get("note") or ""),
            "start_ms": round(_as_float(row.get("start_s")) * 1000),
            "end_ms": round(_as_float(row.get("end_s")) * 1000),
        }
    exported_at = str(review_doc.get("exported_at") or datetime.now(timezone.utc).isoformat())
    cues_version = str(review_doc.get("content_hash") or review_doc.get("storage_key") or "multitrack-timeline-v1")
    return {
        "cid": cid,
        "labels": labels,
        "exported_at": exported_at,
        "cues_version": cues_version,
        "audio_source_mode": str(review_doc.get("audio_source_mode") or AUDIO_MODE_SEPARATED),
    }


def export_review_to_truth(
    review_path: Path,
    cid: str,
    out_truth: Path,
    *,
    out_label_export: Path | None = None,
) -> ExportTruthSummary:
    """Export confirmed timeline rows to timeline-truth-v1 JSON (and optional label-page export)."""
    payload, sha256 = _load_validated_review(review_path)
    active, track_map, people = _active_sorted_rows(payload)
    audio_mode = str(payload.get("audio_source_mode") or AUDIO_MODE_SEPARATED)
    truth_rows: list[TruthRow] = []
    for row in active:
        flags = [f for f in ("overlap", "unclear") if row.get(f)]
        tid = str(row.get("track_id") or "")
        speaker = str(row.get("track_name") or track_map.get(tid, tid))
        orig_raw = row.get("orig_id")
        truth_rows.append(
            {
                "id": str(row.get("id") or ""),
                "orig_id": str(orig_raw) if orig_raw is not None else None,
                "start_ms": round(_as_float(row.get("start_s")) * 1000),
                "end_ms": round(_as_float(row.get("end_s")) * 1000),
                "speaker": speaker,
                "track_id": tid,
                "text": str(row.get("text") or "").strip(),
                "flags": flags,
                "note": str(row.get("note") or ""),
            }
        )
    truth_doc = {
        "schema": TRUTH_SCHEMA,
        "cid": cid,
        "audio_source_mode": audio_mode,
        "source_review_sha256": sha256,
        "exported_at": str(payload.get("exported_at") or datetime.now(timezone.utc).isoformat()),
        "storage_key": str(payload.get("storage_key") or ""),
        "people": people,
        "rows": truth_rows,
    }
    out_truth.parent.mkdir(parents=True, exist_ok=True)
    out_truth.write_text(json.dumps(truth_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if out_label_export is not None:
        label_doc = to_speaker_label_export(payload, cid)
        out_label_export.parent.mkdir(parents=True, exist_ok=True)
        out_label_export.write_text(
            json.dumps(label_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return {
        "schema": TRUTH_SCHEMA,
        "cid": cid,
        "out_truth": str(out_truth),
        "out_label_export": str(out_label_export) if out_label_export is not None else None,
        "audio_source_mode": audio_mode,
        "source_review_sha256": sha256,
        "row_count": len(truth_rows),
    }
