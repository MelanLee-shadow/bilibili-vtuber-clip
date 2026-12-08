"""`discover`, the media side: what the recordings of a day are, and each recording made ready for the selection.

- the archive: the recorder's final archive on the media host, `<archive_root>/<room id>/<YYYY-MM-DD>/` (OCI3's own; the topology
  file `ops/recording/oci3-recording-topology.json` is the one place that names the root; docs/pipeline/10-source-recording.md).
  Only root can read it, so every listing, copy and read of a recording runs as root through `adapters.root_script`
  (`source_read` for the recording itself) and what it writes is handed back to the lane's user.
- the day: a broadcast day D runs from D 04:00 to D+1 04:00 Beijing time (维护者 2010-05-19, U429), and a recording
  belongs to the day its stream started; `broadcast_days` is the one definition (selection, reclaim and the reclaimed-day
  skip all read the ledger days it makes).  The recorder's own directories are calendar days, so a day is read from the
  directories before, of and after it.
- `inventory`: every `.flv` of a day with its size and modification time and whether the same-name `.xml` (danmaku) is
  there; a file under `stub_max_bytes` is the empty shell of a stream's first moment and is not prepared.
- `prepare`: the recording's audio track (a host CPU job: the `host_encode` gate), its whole-recording BCUT subtitles
  (paced across every clip and process on the host by free_asr_paced.py) and its danmaku XML, copied beside the task as
  `<session dir>/{bcut.srt,bcut.json,source.xml,prepared.json}` with the fingerprints of the inputs.  A recording whose
  fingerprint did not change is not prepared again.
"""

from __future__ import annotations

import dataclasses

import datetime as dt
import hashlib
import json
import os
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from .adapters import Remote, root_script
from .lane_rules import rules
from .layout import layout
from .parallel import slot
from .source_read import HOST_ENCODE, source_audio_script
from .state import StateError, sha256_file

if TYPE_CHECKING:
    from .adapters import RemoteResult

PREPARED_SCHEMA = "manual-lane.discover-prepared.v1"
AUDIO_TIMEOUT_S = 2400            # a 30-minute segment takes minutes; the manual run's own bound
NO_SPEECH = "NO_SPEECH"            # successful recognition with no subtitles, independent of recording gaps
BEIJING = dt.timezone(dt.timedelta(hours=8))     # the recorder names its files and day directories in Beijing time
_STARTED = re.compile(r"_(\d{4})(\d{2})(\d{2})-(\d{2})-(\d{2})-(\d{2})$")


class DiscoverError(StateError):
    """A step of discovery failed; `code` is the reason that goes into the ledger, the message its detail."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class XmlFacts(TypedDict):
    exists: bool
    sha256: str | None


class Prepared(TypedDict):
    schema: str
    date: str
    segment: str
    path: str
    size: int
    mtime: str
    source_fp: str
    directory: str
    remote_dir: str
    xml: XmlFacts
    xml_fp: str | None
    srt_sha256: str
    bcut_sha256: NotRequired[str]
    beat_duration_ms: NotRequired[int]


# the provenance file a rescued recording (replay_rescue*.py) is landed with, beside its video, and what each says it was rescued from
REPLAY_SUFFIX, COPY_SUFFIX = ".replay-provenance.json", ".copy-provenance.json"
RESCUE_SUFFIXES = {REPLAY_SUFFIX: "replay", COPY_SUFFIX: "copy"}
# what the spool mover leaves beside a rescued video once it has judged (Mover.may_leave) that every file of it is safe on 115 (and 123): the
# lane removes its own copy of a rescued recording only where this is (ops/recording/recording_rescued_archive.py)
RECEIPT_SUFFIX = ".archive-receipt.json"


@dataclass(frozen=True)
class Segment:
    """One recording file of a day, as the media host lists it."""
    date: str
    path: str
    size: int
    mtime: str                  # the host's `%T@` text, kept as is: it is part of the fingerprint
    xml_size: int | None        # None: no same-name XML
    xml_mtime: str | None
    stub: bool
    rescued: str = ""           # "replay" / "copy": a recording this lane made from the official replay / another recorder's copy (its provenance file is beside it)

    @property
    def name(self) -> str:
        return PurePosixPath(self.path).stem

    @property
    def xml_path(self) -> str:
        return str(PurePosixPath(self.path).with_suffix(".xml"))

    @property
    def source_fp(self) -> str:
        return _fingerprint(self.path, self.size, self.mtime)

    @property
    def xml_fp(self) -> str | None:
        return None if self.xml_size is None else _fingerprint(self.xml_path, self.xml_size, self.xml_mtime)


@dataclass(frozen=True)
class DayInventory:
    date: str
    now: float                  # the host's clock when it listed
    exists: bool                # the day's directory is in the archive
    segments: tuple[Segment, ...]
    newest: float = 0.0         # when a file of the day (recording or danmaku) was last written
    lone_danmaku: tuple[float, ...] = ()        # when each danmaku file that has no recording next to it was written
    later: bool = False         # a recording started after the day's last one: the recorder moved on, that file is closed
    next_day: bool = False      # a recording of a later broadcast day exists: this day's streams are over

    def settled(self, minutes: float, lone_danmaku_hours: float) -> bool:
        """Nothing of the day was written in the last `minutes`, and no danmaku file is still waiting for its recording:
        the recorder uploads a recording after its danmaku, hours later for a long one; a recording that has not come
        `lone_danmaku_hours` after its danmaku was written is not coming.  By the host's clock."""
        waiting = any(self.now - written <= lone_danmaku_hours * 3600 for written in self.lone_danmaku)
        return bool(self.segments) and not waiting and (self.next_day or self.now - self.newest > minutes * 60)

    def finished(self, minutes: float) -> tuple[DayInventory, tuple[Segment, ...]]:
        """The day without the recording the recorder may still be writing: a recording is finished when a later one
        of the day exists or nothing of it was written in the last `minutes` (goldfish 4 had to copy the finished
        files elsewhere to keep a named day's growing last file out; goldfish 5 waited an hour on a file closed at
        midnight, its successor in the next directory).  Returns the day and what was held back."""
        if not self.segments or self.later:
            return self, ()
        last = self.segments[-1]
        written = max(float(last.mtime), float(last.xml_mtime or 0.0))
        if self.now - written > minutes * 60:
            return self, ()
        return dataclasses.replace(self, segments=self.segments[:-1]), (last,)

    def same_recordings(self, recorded: Sequence[Mapping[str, Any]]) -> bool:
        """The day's recordings are the ones in `recorded` (a ledger day's segments): the same non-stub file names with
        the same sizes.  Where they are read from does not matter (the archive, or the copy fetched straight from the
        recorder), nor whether an empty stub shell (`stub: True`, not uploaded to the archive) has gone."""
        now_real = {(s.name, s.size) for s in self.segments if not s.stub}
        old_real = {(PurePosixPath(str(r["path"])).stem, r["size"]) for r in recorded if not r.get("stub")}
        if now_real or old_real:
            return now_real == old_real
        return ({(s.name, s.size) for s in self.segments}
                == {(PurePosixPath(str(r["path"])).stem, r["size"]) for r in recorded})


def is_date(text: str) -> bool:
    """`text` is a calendar day written YYYY-MM-DD (how the recorder names its day directories)."""
    try:
        return len(text) == 10 and dt.date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def started_at(name: str) -> float:
    """When recording `name` (a file stem) started: the recorder names it `<room>_YYYYMMDD-HH-MM-SS`, Beijing time."""
    match = _STARTED.search(name)
    if not match:
        raise DiscoverError("RECORDING_NAME_WITHOUT_START", f"{name!r} does not end in _YYYYMMDD-HH-MM-SS: its day cannot be told")
    y, mo, d, h, mi, s = map(int, match.groups())
    return dt.datetime(y, mo, d, h, mi, s, tzinfo=BEIJING).timestamp()


def stream_starts(recordings: Mapping[str, tuple[float, float]]) -> dict[str, float]:
    """Stream start for each (filename start, latest write) pair.  A recording ends no later than `recording_cut_minutes`
    after it started (the recorder cuts a file then); a later write time is not the recorder's (the cloud archive keeps
    its upload time, and a danmaku file there was rewritten a day later: 2010-06-03, 11-15's stream took in 11-16's)."""
    cfg = rules("discover")
    gap = float(cfg["stream_gap_minutes"]) * 60
    cut = float(cfg["recording_cut_minutes"]) * 60
    streams: dict[str, float] = {}
    stream = last = None
    for name in sorted(recordings, key=lambda n: (recordings[n][0], n)):
        started, written = recordings[name]
        if stream is None or last is None or started - last > gap:
            stream = started
        streams[name] = stream
        ended = min(written, started + cut)
        last = ended if last is None else max(last, ended)
    return streams


def neighbour(date: str, days: int) -> str:
    return (dt.date.fromisoformat(date) + dt.timedelta(days=days)).isoformat()


def broadcast_date(start: float) -> str:
    shift = dt.timedelta(hours=int(rules("discover")["broadcast_day_start_hour"]))
    return (dt.datetime.fromtimestamp(start, BEIJING) - shift).date().isoformat()


def broadcast_days(recordings: Mapping[str, tuple[float, float]]) -> dict[str, str]:
    """The broadcast day of each recording (stem -> (started, last written), epoch seconds).  维护者 2010-05-19 (U429): a
    stream started before 04:00 Beijing belongs to the day before, one started at or after 04:00 to that day.  A
    recording that starts within `stream_gap_minutes` of the previous one's last write continues its stream (the recorder
    cuts a stream into 30-minute files; a recording's last write counts at most `recording_cut_minutes` after its
    start): a stream running past 04:00 stays whole on the day it started."""
    return {name: broadcast_date(start) for name, start in stream_starts(recordings).items()}


def _fingerprint(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def archive_room() -> str:
    """The room's recordings on the media host (layout.archive_room_dir: manual_lane.json `archive_root`, else the topology)."""
    return layout().archive_room_dir


def archive_dir(date: str) -> str:
    """The day's directory in the recorder's archive."""
    if not is_date(date):
        raise DiscoverError("BAD_DATE", f"{date!r} is not YYYY-MM-DD")
    return f"{archive_room()}/{date}"


def direct_room() -> str | None:
    """The room's directory of recordings copied straight from the recorder (layout `recordings_direct_root`), or None.
    The archive gets a recording hours after the stream (the recorder uploads it to the cloud drive, measured 6-12 h);
    the direct copy is there minutes after.  A day that has a directory there is read from there."""
    root = layout().recordings_direct_root
    return f"{root}/{layout().room_id}" if root else None


def copy_direct(remote: Remote, done: Sequence[str] = ()) -> dict[str, str] | None:
    """Copy the recorder's newest days straight to the media host (layout `recordings_direct_host` / `_root`): of the
    newest `discover.auto_recent_dates` days, those not earlier than `auto_not_before` and not in `done` (the days
    discovery is skipping this round).  A day directory whose `.source` names another supplier is left
    to that supplier.  `direct_keep_days` copies are kept, also without a host (the media host's own recorder supplies
    the days, ops/recording/oci3_lane_spool_copy.sh).  None when there is no direct root; a failure is said and stops
    nothing: the days that are here, and the archive, are still read."""
    host, room = layout().recordings_direct_host, direct_room()
    if not room:
        return None
    cfg = rules("discover")
    day = "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
    source = shlex.quote(f"{host}:{layout().room_id}/")
    skip = " ".join(shlex.quote(d) for d in done if is_date(d))
    fetch = (f"days=$(rsync --list-only {source} | awk '{{print $NF}}' | grep -E '{day}' | sort | tail -n {int(cfg['auto_recent_dates'])}"
            f" | awk -v first={shlex.quote(str(cfg['auto_not_before']))} '$0 >= first') || exit 21\n"
            f"for skip in {skip}; do days=$(printf '%s\\n' $days | grep -vxF \"$skip\"); done\n"
            # a day has one source: one the media host's own recorder supplied (ops/recording/oci3_lane_spool_copy.sh
            # writes `.source`) is not also fetched from the recorder's host, whose files of the same names differ
            f"for d in $days; do mark={shlex.quote(room)}/\"$d\"/.source; "
            f"if [ -f \"$mark\" ] && [ \"$(cat \"$mark\")\" != host ]; then continue; fi; "
            f"rsync -a --partial --chmod=Du+rwx,Fu+rw {source}\"$d\" {shlex.quote(room + '/')} || exit 22; echo host > \"$mark\"; done\n")
    body = (f"mkdir -p {shlex.quote(room)} || exit 20\n" + (fetch if host else "days=\n") +
            # an old day is removed from the direct directory unless it holds a piece this lane made itself (a rescued recording: its
            # provenance file beside it) that the archive does not hold whole - the video, its danmaku and the provenance, each under the
            # same name and with the same size - or that the spool mover has not released (its receipt): no other copy, the day is kept and reported.  A provenance with no video
            # beside it is what a landing killed half way left: nothing to archive, so the day goes, and says so once
            f"same() {{ [ -f \"$1\" ] && [ -f \"$2\" ] && [ \"$(wc -c < \"$1\")\" -eq \"$(wc -c < \"$2\")\" ]; }}\n"
            f"ls {shlex.quote(room)} | grep -E '{day}' | sort | head -n -{int(cfg['direct_keep_days'])} | "
            f"while read -r d; do keep=0; orphans=; here={shlex.quote(room)}/\"$d\"; there={shlex.quote(archive_room())}/\"$d\"; "
            f"for p in \"$here\"/*{REPLAY_SUFFIX} \"$here\"/*{COPY_SUFFIX}; do "
            f"[ -e \"$p\" ] || continue; stem=$(basename \"$p\"); stem=${{stem%{REPLAY_SUFFIX}}}; stem=${{stem%{COPY_SUFFIX}}}; "
            f"if [ ! -e \"$here/$stem.flv\" ]; then [ -e \"$there/$stem.flv\" ] || orphans=\"$orphans $stem\"; continue; fi; "
            f"for f in \"$stem.flv\" \"$stem.xml\" \"$(basename \"$p\")\"; do [ -e \"$here/$f\" ] && ! same \"$here/$f\" \"$there/$f\" && {{ keep=1; echo \"RESCUED_KEPT $d $f\"; }}; done; "
            f"[ -e \"$here/$stem{RECEIPT_SUFFIX}\" ] || {{ keep=1; echo \"RESCUED_KEPT $d $stem{RECEIPT_SUFFIX}\"; }}; done; "
            f"if [ \"$keep\" = 0 ]; then for o in $orphans; do echo \"RESCUE_ORPHAN_REMOVED $d $o\"; done; rm -rf \"$here\"; fi; done\n"
            "echo DIRECT_COPY_OK $days\n")
    result = remote.run_script(name="disc-direct-copy", body=body, timeout=7200)
    if result.rc != 0 or "DIRECT_COPY_OK" not in result.stdout:
        return {"status": "FAILED", "detail": f"rc={result.rc} {(result.stdout + result.stderr)[-300:]}"}
    kept = [line.split(None, 1)[1] for line in result.stdout.splitlines() if line.startswith("RESCUED_KEPT ")]
    if kept:
        return {"status": "RESCUED_KEPT", "detail": "not removed, the archive does not hold these files of a rescued recording under the same name and size, or the spool mover has not released it (day file): " + "; ".join(kept)}
    orphans = [line.split(None, 1)[1] for line in result.stdout.splitlines() if line.startswith("RESCUE_ORPHAN_REMOVED ")]
    if orphans:      # said once: the day is gone with them
        return {"status": "RESCUE_ORPHAN_REMOVED", "detail": "removed with their old day: a rescue's provenance with no video (a landing that was killed, "
                "never completed) (day stem): " + "; ".join(orphans)}
    return {"status": "OK", "detail": result.stdout.strip().splitlines()[-1]}


def _as_root(remote: Remote, name: str, command: str, *, timeout: int, owned: str | None = None) -> RemoteResult:
    """`command` as root on the media host; with `owned`, what it wrote under that directory is handed back to the lane's user."""
    body = root_script(command.replace("'", "'\\''"), env=(), owned=owned, recursive=True)
    return remote.run_script(name=name, body=body, timeout=timeout)


def _need_ok(result: RemoteResult, code: str) -> RemoteResult:
    if result.rc != 0:
        raise DiscoverError(code, f"rc={result.rc} {result.stdout[-300:]} {result.stderr[-300:]}")
    return result


def _now(stdout: str) -> float:
    for line in stdout.splitlines():
        if line.startswith("NOW "):
            return float(line.split()[1])
    raise DiscoverError("HOST_CLOCK_MISSING", f"the listing did not say what time it is: {stdout[-200:]}")


def list_dates(remote: Remote) -> tuple[list[str], float, bool]:
    """The broadcast days of the room (oldest first), the host's clock, and whether the room has a directory at all.  The
    recorder's date directories are listed, and the recordings of the newest few are read to tell their broadcast days
    (`broadcast_days`): a directory holding only the small hours of the day before is not a day of its own, a stream
    that started after midnight makes the day before one.  A recordings root that is not there is a wrong setting and
    stops; a room with no directory yet under an existing root has simply not been recorded."""
    room = archive_room()
    root = os.path.dirname(room)
    newest = int(rules("discover")["auto_recent_dates"]) + 2

    def _scan_base(base: str) -> str:
        q = shlex.quote(base)
        return (
            f"ds=$(find {q} -mindepth 1 -maxdepth 1 '(' -type d -o -xtype d ')' -printf '%f\\n' || echo LISTING_FAILED); "
            "if printf '%s\\n' \"$ds\" | grep -qxF LISTING_FAILED; then echo LISTING_FAILED; else "
            "printf '%s\\n' \"$ds\" | awk 'NF {printf \"D\\t%s\\n\", $0}'; "
            f"printf '%s\\n' \"$ds\" | grep -E '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$' | sort | tail -n {newest} | "
            f"while read -r d; do find {q}/\"$d\" -maxdepth 1 -type f -name '*.flv' "
            r"-printf 'R\t%h\t%f\t%T@\n' || echo LISTING_FAILED; done; fi"
        )

    find = (f"if [ ! -d {shlex.quote(root)} ]; then echo NO_ARCHIVE_ROOT; "
            f"elif [ -d {shlex.quote(room)} ]; then {_scan_base(room)}; else echo NO_ROOM_DIR; fi")
    direct = direct_room()
    if direct:           # the days copied straight from the recorder count too (the archive may not have the day yet)
        find += f"; if [ -d {shlex.quote(direct)} ]; then {_scan_base(direct)}; fi"
    out = _need_ok(_as_root(remote, "disc-dates", f"echo NOW $(date +%s); {find}", timeout=300), "ARCHIVE_LISTING_FAILED").stdout
    if "NO_ARCHIVE_ROOT" in out.splitlines():
        raise DiscoverError("ARCHIVE_ROOT_MISSING", f"{root} does not exist on the media host (manual_lane.json archive_root)")
    dirs = {line.split("\t", 1)[1] for line in out.splitlines() if line.startswith("D\t")}
    recordings, read = {}, set()
    for line in out.splitlines():
        if line.startswith("R\t"):
            _tag, directory, name, mtime = line.split("\t")
            stem = PurePosixPath(name).stem
            recordings[stem] = (started_at(stem), float(mtime))
            read.add(PurePosixPath(directory).name)
    # a day missing from a listing that failed is not a day that was never recorded (2010-06-03: the old days were
    # missing from the cloud drive's directory listing, and their stream events took them for days with no recording)
    if "LISTING_FAILED" in out.splitlines() or not read <= dirs:
        raise DiscoverError("ARCHIVE_LISTING_FAILED", f"the day directories were not all listed: {sorted(read - dirs)} {out[-300:]}")
    dates = (dirs - read) | set(broadcast_days(recordings).values())   # a directory whose recordings were read counts by them
    return sorted(d for d in dates if is_date(d)), _now(out), "NO_ROOM_DIR" not in out.splitlines()


def inventory(remote: Remote, date: str) -> DayInventory:
    """Every recording of the broadcast day `date` (`broadcast_days`): path, size, modification time, and its danmaku XML
    when there is one, read from the recorder's directories of the day before, the day and the day after (the day
    before only to see whether its stream ran on into this day's directory). Direct copies take precedence by filename;
    archive-only recordings can arrive later. `.copy_pending` (touched while the copy
    from the recorder's spool is behind, oci3_lane_spool_copy.sh) in the day's own two directories only counts as a write."""
    def listing(directory: str, day: str) -> str:
        find = shlex.join(["find", directory, "-maxdepth", "1", "-type", "f", "(", "-name", "*.flv", "-o", "-name", "*.xml",
                           *[a for suffix in RESCUE_SUFFIXES for a in ("-o", "-name", f"*{suffix}")], "-o", "-name", ".copy_pending", ")"])
        return f"printf 'DIR\\t%s\\n' {day}; {find}" + r" -printf 'F\t%p\t%s\t%T@\n'"

    direct, parts = direct_room(), []
    for day in (neighbour(date, -1), date, neighbour(date, 1)):
        directory = archive_dir(day)
        part = f"if [ -d {shlex.quote(directory)} ]; then {listing(directory, day)}; fi"
        if direct:
            part = f"if [ -d {shlex.quote(direct + '/' + day)} ]; then {listing(direct + '/' + day, day)}; fi; {part}"
        parts.append(part)
    out = _need_ok(_as_root(remote, f"disc-inv-{date}", "echo NOW $(date +%s); " + "; ".join(parts), timeout=600),
                   "ARCHIVE_LISTING_FAILED").stdout
    files: dict[str, tuple[int, str]] = {}
    for line in out.splitlines():
        if line.startswith("F\t"):
            _tag, path, size, mtime = line.split("\t")
            files[path] = (int(size), mtime)
    if direct:
        # Keep each recording and its sidecar from the same supplier. Direct copies win ties.
        source_order = sorted(files, key=lambda p: p.startswith(direct + "/"))
        chosen = {PurePosixPath(p).stem: p for p in source_order if p.endswith(".flv")}
        files = {p: row for p, row in files.items()
                 if (flv_path := str(PurePosixPath(p).with_suffix(".flv"))) == chosen.get(PurePosixPath(p).stem, flv_path)}
    flv = {p for p in files if p.endswith(".flv")}
    # a rescued recording's provenance file is written before its danmaku and its video (replay_land): a danmaku file with a provenance and
    # no video yet is a landing in progress, not a danmaku waiting for its recording
    rescued = {p[: -len(suffix)]: kind for p in files for suffix, kind in RESCUE_SUFFIXES.items() if p.endswith(suffix)}
    lone = {p for p in files if p.endswith(".xml") and str(PurePosixPath(p).with_suffix(".flv")) not in files
            and str(PurePosixPath(p).with_suffix("")) not in rescued}
    written = {PurePosixPath(p).stem: max(float(m) for q, (_s, m) in files.items()
                                          if PurePosixPath(q).with_suffix("") == PurePosixPath(p).with_suffix(""))
               for p in flv | lone}
    started = {stem: started_at(stem) for stem in written}
    day_of = broadcast_days({stem: (started[stem], written[stem]) for stem in written})
    limit = int(rules("discover")["stub_max_bytes"])
    segments = []
    for path in sorted((p for p in flv if day_of[PurePosixPath(p).stem] == date), key=lambda p: started[PurePosixPath(p).stem]):
        size, mtime = files[path]
        xml = files.get(str(PurePosixPath(path).with_suffix(".xml")))
        segments.append(Segment(date=date, path=path, size=size, mtime=mtime, xml_size=xml[0] if xml else None,
                                xml_mtime=xml[1] if xml else None, stub=size < limit,
                                rescued=rescued.get(str(PurePosixPath(path).with_suffix("")), "")))
    own_dirs = {PurePosixPath(p).parent.name for p in files} & {date, neighbour(date, 1)}
    newest = [written[stem] for stem, day in day_of.items() if day == date]
    newest += [float(m) for p, (_s, m) in files.items() if p.endswith(".copy_pending") and PurePosixPath(p).parent.name in own_dirs]
    last = started[PurePosixPath(segments[-1].path).stem] if segments else None
    return DayInventory(date=date, now=_now(out), exists=f"DIR\t{date}" in out.splitlines() or bool(segments),
                        segments=tuple(segments), newest=max(newest, default=0.0),
                        lone_danmaku=tuple(written[PurePosixPath(p).stem] for p in lone if day_of[PurePosixPath(p).stem] == date),
                        later=last is not None and any(s > last for s in started.values()),
                        next_day=any(day > date for day in day_of.values()))


def remote_dir_of(segment: Segment) -> str:
    return f"{layout().session_root(segment.date)}/discover/{segment.name}"


def write_json(path: Path, doc: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_prepared(directory: Path) -> Prepared | None:
    path = directory / "prepared.json"
    if not path.exists():
        return None
    doc: Prepared = json.loads(path.read_text(encoding="utf-8"))
    return doc if doc.get("schema") == PREPARED_SCHEMA else None


def _subtitles_current(prior: Prepared | None, segment: Segment, directory: Path) -> bool:
    srt = directory / "bcut.srt"
    return bool(prior and prior["source_fp"] == segment.source_fp and srt.exists() and sha256_file(srt) == prior["srt_sha256"])


def _fetch_subtitles(remote: Remote, segment: Segment, directory: Path) -> None:
    """The audio track and its BCUT subtitles on the media host, then the subtitles beside the task."""
    from .step3_subtitles import FREE_ASR_TOOL, free_asr_body

    rd, fp = remote_dir_of(segment), segment.source_fp
    with slot(HOST_ENCODE):               # the audio is a host CPU job: the gate steps 2 and 5 take
        made = remote.run_script(name=f"disc-audio-{segment.name}", timeout=AUDIO_TIMEOUT_S,
                                 body=f"mkdir -p {shlex.quote(rd)}\n" + source_audio_script(segment.path, workdir=rd, fingerprint=fp))
    if made.rc != 0 or "AUDIO_" not in made.stdout:
        raise DiscoverError("AUDIO_FAILED", f"rc={made.rc} {made.stdout[-200:]} {made.stderr[-300:]}")
    remote.put(FREE_ASR_TOOL, f"{rd}/tools/free_asr_paced.py")
    asr_body, timeout = free_asr_body(rd, media=f"{rd}/audio.mp3", providers=("bcut",))
    done = f"{rd}/asr/asr.fp"      # the recognition of this very audio is kept: a fetch that failed after it is not paid twice
    body = (f'if [ "$(cat {done} 2>/dev/null)" = {fp} ] && [ -s {rd}/asr/bcut.srt ]; then echo ASR_OK; exit 0; fi\n'
            f"rm -rf {rd}/asr\n{asr_body}if [ -s {rd}/asr/bcut.srt ]; then printf %s {fp} > {done}; fi\n")
    res = remote.run_script(name=f"disc-asr-{segment.name}", body=body, timeout=timeout)
    if "ASR_OK" not in res.stdout:
        if "FREE_ASR bcut OK" in res.stdout:      # the recogniser answered and found nothing to write: nobody speaks
            raise DiscoverError(NO_SPEECH, "the recogniser answered with no subtitles")
        raise DiscoverError("ASR_MISSING_SOURCE", f"rc={res.rc} {res.stdout[-200:]} {res.stderr[-300:]}")
    remote.get(f"{rd}/asr/bcut.srt", directory / "bcut.srt")
    remote.get(f"{rd}/asr/bcut.json", directory / "bcut.json")


def _fetch_xml(remote: Remote, segment: Segment, directory: Path) -> None:
    rd = remote_dir_of(segment)
    command = shlex.join(["cp", "-f", segment.xml_path, f"{rd}/source.xml"])
    _need_ok(_as_root(remote, f"disc-xml-{segment.name}", f"mkdir -p {shlex.quote(rd)}; {command}", timeout=600, owned=rd), "XML_COPY_FAILED")
    remote.get(f"{rd}/source.xml", directory / "source.xml")


def _beat_audio_duration(remote: Remote, segment: Segment) -> int:
    audio = f"{remote_dir_of(segment)}/audio.mp3"
    body = shlex.join(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", audio])
    result = remote.run_script(name=f"disc-beat-duration-{segment.name}", body=body, timeout=30)
    _need_ok(result, "BEAT_AUDIO_PROBE_FAILED")
    try:
        seconds = Decimal(result.stdout.strip())
        if seconds.is_finite() and seconds > 0:
            return int((seconds * 1000).to_integral_value(rounding=ROUND_HALF_UP))
    except InvalidOperation:
        pass
    raise DiscoverError("BEAT_AUDIO_PROBE_FAILED", f"invalid audio duration: {result.stdout[-100:]!r}")


def prepare(remote: Remote, segment: Segment, directory: Path, prior: Prepared | None) -> Prepared:
    """`segment` made ready under `directory` (the session directory of the recording); `prior` is what an earlier run
    recorded there. Reuse matching subtitles and XML. Beat detection also needs the raw utterances and the probed
    audio duration, which older prepared receipts do not carry. A missing XML is recorded, not an error."""
    from .core_draws import beat_asset

    directory.mkdir(parents=True, exist_ok=True)
    beats_enabled = beat_asset() is not None
    raw = directory / "bcut.json"
    subtitles_current = _subtitles_current(prior, segment, directory)
    beat_duration = prior.get("beat_duration_ms") if prior and subtitles_current else None
    if not subtitles_current or (beats_enabled and (beat_duration is None or not raw.exists())):
        _fetch_subtitles(remote, segment, directory)
        beat_duration = None
    xml = directory / "source.xml"
    if segment.xml_fp is None:
        xml.unlink(missing_ok=True)
    elif not (prior and prior["xml_fp"] == segment.xml_fp and xml.exists() and prior["xml"]["sha256"] == sha256_file(xml)):
        _fetch_xml(remote, segment, directory)
    doc = Prepared(schema=PREPARED_SCHEMA, date=segment.date, segment=segment.name, path=segment.path, size=segment.size,
                   mtime=segment.mtime, source_fp=segment.source_fp, directory=str(directory), remote_dir=remote_dir_of(segment),
                   xml=XmlFacts(exists=xml.exists(), sha256=sha256_file(xml) if xml.exists() else None),
                   xml_fp=segment.xml_fp, srt_sha256=sha256_file(directory / "bcut.srt"))
    if beats_enabled:
        doc["bcut_sha256"] = sha256_file(raw)
        doc["beat_duration_ms"] = beat_duration if beat_duration is not None else _beat_audio_duration(remote, segment)
    write_json(directory / "prepared.json", doc)
    return doc
