"""Additional lifecycle collectors wired into scheduled runtime_gc runs.

Covers three gaps left beside the original media/non-media buckets:
1. Experiment sandbox roots (``sandbox-*`` / ``sb-*`` under home, base, and lane roots);
2. Expired ``~/.gemini/antigravity-cli`` per-UUID session transcripts/DBs;
3. Root-only scheduled retirement of unreferenced ``versions/`` & ``runtime-gc/`` trees.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import os
from pathlib import Path
import re
import shutil
import stat
import time
from typing import TypedDict

from src.autoslice.base_default import PRODUCTION_BASE
from src.autoslice.idle_retention import idle_retention_seconds
from src.autoslice.manual_lane.layout import LANE_DIR
from src.autoslice.version_retirement import (
    PRODUCTION_GC_ROOT,
    Layout,
    RetirementRefused,
    retire as retire_versions,
)

_UUID_PAT = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_UUID_RE = re.compile(f"^{_UUID_PAT}$")
_ANY_UUID_RE = re.compile(_UUID_PAT)
_DB_SUFFIXES = (".db", ".db-wal", ".db-shm")


class AgySessionGcReport(TypedDict):
    status: str
    expired_sessions: int
    active_protected: int
    recent_retained: int
    logical_bytes: int
    removed_paths: int


class ScheduledRetirementReport(TypedDict):
    status: str
    removed: list[str]
    gc_removed: list[str]
    error: str


def sandbox_roots(base: Path, home: Path, work_roots: Sequence[Path]) -> list[tuple[Path, str]]:
    """Discover experiment sandbox roots alongside the main pipeline workspaces."""
    candidates: list[Path] = []
    if base.is_dir():
        candidates.extend(sorted(base.glob("sandbox-*")))
    if home.is_dir():
        candidates.extend(sorted(home.glob("sandbox-*")))
    for work in work_roots:
        if work.is_dir():
            candidates.extend(sorted(work.glob("sandbox-*")))
        lane_dir = work / LANE_DIR
        if lane_dir.is_dir():
            candidates.extend(sorted(lane_dir.glob("sandbox-*")))
            candidates.extend(sorted(lane_dir.glob("sb-*")))
    seen: set[Path] = set()
    found: list[tuple[Path, str]] = []
    for path in candidates:
        if path.is_symlink() or not path.is_dir() or path in seen:
            continue
        seen.add(path)
        found.append((path, "sandbox"))
    return found


def _active_proc_uuids(proc: Path) -> set[str]:
    found: set[str] = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().decode(errors="replace")
            found.update(m.lower() for m in _ANY_UUID_RE.findall(cmd))
            for fd_entry in (entry / "fd").iterdir():
                try:
                    target = os.readlink(fd_entry)
                except OSError:
                    continue
                found.update(m.lower() for m in _ANY_UUID_RE.findall(target))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            if os.geteuid() == 0:
                raise
            continue
    return found


def _session_stats(brain_dir: Path | None, db_files: Sequence[Path]) -> tuple[float, int, bool]:
    latest = 0.0
    total_bytes = 0
    for path in db_files:
        if path.is_symlink():
            return 0.0, 0, True
        info = path.lstat()
        latest = max(latest, info.st_mtime)
        total_bytes += info.st_size
    if brain_dir is not None:
        if brain_dir.is_symlink():
            return 0.0, 0, True
        dir_info = brain_dir.lstat()
        latest = max(latest, dir_info.st_mtime)
        for cur_root, dirnames, filenames in os.walk(brain_dir, followlinks=False):
            cur = Path(cur_root)
            for name in (*dirnames, *filenames):
                child = cur / name
                c_info = child.lstat()
                if stat.S_ISLNK(c_info.st_mode):
                    return 0.0, 0, True
                latest = max(latest, c_info.st_mtime)
                if stat.S_ISREG(c_info.st_mode):
                    total_bytes += c_info.st_size
    return latest, total_bytes, False


def _remove_tree(path: Path) -> None:
    def _on_error(func: Callable[[str], object], target: str, _exc_info: object) -> None:
        os.chmod(os.path.dirname(target), 0o700)
        os.chmod(target, 0o700)
        func(target)

    shutil.rmtree(path, onerror=_on_error)


def _empty_agy_report(status: str) -> AgySessionGcReport:
    return {
        "status": status,
        "expired_sessions": 0,
        "active_protected": 0,
        "recent_retained": 0,
        "logical_bytes": 0,
        "removed_paths": 0,
    }


def recycle_agy_sessions(
    home: Path,
    pressure: bool,
    *,
    proc: Path = Path("/proc"),
    now: float | None = None,
    apply: bool = False,
) -> AgySessionGcReport:
    """Reclaim idle UUID session directories/DBs under ``<home>/.gemini/antigravity-cli``."""
    cli_root = home / ".gemini" / "antigravity-cli"
    if cli_root.is_symlink() or not cli_root.is_dir():
        return _empty_agy_report("ABSENT")
    convs = cli_root / "conversations"
    brain = cli_root / "brain"
    if not convs.is_dir() and not brain.is_dir():
        return _empty_agy_report("ABSENT")
    if not proc.is_dir():
        return _empty_agy_report("SKIPPED_NO_PROC")

    try:
        active_ids = _active_proc_uuids(proc)
    except PermissionError:
        return _empty_agy_report("PROC_UNREADABLE")

    db_by_uid: dict[str, list[Path]] = {}
    if convs.is_dir() and not convs.is_symlink():
        for item in sorted(convs.iterdir()):
            if item.is_symlink() or not item.is_file():
                continue
            for suffix in _DB_SUFFIXES:
                if item.name.endswith(suffix):
                    uid = item.name[: -len(suffix)]
                    if _UUID_RE.fullmatch(uid):
                        db_by_uid.setdefault(uid.lower(), []).append(item)
                    break

    brain_by_uid: dict[str, Path] = {}
    if brain.is_dir() and not brain.is_symlink():
        for item in sorted(brain.iterdir()):
            if not item.is_symlink() and item.is_dir() and _UUID_RE.fullmatch(item.name):
                brain_by_uid[item.name.lower()] = item

    ts = time.time() if now is None else now
    cutoff = ts - idle_retention_seconds(pressure)
    expired_sessions = 0
    active_protected = 0
    recent_retained = 0
    logical_bytes = 0
    removed_paths = 0

    for uid in sorted(set(db_by_uid) | set(brain_by_uid)):
        b_dir = brain_by_uid.get(uid)
        dbs = db_by_uid.get(uid, ())
        if uid in active_ids:
            active_protected += 1
            continue
        try:
            latest, total_bytes, has_symlink = _session_stats(b_dir, dbs)
        except OSError:
            continue
        if has_symlink:
            continue
        if latest >= cutoff:
            recent_retained += 1
            continue
        expired_sessions += 1
        logical_bytes += total_bytes
        if apply:
            for db_path in dbs:
                db_path.unlink(missing_ok=True)
                removed_paths += 1
            if b_dir is not None and b_dir.exists():
                _remove_tree(b_dir)
                removed_paths += 1

    return {
        "status": "APPLIED" if apply else "DRY_RUN",
        "expired_sessions": expired_sessions,
        "active_protected": active_protected,
        "recent_retained": recent_retained,
        "logical_bytes": logical_bytes,
        "removed_paths": removed_paths,
    }


def retire_scheduled_versions(base: Path) -> ScheduledRetirementReport:
    """Retire unreferenced immutable ``versions/`` & ``runtime-gc/`` trees when invoked as root."""
    if not (base / "versions").is_dir():
        return {"status": "SKIPPED_NO_VERSIONS", "removed": [], "gc_removed": [], "error": ""}
    if os.geteuid() != 0:
        return {"status": "SKIPPED_NOT_ROOT", "removed": [], "gc_removed": [], "error": ""}
    gc_root = (
        PRODUCTION_GC_ROOT
        if base.resolve() == Path(PRODUCTION_BASE).resolve() and PRODUCTION_GC_ROOT.is_dir()
        else None
    )
    try:
        report = retire_versions(Layout(root=base, gc_root=gc_root), apply=True)
    except (RetirementRefused, OSError, RuntimeError) as exc:
        return {"status": "REFUSED", "removed": [], "gc_removed": [], "error": str(exc)}
    removed_raw = report.get("removed")
    gc_section = report.get("runtime_gc")
    gc_raw = gc_section.get("removed") if isinstance(gc_section, dict) else []
    return {
        "status": str(report.get("status") or "UNKNOWN"),
        "removed": [str(item) for item in removed_raw] if isinstance(removed_raw, list) else [],
        "gc_removed": [str(item) for item in gc_raw] if isinstance(gc_raw, list) else [],
        "error": str(report.get("error") or ""),
    }


def apply_scheduled_extras(
    base: Path, home: Path, pressure: bool, *, proc: Path = Path("/proc"), apply: bool = False
) -> tuple[AgySessionGcReport, ScheduledRetirementReport | None]:
    """Run extra scheduled GC maintenance steps (returns agy session report and optional retirement report)."""
    agy = recycle_agy_sessions(home, pressure, proc=proc, apply=apply)
    retired = retire_scheduled_versions(base) if apply else None
    return agy, retired
