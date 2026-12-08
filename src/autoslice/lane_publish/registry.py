"""The publication registry (which package is which published BV), the dispatch ledger, and the lock they are written under.

There is one registry for the channel, the one every other reader uses (publication_registry.load_publication_registry: the
channel's registry asset with the host's runtime overlay `state/publication_registry.runtime.v1.json` merged over it).  This
module reads that view and writes its rows into that overlay, in its row shape (publication_state_projection
.validate_runtime_registry_entry is run on every row before it is written, under the same reconciliation lock the older
upload tool takes), so a BV published or repaired by either tool is one row both see.

A row: {candidate_id (the package name), recording_date, bvid, status: "published", publication_reconciliation:
{schema_version, status, candidate_id, recording_date, bvid, aid, cid, title, authority: {path, sha256, bytes}, reconciled_at}}.
`authority` binds the receipt the lane's receipt chain starts from: the first-publication receipt, after a same-BV repair the
completion receipt of the latest one (status VERIFIED_SAME_BV / VERIFIED_SAME_BV_COVER / VERIFIED_SAME_BV_METADATA, cid the
cid online after it).  This
is the shape manual_lane/title_history and receipt_chain read.

A registry that cannot be found is not an empty one: when this machine has no runtime base at all the read raises
(FileNotFoundError), so a reader on the wrong machine cannot take "not readable here" for "nothing was published"."""

from __future__ import annotations

import fcntl
import datetime as dt
import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.autoslice.publication_authority_store import with_durable_authority
from src.autoslice import publication_registry
from src.autoslice.publication_state_projection import (
    RECONCILIATION_SCHEMA,
    RUNTIME_REGISTRY_SCHEMA,
    _reconciliation_lock,
    validate_runtime_registry_entry,
)

from .common import GATE, LOCK, LOCK_BUSY, Refused, base, now, write_json

SCHEMA = RUNTIME_REGISTRY_SCHEMA
REGISTRY = "state/publication_registry.runtime.v1.json"
HOLD = "hold_pending_review"
LEDGER = "state/lane_publish_ledger.jsonl"
LEGACY_LEDGER = "reports/upload_ledger.jsonl"
LOCK_FILE = "state/lane_publish.lock"


def path(root: Path | None = None) -> Path:
    return (root or base()) / REGISTRY


def load(root: Path | None = None) -> dict[str, Any]:
    """The channel's registry as every reader sees it: {"schema_version", "entries": [...]}."""
    file = path(root)
    if not file.parent.parent.is_dir():
        raise FileNotFoundError(f"no runtime base here: {file.parent.parent}")
    return publication_registry.load_publication_registry(runtime_path=file)   # the one loader, looked up at the call


def rows_for(entries: list[Mapping[str, Any]], *, bvid: str | None = None, candidate_id: str | None = None) -> list[dict]:
    return [dict(r) for r in entries if r.get("status") == "published"
            and (bvid is None or r.get("bvid") == bvid) and (candidate_id is None or r.get("candidate_id") == candidate_id)]


def held_for(entries: list[Mapping[str, Any]], *, bvid: str | None = None, candidate_id: str | None = None) -> list[dict]:
    """The rows kept back for review (`hold_pending_review`) that name this BV or this candidate.  While one stands nothing
    of that clip is sent and nothing of it is edited; the hold is lifted in the registry, not by the upload tool."""
    return [dict(r) for r in entries if r.get("status") == HOLD
            and ((bvid is not None and r.get("bvid") == bvid) or (candidate_id is not None and r.get("candidate_id") == candidate_id))]


def _write_row(row: dict[str, Any]) -> None:
    """Put `row` into the runtime overlay (replacing the row of its candidate and date), validated as every reader validates
    it; under the reconciliation lock the older upload tool also takes."""
    try:
        # The receipt the row binds is stored in the registry's own durable store first (publication_authority_store).
        row = {**row, "publication_reconciliation": with_durable_authority(base(), row["publication_reconciliation"])}
        validate_runtime_registry_entry(row)
    except ValueError as exc:
        raise Refused(GATE, f"出版登记行不合格，没有写入：{exc}") from exc
    file = path()
    with _reconciliation_lock(base()):
        doc = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {"schema_version": SCHEMA, "entries": []}
        if doc.get("schema_version") != SCHEMA or not isinstance(doc.get("entries"), list):
            raise Refused(GATE, f"{file}: 不是 {SCHEMA} 登记，不写")
        key = (row["candidate_id"], row["recording_date"])
        doc["entries"] = [r for r in doc["entries"] if (r.get("candidate_id"), r.get("recording_date")) != key] + [row]
        write_json(file, doc)
        file.chmod(file.stat().st_mode & 0o777 | 0o644)      # the pipeline user (not root) reads it; a service umask must not hide it


def _projection(*, status: str, candidate_id: str, recording_date: str, bvid: str, aid: int, cid: int, title: str,
                authority: dict[str, Any]) -> dict[str, Any]:
    return {"candidate_id": candidate_id, "recording_date": recording_date, "bvid": bvid, "status": "published",
            "publication_reconciliation": {"schema_version": RECONCILIATION_SCHEMA, "status": status,
                                           "candidate_id": candidate_id, "recording_date": recording_date, "bvid": bvid,
                                           "aid": int(aid), "cid": int(cid), "title": title, "authority": authority,
                                           "reconciled_at": now()}}


def add_published(*, candidate_id: str, recording_date: str, bvid: str, aid: int, cid: int, title: str,
                  authority: dict[str, Any]) -> None:
    """A new published row; refused when the package or the BV already has one (under the lock)."""
    entries = load()["entries"]
    if rows_for(entries, candidate_id=candidate_id) or rows_for(entries, bvid=bvid):
        raise Refused(GATE, f"出版登记里已经有 {candidate_id} 或 {bvid} 的已发布行：不重复登记")
    _write_row(_projection(status="VERIFIED_PUBLIC", candidate_id=candidate_id, recording_date=recording_date, bvid=bvid,
                           aid=aid, cid=cid, title=title, authority=authority))


def rebind(bvid: str, *, status: str, receipt: dict[str, Any], aid: int, cid: int, title: str) -> None:
    """Move the published row of `bvid` (whichever tool published it) onto the completion receipt of a repair (under the lock);
    `cid` is the cid online after the repair."""
    rows = rows_for(load()["entries"], bvid=bvid)
    if len(rows) != 1:
        raise Refused(GATE, f"出版登记里 {bvid} 的已发布行有 {len(rows)} 条，应为 1 条：不改登记")
    _write_row(_projection(status=status, candidate_id=str(rows[0]["candidate_id"]),
                           recording_date=str(rows[0]["recording_date"]), bvid=bvid, aid=aid, cid=cid, title=title,
                           authority=receipt))


def read_ledger(ledger: Path) -> tuple[list[dict], list[str]]:
    """Read an append-only upload ledger strictly enough for side-effect safety."""
    if not ledger.exists():
        return [], []
    try:
        raw = ledger.read_bytes()
    except OSError as exc:
        return [], [f"upload ledger unreadable: {exc}"]
    if raw and not raw.endswith(b"\n"):
        return [], ["upload ledger has a partial final row"]
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        return [], [f"upload ledger is not UTF-8: {exc}"]
    entries: list[dict] = []
    problems: list[str] = []
    for line_no, line in enumerate(lines, start=1):
        if not line:
            problems.append(f"upload ledger row {line_no} is empty")
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            problems.append(f"upload ledger row {line_no} is invalid JSON")
            continue
        if not isinstance(entry, dict):
            problems.append(f"upload ledger row {line_no} is not an object")
            continue
        entries.append(entry)
    return entries, problems


def parse_ledger_time(value: object) -> float | None:
    try:
        return dt.datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def ledger_rows(root: Path | None = None) -> list[dict[str, Any]]:
    file = (root or base()) / LEDGER
    rows, problems = read_ledger(file)
    if problems:
        raise Refused(GATE, f"投稿账本无法确认：{'；'.join(problems)}")
    return rows


def ledger_add(event: str, **fields: Any) -> None:
    file = base() / LEDGER
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": now(), "event": event, **fields}, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


RETITLE_SENT = "RETITLE_SENT_UNVERIFIED"
RETITLE_VERIFIED = "RETITLE_VERIFIED"
RETITLE_NOT_APPLIED = "RETITLE_NOT_APPLIED"


def _retitle_ledger() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[tuple[str | None, str | None, str]]]:
    """(unresolved sends by plan id, concluded ones by plan id, problems as (bvid, candidate id, words)).  A malformed, duplicate or
    unmatched RETITLE_* row is a problem scoped to the manuscript it names; only a row that names no BV at all is refused for all."""
    pending: dict[str, dict[str, Any]] = {}
    closed: dict[str, dict[str, Any]] = {}
    problems: list[tuple[str | None, str | None, str]] = []
    for row in ledger_rows():
        event = row.get("event")
        if event not in {RETITLE_SENT, RETITLE_VERIFIED, RETITLE_NOT_APPLIED}:
            continue
        bvid = row.get("bvid") if isinstance(row.get("bvid"), str) and row.get("bvid") else None
        candidate = row.get("candidate_id") if isinstance(row.get("candidate_id"), str) and row.get("candidate_id") else None
        if bvid is None:
            raise Refused(GATE, f"{event} 账本记录没有指明稿件（bvid），不能修订")
        tx = row.get("plan_id")
        if event == RETITLE_SENT:
            if not isinstance(tx, str) or not tx or candidate is None:
                problems.append((bvid, candidate, "RETITLE_SENT_UNVERIFIED 账本记录不完整，不能修订"))
            elif tx in pending or tx in closed:
                problems.append((bvid, candidate, "RETITLE_SENT_UNVERIFIED 账本有重复计划，不能修订"))
            else:
                pending[tx] = row
            continue
        previous = pending.get(tx) if isinstance(tx, str) else None
        if not previous or bvid != previous["bvid"]:
            problems.append((bvid, candidate, f"{event} 没有匹配的未结案记录，不能修订"))
        elif event == RETITLE_NOT_APPLIED and any(not isinstance(row.get(k), str) or not row[k].strip()
                                                  for k in ("confirmed_by", "reason")):
            problems.append((bvid, candidate, "RETITLE_NOT_APPLIED 缺少人工确认人或理由，不能修订"))
        else:
            closed[str(tx)] = row
            del pending[str(tx)]
    return pending, closed, problems


def _same_manuscript(row_bvid: str | None, row_candidate: str | None, bvid: str | None, candidate_id: str | None) -> bool:
    from src.autoslice.manual_lane.title_history import same_clip

    return bool((bvid is not None and row_bvid == bvid) or (
        candidate_id is not None and row_candidate is not None
        and (same_clip(row_candidate, candidate_id) or same_clip(candidate_id, row_candidate))))


def retitle_terminal(plan_id: str) -> dict[str, Any] | None:
    """The verified or explicitly human-confirmed not-applied terminal row for an intent."""
    return _retitle_ledger()[1].get(plan_id)


def pending_retitle_by_plan(plan_id: str) -> dict[str, Any] | None:
    return _retitle_ledger()[0].get(plan_id)


def pending_retitle(*, bvid: str | None = None, candidate_id: str | None = None) -> dict[str, Any] | None:
    """An edit intent remains unresolved until the existing durable ledger records a terminal decision.  A ledger problem refuses
    only for the manuscript its row names."""
    pending, _closed, problems = _retitle_ledger()
    for row_bvid, row_candidate, words in problems:
        if _same_manuscript(row_bvid, row_candidate, bvid, candidate_id):
            raise Refused(GATE, f"{row_bvid}：{words}")
    matches = [row for row in pending.values() if _same_manuscript(row["bvid"], row["candidate_id"], bvid, candidate_id)]
    if len(matches) > 1:
        raise Refused(GATE, "同一稿件有多条 RETITLE_SENT_UNVERIFIED，先人工查清")
    return matches[0] if matches else None


def require_no_pending_retitle(*, bvid: str | None = None, candidate_id: str | None = None,
                               own_plan_id: str | None = None) -> None:
    """Refuse while a retitle edit is unresolved; the retitle's own plan (`own_plan_id`) may pass to resume."""
    if row := pending_retitle(bvid=bvid, candidate_id=candidate_id):
        if row["plan_id"] == own_plan_id:
            return
        raise Refused(GATE, f"{RETITLE_SENT}：{row['bvid']} 的改题尚未读回结案，先用原命令恢复")


@contextmanager
def locked() -> Iterator[None]:
    """One upload or repair at a time on this host; another one waiting is refused at once (step 10 waits and asks again)."""
    file = base() / LOCK_FILE
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused(LOCK, f"REFUSE: {LOCK_BUSY}: {file}; retry after the active transaction finishes") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def first_upload_locked() -> Iterator[None]:
    """Take the lane lock and the legacy uploader's shared lock during a first-publication decision."""
    with locked():
        file = base() / "upload.lock"
        with file.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Refused(LOCK, f"REFUSE: {LOCK_BUSY}: {file}; retry after the active transaction finishes") from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
