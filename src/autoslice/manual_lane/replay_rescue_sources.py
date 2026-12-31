"""The recordings the rescue's alignment reads, found where the rest of the lane finds them: this machine first, then 115.

The host tool reads the recordings next to a gap by path (`Rec.path`, the ledger's), as the lane user.  Once a day's recordings have been
reclaimed (auto_run.reclaim_recordings) that path is gone, and the copy on 115 is read by root only: the alignment would end `AUDIO_DECODE_FAILED`
on a file that was never missing from 115.  So before the job is handed over, for each recording the alignment reads (`replay_job.read_back`:
the two usable ones on each side of a stretch, the fragmented one it starts after and those inside it - never the whole day, never a stub),
`source_read.find_recording` - the one answer to "where is the recording" - says where it is.  A copy on this machine stays as it is.  One that
is on 115 (the ledger's size must match: `find_recording`'s own check) is copied, as root, to `<work dir>/src/`, after the disk has been asked:
the bytes to copy and the rules' `stage_free_floor_bytes` (the recording spool's one low-space line, 16 GiB) must both fit; the job then names the copies.
The copies are in the work directory only, never in the landing directory, and go when the run ends (`replay_rescue.settle`) or is cleaned.

A recording in neither place is a refusal the same inputs repeat (`SOURCE_MISSING`, final until they change), and the words name the recording and
both places.  115 that cannot be read just now, a full disk and a host that does not answer are waits (`SourcesUnavailable.final` False): the
gap is tried again on the schedule and none of them is an attempt.  With no archive configured only this machine is looked in, and the words say so.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import replace
from pathlib import Path, PurePosixPath

from .adapters import Remote, host_system_python, root_script
from .discover_media import DiscoverError, archive_dir, archive_probe
from .replay_job import FAILED, REFUSED, SOURCE_MISSING, SOURCE_UNREADABLE, STAGE_DIR, WAITING_SPACE, Job, Rec, read_back
from .source_read import SourceMissing, archive_copy, find_recording

STAGE_TIMEOUT_S = 7200          # copying a few 30-minute recordings out of the cloud mount: the rsync fetch of the other copies' bound

# Runs as root: the copies are asked for by `[[source, destination], ...]`, the work directory's disk by `dir`, the low-space line by `minimum`.
_STAGE = r'''
import json, os, shutil, sys

spec = json.loads(sys.argv[1])
stage, minimum, files = spec["dir"], spec["minimum"], spec["files"]


def leave(code, word):
    shutil.rmtree(stage, ignore_errors=True)
    print(word)
    sys.exit(code)


try:
    sizes = [os.stat(src).st_size for src, _ in files]
except FileNotFoundError as exc:
    print("STAGE_SOURCE_GONE", exc.filename)
    sys.exit(4)
except OSError as exc:
    print("ARCHIVE_UNREADABLE", exc)
    sys.exit(3)
os.makedirs(stage, exist_ok=True)
info = os.statvfs(stage)
free, need = info.f_bavail * info.f_frsize, sum(sizes)
if free - need < minimum:
    leave(5, f"STAGE_NO_SPACE need={need} free={free} minimum={minimum}")
try:
    for (src, dst), size in zip(files, sizes):
        part = dst + ".part"
        shutil.copyfile(src, part)
        if os.stat(part).st_size != size:
            leave(6, f"STAGE_SHORT {src}")
        os.replace(part, dst)
        xml = os.path.splitext(src)[0] + ".xml"
        if os.path.isfile(xml):
            shutil.copyfile(xml, os.path.splitext(dst)[0] + ".xml")
        print("STAGED", dst)
except OSError as exc:
    leave(7, f"STAGE_COPY_FAILED {exc}")
'''


class SourcesUnavailable(Exception):
    """The job cannot be handed over now.  `state`/`kind` are the words the gap's entry gets; `final`: the same inputs end the same way
    (never retried until they change); `words`: what the host said, kept in a private file beside the state, never in it."""

    def __init__(self, state: str, kind: str, detail: str, *, final: bool, words: str = "") -> None:
        super().__init__(detail)
        self.state, self.kind, self.detail, self.final, self.words = state, kind, detail, final, words


def _on_archive(path: str) -> bool:
    """The recording's path is in 115's day directory (a day that has no direct copy is listed from there): only root reads it."""
    day = PurePosixPath(path).parent
    try:
        return day == PurePosixPath(archive_dir(day.name))
    except (OSError, KeyError, DiscoverError):          # no archive configured, or a directory that is not a day's
        return False


def _root(remote: Remote, name: str, command: str, work_dir: str, *, timeout: int, dirs: tuple[str, ...] = ()):
    body = root_script(command.replace("'", "'\\''"), env=(), owned=work_dir, recursive=True,
                       local_dirs=(work_dir,), local_read_dirs=dirs)
    return remote.run_script(name=name, body=body, timeout=timeout)


def _unreadable(remote: Remote, task: Path, job: Job, rec: Rec) -> bool:
    """Whether 115 cannot be looked at just now (so "not there" proves nothing): its day directory is asked for, as root."""
    copy = archive_copy(task, PurePosixPath(rec.path).name, [str(PurePosixPath(rec.path).parent)])
    if copy is None:
        return False
    parent = str(PurePosixPath(copy.path).parent)
    return _root(remote, f"rescue-probe-{job.job_id}", archive_probe(parent) + "echo ARCHIVE_READABLE\n", job.work_dir,
                 timeout=600, dirs=(parent,)).rc != 0


def stage_sources(remote: Remote, task: Path, job: Job) -> Job:
    """`job`, with the path of each recording the alignment reads that only 115 holds changed to its copy in the work directory.
    Raises SourcesUnavailable (see above); a job whose recordings are all on this machine is returned as it is."""
    copies: list[tuple[Rec, str]] = []
    for rec in read_back(job):
        name, here = PurePosixPath(rec.path).name, str(PurePosixPath(rec.path).parent)
        try:
            found = find_recording(remote, task=task, cid=job.job_id, name=name, directories=[] if _on_archive(rec.path) else [here])
        except SourceMissing as exc:
            if _unreadable(remote, task, job, rec):
                raise SourcesUnavailable(FAILED, SOURCE_UNREADABLE, f"115 cannot be read just now ({rec.name}): {exc}"[:300], final=False) from exc
            raise SourcesUnavailable(REFUSED, SOURCE_MISSING, str(exc)[:700], final=True) from exc
        if found.archived:
            copies.append((rec, found.path))
    if not copies:
        return job
    stage = f"{job.work_dir}/{STAGE_DIR}"
    made = remote.run_script(name=f"rescue-workdir-{job.job_id}", body=f"mkdir -p {shlex.quote(job.work_dir)}\n", timeout=120)
    if made.rc != 0:
        raise SourcesUnavailable(FAILED, SOURCE_UNREADABLE, f"the work directory could not be made: rc={made.rc}", final=False, words=made.stderr)
    staged = {rec.name: f"{stage}/{PurePosixPath(rec.path).name}" for rec, _ in copies}
    spec = {"dir": stage, "minimum": int(job.rules.stage_free_floor_bytes), "files": [[source, staged[rec.name]] for rec, source in copies]}
    command = shlex.join([host_system_python(), "-I", "-c", _STAGE, json.dumps(spec)])
    done = _root(remote, f"rescue-stage-{job.job_id}", command, job.work_dir, timeout=STAGE_TIMEOUT_S, dirs=(str(PurePosixPath(copies[0][1]).parent),))
    said = done.stdout.strip().splitlines()
    if done.rc == 5:
        raise SourcesUnavailable(WAITING_SPACE, "NO_SPACE", f"the work disk cannot take the recordings it must read from 115 and keep the low-space line: "
                                 f"{said[-1] if said else ''}", final=False)
    if done.rc != 0 or sum(1 for line in said if line.startswith("STAGED ")) != len(copies):
        raise SourcesUnavailable(FAILED, SOURCE_UNREADABLE, f"the recordings could not be copied from 115: rc={done.rc} "
                                 f"{said[-1][:120] if said else ''}", final=False, words=done.stdout + done.stderr)
    return replace(job, recordings=tuple(replace(r, path=staged[r.name]) if r.name in staged else r for r in job.recordings))
