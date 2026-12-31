"""Generic, 100% data-driven static multi-track audio comparison showroom generator (Mechanism 2).

Builds an offline-ready static HTML audition page (``assets/manual_lane/multitrack_showroom.html``) from:
1. A structured ``showroom.v1`` JSON manifest (multi-segment A/B comparison, per-voice tracks,
   optional KPI cards, mount panels, tag filters, and quantitative check tables); or
2. A one-line ``quick`` track list (``NAME=PATH`` pairs) for instant solo auditioning of separated tracks.

Hard invariants enforced mechanically on every rendered HTML output:
- 100% of ``<audio>`` elements carry ``preload="none"``; zero ``preload="auto"`` / ``preload="metadata"``.
- Zero ``autoplay`` attributes or keywords; all user-provided text escaped via ``html.escape(..., quote=True)``.
- Pure Python standard library only.
"""

from __future__ import annotations

import base64
import datetime as dt
import html
import json
import mimetypes
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, TypedDict

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "assets" / "manual_lane" / "multitrack_showroom.html"
SCHEMA_VERSION = "showroom.v1"

AudioMode = Literal["copy", "symlink", "inline"]
VALID_AUDIO_MODES: tuple[AudioMode, ...] = ("copy", "symlink", "inline")

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject = dict[str, JsonValue]

_AUDIO_TAG_RE = re.compile(r"<audio\b[^>]*>", re.IGNORECASE)
_BAD_PRELOAD_RE = re.compile(r"""preload\s*=\s*["'](?:auto|metadata)["']""", re.IGNORECASE)
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MIX_HINTS = ("mix", "raw", "混音", "原录播", "原音", "原轨")
_STATUS_LABELS: dict[str, str] = {
    "pass": "通过", "fail": "未通过", "fixed": "已修复", "regressed": "退步",
    "kept": "保持通过", "still_fail": "仍未通过", "warn": "需关注", "info": "说明",
}
_VALID_KINDS = {"raw", "mix", "baseline", "candidate", "solo"}
_VALID_TONES = {"default", "good", "warn", "bad", "ok"}


class ShowroomError(ValueError):
    """Invalid manifest, track specification, or audio asset."""


class ShowroomSummary(TypedDict):
    schema: str
    title: str
    out_dir: str
    index_html: str
    segment_count: int
    track_count: int
    check_count: int
    audio_mode: AudioMode
    verified_preload_none_audio_tags: int


@dataclass(frozen=True)
class MountItem:
    label: str
    value: str


@dataclass(frozen=True)
class MountPanel:
    title: str
    items: tuple[MountItem, ...] = ()


@dataclass(frozen=True)
class KpiCard:
    label: str
    value: str
    tone: str = "default"


@dataclass(frozen=True)
class NotePill:
    label: str
    value: str
    tone: str = "default"


@dataclass(frozen=True)
class CardKpi:
    text: str
    tone: str = "default"


@dataclass(frozen=True)
class TrackEntry:
    label: str
    src: str
    kind: str = "solo"
    metric: str = ""
    start_s: float | None = None
    end_s: float | None = None


@dataclass(frozen=True)
class VoiceGroup:
    name: str
    tracks: tuple[TrackEntry, ...]
    summary: str = ""


@dataclass(frozen=True)
class CheckRow:
    name: str
    detail: str = ""
    baseline: str = ""
    candidate: str = ""
    status: str = "info"
    status_label: str = ""
    note: str = ""


@dataclass(frozen=True)
class SegmentEntry:
    seg_id: str
    title: str
    voices: tuple[VoiceGroup, ...]
    badge: str = ""
    meta: str = ""
    filter_tags: tuple[str, ...] = ()
    listen_guide: str = ""
    notes: tuple[NotePill, ...] = ()
    kpis: tuple[CardKpi, ...] = ()
    checks: tuple[CheckRow, ...] = ()


@dataclass(frozen=True)
class ShowroomManifest:
    title: str
    segments: tuple[SegmentEntry, ...]
    schema: str = SCHEMA_VERSION
    subtitle: str = ""
    notice: str = ""
    meta_line: str = ""
    generated_at: str = ""
    mount_panels: tuple[MountPanel, ...] = field(default_factory=tuple)
    kpi_cards: tuple[KpiCard, ...] = field(default_factory=tuple)


def _esc(value: str | int | float) -> str:
    return html.escape(str(value), quote=True)


def _as_str(value: JsonValue, default: str = "") -> str:
    return str(value) if value is not None else default


def _as_opt_float(value: JsonValue, field_name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ShowroomError(f"Expected number for {field_name}, got {type(value).__name__}")
    return float(value)


def _as_dict_list(value: JsonValue, field_name: str) -> list[JsonObject]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ShowroomError(f"Expected list for {field_name}")
    out: list[JsonObject] = []
    for idx, item in enumerate(value):
        if not isinstance(item, dict):
            raise ShowroomError(f"{field_name}[{idx}] must be an object")
        out.append(item)
    return out


def _as_str_tuple(value: JsonValue, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ShowroomError(f"Expected list of strings for {field_name}")
    return tuple(str(x).strip() for x in value if str(x).strip())


def _norm_tone(raw: str) -> str:
    clean = raw.strip().lower()
    return clean if clean in _VALID_TONES else "default"


def _norm_kind(raw: str) -> str:
    clean = raw.strip().lower()
    return clean if clean in _VALID_KINDS else "solo"


def _parse_mount_panels(raw: JsonValue) -> tuple[MountPanel, ...]:
    panels: list[MountPanel] = []
    for p in _as_dict_list(raw, "mount_panels"):
        title = _as_str(p.get("title")).strip()
        items = tuple(
            MountItem(label=_as_str(it.get("label")), value=_as_str(it.get("value")))
            for it in _as_dict_list(p.get("items"), "mount_panels.items")
        )
        if title or items:
            panels.append(MountPanel(title=title, items=items))
    return tuple(panels)


def _parse_track(raw: JsonObject, ctx: str) -> TrackEntry:
    label, src = _as_str(raw.get("label")).strip(), _as_str(raw.get("src")).strip()
    if not label or not src:
        raise ShowroomError(f"{ctx}: track requires non-empty 'label' and 'src'")
    start_s = _as_opt_float(raw.get("start_s"), f"{ctx}.start_s")
    end_s = _as_opt_float(raw.get("end_s"), f"{ctx}.end_s")
    if start_s is not None and end_s is not None and end_s <= start_s:
        raise ShowroomError(f"{ctx}: end_s ({end_s}) must be greater than start_s ({start_s})")
    return TrackEntry(
        label=label, src=src, kind=_norm_kind(_as_str(raw.get("kind"), "solo")),
        metric=_as_str(raw.get("metric")).strip(), start_s=start_s, end_s=end_s,
    )


def _parse_segment(raw: JsonObject, index: int) -> SegmentEntry:
    seg_id = _as_str(raw.get("id") or raw.get("seg_id"), f"seg_{index:02d}").strip()
    title = _as_str(raw.get("title"), seg_id).strip()
    voices: list[VoiceGroup] = []
    for v_idx, v in enumerate(_as_dict_list(raw.get("voices"), f"segments[{index}].voices")):
        v_name = _as_str(v.get("name"), f"声道 {v_idx + 1}").strip()
        tracks = tuple(
            _parse_track(t, f"segments[{index}].voices[{v_idx}].tracks[{t_idx}]")
            for t_idx, t in enumerate(_as_dict_list(v.get("tracks"), f"segments[{index}].voices[{v_idx}].tracks"))
        )
        if not tracks:
            raise ShowroomError(f"segments[{index}].voices[{v_idx}] ({v_name}) has no tracks")
        voices.append(VoiceGroup(name=v_name, tracks=tracks, summary=_as_str(v.get("summary")).strip()))
    if not voices:
        raise ShowroomError(f"segments[{index}] ({seg_id}) has no voices")
    notes = tuple(
        NotePill(label=_as_str(n.get("label")).strip(), value=_as_str(n.get("value")).strip(),
                 tone=_norm_tone(_as_str(n.get("tone"), "default")))
        for n in _as_dict_list(raw.get("notes"), f"segments[{index}].notes")
    )
    kpis = tuple(
        CardKpi(text=_as_str(k.get("text")).strip(), tone=_norm_tone(_as_str(k.get("tone"), "default")))
        for k in _as_dict_list(raw.get("kpis"), f"segments[{index}].kpis")
        if _as_str(k.get("text")).strip()
    )
    checks = tuple(
        CheckRow(
            name=_as_str(c.get("name")).strip(), detail=_as_str(c.get("detail")).strip(),
            baseline=_as_str(c.get("baseline")).strip(), candidate=_as_str(c.get("candidate")).strip(),
            status=_as_str(c.get("status"), "info").strip().lower(),
            status_label=_as_str(c.get("status_label")).strip(), note=_as_str(c.get("note")).strip(),
        )
        for c in _as_dict_list(raw.get("checks"), f"segments[{index}].checks")
    )
    return SegmentEntry(
        seg_id=seg_id, title=title, voices=tuple(voices),
        badge=_as_str(raw.get("badge")).strip(), meta=_as_str(raw.get("meta")).strip(),
        filter_tags=_as_str_tuple(raw.get("filter_tags"), f"segments[{index}].filter_tags"),
        listen_guide=_as_str(raw.get("listen_guide")).strip(), notes=notes, kpis=kpis, checks=checks,
    )


def parse_manifest(raw: JsonObject) -> ShowroomManifest:
    """Validate and parse a ``showroom.v1`` manifest dictionary."""
    schema = _as_str(raw.get("schema"), SCHEMA_VERSION).strip()
    if schema != SCHEMA_VERSION:
        raise ShowroomError(f"Unsupported showroom schema {schema!r} (expected {SCHEMA_VERSION!r})")
    title = _as_str(raw.get("title"), "多人分离音轨对比试听台").strip()
    seg_dicts = _as_dict_list(raw.get("segments"), "segments")
    if not seg_dicts:
        raise ShowroomError("Manifest must contain at least one segment")
    segments = tuple(_parse_segment(s, i) for i, s in enumerate(seg_dicts, start=1))
    kpis = tuple(
        KpiCard(label=_as_str(k.get("label")).strip(), value=_as_str(k.get("value")).strip(),
                tone=_norm_tone(_as_str(k.get("tone"), "default")))
        for k in _as_dict_list(raw.get("kpi_cards"), "kpi_cards")
    )
    return ShowroomManifest(
        schema=schema, title=title,
        subtitle=_as_str(raw.get("subtitle") or raw.get("description")).strip(),
        notice=_as_str(raw.get("notice")).strip(), meta_line=_as_str(raw.get("meta_line")).strip(),
        generated_at=_as_str(raw.get("generated_at")).strip(),
        mount_panels=_parse_mount_panels(raw.get("mount_panels")), kpi_cards=kpis, segments=segments,
    )


def load_manifest(path: Path) -> ShowroomManifest:
    """Load and validate a ``showroom.v1`` JSON manifest from disk."""
    try:
        parsed: JsonValue = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ShowroomError(f"Failed to read manifest {path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ShowroomError(f"Manifest root must be a JSON object: {path}")
    return parse_manifest(parsed)


def parse_track_arg(spec: str) -> tuple[str, Path]:
    """Parse one ``NAME=PATH`` CLI argument for ``quick`` mode."""
    name, sep, raw_path = spec.partition("=")
    name, raw_path = name.strip(), raw_path.strip()
    if not sep or not name or not raw_path:
        raise ShowroomError(f"Invalid --track argument (expected NAME=PATH): {spec!r}")
    return name, Path(raw_path)


def _guess_quick_kind(label: str) -> str:
    low = label.lower()
    return "mix" if any(h in low for h in _MIX_HINTS) else "solo"


def build_quick_manifest(
    *, title: str, track_specs: Sequence[tuple[str, Path]], subtitle: str = "", listen_guide: str = "",
) -> ShowroomManifest:
    """Construct a single-card ``showroom.v1`` manifest from ``(label, path)`` pairs."""
    if not track_specs:
        raise ShowroomError("At least one --track NAME=PATH is required")
    tracks: list[TrackEntry] = []
    for label, path in track_specs:
        if not path.is_file():
            raise ShowroomError(f"Track file not found for {label!r}: {path}")
        tracks.append(TrackEntry(label=label, src=str(path), kind=_guess_quick_kind(label)))
    seg = SegmentEntry(
        seg_id="quick_01", title=title, badge="快速多轨单听", meta=f"共 {len(tracks)} 条音轨",
        listen_guide=listen_guide or "点击任意音轨独立试听，播放新音轨时会自动暂停当前正在播放的音轨。",
        voices=(VoiceGroup(name="多轨试听区", tracks=tuple(tracks), summary=f"{len(tracks)} 条独立音轨"),),
    )
    return ShowroomManifest(
        schema=SCHEMA_VERSION, title=title,
        subtitle=subtitle or "离线静态多轨试听台（每条音轨独立播放、互斥切换）",
        kpi_cards=(KpiCard(label="音轨总数", value=f"{len(tracks)} 条"),),
        segments=(seg,),
    )


def _safe_slug(text: str) -> str:
    return _SAFE_SLUG_RE.sub("_", text).strip("_.") or "audio"


def _resolve_source(src: str, base_dir: Path | None) -> Path:
    path = Path(src)
    if path.is_absolute():
        return path
    if base_dir is not None and (base_dir / path).is_file():
        return base_dir / path
    return path


def _mime_for(path: Path) -> str:
    mime, _ = mimetypes.guess_type(path.name)
    return mime or "audio/mpeg"


def _materialize_track_audio(
    track: TrackEntry, *, dest_name: str, audio_dir: Path, base_dir: Path | None,
    audio_mode: AudioMode, trim_pad: float | None,
) -> str:
    if track.src.startswith("data:"):
        return track.src
    track_audio = _resolve_source(track.src, base_dir)
    if not track_audio.is_file():
        raise ShowroomError(f"Audio source not found for track {track.label!r}: {track_audio}")
    ext = track_audio.suffix.lower() or ".wav"
    out_file = audio_dir / f"{dest_name}{ext}"

    if trim_pad is not None and track.start_s is not None and track.end_s is not None:
        start = max(0.0, track.start_s - max(0.0, trim_pad))
        dur = max(0.05, (track.end_s + max(0.0, trim_pad)) - start)
        audio_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
             "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(track_audio), str(out_file)],
            check=True,
        )
        if audio_mode == "inline":
            b64 = base64.b64encode(out_file.read_bytes()).decode("ascii")
            out_file.unlink(missing_ok=True)
            return f"data:{_mime_for(out_file)};base64,{b64}"
        return f"audio/{out_file.name}"

    if audio_mode == "inline":
        b64 = base64.b64encode(track_audio.read_bytes()).decode("ascii")
        return f"data:{_mime_for(track_audio)};base64,{b64}"

    audio_dir.mkdir(parents=True, exist_ok=True)
    if audio_mode == "symlink":
        if out_file.exists() or out_file.is_symlink():
            out_file.unlink()
        out_file.symlink_to(track_audio.resolve())
    else:
        shutil.copy2(track_audio, out_file)
    return f"audio/{out_file.name}"


def _materialize_manifest(
    manifest: ShowroomManifest, *, out_dir: Path, base_dir: Path | None,
    audio_mode: AudioMode, trim_pad: float | None,
) -> ShowroomManifest:
    audio_dir = out_dir / "audio"
    new_segments: list[SegmentEntry] = []
    for s_idx, seg in enumerate(manifest.segments, start=1):
        seg_slug = _safe_slug(seg.seg_id)
        new_voices: list[VoiceGroup] = []
        for v_idx, voice in enumerate(seg.voices):
            new_tracks: list[TrackEntry] = []
            for t_idx, track in enumerate(voice.tracks):
                stem = "inline" if track.src.startswith("data:") else _safe_slug(Path(track.src).stem)
                dest_name = f"s{s_idx:02d}_{seg_slug}_v{v_idx}_t{t_idx}_{stem[:24]}"
                rel_src = _materialize_track_audio(
                    track, dest_name=dest_name, audio_dir=audio_dir, base_dir=base_dir,
                    audio_mode=audio_mode, trim_pad=trim_pad,
                )
                new_tracks.append(replace(track, src=rel_src))
            new_voices.append(replace(voice, tracks=tuple(new_tracks)))
        new_segments.append(replace(seg, voices=tuple(new_voices)))
    return replace(manifest, segments=tuple(new_segments))


def _render_panels(manifest: ShowroomManifest) -> str:
    blocks: list[str] = []
    if manifest.notice:
        blocks.append(f'<div class="notice">{_esc(manifest.notice)}</div>')
    for panel in manifest.mount_panels:
        items_html = "".join(f"<div><strong>{_esc(it.label)}：</strong>{_esc(it.value)}</div>" for it in panel.items)
        blocks.append(
            f'<div class="mount-panel"><div class="mount-title">{_esc(panel.title)}</div>'
            f'<div class="mount-grid">{items_html}</div></div>'
        )
    return "\n".join(blocks)


def _render_kpis(kpis: Sequence[KpiCard]) -> str:
    if not kpis:
        return ""
    cells = "".join(
        f'<div class="kpi-box"><div class="kpi-label">{_esc(k.label)}</div>'
        f'<div class="kpi-num {k.tone if k.tone != "default" else ""}">{_esc(k.value)}</div></div>'
        for k in kpis
    )
    return f'<div class="kpi-bar">{cells}</div>'


def _render_toolbar(segments: Sequence[SegmentEntry]) -> str:
    tag_counts: dict[str, int] = {}
    for seg in segments:
        for tag in dict.fromkeys(seg.filter_tags):
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    buttons = [f'<button type="button" class="filter-btn active" data-filter="__all__">全部（{len(segments)}）</button>']
    buttons.extend(
        f'<button type="button" class="filter-btn" data-filter="{_esc(tag)}">{_esc(tag)}（{count}）</button>'
        for tag, count in tag_counts.items()
    )
    return '<div class="toolbar">' + "".join(buttons) + '<span class="active-status" id="activeStatus">就绪</span></div>'


def _render_checks(checks: Sequence[CheckRow]) -> str:
    if not checks:
        return ""
    rows: list[str] = []
    for chk in checks:
        badge_text = chk.status_label or _STATUS_LABELS.get(chk.status, chk.status)
        row_cls = f"row-{chk.status}" if chk.status in ("fixed", "regressed", "fail") else ""
        detail_html = f'<div class="chk-sub">{_esc(chk.detail)}</div>' if chk.detail else ""
        rows.append(
            f'<tr class="{row_cls}"><td><div class="chk-title">{_esc(chk.name)}</div>{detail_html}</td>'
            f'<td class="mono">{_esc(chk.baseline or "—")}</td><td class="mono">{_esc(chk.candidate or "—")}</td>'
            f'<td><span class="badge badge-{_esc(chk.status)}">{_esc(badge_text)}</span></td>'
            f"<td>{_esc(chk.note or '—')}</td></tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        "<th>校验项</th><th>基线</th><th>候选</th><th>状态</th><th>备注</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _render_track(seg_title: str, voice_name: str, track: TrackEntry) -> str:
    metric_html = f'<span class="metric-val">{_esc(track.metric)}</span>' if track.metric else ""
    aria_label = f"{seg_title} · {voice_name} · {track.label}"
    return (
        f'<div class="track-item track-{_esc(track.kind)}">'
        f'<div class="track-top"><span class="ver-tag ver-{_esc(track.kind)}">{_esc(track.label)}</span>'
        f"{metric_html}</div>"
        f'<audio controls preload="none" src="{_esc(track.src)}" '
        f'data-track-label="{_esc(aria_label)}"></audio></div>'
    )


def _render_segment(index: int, seg: SegmentEntry) -> str:
    badge_html = f'<div class="card-badge">{_esc(seg.badge)}</div>' if seg.badge else ""
    meta_html = f'<div class="clip-meta">{_esc(seg.meta)}</div>' if seg.meta else ""
    kpi_html = ""
    if seg.kpis:
        pills = "".join(
            f'<span class="card-kpi {k.tone if k.tone != "default" else ""}">{_esc(k.text)}</span>' for k in seg.kpis
        )
        kpi_html = f'<div class="card-kpis">{pills}</div>'
    guide_html = f'<p class="guide"><strong>试听导读：</strong>{_esc(seg.listen_guide)}</p>' if seg.listen_guide else ""
    notes_html = ""
    if seg.notes:
        note_cells = "".join(
            f'<div class="note-pill {n.tone if n.tone != "default" else ""}">'
            f"<strong>{_esc(n.label)}：</strong>{_esc(n.value)}</div>"
            for n in seg.notes
        )
        notes_html = f'<div class="note-strip">{note_cells}</div>'

    voice_blocks: list[str] = []
    for voice in seg.voices:
        summary_html = f'<span class="voice-summary">{_esc(voice.summary)}</span>' if voice.summary else ""
        track_blocks = [_render_track(seg.title, voice.name, t) for t in voice.tracks]
        voice_blocks.append(
            f'<div class="voice-group"><div class="voice-header"><span class="voice-name">{_esc(voice.name)}</span>'
            f'{summary_html}</div><div class="track-grid">{"".join(track_blocks)}</div></div>'
        )

    tags_attr = "\x1f".join(seg.filter_tags)
    return (
        f'<section class="card" data-seg-id="{_esc(seg.seg_id)}" data-tags="{_esc(tags_attr)}">'
        f'<div class="card-head"><div>{badge_html}<h2>{index}. {_esc(seg.title)}</h2>{meta_html}</div>{kpi_html}</div>'
        f'{guide_html}{notes_html}<div class="voices-wrap">{"".join(voice_blocks)}</div>'
        f"{_render_checks(seg.checks)}</section>"
    )


def assert_showroom_invariants(page_html: str, *, expected_audio: int | None = None) -> int:
    """Mechanically assert preload='none' on 100% of <audio> tags and zero auto-playback."""
    if _BAD_PRELOAD_RE.search(page_html):
        raise AssertionError("Showroom HTML contains forbidden preload='auto' or preload='metadata'")
    if "autoplay" in page_html.lower():
        raise AssertionError("Showroom HTML contains forbidden autoplay keyword")
    audio_tags = _AUDIO_TAG_RE.findall(page_html)
    if expected_audio is not None and len(audio_tags) != expected_audio:
        raise AssertionError(f"Expected {expected_audio} <audio> tags, found {len(audio_tags)}")
    bad = [tag for tag in audio_tags if 'preload="none"' not in tag]
    if bad:
        raise AssertionError(f"Audio tag(s) missing preload='none': {bad[:3]}")
    return len(audio_tags)


def render_showroom_html(manifest: ShowroomManifest, *, template_path: Path = TEMPLATE) -> str:
    """Render a validated ``ShowroomManifest`` to a standalone static HTML string."""
    generated_at = manifest.generated_at or dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    header_parts = [f"<h1>{_esc(manifest.title)}</h1>"]
    if manifest.subtitle:
        header_parts.append(f"<p>{_esc(manifest.subtitle)}</p>")
    meta_pieces = [p for p in (f"生成时间：{generated_at}", manifest.meta_line) if p]
    header_parts.append(f'<div class="meta-line">{_esc(" ｜ ".join(meta_pieces))}</div>')

    cards_html = "\n".join(_render_segment(i, seg) for i, seg in enumerate(manifest.segments, start=1))
    tpl = template_path.read_text(encoding="utf-8")
    page_html = (
        tpl.replace("__PAGE_TITLE__", _esc(manifest.title))
        .replace("__HEADER_HTML__", "".join(header_parts))
        .replace("__PANELS_HTML__", _render_panels(manifest))
        .replace("__KPI_HTML__", _render_kpis(manifest.kpi_cards))
        .replace("__TOOLBAR_HTML__", _render_toolbar(manifest.segments))
        .replace("__CARDS_HTML__", cards_html)
    )
    expected_audio = sum(len(v.tracks) for seg in manifest.segments for v in seg.voices)
    assert_showroom_invariants(page_html, expected_audio=expected_audio)
    return page_html


def build_showroom(
    manifest: ShowroomManifest, *, out_dir: Path, base_dir: Path | None = None,
    audio_mode: AudioMode = "copy", trim_pad: float | None = None, template_path: Path = TEMPLATE,
) -> ShowroomSummary:
    """Materialize audio assets, render ``index.html``, verify invariants, and write ``summary.json``."""
    if audio_mode not in VALID_AUDIO_MODES:
        raise ShowroomError(f"Unsupported audio_mode {audio_mode!r} (expected one of {VALID_AUDIO_MODES})")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved = _materialize_manifest(
        manifest, out_dir=out_dir, base_dir=base_dir, audio_mode=audio_mode, trim_pad=trim_pad,
    )
    page_html = render_showroom_html(resolved, template_path=template_path)
    track_count = sum(len(v.tracks) for seg in resolved.segments for v in seg.voices)
    check_count = sum(len(seg.checks) for seg in resolved.segments)
    verified = assert_showroom_invariants(page_html, expected_audio=track_count)

    index_path = out_dir / "index.html"
    index_path.write_text(page_html, encoding="utf-8")
    summary: ShowroomSummary = {
        "schema": SCHEMA_VERSION, "title": resolved.title, "out_dir": str(out_dir),
        "index_html": str(index_path), "segment_count": len(resolved.segments),
        "track_count": track_count, "check_count": check_count,
        "audio_mode": audio_mode, "verified_preload_none_audio_tags": verified,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary
