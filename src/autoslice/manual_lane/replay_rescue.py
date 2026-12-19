"""The host tool of the automatic recording-gap rescue (docs/pipeline/10-source-recording.md, 手推选片的录像缺口).

维护者: fragments are merged if they can be; if not, the official replay rescues the gap, with no one doing it by hand.  The
controller (replay_rescue_state.py, called by discover) decides a day's OPEN gaps are due and starts this tool with a job; the tool runs
on the media host, where the media are:

1. merge - another recorder's continuous copy of the stretch is cut out and landed (replay_rescue_merge.py);
2. replay - for what is left: find the room's 「直播回放」 upload of that session, download it with the configured downloader, pass the
   three gates (size, duration window, full video and audio decode with zero errors), align it to the surviving recordings by audio
   (replay_align.py), cut it by stream copy on keyframes in pieces named by wall clock, check each seam, and land the pieces with their
   danmaku (from the recorder's own xml, by wall time) and provenance (replay_land.py).

    python -m src.autoslice.manual_lane.replay_rescue launch JOB   # start `run` detached (detach.py: it outlives the lane round) and return
    python -m src.autoslice.manual_lane.replay_rescue run JOB      # one attempt, to DIR/result-<job id>.json
    python -m src.autoslice.manual_lane.replay_rescue status DIR JOB_ID   # {"running": bool, "result": {...} | null, "log_tail": [...]}
    python -m src.autoslice.manual_lane.replay_rescue clean DIR     # remove the media a job left and the days it fetched (never while it runs)
    python -m src.autoslice.manual_lane.replay_rescue import ...    # a session source from the replay alone, with a person's anchor (replay_import.py)
    python -m src.autoslice.manual_lane.replay_rescue rehearse ...  # read-only rehearsal on a real day into a scratch directory (replay_rehearse.py)

Nothing here writes or removes anything outside the work directory except the landing directory, and only no-clobber, and the day that a
rsync-fetched copy is brought into (`<root>/<room>/<date>`, which `settle` and `clean` remove again): every delete and every ffmpeg output
is first asserted to lie inside the work directory (replay_job.inside; the fetched day: inside its copy's root), and an upload id from the
series listing must be a Bilibili id (`BV` and ten letters or digits) before it becomes a path or a command-line word.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import traceback
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .detach import start as start_detached
from .discover_media import BEIJING, REPLAY_SUFFIX
from .lane_rules import rules as lane_rules
from .replay_align import AlignError, Anchor, Mapping, MediaTimeout, continuous_prefix, find_anchor, fit_single, name_bound, pcm, piece_offset
from .replay_job import (BVID, DETERMINISTIC, DOWNLOADED, DOWNLOADER_MISSING, FAILED, FOUND, LANDED, LISTING_INCOMPLETE, MERGED, NOT_CONFIGURED,
                         NOT_PUBLISHED, NOTHING_OPEN, PARTIAL, PROGRAM_ERROR, REFUSED, REPLAY_TOO_SHORT, STAGE_DIR, TITLE_UNRECOGNIZED, WAITING, Job, Rec,
                         Result, around, clusters, epoch, inside, iso, read_job, remove_tree, sha256, stem_at, write_json)
from .replay_land import LandingRefused, Piece, land, provenance
from .replay_media import GateFailed, XmlSource, cut_copy, duration, first_timestamp, gates, join, keyframes, slice_danmaku
from .replay_rescue_config import SECTION, Copy, Series
from .replay_rescue_merge import Fetch, MergeResult, merge, remaining, rsync_fetch

JOB_FILE, LOCK_FILE, LOG_FILE = "job.json", "run.lock", "run.log"
LOG_TAIL_LINES = 3        # what `status` shows of the process's own log: the controller puts it in the words of a vanished process


def result_file(job_id: str) -> str:
    """One result file per job: a later launch never deletes the result of an earlier one, and a status asks for its own job's."""
    return f"result-{job_id}.json"

_TITLE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日(\d{1,2})点场")
MEDIA_SUFFIXES = (".mp4", ".mkv", ".flv", ".m4v")


class DownloaderMissing(Exception):
    """No downloader command is configured, or the configured program is not installed on this host."""


@dataclass(frozen=True)
class Replay:
    bvid: str
    title: str
    seconds: float | None
    label: dt.datetime

    def __post_init__(self) -> None:
        if not BVID.fullmatch(self.bvid):          # a remote string that becomes a directory name and a command-line word
            raise ValueError(f"{self.bvid!r} is not a Bilibili upload id")


@dataclass(frozen=True)
class Listing:
    """What the series listing returned: its entries, and whether it read back to before the stream (else the replay may be further on)."""
    entries: list[dict[str, Any]]
    complete: bool = True


@dataclass(frozen=True)
class Parsed:
    replays: list[Replay]
    unrecognized: list[dict[str, Any]]     # entries whose id or title this code cannot read: not "no replay", a thing for a person to look at


Lister = Callable[[Series, float], Listing]
Downloader = Callable[[Job, Replay, Path], Path]


# ----- finding the replay ---------------------------------------------------------------------------------------------------------

def _entry_time(entry: dict[str, Any]) -> float | None:
    for key in ("pubdate", "ctime", "created"):
        if isinstance(entry.get(key), (int, float)):
            return float(entry[key])
    return None


def _page(series: Series, page: int, newest_first: bool) -> list[dict[str, Any]]:
    """One page (30 entries) of the room's replay series from Bilibili's public space API (no login)."""
    if series.kind == "season":
        url = (f"https://api.bilibili.com/x/polymer/web-space/seasons_archives_list?mid={series.mid}&season_id={series.id}"
               f"&sort_reverse={'true' if newest_first else 'false'}&page_num={page}&page_size=30")
    else:
        url = f"https://api.bilibili.com/x/series/archives?mid={series.mid}&series_id={series.id}&only_normal=true&sort={'desc' if newest_first else 'asc'}&pn={page}&ps=30"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://space.bilibili.com/"})
    with urllib.request.urlopen(request, timeout=60) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("code") != 0:
        raise OSError(f"the replay series listing answered code {body.get('code')}: {str(body.get('message'))[:100]}")
    return [dict(a) for a in (body.get("data") or {}).get("archives") or []]


def _direction(entries: Sequence[dict[str, Any]]) -> str:
    """Which way the entries' own dates run: "newest_first", "oldest_first", or "unknown" (fewer than two dated entries, or all the same day)."""
    times = [t for t in map(_entry_time, entries) if t is not None]
    if len(times) < 2 or times[0] == times[-1]:
        return "unknown"
    return "newest_first" if times[0] > times[-1] else "oldest_first"


def list_series(series: Series, stop_before: float) -> Listing:
    """The room's replay series, page after page, as dicts with `bvid`, `title`, `duration`.  The order is not taken on trust: the sort the
    API was asked for is checked against the entries' own dates (`pubdate`/`ctime`) on the first page, and asked the other way round when it
    came back reversed.  Newest first, reading stops at the first page holding an upload older than `stop_before` (the stream's start);
    in any other case - oldest first, or no dates to tell by - every page is read, to the end or to `list_max_pages`.  Not complete when
    the page limit came first."""
    limit = int(float(lane_rules(SECTION)["list_max_pages"]))                           # type: ignore[arg-type]
    newest_first = True
    first = _page(series, 1, newest_first)
    if _direction(first) == "oldest_first":                # the API ignored the sort it was asked for: ask for the other one
        newest_first = False
        first = _page(series, 1, newest_first)
    order = _direction(first) if first else "unknown"
    entries: list[dict[str, Any]] = []
    for number in range(1, limit + 1):
        got = first if number == 1 else _page(series, number, newest_first)
        entries += got
        if not got or len(got) < 30:
            return Listing(entries, True)
        times = [t for t in map(_entry_time, got) if t is not None]
        if order == "newest_first" and times and min(times) < stop_before:
            return Listing(entries, True)
    return Listing(entries, False)


def parse_replays(entries: Sequence[dict[str, Any]]) -> Parsed:
    found, odd = [], []
    for entry in entries:
        label = _TITLE.search(str(entry.get("title") or ""))
        if not label or not BVID.fullmatch(str(entry.get("bvid") or "")):
            odd.append({"bvid": str(entry.get("bvid") or "")[:20], "title": str(entry.get("title") or "")[:60], "at": _entry_time(entry)})
            continue
        year, month, day, hour = map(int, label.groups())
        seconds = entry.get("duration")
        found.append(Replay(str(entry["bvid"]), str(entry["title"]), float(seconds) if isinstance(seconds, (int, float)) else None,
                            dt.datetime(year, month, day, hour, tzinfo=BEIJING)))
    return Parsed(found, odd)


def choose_replay(replays: Sequence[Replay], *, stream_start: float, need_end: float, slack: float) -> tuple[Replay | None, list[Replay]]:
    """The replay of the session that began at `stream_start` (its 「N点场」 label is on the same day, within an hour of the start) and
    long enough to reach `need_end`; the nearest label, then the longest.  Also the replays of that session that are too short."""
    start = dt.datetime.fromtimestamp(stream_start, BEIJING)
    fits, short = [], []
    for replay in replays:
        hours = (replay.label - start.replace(minute=0, second=0, microsecond=0)).total_seconds() / 3600
        if replay.label.date() != start.date() or abs(hours) > 1:
            continue
        if replay.seconds is not None and replay.seconds < need_end - stream_start - slack:
            short.append(replay)
            continue
        fits.append((abs(hours), -(replay.seconds or 0.0), replay))
    return (min(fits, key=lambda f: f[:2])[2] if fits else None), short


# ----- downloading ----------------------------------------------------------------------------------------------------------------

def download(job: Job, replay: Replay, out: Path) -> Path:
    """The configured downloader, with {bvid} {out_dir} {cookie_file} replaced; the media file it leaves in `out`.  The cookie file is
    only named to it, never opened here; no credential is on this tool's own command line.  What the downloader says (stdout, stderr) goes
    to `downloader.log` in the work directory, mode 0600, and nowhere else: the error carries the return code and the file's name."""
    argv = job.config.downloader_argv
    if not argv:
        raise DownloaderMissing("no downloader command is configured (manual_lane.json replay_rescue.downloader.argv)")
    if shutil.which(argv[0]) is None:
        raise DownloaderMissing(f"the downloader {argv[0]} is not installed on this host")
    inside(job.work, out)
    out.mkdir(parents=True, exist_ok=True)
    command = [a.replace("{bvid}", replay.bvid).replace("{out_dir}", str(out)).replace("{cookie_file}", job.config.cookie_file) for a in argv]
    log = job.work / "downloader.log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        run = subprocess.run(command, stdout=handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, check=False, timeout=6 * 3600, cwd=out)
    media = sorted((p for p in out.iterdir() if p.suffix in MEDIA_SUFFIXES and p.is_file() and not p.is_symlink()), key=lambda p: p.stat().st_size)
    if run.returncode != 0 or not media:
        raise OSError(f"the downloader ended rc={run.returncode} with {len(media)} media file(s) (its words are in {log.name} in the work directory)")
    return media[-1]


# ----- clusters, anchors, pieces --------------------------------------------------------------------------------------------------

@dataclass
class Surveyed:
    anchors: list[Anchor]
    prefixes: dict[str, float]       # FRAGMENTED recording -> its measured continuous opening, seconds
    left: Rec | None                 # the recording the first piece must join: the continuous opening of a FRAGMENTED one, else the last usable one
    right: Rec | None                # the usable recording after the stretch
    start: float                     # the first wall second the replay must supply (the stretch's start, or where the left opening ends)
    end: float


def survey(job: Job, replay: np.ndarray, group: Sequence[tuple[float, float]], window: float = 180.0) -> Surveyed:
    """Find the surviving recordings around a stretch in the replay: anchors in the nearest two usable recordings on each side, and the
    continuous opening of the FRAGMENTED recording the stretch starts after (its end is where the replay must take over)."""
    rules = job.rules
    first, last = group[0][0], group[-1][1]
    near = around(job, group)
    left, right, neighbour, inner = near.left, near.right, near.neighbour, near.inner
    stream = job.stream[0]
    anchors: list[Anchor] = []
    base: float | None = None                      # wall minus replay of the first anchor found: where the next one is expected

    def expect(wall: float) -> tuple[float | None, float]:
        if base is not None:
            return wall - base, window
        return (None, 0.0) if stream is None else (wall - stream, 900.0)

    for rec in [*right, *reversed(left)]:
        length = min(rules.anchor_window_s, (rec.duration or 0.0) / 2 - 1)
        if length < 5.0:
            continue
        audio = pcm(rec.path)
        d = rec.duration or 0.0
        for t in sorted({1.0, *([d / 2] if d >= 200 else []), max(1.0, d - length - 1)}, reverse=rec in left):
            guess, reach = expect(rec.start + t)
            found = find_anchor(replay, audio, stem=rec.name, start_wall=rec.start, t=t, length=length, rules=rules, expect=guess, window=reach)
            if found is not None:
                anchors.append(found)
                base = found.offset if base is None else base
    prefixes: dict[str, float] = {}
    # a FRAGMENTED recording that begins inside the stretch has a continuous opening too: where the replay holds it, that is evidence
    # of the offset inside the stretch (the end anchors alone cannot show a step between them)
    for rec in [*([neighbour] if neighbour is not None else []), *inner]:
        guess, reach = expect(rec.start + 1.0)
        got = continuous_prefix(replay, pcm(rec.path), stem=rec.name, start_wall=rec.start, rules=rules, expect=guess, window=reach)
        prefixes[rec.name] = got.seconds
        anchors += list(got.anchors)
    opening = neighbour if neighbour is not None and prefixes[neighbour.name] > 0 else None
    # the replay takes over where the proven continuous opening of the recording the stretch begins at ends (the ledger's own start may
    # be earlier, before that opening was measured, or later, drawn from the file's name and length); with no opening, from the stretch
    start = opening.start + prefixes[opening.name] if opening is not None else min(first, neighbour.start) if neighbour is not None else first
    return Surveyed(sorted(anchors, key=lambda a: a.replay), prefixes, opening or (left[-1] if left else None),
                    right[0] if right else None, start, last)


@dataclass(frozen=True)
class Slice:
    first: float
    last: float
    wall: float
    error: float
    anchor: Anchor | None
    begins: bool = False     # the first piece planned for the stretch: it is the one that joins the recording before it
    ends: bool = False       # the last piece planned for it: the one that joins the recording after it


def plan_pieces(job: Job, found: Surveyed, marks: Sequence[float], replay_seconds: float) -> tuple[list[Slice], Mapping | None, list[str], list[tuple[str, str]]]:
    """The replay's keyframe-to-keyframe pieces that cover the stretch, each with the wall time its name carries.  One mapping when the
    anchors on both sides agree; else each piece is named from the anchor nearest it, and a piece too far from every anchor is left out.
    Returns (pieces, the single mapping or None, why there is none, the pieces left out as (code, why))."""
    rules = job.rules
    anchors = found.anchors
    if not anchors:
        raise AlignError("NO_ANCHOR", "no surviving recording could be found in the replay")
    before = [a for a in anchors if a.wall <= found.start + 1]
    after = [a for a in anchors if a.wall >= found.end - 1]
    inside = [a for a in anchors if found.start + 1 < a.wall < found.end - 1]
    single: Mapping | None = None
    why: list[str] = []
    if before and after:
        try:
            single = fit_single([before[-1], *inside, after[0]], rules)
        except AlignError as exc:
            why.append(f"{exc.code}: {exc.detail}")
    else:
        why.append("ANCHORS_ONE_SIDED: the surviving recordings are on one side of the stretch only")
    if single is not None:
        r_start, r_end = single.replay_at(found.start), single.replay_at(found.end)
    else:
        r_start = found.start - (before[-1] if before else anchors[0]).offset
        r_end = found.end - (after[0] if after else anchors[-1]).offset
    r_end = min(r_end + rules.overlap_seconds, replay_seconds)
    begin = max([k for k in marks if k <= r_start - rules.overlap_seconds] or [marks[0]])
    finish = min([k for k in marks if k >= r_end] or [marks[-1]])
    pieces: list[Slice] = []
    left_out: list[tuple[str, str]] = []
    cursor = begin
    while cursor < finish - 1.0:
        stop = min(min([k for k in marks if k >= cursor + rules.piece_seconds + rules.overlap_seconds] or [finish]), finish)
        try:
            if single is not None:
                # the name's bound is what the anchors show of the offset at the piece's start (replay_align.name_bound), not the line's
                # fit: two anchors fit any line exactly, and a swallowed stretch anywhere between them moves the truth by all of the
                # difference of their offsets
                used = single.wall(cursor) - cursor
                pieces.append(Slice(cursor, stop, single.wall(cursor), name_bound(anchors, cursor, used, rules), None, cursor == begin, stop >= finish))
            else:
                offset, error, nearest = piece_offset(anchors, cursor, stop, rules)
                pieces.append(Slice(cursor, stop, cursor + offset, error, nearest, cursor == begin, stop >= finish))
        except AlignError as exc:
            left_out.append((exc.code, f"replay {cursor:.0f}-{stop:.0f} s: {exc.code}: {exc.detail}"))
        if stop >= finish:
            break
        following = max([k for k in marks if k <= stop - rules.overlap_seconds] or [stop])
        cursor = following if following > cursor else stop
    return pieces, single, why, left_out


def _xml_sources(job: Job) -> list[XmlSource]:
    return [XmlSource(Path(r.path).with_suffix(".xml"), None if r.closed is None else dt.datetime.fromtimestamp(r.closed, BEIJING))
            for r in sorted(job.recordings, key=lambda r: r.start) if Path(r.path).with_suffix(".xml").exists()]


def cut_pieces(job: Job, replay: Replay, media: Path, slices: Sequence[Slice], single: Mapping | None, survey_: Surveyed,
               replay_hash: str, replay_seconds: float, replay_gates: dict[str, Any]) -> list[Piece]:
    stage = job.work / "stage"
    stage.mkdir(parents=True, exist_ok=True)
    sources = _xml_sources(job)
    built: list[Piece] = []
    for part in slices:
        # the cut begins where the replay's keyframe really is, not where it was asked to: the name, the danmaku window and the length the
        # gate expects all follow that
        real = first_timestamp(media, part.first)
        wall = part.wall + (real - part.first)
        stem = stem_at(job.room, wall)
        flv, xml = stage / f"{stem}.flv", stage / f"{stem}.xml"
        seconds = cut_copy(media, part.first, part.last, flv, work=job.work)
        read = gates(flv, min_bytes=job.rules.min_replay_bytes_per_second * (part.last - real) / 2,
                     min_seconds=part.last - real - 1.0, max_seconds=part.last - real + 1.0, rules=job.rules)
        start, end = dt.datetime.fromtimestamp(wall, BEIJING), dt.datetime.fromtimestamp(wall + seconds, BEIJING)
        danmaku = slice_danmaku(xml, start, end, sources, work=job.work)
        anchors = list(single.anchors if single is not None else [part.anchor] if part.anchor else [])
        built.append(Piece(stem, flv, xml, provenance(
            why=f"an open recording gap ({iso(survey_.start)} to {iso(survey_.end)}) filled from the official replay {replay.bvid}",
            source={"kind": "official replay", "bvid": replay.bvid, "title": replay.title, "sha256": replay_hash, "duration": replay_seconds},
            cut={"method": "ffmpeg stream copy, no re-encode", "replay_keyframe_start": part.first, "replay_first_packet": round(real, 4),
                 "replay_keyframe_end": part.last, "duration": seconds, "start": iso(wall), "end": iso(wall + seconds)},
            anchor={"mapping": "single line through the anchors" if single is not None else "named from the nearest anchor",
                    "name_error_bound_s": round(part.error, 3), "residual_s": None if single is None else round(single.residual, 3),
                    "rate": None if single is None else single.rate,
                    "anchors": [{"stem": a.stem, "t_in_file": a.t_in_file, "wall": iso(a.wall), "replay": a.replay, "ncc": a.ncc,
                                 "rival": a.rival} for a in anchors]},
            danmaku={"rows": danmaku.rows, "holes": [list(h) for h in danmaku.holes], "unreadable_xml": list(danmaku.unreadable),
                     "source": "the recorder's own xml, rows byte for byte, only the relative time re-based"},
            gates={"replay": replay_gates, "piece": read}, made_by=job.made_by, attempt=job.attempt), REPLAY_SUFFIX))
    return built


def check_seams(built: Sequence[Piece], slices: Sequence[Slice], found: Surveyed, job: Job) -> None:
    """The tail of each piece is found in the head of the next one (when they are neighbours in the replay), the end of the recording before
    the stretch in the first piece, and the head of the recording after it in the last piece: each with a high, unique correlation
    (AlignError SEAM_MISMATCH otherwise) and at the place the pieces' names say it is: the wall time of the content in one file and in the
    other must agree within `name_tolerance_s` (AlignError SEAM_OFFSET otherwise - the content joins, but one of the names is off).  Each
    result, with its signed offset, is written into the provenance of the pieces it concerns."""
    rules = job.rules
    length = max(rules.overlap_seconds - 1.0, 2.0)
    seams: list[dict[str, Any]] = []
    walls = [epoch(p.provenance["cut"]["start"]) for p in built]      # where each piece's name puts its first packet (the cut's real start)

    def checked(between: list[str], template_wall: float, hit: dict[str, float], hay_wall: float) -> dict[str, Any]:
        offset = (hay_wall + hit["at"]) - template_wall
        if abs(offset) > rules.name_tolerance_s:
            raise AlignError("SEAM_OFFSET", f"{between[0]} and {between[1]} join, but their names put the same content {offset:+.1f} s apart "
                             f"(more than {rules.name_tolerance_s:g})")
        return {"between": between, **hit, "offset_s": round(offset, 3)}

    for i in range(len(built) - 1):
        if slices[i + 1].first < slices[i].last:
            at = (duration(built[i].flv) or 0.0) - length - 0.3
            hit = join(built[i].flv, at, built[i + 1].flv, 0.0, 3 * rules.overlap_seconds, length=length, rules=rules)
            seams.append(checked([built[i].stem, built[i + 1].stem], walls[i] + at, hit, walls[i + 1]))
    if found.left is not None and slices[0].begins:        # a piece that begins elsewhere (the ones before it were refused) touches no recording
        at = found.start - found.left.start - length - 0.5      # how far into the left recording its continuous part reaches
        hit = join(found.left.path, at, built[0].flv, 0.0, 3 * rules.overlap_seconds, length=length, rules=rules)
        seams.append(checked([found.left.name, built[0].stem], found.left.start + max(at, 0.0), hit, walls[0]))
    if found.right is not None and slices[-1].ends:
        where = found.right.start - walls[-1]      # where the next recording begins inside the last piece
        hit = join(found.right.path, 0.5, built[-1].flv, where - 2 * rules.overlap_seconds, where + 2 * rules.overlap_seconds,
                   length=length, rules=rules)
        seams.append(checked([built[-1].stem, found.right.name], walls[-1] + hit["at"], {"at": 0.5, "ncc": hit["ncc"]},
                             found.right.start))
    for piece in built:
        piece.provenance["seams"] = [s for s in seams if piece.stem in s["between"]]


# ----- one attempt ----------------------------------------------------------------------------------------------------------------

def _refuse(result: Result, code: str, detail: str) -> Result:
    """The attempt ended refused for `code`; the same inputs end the same way when the code is a deterministic one."""
    result.outcome = result.replay = REFUSED
    result.kind, result.detail = code, f"{code}: {detail}"
    result.refused.append({"stem": "", "code": code, "reason": result.detail})
    result.final = code in DETERMINISTIC
    return result


def _fail(result: Result, kind: str, detail: str, *, replay: str = FAILED) -> Result:
    """The attempt failed for a reason outside the data (a tool, the disk, the network): retried on the schedule, within `max_attempts`."""
    result.outcome, result.replay, result.kind, result.detail = FAILED, replay, kind, detail
    return result


def _not_yet(result: Result, word: str, detail: str) -> Result:
    result.outcome, result.replay, result.kind, result.detail = WAITING, word, word, detail
    return result


def rescue(job: Job, *, lister: Lister | None = None, fetch: Fetch | None = None, downloader: Downloader | None = None,
           result: Result | None = None) -> Result:
    """`_attempt`, and whatever it does - lands, refuses, fails, raises - the work directory is settled (`settle`) when it ends."""
    result = result if result is not None else Result(job.job_id, outcome="", replay="")
    unfinished: list[str] = []
    try:
        return _attempt(job, lister=lister, fetch=fetch, downloader=downloader, result=result, unfinished=unfinished)
    finally:
        settle(job, result, merge_unfinished=bool(unfinished))


def _attempt(job: Job, *, lister: Lister | None, fetch: Fetch | None, downloader: Downloader | None, result: Result,
             unfinished: list[str]) -> Result:
    """One attempt, to the end: merge first, then the replay for what the merge left.  Never raises for an expected failure; the result
    carries the outcome and the words the gap event shows.  A defect in the merge does not stop the replay path (it is noted and, with its
    traceback, left in the work directory); a defect in the replay path is the caller's (`run`): a terminal PROGRAM_ERROR.  `result` is the
    caller's own record, filled as the work goes (what landed, what the merge did): whatever raises, the caller still holds all of it.
    `unfinished` is the caller's list of what cut the merge short (a fetch that failed, a merge that raised): `settle` keeps the fetched
    days for the next attempt only then."""
    lister, downloader = lister or list_series, downloader or download
    fetching = fetch or (lambda copy, date: rsync_fetch(copy, date, job.room, job.work_dir))

    def fetch_noted(copy: Copy, date: str) -> None:
        try:
            fetching(copy, date)
        except Exception:
            unfinished.append(f"{copy.name} was not fetched")
            raise
    merged = MergeResult()
    try:
        merge(job, fetch=fetch_noted, result=merged)
    except (OSError, MediaTimeout) as exc:
        unfinished.append("the merge failed")
        merged.notes.append(f"merge failed: {type(exc).__name__}: {str(exc)[:150]}")
    except Exception as exc:        # noqa: BLE001 - the merge is one of two roads: its defect is recorded, the other road still runs
        unfinished.append("the merge crashed")
        _keep_traceback(job)
        merged.notes.append(f"merge crashed: {type(exc).__name__} (traceback in traceback-{job.job_id}.txt in the work directory)")
    result.merge, result.landed = merged.document(), list(merged.landed)
    result.refused += merged.refused
    left = remaining(job, merged)
    if not left:
        result.outcome = LANDED if merged.landed else NOTHING_OPEN
        result.replay = MERGED if merged.landed else NOTHING_OPEN
        result.detail = "other recording copies cover the open stretches" if merged.landed else "no open stretch is left; nothing was landed"
        return result
    series = job.config.series
    if series is None:
        result.outcome = result.replay = NOT_CONFIGURED
        result.detail = "the replay series of the room is not configured (manual_lane.json replay_rescue.series)"
        return result
    began = job.stream[0] if job.stream[0] is not None else min([r.start for r in job.recordings if not r.stub] + [a for a, _ in left])
    try:
        listing = lister(series, began)
    except OSError as exc:
        return _fail(result, "LISTING_FAILED", f"the replay listing could not be read: {str(exc)[:100]}")
    parsed = parse_replays(listing.entries)
    chosen, short = choose_replay(parsed.replays, stream_start=began, need_end=max(b for _, b in left), slack=job.rules.duration_slack_s)
    newer = [o for o in parsed.unrecognized if o["at"] is None or o["at"] >= began]
    result.replay_info = {"looked_at": iso(dt.datetime.now(BEIJING).timestamp()), "listed": len(listing.entries), "recognized": len(parsed.replays),
                          "unrecognized": len(parsed.unrecognized), "complete": listing.complete}
    if chosen is None:
        if short:
            return _not_yet(result, REPLAY_TOO_SHORT, f"the replay of that session ({short[0].bvid}, {short[0].seconds:.0f} s) does not reach the end of the stretch")
        if newer:
            return _not_yet(result, TITLE_UNRECOGNIZED, f"{len(newer)} upload(s) in the series since the stream began have a title or id this code cannot read "
                            f"(first: {newer[0]['title']!r}); the title format may have changed")
        if not listing.complete:
            return _not_yet(result, LISTING_INCOMPLETE, f"the series was read for {int(float(lane_rules(SECTION)['list_max_pages']))} pages without reaching "
                            "an upload older than the stream: the replay may be further back")
        return _not_yet(result, NOT_PUBLISHED, "no replay upload of that session is in the series yet")
    result.replay_info |= {"bvid": chosen.bvid, "title": chosen.title, "duration": chosen.seconds}
    try:
        media = _download(job, chosen, downloader, result, need=max(b for _, b in left) - began - job.rules.duration_slack_s)
        if media is None:
            return result
        return _align_cut_land(job, chosen, media, left, result)
    except GateFailed as exc:
        return _refuse(result, exc.gate.upper(), exc.detail)
    except AlignError as exc:
        return _refuse(result, exc.code, exc.detail)
    except LandingRefused as exc:
        return _refuse(result, "LANDING_REFUSED", str(exc))
    except MediaTimeout as exc:
        return _fail(result, "MEDIA_TIMEOUT", str(exc)[:200], replay=DOWNLOADED)
    except OSError as exc:        # the disk, the landing directory: not the data's fault
        return _fail(result, "IO_ERROR", f"{type(exc).__name__}: {str(exc)[:150]}", replay=DOWNLOADED)


def _download(job: Job, chosen: Replay, downloader: Downloader, result: Result, *, need: float) -> Path | None:
    dl_root = job.work / "dl"
    folder = inside(dl_root.parent, dl_root / chosen.bvid)          # a download is reused only for the same upload; and only inside the work directory
    media = next((p for p in sorted(folder.glob("*")) if p.suffix in MEDIA_SUFFIXES and p.is_file() and not p.is_symlink()), None) if folder.is_dir() else None
    if media is None:
        try:
            media = downloader(job, chosen, folder)
        except DownloaderMissing as exc:
            result.outcome = result.replay = DOWNLOADER_MISSING
            result.kind, result.detail = DOWNLOADER_MISSING, str(exc)
            return None
        except subprocess.TimeoutExpired:
            _fail(result, "DOWNLOAD_TIMEOUT", "the downloader did not finish within its time limit", replay=FOUND)
            return None
        except OSError as exc:
            _fail(result, "DOWNLOAD_FAILED", f"the download failed: {str(exc)[:200]}", replay=FOUND)
            return None
    result.replay = DOWNLOADED
    # the window comes from the listing's duration; a listing without one gives the stretch's own need (the replay must reach the end of
    # what is missing) - never an open window.  Either way the gate also holds the container to what the decode reaches (replay_media.gates)
    seconds, floor = chosen.seconds, job.rules.min_replay_bytes_per_second
    low = (seconds - job.rules.duration_slack_s) if seconds is not None else max(need, 1.0)
    high = (seconds + job.rules.duration_slack_s) if seconds is not None else float("inf")
    try:
        read = gates(media, min_bytes=floor * low, min_seconds=low, max_seconds=high, rules=job.rules)
    except GateFailed:
        remove_tree(job.work, folder)        # a truncated download must not be reused by the next attempt
        raise
    result.replay_info |= {"gates": read, "sha256": sha256(media)}
    return media


def _align_cut_land(job: Job, chosen: Replay, media: Path, left: Sequence[tuple[float, float]], result: Result) -> Result:
    replay_seconds = duration(media) or 0.0
    audio = pcm(str(media))
    marks = keyframes(media)
    if not marks:
        raise AlignError("NO_KEYFRAMES", "the replay has no readable keyframes")
    refused: list[dict[str, str]] = []
    mapping_notes: list[str] = []
    for group in clusters(job, left):
        label = f"{iso(group[0][0])} to {iso(group[-1][1])}"
        try:
            found = survey(job, audio, group)
            slices, single, why, left_out = plan_pieces(job, found, marks, replay_seconds)
            mapping_notes += why
            refused += [{"stem": "", "code": code, "reason": f"{label}: {text}"} for code, text in left_out]
            if not slices:
                continue
            built = cut_pieces(job, chosen, media, slices, single, found, result.replay_info["sha256"], replay_seconds, result.replay_info["gates"])
            check_seams(built, slices, found, job)
            land(built, Path(job.landing_dir), into=result.landed)        # as each piece is in place: a later failure must not lose what landed
        except (GateFailed, AlignError, LandingRefused) as exc:      # this stretch is refused whole, the others go on
            code = exc.gate.upper() if isinstance(exc, GateFailed) else exc.code if isinstance(exc, AlignError) else "LANDING_REFUSED"
            refused.append({"stem": "", "code": code, "reason": f"{label}: {code}: {getattr(exc, 'detail', str(exc))}"})
            continue
        if found.left is not None and found.left.fragmented and found.prefixes.get(found.left.name):
            result.continuity.append({"name": found.left.name, "continuous_seconds": found.prefixes[found.left.name],
                                      "reason": f"自动补救 {job.job_id} 按官方回放 {chosen.bvid} 以 {job.rules.scan_step_s:g} 秒步长对齐：前 "
                                                f"{found.prefixes[found.left.name]:g} 秒与真实时间连续，之后碎片化"})
    result.refused += refused
    result.replay_info["mapping_notes"] = mapping_notes
    if result.landed and not refused:
        result.outcome = result.replay = LANDED
    else:
        result.outcome = result.replay = PARTIAL if result.landed else REFUSED
    if refused:
        result.kind = refused[0]["code"]
        result.final = all(r["code"] in DETERMINISTIC for r in refused)
    result.detail = f"{len(result.landed)} piece(s) landed" + (f", {len(refused)} refused: {refused[0]['reason'][:200]}" if refused else "")
    return result


# ----- command line ---------------------------------------------------------------------------------------------------------------

def _keep_traceback(job: Job) -> None:
    """The traceback of the exception being handled, in the work directory (mode 0600): the result carries only its type."""
    log = job.work / f"traceback-{job.job_id}.txt"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(traceback.format_exc() + "\n")


def remove_fetched(job: Job) -> None:
    """Remove what this job's fetch brought in: `<root>/<room>/<date>` (where `rsync_fetch` puts it, its `.rsync-partial` inside) of every
    copy that has `rsync_from`.  The source stays on the other host; a copy without `rsync_from` is someone else's directory and is not
    touched; nothing is removed through a symlink (the root, the room directory or the day).  A removal that fails is ignored
    (`remove_tree`), like every other one here: it never changes what the job did."""
    for copy in job.config.copies:
        root = Path(copy.root)
        day = root / job.room / job.date
        if copy.rsync_from and not any(p.is_symlink() for p in (root, day.parent, day)):
            remove_tree(root, day)


def settle(job: Job, result: Result, *, merge_unfinished: bool = False) -> None:
    """What an attempt leaves behind when it ends: no media, unless the next attempt will want it.  The download, stage and merge folders
    (about a gigabyte of replay) and the days fetched from the other recorders (`remove_fetched`, several gigabytes) are removed whatever
    the outcome - landed, refused, partial, final, a defect - with two exceptions, both only while attempts remain:
    - a retryable failure after a download that passed its gates (the disk, a timeout) keeps `dl` for the retry;
    - an attempt that will be retried and whose merge was cut short (a fetch that failed, a merge that raised: `merge_unfinished`) keeps the
      fetched days, so that the retry's rsync goes on from what is there.  A merge that ran to the end gives the same answer on a retry
      (its rsync would bring the same files again) and the replay road never reads the fetched copy: a later retry does not want it."""
    attempts_left = not result.final and job.attempt < job.rules.max_attempts
    again = result.outcome == FAILED and attempts_left and result.replay in (DOWNLOADED, FOUND)
    retried = attempts_left and result.outcome in (FAILED, WAITING, PARTIAL, REFUSED)
    for name in ("stage", "merge", STAGE_DIR, *(() if again else ("dl",))):
        remove_tree(job.work, job.work / name)
    if not (retried and merge_unfinished):
        remove_fetched(job)


def _terminated(number: int, _frame: object) -> None:
    """Say why the process ends (its log is what the controller shows when no result comes), then leave through the exception path: a
    running downloader is killed by `subprocess.run` on the way out."""
    print(f"terminated by {signal.Signals(number).name} before it had a result", file=sys.stderr, flush=True)
    raise SystemExit(128 + number)


def run(job_path: Path) -> int:
    job = read_job(job_path)
    job.work.mkdir(parents=True, exist_ok=True)
    target = job.work / result_file(job.job_id)
    with open(job.work / LOCK_FILE, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            write_json(target, Result(job.job_id, FAILED, FAILED, "another rescue is running in this work directory", kind="BUSY").document())
            print("already running", file=sys.stderr)
            return 75
        result = Result(job.job_id, outcome="", replay="")
        try:
            rescue(job, result=result)
        except Exception as exc:        # noqa: BLE001 - a defect: terminal, never retried as if it were a failure of the world; its traceback is kept
            _keep_traceback(job)
            # the same record, not a new one: what already landed and what the merge did stay in it
            result.outcome = result.replay = result.kind = PROGRAM_ERROR
            result.detail = f"{type(exc).__name__} (traceback in traceback-{job.job_id}.txt in the work directory)"
            result.final = True
        write_json(target, result.document())
    print(json.dumps({"outcome": result.outcome, "replay": result.replay}, ensure_ascii=False))
    return 0


def launch(job_path: Path) -> int:
    """Start `run` so that it outlives the lane round that asked: inside a service's control group it is a transient unit of its own
    (detach.py), named by the job id and ended after `max_running_hours`; elsewhere a process in a session of its own."""
    job = read_job(job_path)
    job.work.mkdir(parents=True, exist_ok=True)
    started = start_detached([sys.executable, "-B", "-m", "src.autoslice.manual_lane.replay_rescue", "run", str(job_path)],
                             unit=f"vtuber-rescue-{job.job_id}", log=job.work / LOG_FILE, max_seconds=job.rules.max_running_hours * 3600)
    print(json.dumps({**started, "job_id": job.job_id}))
    return 0


def clean(work: Path) -> int:
    """Remove the media a job left in `work` and the days it fetched (the job file in `work` says which: `remove_fetched`).  The controller
    asks when it gave a job up without a result: a vanished process, a timeout.  Nothing is removed while a rescue holds the work
    directory's lock."""
    if not work.is_dir():
        return 0
    with open(work / LOCK_FILE, "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("running", file=sys.stderr)
            return 75
        for name in ("dl", "stage", "merge", STAGE_DIR):
            remove_tree(work, work / name)
        if (work / JOB_FILE).is_file():           # a launch that failed before the job file was put left no fetched day either
            remove_fetched(read_job(work / JOB_FILE))
    return 0


def status(work: Path, job_id: str) -> int:
    running = False
    lock_path = work / LOCK_FILE
    if lock_path.exists():
        with open(lock_path, "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                running = True
    result_path = work / result_file(job_id)
    log = work / LOG_FILE
    tail = [line[:200] for line in log.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_TAIL_LINES:]] if log.exists() else []
    print(json.dumps({"running": running, "result": json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else None,
                      "log_tail": tail}, ensure_ascii=False))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    words = list(sys.argv[1:] if argv is None else argv)
    if words[:1] == ["import"]:         # a session source from the replay alone, with a person's wall-clock anchor (replay_import.py)
        from .replay_import import main as import_main
        return import_main(words[1:])
    if words[:1] == ["rehearse"]:       # a read-only rehearsal on a real day, before the switch is turned on (replay_rehearse.py)
        from .replay_rehearse import main as rehearse_main
        return rehearse_main(words[1:])
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("verb", choices=("launch", "run", "status", "clean"))
    parser.add_argument("path", type=Path)
    parser.add_argument("job_id", nargs="?", help="status: the job whose result is asked for")
    args = parser.parse_args(words)
    if args.verb == "status":
        if not args.job_id:
            parser.error("status needs the job id")
        return status(args.path, args.job_id)
    if args.verb == "run":
        signal.signal(signal.SIGTERM, _terminated)
    return {"launch": launch, "run": run, "clean": clean}[args.verb](args.path)


if __name__ == "__main__":
    raise SystemExit(main())
