#!/usr/bin/env python3
"""Static multi-track audio comparison showroom CLI (Mechanism 2).

Two subcommands:
  build: render a multi-segment comparison showroom from a ``showroom.v1`` JSON manifest.
  quick: generate a one-page multi-track solo audition showroom directly from ``NAME=PATH`` pairs.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autoslice.manual_lane.multitrack_showroom import (
    VALID_AUDIO_MODES,
    ShowroomError,
    build_quick_manifest,
    build_showroom,
    load_manifest,
    parse_track_arg,
)


def _cmd_build(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    manifest = load_manifest(manifest_path)
    summary = build_showroom(
        manifest,
        out_dir=Path(args.out_dir),
        base_dir=manifest_path.parent,
        audio_mode=args.audio_mode,
        trim_pad=args.trim_pad,
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def _cmd_quick(args: argparse.Namespace) -> int:
    specs = [parse_track_arg(item) for item in args.track]
    manifest = build_quick_manifest(
        title=args.title,
        track_specs=specs,
        subtitle=args.subtitle,
        listen_guide=args.guide,
    )
    summary = build_showroom(
        manifest,
        out_dir=Path(args.out_dir),
        audio_mode=args.audio_mode,
    )
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="build showroom from a showroom.v1 JSON manifest")
    p_build.add_argument("--manifest", required=True, help="path to showroom.v1 manifest JSON")
    p_build.add_argument("--out-dir", required=True, help="output directory for index.html and audio/")
    p_build.add_argument(
        "--audio-mode",
        choices=VALID_AUDIO_MODES,
        default="copy",
        help="how to place audio assets (default: copy)",
    )
    p_build.add_argument(
        "--trim-pad",
        type=float,
        default=None,
        help="optional seconds of padding when trimming tracks with start_s/end_s via ffmpeg",
    )
    p_build.set_defaults(fn=_cmd_build)

    p_quick = sub.add_parser("quick", help="quickly build a multi-track solo audition page from NAME=PATH pairs")
    p_quick.add_argument("--out-dir", required=True, help="output directory for index.html and audio/")
    p_quick.add_argument("--title", required=True, help="page title")
    p_quick.add_argument(
        "--track",
        action="append",
        required=True,
        help="repeatable NAME=PATH track entry (e.g. --track 混音=mix.wav --track 轨A=t0.wav)",
    )
    p_quick.add_argument("--subtitle", default="", help="optional subtitle")
    p_quick.add_argument("--guide", default="", help="optional listening guide")
    p_quick.add_argument(
        "--audio-mode",
        choices=VALID_AUDIO_MODES,
        default="copy",
        help="how to place audio assets (default: copy)",
    )
    p_quick.set_defaults(fn=_cmd_quick)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.fn(args))
    except ShowroomError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
