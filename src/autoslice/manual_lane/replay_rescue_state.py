"""The controller side of the automatic recording-gap rescue: which OPEN gaps are due, one persisted attempt state per gap, the call to the
host tool, and the words the gap event shows (docs/pipeline/10-source-recording.md, 手推选片的录像缺口).

discover (one lane round) hands its day's ledger here after it has judged the gaps.  A gap is handed to the rescue when it is OPEN, not
waived, and the stream it belongs to has ended (never while the room is live).  The state of each gap - how many attempts, when the next
is due, what the replay's state was - lives in `<discover day dir>/replay-rescue.json`, so a round does not redo finished work and a
failure is retried on the schedule (lane_rules replay_rescue.retry_minutes), not every round.  The media work runs on the media host
(replay_rescue.py), detached: a round starts it, and a later round reads its result.  What the rescue learned about the opening of a
FRAGMENTED recording is written into the day's `recording-continuity.json`, the one file discover reads for it.

Every kind of failure is told apart and bounded: a refusal that the same inputs would repeat (no anchor, a seam that does not match, a landing
refused) is final until the day's recordings change (`inputs_fp`), a program defect is a terminal PROGRAM_ERROR, anything else is retried on
the schedule up to `max_attempts` and then EXHAUSTED, and a job the host never answers for is failed after `max_running_hours`.  One round at
a time works on a day (a lock beside the state file).  What a tool said (the downloader's, rsync's, the host's stderr) is kept in a 0600 file
beside the state, never in the state, the ledger or the gap event; the one exception is the last three lines of the host tool's own log
(`run.log`: its tracebacks and "terminated by SIGTERM", never a downloader's words), carried by a vanished process's detail.

The one definition of "is this gap open" is the discover ledger's status; the one definition of "continuous" is recording_continuity.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import traceback
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any

from . import adapters
from .adapters import Remote, RemoteResult, remote_python
from .discover_coverage import CONTINUITY_FILE, Gap, StreamWindow, _timestamp, is_fragmented
from .replay_job import (DISABLED, DOWNLOADED, DOWNLOADER_MISSING, EXHAUSTED, FAILED, FOUND, LANDED, LISTING_INCOMPLETE, MERGED, NOT_CONFIGURED,
                         NOT_PUBLISHED, NOTHING_OPEN, PARTIAL, PROGRAM_ERROR, REFUSED, REPLAY_TOO_SHORT, SOURCE_MISSING, SOURCE_UNREADABLE,
                         TITLE_UNRECOGNIZED, WAITING_SPACE, Job, Rec, epoch, iso, write_json)
from .replay_rescue_config import HostConfig, Rules
from .replay_rescue_sources import SourcesUnavailable, stage_sources

# the states of a result that say the rescue could not even begin (no downloader installed, no series configured): not an attempt, so
# they never use up the gap's attempts - a gap must not be EXHAUSTED before anyone installs the tool
NOT_READY = frozenset({DOWNLOADER_MISSING, NOT_CONFIGURED})
STATE_FILE = "replay-rescue.json"
STATE_SCHEMA = "replay-rescue.state.v1"
RUNNING = "RUNNING"
DISABLED_TEXT = "官方回放的自动补救未启用（频道档案 manual_lane.json 的 replay_rescue.enabled 没打开）"
LAUNCH_GRACE_S = 300.0                 # a launched job that is not running and left no result within this long vanished
LOCK_FILE = "replay-rescue.lock"


def key_of(gap: Mapping[str, Any]) -> str:
    return f"{gap['start']}|{gap['end']}"


def inputs_fp(day: Mapping[str, Any], config: HostConfig) -> str:
    """What a rescue attempt reads: the day's recordings as the ledger holds them, the replay series, the other copies.  A refusal that
    does not depend on chance (no anchor, a seam that does not match) is final for as long as this is the same."""
    rows = [(r.name, r.fragmented, r.stub, r.duration, r.opened, r.closed) for r in _job_rows(day)]
    mapped = config.to_mapping()
    return hashlib.sha256(json.dumps([rows, mapped["series"], mapped["copies"], mapped["downloader"]], sort_keys=True).encode()).hexdigest()[:16]


def load_state(day_dir: Path) -> dict[str, Any]:
    path = day_dir / STATE_FILE
    if not path.exists():
        return {"schema": STATE_SCHEMA, "gaps": {}, "job": None}
    state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if state.get("schema") != STATE_SCHEMA:
        raise ValueError(f"unexpected schema in {path}: {state.get('schema')!r}")
    return state


def open_gaps(day: Mapping[str, Any]) -> list[Gap]:
    """The day's gaps the rescue is for: OPEN in the discover ledger and not waived."""
    return [g for g in day.get("recording_coverage", {}).get("gaps", []) if g.get("status") == "OPEN" and not g.get("waived_reason")]


def stream_ended(gap: Gap, windows: Sequence[StreamWindow], now: float, rules: Rules, *, force: bool = False) -> bool:
    """The stream the gap belongs to has ended and settled.  A window still open - the room is live - or no window evidence at all is not
    an ended stream: nothing is attempted while the stream may still be recording.  A person's request (`force`) skips the settling wait and
    the want of window evidence, never the live room."""
    if any(w.end is None for w in windows):
        return False
    if force:
        return True
    if not windows:
        return False
    start, end = _timestamp(gap["start"]), _timestamp(gap["end"])
    mine = [w for w in windows if w.start <= end and (w.end or 0) >= start]
    last = max((w.end or 0.0) for w in (mine or windows))
    return now - last >= rules.after_stream_minutes * 60


def _job_rows(day: Mapping[str, Any]) -> tuple[Rec, ...]:
    rows = []
    for row in [*day.get("reclaimed_segments", []), *day["segments"]]:
        torn = is_fragmented(row)
        record = row.get("continuity") or {}
        rows.append(Rec(row["name"], row["path"], bool(row.get("stub")), torn,
                        epoch(record["opened"]) if torn else None, epoch(record["closed"]) if torn else None,
                        None if torn else row.get("audio_duration_seconds")))
    return tuple(rows)


def build_job(*, date: str, room: str, day: Mapping[str, Any], gaps: Sequence[Gap], windows: Sequence[StreamWindow], config: HostConfig,
              rules: Rules, landing_dir: str, work_dir: str, attempt: int, now: float) -> Job:
    start, end = _timestamp(gaps[0]["start"]), _timestamp(gaps[-1]["end"])
    mine = [w for w in windows if w.start <= end and (w.end or 0) >= start]
    stream = (min((w.start for w in mine), default=None), max((w.end or 0.0 for w in mine), default=None) if mine else None)
    return Job(job_id=f"{date}-{int(now)}", date=date, room=room, landing_dir=landing_dir, work_dir=work_dir,
               targets=tuple((_timestamp(g["start"]), _timestamp(g["end"])) for g in gaps), stream=stream,
               min_gap_seconds=float(day["recording_coverage"]["min_gap_seconds"]), recordings=_job_rows(day), config=config,
               rules=rules, attempt=attempt)


def _entry(state: dict[str, Any], gap: Gap) -> dict[str, Any]:
    entry: dict[str, Any] = state["gaps"].setdefault(key_of(gap), {"attempts": 0, "state": None})
    return entry


def _tool(remote: Remote, verb: str, path: str, *, name: str, timeout: int = 120, extra: str = "") -> RemoteResult:
    """The host tool's verb on the media host; a host that cannot be reached is a failed call (rc 255), not a crashed round."""
    tail = f" {shlex.quote(extra)}" if extra else ""
    body = f"cd {shlex.quote(adapters.REMOTE_REPO)} && {remote_python(f'-m src.autoslice.manual_lane.replay_rescue {verb} {shlex.quote(path)}{tail}')}\n"
    try:
        return remote.run_script(name=name, body=body, timeout=timeout)
    except (OSError, RuntimeError, TimeoutExpired) as exc:
        return RemoteResult(255, "", f"{type(exc).__name__}: {str(exc)[:200]}")


def retry_at(rules: Rules, attempts: int, now: float) -> float:
    return now + 60 * rules.retry_minutes[min(max(attempts, 1), len(rules.retry_minutes)) - 1]


def _ingest(day_dir: Path, state: dict[str, Any], result: Mapping[str, Any], rules: Rules, now: float) -> None:
    """Take a finished attempt's result into the gaps' states and the day's `recording-continuity.json`.  What landed only grows: a later
    attempt that lands nothing new does not forget what an earlier one landed."""
    job = state["job"]
    replay = result["replay"]
    info = result.get("replay_info") or {}
    final = bool(result.get("final"))
    unready = replay in NOT_READY            # a tool or setting that is not there yet is not something the rescue tried and failed at
    for key in job["gaps"]:
        entry = state["gaps"][key]
        landed = sorted({*(entry.get("landed") or []), *result.get("landed", [])})
        if unready:
            entry.update(attempts=max(entry["attempts"] - 1, 0), missing=entry.get("missing", 0) + 1)
        entry.update(state=replay, outcome=result["outcome"], detail=result.get("detail", ""), finished_at=result.get("finished_at"),
                     kind=result.get("kind") or None, final=final,
                     looked_at=info.get("looked_at") or entry.get("looked_at"), bvid=info.get("bvid") or entry.get("bvid"),
                     title=info.get("title") or entry.get("title"), landed=landed,
                     refused=[r["reason"] for r in result.get("refused", [])][:5],
                     next_attempt_at=None if final else retry_at(rules, entry["missing"] if unready else entry["attempts"], now))
    if result.get("continuity"):
        _register_prefixes(day_dir, result["continuity"])
    state["job"] = None


def _failed(day_dir: Path, state: dict[str, Any], rules: Rules, now: float, kind: str, detail: str) -> None:
    _ingest(day_dir, state, {"job_id": state["job"]["job_id"], "outcome": FAILED, "replay": FAILED, "kind": kind, "detail": detail}, rules, now)


def _register_prefixes(day_dir: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    """Merge the measured continuous openings into the day's recording-continuity.json (an entry already there is kept unless the new
    measurement is longer); one file, the one discover's `reviewed_prefixes` reads."""
    path = day_dir / CONTINUITY_FILE
    have = {r["name"]: dict(r) for r in json.loads(path.read_text(encoding="utf-8"))} if path.exists() else {}
    for row in rows:
        old = have.get(row["name"])
        if old is None or float(row["continuous_seconds"]) > float(old["continuous_seconds"]):
            have[row["name"]] = {"name": row["name"], "continuous_seconds": float(row["continuous_seconds"]), "reason": row["reason"]}
    write_json(path, list(have.values()))


def _disabled(day: dict[str, Any], before: str) -> bool:
    """The rescue was on for this day's gaps once and is off now: the ledger's old states say so, instead of going on showing "进行中"."""
    rescue = day.get("replay_rescue")
    if rescue:
        for entry in rescue["gaps"].values():
            if entry.get("state") != DISABLED:
                entry.update(state=DISABLED, was=entry.get("state"))
    return json.dumps(day.get("replay_rescue"), sort_keys=True) != before


def advance(*, day_dir: Path, date: str, day: dict[str, Any], windows: Sequence[StreamWindow], remote: Remote, config: HostConfig | None,
            rules: Rules, room: str, landing_dir: str, work_dir: str, now: float,
            on_launch: Callable[[Job], None] | None = None, force: bool = False, task: Path | None = None) -> bool:
    """One round's step for a day.  Reads the running job's result, or starts a job for the OPEN gaps that are due.  Writes the day's
    state file and the ledger's `day["replay_rescue"]` summary.  Returns whether the summary changed.  No OPEN gap, a live room, a waived
    gap, or a profile that has not enabled the rescue: nothing happens (a rescue that was on and is off is only marked so in the ledger).
    One round at a time per day: a round that finds another on the same day leaves it to that one.  `force` is a person asking for this day
    (`discover --rescue-now`): the same path, with a new budget of attempts and no waiting for the stream to settle or the retry clock."""
    before = json.dumps(day.get("replay_rescue"), sort_keys=True)
    if config is None or not config.enabled:
        return _disabled(day, before)
    if not open_gaps(day) and not _job_running(day_dir):
        return False
    day_dir.mkdir(parents=True, exist_ok=True)
    with open(day_dir / LOCK_FILE, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return _advance_locked(day_dir=day_dir, date=date, day=day, windows=windows, remote=remote, config=config, rules=rules, room=room,
                               landing_dir=landing_dir, work_dir=work_dir, now=now, on_launch=on_launch, before=before, force=force, task=task)


def _job_running(day_dir: Path) -> bool:
    """A job this day launched has not been read yet.  Its landing is what closes the day's gaps (discover marks them FILLED on the next
    round), so by the time its result can be read there may be no OPEN gap left: the job is read all the same, or it stays RUNNING for ever
    and what it learned never reaches `recording-continuity.json`."""
    return (day_dir / STATE_FILE).exists() and load_state(day_dir)["job"] is not None


def _reopen_or_stop(entry: dict[str, Any], fp: str, rules: Rules) -> bool:
    """Whether this gap may be attempted: its inputs changed since the last launch (a new budget, no terminal state), or it is not terminal
    and not out of attempts.  A gap out of attempts is EXHAUSTED, and a person is told by the gap event."""
    if entry.get("input_fp") not in (None, fp):
        entry.update(attempts=0, final=False, input_fp=None, next_attempt_at=None)
    if entry.get("final"):
        return False
    if entry["attempts"] >= rules.max_attempts:
        entry.update(state=EXHAUSTED, next_attempt_at=None)          # the last attempt's own kind and detail stay as they are: read again every round
        return False
    return True


def _advance_locked(*, day_dir: Path, date: str, day: dict[str, Any], windows: Sequence[StreamWindow], remote: Remote, config: HostConfig,
                    rules: Rules, room: str, landing_dir: str, work_dir: str, now: float, on_launch: Callable[[Job], None] | None,
                    before: str, force: bool = False, task: Path | None = None) -> bool:
    gaps = open_gaps(day)
    state = load_state(day_dir)
    if not landing_dir:
        if state["job"] is not None:         # a job that was launched is read whatever the configuration says now
            _poll(remote, day_dir, state, rules, now)
        for gap in gaps:
            _entry(state, gap).update(state=NOT_CONFIGURED, outcome=NOT_CONFIGURED,
                                      detail="the profile has no recordings_direct_root: nowhere to land a rescued recording")
        write_json(day_dir / STATE_FILE, state)
        day["replay_rescue"] = {"gaps": {key_of(g): _summary(state["gaps"][key_of(g)]) for g in gaps}}
        return json.dumps(day["replay_rescue"], sort_keys=True) != before
    unchanged = json.dumps(state, sort_keys=True)
    if state["job"] is not None:
        _poll(remote, day_dir, state, rules, now)
    if state["job"] is None:
        fp = inputs_fp(day, config)
        if force:                   # a person asked: a new budget, whatever the last attempts ended in
            for gap in gaps:
                _entry(state, gap).update(attempts=0, missing=0, final=False, next_attempt_at=None, input_fp=None)
        due = [g for g in gaps if stream_ended(g, windows, now, rules, force=force) and _reopen_or_stop(_entry(state, g), fp, rules)
               and (state["gaps"][key_of(g)].get("next_attempt_at") or 0) <= now]
        if due:
            _launch(remote, day_dir, state, due, date=date, day=day, windows=windows, config=config, rules=rules, room=room,
                    landing_dir=landing_dir, work_dir=work_dir, now=now, on_launch=on_launch, fp=fp, task=task)
    if json.dumps(state, sort_keys=True) != unchanged:
        write_json(day_dir / STATE_FILE, state)
    # every gap of the day the rescue has said something about, whatever its status now: a gap discover has marked FILLED keeps its LANDED
    day["replay_rescue"] = {"gaps": {key_of(g): _summary(state["gaps"][key_of(g)]) for g in day.get("recording_coverage", {}).get("gaps", [])
                                     if key_of(g) in state["gaps"] and state["gaps"][key_of(g)].get("state")}}
    if not day["replay_rescue"]["gaps"]:
        day.pop("replay_rescue")
    return json.dumps(day.get("replay_rescue"), sort_keys=True) != before


def advance_days(days: Mapping[str, dict[str, Any]], *, day_dir: Callable[[str], Path], windows: Sequence[StreamWindow], remote: Remote,
                 config: HostConfig | None, rules: Rules, room: str, landing_dir: Callable[[str], str], work_dir: Callable[[str], str],
                 now: float, force: Collection[str] = (), task: Path | None = None) -> tuple[bool, list[dict[str, str]]]:
    """`advance` for every day of the ledger that has an OPEN gap, an earlier rescue summary, or a job that has not been read.  A day is the unit of isolation: a day whose
    rescue raises is one failure (its traceback in `replay-rescue-error.txt` in the day's directory, mode 0600) and the other days and the
    round go on - the rescue never stops the clip-making.  `force`: the dates a person asked for (`discover --rescue-now --date D`), the one
    manual trigger: this same function, with the same config.  Returns (whether a ledger day changed, the failures)."""
    changed, failures = False, []
    for date, day in days.items():
        if not (open_gaps(day) or day.get("replay_rescue") or _job_running(day_dir(date))):
            continue
        try:
            changed |= advance(day_dir=day_dir(date), date=date, day=day, windows=windows, remote=remote, config=config, rules=rules, room=room,
                               landing_dir=landing_dir(date), work_dir=work_dir(date), now=now, force=date in force, task=task)
        except Exception as exc:  # noqa: BLE001 - the per-day boundary
            log = day_dir(date) / "replay-rescue-error.txt"
            _keep_words(log, traceback.format_exc())
            failures.append({"date": date, "segment": "", "code": "REPLAY_RESCUE_DAY_FAILED",
                             "detail": f"{type(exc).__name__} (traceback in {log.name} in the day's directory)"})
    return changed, failures


def _clean(remote: Remote, job: Mapping[str, Any]) -> None:
    """A job given up without a result left its media behind: the host tool removes them (it refuses while the job's process holds the
    directory).  Best effort - a host that cannot be reached is asked again by nothing, but the next attempt's own settle clears them."""
    _tool(remote, "clean", job["work_dir"], name=f"rescue-clean-{job['job_id']}")


def _poll(remote: Remote, day_dir: Path, state: dict[str, Any], rules: Rules, now: float) -> None:
    job = state["job"]
    done = _tool(remote, "status", job["work_dir"], name=f"rescue-status-{job['job_id']}", extra=job["job_id"])
    try:
        seen = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        seen = None                                   # the host could not be asked: the job stays, the next round asks again - for a while
    result = seen.get("result") if seen else None
    if result and result.get("job_id") == job["job_id"]:
        _ingest(day_dir, state, result, rules, now)
    elif now - job["launched_at"] > rules.max_running_hours * 3600:
        _failed(day_dir, state, rules, now, "TIMED_OUT",
                f"the rescue gave no result within {rules.max_running_hours:g} hours" + ("" if seen else " (and the host could not be asked)"))
        _clean(remote, job)
    elif seen and not seen.get("running") and now - job["launched_at"] > LAUNCH_GRACE_S:
        last = " | ".join(seen.get("log_tail") or [])          # the process's own log (the downloader's words are not in it): why it ended
        _failed(day_dir, state, rules, now, "PROCESS_VANISHED",
                "the rescue process ended without a result" + (f"; the end of its log: {last}" if last else "; its log is empty"))
        _clean(remote, job)


def _launch(remote: Remote, day_dir: Path, state: dict[str, Any], due: Sequence[Gap], *, date: str, day: Mapping[str, Any],
            windows: Sequence[StreamWindow], config: HostConfig, rules: Rules, room: str, landing_dir: str, work_dir: str, now: float,
            on_launch: Callable[[Job], None] | None, fp: str, task: Path | None = None) -> None:
    attempt = 1 + max(_entry(state, g)["attempts"] for g in due)
    job = build_job(date=date, room=room, day=day, gaps=due, windows=windows, config=config, rules=rules, landing_dir=landing_dir,
                    work_dir=work_dir, attempt=attempt, now=now)
    staged = False
    if task is not None:         # the discover ledger says where each recording lies and how big it was; with none, only this machine's copies are read
        try:
            handed = stage_sources(remote, task, job)
        except SourcesUnavailable as exc:
            _not_started(day_dir, state, due, fp, rules, now, exc)
            return
        staged, job = handed is not job, handed
    local = day_dir / "replay-rescue-job.json"
    write_json(local, job.document())
    try:
        remote.put(local, f"{work_dir}/job.json")
        started = _tool(remote, "launch", f"{work_dir}/job.json", name=f"rescue-launch-{job.job_id}")
    except (OSError, RuntimeError) as exc:
        started = RemoteResult(255, "", f"{type(exc).__name__}: {str(exc)[:200]}")
    if started.rc != 0:
        if staged:
            _clean(remote, {"work_dir": work_dir, "job_id": job.job_id})
        _not_started(day_dir, state, due, fp, rules, now, SourcesUnavailable(
            FAILED, "LAUNCH_FAILED", f"the rescue could not be started: rc={started.rc} (the host's words are in replay-rescue-launch.log beside the state file)",
            final=False, words=started.stderr))
        return
    state["job"] = {"job_id": job.job_id, "launched_at": now, "work_dir": work_dir, "gaps": [key_of(g) for g in due]}
    for gap in due:
        entry = _entry(state, gap)
        entry.update(attempts=entry["attempts"] + 1, state=RUNNING, last_attempt_at=now, next_attempt_at=None, input_fp=fp)
    if on_launch is not None:
        on_launch(job)


def _not_started(day_dir: Path, state: dict[str, Any], due: Sequence[Gap], fp: str, rules: Rules, now: float, why: SourcesUnavailable) -> None:
    """No job was handed over: not an attempt.  A wait (the tool could not be started, 115 cannot be read, no room on the disk) is tried again on the
    schedule; what the same inputs would repeat (a recording in neither place) is final, until the inputs change."""
    if why.words:
        _keep_words(day_dir / "replay-rescue-launch.log", why.words)
    for gap in due:
        entry = _entry(state, gap)
        if why.final:
            entry.update(state=why.state, outcome=why.state, kind=why.kind, final=True, input_fp=fp, next_attempt_at=None, detail=why.detail,
                         refused=[why.detail])
        else:
            entry.update(missing=entry.get("missing", 0) + 1, state=why.state, outcome=FAILED, kind=why.kind, final=False, input_fp=fp,
                         next_attempt_at=retry_at(rules, entry.get("missing", 0), now), detail=why.detail)


def _keep_words(path: Path, text: str) -> None:
    """What a tool said, kept in a file (mode 0600) beside the state, never in the state, the ledger or an event."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def _summary(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if v not in (None, [], "") and k != "input_fp"}


def describe(summary: Mapping[str, Any] | None) -> str:
    """The sentence the gap event's 「官方回放」 field carries: the true state of the rescue for that gap."""
    if not summary:
        return "还没有交给自动补救（等下一轮盘点；下播未满等待时间时不动手）"
    state, detail = summary.get("state"), summary.get("detail") or ""
    n, bvid = summary.get("attempts", 0), summary.get("bvid")
    when = lambda key: iso(summary[key]) if isinstance(summary.get(key), (int, float)) else "待定"
    landed = "、".join(summary.get("landed", []))
    stop = "不再自动重试，等人看（输入变了才重开）" if summary.get("final") else f"{when('next_attempt_at')} 重试"
    if state == DISABLED:
        return f"自动补救已停用（频道档案的 replay_rescue.enabled 关了；停用前的状态：{summary.get('was') or '无'}）"
    if state == "RUNNING":
        return f"自动补救进行中（第 {n} 次，{when('last_attempt_at')} 起）"
    if state == EXHAUSTED:
        return f"自动补救试了 {n} 次，停下了；最后一次：{summary.get('kind') or ''} {detail}（不再自动重试；输入变了才重开，或人处理）"
    if state == REFUSED and summary.get("kind") == SOURCE_MISSING:
        return f"补救要读的录像本机和 115 都没有：{detail}（不再自动重试，等人看；输入变了或手动触发才重开）"
    if state == WAITING_SPACE:
        return f"补救在等空间，没有用掉次数：{detail}（{when('next_attempt_at')} 再试）"
    if state == FAILED and summary.get("kind") == SOURCE_UNREADABLE:
        return f"补救暂时读不到 115 上的录像，没有用掉次数：{detail}（{when('next_attempt_at')} 再试）"
    if state == PROGRAM_ERROR:
        return f"自动补救自己出了程序错误，不会重试：{detail}"
    if state == NOT_PUBLISHED:
        return f"官方回放还没发布（{summary.get('looked_at', '？')} 查过，第 {n} 次；{when('next_attempt_at')} 再查）"
    if state == REPLAY_TOO_SHORT:
        return f"该场回放已发布但不够长，盖不到缺口末端：{detail}（第 {n} 次；{when('next_attempt_at')} 再查）"
    if state == TITLE_UNRECOGNIZED:
        return f"系列里有开播以来的新投稿，但标题或编号读不懂，没法判断是不是该场回放：{detail}（第 {n} 次；{when('next_attempt_at')} 再查；需要人看标题格式）"
    if state == LISTING_INCOMPLETE:
        return f"回放系列翻页没翻到开播之前，不能说没发布：{detail}（第 {n} 次；{when('next_attempt_at')} 再查）"
    if state == FOUND:
        return f"找到官方回放 {bvid}，还没下完（第 {n} 次）：{detail}"
    if state == DOWNLOADER_MISSING:
        return f"找到官方回放 {bvid}，但补不了：{detail}（需要行政装下载器；{when('next_attempt_at')} 再试）"
    if state == DOWNLOADED:
        return f"官方回放 {bvid} 已下载，还没落地（第 {n} 次）：{detail}（{stop}）"
    if state == LANDED:
        return f"已落地：官方回放 {bvid or '或别处录像'}，{len(summary.get('landed', []))} 件（{landed}）"
    if state == MERGED:
        return f"已用别处录像拼上，不需要官方回放（{landed}）"
    if state == NOTHING_OPEN:
        return f"这一轮没有要补的缺口，什么都没落地：{detail}"
    if state == PARTIAL:
        return f"官方回放 {bvid} 部分落地（{landed}），其余被拒收：{'；'.join(summary.get('refused', []))[:300]}（{stop}）"
    if state == REFUSED:
        return f"官方回放 {bvid or ''} 被拒收，什么都没落地：{detail}（{stop}）"
    if state == NOT_CONFIGURED:
        return f"自动补救没法做：{detail}"
    return f"自动补救失败（第 {n} 次）：{detail}（{when('next_attempt_at')} 重试）"


def replay_text(day: Mapping[str, Any] | None, gap: Gap) -> str:
    """The event field for `gap` of a ledger day (None or a day without rescue summaries: the rescue is off for this profile)."""
    rescue = (day or {}).get("replay_rescue")
    if rescue is None:
        return DISABLED_TEXT
    return describe(rescue["gaps"].get(key_of(gap)))



def replay_key(day: Mapping[str, Any] | None, gap: Gap) -> str:
    """What changes when the rescue's state for `gap` really changes (its state word, replay, outcome, what landed), not when only a
    retry's clock times do: gap_alert posts a changed key at once and the same key only as the periodic reminder."""
    rescue = (day or {}).get("replay_rescue")
    entry = {} if rescue is None else rescue["gaps"].get(key_of(gap)) or {}
    return ("|".join(str(entry.get(k) or "") for k in ("state", "bvid", "outcome", "kind"))
            + f"|{len(entry.get('landed') or [])}|{len(entry.get('refused') or [])}|{int(bool(entry.get('final')))}")
