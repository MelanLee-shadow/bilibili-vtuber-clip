"""Deterministic per-question workflow. No clock, filesystem or provider I/O.

Receipts are content-addressed references. Their authority is checked by the
shell's original consumers, both before an event and during cold replay.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Literal

from .finding_lifecycle import State as State, ContractRejection  # noqa: F401
from .jingting_chunker import parse_srt_cues


class ClosureContractError(ContractRejection):
    """A declared workflow contract rejection, never an inferred program bug."""
    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code.split(':',1)[0]


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def valid_sha(value: str) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


@dataclass(frozen=True)
class FindingKey:
    physical: str
    materials: str


@dataclass(frozen=True)
class CueVersion:
    cue: int
    text_sha256: str


@dataclass(frozen=True)
class TaskSpec:
    key: FindingKey
    scope_cues: tuple[int, ...]
    local_text_sha256: str
    finding_ref: str
    check_ref: str
    materials_ref: str
    origin_check_ref: str = ""
    presence: Literal['PRESENT','ABSENT'] = 'PRESENT'
    projection_ref: str = ''
    applied_ruling_ref: str = ''


@dataclass(frozen=True)
class Task:
    spec: TaskSpec
    state: State = State.AWAITING_EVIDENCE
    ruling_ref: str = ""
    nomination: TaskSpec | None = None


@dataclass(frozen=True)
class ClosedFinding:
    key: FindingKey
    ruling_ref: str


@dataclass(frozen=True)
class Patch:
    work_id: str
    key: FindingKey
    ruling_ref: str
    before_sha256: str
    after_sha256: str
    start: int
    before: str
    after: str
    repair_ref: str


@dataclass(frozen=True)
class Start:
    kind: Literal["start"] = "start"


@dataclass(frozen=True)
class ScanCompleted:
    work_id: str
    findings: tuple[TaskSpec, ...]
    coverage: tuple[CueVersion, ...]
    lane_refs: tuple[str, ...]
    rebased: tuple[TaskSpec, ...] = ()
    kind: Literal["scan_completed"] = "scan_completed"


@dataclass(frozen=True)
class ReviewCompleted:
    work_id: str
    spec: TaskSpec
    state: State
    receipt_ref: str
    kind: Literal["review_completed"] = "review_completed"


@dataclass(frozen=True)
class PatchCompleted:
    work_id: str
    patch: Patch
    findings: tuple[TaskSpec, ...]
    kind: Literal["patch_completed"] = "patch_completed"


@dataclass(frozen=True)
class Confirmed:
    work_id: str
    output_sha256: str
    receipt_ref: str
    kind: Literal["confirmed"] = "confirmed"


@dataclass(frozen=True)
class TextReady:
    work_id: str
    output_sha256: str
    receipt_ref: str
    kind: Literal["text_ready"] = "text_ready"


@dataclass(frozen=True)
class InputsAdvanced:
    work_id: str
    receipt_ref: str
    findings: tuple[TaskSpec, ...]
    kind: Literal['inputs_advanced'] = 'inputs_advanced'


@dataclass(frozen=True)
class WorkFailed:
    work_id: str
    receipt_ref: str
    state: State = State.CALL_FAILURE
    kind: Literal["work_failed"] = "work_failed"


@dataclass(frozen=True)
class PrefetchCompleted:
    work_id: str
    receipt_refs: tuple[str, ...]
    kind: Literal["prefetch_completed"] = "prefetch_completed"


def cue_versions(text: str) -> tuple[CueVersion, ...]:
    return tuple(CueVersion(i, sha(c.text)) for i, c in enumerate(
        (cue for cue in parse_srt_cues(text) if cue.text.strip()), 1))


def local_text_sha(text: str, scope: tuple[int, ...]) -> str:
    cues = [c for c in parse_srt_cues(text) if c.text.strip()]
    if (type(scope) is not tuple or not scope or any(type(i) is not int for i in scope)
            or scope != tuple(sorted(set(scope))) or any(i < 1 or i > len(cues) for i in scope)):
        raise ClosureContractError("FINDING_CLOSURE_SCOPE_INVALID")
    return sha(json.dumps([(i, cues[i-1].start_ms, cues[i-1].end_ms, cues[i-1].text)
                           for i in scope], ensure_ascii=False, separators=(",", ":")))


def task_closed(task: Task) -> bool:
    return (task.spec.presence=='PRESENT' and task.state==State.KEEP) or (task.spec.presence=='ABSENT'
        and task.state==State.EDIT_REVIEW and valid_sha(task.spec.projection_ref)
        and valid_sha(task.ruling_ref) and task.ruling_ref==task.spec.applied_ruling_ref)


def local_content_sha(text: str, scope: tuple[int,...]) -> str:
    local_text_sha(text,scope)
    cues=[c for c in parse_srt_cues(text) if c.text.strip()]
    return sha(json.dumps([(cues[i-1].start_ms,cues[i-1].end_ms,cues[i-1].text) for i in scope],
                         ensure_ascii=False,separators=(',',':')))
