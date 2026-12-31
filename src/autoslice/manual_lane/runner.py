"""Step runner: steps start when their dependencies are done, resume by products, stop on a tool failure, explicit upload
switch, rewind on revision.

Without a dependency table the steps are a chain in list order (the serial run).  With one (stages.DEPENDS) a step starts
as soon as the steps it depends on are done, so steps that do not depend on each other run at once, in threads (a step is
mostly waiting for a remote command or a model).  The result is the serial one: the same state file, products and
PROCESS.md (each step's section is written when it ends but held back until every earlier step of the list has ended, so
the file keeps list order), and the same verdict.  When a step fails the steps already running finish, nothing new starts,
and the failure reported is the one with the lowest step number.

A step is skipped on resume only when the state records it DONE and every product it recorded still exists.
A step stops only when a tool fails or input is missing; judgements made by
CPA are adopted as they are.  A step may ask to rewind (StepOutcome.rewind): the named steps are forgotten and the
run continues from the earliest of them, so the affected stages are produced again.  state.rewind records who asked
and for which steps; the asking step sees it when it runs again, and any step outside that set running in between
drops the record (the products are no longer the rebuild the step asked for).
"""

from __future__ import annotations

import datetime as dt
import logging
import traceback
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from . import cost_summary, suspend
from .adapters import Adapters
from .config import SessionBlock
from .input_guard import INPUT_UNREADABLE, InputUnreadable
from .parallel import slot
from .state import ClipState, CpaEvent, is_recut_pending
from .task_root import confine

UPLOAD_STEP = 10


class UploadNotAuthorized(RuntimeError):
    """Raised when --upload is requested without an 维护者 authorization quote."""


class StepStopped(Exception):
    """A step that cannot go on and knows why: raised from any depth, it ends the step with `reason` (not the crash
    boundary's STEP_EXCEPTION:<name>), so it reads like a failure the step returned.  Not a RuntimeError/ValueError/OSError, so
    no caller's narrower `except` takes it for a failed lookup.  The clip is run again by the next round (auto_run.pending)."""

    reason = "STEP_STOPPED"


@dataclass
class StepOutcome:
    ok: bool
    reason: str = ""                                      # set only when a tool failed or an input is missing
    products: dict[str, str] = field(default_factory=dict)  # name -> local path; resume checks these exist
    cpa: list[CpaEvent] = field(default_factory=list)
    note: str = ""
    process: list[str] = field(default_factory=list)      # what CPA said and what was adopted (PROCESS.md)
    rewind: tuple[str, ...] = ()                          # step keys to forget; the run continues from the earliest
    skip_process_record: bool = False                     # an unchanged wait has nothing new to append


@dataclass
class Ctx:
    state: ClipState
    session: SessionBlock
    clip_dir: Path          # Mac-side clip directory: products, CPA records, PROCESS.md
    remote_dir: str         # OCI3 working directory for this clip
    adapters: Adapters
    source_dir: str | None = None   # this run's --source-dir: looked in after the clip's recorded directory (source_read)
    unattended: bool = False        # explicitly set by auto; a human run may record a first-publication release
    continue_released: bool = False # paused auto round: only the manifest released by the human may be sent
    upload_quote: str | None = None # a hand run's --quote (set by run_clip): the words step 10 sends and records as its authorization


@dataclass(frozen=True)
class Step:
    number: int
    key: str
    title: str
    run: Callable[[Ctx], StepOutcome]


@dataclass
class RunReport:
    passed: list[int] = field(default_factory=list)
    reused: list[int] = field(default_factory=list)
    rewinds: list[str] = field(default_factory=list)
    stopped_at: int | None = None
    reason: str = ""
    halted_before_upload: bool = False


def check_upload_request(upload: bool, quote: str | None) -> None:
    if upload and not (quote or "").strip():
        raise UploadNotAuthorized("--upload requires a non-empty 维护者 authorization quote (--quote)")


def _review_needs_wide_reentry(state: ClipState, clip_dir: Path) -> bool:
    from . import wide_held

    return wide_held.needs_asr_reentry(state, clip_dir)


def _products_exist(state: ClipState, key: str) -> bool:
    if (state.data.get("cover_retry") or {}).get("pending_by") == key:
        return False
    if key == "review" and (state.data.get("review") or {}).get("rebuild"):
        return False
    products = state.step(key).get("products") or {}
    return all(Path(p).exists() for p in products.values())


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def process_text(step: Step, outcome: StepOutcome, rerun_for: Step | None = None) -> str:
    """One step's section of PROCESS.md: what was done, what CPA said, what was adopted.  PROCESS.md only grows, so a
    step run again because a later step asked for it says so (#57: otherwise step 5 seems to follow step 9)."""
    status = "完成" if outcome.ok else f"停止（{outcome.reason}）"
    if outcome.ok and outcome.rewind:
        status += f"，回退重跑 {','.join(outcome.rewind)}"
    if rerun_for is not None:
        status += f"（第 {rerun_for.number} 步{rerun_for.title}要求回退后重跑）"
    lines = [f"\n## 步骤 {step.number} · {step.title} · {status} · {_stamp()}", ""]
    if outcome.note:
        lines.append(f"做了什么：{outcome.note}")
    for call in outcome.cpa:
        # TASK-37: `effort` is the text-call thinking tier.  The cover's image edits and vision readings are made by
        # pick_frame.py / cover_candidates.py on OCI3, not through _ask_cpa: they are not text calls and have no tier,
        # so the line says that instead of implying nobody registered them.
        tier = call.get("effort") or ("非文本调用（无思考档位）" if call.get("kind") else "未记录")
        fb = f"（{call['fallback_note']}）" if call.get("fallback_note") else ""
        lines.append(f"- CPA 调用 `{call.get('call_id')}`：模型 {call.get('model')}{fb}，"
                     f"档位 {tier}，返回码 {call.get('rc')}，"
                     f"耗时 {call.get('elapsed_s')} s")
        if call.get("effort_note"):
            # TASK-37 (U168): a purpose nobody registered ran at the default tier — say so, never silently
            lines.append(f"- {call['effort_note']}")
    lines.extend(f"- {item}" for item in outcome.process)
    return "\n".join(lines) + "\n"


def _append_process(ctx: Ctx, text: str) -> None:
    path = ctx.clip_dir / "PROCESS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text)


def write_process(ctx: Ctx, step: Step, outcome: StepOutcome) -> None:
    """PROCESS.md: a human-readable record of each step: what was done, what CPA said, what was adopted."""
    _append_process(ctx, process_text(step, outcome))
    cost_summary.refresh_process(ctx.state.path, ctx.clip_dir, remote=ctx.adapters.remote)


def _needs(steps: Sequence[Step], deps: Mapping[int, Sequence[int]] | None) -> list[set[int]]:
    """Per list index, the list indexes it waits for.  No table: each step waits for the one before it."""
    if deps is None:
        return [{i - 1} if i else set() for i in range(len(steps))]
    index = {step.number: i for i, step in enumerate(steps)}
    out: list[set[int]] = []
    for i, step in enumerate(steps):
        if step.number not in deps:
            raise ValueError(f"step {step.number} has no dependency declaration")
        for dep in deps[step.number]:
            if dep not in index or index[dep] >= i:
                raise ValueError(f"step {step.number} depends on {dep}, which is not an earlier step of the list")
        out.append({index[dep] for dep in deps[step.number]})
    return out


def _execute(ctx: Ctx, step: Step, gate: str | None) -> StepOutcome:
    """Run one step and record it in the state (in the step's thread).  A crash is a tool failure with its traceback."""
    state = ctx.state
    with state.lock:
        pending = state.data.get("rewind")
        if pending and step.key not in pending.get("steps", ()):
            # a step outside the rebuild a step asked for is running: whatever that step kept about the rebuild
            # (the review's adopted fixes) no longer describes the products, so it is dropped
            state.data.pop("rewind", None)
            state.save()
    marked = suspend.attempts(state, step.key)
    try:
        with slot(gate) if gate else nullcontext():
            if (ctx.state.data.get("cover_retry") or {}).get("pending_by") == step.key:
                from .cover_rewind import resume
                outcome = resume(ctx)
            else:
                from .subtitle_models import running
                with running(step.key):
                    outcome = step.run(ctx)
            if (step.key == "title_cover" and not outcome.ok and outcome.reason == "COVER_LAYOUTS_EXHAUSTED"
                    and (ctx.state.data.get("cover_retry") or {}).get("active")):
                from .cover_rewind import request
                outcome = request(ctx, outcome.note, by=step.key, cpa=outcome.cpa, process=outcome.process)
    except suspend.StepSuspended as wait:      # the step waits for a model channel: not a crash, not a failure of the clip
        outcome = suspend.outcome(ctx, step.key, wait.cause, wait.detail, not_before=wait.not_before)
    except InputUnreadable as exc:             # a check's input could not be read: the step stops, naming it
        outcome = StepOutcome(False, reason=INPUT_UNREADABLE, note=str(exc))
    except StepStopped as exc:                 # the step stopped itself from below its own return (e.g. a tool pass it cannot do without)
        outcome = StepOutcome(False, reason=exc.reason, note=str(exc))
    except Exception as exc:  # noqa: BLE001 - the runner's crash boundary: any crash of a step is a tool
        # failure, recorded with its traceback, and the clip stops there (never swallowed)
        ctx.clip_dir.mkdir(parents=True, exist_ok=True)
        trace = ctx.clip_dir / f"error-step{step.number}.txt"
        trace.write_text(traceback.format_exc(), encoding="utf-8")
        outcome = StepOutcome(False, reason=f"STEP_EXCEPTION:{type(exc).__name__}",
                              note=f"{exc!s:.300} (traceback: {trace})")
    state.record(step.key, ok=outcome.ok, reason=outcome.reason, products=outcome.products,
                 cpa=outcome.cpa, note=outcome.note)
    if outcome.ok:
        suspend.clear(state, step.key)
    elif not outcome.reason.startswith(suspend.REASON) and (cause := suspend.cause_of(outcome.cpa)):
        # a model call the channels could not answer ended the step (step_io._ask_cpa): it waits, its own reason stays
        # (a step that already suspended itself in this run has been marked once; not again)
        if suspend.attempts(state, step.key) == marked:
            suspend.mark(state, step.key, cause=cause, detail=outcome.reason or outcome.note)
    return outcome


class _Schedule:
    """One run of run_clip: which steps are settled, which are running, the PROCESS.md sections waiting for their turn."""

    def __init__(self, ctx: Ctx, steps: Sequence[Step], needs: list[set[int]], last: int, *, upload: bool,
                 gates: Mapping[int, str], progress: Callable[[Step, str, StepOutcome | None], None] | None):
        self.ctx, self.order, self.needs, self.last = ctx, steps, needs, last
        self.upload, self.gates, self.progress = upload, gates, progress
        self.report = RunReport()
        self.settled: set[int] = set()       # done in this run or reused: what later steps may start after
        self.ended: set[int] = set()         # settled, or ended in a failure / rewind request
        self.running: dict[Future[StepOutcome], int] = {}
        self.events: list[tuple[int, int, str, int]] = []    # (round, list index, "passed"/"reused", number)
        self.held: dict[int, str] = {}       # PROCESS.md sections waiting for the earlier steps of the list
        self.failures: list[tuple[int, str]] = []
        self.rewind: tuple[int, StepOutcome] | None = None
        self.halted = False
        self.round = 0

    @property
    def stopping(self) -> bool:
        return bool(self.failures) or self.halted or self.rewind is not None

    def launch_ready(self, pool: ThreadPoolExecutor) -> None:
        """Reuse the done steps and start the others whose dependencies are settled, in list order."""
        state = self.ctx.state
        busy = set(self.running.values())
        for i in range(self.last + 1):
            if i in self.settled or i in busy or not self.needs[i] <= self.settled:
                continue
            step = self.order[i]
            if step.number == UPLOAD_STEP and not self.upload:
                self.report.halted_before_upload = self.halted = True
                return
            if (state.step(step.key).get("status") == "DONE" and _products_exist(state, step.key)
                    and not (step.key == "cut" and is_recut_pending(state.data))
                    and not (step.key == "review" and _review_needs_wide_reentry(state, self.ctx.clip_dir))):
                self.events.append((self.round, i, "reused", step.number))
                self.settled.add(i)
                self.ended.add(i)
                continue
            if self.progress:
                self.progress(step, "start", None)
            self.running[pool.submit(_execute, self.ctx, step, self.gates.get(step.number))] = i

    def collect(self, finished: Iterable[Future[StepOutcome]]) -> None:
        state = self.ctx.state
        for future in sorted(finished, key=lambda f: self.running[f]):
            i = self.running.pop(future)
            step, outcome = self.order[i], future.result()
            if self.progress:
                self.progress(step, "end", outcome)
            pending = state.data.get("rewind") or {}
            asked = step.key in pending.get("steps", ())
            if not outcome.skip_process_record:
                self.held[i] = process_text(step, outcome, next((s for s in self.order if s.key == pending.get("by")),
                                                                None) if asked else None)
            self.ended.add(i)
            if not outcome.ok:
                self.failures.append((step.number, outcome.reason))
            elif outcome.rewind:
                self.rewind = self.rewind or (i, outcome)
            else:
                with state.lock:
                    if step.key == "review" and (retry := state.data.get("cover_retry")):
                        retry["active"] = False
                        state.save()
                    if state.data.get("rewind", {}).get("by") == step.key:   # the asking step ran again: rebuild done
                        state.data.pop("rewind", None)
                        state.save()
                self.events.append((self.round, i, "passed", step.number))
                self.settled.add(i)

    def apply_rewind(self) -> None:
        """The asking step has ended and nothing else runs: forget the named steps and continue from the earliest."""
        assert self.rewind is not None
        asking, outcome = self.rewind
        targets = [i for i, s in enumerate(self.order) if s.key in outcome.rewind]
        state = self.ctx.state
        with state.lock:
            for key in outcome.rewind:
                state.data["steps"].pop(key, None)
            state.data["rewind"] = {"by": self.order[asking].key, "steps": list(outcome.rewind)}
            if (retry := state.data.get("cover_retry")) and retry.get("pending_by") == self.order[asking].key:
                retry.pop("pending_by", None)
                retry.pop("pending_cpa", None)
                retry.pop("pending_process", None)
            state.save()
        self.report.rewinds.extend(outcome.rewind)
        self.flush(final=True)
        restart = min(targets)
        keep = {i for i in self.settled if i < restart}
        kept_ended = {i for i in self.ended if i < restart}
        if asking < restart:        # it is not run again, and not counted as passed (as in the serial run)
            keep.add(asking)
            kept_ended.add(asking)
        self.settled, self.ended = keep, kept_ended
        self.rewind, self.round = None, self.round + 1

    def flush(self, final: bool = False) -> None:
        """Write the held PROCESS.md sections in list order; one waits while an earlier step may still produce its own."""
        busy = set(self.running.values())
        for i in sorted(self.held):
            if not final and any(j < i and j not in self.ended and (j in busy or not self.stopping) for j in range(i)):
                break
            _append_process(self.ctx, self.held.pop(i))

    def finish(self) -> RunReport:
        self.flush(final=True)
        self.events.sort(key=lambda e: e[:2])
        self.report.passed = [number for _r, _i, kind, number in self.events if kind == "passed"]
        self.report.reused = [number for _r, _i, kind, number in self.events if kind == "reused"]
        if self.failures:
            self.report.stopped_at, self.report.reason = min(self.failures)
        return self.report


def run_clip(ctx: Ctx, steps: Sequence[Step], *, until: int | None = None,
             upload: bool = False, quote: str | None = None,
             deps: Mapping[int, Sequence[int]] | None = None, gates: Mapping[int, str] | None = None,
             progress: Callable[[Step, str, StepOutcome | None], None] | None = None) -> RunReport:
    """Run the clip's steps (see the module docstring).  `until` is the last step to run, as in the list order;
    `gates` names, per step number, the concurrency row bounding how many clips run that step at once; `progress` is
    told ("start", step, None) and ("end", step, outcome) from the calling thread."""
    check_upload_request(upload, quote)
    confine(ctx.remote_dir, "the clip's remote work directory")      # every remote write of a step derives from it: before the first step
    if upload and not ctx.unattended:       # the standing rule is the unattended round's authorization; a hand run's is its own words
        ctx.upload_quote = (quote or "").strip()
    order = list(steps)
    last = next((i for i, s in enumerate(order) if s.number == until), len(order) - 1)
    run = _Schedule(ctx, order, _needs(order, deps), last, upload=upload, gates=gates or {}, progress=progress)
    with ThreadPoolExecutor(max_workers=max(1, last + 1), thread_name_prefix="lane-step") as pool:
        while True:
            if not run.stopping:
                run.launch_ready(pool)
            if run.running:
                finished, _ = wait(list(run.running), return_when=FIRST_COMPLETED)
                run.collect(finished)
                run.flush()
            elif run.rewind is not None and not run.failures:    # a failure stops the clip; the rewind is not carried out
                run.apply_rewind()
            else:
                break
    report = run.finish()
    cost_summary.refresh_process(ctx.state.path, ctx.clip_dir, remote=ctx.adapters.remote)
    try:
        logging.getLogger(__name__).info("%s", cost_summary.daily_paid_line(ctx.state.path.parent.parent, remote=ctx.adapters.remote))
    except Exception as exc:  # noqa: BLE001 - the daily line is a log only; it cannot stop a recorded clip
        logging.getLogger(__name__).warning("当日付费合计未记录 (%s)", type(exc).__name__)
    return report
