"""Command-line driver for the manual-lane pipeline (wrapped by scripts/manual_lane.py).

init           create state/<cid>.json from a selection-result entry and a session config
auto           one unattended round: discover, then every unfinished clip of the task is run on (auto_run.py)
discover       recordings of a day -> candidates -> clips: inventory, whole-recording subtitles, selection, `init` of each
               chosen candidate (discover.py); `status` without --cid lists its ledger
compile        same-session theme compilation: CPA picks disjoint intervals of one session, they are cut and joined
               into one virtual source, and `init` is run on it (then `run` takes it like any clip; compilation.py)
run            run the steps, each when the steps it depends on are done (stages.DEPENDS; steps that do not depend on
               each other run at once); a step is skipped when its products exist.  --cid may be repeated (or
               --cids-file, one per line): the clips run side by side, each with its own log file.  --upload needs
               --quote and runs step 10, the upload (step10_run.py).  After the speaker step the mid-clip cut of `trim` is tried
               (on by default, as in `auto`; --no-trim leaves it out) and, when it makes a new clip, the later steps run
               on that one.  A clip whose import brought subs/cut.srt (the owner's 删 marks) takes that cut even with
               --no-trim, and stops if it cannot be made
status         print the step table for one clip
listen-queue   build the static listening page for the UNRESOLVED, meaning-affecting doubts (muted audio)
listen-import  store 维护者's exported labels in each clip's state (validated all-or-nothing)
import-subtitles  a hand push's decided subtitles and speakers become step 3's input (U130); steps 3+ run again
resolve-dissent   replace the default (keep) of one review objection to what the owner edited: keep it by name or take the review's
reselect       --from-counter only: open a candidate from CPA's last cut (U103)
supersede      mark a candidate SUPERSEDED by a named successor (its file is kept)
trim           cut unrelated topics and thanks out of a finished clip: ask CPA twice, build a new clip without them, move the decided
               subtitles onto it, supersede the original (trim_run.py).  Exit 0 trimmed / nothing to cut / skipped, 3 not
               ready (steps 3 and 4 not done), 2 failed
score          score clips/<cid>/subs/final.srt against truth labels (cer_whole first; time-aligned text, speaker)
revise         a published clip is redone in a successor clip <cid>_r<N> of the same manuscript (its package lands in its own
               directory, step 8 builds the same-BV repair authority); the original is superseded (revise_run.py)
record-title-receipt  the title-only edit receipt (title-repair's VERIFIED_TITLE_ONLY) of a published manuscript is replayed in full in the
               root boundary and registered under the manuscript; step 8 of every successor then carries it (title_receipt.py)
import-cover   a push's finished cover (cover/cover.png + cover/cover.json) becomes step 6's cover as it is; --withdraw takes it back (cover_import.py)
redo           --from <step name or number>: forget that step and the steps that depend on it (state backed up under the clip), and
               make a joined source (compilation, trim successor) again from its recorded plan; `run` then makes them (redo.py)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .adapters import Adapters, DanmakuSource, LocalRemote, Remote, SshCpaJudge, SshRemote
from .chat_archive import ArchiveChat
from .clip_init import clip_from_entry, create_clip_state, with_realign_cues
from .clip_init import selection_entry as _selection_entry
from .compilation import RecordingInput, compile_session
from . import dissent_register, gates, knowledge_observe, persona_observe, terminal, title_acceptance, undecidable
from .config import load_session_config
from .discover_args import add_discover_arguments
from .layout import LayoutError, bind_task_work_root, layout
from .listen import ListenError, clip_queue, import_labels, write_queue
from .reselect import SUPERSEDED, load_cues, reselect_from_counter, supersede_candidate
from .multi_run import Progress, clip_ids, run_many, say
from .runner import Ctx, RunReport, Step, StepOutcome, UploadNotAuthorized, check_upload_request, run_clip
from .score import SCORER_VERSIONS, TSV_COLUMNS, error_lines, format_table, load_truth, score_clip, truth_clip_id, tsv_rows
from .stages import DEPENDS, GATES, STEPS
from .state import (
    DEFAULT_BCUT_SOURCE_ZERO_MS,
    ClipRunBusyError,
    ClipRunLockError,
    ClipRunTakeover,
    ClipState,
    StateError,
    bcut_source_zero_ms,
    clip_run_lock,
)
from .step_io import fallback_judged_purposes
from .trim_run import NOT_READY, TRIM_FAILED, AdaptersFor, owner_marks, record_unfinished, trim_clip
from .work_lookup import WebLookup

if TYPE_CHECKING:
    from .listen import QueuePlan, QueueState


SPEAKER_STEP = next(step.number for step in STEPS if step.key == "speaker")      # `run --trim` cuts after this step


def cmd_init(args: argparse.Namespace) -> int:
    session_cfg = load_session_config(Path(args.session))
    clip = clip_from_entry(_selection_entry(Path(args.selection), args.cid), cid=args.cid,
                           recording_date=session_cfg.recording_date, bcut_srt=Path(args.mac_bcut_srt),
                           bcut_source_zero_ms=args.bcut_source_zero_ms, remote_root=args.remote_root,
                           source_dir=args.source_dir, selection_file=Path(args.selection))
    state = create_clip_state(Path(args.task_dir), clip, session_cfg)
    print(json.dumps({"state": str(state.path), "clip": clip["cid"], "start_cue": clip["start_cue"],
                      "end_cue": clip["end_cue"], "speaker_mode": session_cfg.speaker_mode}, ensure_ascii=False))
    return 0


def _recording_input(spec: str) -> RecordingInput:
    name, sep, bcut = spec.partition("=")
    if not sep or not name or not bcut:
        raise ValueError(f"--recording wants NAME=ORIGINAL_BCUT_SRT[@ZERO_MS], got {spec!r}")
    path, at, zero = bcut.rpartition("@")
    if at and re.fullmatch(r"-?\d+", zero):
        return RecordingInput(name=name, bcut_srt=Path(path), zero_ms=int(zero))
    return RecordingInput(name=name, bcut_srt=Path(bcut))


def cmd_compile(args: argparse.Namespace) -> int:
    task = Path(args.task_dir)
    session_cfg = load_session_config(Path(args.session))
    session_root = layout().session_root(session_cfg.recording_date)
    remote_root = args.remote_root or session_root
    scripts_dir = f"{remote_root}/{args.cid}/steps"
    adapters = _adapters(scripts_dir, args.on_media_host)
    result = compile_session(task=task, cid=args.cid, theme=args.theme, session=session_cfg,
                             recordings=[_recording_input(spec) for spec in args.recording],
                             source_dir=args.source_dir or f"{session_root}/sources", remote_root=remote_root,
                             adapters=adapters)
    if not result.compilation:
        print(json.dumps({"cid": args.cid, "compilation": False, "reason": result.reason}, ensure_ascii=False))
        return 3          # CPA's answer: this session holds no such compilation (not an error)
    manifest, entry, bcut = result.manifest, result.selection_file, result.bcut_srt
    if manifest is None or entry is None or bcut is None:
        raise StateError("compile_session returned a compilation without its manifest, entry or BCUT")
    if not (task / "state" / f"{args.cid}.json").exists():
        cmd_init(argparse.Namespace(task_dir=args.task_dir, cid=args.cid, selection=str(entry), session=args.session,
                                    mac_bcut_srt=str(bcut), bcut_source_zero_ms=0, remote_root=remote_root,
                                    source_dir=f"{remote_root}/sources"))     # the joined file's directory
    print(json.dumps({"cid": args.cid, "compilation": True, "hook": result.hook, "duration_ms": manifest["duration_ms"],
                      "pieces": manifest["pieces"]}, ensure_ascii=False))
    return 0


def _use_local_host(on_media_host: bool) -> bool:
    """True when `--on-media-host` was passed or the active layout targets this machine (`remote_host` is local)."""
    return on_media_host or layout().is_local_topology


def _adapters(scripts_dir: str, on_media_host: bool) -> Adapters:
    """The lane's real adapters.  On the media host (or in single-host local topology) scripts run directly here and
    chat is read from the archive (without sudo when the archive is readable by the current user); otherwise both go over ssh."""
    if _use_local_host(on_media_host):
        local_remote = LocalRemote(scripts_dir=scripts_dir)
        remote: Remote = local_remote
        danmaku: Any = ArchiveChat(reader=() if not local_remote.uses_sudo() else ("sudo", "-n"))
    else:
        remote = SshRemote(scripts_dir=scripts_dir)
        danmaku = DanmakuSource()
    return Adapters(remote=remote, cpa=SshCpaJudge(remote), danmaku=danmaku, lookup=WebLookup())


def _ctx(task: Path, cid: str, *, on_media_host: bool = False, source_dir: str | None = None) -> Ctx:
    state = ClipState.load(task / "state" / f"{cid}.json")
    scripts_dir = f"{state.data['clip']['remote_dir']}/steps"
    adapters = _adapters(scripts_dir, on_media_host)
    return Ctx(state=state, session=state.data["session"], clip_dir=task / "clips" / cid,
               remote_dir=state.data["clip"]["remote_dir"], adapters=adapters, source_dir=source_dir)


def _require_no_pending_retitle(state: ClipState | None) -> None:
    """A published retitle sent and not read back (the clip's own state says so) stops the clip's other commands."""
    from .published_retitle import pending_error

    if state is not None and (why := pending_error(state)):
        raise StateError(why)


def _finish_run(cid: str, ctx: Ctx, report: RunReport, **extra: object) -> int:
    """Print the run's one JSON line (`extra` keys last) and give its exit code.  The review's objections to the owner's
    edits (kept by default, dissent_register) are first printed, each in full."""
    if dissent_register.items(ctx.state):
        say("\n".join(dissent_register.process_lines(ctx.state)))
    for observe in (persona_observe.after_run, knowledge_observe.after_run):    # the sealed clip, read once each for
        if observed := observe(ctx):                    # what it shows of the host and the names it uses
            say(observed)
    say(json.dumps({"cid": cid, "passed": report.passed, "reused": report.reused,
                    "stopped_at": report.stopped_at, "reason": report.reason,
                    "halted_before_upload": report.halted_before_upload,
                    **ctx.state.run_summary_fields(extra)}, ensure_ascii=False))
    return 1 if report.stopped_at is not None else 0


def _speaker_before(until: int | None) -> bool:
    """True when `until` stops the run before the speaker step (the point after which --trim cuts)."""
    order = [step.number for step in STEPS]
    return until is not None and until in order and order.index(until) < order.index(SPEAKER_STEP)


def _steps(ctx: Ctx, progress: Progress | None, *, until: int | None = None, upload: bool = False,
           quote: str | None = None) -> RunReport:
    """run_clip over the lane's steps with their dependency table and concurrency gates."""
    return run_clip(ctx, STEPS, until=until, upload=upload, quote=quote, deps=DEPENDS, gates=GATES, progress=progress)


def _run_with_trim(args: argparse.Namespace, task: Path, ctx: Ctx, progress: Progress | None = None) -> int:
    """`run --trim`: to the speaker step on the clip; then the mid-clip cut.  Trimmed: the later steps run on the new clip.
    Anything else goes on with the clip; a cut that failed or was not ready is said so (the cut is optional, it never
    stops the clip) - except the owner's marks (import/cut.srt): his decision is cut or the run stops, never the clip
    with the marked sentences still in the video."""
    if _speaker_before(args.until):
        return _finish_run(args.cid, ctx, _steps(ctx, progress, until=args.until, upload=args.upload, quote=args.quote))
    report = _steps(ctx, progress, until=SPEAKER_STEP)
    if report.stopped_at is not None:
        return _finish_run(args.cid, ctx, report)
    result = trim_clip(task=task, cid=args.cid, adapters_for=_adapters_for(args.on_media_host), source_dir=args.source_dir)
    status = result["status"]
    if status == gates.TRIM_SHORT_QUEUED:
        reason = result.get("reason", "")
        ctx = _ctx(task, args.cid, on_media_host=args.on_media_host, source_dir=args.source_dir)
        say(f"片中剪除：{reason}")
        return _finish_run(args.cid, ctx, RunReport(passed=report.passed, reused=report.reused, stopped_at=5,
                                                    reason=gates.TRIM_SHORT_QUEUED),
                           trim={"status": status, "reason": reason})
    if status != "TRIMMED" and owner_marks(ctx):
        reason = f"{status}: {result.get('reason', '')}"
        say(f"频道主标记的剪除未完成：{reason}")
        record_unfinished(task, args.cid, reason)
        return _finish_run(args.cid, ctx, RunReport(stopped_at=SPEAKER_STEP, reason=f"owner cut marks not applied: {reason}"),
                           trim={"status": status, "reason": result.get("reason", "")})
    if status == "TRIMMED":
        successor, removed = cast(str, result["successor"]), sum(b - a + 1 for a, b in result.get("passed") or [])
        say(f"片中剪除：原片 {args.cid} 已被 {successor} 取代，剪去 {removed} 句")
        with clip_run_lock(task / "state" / f"{successor}.json") as takeover:
            if takeover is not None and (on_takeover := getattr(args, "_on_takeover", None)) is not None:
                on_takeover(successor, takeover)
            ctx = _ctx(task, successor, on_media_host=args.on_media_host)
            ctx.unattended = getattr(args, "unattended", False)
            ctx.continue_released = getattr(args, "continue_released", False)
            report = _steps(ctx, progress, until=args.until, upload=args.upload, quote=args.quote)
        return _finish_run(successor, ctx, report, trim={"status": status, "replaces": args.cid, "removed_cues": removed})
    if status in (TRIM_FAILED, NOT_READY):
        reason = result.get("reason", "")
        say(f"片中剪除未完成：{reason}")
        record_unfinished(task, args.cid, f"{status}: {reason}")
    report = _steps(ctx, progress, until=args.until, upload=args.upload, quote=args.quote)
    return _finish_run(args.cid, ctx, report, trim={"status": status, "reason": result.get("reason", "")})


def _refresh_guests(args: argparse.Namespace, task: Path, cid: str) -> None:
    """For a clip whose session was named from the day's record of who is in the call (collab_guests): what its
    products show is put into that record, and when the record disagrees with the session (gained confirmed guests or
    dropped unconfirmed candidates), the clip is redone from the speaker step with the updated list (redo.redo_clip,
    with its refusals: an uploaded clip, a package that went online), so its speakers, title, cover and tags are made
    for the confirmed people.  A refused clip is said and left as it is: what is online is the owner's to change."""
    from . import collab_guests
    from .config import participant_names
    from .redo import redo_clip

    ctx0 = _ctx(task, cid, on_media_host=args.on_media_host)
    before = set(participant_names(ctx0.session))
    changed = collab_guests.behind(ctx0)      # adds this clip's evidence and recomputes the day's record
    if not changed:
        return
    if changed == [collab_guests.MULTI_STATE_CHANGED]:
        what, how = "多人联动状态已更新", "更新前的场次状态"
    else:
        added = [g for g in changed if g not in before]
        removed = [g for g in changed if g in before]
        if added and not removed:
            what, how = f"后来补进了 {'、'.join(added)}", "补人之前的名单"
        else:
            parts = ([f"补进了 {'、'.join(added)}"] if added else []) + ([f"移出了未证实候选 {'、'.join(removed)}"] if removed else [])
            what, how = "、".join(parts), "更正之前的名单"
    try:
        redo_clip(task=task, cid=cid, start="speaker", adapters_for=_adapters_for(args.on_media_host))
    except StateError as exc:
        say(f"[{cid}] 当天连线名单{what}，本片是按{how}做的；没有重做：{exc}")
        return
    ctx = _ctx(task, cid, on_media_host=args.on_media_host)
    collab_guests.catch_up(ctx)
    with (ctx.clip_dir / "PROCESS.md").open("a", encoding="utf-8") as fh:
        fh.write(f"- 重做原因：{collab_guests.process_line(ctx, changed)}；本片此前按{how}做过，从说话人一步起按现在的名单重做\n")
    say(f"[{cid}] 当天连线名单{what}：已从说话人一步起重做")


def _run_clip_cid(args: argparse.Namespace, task: Path, cid: str, progress: Progress | None) -> int:
    """`run` for one clip, holding the clip's run lock: a second process running it stops with an error."""
    one = argparse.Namespace(**{**vars(args), "cid": cid})
    with clip_run_lock(task / "state" / f"{cid}.json") as takeover:
        if takeover is not None and (on_takeover := getattr(args, "_on_takeover", None)) is not None:
            on_takeover(cid, takeover)
        clip_state = ClipState.load(task / "state" / f"{cid}.json")
        _require_no_pending_retitle(clip_state)
        head = clip_state.data["clip"]
        if getattr(args, "continue_released", False):
            from .auto_run import released_for_continuation

            if not released_for_continuation(task, clip_state):
                if (on_skip := getattr(args, "_on_release_skipped", None)) is not None:
                    on_skip(cid)
                say(f"[{cid}] 放行续投条件已变化，本轮不跑")
                return 0
        if head.get("status") == "SUPERSEDED":
            raise StateError(f"{cid} is SUPERSEDED by {head.get('superseded_by')}; run the replacement instead")
        if args.refresh_guests:
            _refresh_guests(args, task, cid)
        ctx = _ctx(task, cid, on_media_host=args.on_media_host, source_dir=args.source_dir)
        ctx.unattended = getattr(args, "unattended", False)
        ctx.continue_released = getattr(args, "continue_released", False)
        if args.trim or owner_marks(ctx):   # the owner's 删 marks (import/cut.srt) are cut at the same place and the same way
            return _run_with_trim(one, task, ctx, progress)
        return _finish_run(cid, ctx, _steps(ctx, progress, until=args.until, upload=args.upload, quote=args.quote))


def cmd_run(args: argparse.Namespace) -> int:
    check_upload_request(args.upload, args.quote)
    task = Path(args.task_dir)
    cids = clip_ids(args.cid, args.cids_file)
    if len(cids) == 1:            # one clip: the same standard output as before; a line per step on standard error,
        def progress(step: Step, event: str, outcome: StepOutcome | None) -> None:    # so a long run is seen to be alive
            what = "开始" if event == "start" else "完成" if outcome is None or outcome.ok else f"停止（{outcome.reason}）"
            print(f"[{cids[0]}] 步骤 {step.number} {step.title} {what}", file=sys.stderr, flush=True)

        return _run_clip_cid(args, task, cids[0], progress)
    return run_many(cids, lambda cid, progress: _run_clip_cid(args, task, cid, progress),
                    log_dir=task / "run-logs", errors=RUN_ERRORS)


def cmd_discover(args: argparse.Namespace) -> int:
    from .discover import discover

    report = discover(task=Path(args.task_dir), adapters=_adapters_for(args.on_media_host)(f"{layout().work_root}/discover"),
                      dates=args.date, rescue_now=args.rescue_now)
    print(json.dumps({"days": report.days, "deferred": report.deferred, "failures": report.failures}, ensure_ascii=False))
    return report.exit_code


def _guests_lagging(task: Path, cids: list[str], *, on_media_host: bool) -> list[str]:
    """Of reviewed clips that are not online (auto_run.pending), those whose session lacks one of the day's guests of
    who is in the call.  Every one's evidence goes into its day's record first (collab_guests.behind), as a later clip's
    may be what adds the guest.  A clip whose evidence cannot be read is said and not run (the round goes on)."""
    from . import collab_guests

    ctxs = {}
    for cid in cids:
        try:
            ctx = _ctx(task, cid, on_media_host=on_media_host)
            collab_guests.behind(ctx)
        except RUN_ERRORS as exc:
            say(f"[{cid}] 核对当天连线名单失败，本轮不跑：{type(exc).__name__}: {exc!s:.300}")
            continue
        ctxs[cid] = ctx
    return [cid for cid, ctx in ctxs.items() if collab_guests.lacking(ctx)]


def cmd_auto(args: argparse.Namespace) -> int:
    """One unattended round (auto_run.py): discover, then every unfinished clip of the task is run on."""
    from .auto_run import ClipRunBatch, SkippedBusyClip, TookOverLock, auto_round, publication_paused
    from .discover import discover
    from .step10_rules import basis as upload_basis, load as load_upload_rules

    task = Path(args.task_dir)
    publication = "NOT_REQUESTED"
    if args.upload:           # unattended publishing obeys the host's emergency switch (auto_run.publication_paused)
        paused = publication_paused(_adapters_for(args.on_media_host)(f"{layout().work_root}/discover").remote, layout().autoslice_base)
        publication = "PAUSED_BY_HOST_SWITCH" if paused else "OPEN"
    upload = publication == "OPEN"
    quote = upload_basis(load_upload_rules(), first=True, quote=None).quote if upload else None      # the owner's standing rule, not typed per round

    def discover_days() -> dict[str, object]:
        report = discover(task=task, adapters=_adapters_for(args.on_media_host)(f"{layout().work_root}/discover"))
        return {"days": report.days, "deferred": report.deferred, "failures": report.failures}

    def run_clips(cids: list[str], *, continue_released: bool = False) -> ClipRunBatch:
        skipped_busy: list[SkippedBusyClip] = []
        took_over: list[TookOverLock] = []
        skipped_released: list[str] = []
        guard = threading.Lock()

        def on_busy(cid: str, exc: ClipRunBusyError) -> None:
            with guard:
                skipped_busy.append(SkippedBusyClip(cid=cid, code=exc.code, owner_pid=exc.owner_pid))

        def on_takeover(cid: str, info: ClipRunTakeover) -> None:
            with guard:
                took_over.append(TookOverLock(cid=cid, previous_pid=info.previous_pid))

        def on_release_skipped(cid: str) -> None:
            with guard:
                skipped_released.append(cid)

        run_quote = upload_basis(load_upload_rules(), first=True, quote=None).quote if continue_released else quote
        one = argparse.Namespace(task_dir=str(task), on_media_host=args.on_media_host, upload=upload or continue_released,
                                 quote=run_quote, until=None, trim=True, source_dir=None, refresh_guests=True,
                                 unattended=True, continue_released=continue_released, _on_takeover=on_takeover,
                                 _on_release_skipped=on_release_skipped)
        code = run_many(cids, lambda cid, progress: _run_clip_cid(one, task, cid, progress),
                        log_dir=task / "run-logs", errors=RUN_ERRORS, on_busy=on_busy)
        return ClipRunBatch(exit_code=code, skipped_busy=tuple(skipped_busy), took_over=tuple(took_over),
                            skipped_released=tuple(skipped_released))

    from . import song_day
    from .discover import load_ledger

    def run_songs() -> list[dict[str, object]]:
        if not song_day.enabled():
            return []
        remote = _adapters_for(args.on_media_host)(f"{layout().work_root}/songs").remote
        return song_day.song_round(task, days=load_ledger(task)["days"], attempt=song_day.remote_attempt(task, remote))

    def run_released(cids: list[str]) -> ClipRunBatch:
        return run_clips(cids, continue_released=True)

    result = auto_round(task, discover_days=discover_days, run_clips=run_clips, upload=upload,
                        remote=_adapters_for(args.on_media_host)(f"{layout().work_root}/discover").remote, run_songs=run_songs,
                        lagging=lambda cids: _guests_lagging(task, cids, on_media_host=args.on_media_host),
                        run_released=run_released if publication == "PAUSED_BY_HOST_SWITCH" else None)
    from .cover_guests import wanted

    print(json.dumps({**result, "publication": publication, "person_assets_wanted": wanted(task)}, ensure_ascii=False))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from .burn_look import status_lines

    if args.cid is None:         # no clip named: the discovery ledger
        from .cover_guests import wanted_lines
        from .discover import ledger_lines
        from .song_day import ledger_lines as song_lines

        print("\n".join(ledger_lines(Path(args.task_dir)) + song_lines(Path(args.task_dir)) + wanted_lines(Path(args.task_dir)) + terminal.lines(Path(args.task_dir))))
        print(_streak_line(Path(args.task_dir)))
        fallback_clips: list[str] = []
        for path in sorted((Path(args.task_dir) / "state").glob("*.json")):      # the clips of the task, by id
            state = ClipState.load(path)
            if state.data["clip"].get("status") == "SUPERSEDED":
                continue
            done = [s for s in STEPS if state.step(s.key).get("status") == "DONE"]
            stopped = [s for s in STEPS if state.step(s.key).get("status") not in (None, "DONE", "PENDING")]
            where = terminal.where(state, Path(args.task_dir) / "clips" / path.stem, otherwise=f"停在第 {stopped[0].number} 步 {stopped[0].title}：{state.step(stopped[0].key).get('reason') or ''}" if stopped
                else f"做到第 {done[-1].number} 步 {done[-1].title}" if done else "还没开始")
            against = title_acceptance.objections(Path(args.task_dir) / "clips" / path.stem)
            fb = fallback_judged_purposes(state)
            if fb:
                fallback_clips.append(f"{path.stem}（{'、'.join(fb)}）")
            suffix = f"  [由回退模型判定：{'、'.join(fb)}，待抽查]" if fb else ""
            objection = f"；沿用的线上标题有 {len(against)} 条异议，交频道主（status --cid 看）" if against else ""
            print(f"片 {path.stem}  {where}{objection}{suffix}" + "".join(f"；{line}" for line in [*status_lines(state, Path(args.task_dir), path.stem), *state.self_reference_notices()]))
        if fallback_clips:
            print("由回退模型判定的片（待人工抽查）：" + "、".join(fallback_clips))
        return 0
    state = ClipState.load(Path(args.task_dir) / "state" / f"{args.cid}.json")
    for line in [*status_lines(state, Path(args.task_dir), args.cid, command=True), *state.self_reference_notices(), *terminal.notes(state, Path(args.task_dir) / "clips" / args.cid)]:
        print(line)
    for step in STEPS:
        rec = state.step(step.key)
        print(f"{step.number:>2} {step.key:<12} {rec.get('status', 'PENDING'):<8} {rec.get('reason', '') or ''} "
              f"cpa={len(rec.get('cpa') or [])} {str(rec.get('note', ''))[:400 if step.key == 'review' else 90]}")
    fb_single = fallback_judged_purposes(state)
    if fb_single:
        print("fallback_judged=" + ",".join(fb_single))
    for attempt in state.data.get("retitle_attempts", []):
        print(f"retitle {attempt['by']} {attempt['outcome']} cpa={len(attempt.get('cpa') or [])}")
    print(f"cpa_calls_total={state.cpa_call_count()}")
    for why in title_acceptance.objections(Path(args.task_dir) / "clips" / args.cid):     # 60-title: kept, his to decide
        print(f"沿用的线上标题有异议（不换题，换不换由频道主定）：{why}")
    return 0


def _streak_line(task_dir: Path) -> str:
    from . import channel, review_streak

    ledger = channel.asset(review_streak.LEDGER)
    try:
        return review_streak.line(review_streak.write(task_dir, ledger))
    except (OSError, ValueError) as exc:
        if isinstance(exc, FileNotFoundError) and exc.filename == str(ledger):
            return "连续无改场次：暂无复核记录"
        return f"连续无改场次：算不出（{type(exc).__name__}: {exc!s:.300}）"


def cmd_review_streak(args: argparse.Namespace) -> int:
    """The unattended-upload count (review_streak): one line, then the whole report."""
    from . import channel, review_streak

    ledger = channel.asset(review_streak.LEDGER)
    if args.markdown:
        print(review_streak.markdown(review_streak.load(ledger)), end="")
        return 0
    report = review_streak.write(Path(args.task_dir), ledger)
    print(review_streak.line(report))
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


def cmd_preflight(args: argparse.Namespace) -> int:
    """Everything the steps will read, checked once before the first clip (preflight.py)."""
    from .preflight import preflight

    remote: Remote | None = None
    host_layout_error: LayoutError | None = None
    if not args.local_only:
        try:
            scripts_dir = f"{layout().work_root}/preflight"
        except LayoutError as exc:
            host_layout_error = exc
        else:
            remote = (
                LocalRemote(scripts_dir=scripts_dir)
                if _use_local_host(args.on_media_host)
                else SshRemote(scripts_dir=scripts_dir)
            )
    report = preflight(remote)
    if host_layout_error is not None:
        report.problem(f"未执行媒体主机探针（manual_lane.json 配置未就绪）：{str(host_layout_error)[:240]}")
    print("\n".join(report.lines))
    print(f"问题 {report.problems} 处" + ("" if report.problems else "：可以开始 discover"))
    return 2 if report.problems else 0


def cmd_listen_queue(args: argparse.Namespace) -> int:
    task = Path(args.task_dir)
    out = Path(args.out) if args.out else task / "listen-queue"
    plans: list[QueuePlan] = []
    wanted = set(args.cid or [])
    named: dict[str, set[str]] = {}
    for spec in args.doubt or []:
        cid, sep, doubt_id = spec.partition(":")
        if not sep or not cid or not doubt_id:
            raise ListenError(f"--doubt wants CID:DOUBT_ID, got {spec!r}")
        named.setdefault(cid, set()).add(doubt_id)
    queued: set[str] = set()
    for path in sorted((task / "state").glob("*.json")):
        state = ClipState.load(path)
        cid = state.data["clip"]["cid"]
        if wanted and cid not in wanted and cid not in named:
            continue
        if state.data["clip"].get("status") == SUPERSEDED:
            continue      # a replaced candidate is not listened to (its successor is)
        plan = clip_queue(cid=cid, state_data=cast("QueueState", state.data), clip_dir=task / "clips" / cid,
                          include=named.get(cid, set()) | undecidable.ids(state, task / "clips" / cid), dev_low_confidence=args.dev_low_confidence)
        if plan and plan["items"]:
            plans.append(plan)
            queued.add(cid)
    for cid in sorted(set(named) - queued):
        raise ListenError(f"{cid}: a named doubt cannot be queued (stage 3 or cut product missing)")
    summary = write_queue(out, plans, remote_for=lambda p: _adapters(f"{p['remote_dir']}/steps", args.on_media_host).remote)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def cmd_listen_import(args: argparse.Namespace) -> int:
    summary = import_labels(Path(args.task_dir), Path(args.export))
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def cmd_import_subtitles(args: argparse.Namespace) -> int:
    from .stage_impl import record_import
    from .step_import import import_redo

    task = Path(args.task_dir)
    state = ClipState.load(task / "state" / f"{args.cid}.json")
    clip_dir, src = task / "clips" / args.cid, Path(args.source_dir)
    redo = import_redo(state, clip_dir, src, decided_by=args.decided_by)
    rec = record_import(state, clip_dir, src, source=args.source, authority=args.authority, decided_by=args.decided_by)
    print(json.dumps({"cid": args.cid, "imported": rec, "redo": redo}, ensure_ascii=False))
    return 0


def cmd_resolve_dissent(args: argparse.Namespace) -> int:
    from .dissent_resolve import resolve_dissent

    task = Path(args.task_dir)
    with clip_run_lock(task / "state" / f"{args.cid}.json"):      # a running process holds the clip's state: not written under it
        print(json.dumps(resolve_dissent(task, args.cid, item=args.item, how="apply" if args.apply else "keep",
                                         by=args.by, reason=args.reason), ensure_ascii=False))
    return 0


def cmd_reselect(args: argparse.Namespace) -> int:
    task = Path(args.task_dir)
    orig = ClipState.load(task / "state" / f"{args.cid}.json")
    clip = orig.data["clip"]
    cues = load_cues(Path(clip["mac_bcut_srt"]), source_zero_ms=bcut_source_zero_ms(clip))
    result = reselect_from_counter(task_dir=task, orig=orig, cues=cues, authority=args.authority, quote=args.quote)
    print(json.dumps({"ok": result.ok, "reason": result.reason, "new_cid": result.new_cid,
                      "detail": result.detail, "chosen": result.chosen}, ensure_ascii=False))
    return 0 if result.ok else 1


def cmd_supersede(args: argparse.Namespace) -> int:
    result = supersede_candidate(task_dir=Path(args.task_dir), cid=args.cid, by=args.by, authority=args.authority,
                                 quote=args.quote, reason=args.reason)
    print(json.dumps({"ok": result.ok, "reason": result.reason, "by": result.new_cid, "detail": result.detail},
                     ensure_ascii=False))
    return 0 if result.ok else 1


def _adapters_for(on_media_host: bool) -> AdaptersFor:
    """The adapters of a clip by its remote directory (what trim_clip asks for), local or over ssh."""
    def adapters_for(remote_dir: str) -> Adapters:
        return _adapters(f"{remote_dir}/steps", on_media_host)

    return adapters_for


def cmd_trim(args: argparse.Namespace) -> int:
    task = Path(args.task_dir)
    result = trim_clip(task=task, cid=args.cid, adapters_for=_adapters_for(args.on_media_host), source_dir=args.source_dir)
    print(json.dumps({"cid": args.cid, "status": result["status"], "successor": result.get("successor"),
                      "removed_cues": sum(b - a + 1 for a, b in result.get("passed") or []),
                      "reason": result.get("reason", "")}, ensure_ascii=False))
    return {TRIM_FAILED: 2, NOT_READY: 3}.get(result["status"], 0)


def cmd_score(args: argparse.Namespace) -> int:
    task = Path(args.task_dir)
    if args.scorer:
        os.environ["MANUAL_LANE_SCORER"] = args.scorer
    truth = load_truth([Path(p) for p in args.truth])
    cids = args.cid or sorted({truth_clip_id(v) for v in truth.values()})
    clips_root = Path(args.clips_dir) if args.clips_dir else task / "clips"   # a snapshot root scores a frozen round
    # a snapshot keeps only the subtitles: the clip's whole-clip readings (truth joins, U159) come from the task's clips
    results = [score_clip(cid, clips_root, truth, Path(args.speaker_from) if args.speaker_from else None,
                          evidence_dirs=[task / "clips"]) for cid in cids]
    print(format_table(results))
    for line in error_lines(results):
        print(line)
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.tsv:   # append to a scores table (TASK-12 scores.tsv); the header is written once
        tsv = Path(args.tsv)
        head = "" if tsv.exists() and tsv.stat().st_size else "\t".join(TSV_COLUMNS) + "\n"
        with tsv.open("a", encoding="utf-8") as fh:
            fh.write(head + "\n".join(tsv_rows(results, args.label or "")) + "\n")
    return 0


def cmd_revise(args: argparse.Namespace) -> int:
    from .revise_run import revise_clip

    task = Path(args.task_dir)
    with clip_run_lock(task / "state" / f"{args.cid}.json"):      # the original is superseded: a running process must not hold it
        _require_no_pending_retitle(ClipState.load(task / "state" / f"{args.cid}.json"))
        print(revise_clip(task=task, cid=args.cid, reason=args.reason, adapters_for=_adapters_for(args.on_media_host),
                          fresh_speakers=args.fresh_speakers, fresh_cover=args.fresh_cover))
    return 0


def cmd_redo(args: argparse.Namespace) -> int:
    from .redo import redo_clip

    task = Path(args.task_dir)
    with clip_run_lock(task / "state" / f"{args.cid}.json"):      # the same lock as `run`: a running process holds the clip's state
        _require_no_pending_retitle(ClipState.load(task / "state" / f"{args.cid}.json"))
        print(json.dumps(redo_clip(task=task, cid=args.cid, start=args.start, adapters_for=_adapters_for(args.on_media_host),
                                   fresh_title=args.fresh_title),
                         ensure_ascii=False))
    return 0


def _retitle_audit(ctx: Ctx, attempt: dict[str, Any], *, passed: bool) -> None:
    """Merge this attempt and its rewind into the latest state, then append its PROCESS entry."""
    from . import stage_package
    from .runner import write_process

    fresh = ClipState.load(ctx.state.path)
    if passed:
        attempt["archived_cpa"] = [call for key in stage_package.REWIND_TITLE
                                   for call in fresh.step(key).get("cpa", [])]
        for key in stage_package.REVIEW_STATE_KEYS:
            cast("dict[str, Any]", fresh.data).pop(key, None)
        for key in stage_package.REWIND_TITLE:
            fresh.data["steps"].pop(key, None)
    fresh.data.setdefault("retitle_attempts", []).append(attempt)
    fresh.save()
    note = (f"记录 {attempt['id']}；{attempt['by']}：{attempt['reason']}；旧标题「{attempt['old']}」；"
            f"提议标题「{attempt['proposed']}」；新标题「{attempt['new']}」；{attempt['outcome']}")
    write_process(ctx, Step(6, "retitle", "人工改题", lambda _ctx: StepOutcome(True)),
                  StepOutcome(passed, note=note, cpa=attempt["cpa"], process=attempt["verdicts"]))


def _retitle_verdicts(judgments: list[dict[str, Any]]) -> list[str]:
    verdicts: list[str] = []
    for judge in judgments:
        for label, rows in (("事实", judge.get("runs") or []), ("写法", judge.get("quality") or []),
                            ("封面", [judge.get("cover") or {}])):
            verdicts.extend(f"{label} {row.get('overall', '未判')}：{'；'.join(row.get('fail_reasons') or [])}"
                            for row in rows)
    return verdicts


def cmd_retitle(args: argparse.Namespace) -> int:
    """Admit a reviewer's title after the normal gates, or record a refusal.

    Invalid arguments and a busy clip lock are not attempts and do not write attempt state;
    a busy lock still adds a PROCESS line.
    A kill between the receipt and title renames leaves a mismatch that step 8 rejects.
    After either rename, repeating the same title, reviewer and reason finishes the change and rewind.
    """
    import uuid

    from . import cover_import, stage_package, title_history, title_verdicts
    from .publication_id import publication_cid
    from .step6_title import cover_lines_on_cover

    task, cid = Path(args.task_dir), args.cid
    if not cid or cid in {".", ".."} or Path(cid).name != cid:
        raise StateError("retitle needs a plain clip id")
    if not args.title.strip() or not args.by.strip() or not args.reason.strip():
        raise StateError("retitle needs a non-empty title, reviewer and reason")
    if args.published:
        if not _use_local_host(args.on_media_host):
            raise StateError("已发布稿件改题须在发布主机使用 --on-media-host")
        from .published_retitle import run as published_retitle

        hold = task / "clips" / cid / "upload/HOLD"
        if hold.exists() or hold.is_symlink():
            raise StateError("UPLOAD_HELD：upload/HOLD 存在，不改已发布稿件")
        with clip_run_lock(task / "state" / f"{cid}.json"):
            return published_retitle(_ctx(task, cid, on_media_host=True), cid=cid, proposal=args.title,
                                     reviewer=args.by, reason=args.reason)
    entered = False
    try:
        with clip_run_lock(task / "state" / f"{cid}.json"):
            entered = True
            ctx = _ctx(task, cid, on_media_host=args.on_media_host)
            _require_no_pending_retitle(ctx.state)
            token = uuid.uuid4().hex
            title_path = ctx.clip_dir / "title/title.txt"
            old = title_path.read_text(encoding="utf-8").strip() if title_path.is_file() else ""
            attempt = {"id": token, "by": args.by.strip(), "reason": args.reason.strip(), "old": old,
                       "proposed": args.title.strip(), "new": args.title.strip(), "outcome": "", "verdicts": [],
                       "cpa": [], "archived_cpa": []}
            calls = attempt["cpa"]
            judgments: list[dict[str, Any]] = []
            try:
                if ctx.state.data["clip"].get("status") == SUPERSEDED:
                    raise StateError(f"{cid} is SUPERSEDED; retitle the replacement")
                loaded = title_acceptance.load_receipt(ctx.clip_dir)
                if loaded.status in {"corrupt", "unaccepted"}:
                    raise StateError(loaded.error)
                receipt = loaded.receipt or {}
                if receipt.get("by") == "owner" or title_verdicts.load_verdicts().approved(cid):
                    raise StateError("频道主已定标题；审稿人不能替换")
                if (receipt.get("by") in {"online", "online_kept"} or ctx.state.step("upload").get("status") == "DONE"
                        or (ctx.clip_dir / "upload/online.json").exists() or ctx.state.data.get("revised_from")):
                    raise StateError("已发布稿件改题请走只改标题的工具")
                imported = cover_import.imported_cover(ctx)
                cover = imported.get("lines") if imported is not None else cover_lines_on_cover(ctx)
                if (ctx.state.step("title_cover").get("status") != "DONE"
                        or not (ctx.clip_dir / "cover/cover.png").is_file()
                        or not isinstance(cover, list) or not cover
                        or any(not isinstance(line, str) or not line.strip() for line in cover)):
                    raise StateError("第 6 步或封面不完整，请先运行本片（run）")
                try:
                    published = title_history.published_status(ctx, publication_cid(cid))
                except (OSError, ValueError, RuntimeError) as exc:
                    raise StateError(f"无法核实发布状态，不能改题：{exc}") from exc
                if published:
                    raise StateError("已发布稿件改题请走只改标题的工具")
                skipped: list[str] = []
                changed = stage_package._title_fix(ctx, args.title, skipped, calls,
                                                   by="reviewer", reviewer=args.by.strip(), review_reason=args.reason.strip(),
                                                   call_id=f"retitle-{token}-title-judge", judgments=judgments)
                if not changed:
                    raise StateError("；".join(skipped) or "标题与现有标题相同")
                attempt["new"] = title_path.read_text(encoding="utf-8").strip()
                stage_package.forget_review(ctx.state, ctx.clip_dir)
            except Exception as exc:
                attempt["outcome"] = f"{'拒绝' if isinstance(exc, StateError) else '错误'}：{exc}"
                attempt["verdicts"] = _retitle_verdicts(judgments)
                _retitle_audit(ctx, attempt, passed=False)
                raise
            attempt["outcome"] = "通过"
            attempt["verdicts"] = _retitle_verdicts(judgments)
            _retitle_audit(ctx, attempt, passed=True)
            print(json.dumps({"cid": cid, "title": attempt["new"], "rewind": list(stage_package.REWIND_TITLE),
                              "reviewer": args.by.strip()}, ensure_ascii=False))
    except ClipRunLockError as exc:
        if not entered and (clip := task / "clips" / cid).is_dir():
            from .runner import process_text

            title_path = clip / "title/title.txt"
            old = title_path.read_text(encoding="utf-8").strip() if title_path.is_file() else ""
            note = f"{args.by.strip()}：{args.reason.strip()}；旧标题「{old}」；新标题「{args.title.strip()}」；拒绝：{exc}"
            section = process_text(Step(6, "retitle", "人工改题", lambda _ctx: StepOutcome(True)),
                                   StepOutcome(False, reason="CLIP_RUN_LOCK", note=note))
            with (clip / "PROCESS.md").open("a", encoding="utf-8") as fh:
                fh.write(section)
        raise
    return 0


def cmd_record_title_receipt(args: argparse.Namespace) -> int:
    from .title_receipt import register

    state_path = Path(args.task_dir) / "state" / f"{args.cid}.json"
    _require_no_pending_retitle(ClipState.load(state_path) if state_path.is_file() else None)

    doc = register(task=Path(args.task_dir), cid=args.cid, receipt=Path(args.receipt), adapters_for=_adapters_for(args.on_media_host))
    print(json.dumps(doc, ensure_ascii=False))
    return 0


def cmd_import_cover(args: argparse.Namespace) -> int:
    from .cover_import import import_cover, withdraw

    task = Path(args.task_dir)
    if args.withdraw:
        if args.source_dir or args.authority or not args.decided_by or not args.reason:
            raise StateError("import-cover --withdraw takes --decided-by (who withdraws) and --reason, and no --source-dir / --authority")
    elif not (args.source_dir and args.decided_by and args.authority) or args.reason:
        raise StateError("import-cover needs --source-dir, --decided-by and --authority (and no --reason: that is for --withdraw)")
    with clip_run_lock(task / "state" / f"{args.cid}.json"):      # a running process holds the clip's state: not written under it
        state = ClipState.load(task / "state" / f"{args.cid}.json")
        if state.data["clip"].get("status") == SUPERSEDED:
            raise StateError(f"{args.cid} is SUPERSEDED by {state.data['clip'].get('superseded_by')}; import the cover into the replacement")
        if args.withdraw:
            done = withdraw(state, task / "clips" / args.cid, decided_by=args.decided_by, reason=args.reason)
            print(json.dumps({"cid": args.cid, "withdrawn_cover": done,
                              "note": "step 6 and the steps after it are forgotten; the next `run` draws the cover itself"}, ensure_ascii=False))
            return 0
        rec = import_cover(state, task / "clips" / args.cid, Path(args.source_dir), decided_by=args.decided_by, authority=args.authority)
    print(json.dumps({"cid": args.cid, "imported_cover": rec}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="manual_lane")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--selection", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--bcut-srt", "--mac-bcut-srt", dest="mac_bcut_srt", required=True,
                   help="the whole recording's original BCUT subtitle file (--mac-bcut-srt is the old name)")
    p.add_argument("--bcut-source-zero-ms", type=int, default=DEFAULT_BCUT_SOURCE_ZERO_MS,
                   help="source-recording time corresponding to BCUT file zero (default: 0)")
    p.add_argument("--remote-root", default=None,
                   help="the session's work directory on the media host (default: <work_root>/<recording date>)")
    p.add_argument("--source-dir", default=None,
                   help="where the clip's recording is on the media host; recorded in the clip (default: found at step 2)")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("discover", help="recordings of a day -> candidates -> clips: inventory, whole-recording subtitles, "
                       "selection, then `init` of every chosen candidate (repeatable; ledger in <task>/discover/ledger.json)")
    add_discover_arguments(p)
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("auto", help="one unattended round: discover the new recording days, then run every unfinished clip of "
                       "the task on; a clip that stopped three rounds in a row at the same place is left for someone to look at")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.add_argument("--upload", action="store_true", help="also run step 10 under the owner's standing rule (lane_rules upload.authorization) "
                   "- while PUBLISH_PAUSED is set, only continue human-released first publications waiting for the platform")
    p.set_defaults(func=cmd_auto)

    p = sub.add_parser("compile", help="same-session theme compilation: select, cut, join, then init")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--theme", required=True, help="the compilation's theme, given to CPA as is")
    p.add_argument("--recording", action="append", required=True, metavar="NAME=BCUT_SRT[@ZERO_MS]",
                   help="one recording of the session and its original BCUT file, in recording order (repeatable); "
                        "ZERO_MS is the recording time at the BCUT file's zero (as init's --bcut-source-zero-ms; "
                        "default 0)")
    p.add_argument("--source-dir", default=None,
                   help="where the recordings are on the media host (default: <session work directory>/sources)")
    p.add_argument("--remote-root", default=None,
                   help="the work directory on the media host; the joined file goes to its sources/ "
                        "(default: <work_root>/<recording date>)")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.set_defaults(func=cmd_compile)

    p = sub.add_parser("run")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", action="append", default=None,
                   help="the clip to run; repeat it to run several clips side by side (each with its own log file)")
    p.add_argument("--cids-file", default=None, help="more clips to run, one per line")
    p.add_argument("--until", type=int, default=None)
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.add_argument("--upload", action="store_true", help="also run step 10; requires --quote (维护者's words)")
    p.add_argument("--quote", default=None)
    p.add_argument("--trim", dest="trim", action="store_true", default=True,
                   help="after the speaker step, cut unrelated topics and thanks out of the clip (as `trim`); when that makes "
                        "a new clip the later steps run on it.  On by default (owner 2026-11-14)")
    p.add_argument("--no-trim", dest="trim", action="store_false", help="leave the mid-clip cut out")
    p.add_argument("--refresh-guests", action="store_true",
                   help="first redo the clip from the speaker step when the day's list of who is in the call has gained "
                        "people since the clip was named from it (every `auto` round does this; an uploaded clip is left)")
    p.add_argument("--source-dir", default=None,
                   help="where the clip's recording is on the media host when its state records none (default: <its work "
                        "directory>/sources); the directory it is found in is recorded in the clip")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("preflight", help="before the first clip: every file and host tool the steps need, checked once "
                       "(changes nothing, calls no model)")
    p.add_argument("--local-only", action="store_true", help="only the channel's files; do not contact the media host")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("status", help="the step table of one clip; without --cid, the discovery ledger and the clips of the task")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", default=None)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("review-streak", help="broadcasts in a row that went online with nothing to change (owner 2026-11-23: "
                       "10 such earn unattended upload); counted from the channel's review_findings.jsonl and the task's uploads")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--markdown", action="store_true", help="print the account as a table for people instead")
    p.set_defaults(func=cmd_review_streak)

    p = sub.add_parser("listen-queue")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--on-media-host", action="store_true", help="cut listening excerpts on this media host")
    p.add_argument("--dev-low-confidence", action="store_true",
                   help="development only: also queue the doubts CPA marked 低把握 (the final version does not)")
    p.add_argument("--out", default=None)
    p.add_argument("--cid", action="append", default=None, help="limit the page to these candidates (repeatable)")
    p.add_argument("--doubt", action="append", default=None, metavar="CID:DOUBT_ID",
                   help="also queue this doubt even if its state is not UNRESOLVED (repeatable)")
    p.set_defaults(func=cmd_listen_queue)

    p = sub.add_parser("listen-import")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--export", required=True)
    p.set_defaults(func=cmd_listen_import)

    p = sub.add_parser("import-subtitles", help="a hand push's decided subtitles and speakers become step 3's input")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--source-dir", required=True, help="the push for this clip: subs/final.srt, speaker/speaker.srt, "
                   "subs/review.tsv, subs/cut.srt (the owner's 删 marks), boundary/decision.json")
    p.add_argument("--source", required=True, help="the push's name, e.g. manual-push-r2")
    p.add_argument("--authority", required=True, help="the authority for using it (e.g. U130)")
    p.add_argument("--decided-by", choices=["owner"], default=None,
                   help="owner: the channel owner decided these subtitles himself; the review only records objections")
    p.set_defaults(func=cmd_import_subtitles)

    p = sub.add_parser("resolve-dissent", help="dispose of one review objection to what the owner edited (step 9 / REVIEW.md)")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--item", type=int, required=True, help="the objection's number in REVIEW.md / state dissent")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--keep", action="store_true", help="the owner's writing stands")
    how.add_argument("--apply", action="store_true", help="take the review's proposal (text or speaker): an owner-authorised "
                     "edit of the import; steps 3+ run again")
    p.add_argument("--by", required=True, help="who decided")
    p.add_argument("--reason", required=True, help="on what grounds")
    p.set_defaults(func=cmd_resolve_dissent)

    p = sub.add_parser("reselect")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True, help="the original candidate")
    p.add_argument("--from-counter", action="store_true", required=True,
                   help="the only mode: window = CPA's last cut recorded in the original's boundary step")
    p.add_argument("--authority", required=True)
    p.add_argument("--quote", required=True)
    p.set_defaults(func=cmd_reselect)

    p = sub.add_parser("supersede")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--authority", required=True)
    p.add_argument("--quote", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_supersede)

    p = sub.add_parser("trim", help="cut unrelated topics and thanks out of a finished clip into a new clip (original superseded)")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True, help="a plain clip whose subtitles (step 3) and speakers (step 4) are done")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.add_argument("--source-dir", help="where the clip's recording is on the media host when its state records none "
                   "(default: <its work directory>/sources); the directory it is found in is recorded in the clip")
    p.set_defaults(func=cmd_trim)

    p = sub.add_parser("score")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--truth", action="append", required=True, help="truth labels JSON (repeatable)")
    p.add_argument("--cid", action="append", default=None, help="clips to score (default: every clip in truth)")
    p.add_argument("--speaker-from", default=None,
                   help="JSON {truth_id: speaker} overriding the pipeline speaker (e.g. a prefill baseline)")
    p.add_argument("--out", default=None, help="write per-cue rows and summaries as JSON")
    p.add_argument("--clips-dir", default=None, help="score a frozen snapshot root <root>/<cid>/ instead of task clips")
    p.add_argument("--tsv", default=None, help="append one row per clip and a TOTAL row (cer_whole first) to this TSV")
    p.add_argument("--label", default=None, help="the label column of the TSV rows (e.g. epoch and set)")
    p.add_argument("--scorer", choices=SCORER_VERSIONS, default=None,
                   help="scoring definition (v4: v3 with the lone-character rule on both sides; v3: v2 without fillers; v1 = frozen TASK-5)")
    p.set_defaults(func=cmd_score)

    p = sub.add_parser("revise", help="redo a published clip in a successor clip of the same manuscript (original superseded)")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True, help="a clip the registry holds as published (not superseded)")
    p.add_argument("--reason", required=True, help="why it is revised (kept in the original's supersede record)")
    p.add_argument("--fresh-speakers", action="store_true", help="do not take over the speakers: step 4 decides them again")
    p.add_argument("--fresh-cover", action="store_true",
                   help="draw a new cover even when the title stays (default: a revision keeps the published cover)")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.set_defaults(func=cmd_revise)

    p = sub.add_parser("redo", help="forget a step and the steps that depend on it so `run` makes them again; a joined source is rebuilt")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--from", dest="start", required=True, help="the step to start from: its name (title_cover) or number (6)")
    p.add_argument("--fresh-title", action="store_true",
                   help="clear the accepted title receipt and title cache so step 6 generates a new title instead of keeping the accepted one")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.set_defaults(func=cmd_redo)

    p = sub.add_parser("retitle", help="admit a reviewer's title through the normal title gates")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--title", required=True, help="the whole title or its body")
    p.add_argument("--by", required=True, help="the reviewer's name")
    p.add_argument("--reason", required=True, help="why the reviewer proposes this title")
    p.add_argument("--published", action="store_true", help="edit a published manuscript and verify the live title")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.set_defaults(func=cmd_retitle)

    p = sub.add_parser("record-title-receipt", help="register the title-only edit receipt of a published manuscript for its successors")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True, help="the manuscript's clip or any successor of it (_trim, _r<N>); its latest successor's "
                   "title/title.txt must be the title the receipt gave")
    p.add_argument("--receipt", required=True, help="the title-repair receipt (status VERIFIED_TITLE_ONLY), an absolute path")
    p.add_argument("--on-media-host", action="store_true", help="run controller and media work on the media host")
    p.set_defaults(func=cmd_record_title_receipt)

    p = sub.add_parser("import-cover", help="a push's finished cover becomes step 6's cover as it is; step 6 and later run again")
    p.add_argument("--task-dir", required=True)
    p.add_argument("--cid", required=True)
    p.add_argument("--source-dir", help="the push: cover/cover.png (1920x1080 PNG) and cover/cover.json "
                   '({"lines": [...], "decided_by": "owner"|"push", "authority": "...", "note": ""})')
    p.add_argument("--decided-by", choices=["owner", "push"], help="who decided this cover (with --withdraw: who withdraws it)")
    p.add_argument("--authority", help="the basis for using it")
    p.add_argument("--withdraw", action="store_true", help="take the clip's decided cover back (needs --decided-by and --reason): "
                   "step 6 and later are forgotten and the next run draws the cover itself")
    p.add_argument("--reason", help="why the decided cover is withdrawn (with --withdraw)")
    p.set_defaults(func=cmd_import_cover)
    return with_realign_cues(parser)


RUN_ERRORS = (StateError, UploadNotAuthorized, ListenError, ValueError, OSError)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if getattr(args, "task_dir", None):      # recorded paths are absolute, wherever the command was typed
            args.task_dir = bind_task_work_root(args.task_dir)   # absolute; a task outside production keeps its records in its own work root
        return cast(Callable[[argparse.Namespace], int], args.func)(args)
    except RUN_ERRORS as exc:
        print(f"error: {exc}")
        return 2
