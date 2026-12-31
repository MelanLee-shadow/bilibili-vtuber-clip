"""`auto`: one unattended round (what the media host's timer runs).

1. `discover` over the days that are recorded and not yet done.
2. Every clip of the task that is not finished is run on (`run` resumes by products: a finished step is not made again).
   Finished means its last step is DONE - the upload when the round uploads, else the review.
   A reviewed clip someone kept back (`<clip>/upload/HOLD`) is left to them.
   A reviewed clip that is not online and was named from the day's list of who is in the call is run on too when that
   list has gained people since (`lagging`, collab_guests.behind): it is redone for them before anything sends it
   (with publishing paused, six reviewed clips of the day were finished for the round and never caught up).
3. A clip that stopped at the same step for the same reason `STUCK_AFTER` rounds in a row is left alone and listed: someone
   has to look, and running it again would only spend the same calls - until another version is deployed: it may hold the
   fix, so the clip is run once more, and left alone again at once if it stops the same way there
   (1084420 sat stuck after its step-8 fix went live).  A clip waiting for the platform (the upload still
   going live, the day's quota) did not fail: it is polled every round.  Neither did a clip whose step stopped because
   the model gave no answer (the account's quota or balance, the route, an outage) or something else outside the clip
   was in the way (a redeploy under the round, a recogniser's rate limit; `provider_failed`): the next round
   asks again, however long the provider is away, and the round's report lists it under `waiting_provider`.

A clip whose boundary step is not done and whose stretch lies within the boundary's reach of an OPEN recording gap of its day
(`discover_coverage.gap_touching`) is not run: it waits, its stop reason names the gap (`RECORDING_GAP_OPEN start–end`), it is
listed under `waiting_gap`, and when the gap's state changes (filled, waived, narrowed away) it is run again with its stuck count
cleared.  A day's seats are refilled when a clip gave one back during the round, before the round reclaims anything
(`discover.seats_to_refill`).

Publishing unattended has one switch on the media host, the one the old publication queue obeys (90-publish.md):
`<autoslice base>/PUBLISH_PAUSED`.  While it is there - or when the host cannot be asked - a round that was started with
the upload makes unreleased clips up to the sealed package.  A person's first-publication `run --upload` records a human
release and the verified manifest's SHA-256 in `upload_state.json`; an unattended run never writes or changes that release.
While paused, a released first publication waiting for quota, live verification or the upload lock is continued each round,
unless held or superseded.  Before sending, its manifest must still match the release; otherwise it stops at
`UPLOAD_RELEASE_STALE` until a person reviews it and runs `run --upload` again.  This stop is not a platform wait.
With the switch open the normal automatic upload path is unchanged; a person's run does not consult the switch.

4. At most one song attempt (song_day.py): the day's song is made up to a prepared package for review, never uploaded here.

5. The media of clips that are online is reclaimed (`reclaim`; lane_rules `auto`), and so are a day's recordings once
   its clips are all online, kept back or given up and 115 has the recordings (`reclaim_recordings`; the only place a recording goes).  Online is the registry's verified
   publication row (`title_history.lane_published`, also runtime_gc's), not the clip's own online.json.  A finished day's discovery
   media go once every clip of the day is online (`reclaim_discover`).
   `python -m src.autoslice.manual_lane.auto_run --dry-run --task-dir <task>` lists, read-only, what the next round would delete (`reclaim_dry_run`).

The ledger `<task>/auto/ledger.json` keeps, per clip, how often it was run and where it last stopped.  Two rounds never run
at once (the second leaves at once; the timer's next tick takes over).
"""

from __future__ import annotations

import argparse
import fcntl
import copy
import json
import os
import shlex
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict

from . import discover_coverage, suspend
from .adapters import Remote, RemoteResult, root_script
from .discover_media import RECLAIM_SCRIPT, RECORDING_SUFFIXES, DiscoverError, DryRemote as _DryRemote, write_json
from .gates import BOUNDARY_SHORT_QUEUED, CLIP_MIN_SECONDS, TRIM_SHORT_QUEUED
from .lane_rules import rules
from .layout import TOPOLOGY_FILE, layout
from .state import CLIP_RUN_LOCK_BUSY, ClipState, StateError, inspect_clip_run_lock, utc_now
from .step10_check import HOLD_FILE
from .step10_route import FIRST
from .step10_run import (
    RELEASE_STALE,
    RECHECK_INCOMPLETE,
    SCHEMA as UPLOAD_SCHEMA,
    STATE_FILE as UPLOAD_STATE_FILE,
    WAITING_LIVE,
    WAITING_LOCK,
    WAITING_QUOTA,
    human_release,
)
from .title_history import published_clips
from . import terminal, undecidable as undecidable_module
from .terminal import stopped_at

LEDGER_SCHEMA = "manual-lane.auto-ledger.v1"
STUCK_AFTER = 3
WAITING = (WAITING_LIVE, WAITING_QUOTA, WAITING_LOCK)
CONTINUABLE = (*WAITING, RECHECK_INCOMPLETE)
BUSY = "ANOTHER_ROUND_RUNNING"
PAUSE_MARKER = "PUBLISH_PAUSED"
REPO_ROOT = Path(__file__).resolve().parents[3]
BOUNDARY_REACH_S = CLIP_MIN_SECONDS      # how far beyond a story the boundary step is shown lines (step_cut._extend_shown)


def _stuck_after(reason: str) -> int:
    return 4 if reason == RECHECK_INCOMPLETE else STUCK_AFTER


def publication_paused(remote: Remote, base: str, *, repo_root: Path | None = None) -> bool:
    """Whether unattended publishing is paused by the repo's shipped marker or the host's emergency switch.  An answer
    that is not a plain OPEN counts as set: an unattended round never publishes on a guess."""
    if ((repo_root or REPO_ROOT) / PAUSE_MARKER).exists():
        return True
    result = remote.run_script(name="auto-publish-switch", timeout=120,
                               body=f"if [ -e {shlex.quote(base)}/{PAUSE_MARKER} ]; then echo PUBLISH_PAUSED; else echo PUBLISH_OPEN; fi\n")
    return result.rc != 0 or result.stdout.strip() != "PUBLISH_OPEN"


def deployed_version() -> str:
    """The commit the runtime was deployed from (deploy writes `<repo>/DEPLOYED_COMMIT`); "" outside a deployed tree."""
    path = REPO_ROOT / "DEPLOYED_COMMIT"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def ledger_path(task: Path) -> Path:
    return task / "auto" / "ledger.json"


def _load(task: Path) -> dict[str, Any]:
    path = ledger_path(task)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"schema": LEDGER_SCHEMA, "clips": {}}


# what a stopped step's note says when the stop is the surroundings' and not the clip's: the code was redeployed under
# the running round (the tools refuse to mix two versions), a free recogniser turned the request away for its rate or
# is down for every clip (free_asr_paced: its failed answers in a row)
OUTSIDE_STOPS = ("RUNTIME_VERSION_CHANGED_WITHIN_TASK", "RATE_LIMITED", "PROVIDER_DOWN", "AUDIO_WITNESS_UNAVAILABLE")      # the last: step 8, bcut gave no witness


def provider_failed(state: ClipState, step: str) -> bool:
    """Whether the stopped step failed on something outside the clip, which the next round may find gone: a model call
    that came back without an answer after its tries (step_io._ask_cpa; with several runs of a step at once the failed
    call need not be the last one recorded), or one of OUTSIDE_STOPS in the step's note (the first
    unattended round: a redeploy and a recogniser's rate limit each stopped a clip).  A failed call the step went on
    without (`tolerated`, step_io.ask_json) is not why it stopped, and neither is one the model answered every time outside
    the caller's contract when the caller says so (`outside_contract`, step_cut: the boundary): that stop is the clip's and
    is counted by STUCK_AFTER like any other, not asked again for ever."""
    if step in suspend.suspended_steps(state):     # waiting for a model channel (suspend.py); after a live day an ordinary stop
        return not suspend.expired(state, step)
    record = state.step(step)
    return (any(call.get("rc") not in (0, None) and not call.get("tolerated") and not call.get("outside_contract")
                for call in record.get("cpa") or [])
            or any(mark in str(record.get("note") or "") for mark in OUTSIDE_STOPS))


def finished(state: ClipState, clip_dir: Path, *, upload: bool) -> bool:
    """Nothing more for a round to do with the clip: its last step is DONE (the upload when the round uploads, else the review),
    or it ended in an answer (`terminal.ends`: superseded, 「定不下」, 判定不做)."""
    return terminal.ends(state, clip_dir) is not None or state.step("upload" if upload else "review").get("status") == "DONE"


GAP_WAIT = "RECORDING_GAP_OPEN"


def open_gaps(task: Path) -> dict[str, list[discover_coverage.Gap]]:
    """The OPEN recording gaps of every day of the discover ledger, by date."""
    from .discover import load_ledger

    found = {date: [g for g in day.get("recording_coverage", {}).get("gaps", []) if g.get("status") == "OPEN"]
             for date, day in load_ledger(task)["days"].items()}
    return {date: gaps for date, gaps in found.items() if gaps}


def waiting_for_gap(state: ClipState, gaps: dict[str, list[discover_coverage.Gap]]) -> str | None:
    """The OPEN gap (`discover_coverage.gap_label`) the clip's boundary step needs a stretch of, or None: its boundary is done,
    or no OPEN gap of its day lies within the boundary's reach of its stretch."""
    clip = state.data["clip"]
    if state.step("boundary").get("status") == "DONE" or not (day_gaps := gaps.get(str(clip.get("recording_date")))):
        return None
    if clip.get("start_ms") is None or clip.get("end_ms") is None or not clip.get("source_name"):
        return None
    gap = discover_coverage.gap_touching(day_gaps, str(clip["source_name"]), int(clip["start_ms"]), int(clip["end_ms"]),
                                         BOUNDARY_REACH_S)
    return None if gap is None else discover_coverage.gap_label(gap)


def end_gap_waits(task: Path, ledger: dict[str, Any], gaps: dict[str, list[discover_coverage.Gap]]) -> None:
    """Before the round chooses: a clip that waited on a gap (`waiting_gap` in the auto ledger) and no longer does - the gap was
    filled, waived or narrowed away - loses the record and its stuck count, and is run again from a clean count."""
    ended = [cid for cid, entry in ledger["clips"].items() if "waiting_gap" in entry
             and ((path := task / "state" / f"{cid}.json").is_file() and waiting_for_gap(ClipState.load(path), gaps) is None)]
    for cid in ended:
        del ledger["clips"][cid]["waiting_gap"]
        ledger["clips"][cid].pop("stopped", None)
    if ended:
        write_json(ledger_path(task), ledger)


def note_gap_waits(task: Path, ledger: dict[str, Any], waiting: dict[str, str]) -> None:
    """After the round chose: record in the auto ledger which clips wait on which OPEN gap (`waiting_gap`)."""
    changed = False
    for cid, label in waiting.items():
        entry = ledger["clips"].setdefault(cid, {"runs": 0})
        if (entry.get("waiting_gap") or {}).get("gap") != label:
            entry["waiting_gap"] = {"reason": GAP_WAIT, "gap": label, "since": utc_now()}
            changed = True
    if changed:
        write_json(ledger_path(task), ledger)


def pending(task: Path, ledger: dict[str, Any], *, upload: bool, version: str | None = None,
            lagging: Callable[[list[str]], list[str]] | None = None, gaps: dict[str, list[discover_coverage.Gap]] | None = None,
            waiting: dict[str, str] | None = None) -> tuple[list[str], list[dict[str, Any]]]:
    """(the clips to run this round, the clips left alone as stuck under this deployed `version`).  `lagging` is given
    the finished clips that are not online and whose session was named from the day's record of who is in the call,
    and returns those whose session now lacks one of the day's guests: they are run too.  A clip that needs a stretch inside
    one of the OPEN `gaps` (by date) is not run, and `waiting` (when given) gets its cid and the gap."""
    version = deployed_version() if version is None else version
    run, stuck, reviewed = [], [], []
    for path in sorted((task / "state").glob("*.json")):
        state = ClipState.load(path)
        cid = state.data["clip"]["cid"]
        if terminal.ends(state, task / "clips" / cid) is not None:
            continue                                  # an answer, not unfinished and not stuck (terminal.py): superseded, 「定不下」, or judged not to be made (他人已切)
        if terminal.held(task / "clips" / cid):
            continue                                  # kept back by someone: not run on (clips held mid-way kept using models)
        if state.step("review").get("status") == "DONE" and (state.data.get("review") or {}).get("story_or_compilation_intact") is False:
            continue                                  # step 9 structural hold (P3.4): do not push into step 10 or release recordings
        if stopped_at(state) in (("boundary", BOUNDARY_SHORT_QUEUED), ("burn", TRIM_SHORT_QUEUED)):
            continue                                  # a short clip waits in the compilation queue (short_queue), not stuck
        if suspend.waiting_until(state) is not None:
            continue                                  # a step waits for a model channel until its not_before (suspend.py): the others go on
        if gaps and (gap := waiting_for_gap(state, gaps)) is not None:
            if waiting is not None:
                waiting[cid] = gap                    # the stretch it needs is not recorded: it waits for the gap, it does not spin
            continue
        if finished(state, task / "clips" / cid, upload=upload):
            if (stopped_at(state) != ("upload", RELEASE_STALE) and state.step("upload").get("status") != "DONE"
                    and state.data["session"].get("guest_evidence") is not None):
                reviewed.append(cid)
            continue
        seen = ledger["clips"].get(cid, {}).get("stopped")
        if (seen and seen["times"] >= _stuck_after(seen["reason"]) and stopped_at(state) == (seen["step"], seen["reason"])
                and seen.get("version", "") == version):
            stuck.append({"cid": cid, **seen})
        else:
            run.append(cid)
    return run + (lagging(reviewed) if lagging is not None and reviewed else []), stuck


def released_for_continuation(task: Path, state: ClipState, *, unreadable: list[str] | None = None) -> bool:
    """A paused round may continue a human-released first publication at a continuable stop."""
    cid = state.data["clip"]["cid"]
    if (state.data["clip"].get("status") == "SUPERSEDED" or (task / "clips" / cid / HOLD_FILE).is_file()
            or stopped_at(state) not in (("upload", reason) for reason in CONTINUABLE)):
        return False
    path = task / "clips" / cid / "upload" / UPLOAD_STATE_FILE
    try:
        upload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if unreadable is not None:
            unreadable.append(cid)
        return False
    return (isinstance(upload, dict) and upload.get("schema") == UPLOAD_SCHEMA
            and isinstance(upload.get("route"), dict) and upload["route"].get("kind") == FIRST
            and human_release(upload) is not None)


def released_pending(task: Path, *, unreadable: list[str] | None = None) -> list[str]:
    return [state.data["clip"]["cid"] for state in _states(task).values()
            if released_for_continuation(task, state, unreadable=unreadable)]


def _recheck_progress(task: Path, cid: str) -> tuple[int, int]:
    """(candidates, parts) the clip's pre-upload comparison has finished so far, as its upload state records them."""
    try:
        recheck = json.loads((task / "clips" / cid / "upload" / UPLOAD_STATE_FILE).read_text(encoding="utf-8")).get("recheck") or {}
        return int(recheck.get("completed_count", 0)), int(recheck.get("completed_parts", 0))
    except (OSError, ValueError, AttributeError) as exc:
        raise RuntimeError(f"{cid}: upload state unreadable while counting recheck progress") from exc


def _record(task: Path, ledger: dict[str, Any], cids: Sequence[str]) -> list[str]:
    """Note where each clip of the round stopped; returns the clips that wait for the model provider."""
    waiting = []
    for cid in cids:
        state = ClipState.load(task / "state" / f"{cid}.json")
        entry = ledger["clips"].setdefault(cid, {"runs": 0})
        entry["runs"] += 1
        entry["last_run"] = utc_now()
        stop = stopped_at(state)
        if stop is not None and stop[1] not in (*WAITING, RELEASE_STALE, RECHECK_INCOMPLETE) and provider_failed(state, stop[0]):
            waiting.append(cid)
        if stop is None or stop[1] in WAITING or cid in waiting:
            entry.pop("stopped", None)
        else:
            seen = entry.get("stopped") or {}
            same_stop = (seen.get("step"), seen.get("reason")) == stop
            same = same_stop and seen.get("version", "") == deployed_version()
            # A clip stuck under the last version is run once on a new one (it may hold the fix); stopping there the
            # same way means it did not, so it is stuck again at once instead of spending STUCK_AFTER more rounds
            # (1533990, covered by another uploader's clip, ran 33 times - three after every deploy).
            retried = same_stop and not same and seen.get("times", 0) >= _stuck_after(stop[1])
            entry["stopped"] = {"step": stop[0], "reason": stop[1],
                                "times": seen["times"] + 1 if same else _stuck_after(stop[1]) if retried else 1,
                                "version": deployed_version()}
            if stop[1] == RECHECK_INCOMPLETE:
                # Rounds count only while the comparison does not advance: more candidates or parts compared starts the count again.
                progress = _recheck_progress(task, cid)
                entry["stopped"]["progress"] = progress
                if same and progress > tuple(seen.get("progress") or (0, 0)):
                    entry["stopped"]["times"] = 1
    write_json(ledger_path(task), ledger)
    return waiting


MEDIA = ("mp4", "mkv", "flv", "wav", "mp3", "m4a")


def _media_files(directory: Path, least: int) -> list[Path]:
    """The video and audio files of `least` bytes or more under a local directory (the criterion of `_delete_media`)."""
    return [path for path in (sorted(directory.rglob("*")) if directory.is_dir() else ())
            if path.is_file() and not path.is_symlink() and path.suffix.lstrip(".").lower() in MEDIA and path.stat().st_size >= least]


def _delete_media(directory: Path, least: int) -> int:
    """Delete `_media_files`; returns how many."""
    files = _media_files(directory, least)
    for path in files:
        path.unlink()
    return len(files)


def _listed(paths: Sequence[str | Path]) -> list[dict[str, Any]]:
    """What a dry run says of files it would delete: path and size."""
    return [{"path": str(path), "bytes": Path(path).stat().st_size} for path in paths]


def _media_find(directory: str, least: int) -> str:
    """The `find` of the video and audio files of `least` bytes or more under a host directory (shell-quoted): the one criterion
    every reclaim here deletes by."""
    names = " -o ".join(f"-iname '*.{ext}'" for ext in MEDIA)
    return f"find {directory} -type f \\( {names} \\) -size +{least - 1}c"


def _states(task: Path) -> dict[str, ClipState]:
    return {p.stem: ClipState.load(p) for p in sorted((task / "state").glob("*.json"))} if (task / "state").is_dir() else {}


class RegistryUnread(Exception):
    """The publication registry could not be read: nothing is known to be published, so nothing is reclaimed (the round says so)."""


def _published(remote: Remote, states: dict[str, ClipState]) -> dict[str, Any]:
    try:
        return published_clips(remote, states)
    except (OSError, ValueError, RuntimeError) as exc:
        raise RegistryUnread(f"{type(exc).__name__}: {exc}") from exc


def recordings_released(task: Path, days: dict[str, Any], states: dict[str, ClipState], published: dict[str, Any], *, now: float) -> list[str]:
    """The one rule for when a recorded day may go: discovery finished it and every clip cut from it is done with (`terminal.day_done`;
    a held clip released later reads the recording from 115) or given up (`terminal.abandoned`).  Nothing else deletes one by its age."""
    return terminal.released_days(days, terminal.waiting_clips(task, states, published, now=now))


def reclaim_recordings(task: Path, ledger: dict[str, Any], remote: Remote, *, dry_run: bool = False, now: float | None = None) -> list[dict[str, Any]]:
    """the channel's request.  For each day the lane is done with
    (`recordings_released`, the one place that says so), the lane's copy of each of the day's videos (its ledger segments, a broadcast day's own files:
    `discover_media.broadcast_days`, U429; not its calendar directory, which may hold the small hours of the day before) is
    deleted when 115 has a file of the same name and size (the archive, layout `archive_room_dir`) and the recorder's spool
    no longer holds it (the spool mover lets go of a segment only after 115 and 123 both reported it finished).  A day is noted in the
    ledger once nothing large of it is left.  Then a day directory all of whose days are released is cleared of what is left (chat files,
    provenance: each only where 115 has the same name and size; `discover_media.sweep_direct`), and directories still here after
    `kept_day_report_days`, if they hold `media_min_bytes`, are listed with why (`KEPT_OLD_DAY`) every round.  `dry_run` goes the same way without the `rm` (what it would
    delete is what it says `DELETED`/`SWEPT`), marks and writes nothing."""
    from .discover import load_ledger as discover_ledger
    from .discover import mark_recordings_reclaimed
    from .discover_media import COPY_SUFFIX, RECEIPT_SUFFIX, REPLAY_SUFFIX, archive_dir, archive_probe, direct_room, file_size, sweep_direct

    room = direct_room()
    if room is None:
        return []
    spool = f"{json.loads(TOPOLOGY_FILE.read_text(encoding='utf-8'))['spool_root']}/{layout().room_id}"
    least = int(rules("auto")["media_min_bytes"])
    now = time.time() if now is None else now
    reclaimed = ledger.get("recordings_reclaimed", {}) if dry_run else ledger.setdefault("recordings_reclaimed", {})
    done = []
    days = discover_ledger(task)["days"]
    states = _states(task)
    waiting = terminal.waiting_clips(task, states, _published(remote, states), now=now)
    due = terminal.released_days(days, waiting)
    for date in due:
        if date in reclaimed and days[date].get("recordings_reclaimed"):
            continue
        try:
            if not dry_run:
                mark_recordings_reclaimed(task, date)
        except StateError as exc:                    # a discover is running, or the day reopened: next round
            done.append({"date": date, "what": "recordings", "status": "DEFERRED", "detail": str(exc)})
            continue
        own = [PurePosixPath(str(s["path"])) for s in days[date].get("segments", [])
               if str(s.get("path", "")).startswith(room + "/") and str(s["path"]).endswith(RECORDING_SUFFIXES)]
        remove = "" if dry_run else 'rm -f "$f" && '
        # a rescued recording (a provenance file beside it) has no spool copy whose going says the mover is done with it: the mover's receipt does
        released = (f'{{ [ ! -e "${{f%.*}}{REPLAY_SUFFIX}" ] && [ ! -e "${{f%.*}}{COPY_SUFFIX}" ] || [ -e "${{f%.*}}{RECEIPT_SUFFIX}" ]; }}')
        local_size, archive_size = file_size('"$f"'), file_size('"$a"', timeout=120)
        checks = "".join(
            f"f={shlex.quote(str(path))}; a={shlex.quote(archive_dir(path.parent.name) + '/' + path.name)}; "
            f"h={shlex.quote(f'{spool}/{path.parent.name}/{path.name}')}; "
            f'if [ -f "$f" ]; then n=$(basename "$f"); s=$({local_size}); '
            f'as=$({archive_size} 2>/dev/null || echo MISSING); '
            f'if [ ! -e "$h" ] && [ "$as" = "$s" ] && [ -z "$(fuser -f "$f" 2>/dev/null)" ] && {released}; then {remove}echo DELETED $n $s $f; '
            f"else echo KEPT $n $s $as; [ \"$s\" -ge {least} ] && left=1; fi; fi; " for path in own)
        command = f"left=0; {checks}[ $left = 0 ] && echo RECLAIM_DONE; echo RECLAIM_OK"
        result = _as_root(remote, f"{RECLAIM_SCRIPT}recordings-{date}", archive_probe(archive_dir(date)) + command, 1800)
        lines = result.stdout.splitlines()
        if result.rc != 0 or not {"RECLAIM_OK", "RECLAIM_DONE"} & set(lines):
            done.append({"date": date, "what": "recordings", "status": "FAILED", "detail": (result.stdout + result.stderr)[-300:]})
            continue
        entry = {"date": date, "what": "recordings", "deleted": [line.split()[1] for line in lines if line.startswith("DELETED ")],
                 "kept": [line.split(maxsplit=1)[1] for line in lines if line.startswith("KEPT ")]}
        if dry_run:
            done.append({**entry, "files": _listed([line.split(maxsplit=3)[3] for line in lines if line.startswith("DELETED ")])})
            continue
        if "RECLAIM_DONE" in lines:
            reclaimed[date] = {"at": utc_now(), "deleted": entry["deleted"]}
        if entry["deleted"] or "RECLAIM_DONE" in lines:
            done.append(entry)
    name = f"{RECLAIM_SCRIPT}recordings-leftovers"
    done += sweep_direct(lambda cmd, root: _as_root(remote, name, cmd, 1800) if root else remote.run_script(name=name, body=cmd, timeout=1800),
                         days, due, waiting, spool=spool, now=now, dry_run=dry_run)
    if done and not dry_run:
        write_json(ledger_path(task), ledger)
    return done


def reclaim_discover(task: Path, ledger: dict[str, Any], remote: Remote, *, dry_run: bool = False, now: float | None = None) -> list[dict[str, Any]]:
    """Whoever makes media reclaims it when it is done (admin ; `<work>/<date>/discover` grew about 1.28 GiB in 14 days and
    nothing reclaimed it).  Once discovery finished a day (`discover.FINISHED`) and the day is done with every clip cut from it
    (`terminal.day_done`, the one definition `recordings_released` uses too: published, over in an answer, or kept back) the day's discovery media
    go by `reclaim`'s own criterion; text, subtitles and records stay.  A day also goes when its clips that are not done are all
    `terminal.abandoned` (no write for `stale_days`, rebuildable from the recording by interval) and the host finds every
    recording of the day on 115.  A day with a clip still on the way, a clip holding its run lock, or anything written under its discover
    directory in the last 24 hours is left for a later round.  Noted in the ledger once, by day.  `dry_run` goes the same way,
    lists the files instead of deleting them and writes nothing."""
    from .discover import FINISHED
    from .discover import load_ledger as discover_ledger
    from .discover_media import day_on_115

    least = int(rules("auto")["media_min_bytes"])
    now = time.time() if now is None else now
    states = _states(task)
    published = _published(remote, states)
    gone = ledger.get("discover_reclaimed", {}) if dry_run else ledger.setdefault("discover_reclaimed", {})
    done = []
    for date, day in discover_ledger(task)["days"].items():
        mine = {cid: state for cid, state in states.items() if str(state.data["clip"].get("recording_date")) == date}
        if date in gone or day.get("status") not in FINISHED or any(inspect_clip_run_lock(state.path).state != "FREE" for state in mine.values()):
            continue
        open_clips = [cid for cid, state in mine.items() if terminal.day_done(state, task / "clips" / cid, published) is None]
        if any(not terminal.abandoned(mine[cid], task / "clips" / cid, now=now) for cid in open_clips):
            continue
        directory, found = shlex.quote(f"{layout().session_root(date)}/discover"), _media_find('"$d"', least)
        if open_clips and (check := day_on_115(day)):         # clips given up for the day are rebuilt from the recording, so 115 must have all of it (read as root, as the real run does)
            seen = _as_root(remote, f"{RECLAIM_SCRIPT}discover-115-{date}", check + "echo DISCOVER_115_CHECKED\n", 600)
            if seen.rc != 0 or not {"DISCOVER_115_CHECKED", "DISCOVER_NOT_ON_115"} & set(seen.stdout.split()):
                done.append({"date": date, "what": "discover", "status": "FAILED", "detail": (seen.stdout + seen.stderr)[-300:]})
                continue
            if "DISCOVER_NOT_ON_115" in seen.stdout:
                done += [{"date": date, "what": "discover", "files": [], "status": "NOT_ON_115"}] * dry_run
                continue
        body = (f"d={directory}\n[ -d \"$d\" ] || {{ echo DISCOVER_NONE; exit 0; }}\n"
                "[ -z \"$(find \"$d\" -mmin -1440 | head -n 1)\" ] || { echo DISCOVER_RECENT; exit 0; }\n"
                + (f"{found} -print; echo DISCOVER_RECLAIMED 0\n" if dry_run else
                   f"n=$({found} -print -delete | wc -l); echo DISCOVER_RECLAIMED $n\n"))
        result = remote.run_script(name=f"{RECLAIM_SCRIPT}discover-{date}", timeout=600, body=body)
        lines = result.stdout.splitlines()
        if result.rc != 0 or not any(line.startswith(("DISCOVER_RECLAIMED", "DISCOVER_NONE", "DISCOVER_RECENT")) for line in lines):
            done.append({"date": date, "what": "discover", "status": "FAILED", "detail": (result.stdout + result.stderr)[-300:]})
        elif dry_run:
            paths = [line for line in lines if not line.startswith("DISCOVER_")]
            done.append({"date": date, "what": "discover", "files": _listed(paths),
                         **({"status": "RECENT_WRITE"} if "DISCOVER_RECENT" in lines else {})})
        elif "DISCOVER_RECENT" not in lines:
            gone[date] = {"at": utc_now(), **({"abandoned": open_clips} if open_clips else {})}
            files = int(next((line.split()[1] for line in lines if line.startswith("DISCOVER_RECLAIMED")), 0))
            done.append({"date": date, "what": "discover", "files": files})
    if done and not dry_run:
        write_json(ledger_path(task), ledger)
    return done


def reclaim(task: Path, ledger: dict[str, Any], remote: Remote, *, now: float, dry_run: bool = False) -> list[dict[str, Any]]:
    """The media of clips that are online (lane_rules `auto`): the intermediates at once, the package's video after
    `final_keep_days`.  A clip superseded (trim, revise) by one that is online counts as online with it: nothing will
    read its media again (originals were never reclaimed).  Text, subtitles, covers and records stay.  What
    was done is noted in the ledger, once.  `dry_run` goes the same way and lists the files instead of deleting them
    (and writes nothing, the ledger included)."""
    cfg = rules("auto")
    least, keep_s = int(cfg["media_min_bytes"]), float(cfg["final_keep_days"]) * 86400
    states = _states(task)
    published = _published(remote, states)
    done = []
    for state in states.values():
        cid = state.data["clip"]["cid"]
        if cid not in published:
            continue
        entry = ledger["clips"].get(cid, {}) if dry_run else ledger["clips"].setdefault(cid, {"runs": 0})
        if "intermediates_deleted" not in entry:
            work = shlex.quote(str(state.data["clip"]["remote_dir"]))
            action = "-print" if dry_run else "-delete"
            result = remote.run_script(name=f"{RECLAIM_SCRIPT}{cid}", timeout=600,
                                       body=f"[ -d {work} ] && {_media_find(work, least)} {action}; echo RECLAIMED\n")
            if "RECLAIMED" in result.stdout:
                if dry_run:
                    paths = [line for line in result.stdout.splitlines() if line != "RECLAIMED"]
                    paths += map(str, _media_files(task / "clips" / cid / "fmr_source", least))
                    done.append({"cid": cid, "what": "intermediates", "files": _listed(paths)})
                else:
                    local = _delete_media(task / "clips" / cid / "fmr_source", least)
                    entry["intermediates_deleted"] = utc_now()
                    done.append({"cid": cid, "what": "intermediates", "local_files": local})
        if "final_deleted" not in entry and published[cid] is not None and now - published[cid] >= keep_s:
            if dry_run:
                done.append({"cid": cid, "what": "final", "files": _listed([p for sub in ("pkg", "fmr") for p in _media_files(task / "clips" / cid / sub, least)])})
            else:
                files = sum(_delete_media(task / "clips" / cid / sub, least) for sub in ("pkg", "fmr"))
                entry["final_deleted"] = utc_now()
                done.append({"cid": cid, "what": "final", "local_files": files})
    if done and not dry_run:
        write_json(ledger_path(task), ledger)
    return done


def _as_root(remote: Remote, name: str, command: str, timeout: int) -> RemoteResult:
    """`command` where the real run runs it, as root through `root_script`; a dry run does the same (it reads what the real run reads)."""
    body = root_script(command.replace("'", "'\\''"), env=())
    return remote.run_root(name=name, command=command, body=body, timeout=timeout) if isinstance(remote, _DryRemote) else remote.run_script(name=name, body=body, timeout=timeout)


def _is_recording(stem: str) -> bool:
    """Whether a file stem is named as the recorder names a recording (the lane's own criterion, `discover_media.started_at`)."""
    from .discover_media import started_at

    try:
        started_at(stem)
    except DiscoverError:
        return False
    return True


def reclaim_dry_run(task: Path, *, now: float) -> dict[str, Any]:
    """What the next round's three reclaims (`reclaim`'s intermediates and package videos, `reclaim_discover`, `reclaim_recordings`)
    would delete, by clip and by day, with the files, their bytes and why; the same functions as the round, `dry_run=True`, on this
    machine's files.  Writes nothing: not a file, not the ledger, not a state.  Each candidate carries three checks, and `flags`
    names those that hold: `recording` (a full recording's file is among the files: named as the recorder names them, `discover_media.started_at`, or the clip's own
    source recording), `day_open` (a clip of the day is not done with, `terminal.day_done`: not published, not over in an answer, not kept back with HOLD; `not_done` names them, `abandoned` those of them that `terminal.abandoned` lets the day go without, `hold` the kept-back ones, listed only), `final_in_retention` (a clip's package
    video is still inside `final_keep_days`)."""
    ledger = copy.deepcopy(_load(task))
    keep_s = float(rules("auto")["final_keep_days"]) * 86400
    states = _states(task)
    with tempfile.TemporaryDirectory() as scratch:
        remote = _DryRemote(scripts_dir=scratch)
        published = _published(remote, states)
        entries = [*reclaim(task, ledger, remote, now=now, dry_run=True), *reclaim_discover(task, ledger, remote, dry_run=True, now=now),
                   *reclaim_recordings(task, ledger, remote, dry_run=True, now=now)]
    sources = {str(Path(c["source_dir"]) / c["source_name"]) for c in (s.data["clip"] for s in states.values()) if c.get("source_dir") and c.get("source_name")}

    def day_of(entry: dict[str, Any]) -> str:
        return entry["date"] if "date" in entry else str(states[entry["cid"]].data["clip"].get("recording_date"))

    for entry in entries:
        day = day_of(entry)
        mine = {cid: st for cid, st in states.items() if str(st.data["clip"].get("recording_date")) == day}
        files = entry.get("files") if isinstance(entry.get("files"), list) else []
        entry["file_count"], entry["bytes"] = len(files), sum(f["bytes"] for f in files)
        entry["checks"] = {
            "recording": [f["path"] for f in files if (Path(f["path"]).suffix in RECORDING_SUFFIXES and _is_recording(Path(f["path"]).stem)) or f["path"] in sources],
            "day_open": {"not_done": (not_done := sorted(c for c in mine if terminal.day_done(states[c], task / "clips" / c, published) is None)),
                         "abandoned": [c for c in not_done if terminal.abandoned(states[c], task / "clips" / c, now=now)],
                         "hold": sorted(c for c in mine if terminal.held(task / "clips" / c))},
            "final_in_retention": sorted(c for c in mine if published.get(c) is not None and now - published[c] < keep_s)}
        entry["flags"] = [k for k, v in entry["checks"].items() if (v if k != "day_open" else set(v["not_done"]) - set(v["abandoned"]))]
        entry["reason"] = {
            "intermediates": "registry-verified published (lane_published) and its intermediates are not noted in the ledger",
            "final": "published, and `final_keep_days` have passed since the registry row's reconciled_at",
            "discover": "discovery finished the day, every clip of it is done with (published, over in an answer, kept back; or given up after `stale_days` and on 115), none holds its run lock, the discover directory is quiet for 24 h",
            "recordings": "every clip of the day is done with (published, over in an answer, kept back) or given up after `stale_days`; deleted only where 115 has the same size, the spool let go and the file is not open"}[entry["what"]]
    noted = {"intermediates": {c: e["intermediates_deleted"] for c, e in ledger["clips"].items() if "intermediates_deleted" in e},
             "final": {c: e["final_deleted"] for c, e in ledger["clips"].items() if "final_deleted" in e},
             "discover": ledger.get("discover_reclaimed", {}), "recordings": ledger.get("recordings_reclaimed", {})}
    by_clip: dict[str, list[dict[str, Any]]] = {}
    by_day: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        (by_clip.setdefault(entry["cid"], []) if "cid" in entry else by_day.setdefault(entry["date"], [])).append(entry)
    return {"schema": "manual-lane.reclaim-dry-run.v1", "dry_run": True, "task": str(task), "now": now, "by_clip": by_clip, "by_day": by_day,
            "already_reclaimed_in_ledger": noted, "total_files": sum(e["file_count"] for e in entries), "total_bytes": sum(e["bytes"] for e in entries)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="what the next unattended round would reclaim (read-only: deletes and writes nothing)")
    parser.add_argument("--dry-run", action="store_true", required=True)
    parser.add_argument("--task-dir", type=Path, required=True)
    parser.add_argument("--registry", type=Path, help="the channel's static publication registry (default: the channel asset)")
    parser.add_argument("--autoslice-base", type=Path, help="the runtime base whose state/ holds the registry's runtime overlay (default: AUTOSLICE_BASE)")
    parser.add_argument("--now", type=float, help="epoch seconds (default: the clock)")
    args = parser.parse_args(argv)
    if args.registry:
        from src.autoslice import publication_registry

        publication_registry.DEFAULT_REGISTRY_PATH = args.registry
    if args.autoslice_base:
        os.environ["AUTOSLICE_BASE"] = str(args.autoslice_base)
    print(json.dumps(reclaim_dry_run(args.task_dir, now=time.time() if args.now is None else args.now), ensure_ascii=False, indent=2))
    return 0


class SkippedBusyEntry(TypedDict):
    cid: str
    code: str
    owner_pid: int | None


class TookOverEntry(TypedDict):
    cid: str
    previous_pid: int | None


@dataclass(frozen=True)
class SkippedBusyClip:
    """A clip skipped by an unattended round because a live run held its lock (`CLIP_RUN_LOCK_BUSY`)."""

    cid: str
    code: str = CLIP_RUN_LOCK_BUSY
    owner_pid: int | None = None

    def to_dict(self) -> SkippedBusyEntry:
        return {"cid": self.cid, "code": self.code, "owner_pid": self.owner_pid}


@dataclass(frozen=True)
class TookOverLock:
    """A clip whose unheld lock file carried leftover metadata from a terminated run and was taken over."""

    cid: str
    previous_pid: int | None = None

    def to_dict(self) -> TookOverEntry:
        return {"cid": self.cid, "previous_pid": self.previous_pid}


@dataclass(frozen=True)
class ClipRunBatch:
    """Outcome of `run_clips` in an unattended round: exit code, skipped live-busy clips, and lock takeovers."""

    exit_code: int
    skipped_busy: tuple[SkippedBusyClip, ...] = ()
    took_over: tuple[TookOverLock, ...] = ()
    skipped_released: tuple[str, ...] = ()


def _seats_given_back(task: Path) -> bool:
    """Whether a recent finished day (`discover.reseat_days`) has a clip that gave its seat back and has not been seated again."""
    from .discover import FINISHED, load_ledger, reseat_days, seats_to_refill

    days = load_ledger(task)["days"]
    return any(days[d].get("status") in FINISHED and seats_to_refill(task, days[d]) for d in reseat_days(days))


def auto_round(task: Path, *, discover_days: Callable[[], dict[str, Any]],
               run_clips: Callable[[list[str]], int | ClipRunBatch],
               upload: bool, remote: Remote | None = None, now: float | None = None,
               run_songs: Callable[[], list[dict[str, Any]]] | None = None,
               lagging: Callable[[list[str]], list[str]] | None = None,
               run_released: Callable[[list[str]], int | ClipRunBatch] | None = None) -> dict[str, Any]:
    """One round; returns what it did ({discover, ran, skipped_busy, took_over, stuck, finished, songs} or {status: BUSY}); `lagging` as `pending`."""
    (task / "auto").mkdir(parents=True, exist_ok=True)
    with (task / "auto" / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": BUSY}
        discovery_incomplete = False
        try:
            found = discover_days()
        except DiscoverError as exc:
            # Prepared clips have their own inputs; a source outage must not stall their independent work.
            discovery_incomplete = True
            found = {"days": [], "deferred": [], "failures": [
                {"date": "", "segment": "", "code": exc.code, "detail": str(exc)}]}
        ledger = _load(task)
        waiting_gap: dict[str, str] = {}
        gaps = open_gaps(task)
        end_gap_waits(task, ledger, gaps)
        run, stuck = (pending(task, ledger, upload=upload, lagging=lagging, gaps=gaps, waiting=waiting_gap)
                      if (task / "state").is_dir() else ([], []))
        note_gap_waits(task, ledger, waiting_gap)
        unreadable: list[str] = []
        released = released_pending(task, unreadable=unreadable) if run_released is not None else []
        eligible = []
        for cid in released:
            seen = ledger["clips"].get(cid, {}).get("stopped")
            state = ClipState.load(task / "state" / f"{cid}.json")
            if (seen and seen["reason"] == RECHECK_INCOMPLETE and seen["times"] >= _stuck_after(seen["reason"])
                    and stopped_at(state) == (seen["step"], seen["reason"])
                    and seen.get("version", "") == deployed_version()):
                if not any(row["cid"] == cid for row in stuck):
                    stuck.append({"cid": cid, **seen})
            else:
                eligible.append(cid)
        released = eligible
        ordinary = [cid for cid in run if cid not in released and not any(row["cid"] == cid for row in stuck)]
        run = ordinary + released
        to_run: list[str] = []
        busy_by_cid: dict[str, SkippedBusyClip] = {}
        took_over_by_cid: dict[str, TookOverLock] = {}
        skipped_released: set[str] = set()
        for cid in run:
            lock_status = inspect_clip_run_lock(task / "state" / f"{cid}.json")
            if lock_status.code == CLIP_RUN_LOCK_BUSY:
                busy_by_cid[cid] = SkippedBusyClip(cid=cid, code=CLIP_RUN_LOCK_BUSY, owner_pid=lock_status.owner_pid)
            else:
                if lock_status.leftover:
                    took_over_by_cid[cid] = TookOverLock(cid=cid, previous_pid=lock_status.owner_pid)
                to_run.append(cid)
        code = 0
        for batch_cids, callback in (([cid for cid in to_run if cid in ordinary], run_clips),
                                     ([cid for cid in to_run if cid in released], run_released)):
            if not batch_cids or callback is None:
                continue
            batch = callback(batch_cids)
            if isinstance(batch, ClipRunBatch):
                code = max(code, batch.exit_code)
                for item in batch.skipped_busy:
                    busy_by_cid.setdefault(item.cid, item)
                for taken in batch.took_over:
                    took_over_by_cid[taken.cid] = taken
                skipped_released.update(batch.skipped_released)
            else:
                code = max(code, batch)
        skipped_busy = [busy_by_cid[cid].to_dict() for cid in run if cid in busy_by_cid]
        ordered_took_over = [cid for cid in run if cid in took_over_by_cid and cid not in busy_by_cid]
        ordered_took_over += [cid for cid in took_over_by_cid if cid not in run and cid not in busy_by_cid]
        took_over = [took_over_by_cid[cid].to_dict() for cid in ordered_took_over]
        ran = [cid for cid in run if cid not in busy_by_cid and cid not in skipped_released]
        waiting = _record(task, ledger, ran)
        for cid in ran:
            seen = ledger["clips"][cid].get("stopped")
            if (seen and seen["reason"] == RECHECK_INCOMPLETE and seen["times"] >= _stuck_after(seen["reason"])
                    and not any(row["cid"] == cid for row in stuck)):
                stuck.append({"cid": cid, **seen})
        states = _states(task)
        done = [cid for cid in ran if finished(states[cid], task / "clips" / cid, upload=upload or cid in released)]
        notices = {cid: lines for cid in ran if (lines := states[cid].self_reference_notices())}
        stale = [cid for cid, state in states.items() if state.data["clip"].get("status") != "SUPERSEDED"
                 and stopped_at(state) == ("upload", RELEASE_STALE)]
        added_stale = False
        for cid in stale:
            entry = ledger["clips"].setdefault(cid, {"runs": 0})
            seen = entry.get("stopped")
            if not seen or seen.get("step") != "upload" or seen.get("reason") != RELEASE_STALE:
                seen = entry["stopped"] = {"step": "upload", "reason": RELEASE_STALE, "times": 1,
                                           "version": deployed_version()}
                added_stale = True
            if not any(row["cid"] == cid for row in stuck):
                stuck.append({"cid": cid, **seen})
        if added_stale:
            write_json(ledger_path(task), ledger)
        songs = run_songs() if run_songs is not None else []
        reseated: dict[str, Any] = {}
        if not discovery_incomplete and _seats_given_back(task):
            # a clip of this round gave its day's seat back: the day is seated again before anything of it is reclaimed
            try:
                reseated = discover_days()
            except DiscoverError as exc:
                discovery_incomplete = True
                reseated = {"days": [], "deferred": [], "failures": [{"date": "", "segment": "", "code": exc.code, "detail": str(exc)}]}
        reclaimed, reclaim_skipped = [], ""
        try:
            reclaimed = reclaim(task, ledger, remote, now=time.time() if now is None else now) if remote is not None else []
            if remote is not None and not discovery_incomplete:
                reclaimed += reclaim_recordings(task, ledger, remote, now=now)
                reclaimed += reclaim_discover(task, ledger, remote, now=now)
        except RegistryUnread as exc:
            reclaim_skipped = str(exc)
        return {"status": "ROUND_DONE", "discover": found, "ran": ran,
                **({"reseated": reseated} if reseated else {}),
                **({"self_reference_notices": notices} if notices else {}),
                "waiting_gap": {cid: {"reason": GAP_WAIT, "gap": label} for cid, label in waiting_gap.items()},
                "undecidable": {cid: [d["id"] for d in held] for cid, state in _states(task).items()
                                if (held := undecidable_module.undecidable(state, task / "clips" / cid))},
                "declined": {cid: end.code for cid, state in _states(task).items()
                             if (end := terminal.ends(state, task / "clips" / cid)) is not None and end.kind == "DECLINED"},
                "skipped_busy": skipped_busy,
                "took_over": took_over, "finished": done, "stuck": stuck, "run_exit_code": code,
                "reclaimed": reclaimed, "waiting_provider": waiting, "songs": songs,
                "suspended": {cid: {step: rec["not_before"] for step, rec in suspend.suspended_steps(st).items()}
                              for cid, st in _states(task).items() if suspend.waiting_until(st) is not None},
                "continued_released": [cid for cid in released if cid in ran], "release_stale": stale,
                "release_unreadable": unreadable,
                **({"reclaim_skipped": f"REGISTRY_UNREADABLE: {reclaim_skipped}"} if reclaim_skipped else {}),
                **({"recording_reclaim_skipped": "DISCOVERY_INCOMPLETE"} if remote is not None and discovery_incomplete else {}),
                "skipped_released": [cid for cid in released if cid in skipped_released]}


if __name__ == "__main__":
    raise SystemExit(main())
