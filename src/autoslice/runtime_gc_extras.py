"""Additional lifecycle collectors wired into scheduled runtime_gc runs.

Covers three domains beside the core media/non-media buckets:
1. Experiment sandbox roots (``sandbox-*`` / ``sb-*`` under home, base, and lane roots);
2. Expired ``.gemini/antigravity-cli`` per-UUID session transcripts/DBs;
3. Read-only planning and root-only scheduled retirement of unreferenced ``versions/`` & ``runtime-gc/`` trees.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence, Set as AbstractSet
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import TypedDict

from src.autoslice import version_retirement as vr
from src.autoslice.base_default import PRODUCTION_BASE
from src.autoslice.idle_retention import idle_retention_seconds
from src.autoslice.manual_lane.layout import LANE_DIR
from src.autoslice.runtime_gc_core import _normalize_key_fast
from src.autoslice.runtime_gc_fs import (
    SubtreeMountGuard,
    has_fuse_or_remote_mount,
    path_is_fuse_or_remote,
    prepare_subtree_mount_guard,
    scan_subtree_single_dev,
    try_load_mount_fstypes,
)
from src.autoslice.version_retirement import (
    GC_NAME_RE,
    NAME_RE as VERSION_NAME_RE,
    PRODUCTION_GC_ROOT,
    Layout,
    RetirementRefused,
    retire as retire_versions,
)

_DEFAULT_PROC: Path = Path("/proc")

_UUID_PAT = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_UUID_RE = re.compile(f"^{_UUID_PAT}$")
_ANY_UUID_RE = re.compile(_UUID_PAT)
_DB_SUFFIXES = (".db", ".db-wal", ".db-shm")
_UNREADABLE_REF_MARKERS = (
    "UNREADABLE",
    "PROCESS_SCAN_FAILED",
    "LOCK_TABLE_UNREADABLE",
    "REFERENCE_SOURCE_MISSING",
    "PermissionError",
)


def _active_macos_uuids() -> set[str]:
    """Extract active session UUIDs on macOS via `/bin/ps` and `/usr/sbin/lsof -b -w -nP -F n` (fail-closed)."""
    uuids: set[str] = set()
    try:
        ps_proc = subprocess.run(
            ["/bin/ps", "-axo", "command="],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"macos ps uuid scan failed: {exc}") from exc
    if ps_proc.returncode != 0:
        raise RuntimeError(f"macos ps uuid scan failed (rc={ps_proc.returncode})")
    for line in ps_proc.stdout.splitlines():
        uuids.update(m.lower() for m in _ANY_UUID_RE.findall(line))

    try:
        lsof_proc = subprocess.run(
            ["/usr/sbin/lsof", "-b", "-w", "-nP", "-F", "pn"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"macos lsof uuid scan failed: {exc}") from exc
    if lsof_proc.returncode not in (0, 1):
        raise RuntimeError(f"macos lsof uuid scan failed (rc={lsof_proc.returncode})")
    lsof_lines = [ln for ln in lsof_proc.stdout.splitlines() if ln]
    if not lsof_lines or not lsof_lines[0].startswith("p"):
        raise RuntimeError(f"macos lsof uuid scan malformed (rc={lsof_proc.returncode})")
    seen_p = False
    seen_n = False
    for line in lsof_lines:
        tag, val = line[0], line[1:]
        if tag == "p":
            if val.isdigit():
                seen_p = True
        elif tag == "n":
            seen_n = True
            uuids.update(m.lower() for m in _ANY_UUID_RE.findall(val))
    if not seen_p or (lsof_proc.returncode != 0 and not seen_n):
        raise RuntimeError(f"macos lsof uuid scan incomplete (rc={lsof_proc.returncode})")
    return uuids


def _resolve_active_agy_uuids(proc: Path | None) -> tuple[set[str] | None, str | None]:
    """Return ``(active_ids, error_status)`` honoring explicit ``proc`` fixtures vs Darwin native scan."""
    if proc is None and sys.platform == "darwin" and _DEFAULT_PROC == Path("/proc"):
        try:
            return _active_macos_uuids(), None
        except (OSError, RuntimeError):
            return None, "SKIPPED_ACTIVE_SCAN_FAILED"
    eff_proc = _DEFAULT_PROC if proc is None else proc
    if not eff_proc.is_dir():
        return None, "SKIPPED_NO_PROC"
    try:
        return _active_proc_uuids(eff_proc), None
    except OSError:
        return None, "PROC_UNREADABLE"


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
    by_inode: dict[tuple[int, int], list[Path]] = {}
    seen_paths: set[Path] = set()
    for path in candidates:
        if path in seen_paths or path.is_symlink() or not path.is_dir():
            continue
        seen_paths.add(path)
        try:
            st = path.lstat()
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        by_inode.setdefault((st.st_dev, st.st_ino), []).append(path)

    def _sandbox_rank(p: Path) -> tuple[int, str]:
        try:
            is_canon = p.resolve() == p.absolute()
        except OSError:
            is_canon = False
        return (0 if is_canon else 1, str(p))

    chosen = sorted(
        (min(paths, key=_sandbox_rank) for paths in by_inode.values()),
        key=str,
    )
    return [(path, "sandbox") for path in chosen]


def _active_proc_uuids(proc: Path) -> set[str]:
    found: set[str] = set()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().decode(errors="replace")
            found.update(m.lower() for m in _ANY_UUID_RE.findall(cmd))
            try:
                cwd_target = os.readlink(entry / "cwd")
                found.update(m.lower() for m in _ANY_UUID_RE.findall(cwd_target))
            except OSError:
                pass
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


def _session_stats(
    brain_dir: Path | None,
    db_files: Sequence[Path],
    *,
    mounts: Sequence[tuple[str, str]] = (),
    db_guard: SubtreeMountGuard | None = None,
    track_single_link_inodes: bool = False,
    tracked_inodes: AbstractSet[tuple[int, int]] = frozenset(),
) -> tuple[float, int, int, bool, dict[Path, tuple[int, int]], dict[tuple[int, int], int], int]:
    latest = 0.0
    total_logical = 0
    single_link_alloc = 0
    inodes: dict[tuple[int, int], int] = {}
    per_path: dict[Path, tuple[int, int]] = {}
    anchor_dev: int | None = None
    has_tracked = bool(tracked_inodes)

    for path in db_files:
        info = path.lstat()
        is_fuse = (
            db_guard.child_is_fuse(path.name)
            if db_guard is not None
            else path_is_fuse_or_remote(path, mounts)
        )
        if stat.S_ISLNK(info.st_mode) or is_fuse:
            return 0.0, 0, 0, True, {}, {}, 0
        if anchor_dev is None:
            anchor_dev = info.st_dev
        elif info.st_dev != anchor_dev:
            return 0.0, 0, 0, True, {}, {}, 0
        latest = max(latest, info.st_mtime)
        blk = info.st_blocks * 512
        total_logical += info.st_size
        per_path[path] = (blk, info.st_size)
        ikey = (info.st_dev, info.st_ino)
        if (
            not track_single_link_inodes
            and info.st_nlink == 1
            and ikey not in inodes
            and (not has_tracked or ikey not in tracked_inodes)
        ):
            single_link_alloc += blk
        else:
            prev = inodes.get(ikey)
            inodes[ikey] = blk if prev is None else min(prev, blk)

    if brain_dir is not None:
        b_info = brain_dir.lstat()
        if stat.S_ISLNK(b_info.st_mode) or has_fuse_or_remote_mount(brain_dir, mounts):
            return 0.0, 0, 0, True, {}, {}, 0
        if anchor_dev is not None and b_info.st_dev != anchor_dev:
            return 0.0, 0, 0, True, {}, {}, 0
        combined_tracked = tracked_inodes if not inodes else (set(tracked_inodes) | set(inodes))
        b_stats, _entries = scan_subtree_single_dev(
            brain_dir,
            mounts=mounts,
            reject_symlinks=True,
            collect_entries=False,
            track_single_link_inodes=track_single_link_inodes,
            tracked_inodes=combined_tracked,
        )
        if b_stats.has_symlink or b_stats.has_fuse_mount or b_stats.has_cross_dev:
            return 0.0, 0, 0, True, {}, {}, 0
        latest = max(latest, b_stats.latest_mtime)
        total_logical += b_stats.logical_bytes
        per_path[brain_dir] = (b_stats.allocated_bytes, b_stats.logical_bytes)
        single_link_alloc += b_stats.single_link_allocated_bytes
        for ikey, blk in b_stats.inode_bytes.items():
            prev = inodes.get(ikey)
            inodes[ikey] = blk if prev is None else min(prev, blk)

    return latest, total_logical, single_link_alloc + sum(inodes.values()), False, per_path, inodes, single_link_alloc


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


def plan_agy_sessions(
    home: Path,
    pressure: bool,
    *,
    proc: Path | None = None,
    now: float | None = None,
    mounts: Sequence[tuple[str, str]] = (),
    track_single_link_inodes: bool = False,
    tracked_inodes: AbstractSet[tuple[int, int]] = frozenset(),
) -> dict:
    """Pure read-only declarative plan for expired UUID sessions under ``<home>/.gemini/antigravity-cli``."""
    empty = {
        "status": "ABSENT",
        "expired_sessions": 0,
        "active_protected": 0,
        "recent_retained": 0,
        "logical_bytes": 0,
        "allocated_bytes": 0,
        "total_allocated_bytes": 0,
        "candidates": [],
        "sessions": [],
        "claimed_roots": [],
        "claimed_files": [],
        "retained_inodes": {},
        "retained_single_link_bytes": {},
    }
    cli_root = home / ".gemini" / "antigravity-cli"
    try:
        if cli_root.is_symlink() or not cli_root.is_dir() or path_is_fuse_or_remote(cli_root, mounts):
            return empty
        convs = cli_root / "conversations"
        brain = cli_root / "brain"
        if not convs.is_dir() and not brain.is_dir():
            return empty
    except OSError:
        return empty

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

    convs_guard = (
        prepare_subtree_mount_guard(convs, mounts)
        if convs.is_dir() and not convs.is_symlink()
        else None
    )
    total_inodes: dict[tuple[int, int], int] = {}
    total_single_link = 0
    running_tracked: set[tuple[int, int]] = set(tracked_inodes)
    uid_entries: list[
        tuple[
            str,
            Path | None,
            tuple[Path, ...],
            float,
            int,
            int,
            bool,
            dict[Path, tuple[int, int]],
            dict[tuple[int, int], int],
            int,
        ]
    ] = []
    for uid in sorted(set(db_by_uid) | set(brain_by_uid)):
        b_dir = brain_by_uid.get(uid)
        dbs = tuple(db_by_uid.get(uid, ()))
        try:
            latest, total_log, total_alloc, has_symlink, per_path, inodes_map, sl_alloc = _session_stats(
                b_dir,
                dbs,
                mounts=mounts,
                db_guard=convs_guard,
                track_single_link_inodes=track_single_link_inodes,
                tracked_inodes=running_tracked,
            )
        except OSError:
            continue
        if not has_symlink:
            total_single_link += sl_alloc
            for ikey, blk in inodes_map.items():
                prev = total_inodes.get(ikey)
                total_inodes[ikey] = blk if prev is None else min(prev, blk)
                running_tracked.add(ikey)
        uid_entries.append(
            (uid, b_dir, dbs, latest, total_log, total_alloc, has_symlink, per_path, inodes_map, sl_alloc)
        )

    total_allocated_bytes = total_single_link + sum(total_inodes.values())
    active_ids, err_status = _resolve_active_agy_uuids(proc)
    if err_status is not None or active_ids is None:
        return {**empty, "status": err_status or "SKIPPED_NO_PROC", "total_allocated_bytes": total_allocated_bytes}

    ts = time.time() if now is None else now
    cutoff = ts - idle_retention_seconds(pressure)
    expired_sessions = 0
    active_protected = 0
    recent_retained = 0
    logical_bytes = 0
    allocated_bytes = 0
    candidates: list[dict] = []
    sessions: list[dict] = []
    claimed_roots: list[str] = []
    claimed_files: list[str] = []
    retained_inodes: dict[str, dict[tuple[int, int], int]] = {}
    retained_single_link: dict[str, int] = {}

    def _record_retained(reason: str, inodes_map: dict[tuple[int, int], int], sl_alloc: int) -> None:
        if sl_alloc > 0:
            retained_single_link[reason] = retained_single_link.get(reason, 0) + sl_alloc
        if inodes_map:
            bucket = retained_inodes.setdefault(reason, {})
            for ikey, blk in inodes_map.items():
                prev = bucket.get(ikey)
                bucket[ikey] = blk if prev is None else min(prev, blk)

    for uid, b_dir, dbs, latest, total_log, total_alloc, has_symlink, per_path, inodes_map, sl_alloc in uid_entries:
        if b_dir is not None:
            claimed_roots.append(str(b_dir))
        claimed_files.extend(str(p) for p in dbs)
        if uid in active_ids:
            active_protected += 1
            _record_retained("process-or-lock", inodes_map, sl_alloc)
            continue
        if has_symlink:
            continue
        if latest >= cutoff:
            recent_retained += 1
            _record_retained("retention", inodes_map, sl_alloc)
            continue

        expired_sessions += 1
        logical_bytes += total_log
        allocated_bytes += total_alloc
        unit_id = f"agy_session:{uid}"
        sess_paths: list[str] = []
        for db_path in dbs:
            db_alloc, db_log = per_path[db_path]
            sess_paths.append(str(db_path))
            candidates.append(
                {
                    "item_id": f"agy_sessions:{db_path}",
                    "sub_deleter": "agy_sessions",
                    "category": "agy-sessions",
                    "priority_rank": 30,
                    "action_kind": "unlink_file",
                    "unit_id": unit_id,
                    "order_rank": 0,
                    "target_path": str(db_path),
                    "cover_roots": (str(db_path),),
                    "guards": frozenset({"proc_uuid_inactive"}),
                    "logical_bytes": db_log,
                    "allocated_bytes": db_alloc,
                    "group": str(cli_root),
                    "reason": "expired-agy-session",
                }
            )
        if b_dir is not None:
            b_alloc, b_log = per_path[b_dir]
            sess_paths.append(str(b_dir))
            candidates.append(
                {
                    "item_id": f"agy_sessions:{b_dir}",
                    "sub_deleter": "agy_sessions",
                    "category": "agy-sessions",
                    "priority_rank": 30,
                    "action_kind": "rmtree_dir",
                    "unit_id": unit_id,
                    "order_rank": 1,
                    "target_path": str(b_dir),
                    "cover_roots": (str(b_dir),),
                    "guards": frozenset({"proc_uuid_inactive"}),
                    "logical_bytes": b_log,
                    "allocated_bytes": b_alloc,
                    "group": str(cli_root),
                    "reason": "expired-agy-session",
                }
            )
        sessions.append(
            {
                "uid": uid,
                "db_files": dbs,
                "brain_dir": b_dir,
                "paths": sess_paths,
                "logical_bytes": total_log,
                "allocated_bytes": total_alloc,
            }
        )

    return {
        "status": "READY",
        "expired_sessions": expired_sessions,
        "active_protected": active_protected,
        "recent_retained": recent_retained,
        "logical_bytes": logical_bytes,
        "allocated_bytes": allocated_bytes,
        "total_allocated_bytes": total_allocated_bytes,
        "candidates": candidates,
        "sessions": sessions,
        "claimed_roots": claimed_roots,
        "claimed_files": claimed_files,
        "retained_inodes": retained_inodes,
        "retained_single_link_bytes": retained_single_link,
    }


def _apply_agy_sessions_internal(
    home: Path,
    pressure: bool,
    *,
    proc: Path | None = None,
    now: float | None = None,
    apply: bool = False,
    allowed_paths: AbstractSet[str] | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> tuple[AgySessionGcReport, int]:
    planned = plan_agy_sessions(home, pressure, proc=proc, now=now, mounts=mounts)
    status = planned["status"]
    if status != "READY":
        return _empty_agy_report(status), 0

    if not apply:
        return (
            {
                "status": "DRY_RUN",
                "expired_sessions": planned["expired_sessions"],
                "active_protected": planned["active_protected"],
                "recent_retained": planned["recent_retained"],
                "logical_bytes": planned["logical_bytes"],
                "removed_paths": 0,
            },
            0,
        )

    fresh_active, err_status = _resolve_active_agy_uuids(proc)
    if err_status is not None or fresh_active is None:
        return _empty_agy_report(err_status or "PROC_UNREADABLE"), 0

    expired_applied = 0
    active_protected = planned["active_protected"]
    logical_applied = 0
    removed_paths = 0
    freed_allocated = 0

    for sess in planned["sessions"]:
        if sess["uid"] in fresh_active:
            active_protected += 1
            continue
        if allowed_paths is not None and not all(
            _normalize_key_fast(p) in allowed_paths for p in sess["paths"]
        ):
            continue
        b_dir = sess["brain_dir"]
        if any(path_is_fuse_or_remote(db_p, mounts) for db_p in sess["db_files"]):
            continue
        if b_dir is not None and has_fuse_or_remote_mount(b_dir, mounts):
            continue
        expired_applied += 1
        logical_applied += sess["logical_bytes"]
        freed_allocated += sess["allocated_bytes"]
        for db_path in sess["db_files"]:
            db_path.unlink(missing_ok=True)
            removed_paths += 1
        if b_dir is not None and b_dir.exists():
            _remove_tree(b_dir)
            removed_paths += 1

    return (
        {
            "status": "APPLIED",
            "expired_sessions": expired_applied,
            "active_protected": active_protected,
            "recent_retained": planned["recent_retained"],
            "logical_bytes": logical_applied,
            "removed_paths": removed_paths,
        },
        freed_allocated,
    )


def _effective_gc_root(base: Path, gc_root: Path | None = None) -> Path | None:
    if gc_root is not None:
        return gc_root
    return (
        PRODUCTION_GC_ROOT
        if base.resolve() == Path(PRODUCTION_BASE).resolve() and PRODUCTION_GC_ROOT.is_dir()
        else None
    )


def _rebase_path(raw_path: str, logical_root: Path) -> Path:
    path = Path(raw_path)
    try:
        rel = path.relative_to(logical_root.resolve())
        return logical_root / rel
    except ValueError:
        return path


def _valid_hex_version_dirs(
    versions_dir: Path,
    *,
    pattern: re.Pattern[str] = VERSION_NAME_RE,
) -> list[str]:
    found: list[str] = []
    try:
        with os.scandir(versions_dir) as it:
            for entry in sorted(it, key=lambda e: e.name):
                if (
                    pattern.fullmatch(entry.name)
                    and not entry.is_symlink()
                    and entry.is_dir(follow_symlinks=False)
                ):
                    found.append(str(versions_dir / entry.name))
    except OSError:
        return []
    return found


def _is_fuse_path(
    path: Path,
    mounts: Sequence[tuple[str, str]],
    *,
    follow_leaf_symlink: bool = False,
) -> bool:
    return path_is_fuse_or_remote(path, mounts, follow_leaf_symlink=follow_leaf_symlink)


def _subtree_has_fuse_or_cross_dev(path: Path, mounts: Sequence[tuple[str, str]]) -> bool:
    if has_fuse_or_remote_mount(path, mounts):
        return True
    try:
        st, _entries = scan_subtree_single_dev(
            path, mounts=mounts, collect_entries=False, track_single_link_inodes=False
        )
    except OSError:
        return True
    return st.has_fuse_mount or st.has_cross_dev


def _effective_apply_mounts(
    proc_root: Path,
    caller_mounts: Sequence[tuple[str, str]] | None,
) -> tuple[tuple[str, str], ...]:
    """On apply, always prefer authoritative mounts from internal ``proc_root/mounts`` when readable."""
    target = None if (sys.platform == "darwin" and proc_root == Path("/proc")) else proc_root
    loaded = try_load_mount_fstypes(target)
    if loaded is not None:
        return loaded
    return tuple(caller_mounts) if caller_mounts is not None else ()


def _split_allowed_version_names(
    base: Path,
    eff_gc_root: Path | None,
    allowed_paths: AbstractSet[str],
) -> tuple[frozenset[str], frozenset[str] | None]:
    """Split path-qualified allowed version directories into strictly tree-isolated name sets."""
    versions_dir = base.absolute() / "versions"
    app_roots = {_normalize_key_fast(str(versions_dir))}
    versions_res: str | None = None
    if not versions_dir.is_symlink():
        try:
            versions_res = _normalize_key_fast(str(versions_dir.resolve()))
            app_roots.add(versions_res)
        except OSError:
            versions_res = None

    gc_roots: set[str] = set()
    gc_res: str | None = None
    if eff_gc_root is not None:
        gc_abs = eff_gc_root.absolute()
        gc_roots.add(_normalize_key_fast(str(gc_abs)))
        try:
            gc_res = _normalize_key_fast(str(gc_abs.resolve()))
            gc_roots.add(gc_res)
        except OSError:
            gc_res = None

    allowed_app: set[str] = set()
    allowed_gc: set[str] = set()
    for raw in allowed_paths:
        if not raw:
            continue
        norm = _normalize_key_fast(raw)
        if "/" not in norm or norm == "/":
            continue
        parent_str, name = norm.rsplit("/", 1)
        parent_str = parent_str or "/"
        if parent_str in app_roots:
            if VERSION_NAME_RE.fullmatch(name):
                allowed_app.add(name)
            continue
        if eff_gc_root is not None and parent_str in gc_roots:
            if GC_NAME_RE.fullmatch(name):
                allowed_gc.add(name)
            continue
        if norm.startswith("/") and not os.path.islink(norm):
            try:
                parent_res = _normalize_key_fast(str(Path(parent_str).resolve()))
            except OSError:
                continue
            if versions_res is not None and parent_res == versions_res and VERSION_NAME_RE.fullmatch(name):
                allowed_app.add(name)
            elif (
                eff_gc_root is not None
                and gc_res is not None
                and parent_res == gc_res
                and GC_NAME_RE.fullmatch(name)
            ):
                allowed_gc.add(name)

    return frozenset(allowed_app), (frozenset(allowed_gc) if eff_gc_root is not None else None)


def plan_retired_versions(
    base: Path,
    *,
    proc: Path | None = None,
    gc_root: Path | None = None,
    layout: Layout | None = None,
    mounts: Sequence[tuple[str, str]] = (),
    track_single_link_inodes: bool = False,
    tracked_inodes: AbstractSet[tuple[int, int]] = frozenset(),
) -> dict:
    """Pure read-only declarative plan for unreferenced ``versions/`` and ``runtime-gc/`` trees.

    Does not require ``euid == 0`` and never creates ``.runtime-version-switch.lock``; fails
    closed with zero candidates whenever any reference source or version subtree cannot be read.
    """
    empty = {
        "status": "ABSENT",
        "candidates": [],
        "claimed_roots": [],
        "retained_inodes": {},
        "retained_single_link_bytes": {},
        "total_allocated_bytes": 0,
        "error": "",
    }
    versions_dir = base / "versions"
    if not os.path.lexists(versions_dir):
        return empty
    if versions_dir.is_symlink() or not versions_dir.is_dir() or _is_fuse_path(versions_dir, mounts):
        return {**empty, "status": "REFUSED", "error": f"invalid versions directory: {versions_dir}"}

    eff_proc = _DEFAULT_PROC if proc is None else proc
    eff_gc_root = (
        layout.gc_root
        if (layout is not None and gc_root is None)
        else _effective_gc_root(base, gc_root)
    )
    if eff_gc_root is not None and _is_fuse_path(eff_gc_root, mounts, follow_leaf_symlink=True):
        return {**empty, "status": "REFUSED", "error": f"FUSE gc_root refused: {eff_gc_root}"}
    eff_layout = layout or Layout(root=base, proc=eff_proc, gc_root=eff_gc_root)
    claimed_roots = _valid_hex_version_dirs(versions_dir)

    scan_cache: dict[str, tuple[int, int, dict[tuple[int, int], int], int, bool]] = {}
    precomputed_sizes: dict[str, int] = {}
    total_inodes: dict[tuple[int, int], int] = {}
    total_single_link = 0
    seen_total_keys: set[str] = set()
    running_tracked: set[tuple[int, int]] = set(tracked_inodes)

    def _canonical_tree_key(tree_path: Path) -> str:
        try:
            return _normalize_key_fast(str(tree_path.resolve()))
        except OSError:
            return _normalize_key_fast(str(tree_path))

    def _scan_version_tree(tree_path: Path) -> tuple[int, int, dict[tuple[int, int], int], int, bool]:
        key = _normalize_key_fast(str(tree_path))
        cached = scan_cache.get(key)
        if cached is not None:
            return cached
        if not tree_path.is_dir() or tree_path.is_symlink():
            res: tuple[int, int, dict[tuple[int, int], int], int, bool] = (0, 0, {}, 0, False)
            scan_cache[key] = res
            return res
        st, _entries = scan_subtree_single_dev(
            tree_path,
            mounts=mounts,
            collect_entries=False,
            track_single_link_inodes=track_single_link_inodes,
            tracked_inodes=running_tracked,
        )
        unsafe = st.has_fuse_mount or st.has_cross_dev
        res = (st.allocated_bytes, st.logical_bytes, st.inode_bytes, st.single_link_allocated_bytes, unsafe)
        if st.inode_bytes:
            running_tracked.update(st.inode_bytes)
        scan_cache[key] = res
        precomputed_sizes[key] = res[0]
        res_key = _canonical_tree_key(tree_path)
        precomputed_sizes[res_key] = res[0]
        scan_cache.setdefault(res_key, res)
        return res

    def _merge_total_tree(tree_path: Path) -> None:
        nonlocal total_single_link
        c_key = _canonical_tree_key(tree_path)
        if c_key in seen_total_keys:
            return
        seen_total_keys.add(c_key)
        _alloc, _log, ino_map, sl_alloc, _unsafe = _scan_version_tree(tree_path)
        total_single_link += sl_alloc
        for ikey, blk in ino_map.items():
            prev = total_inodes.get(ikey)
            total_inodes[ikey] = blk if prev is None else min(prev, blk)

    try:
        for v_dir_str in claimed_roots:
            _merge_total_tree(Path(v_dir_str))
        if eff_gc_root is not None and eff_gc_root.is_dir():
            gc_scan_root = eff_gc_root.resolve() if eff_gc_root.is_symlink() else eff_gc_root
            for gc_v_str in _valid_hex_version_dirs(gc_scan_root, pattern=GC_NAME_RE):
                _merge_total_tree(Path(gc_v_str))
        total_allocated_bytes = total_single_link + sum(total_inodes.values())

        report = retire_versions(eff_layout, apply=False, precomputed_sizes=precomputed_sizes)

        candidates: list[dict] = []
        retained_inodes: dict[str, dict[tuple[int, int], int]] = {}
        retained_single_link: dict[str, int] = {}
        seen_retained_keys: set[str] = set()

        def _add_retained_tree(tree_path: Path) -> None:
            c_key = _canonical_tree_key(tree_path)
            if c_key in seen_retained_keys:
                return
            seen_retained_keys.add(c_key)
            _alloc, _log, ino_map, sl_alloc, _unsafe = _scan_version_tree(tree_path)
            if sl_alloc > 0:
                retained_single_link["version-retained"] = retained_single_link.get("version-retained", 0) + sl_alloc
            if not ino_map:
                return
            bucket = retained_inodes.setdefault("version-retained", {})
            for ikey, blk in ino_map.items():
                prev = bucket.get(ikey)
                bucket[ikey] = blk if prev is None else min(prev, blk)

        def _collect_section(section: dict, logical_root: Path, group_root: Path, *, is_gc_tree: bool) -> None:
            reason = "unreferenced-gc-version" if is_gc_tree else "unreferenced-version"
            prefix = "gc" if is_gc_tree else "app"
            for name in (section.get("keep") or {}):
                kept_path = group_root / name
                _add_retained_tree(kept_path)
                if str(kept_path) not in claimed_roots:
                    claimed_roots.append(str(kept_path))
            for row in (section.get("candidates") or []):
                name = str(row["name"])
                raw_p = str(row.get("path") or (group_root / name))
                c_path = _rebase_path(raw_p, logical_root)
                if c_path.is_dir() and not c_path.is_symlink():
                    alloc_b, log_b, _ino, _sl, unsafe_mount = _scan_version_tree(c_path)
                else:
                    alloc_b = int(row.get("size_bytes") or 0)
                    log_b = alloc_b
                    unsafe_mount = has_fuse_or_remote_mount(c_path, mounts)
                if str(c_path) not in claimed_roots:
                    claimed_roots.append(str(c_path))
                if unsafe_mount:
                    _add_retained_tree(c_path)
                    continue
                candidates.append(
                    {
                        "item_id": f"retired_versions:{prefix}:{name}",
                        "sub_deleter": "retired_versions",
                        "category": "retired-versions",
                        "priority_rank": 40,
                        "action_kind": "rmtree_dir",
                        "unit_id": f"retired_version:{prefix}:{name}",
                        "order_rank": 0,
                        "target_path": str(c_path),
                        "cover_roots": (str(c_path),),
                        "guards": frozenset({"root_euid", "version_switch_lock", "exclusive_version_lease"}),
                        "logical_bytes": log_b,
                        "allocated_bytes": alloc_b,
                        "group": str(group_root),
                        "reason": reason,
                        "version_name": name,
                        "is_gc_tree": is_gc_tree,
                    }
                )

        _collect_section(report, base, versions_dir, is_gc_tree=False)
        gc_section = report.get("runtime_gc")
        if eff_gc_root is not None and isinstance(gc_section, dict) and gc_section.get("status") != "ABSENT":
            _collect_section(gc_section, eff_gc_root, eff_gc_root, is_gc_tree=True)
    except (RetirementRefused, OSError, RuntimeError) as exc:
        total_allocated_bytes = total_single_link + sum(total_inodes.values())
        msg = str(exc)
        status = (
            "SKIPPED_UNREADABLE_REFS"
            if isinstance(exc, PermissionError) or any(marker in msg for marker in _UNREADABLE_REF_MARKERS)
            else "REFUSED"
        )
        return {
            "status": status,
            "candidates": [],
            "claimed_roots": claimed_roots,
            "retained_inodes": {},
            "retained_single_link_bytes": {},
            "total_allocated_bytes": total_allocated_bytes,
            "error": msg,
        }

    return {
        "status": "READY",
        "candidates": candidates,
        "claimed_roots": claimed_roots,
        "retained_inodes": retained_inodes,
        "retained_single_link_bytes": retained_single_link,
        "total_allocated_bytes": total_allocated_bytes,
        "error": "",
    }


def retire_scheduled_versions(
    base: Path,
    *,
    explicit_keep: Sequence[str] = (),
    allowed_paths: AbstractSet[str] | None = None,
    gc_root: Path | None = None,
    mounts: Sequence[tuple[str, str]] | None = None,
) -> ScheduledRetirementReport:
    """Retire unreferenced immutable ``versions/`` & ``runtime-gc/`` trees when invoked as root.

    Always inspects real ``version_retirement._DEFAULT_PROC`` (never accepts CLI ``--proc``)
    and enforces FUSE/remote mount and symlink guards against real ``_DEFAULT_PROC/mounts``.
    """
    versions_dir = base / "versions"
    if not os.path.lexists(versions_dir):
        return {"status": "SKIPPED_NO_VERSIONS", "removed": [], "gc_removed": [], "error": ""}
    if versions_dir.is_symlink() or not versions_dir.is_dir():
        return {"status": "REFUSED", "removed": [], "gc_removed": [], "error": f"invalid versions directory: {versions_dir}"}
    if os.geteuid() != 0:
        return {"status": "SKIPPED_NOT_ROOT", "removed": [], "gc_removed": [], "error": ""}
    eff_mounts = _effective_apply_mounts(vr._DEFAULT_PROC, mounts)
    if _is_fuse_path(versions_dir, eff_mounts):
        return {"status": "REFUSED", "removed": [], "gc_removed": [], "error": f"FUSE versions directory refused: {versions_dir}"}
    eff_gc_root = _effective_gc_root(base, gc_root)
    if eff_gc_root is not None and _is_fuse_path(eff_gc_root, eff_mounts, follow_leaf_symlink=True):
        return {"status": "REFUSED", "removed": [], "gc_removed": [], "error": f"FUSE gc_root refused: {eff_gc_root}"}
    layout = Layout(root=base, proc=vr._DEFAULT_PROC, gc_root=eff_gc_root)
    retire_kwargs: dict[str, object] = {"apply": True}
    if allowed_paths is not None:
        allowed_app, allowed_gc = _split_allowed_version_names(base, eff_gc_root, allowed_paths)
        allowed_app = frozenset(
            name for name in allowed_app if not _subtree_has_fuse_or_cross_dev(versions_dir / name, eff_mounts)
        )
        if allowed_gc is not None and eff_gc_root is not None:
            gc_check_root = eff_gc_root.resolve() if eff_gc_root.is_symlink() else eff_gc_root
            allowed_gc = frozenset(
                name for name in allowed_gc if not _subtree_has_fuse_or_cross_dev(gc_check_root / name, eff_mounts)
            )
        retire_kwargs["allowed_app_names"] = allowed_app
        retire_kwargs["allowed_gc_names"] = allowed_gc
    else:
        app_dirs = [Path(p) for p in _valid_hex_version_dirs(versions_dir)]
        unsafe_app = {d.name for d in app_dirs if _subtree_has_fuse_or_cross_dev(d, eff_mounts)}
        if unsafe_app:
            retire_kwargs["allowed_app_names"] = frozenset(d.name for d in app_dirs if d.name not in unsafe_app)
        if eff_gc_root is not None and eff_gc_root.is_dir():
            gc_check_root = eff_gc_root.resolve() if eff_gc_root.is_symlink() else eff_gc_root
            gc_dirs = [Path(p) for p in _valid_hex_version_dirs(gc_check_root, pattern=GC_NAME_RE)]
            unsafe_gc = {d.name for d in gc_dirs if _subtree_has_fuse_or_cross_dev(d, eff_mounts)}
            if unsafe_gc:
                retire_kwargs["allowed_gc_names"] = frozenset(d.name for d in gc_dirs if d.name not in unsafe_gc)
    try:
        if explicit_keep:
            report = retire_versions(layout, explicit_keep, **retire_kwargs)  # type: ignore[arg-type]
        else:
            report = retire_versions(layout, **retire_kwargs)  # type: ignore[arg-type]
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


def apply_scheduled_extras_accounted(
    base: Path,
    home: Path,
    pressure: bool,
    *,
    proc: Path | None = None,
    apply: bool = False,
    allowed_agy_paths: AbstractSet[str] | None = None,
    allowed_version_paths: AbstractSet[str] | None = None,
    explicit_keep_versions: Sequence[str] = (),
    now: float | None = None,
    mounts: Sequence[tuple[str, str]] = (),
    gc_root: Path | None = None,
) -> tuple[AgySessionGcReport, ScheduledRetirementReport | None, int]:
    """Run extra scheduled GC maintenance steps and return exact agy freed allocated bytes.

    When ``apply=True``, CLI ``proc`` is strictly ignored: both ``agy_sessions`` live-process
    re-checks and ``retire_scheduled_versions`` use internal ``_DEFAULT_PROC``.
    """
    native_darwin = sys.platform == "darwin" and _DEFAULT_PROC == Path("/proc")
    if apply:
        effective_proc: Path | None = None if native_darwin else _DEFAULT_PROC
    else:
        effective_proc = (None if native_darwin else _DEFAULT_PROC) if proc is None else proc
    effective_mounts = _effective_apply_mounts(_DEFAULT_PROC, mounts) if apply else mounts
    agy, agy_freed = _apply_agy_sessions_internal(
        home,
        pressure,
        proc=effective_proc,
        now=now,
        apply=apply,
        allowed_paths=allowed_agy_paths,
        mounts=effective_mounts,
    )
    retired = (
        retire_scheduled_versions(
            base,
            explicit_keep=explicit_keep_versions,
            allowed_paths=allowed_version_paths,
            gc_root=gc_root,
            mounts=effective_mounts,
        )
        if apply
        else None
    )
    return agy, retired, agy_freed


def apply_scheduled_extras(
    base: Path,
    home: Path,
    pressure: bool,
    *,
    proc: Path | None = None,
    apply: bool = False,
    allowed_agy_paths: AbstractSet[str] | None = None,
    allowed_version_paths: AbstractSet[str] | None = None,
    explicit_keep_versions: Sequence[str] = (),
    now: float | None = None,
    mounts: Sequence[tuple[str, str]] = (),
    gc_root: Path | None = None,
) -> tuple[AgySessionGcReport, ScheduledRetirementReport | None]:
    """Run extra scheduled GC maintenance steps (returns agy session report and optional retirement report)."""
    agy, retired, _freed = apply_scheduled_extras_accounted(
        base,
        home,
        pressure,
        proc=proc,
        apply=apply,
        allowed_agy_paths=allowed_agy_paths,
        allowed_version_paths=allowed_version_paths,
        explicit_keep_versions=explicit_keep_versions,
        now=now,
        mounts=mounts,
        gc_root=gc_root,
    )
    return agy, retired
