"""Merge first: fill an open gap from another recorder's copy of the same stretch (docs/pipeline/10-source-recording.md).

A copy file counts for a span only when the one continuity definition (`ops/recording/recording_continuity.py`) calls it CONTINUOUS: by the
copy's own FileClosed event when its journal is configured, or by the primary recording's opening and closing times when the copy has the
same file (the same stem: the same cut).  A file it calls UNKNOWN is not used at all - nothing proves its media seconds are wall seconds,
and a merge has no alignment or seam check of its own - so what only such a file covers goes to the official replay, which has both.  A
copy that is the same patchwork as the primary file (12-05: the N100 files had the same cut times and identical durations) gives nothing.

What the continuous copies cover is cut out by stream copy on keyframes, with the cut overlap on each side, named by wall clock, and
landed like any recording (replay_land.py); what they do not cover is left for the official replay.  No encoder runs here: pieces from two
recorders are not concatenated, because each is already a recording and the lane takes coverage from their union.
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ops.recording import recording_continuity as continuity

from .discover_media import BEIJING, COPY_SUFFIX, started_at
from .replay_job import DATE, ROOM, Job, Rec, iso, open_stretches, sha256, stem_at
from .replay_land import LandingRefused, Piece, land, provenance, state_of
from .replay_media import GateFailed, XmlSource, cut_copy, duration, first_timestamp, gates, keyframes, slice_danmaku
from .replay_rescue_config import Copy

Fetch = Callable[[Copy, str], None]       # (copy, date): bring that copy's day directories to `copy.root`; raises on failure


@dataclass
class CopyFile:
    copy: Copy
    path: Path
    stem: str
    start: float
    seconds: float
    verdict: str

    @property
    def end(self) -> float:
        return self.start + self.seconds


@dataclass
class MergeResult:
    landed: list[str] = field(default_factory=list)
    covered: list[tuple[float, float]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    copies: list[dict[str, Any]] = field(default_factory=list)
    refused: list[dict[str, str]] = field(default_factory=list)

    def document(self) -> dict[str, Any]:
        return {"landed": self.landed, "covered": [[iso(a), iso(b)] for a, b in self.covered], "notes": self.notes, "copies": self.copies}


def rsync_fetch(copy: Copy, date: str, room: str, work: str | Path) -> None:
    """`rsync -rt` of the day's directory from the copy's host into its root (the source is only read).  A half-fetched file waits in a
    hidden directory of its own, never under its final name; the paths follow `--` so no path is an option.  What rsync says goes to a
    file in the work directory (mode 0600), not into the error: the OSError carries the return code only."""
    if not DATE.fullmatch(date) or not ROOM.fullmatch(room):
        raise ValueError(f"{room!r}/{date!r} is not a room id and a date: it would become part of the directory rsync writes into")
    target = Path(copy.root) / room / date
    target.mkdir(parents=True, exist_ok=True)
    run = subprocess.run(["rsync", "-rt", "--timeout=600", "--partial-dir=.rsync-partial", "--",
                          f"{copy.rsync_from.rstrip('/')}/{room}/{date}/", f"{target}/"],
                         capture_output=True, text=True, check=False, timeout=7200)
    if run.returncode != 0:
        log = Path(work) / f"rsync-{copy.name}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(run.stderr)
        raise OSError(f"rsync from the copy {copy.name} ended rc={run.returncode} (its words are in {log.name} in the work directory)")


def _neighbour(date: str, days: int) -> str:
    return (dt.date.fromisoformat(date) + dt.timedelta(days=days)).isoformat()


def _journal(copy: Copy, room: str, notes: list[str]) -> dict[str, continuity.Continuity]:
    if not copy.events:
        return {}
    try:
        return continuity.closed_files(Path(copy.events).read_text(encoding="utf-8").splitlines(), room)
    except OSError as exc:
        notes.append(f"{copy.name}: the recorder journal {copy.events} cannot be read ({exc}); its files are judged by the primary's cut times or by audio")
        return {}


def verdict_of(copy_seconds: float, stem: str, primary: dict[str, Rec], journal: dict[str, continuity.Continuity]) -> str:
    """The continuity verdict of a copy file: its own FileClosed event, else the primary file of the same cut, else UNKNOWN."""
    if stem in journal:
        return journal[stem].verdict
    rec = primary.get(stem)
    if rec is not None and rec.fragmented and rec.opened is not None and rec.closed is not None:
        return continuity.classify(copy_seconds, iso(rec.opened), iso(rec.closed)).verdict
    return continuity.UNKNOWN


def scan(job: Job, fetch: Fetch | None, notes: list[str]) -> list[CopyFile]:
    primary = {r.name: r for r in job.recordings}
    files: list[CopyFile] = []
    for copy in job.config.copies:
        if copy.rsync_from:
            try:
                (fetch or (lambda c, d: rsync_fetch(c, d, job.room, job.work_dir)))(copy, job.date)
            except OSError as exc:
                notes.append(f"{copy.name}: not fetched ({exc})")
                continue
        journal = _journal(copy, job.room, notes)
        raw_rows: list[tuple[Path, str, float, float]] = []
        for day in (_neighbour(job.date, -1), job.date, _neighbour(job.date, 1)):
            for path in sorted((Path(copy.root) / job.room / day).glob("*.flv")):
                seconds = duration(path)
                try:
                    start = started_at(path.stem)
                except Exception:
                    notes.append(f"{copy.name}: {path.name} has no start time in its name")
                    continue
                if seconds is None or path.stat().st_size < 1:
                    notes.append(f"{copy.name}: {path.name} cannot be read")
                    continue
                raw_rows.append((path, path.stem, start, seconds))
        raw_rows.sort(key=lambda r: r[2])
        for idx, (path, stem, start, seconds) in enumerate(raw_rows):
            verdict = verdict_of(seconds, stem, primary, journal)
            if verdict == continuity.UNKNOWN and not copy.events:
                nxt = raw_rows[idx + 1][2] if idx + 1 < len(raw_rows) else None
                mtime = path.stat().st_mtime
                close_wall = (nxt if nxt is not None and abs((nxt - start) - seconds) <= 15.0
                              else mtime if abs((mtime - start) - seconds) <= 15.0 else None)
                if close_wall is not None and close_wall > start:
                    verdict = continuity.classify(seconds, iso(start), iso(close_wall)).verdict
            files.append(CopyFile(copy, path, stem, start, seconds, verdict))
    return files


def plan(usable: Sequence[CopyFile], target: tuple[float, float], minimum: float) -> list[tuple[CopyFile, float, float]]:
    """Which copy file covers which stretch of `target`: the file reaching furthest from the cursor, until the target is covered or no
    usable file reaches the cursor.  A stretch shorter than `minimum` seconds is not worth a file."""
    cursor, end = target
    taken: list[tuple[CopyFile, float, float]] = []
    while cursor < end:
        here = [f for f in usable if f.start <= cursor < f.end]
        if not here:
            later = [f.start for f in usable if cursor < f.start < end]
            if not later:
                break
            cursor = min(later)
            continue
        best = max(here, key=lambda f: f.end)
        stop = min(best.end, end)
        if stop - cursor >= minimum:
            taken.append((best, cursor, stop))
        cursor = stop
    return taken


def merge(job: Job, *, fetch: Fetch | None = None, result: MergeResult | None = None) -> MergeResult:
    """Fill what other copies cover.  `result` is the caller's own record, filled as the work goes: a merge that raises half way leaves the
    caller knowing what it had already landed and covered (the replay road must not cut that again, nor the result forget it)."""
    result = result if result is not None else MergeResult()
    files = scan(job, fetch, result.notes)
    result.copies = [{"copy": c.name, "files": [{"name": f.stem, "seconds": round(f.seconds, 3), "verdict": f.verdict}
                                                 for f in files if f.copy is c]} for c in job.config.copies]
    usable = [f for f in files if f.verdict == continuity.CONTINUOUS]
    taken = [(f, a, b) for target in job.targets for f, a, b in plan(usable, target, job.rules.min_part_seconds)]
    if not taken:
        unproven = [f.stem for f in files if f.verdict == continuity.UNKNOWN]
        result.notes.append(("no copy covers any open stretch" if files else "no copy files found")
                            + (f"; not used, continuity unknown: {', '.join(unproven)}" if unproven else ""))
        return result
    stage = job.work / "merge"
    stage.mkdir(parents=True, exist_ok=True)
    pieces: list[Piece] = []
    spans: list[tuple[float, float]] = []                     # covered by what an earlier attempt landed
    made: dict[str, tuple[float, float]] = {}                 # stem -> the stretch of a piece cut now
    overlap = job.rules.overlap_seconds
    for f, a, b in taken:
        marks = keyframes(f.path)
        first = max([k for k in marks if k <= max(a - overlap, f.start) - f.start] or [0.0])
        later = [k for k in marks if k >= min(b + overlap, f.end) - f.start]
        last = min(later) if later else f.seconds
        real = first_timestamp(f.path, first)         # where the cut really begins, which the name must say (a keyframe may be one GOP before the ask)
        start_wall = f.start + real
        stem = stem_at(job.room, start_wall)
        if state_of(Path(job.landing_dir), stem) == "COMPLETE":      # an earlier attempt landed this piece: it covers
            landed = Path(job.landing_dir) / f"{stem}.flv"
            spans.append((start_wall, start_wall + (duration(landed) or 0.0)))
            result.notes.append(f"{stem} was landed by an earlier attempt")
            continue
        flv, xml = stage / f"{stem}.flv", stage / f"{stem}.xml"
        try:
            seconds = cut_copy(f.path, first, last, flv, work=job.work)
            read = gates(flv, min_bytes=1, min_seconds=last - real - 2.0, max_seconds=last - real + 2.0, rules=job.rules)
        except GateFailed as exc:
            result.refused.append({"stem": stem, "reason": f"{exc.gate}: {exc.detail}"})
            continue
        end_wall = start_wall + seconds
        # a copy's xml that cannot be read costs this piece its danmaku (a hole, named in the provenance), not the piece and not the replay path
        sources = [XmlSource(f.path.with_suffix(".xml"))] if f.path.with_suffix(".xml").exists() else []
        danmaku = slice_danmaku(xml, dt.datetime.fromtimestamp(start_wall, BEIJING), dt.datetime.fromtimestamp(end_wall, BEIJING), sources,
                                work=job.work)
        source = {"kind": "recording copy", "copy": f.copy.name, "file": f.path.name, "verdict": f.verdict,
                  "sha256": sha256(f.path)}
        pieces.append(Piece(stem, flv, xml, provenance(
            why=f"an open recording gap {iso(a)} to {iso(b)} filled from another recorder's continuous copy of the same stretch",
            source=source, cut={"method": "ffmpeg stream copy, no re-encode", "copy_keyframe_start": first, "copy_keyframe_end": last,
                                "duration": seconds, "start": iso(start_wall), "end": iso(end_wall)},
            anchor={"kind": "wall clock", "note": "the copy's file name is its start; no replay alignment"},
            danmaku={"rows": danmaku.rows, "holes": [list(h) for h in danmaku.holes], "unreadable_xml": list(danmaku.unreadable),
                     "source": "the copy's own xml, by wall time"},
            gates=read, made_by=job.made_by, attempt=job.attempt), COPY_SUFFIX))
        made[stem] = (start_wall, end_wall)
    result.covered = list(spans)
    if pieces:
        try:
            land(pieces, Path(job.landing_dir), into=result.landed)
        except LandingRefused as exc:
            result.refused.append({"stem": "", "reason": str(exc)})
            return result
        finally:                    # what is in place covers, whether or not the landing ran to the end
            result.covered += [span for stem, span in made.items() if stem in result.landed]
    return result


def remaining(job: Job, merged: MergeResult) -> list[tuple[float, float]]:
    """The open stretches of the targets that the merge did not cover (`replay_job.open_stretches`: those of at least the gap minimum)."""
    return [stretch for target in job.targets for stretch in open_stretches(target, merged.covered, job.min_gap_seconds)]
