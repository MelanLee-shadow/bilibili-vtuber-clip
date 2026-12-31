#!/usr/bin/env python3
"""CLI for the standalone multi-track waveform timeline review page generator."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from autoslice.manual_lane.multitrack_timeline import (
    DEFAULT_SEGMENT_S,
    MAX_TRACKS,
    MIN_TRACKS,
    TimelineManifest,
    TrackSpec,
    build_timeline_site,
    load_manifest,
    parse_srt_cues,
    validate_export_file,
)
from autoslice.manual_lane.multitrack_timeline_io import (
    build_manifest_from_clip,
    export_review_to_srt,
    export_review_to_truth,
)


def _parse_track_arg(raw: str) -> tuple[str, Path]:
    if "=" not in raw:
        raise ValueError(f"--track must use NAME=AUDIO_PATH format, got: {raw!r}")
    name, audio_str = raw.split("=", 1)
    name = name.strip()
    audio_str = audio_str.strip()
    if not name or not audio_str:
        raise ValueError(f"--track requires both NAME and AUDIO_PATH, got: {raw!r}")
    return name, Path(audio_str).expanduser().resolve()


def _parse_quick_track(raw: str, idx: int) -> TrackSpec:
    name, audio_path = _parse_track_arg(raw)
    return TrackSpec(id=f"track_{idx}", name=name, audio_path=audio_path)


def _cmd_build(args: argparse.Namespace) -> int:
    manifest = load_manifest(Path(args.manifest).expanduser().resolve())
    summary = build_timeline_site(
        manifest,
        Path(args.out_dir).expanduser().resolve(),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_quick(args: argparse.Namespace) -> int:
    raw_tracks: list[str] = list(args.track or [])
    if not (MIN_TRACKS <= len(raw_tracks) <= MAX_TRACKS):
        raise ValueError(
            f"Provide between {MIN_TRACKS} and {MAX_TRACKS} --track entries, got {len(raw_tracks)}."
        )
    tracks = tuple(_parse_quick_track(item, idx + 1) for idx, item in enumerate(raw_tracks))
    mix_track = None
    if args.mix:
        mix_track = TrackSpec(
            id="mix",
            name="混音总轨",
            audio_path=Path(args.mix).expanduser().resolve(),
            is_mix=True,
        )
    cues = ()
    if args.srt:
        name_map = {t.name: t.id for t in tracks}
        cues = tuple(
            parse_srt_cues(
                Path(args.srt).expanduser().resolve(),
                default_track_id=tracks[0].id,
                track_name_to_id=name_map,
            )
        )
    manifest = TimelineManifest(
        title=args.title.strip() or "多轨字幕审校",
        subtitle=(args.subtitle or "").strip(),
        segment_s=float(args.segment_s),
        tracks=tracks,
        mix_track=mix_track,
        cues=cues,
    )
    summary = build_timeline_site(
        manifest,
        Path(args.out_dir).expanduser().resolve(),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_from_clip(args: argparse.Namespace) -> int:
    clip_dir = Path(args.clip_dir).expanduser().resolve()
    out_dir = Path(args.out_dir).expanduser().resolve()
    people = [p.strip() for p in (args.people or "").split(",") if p.strip()]
    media_path = Path(args.media).expanduser().resolve() if args.media else None
    explicit_tracks = tuple(_parse_track_arg(item) for item in (args.track or []))
    manifest = build_manifest_from_clip(
        clip_dir,
        out_dir,
        people,
        title=(args.title or "").strip(),
        subtitle=(args.subtitle or "").strip(),
        media_path=media_path,
        explicit_tracks=explicit_tracks,
        segment_s=float(args.segment_s),
    )
    summary = build_timeline_site(manifest, out_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    export_path = Path(args.export).expanduser().resolve()
    ok, errors = validate_export_file(export_path)
    result = {"ok": ok, "export": str(export_path), "errors": errors}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _cmd_export_srt(args: argparse.Namespace) -> int:
    review_path = Path(args.review).expanduser().resolve()
    out_srt = Path(args.out_srt).expanduser().resolve()
    out_persons = Path(args.out_persons).expanduser().resolve() if args.out_persons else None
    summary = export_review_to_srt(
        review_path,
        out_srt,
        out_persons=out_persons,
        host_name=(args.host or "").strip(),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_export_truth(args: argparse.Namespace) -> int:
    review_path = Path(args.review).expanduser().resolve()
    out_truth = Path(args.out).expanduser().resolve()
    out_label = (
        Path(args.out_label_export).expanduser().resolve() if args.out_label_export else None
    )
    summary = export_review_to_truth(
        review_path,
        args.cid.strip(),
        out_truth,
        out_label_export=out_label,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build and validate standalone multi-track waveform timeline review pages."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Build from a timeline-input.v1 JSON manifest.")
    p_build.add_argument("--manifest", required=True, help="Path to timeline_manifest.json")
    p_build.add_argument("--out-dir", required=True, help="Output directory for index.html + audio/")
    p_build.set_defaults(func=_cmd_build)

    p_quick = sub.add_parser("quick", help="Quickly build from 2-5 NAME=AUDIO_PATH tracks.")
    p_quick.add_argument("--out-dir", required=True, help="Output directory for index.html + audio/")
    p_quick.add_argument("--title", required=True, help="Page title")
    p_quick.add_argument("--subtitle", default="", help="Optional subtitle")
    p_quick.add_argument(
        "--track",
        action="append",
        required=True,
        help="Speaker track in NAME=AUDIO_PATH format (repeat 2-5 times)",
    )
    p_quick.add_argument("--mix", default="", help="Optional mix track audio path")
    p_quick.add_argument("--srt", default="", help="Optional prefill SRT subtitle path")
    p_quick.add_argument(
        "--segment-s",
        type=float,
        default=DEFAULT_SEGMENT_S,
        help="Segment length in seconds (default: 15)",
    )
    p_quick.set_defaults(func=_cmd_quick)

    p_clip = sub.add_parser(
        "from-clip",
        help="Build from a clip directory (strictly prefers separated multi-VOD tracks over shared_mix).",
    )
    p_clip.add_argument("--clip-dir", required=True, help="Clip directory path")
    p_clip.add_argument("--out-dir", required=True, help="Output directory for index.html + audio/")
    p_clip.add_argument("--people", default="", help="Comma-separated speaker names P1,P2[,P3...]")
    p_clip.add_argument("--media", default="", help="Optional media/audio path fallback")
    p_clip.add_argument("--title", default="", help="Optional page title")
    p_clip.add_argument("--subtitle", default="", help="Optional subtitle prefix")
    p_clip.add_argument(
        "--track",
        action="append",
        default=[],
        help="Optional explicit separated track NAME=AUDIO_PATH (repeat 2-5 times)",
    )
    p_clip.add_argument(
        "--segment-s",
        type=float,
        default=DEFAULT_SEGMENT_S,
        help="Segment length in seconds (default: 15)",
    )
    p_clip.set_defaults(func=_cmd_from_clip)

    p_val = sub.add_parser("validate", help="Validate an exported multitrack-timeline-v1 JSON.")
    p_val.add_argument("--export", required=True, help="Path to exported review JSON")
    p_val.set_defaults(func=_cmd_validate)

    p_srt = sub.add_parser("export-srt", help="Export review JSON to speaker.srt (+ persons.json).")
    p_srt.add_argument("--review", required=True, help="Path to exported multitrack-timeline-v1 JSON")
    p_srt.add_argument("--out-srt", required=True, help="Output speaker.srt path")
    p_srt.add_argument("--out-persons", default="", help="Optional output persons.json path")
    p_srt.add_argument("--host", default="", help="Optional host name (defaults to first track)")
    p_srt.set_defaults(func=_cmd_export_srt)

    p_truth = sub.add_parser("export-truth", help="Export review JSON to timeline-truth-v1 JSON.")
    p_truth.add_argument("--review", required=True, help="Path to exported multitrack-timeline-v1 JSON")
    p_truth.add_argument("--cid", required=True, help="Clip identifier")
    p_truth.add_argument("--out", required=True, help="Output timeline-truth-v1 JSON path")
    p_truth.add_argument(
        "--out-label-export",
        default="",
        help="Optional speaker_label_page.py compatible export JSON path",
    )
    p_truth.set_defaults(func=_cmd_export_truth)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
