#!/usr/bin/env python3
"""Fail-closed, read-only audit for the recorder adapter's two JSON ledgers."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sys
import time
from typing import Any
import xml.etree.ElementTree as ET

try:
    from ops.recording.recording_topology import load_topology
except ModuleNotFoundError:
    try:
        from recording_topology import load_topology
    except ModuleNotFoundError:
        # Old standalone Free installations do not install OCI3 topology.
        load_topology = None


try:
    from ops.recording import recording_continuity
except ModuleNotFoundError:
    import recording_continuity


STATUS_SCHEMA = "recorder-neutral-status.v1"
STATE_SCHEMA = "bililive-recorder-adapter-state.v1"
AUDIT_SCHEMA = "record-health-audit.v1"
ROOM_ID = load_topology().room if load_topology is not None else "22966160"
STATUS_MAX_AGE_SECONDS = 180
RELATIVE_PATH_RX = re.compile(
    rf"^20\d{{2}}-\d{{2}}-\d{{2}}/{re.escape(ROOM_ID)}_20\d{{6}}-\d{{2}}-\d{{2}}-\d{{2}}\.flv$"
)
CONNECTION_STUB_SCHEMA = "recording-connection-stub.v1"
TRUNCATED_SCHEMA = "recording-truncated-source-disposition.v1"
TRUNCATED_RECOVERED = "RECOVERED_TRUNCATED_RECORDING"
TRUNCATED_IGNORED = "IGNORED_TRUNCATED_RECONNECT_FRAGMENT"
CONNECTION_STUB_REASON = "RECORDER_CONNECTION_STUB_NO_DECODABLE_VIDEO"


class AuditError(ValueError):
    pass


def _read_object(path: Path, label: str) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise AuditError(f"{label} missing or not a regular file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AuditError(f"{label} unreadable: {type(exc).__name__}") from exc
    if not isinstance(value, dict):
        raise AuditError(f"{label} must be a JSON object")
    return value


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AuditError(f"{label} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise AuditError(f"{label} must be a finite number")
    return result


def _relative_path(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    parsed = PurePosixPath(value)
    if parsed.is_absolute() or ".." in parsed.parts or not RELATIVE_PATH_RX.fullmatch(value):
        return ""
    return value


def _finalize_error_sources(errors: list[Any]) -> str:
    """The recordings that failed finalization as `<date>/<file>` (not the error text), at most five."""
    names = sorted({"/".join(PurePosixPath(e["source"]).parts[-2:])
                    for e in errors if isinstance(e, dict) and isinstance(e.get("source"), str)})
    return ", ".join(names[:5]) + (f" (+{len(names) - 5} more)" if len(names) > 5 else "")


def _session_id(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _in_lookback(relative: str, *, now_epoch: float, lookback_hours: float) -> bool:
    try:
        date_name = relative.split("/", 1)[0]
        date = datetime.strptime(date_name, "%Y-%m-%d").date()
    except (ValueError, IndexError):
        return True
    cutoff = datetime.fromtimestamp(
        now_epoch - lookback_hours * 3600,
        tz=timezone.utc,
    ).date() - timedelta(days=1)
    return date >= cutoff


def _disposition_kind(row: Any) -> str | None:
    if not isinstance(row, dict):
        return None
    if (
        row.get("schema_version") == CONNECTION_STUB_SCHEMA
        and row.get("status") == "IGNORED_CONNECTION_STUB"
        and row.get("reason_code") == CONNECTION_STUB_REASON
    ):
        return "ignored"
    if row.get("schema_version") != TRUNCATED_SCHEMA:
        return None
    action = row.get("action")
    if action == TRUNCATED_RECOVERED:
        return "recovered"
    if action == TRUNCATED_IGNORED:
        return "ignored"
    return None


def _inventory(
    state: dict[str, Any],
    *,
    status: dict[str, Any],
    now_epoch: float,
    lookback_hours: float,
) -> tuple[dict[str, list[str]], list[str]]:
    webhook = state.get("webhook_files")
    finalized = state.get("finalized")
    dispositions = state.get("source_dispositions")
    if not all(isinstance(value, dict) for value in (webhook, finalized, dispositions)):
        raise AuditError("adapter state ledgers are missing or malformed")

    inventory = {
        "open": [],
        "pending_active_session": [],
        "closed_unresolved": [],
        "finalized_unresolved": [],
        "disposition_unresolved": [],
    }
    unresolved: list[str] = []
    active_open_count = 0
    valid_open_sessions: list[tuple[str, str]] = []
    # Collect the live-session authority before walking sorted paths: older
    # CLOSED rows sort before the current OPEN row in normal recorder output.
    for relative, evidence in webhook.items():
        relative_text = _relative_path(relative)
        if (
            not relative_text
            or not _in_lookback(
                relative_text, now_epoch=now_epoch, lookback_hours=lookback_hours
            )
            or not isinstance(evidence, dict)
            or evidence.get("status") != "OPEN"
            or _disposition_kind(dispositions.get(relative)) == "ignored"
        ):
            continue
        active_open_count += 1
        session_id = _session_id(evidence.get("session_id"))
        if session_id is not None:
            valid_open_sessions.append((relative_text, session_id))
    for relative in sorted(set(webhook) | set(finalized) | set(dispositions)):
        relative_text = _relative_path(relative)
        if not relative_text:
            issue = f"invalid relative path: {relative}"
            inventory["disposition_unresolved"].append(issue)
            unresolved.append(issue)
            continue
        if not _in_lookback(
            relative_text,
            now_epoch=now_epoch,
            lookback_hours=lookback_hours,
        ):
            continue
        evidence = webhook.get(relative)
        ledger = finalized.get(relative)
        disposition = dispositions.get(relative)
        if ledger is not None and not isinstance(ledger, dict):
            inventory["finalized_unresolved"].append(relative_text)
            unresolved.append(f"finalized ledger row is malformed: {relative_text}")
        status_value = evidence.get("status") if isinstance(evidence, dict) else None
        disposition_kind = _disposition_kind(disposition)
        if disposition is not None and disposition_kind is None:
            inventory["disposition_unresolved"].append(relative_text)
            unresolved.append(f"invalid source disposition: {relative_text}")
        if relative not in webhook:
            issue = f"ledger has no webhook evidence: {relative_text}"
            inventory["finalized_unresolved" if ledger is not None else "disposition_unresolved"].append(
                relative_text
            )
            unresolved.append(issue)
            continue
        if status_value not in {"OPEN", "CLOSED"}:
            issue = f"webhook status is neither OPEN nor CLOSED: {relative_text}"
            inventory["closed_unresolved"].append(relative_text)
            unresolved.append(issue)
            continue
        if status_value == "OPEN":
            inventory["open"].append(relative_text)
            # The current recorder segment is expected to be OPEN while live.
            if disposition_kind == "ignored":
                unresolved.append(f"OPEN source has an ignored disposition: {relative_text}")
            else:
                session_id = _session_id(evidence.get("session_id"))
                if session_id is None:
                    unresolved.append(f"OPEN source has missing session_id: {relative_text}")
                if status.get("recording") is not True:
                    unresolved.append(f"OPEN source is not currently recording: {relative_text}")
            if ledger is not None or disposition_kind == "recovered":
                issue = f"OPEN source has a finalized binding: {relative_text}"
                inventory["finalized_unresolved"].append(relative_text)
                unresolved.append(issue)
            continue
        if disposition is None and ledger is None:
            closed_session_id = _session_id(evidence.get("session_id"))
            if (
                status.get("recording") is True
                and active_open_count == 1
                and len(valid_open_sessions) == 1
                and closed_session_id == valid_open_sessions[0][1]
            ):
                inventory["pending_active_session"].append(relative_text)
            else:
                inventory["closed_unresolved"].append(relative_text)
                unresolved.append(
                    f"CLOSED source lacks finalized or disposition binding: {relative_text}"
                )
                if status.get("recording") is True and len(valid_open_sessions) == 1:
                    if closed_session_id is None:
                        unresolved.append(f"CLOSED source has missing session_id: {relative_text}")
                    elif closed_session_id != valid_open_sessions[0][1]:
                        unresolved.append(
                            f"CLOSED source session_id does not match active OPEN session: {relative_text}"
                        )
        elif disposition_kind == "recovered" and ledger is None:
            inventory["closed_unresolved"].append(relative_text)
            unresolved.append(f"recovered disposition lacks finalized binding: {relative_text}")
        elif disposition_kind == "ignored" and ledger is not None:
            inventory["finalized_unresolved"].append(relative_text)
            unresolved.append(f"ignored disposition also has finalized binding: {relative_text}")

    recording = status.get("recording")
    if recording is True and active_open_count != 1:
        unresolved.append(
            f"recording=true but active OPEN source count is {active_open_count}"
        )
    if recording is True and len(valid_open_sessions) != 1:
        unresolved.append(
            f"recording=true but valid OPEN session count is {len(valid_open_sessions)}"
        )
    elif recording is False and active_open_count:
        unresolved.append(
            f"recording=false but active OPEN source count is {active_open_count}"
        )

    tasks = state.get("source_disposition_identity_rebind_tasks", {})
    if not isinstance(tasks, dict):
        raise AuditError("source disposition identity rebind tasks are malformed")
    for relative in sorted(tasks):
        relative_text = _relative_path(relative)
        if not relative_text:
            issue = f"invalid source disposition rebind task path: {relative}"
            inventory["disposition_unresolved"].append(issue)
            unresolved.append(issue)
        elif _in_lookback(
            relative_text,
            now_epoch=now_epoch,
            lookback_hours=lookback_hours,
        ):
            inventory["disposition_unresolved"].append(relative)
            unresolved.append(f"source disposition rebind task is pending: {relative_text}")
    for key in ("source_disposition_identity_rebinds",):
        value = state.get(key, {})
        if not isinstance(value, dict):
            raise AuditError(f"{key} is malformed")
    return inventory, sorted(set(unresolved))


def _fragmented(state: dict[str, Any], *, now_epoch: float, lookback_hours: float) -> list[dict[str, Any]]:
    """The closed recordings the recorder stitched from fragments (recording_continuity: the one definition).  Not a health
    failure of the recorder: the file exists and is whole, but its time stretches are not recorded, so it needs a
    replay fill and is never a source."""
    found = []
    for relative, row in sorted(state["webhook_files"].items()):
        relative_text = _relative_path(relative)
        verdict = recording_continuity.from_state_row(row)
        if (relative_text and verdict.fragmented
                and _in_lookback(relative_text, now_epoch=now_epoch, lookback_hours=lookback_hours)):
            found.append({"relative_path": relative_text, **{k: v for k, v in verdict.record().items()
                                                           if k in ("ratio", "duration_seconds", "wall_seconds")}})
    return found


def _fragmenting_now(status: dict[str, Any], state: dict[str, Any], *, now_epoch: float) -> list[dict[str, Any]]:
    """The file the recorder is writing now, when the adapter's `recording_duration_ratio` (media written over wall time since
    the file opened: `slow_stream_recovery.measure_ratio`, the figure its watcher acts on) says it is losing the stream:
    the same definition (`recording_continuity.live`), found before the file closes."""
    if status.get("recording") is not True:
        return []
    now = datetime.fromtimestamp(now_epoch, tz=timezone.utc)
    found = []
    for relative, row in sorted(state["webhook_files"].items()):
        relative_text = _relative_path(relative)
        if relative_text and isinstance(row, dict) and row.get("status") == "OPEN":
            verdict = recording_continuity.live(status.get("recording_duration_ratio"), row.get("file_open_time"), now)
            if verdict.fragmented:
                found.append({"relative_path": relative_text, "open": True, **{
                    k: v for k, v in verdict.record().items() if k in ("ratio", "duration_seconds", "wall_seconds")}})
    return found


# Step 10 keeps every recording's ordinary danmaku, SC, gifts and guard buys.  A whole stream with a crowd's danmaku and no gift line
# at all is a recorder that is not keeping gifts: BililiveRecorder 2.18.0 ignores the platform's SEND_GIFT_V2 message (2.20.0 records it),
# so OCI3's xml of ..12-10 hold 0 `<gift>` while the 2.20.0 recorder on N100 kept 40-190 a day of the same streams.
# Of N100's 8 live days of ..12-10 every one has at least 1,668 danmaku and 42 gifts, and no xml with 200 danmaku has no gift.
GIFT_AUDIT_MIN_DANMAKU = 200
_EVENT_TAGS = ("d", "sc", "gift", "guard")


def _event_counts(xml_path: Path) -> dict[str, int] | None:
    """How many danmaku (`d`), SC, gift and guard lines one recorder xml holds; None when it is not a readable xml."""
    counts = dict.fromkeys(_EVENT_TAGS, 0)
    try:
        for _, element in ET.iterparse(xml_path, events=("end",)):
            if element.tag in counts:
                counts[element.tag] += 1
            element.clear()
    except (OSError, ET.ParseError):
        return None
    return counts


def _gift_capture_gaps(state: dict[str, Any], spool_root: Path, *, now_epoch: float,
                       lookback_hours: float) -> list[dict[str, Any]]:
    """Streams (one recorder session, else one day) whose closed xml are ALL still readable in the local spool and together hold at
    least GIFT_AUDIT_MIN_DANMAKU danmaku and not one gift line.  The recorder is the only place a gift record can come from, so this
    is a recorder fault.  The mover evicts archived files, so a stream with any file gone or unreadable is not judged: what is left
    of it (a tail, a stub) is no evidence about the whole.  The adapter's `finalized` ledger holds only the recorder's own files;
    a recording the lane landed itself (replay / copy provenance) is not in it."""
    streams: dict[str, dict[str, Any]] = {}
    webhook = state.get("webhook_files")
    for relative in sorted(state.get("finalized") or {}):
        relative_text = _relative_path(relative)
        row = webhook.get(relative) if isinstance(webhook, dict) else None
        if not relative_text or not _in_lookback(relative_text, now_epoch=now_epoch, lookback_hours=lookback_hours):
            continue
        counts = _event_counts(spool_root / PurePosixPath(relative_text).with_suffix(".xml"))
        key = _session_id(row.get("session_id") if isinstance(row, dict) else None) or relative_text.split("/", 1)[0]
        stream = streams.setdefault(key, {"stream": key, "files": [], "unread": 0, **dict.fromkeys(_EVENT_TAGS, 0)})
        stream["files"].append(relative_text)
        if counts is None:
            stream["unread"] += 1
            continue
        for tag in _EVENT_TAGS:
            stream[tag] += counts[tag]
    return [{"stream": s["stream"], "files": s["files"], "danmaku": s["d"], "sc": s["sc"], "guard": s["guard"], "gift": 0}
            for s in streams.values() if not s["unread"] and s["gift"] == 0 and s["d"] >= GIFT_AUDIT_MIN_DANMAKU]


# The slow-stream watcher's two alerts (ops/recording/slow_stream_recovery.py `status_block`), as the audit names them.
SLOW_STREAM_ALERT_KEYS = (("exhausted", "alert"), ("start", "start_alert"))


def _slow_stream_alerts(status: dict) -> list[dict]:
    """The watcher gave up (`exhausted`: its attempts are used up and the stream is still slow) or asks for the recording to be
    started by hand (`start`): what `status.json` says while the live session lasts.  Nothing for a healthy stream or a recovery
    that worked (the block then has no alert, or no block at all); never a health failure of its own - the monitor raises it."""
    block = status.get("slow_stream_recovery")
    if not isinstance(block, dict):
        return []
    attempts = block.get("attempts_made")
    return [{"kind": kind, "attempts_made": attempts if isinstance(attempts, int) and not isinstance(attempts, bool) else None,
             "message": block[key][:300]}
            for kind, key in SLOW_STREAM_ALERT_KEYS if isinstance(block.get(key), str) and block[key]]


def audit(
    *,
    status_path: Path,
    state_path: Path,
    lookback_hours: float,
    now_epoch: float | None = None,
    status_max_age_seconds: int = STATUS_MAX_AGE_SECONDS,
    spool_root: Path | None = None,
    archive_state_path: Path | None = None,
) -> dict[str, Any]:
    now = time.time() if now_epoch is None else float(now_epoch)
    issues: list[str] = []
    status: dict[str, Any] = {}
    state: dict[str, Any] = {}
    state_age: float | None = None
    fragmented: list[dict[str, Any]] = []
    slow_alerts: list[dict] = []
    try:
        status = _read_object(status_path, "status.json")
        state = _read_object(state_path, "adapter-state.json")
        if status.get("schema_version") != STATUS_SCHEMA:
            raise AuditError("status schema mismatch")
        if str(status.get("room_id")) != ROOM_ID:
            raise AuditError("status room mismatch")
        slow_alerts = _slow_stream_alerts(status)  # before the ledger checks: a state-file problem must not hide it
        generated = _number(status.get("generated_at_epoch"), "status.generated_at_epoch")
        age = now - generated
        if age < 0 or age > status_max_age_seconds:
            issues.append(f"status stale: {max(0, int(age))}s")
        if status.get("service_reachable") is not True:
            issues.append("recorder service is unreachable")
        if status.get("error") is not None:
            issues.append("status.error is not null")
        finalize_errors = status.get("finalize_errors")
        if not isinstance(finalize_errors, list):
            issues.append("status.finalize_errors is malformed")
            finalize_errors = []
        elif finalize_errors:
            sources = _finalize_error_sources(finalize_errors)
            issues.append("status.finalize_errors is non-empty" + (f": {sources}" if sources else ""))
        if status.get("recording") is not True and status.get("recording") is not False and status.get("recording") is not None:
            issues.append("status.recording is not boolean or null")
        if status.get("streaming") is not True and status.get("streaming") is not False and status.get("streaming") is not None:
            issues.append("status.streaming is not boolean or null")
        if state.get("schema_version") != STATE_SCHEMA:
            raise AuditError("adapter-state schema mismatch")
        last_room_status = _number(
            state.get("last_room_status_epoch"),
            "adapter-state.last_room_status_epoch",
        )
        state_age = now - last_room_status
        if state_age < 0 or state_age > status_max_age_seconds:
            issues.append(f"adapter-state stale: {max(0, int(state_age))}s")
        inventory, inventory_issues = _inventory(
            state,
            status=status,
            now_epoch=now,
            lookback_hours=lookback_hours,
        )
        issues.extend(inventory_issues)
        fragmented = _fragmented(state, now_epoch=now, lookback_hours=lookback_hours) + _fragmenting_now(
            status, state, now_epoch=now)
    except AuditError as exc:
        issues.append(str(exc))
        age = None
        inventory = {
            "open": [],
            "pending_active_session": [],
            "closed_unresolved": [],
            "finalized_unresolved": [],
            "disposition_unresolved": [],
        }
        finalize_errors = []

    spool_health: dict[str, Any] | None = None
    if spool_root is not None:
        try:
            try:
                from ops.recording import recording_archive as identity
            except ModuleNotFoundError:
                import recording_archive as identity
            if spool_root.is_symlink() or not spool_root.is_dir():
                raise AuditError("local recording spool is missing or unsafe")
            info = os.statvfs(spool_root)
            archive_path = archive_state_path or identity.ARCHIVE_STATE
            archive = identity.read_json(archive_path) if archive_path.exists() else {}
            pending = []
            pending_bytes = 0
            missing = []
            for relative, evidence in state.get("webhook_files", {}).items():
                if isinstance(evidence, dict) and evidence.get("status") == "OPEN":
                    local = spool_root / identity.relative_flv(relative)
                    if local.is_symlink() or not local.is_file():
                        missing.append(relative)
            for relative, row in state.get("finalized", {}).items():
                if not identity.verified_segment(state, archive, relative):
                    pending.append(relative)
                    pending_bytes += int(row.get("source_size", 0))
                for name in identity.artifact_paths(relative):
                    local = spool_root / name
                    if not local.is_file() and not identity.verified_segment(state, archive, relative):
                        missing.append(name)
            if missing:
                issues.append("local artifacts missing without verified archive: " + ", ".join(missing))
            spool_health = {"available_bytes": info.f_bavail * info.f_frsize,
                            "minimum_available_bytes": 16 * 1024**3,
                            "low_space": info.f_bavail * info.f_frsize < 16 * 1024**3,
                            "archive_pending_segments": pending,
                            "archive_pending_source_bytes": pending_bytes,
                            "mover_last_tick_epoch": archive.get("generated_at_epoch"),
                            "mover_errors": {prefix + key: row.get("reason", row.get("error"))
                                             for table, prefix in (("segments", ""), ("rescued", "rescued:"))
                                             for key, row in archive.get(table, {}).items()
                                             if row.get("error")}}
            # Backlog/low-space warnings are separate from capture health:
            # CD2 being offline must not make the recorder unhealthy or stop it.
            spool_health["warnings"] = (["RECORDING_SPOOL_LOW_SPACE"] if spool_health["low_space"] else [])
            if pending:
                spool_health["warnings"].append("RECORDING_ARCHIVE_BACKLOG")
            if archive.get("generated_at_epoch") is None or now - float(archive["generated_at_epoch"]) > 300:
                spool_health["warnings"].append("RECORDING_MOVER_STALE")
        except (ValueError, OSError, AuditError, TypeError, KeyError) as exc:
            issues.append(f"local spool audit failed: {type(exc).__name__}: {exc}")

    gift_gaps: list[dict[str, Any]] = []
    if spool_root is not None and isinstance(state.get("finalized"), dict):
        gift_gaps = _gift_capture_gaps(state, spool_root, now_epoch=now, lookback_hours=lookback_hours)
        issues.extend(f"gift capture missing: {g['stream']} has {g['danmaku']} danmaku, {g['sc']} SC, {g['guard']} guard, 0 gifts"
                      for g in gift_gaps)

    issues = sorted(set(issues))
    return {
        "schema_version": AUDIT_SCHEMA,
        "status": "PASS" if not issues else "FAIL",
        "healthy": not issues,
        "checked_at_epoch": int(now),
        "status_age_seconds": None if age is None else max(0, int(age)),
        "adapter_state_age_seconds": (
            None if state_age is None else max(0, int(state_age))
        ),
        "service_reachable": status.get("service_reachable"),
        "finalize_errors": len(finalize_errors),
        "inventory": inventory,
        "unresolved": issues,
        "lookback_hours": lookback_hours,
        **({"fragmented_recordings": fragmented} if fragmented else {}),
        **({"slow_stream_alerts": slow_alerts} if slow_alerts else {}),
        **({"gift_capture_gaps": gift_gaps} if gift_gaps else {}),
        **({"spool": spool_health} if spool_root is not None else {}),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lookback-hours", type=float, default=96.0)
    parser.add_argument(
        "--status-path",
        type=Path,
        default=Path(os.environ.get("AUTOSLICE_RECORD_HEALTH_STATUS_PATH", "/opt/bilive/recording/status.json")),
    )
    parser.add_argument(
        "--state-path",
        type=Path,
        default=Path(os.environ.get("AUTOSLICE_RECORD_HEALTH_STATE_PATH", "/opt/bilive/recording/adapter-state.json")),
    )
    parser.add_argument("--now-epoch", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--local-first", action="store_true", help="use the OCI3 recording topology")
    parser.add_argument("--spool-root", type=Path)
    parser.add_argument("--archive-state", type=Path)
    args = parser.parse_args(argv)
    if args.local_first:
        if load_topology is None:
            parser.error("--local-first requires the installed recording topology")
        topology = load_topology()
        # Explicit CLI paths still support read-only fixtures and diagnostics.
        supplied = argv if argv is not None else sys.argv[1:]
        for flag, attr, default in (
            ("--status-path", "status_path", topology.state_dir / "status.json"),
            ("--state-path", "state_path", topology.state_dir / "adapter-state.json"),
            ("--spool-root", "spool_root", topology.spool_room),
            ("--archive-state", "archive_state", topology.archive_state),
        ):
            if not any(a == flag or a.startswith(flag + "=") for a in supplied):
                setattr(args, attr, default)
    if not math.isfinite(args.lookback_hours) or args.lookback_hours <= 0:
        parser.error("--lookback-hours must be a positive finite number")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = audit(
        status_path=args.status_path,
        state_path=args.state_path,
        lookback_hours=args.lookback_hours,
        now_epoch=args.now_epoch,
        spool_root=args.spool_root,
        archive_state_path=args.archive_state,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0 if result["healthy"] else 1


if __name__ == "__main__":
    sys.exit(main())
