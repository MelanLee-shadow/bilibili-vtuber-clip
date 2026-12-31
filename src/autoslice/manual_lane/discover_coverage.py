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
from typing import Any, Literal, NotRequired, TypedDict

from ops.recording import recording_continuity as continuity

from .adapters import Remote
from .discover_media import BEIJING, DiscoverError, _as_root, _need_ok, broadcast_date, started_at, stream_starts
from .lane_rules import rules
from .layout import TOPOLOGY_FILE, layout
from .replay_job import open_stretches

EDGES_UNCHECKED = "开下播时间读不到，开头和尾段没查"
CONTINUITY_UNCHECKED = "录播姬的关文件事件读不到，没判断录像是否片段化"
FRAGMENTED_SKIPPED = "FRAGMENTED_SKIPPED"       # a recording the recorder stitched from fragments: not a source, its span is a gap
CONTINUITY_FILE = "recording-continuity.json"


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
    continuity: NotRequired[dict[str, Any]]      # only a FRAGMENTED recording carries it (continuity.Continuity.record)
    rescued: NotRequired[str]                    # "replay" / "copy": this lane made the recording itself (replay_rescue*.py), its provenance beside it


class Gap(TypedDict):
    start: str
    end: str
    seconds: float
    files: list[str]
    status: Literal["OPEN", "WAIVED", "FILLED"]
    waived_reason: str | None
    filled_by: NotRequired[list[str]]     # the rescued recordings (made by the lane, not recorded) that lie in a FILLED gap


class Coverage(TypedDict):
    min_gap_seconds: float
    gaps: list[Gap]
    notes: list[str]
    fragmented: NotRequired[list[dict[str, Any]]]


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
    fragmented_ratio: float | None = None      # set when the recording is FRAGMENTED: `end` is then only its reviewed continuous prefix
    rescued: str = ""                          # "replay" / "copy": made by the lane's own rescue (it carries its provenance file), not by the recorder

    @property
    def fragmented(self) -> bool:
        return self.fragmented_ratio is not None


def _beijing(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, BEIJING).isoformat(timespec="milliseconds")


def _timestamp(text: str) -> float:
    clock = dt.datetime.fromisoformat(text)
    if clock.tzinfo is None:
        raise ValueError("missing time zone")
    return clock.timestamp()


def recorder_events(remote: Remote) -> list[str]:
    """The recorder journal's lines of the stream events and of the closed files (one read-only host call)."""
    try:
        topology = json.loads(TOPOLOGY_FILE.read_text(encoding="utf-8"))
        journal = shlex.quote(str(PurePosixPath(topology["state_dir"]) / "webhook-events.jsonl"))
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise DiscoverError("RECORDING_EVENTS_UNREADABLE", str(exc)) from exc
    py = shlex.quote(layout().remote_py)
    py_code = (
        "import fcntl, re, sys\n"
        "pat = re.compile(r'\"EventType\"\\s*:\\s*\"(Stream(Started|Ended)|FileClosed)\"')\n"
        "with open(sys.argv[1], encoding='utf-8', errors='replace') as fh:\n"
        "    fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)\n"
        "    for line in fh:\n"
        "        if pat.search(line):\n"
        "            sys.stdout.write(line)\n"
    )
    command = f"if [ -e {journal} ]; then {py} -c {shlex.quote(py_code)} {journal}; fi"
    return _need_ok(_as_root(remote, "disc-recorder-events", command, timeout=60),
                    "RECORDING_EVENTS_UNREADABLE").stdout.splitlines()


def file_continuity(lines: Sequence[str]) -> dict[str, continuity.Continuity]:
    """Each closed recording's verdict (docs/pipeline/10-source-recording.md); a file with no close event is not in it."""
    return continuity.closed_files(lines, str(layout().room_id))


def stream_windows(lines: Sequence[str]) -> list[StreamWindow]:
    """The room's stream events are independent of whether any file was opened or finished."""
    room = str(layout().room_id)
    events = set()
    for line in lines:
        try:
            row = json.loads(line)
            if row["EventType"] not in ("StreamStarted", "StreamEnded") or str(row["EventData"]["RoomId"]) != room:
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


def reviewed_prefixes(day_dir: Path) -> dict[str, float]:
    """`<day>/recording-continuity.json`: a reviewer's measured continuous opening of a FRAGMENTED recording (e.g. aligned
    against the official replay), `[{"name", "continuous_seconds", "reason"}]`.  It only narrows that recording's gap;
    the recording is still not a source."""
    path = day_dir / CONTINUITY_FILE
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise ValueError("expected a list")
        found: dict[str, float] = {}
        for row in rows:
            name, seconds, reason = row["name"], row["continuous_seconds"], row["reason"]
            if (not isinstance(name, str) or isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                    or not math.isfinite(seconds) or seconds < 0 or not isinstance(reason, str) or not reason.strip()):
                raise ValueError("each entry needs a name, non-negative continuous_seconds and a reason")
            if name in found:
                raise ValueError(f"duplicate recording {name}")
            found[name] = float(seconds)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DiscoverError("RECORDING_CONTINUITY_INVALID", f"{path}: {exc}") from exc
    return found


def is_fragmented(row: Mapping[str, Any]) -> bool:
    """Whether a ledger recording row was judged FRAGMENTED: the one question every reader of the ledger asks."""
    return (row.get("continuity") or {}).get("verdict") == continuity.FRAGMENTED


def annotate(rows: Sequence[Recording], closed: Mapping[str, continuity.Continuity]) -> None:
    """Put the verdict of every FRAGMENTED recording on its ledger row (the other rows are left as they were)."""
    for row in rows:
        verdict = closed.get(row["name"])
        if verdict is not None and verdict.fragmented:
            row["continuity"] = verdict.record()
        elif verdict is not None:
            row.pop("continuity", None)


def fragmented_sources(day: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The day's FRAGMENTED recordings and the clips already built from them (their directories are not rewritten)."""
    built = day.get("built", [])
    found = []
    for row in day.get("reclaimed_segments", []) + day["segments"]:
        if is_fragmented(row):
            name = row["name"]
            clips = sorted(b["cid"] for b in built
                           if b.get("segment") == name or any(c.get("segment") == name for c in b.get("covers", [])))
            found.append({"name": name, "ratio": row["continuity"]["ratio"], "opened": row["continuity"]["opened"],
                          "closed": row["continuity"]["closed"], "clips": clips})
    return sorted(found, key=lambda f: f["name"])


def fragment_line(source: Mapping[str, Any]) -> str:
    clips = "、".join(source["clips"]) or "没有"
    return (f"录像片段化 {source['name']}（时长/实际经过 {source['ratio']:g}，{source['opened']} 至 {source['closed']}）："
            f"整段按缺口算，不作选片来源；已建片 {clips}（未改动）")


def measure_audio(remote: Remote, date: str, rows: Sequence[Recording]) -> str | None:
    """Fill uncached durations from matching MP3s, in one read-only host call per day."""
    sources = {r["name"]: r["source_fp"] for r in rows
               if not r["stub"] and r.get("source_fp") and "audio_duration_seconds" not in r}
    if not sources:
        return None
    root = f"{layout().session_root(date)}/discover"
    py = shlex.quote(layout().remote_py)
    probe_py = (
        "import subprocess, sys\n"
        "p = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', "
        "'-of', 'csv=p=0', sys.argv[1]], capture_output=True, text=True, timeout=10, check=True)\n"
        "sys.stdout.write(p.stdout.strip())\n"
    )
    probe_cmd = f"{py} -c {shlex.quote(probe_py)}"
    commands = []
    for name, fp in sources.items():
        audio, marker = (shlex.quote(f"{root}/{name}/{file}") for file in ("audio.mp3", "audio.fp"))
        commands.append(
            f'if [ -s {audio} ] && [ "$(cat {marker} 2>/dev/null)" = {shlex.quote(fp)} ] '
            f'&& duration=$({probe_cmd} {audio}); then '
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


def audio_evidence(rows: Sequence[Recording], writes: Mapping[str, float],
                   prefixes: Mapping[str, float] | None = None) -> list[AudioEvidence]:
    """A FRAGMENTED recording's media offset is not its wall-clock offset: only a reviewed continuous opening counts."""
    evidence = []
    for row in rows:
        name = row["name"]
        start = started_at(name)
        written = writes.get(name, float(row["mtime"]))
        if is_fragmented(row):
            seconds = min((prefixes or {}).get(name, 0.0), float(row["continuity"]["duration_seconds"]))
            evidence.append(AudioEvidence(name, row["path"], start, start + seconds, written, row["continuity"]["ratio"], row.get("rescued", "")))
            continue
        duration = 0 if row["stub"] else row.get("audio_duration_seconds")
        evidence.append(AudioEvidence(name, row["path"], start, None if duration is None else start + duration, written, None,
                                      row.get("rescued", "")))
    return sorted(evidence, key=lambda r: (r.start, r.name))


def _open_stretches(recordings: Sequence[AudioEvidence], start: float, end: float, minimum: float) -> list[tuple[float, float]]:
    """What the measured audio leaves of the interval uncovered, per stretch of at least `minimum` seconds (`replay_job.open_stretches`);
    a recording whose audio length is unknown covers nothing."""
    return open_stretches((start, end), [(r.start, r.end) for r in recordings if r.end is not None], minimum)


def find_gaps(recordings: Sequence[AudioEvidence], windows: Sequence[StreamWindow], minimum: float) -> list[Gap]:
    """Compare neighbouring files within a stream, and compare its edges when independently known."""
    gaps: list[Gap] = []

    def record(start: float, end: float, files: Sequence[AudioEvidence]) -> None:
        if _open_stretches(recordings, start, end, minimum):
            gaps.append({"start": _beijing(start), "end": _beijing(end), "seconds": round(end - start, 3),
                         "files": sorted({r.path for r in files}), "status": "OPEN", "waived_reason": None})

    # A measured audio end is a lower bound on how far the recorder got, even
    # if a reconnect file's mtime is at its start. Use the same continuation
    # cutoff as broadcast-day inventory.
    groups = stream_starts({r.name: (r.start, max(r.written, r.end if r.end is not None else r.start))
                            for r in recordings})
    spans: list[tuple[float, float, list[AudioEvidence]]] = []
    for left, right in zip(recordings, recordings[1:]):
        if groups[left.name] == groups[right.name] and left.end is not None:
            if left.fragmented and spans and spans[-1][2][-1] is left and spans[-1][1] == left.end:
                # nothing of a FRAGMENTED recording proves coverage: the gap before it goes on through its span
                spans[-1] = (spans[-1][0], right.start, [*spans[-1][2], right])
            else:
                spans.append((left.end, right.start, [left, right]))
    for first, last, files in spans:
        record(first, last, files)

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
    fragmented = {r.path: r for r in recordings if r.fragmented}
    if fragmented:
        notes.append("片段化录像（录播姬补过时间戳，时长远短于实际经过的时间），整段按缺口算：" + "、".join(
            f"{r.name}（{r.fragmented_ratio:g}）" for r in fragmented.values()))
    try:
        waivers = _waivers(day_dir)
    except DiscoverError as exc:
        waivers = None
        notes.append(str(exc))

    gaps: dict[tuple[str, str], Gap] = {}
    for old in previous:
        if old["seconds"] >= minimum:
            gaps[old["start"], old["end"]] = old.copy()
    # A gap beside a FRAGMENTED recording is worked out again from the evidence each time: what "name start + audio length"
    # drew there before, or before a reviewed continuous opening narrowed it, was not the missing stretch.
    for bounds in [b for b, old in gaps.items() if fragmented.keys() & set(old["files"]) and old.get("status") != "FILLED"
                   and not old.get("waived_reason") and (waivers is None or b not in waivers)
                   and _open_stretches(recordings, *map(_timestamp, b), minimum)]:
        del gaps[bounds]
    for gap in find_gaps(recordings, windows, minimum):
        start, end = gap["start"], gap["end"]
        # A partial fill leaves the original interval open until what is uncovered of it is shorter than the minimum.
        if not any(lo <= start and end <= hi and old.get("status") != "FILLED"
                   for (lo, hi), old in gaps.items()):
            gaps[start, end] = gap
    for bounds, gap in gaps.items():
        reason = waivers.get(bounds) if waivers is not None else gap.get("waived_reason")
        gap["waived_reason"] = reason
        if gap.get("status") == "FILLED" or not _open_stretches(recordings, *map(_timestamp, bounds), minimum):
            gap["status"] = "FILLED"
            # what filled it, when the lane itself made part of it (a rescued recording carries its provenance): a reader of the ledger can
            # tell a gap the recorder's own files closed from one the rescue closed
            lo, hi = map(_timestamp, bounds)
            made = sorted(r.name for r in recordings if r.rescued and r.start < hi and (r.end or r.start) > lo)
            if made:
                gap["filled_by"] = made
        else:
            gap["status"] = "WAIVED" if reason else "OPEN"
    return {"min_gap_seconds": minimum, "gaps": [gaps[bounds] for bounds in sorted(gaps)], "notes": notes}


def gap_label(gap: Gap) -> str:
    """The gap as a clip's stop reason and an alert name it: start to end, as the ledger writes them."""
    return f"{gap['start']}–{gap['end']}"


def gap_touching(gaps: Sequence[Gap], source_name: str, start_ms: int, end_ms: int, reach_s: float) -> Gap | None:
    """The OPEN gap (the earliest) that a clip's stretch of recording `source_name` needs: the gap lists that recording among
    its files and lies within `reach_s` of the stretch on the wall clock (the recording's start plus the offsets).  `reach_s`
    is how far beyond a story its boundary step reads (gates.CLIP_MIN_SECONDS): a gap closer than that cuts the lines the
    step is shown.  A recording the recorder stitched from fragments has no wall-clock offsets and is no source here."""
    stem = PurePosixPath(source_name).stem
    first = started_at(stem) + start_ms / 1000 - reach_s
    last = started_at(stem) + end_ms / 1000 + reach_s
    for gap in gaps:
        if (gap["status"] == "OPEN" and any(PurePosixPath(f).stem == stem for f in gap["files"])
                and _timestamp(gap["start"]) < last and _timestamp(gap["end"]) > first):
            return gap
    return None


def gap_line(gap: Gap) -> str:
    files = "、".join(gap["files"]) or "没有录像文件"
    return f"录像缺口 {gap['start']} 至 {gap['end']}（{gap['seconds']:g} 秒） {files}"
