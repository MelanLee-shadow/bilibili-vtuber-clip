"""The one way the manual lane reads a recording on the media host.

Every command that takes a source recording as ffmpeg input is built here and nowhere else, and so is every path of a
recording (tests/manual_lane/test_source_read.py scans the lane's sources for both).  What the three readers of a
recording (the first cut, the pieces of a compilation, the pieces of a trim) and the silence probe before the cut share:

- where the recording is: this machine's copy first (the clip's own record `clip.source_dir`, else the directory of this
  run, else the work directory's `sources/`), then the day's copy on 115 (the archive, `archive_copy`); `find_recording`
  is the one function that answers, and names what was looked in when there is no file.  A copy on 115 must be the
  file that was selected (its size in the discover ledger) and is never written back as `clip.source_dir`: that
  record is where the lane's reclaims and the cleanups look for what a clip still needs, and a local copy that comes
  back is read again;
- who can read it: the recording may be a link into a mount only root can read, so the existence check and the
  reading run as root through `adapters.root_script`, and what they write is handed back to the lane's user;
- how it is encoded: one set of encoder arguments, `source_cut_script` below; the whole-recording audio track that discovery
  recognises is `source_audio_script`.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from .adapters import Remote, host_system_python, root_script
from .head_seek import input_seek, seek_point
from .state import ClipState, StateError

if TYPE_CHECKING:
    from .runner import Ctx

HOST_ENCODE = "host_encode"   # lane_rules concurrency row: how many clips of the process encode video on the media host at once
PREROLL_S = 30.0       # coarse input seek before the cut point: decoding headroom for keyframe landing errors (FLV, TS)
AUDIO_FILTER = "aresample=async=1:first_pts=0"      # fills audio timestamp gaps without shifting speech
VIDEO_ENCODE = ("-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-r", "60")
AUDIO_ENCODE = ("-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2")


class SourceMissing(StateError):
    """No file of the named recording in any place it could be in; the message says which were looked in."""

    code = "SOURCE_RECORDING_MISSING"


class SourceMismatch(SourceMissing):
    """115 holds a file of the recording's name that is not the one selected (another size): it is not used."""

    code = "SOURCE_RECORDING_MISMATCH"


class Recording(NamedTuple):
    """Where a recording is read from.  `path`: the file to give ffmpeg.  `archived`: it is 115's copy (a mount only
    root reads, so only a command run as root reads it).  `directory`: where a record of the recording names it (the
    directory it was found in; the first place looked in when only 115 has it): what a manifest keeps, never the archive."""

    path: str
    archived: bool
    directory: str


def _as_root(command: str, owned_dir: str, *, recursive: bool = True, source: str | None = None) -> str:
    """Run a recording command and hand elevated outputs back to the lane user."""
    read_dirs = (str(PurePosixPath(source).parent),) if source is not None else ()
    return root_script(command.replace("'", "'\\''"), env=(), owned=owned_dir, recursive=recursive,
                       local_dirs=(owned_dir,), local_read_dirs=read_dirs)


def source_cut_script(source: str, *, start_s: float, duration_s: float, output: str, fade: str | None = None) -> str:
    """The script that cuts `duration_s` seconds from `start_s` of the recording `source` into `output`: coarse input
    seek, then exact seek on the output side, constant 60 fps, the audio clock gap-filled; `fade` is an extra audio
    filter (the short fades at the seams of a joined clip) whose clock is the product's: its time 0 is the first frame of
    `output`, however far before the cut point the coarse seek lands.  The filters run on the clock of the coarse seek
    (the part before the cut point is thrown away only after them, by the output-side seek), so the clock is moved back
    by that part around `fade` and forward again after it: the cut point, the throw-away and the audio/video offset are
    the ones of a cut without `fade`.  The script ends with `exit <rc of the cut>`: put it in a subshell to go on after it."""
    coarse = seek_point(max(0.0, start_s - PREROLL_S))      # none in the head of the file: a seek there drops its first ~0.6 s (head_seek)
    lead = start_s - coarse
    audio = AUDIO_FILTER + (f",asetpts=PTS-{lead:.6f}/TB,{fade},asetpts=PTS+{lead:.6f}/TB" if fade else "")
    argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *input_seek(coarse), "-i", source,
            "-ss", f"{lead:.3f}", "-map", "0:v:0", "-map", "0:a:0", *VIDEO_ENCODE, "-af", audio,
            *AUDIO_ENCODE, "-t", f"{duration_s:.3f}", "-movflags", "+faststart", output]
    return _as_root(shlex.join(argv), str(PurePosixPath(output).parent), source=source)


def source_audio_probe_script(source: str, windows: Mapping[str, tuple[float, float]], *, audio_filter: str,
                              log_dir: str) -> str:
    """The script that runs `audio_filter` over each window (start, end) of the recording and leaves ffmpeg's report in
    `<log_dir>/snap-<name>.log`.  A failed window leaves a log without the filter's lines; the exit code is not the
    windows' result."""
    commands = []
    for name, (start, end) in windows.items():
        point = seek_point(start)      # a window that starts in the head of the file is read from 0 and trimmed to `start` after decoding
        trim = f"atrim=start={start - point:.3f},asetpts=PTS-STARTPTS," if start > point else ""
        argv = ["ffmpeg", "-hide_banner", "-nostdin", *input_seek(point), "-t", f"{end - point:.3f}", "-i", source,
                "-vn", "-af", trim + audio_filter, "-f", "null", "-"]
        commands.append(f"{shlex.join(argv)} 2> {shlex.quote(f'{log_dir}/snap-{name}.log')}")
    return _as_root("; ".join(commands), log_dir, source=source)


def source_audio_script(source: str, *, workdir: str, fingerprint: str) -> str:
    """The script that makes `<workdir>/audio.mp3` (16 kHz mono, 64 kb/s) from the whole recording `source`, as root, and
    leaves the recording's `fingerprint` in `<workdir>/audio.fp`.  A track already there under the same fingerprint is
    kept (the script prints AUDIO_REUSED, else AUDIO_OK); the track is written beside its name and renamed into place,
    so a killed run never leaves half a file under the name."""
    audio, part, mark = f"{workdir}/audio.mp3", f"{workdir}/audio.part.mp3", f"{workdir}/audio.fp"
    argv = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-threads", "2", "-i", source, "-vn",
            "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", part]
    kept = f'[ -s {shlex.quote(audio)} ] && [ "$(cat {shlex.quote(mark)} 2>/dev/null)" = {shlex.quote(fingerprint)} ]'
    command = (f"if {kept}; then echo AUDIO_REUSED; else rm -f {shlex.quote(audio)} {shlex.quote(part)} {shlex.quote(mark)}; "
               f"{shlex.join(argv)} && mv {shlex.quote(part)} {shlex.quote(audio)} "
               f"&& printf %s {shlex.quote(fingerprint)} > {shlex.quote(mark)} && echo AUDIO_OK; fi")
    return _as_root(command, workdir, source=source)


def source_exists_script(path: str) -> str:
    """Exit code 0 when `path` (a link is followed) is a non-empty file; asked as root, like the reading."""
    return root_script(f"test -s {shlex.quote(path)}".replace("'", "'\\''"), env=(),
                       local_read_dirs=(str(PurePosixPath(path).parent),))


def recording_path(directory: str, name: str) -> str:
    """The file `name` of a recording directory: the one place a recording's path is put together (a scan in
    tests/manual_lane/test_source_read.py keeps every other module from joining a source directory and a recording name)."""
    return f"{directory.rstrip('/')}/{name}"


def default_source_dir(remote_dir: str) -> str:
    """The `sources/` directory beside the work directory `remote_dir` (`<root>/<cid>`)."""
    return f"{remote_dir.rsplit('/', 1)[0]}/sources"


def find_source_dir(remote: Remote, name: str, directories: Sequence[str]) -> str | None:
    """The first of `directories` that holds a file `name`, or None."""
    for directory in dict.fromkeys(directories):
        body = source_exists_script(recording_path(directory, name))
        if remote.run_script(name="source-exists", body=body, timeout=120).rc == 0:
            return directory
    return None


class ArchiveCopy(NamedTuple):
    path: str            # the recording's file in the 115 archive
    size: int | None     # the size the selection recorded (discover ledger); None when no record says


def archive_copy(task: Path, name: str, directories: Sequence[str]) -> ArchiveCopy | None:
    """Where 115 holds the recording `name`, or None when that cannot be told or no archive is configured.  The day is the
    directory the recording lay in, as `auto_run.reclaim_recordings` takes it from the ledger's segment (`path.parent.name`:
    the recorder's calendar directory, which is not always the broadcast day); a recording the ledger has no segment of is
    told by the day directory of one of `directories`."""
    from .discover import load_ledger
    from .discover_media import archive_dir, is_date

    stem = PurePosixPath(name).stem
    segments = (s for day in load_ledger(task)["days"].values() for s in [*day.get("reclaimed_segments", []), *day.get("segments", [])])
    segment = next((s for s in segments if s["name"] == stem), None)
    date = PurePosixPath(str(segment["path"])).parent.name if segment else next(
        (d for d in (PurePosixPath(x).name for x in directories) if is_date(d)), "")
    if not is_date(date):
        return None
    try:
        return ArchiveCopy(recording_path(archive_dir(date), name), int(segment["size"]) if segment else None)
    except (OSError, KeyError):         # layout names no archive root and the recorder topology is not there: nothing to look in
        return None


def _size_on_115(remote: Remote, path: str) -> int:
    """The size of the file `path` on 115 (read as root); 0 when there is none."""
    sys_py = host_system_python()
    cmd = shlex.join([sys_py, "-I", "-c", "import os, sys; print(os.stat(sys.argv[1]).st_size)", path])
    body = root_script(cmd.replace("'", "'\\''"), env=(),
                       local_read_dirs=(str(PurePosixPath(path).parent),))
    result = remote.run_script(name="source-size", body=body, timeout=120)
    text = result.stdout.strip()
    return int(text) if result.rc == 0 and text.isdigit() else 0


def find_recording(remote: Remote, *, task: Path, cid: str, name: str, directories: Sequence[str]) -> Recording:
    """The one answer to "where is the recording `name`" for a clip that is not done: the first of `directories` that
    holds it (this machine's copy), else 115's copy of its day when its size is the one the selection recorded.  Otherwise
    SourceMissing (nothing anywhere; the message names every place looked in) or SourceMismatch (115 holds a file of that
    name with another size: not the selected recording, not used)."""
    places = list(dict.fromkeys(directories))
    found = find_source_dir(remote, name, places)
    if found is not None:
        return Recording(recording_path(found, name), False, found)
    searched = ", ".join(places) or "(none)"
    archive = archive_copy(task, name, places)
    if archive is None:
        raise SourceMissing(f"{cid}: the recording {name} is in none of the directories looked in: {searched} "
                            "(115 was not looked in: no archive is configured, or no day directory tells where the recording lay)")
    size = _size_on_115(remote, archive.path)
    if size == 0:
        raise SourceMissing(f"{cid}: the recording {name} is in none of the directories looked in: {searched}, "
                            f"nor on 115 ({archive.path})")
    if archive.size is not None and size != archive.size:
        raise SourceMismatch(f"{cid}: the recording {name} is not in {searched}; 115 holds {archive.path} with {size} bytes "
                             f"but the selection recorded {archive.size}: that is not the recording selected, not used")
    return Recording(archive.path, True, places[0] if places else "")


def clip_recording(remote: Remote, state: ClipState, *, task: Path, requested: str | None, default_dir: str) -> Recording:
    """Where the recording of the state's clip is: the directory recorded in the clip, else `requested` (this run's
    --source-dir), else `default_dir` (the first of them that holds the file), else 115's copy.  A clip without a record
    keeps the directory it was found in (`clip.source_dir`), so no later run needs the argument; 115's copy is never kept there."""
    clip = state.data["clip"]
    recorded = clip.get("source_dir")
    found = find_recording(remote, task=task, cid=clip["cid"], name=clip["source_name"],
                           directories=[d for d in (recorded, requested, default_dir) if d])
    if not recorded and not found.archived:
        clip["source_dir"] = found.directory
        state.save()
    return found


def ctx_recording(ctx: Ctx) -> Recording:
    """`clip_recording` for the clip a step runs on (this run's --source-dir, the work directory's `sources/`)."""
    return clip_recording(ctx.adapters.remote, ctx.state, task=ctx.clip_dir.parent.parent, requested=ctx.source_dir,
                          default_dir=default_source_dir(ctx.remote_dir))


def recording_for_arrival(ctx: Ctx) -> tuple[str, str]:
    """(the clip's recording, a PROCESS note) for scripts/arrival_speakers.py, which only widens its evidence with the
    recording around the clip: one it cannot read does not stop it.  The tool runs as the lane user and 115 is a mount only
    root reads, so 115's copy is not given to it (the note says so)."""
    try:
        found = ctx_recording(ctx)
    except SourceMissing as exc:
        return "", f"（没用上整段录像：{exc}）"
    if found.archived:
        return "", "（整段录像只在 115，这个工具读不了，只用切片本身）"
    return found.path, ""
