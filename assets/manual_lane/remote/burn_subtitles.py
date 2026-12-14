#!/usr/bin/env python3
"""Keyframe-aligned stitchable partial subtitle reburn for Step 5 (`REBURN-COST`, census #118).

Stdlib-only remote helper executed on the media host.

Modes:
1. Stamp after a full stitchable burn:
     burn_subtitles.py --stamp CUT FINAL_ASS MAIN_BURNED
   Records `<MAIN_BURNED>.meta.json` binding `(cut_size, cut_mtime_ns, ass_sha256)` to `stitchable-burn.v1`.

2. Partial reburn on a subtitle edit (e.g. Step 9 review rewind):
     burn_subtitles.py CUT FINAL_ASS FONTS_DIR MAIN_BURNED PREV_ASS
   - Requires `<MAIN_BURNED>.meta.json` to match `CUT` and `PREV_ASS` (so a pre-upgrade non-stitchable video, a Step 2
     recut, or an interrupted prior burn falls back to a full burn).
   - Requires non-`Dialogue:` header/style lines of `PREV_ASS` and `FINAL_ASS` to match.
   - Maps the multiset symmetric difference of `Dialogue:` lines onto `MAIN_BURNED` keyframe GOPs; if > 65% of frames
     are dirty, exits 2 so the caller runs a single-pass full burn.
   - Splits `MAIN_BURNED` losslessly by `-segment_frames`, re-encodes only dirty GOP runs from `CUT` with matching
     `libx264 -g 120 -x264-params stitchable=1` stream parameters and original ASS timestamps, muxes with `CUT` audio,
     and verifies stream contract, exact frame count, duration, and zero-error full decode before replacing
     `MAIN_BURNED`.  Any mismatch exits 2 without touching `MAIN_BURNED` so the caller falls back to full `ffmpeg`.
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TypedDict

sys.dont_write_bytecode = True

META_SCHEMA = "stitchable-burn.v1"
GOP_KEYINT = "120"
MAX_DIRTY_SHARE = 0.65
PAD_S = 0.05
SEEK_PREROLL_S = 5.0
DURATION_TOLERANCE_S = 0.05
EXIT_FALLBACK = 2
_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{1,3})$")


class BurnMeta(TypedDict):
    schema: str
    cut_size: int
    cut_mtime_ns: int
    ass_sha256: str


class StreamInfo(TypedDict):
    width: int
    height: int
    pix_fmt: str
    r_frame_rate: str
    fps: float
    timescale: int
    duration_s: float


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def meta_path(main_burned: Path) -> Path:
    return main_burned.with_name(main_burned.name + ".meta.json")


def effective_ass(ass: Path) -> Path:
    """Use the sibling visual `<ass>.burn.ass` when present, otherwise canonical `<ass>`."""
    visual = ass.with_suffix(".burn.ass")
    return visual if visual.is_file() else ass


def write_stamp(cut: Path, ass: Path, main_burned: Path) -> None:
    target_ass = effective_ass(ass)
    if not (cut.is_file() and target_ass.is_file() and main_burned.is_file()):
        raise RuntimeError("missing burn inputs for stamp")
    st = cut.stat()
    doc: BurnMeta = {
        "schema": META_SCHEMA,
        "cut_size": st.st_size,
        "cut_mtime_ns": st.st_mtime_ns,
        "ass_sha256": _sha256(target_ass),
    }
    target = meta_path(main_burned)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)


def _parse_ass_time(raw: str) -> float | None:
    m = _ASS_TIME_RE.match(raw.strip())
    if not m:
        return None
    h, mm, ss, frac = m.groups()
    scale = 1000.0 if len(frac) == 3 else (100.0 if len(frac) == 2 else 10.0)
    return int(h) * 3600.0 + int(mm) * 60.0 + int(ss) + int(frac) / scale


def _split_ass(text: str) -> tuple[list[str], collections.Counter[str]]:
    header: list[str] = []
    dialogues: collections.Counter[str] = collections.Counter()
    for line in text.replace("\r\n", "\n").splitlines():
        if line.startswith("Dialogue:"):
            dialogues[line] += 1
        else:
            header.append(line)
    return header, dialogues


def changed_dialogue_spans(prev_text: str, new_text: str) -> list[tuple[float, float]] | None:
    """Return changed `(start_s, end_s)` spans, `[]` if identical, or `None` if headers/styles differ or parse fails."""
    prev_hdr, prev_dlg = _split_ass(prev_text)
    new_hdr, new_dlg = _split_ass(new_text)
    if prev_hdr != new_hdr:
        return None
    diff = list((prev_dlg - new_dlg).elements()) + list((new_dlg - prev_dlg).elements())
    if not diff:
        return []
    spans: list[tuple[float, float]] = []
    for line in diff:
        parts = line.split(",", 9)
        if len(parts) < 10:
            return None
        start_s = _parse_ass_time(parts[1])
        end_s = _parse_ass_time(parts[2])
        if start_s is None or end_s is None or end_s < start_s:
            return None
        spans.append((start_s, end_s))
    return spans


def _probe_stream(path: Path) -> StreamInfo | None:
    done = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,time_base:format=duration",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        return None
    try:
        payload = json.loads(done.stdout)
        streams = payload.get("streams") or []
        v_streams = [s for s in streams if s.get("codec_type") == "video"]
        a_streams = [s for s in streams if s.get("codec_type") == "audio"]
        if len(v_streams) != 1 or len(a_streams) != 1 or len(streams) != 2:
            return None
        vs = v_streams[0]
        if vs.get("codec_name") != "h264":
            return None
        tb_num, tb_den = (int(x) for x in str(vs["time_base"]).split("/", 1))
        fr_num, fr_den = (int(x) for x in str(vs["r_frame_rate"]).split("/", 1))
        if tb_num != 1 or tb_den <= 0 or fr_num <= 0 or fr_den <= 0:
            return None
        dur_raw = (payload.get("format") or {}).get("duration")
        if dur_raw is None:
            return None
        dur = float(str(dur_raw))
        if not math.isfinite(dur) or dur <= 0:
            return None
        return {
            "width": int(vs["width"]),
            "height": int(vs["height"]),
            "pix_fmt": str(vs["pix_fmt"]),
            "r_frame_rate": str(vs["r_frame_rate"]),
            "fps": fr_num / fr_den,
            "timescale": tb_den,
            "duration_s": dur,
        }
    except (KeyError, TypeError, ValueError):
        return None


def _probe_video_packets(path: Path) -> list[tuple[float, bool]] | None:
    done = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "packet=pts_time,flags", "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        return None
    try:
        packets = json.loads(done.stdout).get("packets")
        if not isinstance(packets, list) or not packets:
            return None
        return [(float(p["pts_time"]), "K" in str(p.get("flags") or "")) for p in packets]
    except (KeyError, TypeError, ValueError):
        return None


def _escape_single_quoted(path: Path) -> str:
    return str(path).replace("\\", "\\\\").replace("'", r"\'")


def _subtitles_filter(ass: Path, fonts_dir: Path | None) -> str:
    base = f"subtitles='{_escape_single_quoted(ass)}'"
    if fonts_dir is not None and fonts_dir.is_dir():
        return f"{base}:fontsdir='{_escape_single_quoted(fonts_dir)}'"
    return base


def plan_gop_runs(
    keyframes: list[tuple[int, float]],
    total_frames: int,
    dirty_spans: list[tuple[float, float]],
) -> tuple[list[tuple[int, int, float, bool]], int]:
    """Coalesce keyframe GOPs into `(k_start, k_end, pts_start, is_dirty)` runs plus `dirty_frames`."""
    padded = [(lo - PAD_S, hi + PAD_S) for lo, hi in dirty_spans]
    runs: list[tuple[int, int, float, bool]] = []
    dirty_frames = 0
    for idx, (k_a, t_a) in enumerate(keyframes):
        k_b = keyframes[idx + 1][0] if idx + 1 < len(keyframes) else total_frames
        t_b = keyframes[idx + 1][1] if idx + 1 < len(keyframes) else float("inf")
        is_dirty = any(t_a <= hi and t_b >= lo for lo, hi in padded)
        if is_dirty:
            dirty_frames += k_b - k_a
        if runs and runs[-1][3] == is_dirty:
            prev_a, _prev_b, prev_ta, _ = runs[-1]
            runs[-1] = (prev_a, k_b, prev_ta, is_dirty)
        else:
            runs.append((k_a, k_b, t_a, is_dirty))
    return runs, dirty_frames


def partial_reburn(cut: Path, final_ass: Path, fonts_dir: Path | None, main_burned: Path, prev_ass: Path) -> int:
    stamp_file = meta_path(main_burned)
    eff_final = effective_ass(final_ass)
    eff_prev = effective_ass(prev_ass)
    if (eff_final == final_ass) != (eff_prev == prev_ass):
        return EXIT_FALLBACK
    if not (cut.is_file() and eff_final.is_file() and main_burned.is_file() and eff_prev.is_file() and stamp_file.is_file()):
        return EXIT_FALLBACK
    try:
        meta = json.loads(stamp_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return EXIT_FALLBACK
    cut_st = cut.stat()
    if (
        not isinstance(meta, dict)
        or meta.get("schema") != META_SCHEMA
        or meta.get("cut_size") != cut_st.st_size
        or meta.get("cut_mtime_ns") != cut_st.st_mtime_ns
        or meta.get("ass_sha256") != _sha256(eff_prev)
    ):
        return EXIT_FALLBACK

    spans = changed_dialogue_spans(eff_prev.read_text(encoding="utf-8"), eff_final.read_text(encoding="utf-8"))
    if spans is None:
        return EXIT_FALLBACK

    orig_info = _probe_stream(main_burned)
    if orig_info is None:
        return EXIT_FALLBACK
    if not spans:
        write_stamp(cut, final_ass, main_burned)
        print("PARTIAL_REBURN_NOOP dirty_frames=0")
        return 0

    packets = _probe_video_packets(main_burned)
    if packets is None or len(packets) < 2 or not packets[0][1]:
        return EXIT_FALLBACK
    total_frames = len(packets)
    keyframes = [(idx, pts) for idx, (pts, is_key) in enumerate(packets) if is_key]
    if len(keyframes) < 2:
        return EXIT_FALLBACK

    runs, dirty_frames = plan_gop_runs(keyframes, total_frames, spans)
    if dirty_frames <= 0 or dirty_frames > total_frames * MAX_DIRTY_SHARE or all(r[3] for r in runs):
        return EXIT_FALLBACK

    boundaries = [r[0] for r in runs[1:]]
    if not boundaries:
        return EXIT_FALLBACK

    main_burned.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".partial-burn-", dir=main_burned.parent) as work_raw:
        work = Path(work_raw)
        split = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(main_burned), "-map", "0:v:0", "-c:v", "copy", "-an",
                "-f", "segment", "-segment_frames", ",".join(str(b) for b in boundaries),
                "-reset_timestamps", "1", str(work / "part_%03d.mp4"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if split.returncode != 0:
            return EXIT_FALLBACK

        sub_filter = _subtitles_filter(eff_final, fonts_dir)
        pieces: list[Path] = []
        for idx, (k_a, k_b, t_a, is_dirty) in enumerate(runs):
            want_frames = k_b - k_a
            if not is_dirty:
                part = work / f"part_{idx:03d}.mp4"
                part_pkts = _probe_video_packets(part) if part.is_file() else None
                if part_pkts is None or len(part_pkts) != want_frames or not part_pkts[0][1]:
                    return EXIT_FALLBACK
                pieces.append(part)
            else:
                dirty_out = work / f"dirty_{idx:03d}.mp4"
                if k_a == 0:
                    in_args = ["-i", str(cut)]
                    vf = sub_filter
                else:
                    seek_s = max(0.0, t_a - SEEK_PREROLL_S)
                    trim_s = max(0.0, t_a - 0.5 / orig_info["fps"])
                    in_args = ["-ss", f"{seek_s:.6f}", "-copyts", "-i", str(cut)]
                    vf = f"trim=start={trim_s:.6f},{sub_filter},setpts=PTS-STARTPTS"
                enc = subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        *in_args, "-map", "0:v:0", "-an",
                        "-vf", vf, "-frames:v", str(want_frames),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-g", GOP_KEYINT, "-x264-params", "stitchable=1",
                        "-pix_fmt", orig_info["pix_fmt"], "-r", orig_info["r_frame_rate"],
                        "-video_track_timescale", str(orig_info["timescale"]),
                        str(dirty_out),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if enc.returncode != 0:
                    return EXIT_FALLBACK
                dirty_pkts = _probe_video_packets(dirty_out)
                if dirty_pkts is None or len(dirty_pkts) != want_frames or not dirty_pkts[0][1]:
                    return EXIT_FALLBACK
                pieces.append(dirty_out)

        concat_list = work / "concat.txt"
        concat_list.write_text(
            "".join(f"file '{_escape_single_quoted(piece)}'\n" for piece in pieces),
            encoding="utf-8",
        )
        candidate = work / "candidate.mp4"
        mux = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-i", str(cut), "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy", "-c:a", "copy", "-movflags", "+faststart",
                str(candidate),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if mux.returncode != 0 or not candidate.is_file():
            return EXIT_FALLBACK

        cand_info = _probe_stream(candidate)
        cand_pkts = _probe_video_packets(candidate)
        if (
            cand_info is None
            or cand_pkts is None
            or len(cand_pkts) != total_frames
            or cand_info["width"] != orig_info["width"]
            or cand_info["height"] != orig_info["height"]
            or cand_info["pix_fmt"] != orig_info["pix_fmt"]
            or abs(cand_info["duration_s"] - orig_info["duration_s"]) > DURATION_TOLERANCE_S
        ):
            return EXIT_FALLBACK

        decode = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-i", str(candidate), "-f", "null", "-"],
            capture_output=True,
            text=True,
            check=False,
        )
        if decode.returncode != 0 or (decode.stderr or "").strip():
            return EXIT_FALLBACK

        os.replace(candidate, main_burned)
        write_stamp(cut, final_ass, main_burned)
        dirty_run_count = sum(1 for r in runs if r[3])
        print(f"PARTIAL_REBURN_OK dirty_frames={dirty_frames} total_frames={total_frames} dirty_runs={dirty_run_count}")
        return 0


def main(argv: list[str]) -> int:
    if len(argv) == 5 and argv[1] == "--stamp":
        write_stamp(Path(argv[2]), Path(argv[3]), Path(argv[4]))
        return 0
    if len(argv) == 6:
        fonts = Path(argv[3]) if argv[3] else None
        return partial_reburn(Path(argv[1]), Path(argv[2]), fonts, Path(argv[4]), Path(argv[5]))
    print("usage: burn_subtitles.py [--stamp CUT ASS MAIN_BURNED | CUT FINAL_ASS FONTS_DIR MAIN_BURNED PREV_ASS]", file=sys.stderr)
    return EXIT_FALLBACK


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
