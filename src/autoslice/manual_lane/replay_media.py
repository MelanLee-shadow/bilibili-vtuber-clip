"""The media work of the recording-gap rescue: probe, the three gates, the keyframe cut, the seam check, the danmaku of a cut.

Everything here reads and writes local files and runs ffmpeg/ffprobe (the host tool, replay_rescue.py, runs it on the media host).
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ops.recording import recording_continuity as continuity

from .lane_rules import rules as lane_rules
from .replay_align import AlignError, MediaTimeout, locate, pcm
from .replay_job import inside
from .replay_rescue_config import SECTION, Rules


class GateFailed(Exception):
    """A media gate refused the file: `gate` is size / duration / decode, `detail` what was read."""

    def __init__(self, gate: str, detail: str) -> None:
        super().__init__(f"{gate}: {detail}")
        self.gate, self.detail = gate, detail


def _limit(name: str) -> float:
    return float(lane_rules(SECTION)[name])           # type: ignore[arg-type]


def _run(command: Sequence[str], *, kind: str = "media") -> subprocess.CompletedProcess[str]:
    """A bounded ffmpeg/ffprobe call: `probe_timeout_s` for a probe, `media_timeout_s` for a decode, cut or audio read (lane_rules
    replay_rescue); a call that hangs is MediaTimeout, never a held lock."""
    try:
        return subprocess.run(list(command), capture_output=True, text=True, check=False, timeout=_limit(f"{kind}_timeout_s"))
    except subprocess.TimeoutExpired as exc:
        raise MediaTimeout(f"{command[0]} did not finish within {_limit(f'{kind}_timeout_s'):.0f} s") from exc


def duration(path: str | Path) -> float | None:
    """The container duration in seconds, or None when ffprobe cannot read the file."""
    run = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], kind="probe")
    try:
        return float(run.stdout.strip())
    except ValueError:
        return None


def keyframes(path: str | Path) -> list[float]:
    """The presentation times of the video stream's keyframes, ascending (what a stream-copy cut can start at)."""
    run = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey", "-show_entries", "frame=pts_time,pkt_pts_time",
                "-of", "csv=p=0", str(path)])       # a whole replay's keyframe scan decodes them: a media-sized limit
    times = []
    for line in run.stdout.splitlines():
        for field in line.split(","):
            try:
                times.append(float(field))
                break
            except ValueError:
                continue
    return sorted(set(times))


_TIME = re.compile(r"time=(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


def _decode(path: str | Path, selector: str, pattern: str) -> tuple[int, float]:
    """One stream decoded to the end into nothing: (the errors it raised, the seconds it really decoded - ffmpeg's own progress clock)."""
    run = _run(["ffmpeg", "-nostdin", "-v", "error", "-stats", "-threads", "2", "-i", str(path), "-map", selector, "-f", "null", "-"])
    seen = _TIME.findall(run.stderr)
    decoded = 0.0 if not seen else int(seen[-1][0]) * 3600 + int(seen[-1][1]) * 60 + float(seen[-1][2])
    return len(re.findall(pattern, run.stderr, flags=re.IGNORECASE)) + (0 if run.returncode == 0 else 1), decoded


def gates(path: str | Path, *, min_bytes: float, min_seconds: float, max_seconds: float, rules: Rules) -> dict[str, float | int]:
    """The three gates, all required: the size floor, the duration window, and an independent full decode of the video stream and of
    the audio stream with zero errors.  Returns what was read; raises GateFailed on the first gate that is not met.  The window is the
    caller's, from something other than the file (the listing's duration, or what the stretch needs); on top of it the container's duration
    must be what the decode really reached (`duration_slack_s`): a file cut short after its header says it is longer, and only the decode
    shows it - whether or not the listing gave a duration."""
    size = Path(path).stat().st_size
    if size < min_bytes:
        raise GateFailed("size", f"{size} bytes, less than {min_bytes:.0f}")
    seconds = duration(path)
    if seconds is None:
        raise GateFailed("duration", "the container's duration cannot be read")
    if not min_seconds <= seconds <= max_seconds:
        raise GateFailed("duration", f"{seconds:.3f} s, outside {min_seconds:.3f} to {max_seconds:.3f}")
    (video, decoded_video), (audio, decoded_audio) = (_decode(path, sel, rules.decode_error_pattern) for sel in ("0:v:0", "0:a:0"))
    if video or audio:
        raise GateFailed("decode", f"{video} video and {audio} audio decode errors")
    short = min(decoded_video, decoded_audio)
    if short < seconds - rules.duration_slack_s:
        raise GateFailed("duration", f"the container says {seconds:.1f} s but the decode reached {short:.1f} s: the file is cut short")
    return {"bytes": size, "duration": seconds, "decoded": round(short, 2), "video_decode_errors": video, "audio_decode_errors": audio}


_TB = re.compile(r"^#tb 0: (\d+)/(\d+)")


def _seek(media: str | Path, start: float) -> list[str]:
    """The input-side seek of a stream-copy cut that asks for `start`: `-ss start`, and nothing when `start` is at or before the file's first
    keyframe.  ffmpeg's FLV seek cannot land on the first keyframe: an `-ss` of 0, of the keyframe's own time or of anything just after it
    skips the whole first GOP (ffmpeg 4.4.2: a file whose first keyframe is at 0.033 s came out with its picture from 4.2 s and its sound from
    0.667 s), so the head is read from the beginning instead.  `first_timestamp` and `cut_copy` both take this one decision, so the start the one
    reports is the start the other makes.  AlignError CUT_START_UNREADABLE when the file has no video keyframe to read."""
    run = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1", "-show_entries", "packet=pts_time,flags",
                "-of", "csv=p=0", str(media)], kind="probe")
    head = run.stdout.strip().split(",")
    if len(head) < 2 or "K" not in head[1]:
        raise AlignError("CUT_START_UNREADABLE", f"{Path(media).name} does not begin with a readable video keyframe")
    try:
        first = float(head[0])
    except ValueError as exc:
        raise AlignError("CUT_START_UNREADABLE", f"{Path(media).name}: the first keyframe has no presentation time") from exc
    return [] if start <= first else ["-ss", f"{start:.6f}"]


def first_timestamp(media: str | Path, start: float) -> float:
    """Where a stream-copy cut that asks for `start` really begins, on the source's own clock.  An input-side `-ss` with `-c copy` starts at
    a keyframe at or before `start`, and which one depends on how the container rounds - a printed keyframe time that is rounded down can
    land one whole GOP early, and a real replay's GOP is 2 to 10 s.  So the cut is not trusted to start where it was asked to: the same
    seek is made into ffmpeg's `framecrc` with the source timestamps kept, and the presentation time of the first packet it yields is the
    answer (for a start at or before the file's first keyframe, no seek is made: see `_seek`).  AlignError CUT_START_UNREADABLE when ffmpeg yields none."""
    run = _run(["ffmpeg", "-nostdin", "-v", "error", *_seek(media, start), "-i", str(media), "-map", "0:v:0", "-c", "copy", "-copyts",
                "-frames:v", "4", "-f", "framecrc", "-"], kind="probe")
    base: tuple[int, int] | None = None
    for line in run.stdout.splitlines():
        if (tb := _TB.match(line)) is not None:
            base = (int(tb.group(1)), int(tb.group(2)))
        elif base is not None and line and not line.startswith("#"):
            columns = [c.strip() for c in line.split(",")]
            if len(columns) >= 3:
                return float(columns[2]) * base[0] / base[1]
    raise AlignError("CUT_START_UNREADABLE", f"ffmpeg gave no packet for a cut of {Path(media).name} at {start:.3f} s")


def cut_copy(media: str | Path, start: float, end: float, out: str | Path, *, work: str | Path) -> float:
    """`[start, end)` of `media` (the downloaded replay, or another recorder's copy of a recording) by stream copy - no encoder - into the
    FLV `out`, which must lie inside the job's work directory `work` (ffmpeg's `-y` overwrites it); both ends are keyframes the caller
    chose.  Returns the cut's duration."""
    inside(work, out)
    run = _run(["ffmpeg", "-nostdin", "-v", "error", *_seek(media, start), "-to", f"{end:.6f}", "-i", str(media), "-map", "0:v:0",
                "-map", "0:a:0", "-c", "copy", "-avoid_negative_ts", "make_zero", "-f", "flv", "-y", str(out)])
    seconds = duration(out) if run.returncode == 0 else None
    if seconds is None:
        raise GateFailed("cut", f"ffmpeg rc={run.returncode} {run.stderr[-200:]}")
    return seconds


def join(template_path: str | Path, template_from: float, haystack_path: str | Path, lo: float, hi: float, *, length: float,
         rules: Rules) -> dict[str, float]:
    """Where `length` seconds of one file (from `template_from`) sit inside `[lo, hi]` of another: a seam between two slices of one stream
    - the tail of a piece in the head of the next, the end of the surviving recording before the stretch in the first piece, the head of
    the recording after it in the last piece.  The correlation must be high and unique (`junction_min_ncc`); returns the position in the
    haystack file and the ncc, else AlignError SEAM_MISMATCH."""
    template = pcm(str(template_path), max(0.0, template_from), length)
    start = max(0.0, lo)
    hit = locate(template, pcm(str(haystack_path), start, max(hi - start, length + 1.0)))
    if hit is None or hit.ncc < rules.junction_min_ncc or hit.rival > 0.5 * hit.ncc:
        raise AlignError("SEAM_MISMATCH", f"{Path(template_path).name} at {template_from:.0f} s is not found in {Path(haystack_path).name} "
                         f"between {lo:.0f} and {hi:.0f} s (ncc {0.0 if hit is None else hit.ncc:.2f}, less than {rules.junction_min_ncc:g}, "
                         "or not unique)")
    return {"at": round(start + hit.at, 3), "ncc": round(hit.ncc, 3)}


# ----- danmaku of a cut -----------------------------------------------------------------------------------------------------------

_ROW = re.compile(r"^  <(d|sc|gift|guard) ")
_P = re.compile(r'( p=")([0-9.]+)(,)')
_TS = re.compile(r'( ts=")([0-9.]+)(")')
_START = re.compile(r'start_time="([^"]+)"')


def _xml_start(text: str) -> dt.datetime:
    found = _START.search(text)
    start = continuity.parse_time(found.group(1)) if found else None
    if start is None:
        raise AlignError("DANMAKU_WITHOUT_START", "the recorder's xml has no readable start_time")
    return start


@dataclass(frozen=True)
class Danmaku:
    rows: int
    first: float | None
    last: float | None
    holes: tuple[tuple[str, str], ...]     # wall stretches of the cut that no source xml was open for
    unreadable: tuple[str, ...] = ()       # source xml files that could not be read: no row of theirs is in the cut, and what they would have held is a hole


@dataclass(frozen=True)
class XmlSource:
    """One xml of the recorder's own: its path, and when its file was closed if the recorder said (else the last row's time stands in)."""
    path: str | Path
    closed: dt.datetime | None = None


def slice_danmaku(out: str | Path, start: dt.datetime, end: dt.datetime, sources: Sequence[XmlSource], *, work: str | Path) -> Danmaku:
    """The danmaku of a cut `[start, end)` (wall times): each `<d>/<sc>/<gift>/<guard>` row of the recorder's own xml files whose wall
    time (the xml's start_time plus the row's relative time) lies inside, kept byte for byte except the relative time, which is
    counted from `start` instead.  Wall stretches no source xml was open for are returned as holes: nothing is made up for them.  `out` must
    lie inside the job's work directory `work`."""
    inside(work, out)
    header: str | None = None
    rows: list[tuple[float, str]] = []
    opened: list[tuple[dt.datetime, dt.datetime]] = []
    unreadable: list[str] = []
    for source in sources:
        try:                    # one bad xml costs the danmaku it held (a hole, named in the provenance), never the piece or the other xml
            text = Path(source.path).read_text(encoding="utf-8-sig")
            base = _xml_start(text)
        except (OSError, ValueError, AlignError):
            unreadable.append(Path(source.path).name)
            continue
        lines = text.splitlines(keepends=True)
        if header is None:
            head = []
            for line in lines:
                if _ROW.match(line) or line.strip() == "</i>":
                    break
                head.append(line)
            header = _START.sub(f'start_time="{start.isoformat(timespec="microseconds")}"', "".join(head), count=1)
        last = 0.0
        for line in lines:
            if not _ROW.match(line):
                continue
            pattern = _P if line.startswith("  <d ") else _TS
            found = pattern.search(line)
            if found is None:
                continue
            relative = float(found.group(2))
            last = max(last, relative)
            wall = base + dt.timedelta(seconds=relative)
            if start <= wall < end:
                t = (wall - start).total_seconds()
                rows.append((t, pattern.sub(lambda m, t=t: f"{m.group(1)}{t:.3f}{m.group(3)}", line, count=1)))
        opened.append((base, source.closed or base + dt.timedelta(seconds=last)))
    if header is None:
        header = f'<?xml version="1.0" encoding="utf-8"?>\n<i>\n<BililiveRecorder start_time="{start.isoformat(timespec="microseconds")}" />\n'
    rows.sort(key=lambda r: r[0])
    Path(out).write_text(header + "".join(r for _, r in rows) + "</i>\n", encoding="utf-8-sig")
    return Danmaku(len(rows), rows[0][0] if rows else None, rows[-1][0] if rows else None, _holes(start, end, opened), tuple(unreadable))


def _holes(start: dt.datetime, end: dt.datetime, opened: Sequence[tuple[dt.datetime, dt.datetime]]) -> tuple[tuple[str, str], ...]:
    holes, cursor = [], start
    for lo, hi in sorted(opened):
        if lo > cursor and cursor < end:
            holes.append((cursor, min(lo, end)))
        cursor = max(cursor, hi)
    if cursor < end:
        holes.append((cursor, end))
    return tuple((a.isoformat(timespec="seconds"), b.isoformat(timespec="seconds")) for a, b in holes if (b - a).total_seconds() >= 1.0)
