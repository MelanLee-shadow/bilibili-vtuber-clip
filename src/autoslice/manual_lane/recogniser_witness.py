"""Step 3's side of recogniser_health: the stops it raises and what it records about a clip's recogniser sources.

A pass whose own hand-over was wrong, or whose remote tool failed twice, stops the step with a reason of its own
(RecogniserHandoffError, AsrWindowToolFailed; runner.StepStopped).  A provider that failed on its side does not stop the clip:
every call of a clip is tallied into `subs/recogniser-health.json`, and at the end of step 3 a source that was asked and never
heard is written to the step's PROCESS, to the clip's state (`recogniser_silent`) and to the task directory's
`recogniser-health/<source>.json`, which the monitor reads for the production task (scripts/slice_monitor_reports).
The task directory is the clip's own (state and clips live under it), so a sandbox's records never reach production's."""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import recogniser_health as rh
from .runner import Ctx, StepStopped

_LOCK = threading.Lock()          # window passes and the whole-clip witness of one clip may end at once


class RecogniserHandoffError(StepStopped):
    """The tool's own client refused what we handed it, or our code raised an error that is neither the client's nor the
    network's (recogniser_health.ours): our fault, not a recogniser that heard nothing."""
    reason = "RECOGNISER_HANDOFF_ERROR"

    def __init__(self, label: str, found: rh.Handoff) -> None:
        super().__init__(f"{label}: {found['reason_code']}: {found['message']} ({found['records']} records, windows {found['wins']})")


class AsrWindowToolFailed(StepStopped):
    """The window recognition tool itself failed (exit code, or no DONE line) on both tries."""
    reason = "ASR_WINDOW_TOOL_FAILED"

    def __init__(self, label: str, rc: int, tail: str) -> None:
        super().__init__(f"window ASR pass {label}: remote tool failed twice (rc {rc}): {tail}")


def _path(ctx: Ctx) -> Path:
    return ctx.clip_dir / "subs/recogniser-health.json"


def _read(ctx: Ctx) -> dict[str, rh.Health]:
    path = _path(ctx)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _write(path: Path, text: str) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def note(ctx: Ctx, rows: Iterable[tuple[str, str, str | None] | tuple[str, str, str | None, Mapping[str, Any] | None]]) -> None:
    """Tally calls (provider, status, reason_code[, detail]) into the clip's file."""
    with _LOCK:
        health = _read(ctx)
        for item in rows:
            provider, status, reason = item[0], item[1], item[2]
            detail = item[3] if len(item) >= 4 else None
            rh.tally(health, provider, status, reason, detail=detail)
        _path(ctx).parent.mkdir(parents=True, exist_ok=True)
        _write(_path(ctx), json.dumps(health, ensure_ascii=False, indent=1))


def settle(ctx: Ctx, process: list[str]) -> None:
    """End of step 3: the clip's tally goes to its task directory (the latest clip that asked each source), a source that
    was asked and never heard goes to PROCESS and to the clip's state.  A failed write is the local disk's: it raises."""
    health = _read(ctx)
    cid = ctx.state.data["clip"]["cid"]
    records = ctx.clip_dir.parent.parent / rh.HEALTH_DIR          # <task>/clips/<cid> -> <task>
    records.mkdir(parents=True, exist_ok=True)
    for name, row in sorted(health.items()):
        _write(records / f"{name}.json", json.dumps({**row, "cid": cid}, ensure_ascii=False))
    if line := rh.process_line(health):
        process.append(line)
    quiet = rh.silent(health)
    if quiet or "recogniser_silent" in ctx.state.data:
        ctx.state.data["recogniser_silent"] = quiet
        ctx.state.save()
