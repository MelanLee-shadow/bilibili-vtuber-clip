"""Report missing recording time using existing inventory and transcription audio."""

from __future__ import annotations

import datetime as dt
import json
import math
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from subprocess import TimeoutExpired
from typing import Literal, NotRequired, TypedDict

from .adapters import Remote
from .discover_media import BEIJING, DiscoverError, _as_root, _need_ok, broadcast_date, started_at, stream_starts
from .lane_rules import rules
from .layout import TOPOLOGY_FILE, layout

EDGES_UNCHECKED = "开下播时间读不到，开头和尾段没查"


@dataclass(frozen=True)
class StreamWindow:
    start: float
    end: float | None

    @property
    def date(self) -> str:
        return broadcast_date(self.start)


class Recording(TypedDict):
    name: str
    path: str
    mtime: str
    stub: bool
    source_fp: NotRequired[str]
    audio_duration_seconds: NotRequired[float]


class Gap(TypedDict):
    start: str
    end: str
    seconds: float
    files: list[str]
    status: Literal["OPEN", "WAIVED", "FILLED"]
    waived_reason: str | None


class Coverage(TypedDict):
    min_gap_seconds: float
    gaps: list[Gap]
    notes: list[str]


class GapLedgerDay(TypedDict):
    segments: list[Recording]
    reclaimed_segments: NotRequired[list[Recording]]
    recording_coverage: NotRequired[Coverage]


@dataclass(frozen=True)
class AudioEvidence:
    name: str
    path: str
    start: float
    end: float | None
    written: float


def _beijing(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, BEIJING).isoformat(timespec="milliseconds")


def _timestamp(text: str) -> float:
    clock = dt.datetime.fromisoformat(text)
    if clock.tzinfo is None:
        raise ValueError("missing time zone")
    return clock.timestamp()


def stream_windows(remote: Remote) -> list[StreamWindow]:
    """The room's stream events are independent of whether any file was opened or finished."""
    try:
        topology = json.loads(TOPOLOGY_FILE.read_text(encoding="utf-8"))
        journal = shlex.quote(str(PurePosixPath(topology["state_dir"]) / "webhook-events.jsonl"))
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise DiscoverError("RECORDING_EVENTS_UNREADABLE", str(exc)) from exc
    command = (f"if [ -e {journal} ]; then ( "
               """flock -sn 9 && sed -nE '/"EventType"[[:space:]]*:[[:space:]]*"Stream(Started|Ended)"/p' <&9; """
               f") 9<{journal}; fi")
    out = _need_ok(_as_root(remote, "disc-stream-windows", command, timeout=60),
                   "RECORDING_EVENTS_UNREADABLE").stdout
    room = str(layout().room_id)
    events = set()
    for line in out.splitlines():
        try:
            row = json.loads(line)
            if str(row["EventData"]["RoomId"]) != room:
                continue
            events.add((_timestamp(row["EventTimestamp"]), row["EventType"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise DiscoverError("RECORDING_EVENTS_INVALID", str(exc)) from exc
    result, opened = [], None
    for time, kind in sorted(events):
        if kind == "StreamStarted":
            if opened is not None:
                result.append(StreamWindow(opened, None))
            opened = time
        elif kind == "StreamEnded" and opened is not None:
            result.append(StreamWindow(opened, time))
            opened = None
    if opened is not None:
        result.append(StreamWindow(opened, None))
    return result


def reviewed_windows(day_dir: Path) -> list[StreamWindow]:
    """When the event journal is incomplete, a reviewer can supply the day's full set of on-air windows."""
    path = day_dir / "recording-windows.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not rows:
            raise ValueError("expected a nonempty list")
        windows = []
        for row in rows:
            start, end = _timestamp(row["start"]), _timestamp(row["end"])
            window = StreamWindow(start, end)
            if end <= start or window.date != day_dir.name or not row["reason"].strip():
                raise ValueError("each ordered interval must belong to this broadcast day and have a reason")
            windows.append(window)
        windows.sort(key=lambda w: w.start)
        if any(left.end is not None and left.end > right.start for left, right in zip(windows, windows[1:])):
            raise ValueError("overlapping on-air intervals")
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DiscoverError("RECORDING_WINDOWS_INVALID", f"{path}: {exc}") from exc
    return windows


def _waivers(day_dir: Path) -> dict[tuple[str, str], str]:
    path = day_dir / "recording-gap-waivers.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise ValueError("expected a list")
        waivers = {}
        for row in rows:
            start, end, reason = row["start"], row["end"], row["reason"]
            if not all(isinstance(field, str) and field.strip() for field in (start, end, reason)):
                raise ValueError("each entry needs start, end and a non-blank reason")
            if (start, end) in waivers:
                raise ValueError(f"duplicate interval {start} to {end}")
            waivers[start, end] = reason.strip()
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DiscoverError("RECORDING_WAIVERS_INVALID", f"{path}: {exc}") from exc
    return waivers


def measure_audio(remote: Remote, date: str, rows: Sequence[Recording]) -> str | None:
    """Fill uncached durations from matching MP3s, in one read-only host call per day."""
    sources = {r["name"]: r["source_fp"] for r in rows
               if not r["stub"] and r.get("source_fp") and "audio_duration_seconds" not in r}
    if not sources:
        return None
    root = f"{layout().session_root(date)}/discover"
    commands = []
    for name, fp in sources.items():
        audio, marker = (shlex.quote(f"{root}/{name}/{file}") for file in ("audio.mp3", "audio.fp"))
        commands.append(
            f'if [ -s {audio} ] && [ "$(cat {marker} 2>/dev/null)" = {shlex.quote(fp)} ] '
            f'&& duration=$(timeout 10 ffprobe -v error -show_entries format=duration -of csv=p=0 {audio}); then '
            f'printf "%s\t%s\n" {shlex.quote(name)} "$duration"; fi'
        )
    try:
        result = _need_ok(remote.run_script(name=f"disc-gap-audio-{date}", body="\n".join(commands), timeout=60),
                          "RECORDING_AUDIO_DURATION_UNREADABLE")
    except (DiscoverError, OSError, TimeoutExpired) as exc:
        return f"转写音频时长读取失败（{str(exc)[:300]}）"
    durations = {}
    for line in result.stdout.splitlines():
        name, _, value = line.partition("\t")
        try:
            duration = float(value)
        except ValueError:
            continue
        if name in sources and math.isfinite(duration) and duration >= 0:
            durations[name] = duration
    for row in rows:
        name = row["name"]
        if name in durations:
            row["audio_duration_seconds"] = durations[name]
    return None


def audio_evidence(rows: Sequence[Recording], writes: Mapping[str, float]) -> list[AudioEvidence]:
    evidence = []
    for row in rows:
        name = row["name"]
        start = started_at(name)
        duration = 0 if row["stub"] else row.get("audio_duration_seconds")
        evidence.append(AudioEvidence(name, row["path"], start, None if duration is None else start + duration,
                                      writes.get(name, float(row["mtime"]))))
    return sorted(evidence, key=lambda r: (r.start, r.name))


def _covers(recordings: Sequence[AudioEvidence], start: float, end: float) -> bool:
    """The union of measured audio really reaches the end of the previously reported interval."""
    for rec in recordings:
        if rec.start > start:
            break
        if rec.end is not None and rec.end > start:
            start = rec.end
            if round(start, 3) >= round(end, 3):
                return True
    return False


def find_gaps(recordings: Sequence[AudioEvidence], windows: Sequence[StreamWindow], minimum: float) -> list[Gap]:
    """Compare neighbouring files within a stream, and compare its edges when independently known."""
    gaps: list[Gap] = []

    def record(start: float, end: float, files: Sequence[AudioEvidence]) -> None:
        if end - start >= minimum and not _covers(recordings, start, end):
            gaps.append({"start": _beijing(start), "end": _beijing(end), "seconds": round(end - start, 3),
                         "files": sorted({r.path for r in files}), "status": "OPEN", "waived_reason": None})

    # A measured audio end is a lower bound on how far the recorder got, even
    # if a reconnect file's mtime is at its start. Use the same continuation
    # cutoff as broadcast-day inventory.
    groups = stream_starts({r.name: (r.start, max(r.written, r.end if r.end is not None else r.start))
                            for r in recordings})
    for left, right in zip(recordings, recordings[1:]):
        if groups[left.name] == groups[right.name] and left.end is not None:
            record(left.end, right.start, (left, right))

    for window in windows:
        start, end = window.start, window.end
        if end is None:
            continue
        inside = [r for r in recordings if r.start < end and
                  (r.start >= start or (r.end is not None and r.end > start))]
        informative = [r for r in inside if r.end != r.start]  # unknown audio can establish an opening, but not an ending
        if not informative:
            record(start, end, inside)
            continue
        head = informative[0]
        record(start, head.start, [r for r in inside if r.start <= head.start])
        if informative[-1].end is not None:
            tail_end = max(r.end for r in informative if r.end is not None)
            record(tail_end, end, [r for r in inside if r.end is not None and r.end >= tail_end])
    return sorted(gaps, key=lambda g: (g["start"], g["end"]))


def assess(day_dir: Path, recordings: Sequence[AudioEvidence], windows: Sequence[StreamWindow],
           previous: Sequence[Gap], notes: list[str]) -> Coverage:
    minimum = float(rules("discover")["recording_gap_min_seconds"])
    if not windows or all(w.end is None for w in windows):
        notes.append(EDGES_UNCHECKED)
    elif any(w.end is None for w in windows):
        notes.append("部分场次" + EDGES_UNCHECKED)
    missing = [r.name for r in recordings if r.end is None]
    if missing:
        notes.append("未读到转写音频时长，跳过相关缺口判断：" + "、".join(missing))
    try:
        waivers = _waivers(day_dir)
    except DiscoverError as exc:
        waivers = None
        notes.append(str(exc))

    gaps: dict[tuple[str, str], Gap] = {}
    for old in previous:
        if old["seconds"] >= minimum:
            gaps[old["start"], old["end"]] = old.copy()
    for gap in find_gaps(recordings, windows, minimum):
        start, end = gap["start"], gap["end"]
        # A partial fill leaves the original interval open until it is fully covered.
        if not any(lo <= start and end <= hi and old.get("status") != "FILLED"
                   for (lo, hi), old in gaps.items()):
            gaps[start, end] = gap
    for bounds, gap in gaps.items():
        reason = waivers.get(bounds) if waivers is not None else gap.get("waived_reason")
        gap["waived_reason"] = reason
        if gap.get("status") == "FILLED" or _covers(recordings, *map(_timestamp, bounds)):
            gap["status"] = "FILLED"
        else:
            gap["status"] = "WAIVED" if reason else "OPEN"
    return {"min_gap_seconds": minimum, "gaps": [gaps[bounds] for bounds in sorted(gaps)], "notes": notes}


def gap_line(gap: Gap) -> str:
    files = "、".join(gap["files"]) or "没有录像文件"
    return f"录像缺口 {gap['start']} 至 {gap['end']}（{gap['seconds']:g} 秒） {files}"
