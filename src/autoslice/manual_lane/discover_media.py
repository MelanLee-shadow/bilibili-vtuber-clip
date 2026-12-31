"""`discover`, the media side: what the recordings of a day are, and each recording made ready for the selection.

- the archive: the recorder's final archive on the media host, `<archive_root>/<room id>/<YYYY-MM-DD>/` (OCI3's own; the topology
  file `ops/recording/oci3-recording-topology.json` is the one place that names the root; docs/pipeline/10-source-recording.md).
  Only root can read it, so every listing, copy and read of a recording runs as root through `adapters.root_script`
  (`source_read` for the recording itself) and what it writes is handed back to the lane's user.
- the day: a broadcast day D runs from D 04:00 to D+1 04:00 Beijing time (维护者, U429), and a recording
  belongs to the day its stream started; `broadcast_days` is the one definition (selection, reclaim and the reclaimed-day
  skip all read the ledger days it makes).  The recorder's own directories are calendar days, so a day is read from the
  directories before, of and after it.
- `inventory`: every `.flv` or `.mp4` of a day with its size and modification time and whether the same-name `.xml` (danmaku) is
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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from .adapters import LocalRemote, Remote, host_system_python, root_script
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
RECORDING_SUFFIXES = (".flv", ".mp4")

# Retain GNU find's timestamp text in fingerprints so deployed prepared audio remains reusable.
_SCAN = '''
import os, re, sys, time
from pathlib import Path

def files(directory, suffixes, marker=False):
    if os.environ.get('MANUAL_LANE_LOCAL_USER') == '1' and not os.access(directory, os.R_OK | os.X_OK):
        sys.exit(f'recording directory is not readable by the effective user: {directory}')
    with os.scandir(directory) as entries:
        for entry in entries:
            if ((entry.name.endswith(suffixes) or (marker and entry.name == '.copy_pending'))
                    and entry.is_file(follow_symlinks=False)):
                info = entry.stat(follow_symlinks=False)
                sec, ns = divmod(info.st_mtime_ns, 10**9)
                yield entry, info.st_size, f'{sec}.{ns:09d}0'

mode, archive, direct, *args = sys.argv[1:]
rooms = [Path(archive)] + ([Path(direct)] if direct else [])
recordings = tuple(args.pop(0).split(','))
print('NOW', int(time.time()))
if mode == 'dates':
    if not rooms[0].parent.is_dir():
        print('NO_ARCHIVE_ROOT')
    elif not rooms[0].is_dir():
        print('NO_ROOM_DIR')
    for room in rooms:
        if not room.is_dir():
            continue
        with os.scandir(room) as entries:
            days = sorted(entry.name for entry in entries if entry.is_dir())
        for day in days:
            print('D', day, sep='\\t')
        calendar = [day for day in days if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day)]
        for day in calendar[-int(args[0]):]:
            for entry, _, mtime in files(room / day, recordings):
                print('R', room / day, entry.name, mtime, sep='\\t')
else:
    suffixes = recordings + tuple(args.pop(0).split(','))
    for day in args:
        for room in reversed(rooms):
            directory = room / day
            if directory.is_dir():
                print('DIR', day, sep='\\t')
                for entry, size, mtime in files(directory, suffixes, marker=True):
                    print('F', entry.path, size, mtime, sep='\\t')
'''


def file_size(path_arg: str, *, timeout: int = 0, follow_links: bool = False) -> str:
    """A shell command that stats a quoted path with an optional per-file deadline."""
    code = (f"import os, signal, sys; signal.alarm({timeout}); "
            f"print(os.stat(sys.argv[1], follow_symlinks={follow_links}).st_size)")
    return shlex.join([host_system_python(), "-I", "-c", code]) + " " + path_arg


def _scan(remote: Remote, name: str, mode: str, *args: str, timeout: int) -> str:
    room, direct = archive_room(), direct_room()
    is_local = isinstance(remote, LocalRemote) and not remote.uses_sudo()
    sys_py = host_system_python(local=is_local)
    command = shlex.join([sys_py, "-I", "-c", _SCAN, mode, room, direct or "",
                          ",".join(RECORDING_SUFFIXES), *args])
    # The archive/room may legitimately be absent. Check readability where it exists.
    read_dirs = tuple(p for p in (str(PurePosixPath(room).parent), room, direct) if p)
    return _need_ok(_as_root(remote, name, command, timeout=timeout, local_read_dirs=read_dirs, local_python=sys_py),
                    "ARCHIVE_LISTING_FAILED").stdout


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

    def same_as(self, seen: Mapping[str, Any]) -> bool:
        """The one definition of "this is the recording `seen` (a ledger row or a prepared record: path, size, mtime) was made from": the same
        name and size, and either another place (the archive, the direct copy, 115) or the same place with the same modification time."""
        return (PurePosixPath(str(seen["path"])).stem == self.name and self.size == seen["size"]
                and (self.path != seen["path"] or self.mtime == seen["mtime"]))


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
    its upload time, and a danmaku file there was rewritten a day later:, 11-15's stream took in 11-16's)."""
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
    """The broadcast day of each recording (stem -> (started, last written), epoch seconds).  维护者 (U429): a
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
    to that supplier.  This only copies: nothing is deleted here.  When a day's recordings may go is decided once, by
    `auto_run.recordings_released`, and carried out by `auto_run.reclaim_recordings` (the videos) and `sweep_command` (what is
    left beside them).  None when there is no direct root; a failure is said and stops nothing: the days that are here, and
    the archive, are still read."""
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
    body = f"mkdir -p {shlex.quote(room)} || exit 20\n" + (fetch if host else "days=\n") + "echo DIRECT_COPY_OK $days\n"
    result = remote.run_script(name="disc-direct-copy", body=body, timeout=7200)
    if result.rc != 0 or "DIRECT_COPY_OK" not in result.stdout:
        return {"status": "FAILED", "detail": f"rc={result.rc} {(result.stdout + result.stderr)[-300:]}"}
    return {"status": "OK", "detail": result.stdout.strip().splitlines()[-1]}


RECLAIM_SCRIPT = "auto-reclaim-"     # the name of every script that deletes (the three reclaims; a dry run refuses a deleting body under it)


def deleting(text: str) -> bool:
    return re.search(r"-delete\b|(^|[\s;&|(])(rm|unlink|shred)\s", text) is not None


class DryRemote(LocalRemote):
    """Runs a dry run's scripts on this machine, and refuses a reclaim script (`RECLAIM_SCRIPT`) that would delete.  Other scripts
    (the registry's root boundary, whose wrapper removes its own temp stamp) only read and run as they are.  A reclaim script that the
    real run runs as root (115 is read by root only) goes through `run_root`: the command is searched for deleting before the
    root wrapper, which removes its own temp stamp, is put round it."""

    def run_script(self, *, name: str, body: str, timeout: int | None) -> RemoteResult:
        if name.startswith(RECLAIM_SCRIPT) and deleting(body):
            raise AssertionError(f"a dry run may not delete: {name}")
        return super().run_script(name=name, body=body, timeout=timeout)

    def run_root(self, *, name: str, command: str, body: str, timeout: int | None) -> RemoteResult:
        if deleting(command):
            raise AssertionError(f"a dry run may not delete: {name}")
        return LocalRemote.run_script(self, name=name, body=body, timeout=timeout)


def archive_probe(path: str) -> str:
    """Shell lines that end the script with `ARCHIVE_UNREADABLE` (rc 3) when `path`, a directory of 115, cannot be looked at for want of
    permission (/root is 0700: the lane user cannot, root can).  A path that is not there passes: its files are then missing, which is
    another thing, and a script that cannot tell the two apart would report a day's files as missing when it could not read them."""
    code = "import os, sys\ntry:\n    os.stat(sys.argv[1])\nexcept FileNotFoundError:\n    pass\nexcept OSError:\n    sys.exit(3)\n"
    return shlex.join([host_system_python(), "-I", "-c", code, path]) + ' || { echo ARCHIVE_UNREADABLE; exit 3; }\n'


def day_on_115(day: Mapping[str, Any]) -> str:
    """Shell that says `DISCOVER_NOT_ON_115` (and ends) unless 115 holds, non-empty, every recording of the ledger day (stubs apart):
    what a day given up on is rebuilt from.  Run as root; says `ARCHIVE_UNREADABLE` where it cannot read."""
    paths = [f"{archive_dir(PurePosixPath(str(s['path'])).parent.name)}/{PurePosixPath(str(s['path'])).name}"
             for s in [*day.get("segments", []), *day.get("reclaimed_segments", [])] if not s.get("stub")]
    return (archive_probe(str(PurePosixPath(paths[0]).parent)) if paths else "") + "".join(
        f"[ \"$({file_size(shlex.quote(p), timeout=120)} 2>/dev/null || echo 0)\" -gt 0 ] || {{ echo DISCOVER_NOT_ON_115; exit 0; }}\n" for p in paths)


def day_dirs(days: Mapping[str, Mapping[str, Any]]) -> dict[str, set[str]]:
    """Each recorder day directory the ledger has a recording in, with the broadcast days that have one there (a directory holds the
    small hours of the day before, U429, so one directory can serve two days)."""
    holders: dict[str, set[str]] = {}
    for date, day in days.items():
        for seg in [*day.get("reclaimed_segments", []), *day.get("segments", [])]:
            holders.setdefault(PurePosixPath(str(seg["path"])).parent.name, set()).add(date)
    return holders


def sweep_command(dirs: Sequence[str], *, stub_max: int, remove: bool, spool: str = "", fed_days: int = 0) -> str:
    """The media-host command that clears the day directories `dirs` of what is left beside their videos once their days are released
    (`auto_run.reclaim_recordings` says which: every day with a recording there is done with, and the videos are gone).  A directory goes
    whole or not at all, and only when nothing in it is the last copy: no video of its own is left (a stub shell, under `stub_max` bytes,
    is nothing: discovery skips it), every other file is on 115 under the same name and size (a rescued piece's provenance with no video
    here or on 115 is a landing that was killed: it goes and says so once), and nothing in it was written for 24 hours.  Says per file
    `DOOMED <path>`, per directory `SWEPT <dir>` or `KEPT <dir> <file> <video|not_on_115>` / `QUIET <dir>`, then every day directory still
    here as `PRESENT <dir> <KiB>`, then `SWEEP_OK`.  `remove` False only says what it would do.  A directory the host's own recording still feeds
    is not touched, `FED <dir>`: `ops/recording/oci3_lane_spool_copy.sh` copies what the lane lacks from the newest `fed_days` day directories of
    the recorder's spool `spool` (`discover.spool_fed_days`; the script's `tail -n`) that hold a video, and never seals a stub shell, so a swept
    directory of those days is back within two minutes."""
    room = shlex.quote(direct_room() or "")
    size = file_size('"$1"', follow_links=True)
    arch = file_size('"$2"', timeout=120, follow_links=True)
    delete, drop = ('rm -f -- "$p"; ', 'rmdir "$here" || { echo "KEPT $d . not_empty"; return 0; }; ') if remove else ("", "")
    markers = f".source|.copy_pending|*{RECEIPT_SUFFIX}"
    feeding = (f'fed=$(for p in {shlex.quote(spool)}/20??-??-??; do if [ -d "$p" ]; then echo "${{p##*/}}"; fi; done | sort | tail -n {int(fed_days)})\n'
               f'feeds() {{ printf "%s\\n" "$fed" | grep -qxF "$1" && [ -n "$(find {shlex.quote(spool)}/"$1" -maxdepth 1 -name "*.flv" | head -n 1)" ]; }}\n'
               if spool and fed_days > 0 else 'feeds() { return 1; }\n')
    shell = (
        (archive_probe(archive_dir(dirs[0])) if dirs else "")
        + feeding
        + f'size() {{ {size}; }}\n'
        f'same() {{ [ -f "$1" ] && [ -f "$2" ] && [ "$({size})" -eq "$({arch})" ]; }}\n'
        'sweep() {\n'
        '  d=$1; here=$2; there=$3; [ -d "$here" ] || return 0\n'
        '  ! feeds "$d" || { echo "FED $d"; return 0; }\n'
        '  [ -z "$(find "$here" -mindepth 1 -type f -mmin -1440 | head -n 1)" ] || { echo "QUIET $d"; return 0; }\n'
        '  keep=0; doomed=; orphans=\n'
        '  for p in "$here"/* "$here"/.[!.]*; do\n'
        '    [ -e "$p" ] || continue; n=$(basename "$p"); stem=${n%.*}; ok=0\n'
        '    case "$n" in\n'
        f'      {markers}) ok=1;;\n'
        f'      *{REPLAY_SUFFIX}|*{COPY_SUFFIX}) stem=${{n%{REPLAY_SUFFIX}}}; stem=${{stem%{COPY_SUFFIX}}}\n'
        '        if [ ! -e "$here/$stem.flv" ] && [ ! -e "$here/$stem.mp4" ] && [ ! -e "$there/$stem.flv" ] && [ ! -e "$there/$stem.mp4" ]; then\n'
        '          orphans="$orphans $stem"; ok=1; elif same "$p" "$there/$n"; then ok=1; fi;;\n'
        '      *.flv|*.mp4) if [ "$(size "$p")" -lt ' + str(int(stub_max)) + ' ]; then ok=1; else echo "KEPT $d $n video"; keep=1; continue; fi;;\n'
        '      *.xml) for v in "$here/$stem.flv" "$here/$stem.mp4"; do [ -f "$v" ] && [ "$(size "$v")" -lt ' + str(int(stub_max)) + ' ] && ok=1; done\n'
        '        [ $ok = 1 ] || { same "$p" "$there/$n" && ok=1; };;\n'
        '      *) same "$p" "$there/$n" && ok=1;;\n'
        '    esac\n'
        '    if [ $ok = 1 ]; then doomed="$doomed$p\n"; else echo "KEPT $d $n not_on_115"; keep=1; fi\n'
        '  done\n'
        '  [ $keep = 0 ] || return 0\n'
        f'  printf "%b" "$doomed" | while read -r p; do [ -n "$p" ] || continue; echo "DOOMED $p"; {delete}done\n'
        f'  {drop}echo "SWEPT $d"; for o in $orphans; do echo "ORPHAN $d $o"; done\n'
        '}\n'
        + "".join(f"sweep {shlex.quote(d)} {shlex.quote(f'{direct_room()}/{d}')} {shlex.quote(archive_dir(d))}\n" for d in dirs if is_date(d))
        + f'for p in {room}/*; do [ -d "$p" ] || continue; n=$(basename "$p"); '
        'case "$n" in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) echo "PRESENT $n $(du -sk "$p" | cut -f1)";; esac; done\n'
        'echo SWEEP_OK\n')
    return shell


class Sweep(TypedDict):
    swept: list[str]               # directories that went (or would)
    doomed: list[str]              # the files that went (or would), by path
    orphans: list[str]             # `<dir> <stem>`: a provenance with no video, gone with its directory
    kept: dict[str, list[str]]     # directory -> `<file> <why>` of what is not removable
    quiet: list[str]               # directories written in the last 24 hours
    fed: list[str]                 # directories the host's own recording is still copied into (left alone)
    present: dict[str, int]        # every day directory still here (KiB)


def read_sweep(stdout: str) -> Sweep | None:
    """`sweep_command`'s answer, or None when it did not get to the end."""
    out: Sweep = {"swept": [], "doomed": [], "orphans": [], "kept": {}, "quiet": [], "fed": [], "present": {}}
    if "SWEEP_OK" not in stdout.splitlines():
        return None
    for line in stdout.splitlines():
        tag, _, rest = line.partition(" ")
        if tag == "SWEPT":
            out["swept"].append(rest)
        elif tag == "DOOMED":
            out["doomed"].append(rest)
        elif tag == "ORPHAN":
            out["orphans"].append(rest)
        elif tag == "QUIET":
            out["quiet"].append(rest)
        elif tag == "FED":
            out["fed"].append(rest)
        elif tag == "KEPT":
            day, _, what = rest.partition(" ")
            out["kept"].setdefault(day, []).append(what)
        elif tag == "PRESENT":
            day, _, kib = rest.partition(" ")
            out["present"][day] = int(kib)
    return out


def _as_root(remote: Remote, name: str, command: str, *, timeout: int, owned: str | None = None,
             local_dirs: Sequence[str] = (), local_read_dirs: Sequence[str] = (),
             local_python: str | None = None) -> RemoteResult:
    """Run the media command and hand back any root-owned outputs under `owned`."""
    body = root_script(command.replace("'", "'\\''"), env=(), owned=owned, recursive=True,
                       local_dirs=local_dirs, local_read_dirs=local_read_dirs, local_python=local_python)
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
    out = _scan(remote, "disc-dates", "dates", str(newest), timeout=300)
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
    # a day missing from a listing that failed is not a day that was never recorded (the old days were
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
    if not is_date(date):
        raise DiscoverError("BAD_DATE", f"{date!r} is not YYYY-MM-DD")
    direct = direct_room()
    out = _scan(remote, f"disc-inv-{date}", "inventory", ",".join((".xml", *RESCUE_SUFFIXES)),
                neighbour(date, -1), date, neighbour(date, 1), timeout=600)
    files: dict[str, tuple[int, str]] = {}
    for line in out.splitlines():
        if line.startswith("F\t"):
            _tag, path, size, mtime = line.split("\t")
            files[path] = (int(size), mtime)
    def stem_path(path: str) -> str:
        suffix = next((s for s in RESCUE_SUFFIXES if path.endswith(s)), None)
        return path[:-len(suffix)] if suffix else str(PurePosixPath(path).with_suffix(""))

    # Direct copies win across containers. When both formats of one recording are
    # available from the same supplier, keep the FLV used by existing session IDs.
    source_order = sorted(files, key=lambda p: (bool(direct and p.startswith(direct + "/")), p.endswith(".flv"), p))
    chosen = {PurePosixPath(p).stem: p for p in source_order if p.endswith(RECORDING_SUFFIXES)}
    recordings = set(chosen.values())
    files = {p: row for p, row in files.items()
             if stem_path(p) == stem_path(chosen.get(PurePosixPath(stem_path(p)).name, p))}
    rescued = {stem_path(p): kind for p in files for suffix, kind in RESCUE_SUFFIXES.items() if p.endswith(suffix)}
    recording_stems = {stem_path(p) for p in recordings}
    lone = {p for p in files if p.endswith(".xml") and stem_path(p) not in recording_stems | rescued.keys()}
    written = {PurePosixPath(p).stem: max(float(m) for q, (_s, m) in files.items()
                                          if PurePosixPath(q).with_suffix("") == PurePosixPath(p).with_suffix(""))
               for p in recordings | lone}
    started = {stem: started_at(stem) for stem in written}
    day_of = broadcast_days({stem: (started[stem], written[stem]) for stem in written})
    limit = int(rules("discover")["stub_max_bytes"])
    segments = []
    for path in sorted((p for p in recordings if day_of[PurePosixPath(p).stem] == date),
                       key=lambda p: (started[PurePosixPath(p).stem], p)):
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
    import threading
    import uuid

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def recall_read_at(doc: Any, path: Path, here: Mapping[str, Any]) -> Any:
    """A recall kept in `path` for a recording that is now read from another place (`here`: its source facts): the recall's own source and every
    candidate's point there, kept so (lead-ins and clips read the place from them); the recall's inputs, which decide whether it is read back, are not touched."""
    if doc["source"] != here:
        doc = {**doc, "source": dict(here), "input_pool": [dict(e, source=dict(here)) for e in doc["input_pool"]]}
        write_json(path, doc)
    return doc


def load_prepared(directory: Path) -> Prepared | None:
    path = directory / "prepared.json"
    if not path.exists():
        return None
    doc: Prepared = json.loads(path.read_text(encoding="utf-8"))
    return doc if doc.get("schema") == PREPARED_SCHEMA else None


def _subtitles_current(prior: Prepared | None, segment: Segment, directory: Path) -> bool:
    srt = directory / "bcut.srt"
    return bool(prior and segment.same_as(prior) and srt.exists() and sha256_file(srt) == prior["srt_sha256"])


def _xml_current(prior: Prepared | None, segment: Segment, xml: Path) -> bool:
    """The XML kept in `xml` is the one listed: at the place it was fetched from, by its fingerprint; at another place (older records do not
    keep the old XML's size) by the size of the kept file."""
    if not (prior and xml.exists() and prior["xml"]["sha256"] == sha256_file(xml)):
        return False
    return prior["xml_fp"] == segment.xml_fp or (prior["path"] != segment.path and xml.stat().st_size == segment.xml_size)


def _fetch_subtitles(remote: Remote, segment: Segment, directory: Path, fp: str) -> None:
    """The audio track and its BCUT subtitles on the media host (kept there under the recording's fingerprint `fp`), then the subtitles
    beside the task."""
    from .lane_rules import resolve_asr_plan
    from .step3_subtitles import FREE_ASR_TOOL, _xasr_channel_hotwords, free_asr_body

    plan = resolve_asr_plan()
    chain_spec = ",".join(plan.discover_chain)
    slot_name = plan.discover_chain[0]
    rd = remote_dir_of(segment)
    with slot(HOST_ENCODE):               # the audio is a host CPU job: the gate steps 2 and 5 take
        made = remote.run_script(name=f"disc-audio-{segment.name}", timeout=AUDIO_TIMEOUT_S,
                                 body=f"mkdir -p {shlex.quote(rd)}\n" + source_audio_script(segment.path, workdir=rd, fingerprint=fp))
    if made.rc != 0 or "AUDIO_" not in made.stdout:
        raise DiscoverError("AUDIO_FAILED", f"rc={made.rc} {made.stdout[-200:]} {made.stderr[-300:]}")
    remote.put(FREE_ASR_TOOL, f"{rd}/tools/free_asr_paced.py")
    hw_remote: str | None = None
    if "local_xasr" in plan.discover_chain:
        hw = _xasr_channel_hotwords()
        if hw:
            local_hw = directory / "xasr_hotwords.txt"
            local_hw.write_text("\n".join(hw) + "\n", encoding="utf-8")
            hw_remote = f"{rd}/tools/hotwords.txt"
            remote.put(local_hw, hw_remote)
    asr_body, timeout = free_asr_body(rd, media=f"{rd}/audio.mp3", providers=(chain_spec,), hotwords_path=hw_remote)
    done = f"{rd}/asr/asr.fp"      # the recognition of this very audio is kept: a fetch that failed after it is not paid twice
    body = (f'if [ "$(cat {done} 2>/dev/null)" = {fp} ] && [ -s {rd}/asr/{slot_name}.srt ]; then echo ASR_OK; exit 0; fi\n'
            f"rm -rf {rd}/asr\n{asr_body}if [ -s {rd}/asr/{slot_name}.srt ]; then printf %s {fp} > {done}; fi\n")
    res = remote.run_script(name=f"disc-asr-{segment.name}", body=body, timeout=timeout)
    if "ASR_OK" not in res.stdout:
        if f"FREE_ASR {slot_name} OK" in res.stdout:      # the recogniser answered and found nothing to write: nobody speaks
            raise DiscoverError(NO_SPEECH, "the recogniser answered with no subtitles")
        raise DiscoverError("ASR_MISSING_SOURCE", f"rc={res.rc} {res.stdout[-200:]} {res.stderr[-300:]}")
    remote.get(f"{rd}/asr/{slot_name}.srt", directory / "bcut.srt")
    remote.get(f"{rd}/asr/{slot_name}.json", directory / "bcut.json")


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
    fp = prior["source_fp"] if prior and subtitles_current else segment.source_fp     # a recording keeps its fingerprint wherever it is read from
    beat_duration = prior.get("beat_duration_ms") if prior and subtitles_current else None
    if not subtitles_current or (beats_enabled and (beat_duration is None or not raw.exists())):
        _fetch_subtitles(remote, segment, directory, fp)
        beat_duration = None
    xml = directory / "source.xml"
    kept_xml = bool(prior and prior["xml"]["exists"] and xml.exists() and segment.same_as(prior))   # a listing without the XML (yet) does not take it away
    if segment.xml_fp is None:
        if not kept_xml:
            xml.unlink(missing_ok=True)
    elif not _xml_current(prior, segment, xml):
        _fetch_xml(remote, segment, directory)
    doc = Prepared(schema=PREPARED_SCHEMA, date=segment.date, segment=segment.name, path=segment.path, size=segment.size,
                   mtime=segment.mtime, source_fp=fp, directory=str(directory), remote_dir=remote_dir_of(segment),
                   xml=XmlFacts(exists=xml.exists(), sha256=sha256_file(xml) if xml.exists() else None),
                   xml_fp=prior["xml_fp"] if kept_xml and segment.xml_fp is None and prior else segment.xml_fp, srt_sha256=sha256_file(directory / "bcut.srt"))
    if beats_enabled:
        doc["bcut_sha256"] = sha256_file(raw)
        doc["beat_duration_ms"] = beat_duration if beat_duration is not None else _beat_audio_duration(remote, segment)
    write_json(directory / "prepared.json", doc)
    return doc


def kept_old_days(sweep: Sweep, holders: Mapping[str, set[str]], days: Mapping[str, Mapping[str, Any]], waiting: Mapping[str, Sequence[str]],
                  *, today: str, report_days: int, finished: Sequence[str], min_kib: int) -> list[dict[str, Any]]:
    """One entry per day directory that is still here more than `report_days` after its date and holds at least `min_kib` (the report says who
    is holding disk: a directory of stub shells and chat files is not that), with why: no ledger day has a recording there, discovery of a day
    in it is not finished, a day in it still waits for clips (`waiting`: day -> clips), the host's own recording is still copied into it, a
    file was written in the last 24 hours, or `sweep_command` found a file in it that is not removable.  Said again every round: a day kept
    for a clip that never finishes holds about 5 GB of disk."""
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=report_days)).isoformat()
    out = []
    for d, kib in sorted(sweep["present"].items()):
        if d > cutoff or d in sweep["swept"] or kib < min_kib:
            continue
        why = [] if holders.get(d) else ["no recording of a day in the ledger lies here"]
        for date in sorted(holders.get(d, ())):
            if days[date].get("status") not in finished:
                why.append(f"{date}: discovery is {days[date].get('status')}")
            elif waiting.get(date):
                why.append(f"{date}: clips not done with: {', '.join(waiting[date])}")
        why += (["the host's own recording is still copied into it"] * (d in sweep["fed"])
                + ["a file was written in the last 24 hours"] * (d in sweep["quiet"])) + [f"not removable: {w}" for w in sweep["kept"].get(d, [])]
        out.append({"date": d, "what": "recordings", "status": "KEPT_OLD_DAY", "mib": kib // 1024, "why": why})
    return out


def sweep_direct(run: Callable[[str, bool], RemoteResult], days: Mapping[str, Mapping[str, Any]], released: Sequence[str], waiting: Mapping[str, Sequence[str]],
                 *, spool: str, now: float, dry_run: bool) -> list[dict[str, Any]]:
    """Clear the day directories whose days are all in `released` (`sweep_command`; `run(command, root)` runs its text on the media host, as
    root when there is a directory to clear: 115 is read by root only; `spool` is the recorder's spool of the room, which feeds some directories:
    `sweep_command`) and list the old directories that stay (`kept_old_days`): the entries of `auto_run.reclaim_recordings`' round report."""
    from .discover import FINISHED

    holders = day_dirs(days)
    clear = [d for d, dates in holders.items() if dates <= set(released)]
    cfg = rules("discover")
    result = run(sweep_command(clear, stub_max=int(cfg["stub_max_bytes"]), remove=not dry_run, spool=spool, fed_days=int(cfg["spool_fed_days"])), bool(clear))
    if (swept := read_sweep(result.stdout) if result.rc == 0 else None) is None:
        return [{"date": "", "what": "recordings", "status": "FAILED", "detail": (result.stdout + result.stderr)[-300:]}]
    out: list[dict[str, Any]] = []
    for d in swept["swept"]:
        gone = [p for p in swept["doomed"] if PurePosixPath(p).parent.name == d]
        out.append({"date": d, "what": "recordings", "status": "SWEPT", "left_over": [PurePosixPath(p).name for p in gone],
                    **({"files": [{"path": p, "bytes": Path(p).stat().st_size} for p in gone]} if dry_run else {})})
    out += [{"date": o.split()[0], "what": "recordings", "status": "RESCUE_ORPHAN_REMOVED", "stem": o.split()[1]} for o in swept["orphans"]]
    return out + kept_old_days(swept, holders, days, waiting, today=dt.datetime.fromtimestamp(now, BEIJING).date().isoformat(),
                               report_days=int(cfg["kept_day_report_days"]), finished=FINISHED,
                               min_kib=int(rules("auto")["media_min_bytes"]) // 1024)
