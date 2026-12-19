"""The job the controller hands the host tool, and the result it hands back (docs/pipeline/10-source-recording.md, 手推选片的录像缺口).

The controller (discover, one round) decides that a day's OPEN gaps are due, writes a `Job`, and starts the host tool; the host tool does the
media work (replay_rescue.py) and writes a `Result`.  Neither side reads the other's files except these two.  Times are epoch seconds
inside the code and ISO 8601 with the Beijing offset in the files.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .discover_media import BEIJING, started_at
from .replay_rescue_config import HostConfig, Rules, apart

BVID = re.compile(r"BV[0-9A-Za-z]{10}")             # what a Bilibili upload id is; anything else never reaches a path or a command line
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
ROOM = re.compile(r"\d{1,12}")
JOB_SCHEMA = "replay-rescue.job.v1"
RESULT_SCHEMA = "replay-rescue.result.v1"

# the replay-state words of a result (replay_rescue_state.describe writes the event's sentence from them)
NOT_CONFIGURED = "NOT_CONFIGURED"        # the profile has no replay_rescue block
MERGED = "MERGED"                        # other recording copies covered the gap: no replay needed
NOT_PUBLISHED = "NOT_PUBLISHED"          # no replay upload of that session yet
WAITING = "WAITING"                      # the outcome of an attempt that found none: try again on the schedule
FOUND = "FOUND"
DOWNLOADED = "DOWNLOADED"
LANDED = "LANDED"
PARTIAL = "PARTIAL"                      # some pieces landed, the others were refused (the gap stays open where they were)
REFUSED = "REFUSED"                      # a gate or the alignment refused it: nothing (or only the converged pieces) landed
DOWNLOADER_MISSING = "DOWNLOADER_MISSING"
FAILED = "FAILED"                        # an expected failure (a download, a timeout, the host): retried on the schedule, up to `max_attempts`
# the kinds of "no replay yet" that are not the same thing (replay_rescue.find): each says what to do about it
TITLE_UNRECOGNIZED = "TITLE_UNRECOGNIZED"    # the series has uploads newer than the stream whose titles this code cannot read: a person looks
REPLAY_TOO_SHORT = "REPLAY_TOO_SHORT"        # the session's replay is published but does not reach the end of the stretch: retried, it may be re-uploaded
LISTING_INCOMPLETE = "LISTING_INCOMPLETE"    # the pages were not all read before the page limit: the replay may be further back
PROGRAM_ERROR = "PROGRAM_ERROR"              # a defect (KeyError and the like): terminal, with a traceback in the work directory; never retried
NOTHING_OPEN = "NOTHING_OPEN"                # no open stretch was left to rescue: nothing landed
EXHAUSTED = "EXHAUSTED"                      # `max_attempts` attempts made: stopped, the gap event hands it to a person
DISABLED = "DISABLED"                        # the rescue was on for this gap once and is off now (ledger only)
WAITING_SPACE = "WAITING_SPACE"              # not started: the work disk could not take the recordings the alignment reads (not an attempt)
SOURCE_MISSING = "SOURCE_RECORDING_MISSING"  # a recording the alignment reads is neither on this machine nor on 115: the same inputs end the same way
SOURCE_UNREADABLE = "SOURCE_UNREADABLE"      # 115 could not be read just now: tried again on the schedule (not an attempt)
STAGE_DIR = "src"                            # in the work directory: the recordings read from 115, copied here for the run, removed when it ends
# the refusal codes that do not change when the same inputs are tried again: a gap refused for one of them is terminal until its inputs change
DETERMINISTIC = frozenset({"NO_ANCHOR", "ANCHORS_ONE_SIDED", "ANCHORS_DISAGREE", "PIECE_NOT_ANCHORED", "SEAM_MISMATCH", "SEAM_OFFSET",
                           "NO_KEYFRAMES", "LANDING_REFUSED"})


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, BEIJING).isoformat(timespec="milliseconds")


def epoch(text: str) -> float:
    return dt.datetime.fromisoformat(text).timestamp()


def stem_at(room: str, wall: float) -> str:
    """The recorder's file stem for a recording that starts at `wall` (rounded to the second)."""
    return f"{room}_{dt.datetime.fromtimestamp(round(wall), BEIJING):%Y%m%d-%H-%M-%S}"


def sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class Rec:
    """One recording of the day as the ledger knows it."""
    name: str
    path: str
    stub: bool
    fragmented: bool
    opened: float | None             # the recorder's FileOpenTime / FileCloseTime of a FRAGMENTED recording (the ledger's continuity record)
    closed: float | None
    duration: float | None           # measured audio seconds of a recording that is not FRAGMENTED

    @property
    def start(self) -> float:
        return started_at(self.name)

    @property
    def end(self) -> float | None:
        return None if self.duration is None else self.start + self.duration


@dataclass(frozen=True)
class Job:
    job_id: str
    date: str
    room: str
    landing_dir: str
    work_dir: str
    targets: tuple[tuple[float, float], ...]
    stream: tuple[float | None, float | None]
    min_gap_seconds: float
    recordings: tuple[Rec, ...]
    config: HostConfig
    rules: Rules
    attempt: int = 1
    made_by: str = "recording-gap rescue (manual_lane.replay_rescue)"

    def __post_init__(self) -> None:
        """A job names where this tool may write: the shapes of its date and room (they become path parts), and that its work directory
        and the other recorders' copies' roots are disjoint from the landing directory and from each other."""
        if not DATE.fullmatch(self.date) or not ROOM.fullmatch(self.room):
            raise ValueError(f"job {self.job_id}: date {self.date!r} / room {self.room!r} are not a date and a room id")
        if not re.fullmatch(r"[0-9A-Za-z._-]+", self.job_id):
            raise ValueError(f"job id {self.job_id!r} is not a file-name-safe word")
        apart({"the work directory": self.work_dir, "the landing directory": self.landing_dir,
               **{f"the copy {c.name}": c.root for c in self.config.copies}})

    def document(self) -> dict[str, Any]:
        return {"schema": JOB_SCHEMA, "job_id": self.job_id, "date": self.date, "room": self.room, "landing_dir": self.landing_dir,
                "work_dir": self.work_dir, "targets": [[iso(a), iso(b)] for a, b in self.targets], "attempt": self.attempt,
                "stream": [None if t is None else iso(t) for t in self.stream], "min_gap_seconds": self.min_gap_seconds,
                "recordings": [{"name": r.name, "path": r.path, "stub": r.stub, "fragmented": r.fragmented,
                                "opened": None if r.opened is None else iso(r.opened), "closed": None if r.closed is None else iso(r.closed),
                                "duration": r.duration} for r in self.recordings],
                "config": self.config.to_mapping(), "rules": self.rules.to_mapping(), "made_by": self.made_by}

    @classmethod
    def from_document(cls, doc: Mapping[str, Any]) -> Job:
        if doc.get("schema") != JOB_SCHEMA:
            raise ValueError(f"not a {JOB_SCHEMA} document")
        maybe = lambda v: None if v is None else epoch(v)
        return cls(job_id=str(doc["job_id"]), date=str(doc["date"]), room=str(doc["room"]), landing_dir=str(doc["landing_dir"]),
                   work_dir=str(doc["work_dir"]), targets=tuple((epoch(a), epoch(b)) for a, b in doc["targets"]),
                   stream=(maybe(doc["stream"][0]), maybe(doc["stream"][1])), min_gap_seconds=float(doc["min_gap_seconds"]),
                   recordings=tuple(Rec(r["name"], r["path"], bool(r["stub"]), bool(r["fragmented"]), maybe(r["opened"]), maybe(r["closed"]),
                                        r["duration"]) for r in doc["recordings"]),
                   config=HostConfig.from_mapping(doc["config"]), rules=Rules.from_mapping(doc["rules"]), attempt=int(doc.get("attempt", 1)),
                   made_by=str(doc.get("made_by", "")))

    @property
    def work(self) -> Path:
        return Path(self.work_dir)


def read_job(path: str | Path) -> Job:
    return Job.from_document(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass
class Result:
    """What one attempt did.  `replay` is the state of the official replay (the words above); `merge` what the other copies gave."""
    job_id: str
    outcome: str
    replay: str
    detail: str = ""
    finished_at: str = ""
    merge: dict[str, Any] = field(default_factory=dict)
    replay_info: dict[str, Any] = field(default_factory=dict)
    landed: list[str] = field(default_factory=list)
    refused: list[dict[str, str]] = field(default_factory=list)
    continuity: list[dict[str, Any]] = field(default_factory=list)
    final: bool = False              # the same inputs would end the same way: not retried until the inputs change (replay_rescue_state)
    kind: str = ""                   # the refusal code or failure kind the attempt ended with (a word, never the text of a tool's stderr)

    def document(self) -> dict[str, Any]:
        return {"schema": RESULT_SCHEMA, "job_id": self.job_id, "outcome": self.outcome, "replay": self.replay, "detail": self.detail,
                "final": self.final, "kind": self.kind,
                "finished_at": self.finished_at or iso(dt.datetime.now(BEIJING).timestamp()), "merge": self.merge,
                "replay_info": self.replay_info, "landed": self.landed, "refused": self.refused, "continuity": self.continuity}


def write_json(path: str | Path, doc: object) -> None:
    """Atomic: a scratch name no other writer shares (two rounds writing one file must not interleave), then a rename."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
    try:
        scratch.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        scratch.replace(target)
    finally:
        scratch.unlink(missing_ok=True)


def inside(root: str | Path, path: str | Path) -> Path:
    """`path` resolved, which must lie strictly inside `root` (resolved); else ValueError.  Every delete, overwrite and ffmpeg output of
    this feature goes through here first: nothing outside the job's own work directory is ever written or removed by it."""
    base, target = Path(root).resolve(), Path(path).resolve()
    if base == target or base not in target.parents:
        raise ValueError(f"{target} is not inside {base}")
    return target


def remove_tree(root: str | Path, path: str | Path) -> None:
    """Remove a directory this job made, after asserting it is inside the job's work directory `root`."""
    target = inside(root, path)
    shutil.rmtree(target, ignore_errors=True)


def usable(job: Job) -> list[Rec]:
    return sorted((r for r in job.recordings if not r.stub and not r.fragmented and r.duration), key=lambda r: r.start)


def clusters(job: Job, targets: Sequence[tuple[float, float]]) -> list[list[tuple[float, float]]]:
    """Targets that are one stretch of trouble: consecutive ones with no usable recording between them (only FRAGMENTED ones, which prove
    nothing) are rescued together."""
    groups: list[list[tuple[float, float]]] = []
    for target in sorted(targets):
        if groups and not any(r.start < target[0] and (r.end or 0) > groups[-1][-1][1] for r in usable(job)):
            groups[-1].append(target)
        else:
            groups.append([target])
    return groups


@dataclass(frozen=True)
class Around:
    """The recordings round one stretch that the alignment reads: the two usable ones on each side, the FRAGMENTED one the stretch
    starts after (`neighbour`) and the FRAGMENTED ones that begin inside it."""
    left: list[Rec]
    right: list[Rec]
    neighbour: Rec | None
    inner: list[Rec]


def around(job: Job, group: Sequence[tuple[float, float]]) -> Around:
    first, last = group[0][0], group[-1][1]
    ok = usable(job)
    torn = [r for r in job.recordings if r.fragmented and not r.stub and r.start <= first + 1]
    return Around([r for r in ok if (r.end or 0) <= first + 1][-2:], [r for r in ok if r.start >= last - 1][:2],
                  max(torn, key=lambda r: r.start, default=None),
                  [r for r in job.recordings if r.fragmented and not r.stub and first + 1 < r.start < last - 1])


def read_back(job: Job) -> list[Rec]:
    """Every recording the alignment and the seam checks of this job's stretches read (stubs and the day's other recordings not)."""
    found: dict[str, Rec] = {}
    for group in clusters(job, job.targets):
        near = around(job, group)
        for rec in [*near.right, *reversed(near.left), *([near.neighbour] if near.neighbour else []), *near.inner]:
            found.setdefault(rec.name, rec)
    return list(found.values())


def day_dir_of(path: str) -> str:
    return str(PurePosixPath(path).parent)


def subtract(spans: Sequence[tuple[float, float]], taken: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """`spans` minus the union of `taken` (an empty interval takes nothing)."""
    left = [s for s in spans]
    for lo, hi in sorted(t for t in taken if t[0] < t[1]):
        nxt: list[tuple[float, float]] = []
        for a, b in left:
            if hi <= a or lo >= b:
                nxt.append((a, b))
                continue
            if lo > a:
                nxt.append((a, lo))
            if hi < b:
                nxt.append((hi, b))
        left = nxt
    return left


def open_stretches(span: tuple[float, float], taken: Sequence[tuple[float, float]], minimum: float) -> list[tuple[float, float]]:
    """The stretches of `span` that `taken` leaves uncovered and that reach `minimum` seconds, measured to the millisecond (the ledger's
    resolution).  The one definition of a recording gap that is still open: a stretch shorter than `minimum` is not a gap (discover never
    records one), so `span` is filled exactly when this returns nothing.  The rescue's work list and the ledger's FILLED both ask it."""
    return [(a, b) for a, b in subtract([span], taken) if round(b - a, 3) >= minimum]
