"""Lifecycle collection of regenerable runtime media; never collect recordings.

Plans use file metadata, live /proc activity and structured lifecycle records,
including the publication registry.  They deliberately do not scan prose
references or hash media. The default is read-only; applying an explicitly
reviewed plan does not enable future applies.
"""

from __future__ import annotations

import argparse
import ctypes
from collections import Counter
from collections.abc import Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import time
from typing import Any, Callable
import uuid

from src.autoslice.base_default import default_base
from src.autoslice.batch_items import ItemBatch
from src.autoslice.completed_review_recycle import plan_completed_reviews, recycle_scheduled
from src.autoslice import evidence_lease, runtime_gc_extras as gc_extras
from src.autoslice.idle_retention import idle_retention_seconds
from src.autoslice.manual_lane.layout import LANE_DIR, configured_host_paths, profile_guard
from src.autoslice.manual_lane.state import ClipState, inspect_clip_run_lock
from src.autoslice.manual_lane.title_history import clip_facts, lane_published, package_id
from src.autoslice.publication_registry import published_at, verified_publication
from src.autoslice.runtime_gc_core import (
    HISTORY_SCHEMA,
    MIN_RECORDED_RUN_IDS_WINDOW,
    RECORDED_RUN_IDS_JOURNAL_MULTIPLIER,
    DeclarativeCandidate,
    GcRunObservation,
    ObservedNode,
    _normalize_key_fast,
    account_hardlinks,
    audit_uncovered_space,
    fold_history_ledger,
    reduce_declarative_plan,
)
from src.autoslice.runtime_gc_fs import (
    SubtreeMountGuard,
    _is_under_or_equal_norm,
    _mount_depth,
    is_fuse_or_remote_mount,
    load_mount_fstypes,
    prepare_subtree_mount_guard,
)

DAY = 86400
GIB = 1024**3
SCHEMA = "runtime-lifecycle-gc.v1"
SELF_TOUCH_SCHEMA = "runtime-gc-self-touch.v2"
MEDIA = frozenset({
    ".mp4", ".mkv", ".mov", ".webm", ".flv", ".ts", ".m4s", ".avi", ".wav", ".mp3", ".m4a",
    ".flac", ".aac", ".ogg", ".opus", ".pcm", ".f32le", ".s16le", ".raw", ".png", ".jpg", ".jpeg", ".webp", ".gif"})
TEXT = frozenset({".json", ".jsonl", ".md", ".txt", ".srt", ".ass", ".lrc", ".xml", ".csv", ".yaml", ".yml"})
MEDIA_ROLES = frozenset({"video", "audio", "cover", "cover_title_mask", "cover_pre_overlay", "cover_route_background"})
ACTIVE = frozenset({"running", "processing", "in_progress", "producing", "rendering"})
RECORDING = re.compile(r"\d+_\d{8}-\d{2}-\d{2}-\d{2}\.(mp4|flv|mkv|ts|m4s)$", re.I)
BY_CID = frozenset({"out", "delivery", "manual-work"})  # <date>/<cid> workspaces; a lane work root's date dirs hold clips whose state is <root>/lane/task/state
SKIP_DIRS = frozenset({"recording", "recordings", "source-recordings"})
NO_MEDIA_DIRS = frozenset({".git", ".venv", "venv", "node_modules"})
RUNTIME_REGISTRY = Path("state") / "publication_registry.runtime.v1.json"
TERMINAL_DISCARD = frozenset({"candidate_rejected", "rejected", "abandoned", "superseded"})
# A concluded operator run declares itself terminal; free-form RESULT statuses do not.
RUN_LIFECYCLE, RUN_LIFECYCLE_SCHEMA = "RUN-LIFECYCLE.json", "run-lifecycle.v1"
# Non-media reclaim of terminal runs (docs/pipeline/10 "运行时媒体生命周期 GC").
NONMEDIA_CATEGORIES = frozenset({"out", "private-runs", "sandbox"})
DECISION_RECORD_MAX_BYTES = 1024**2
DECISION_KIND = re.compile(
    r"(^|[._-])(spec|recipe|range|interval|boundary|clock|result|state|status|done|decision|verdict|"
    r"receipt|record|checkpoint|provenance|clip-context|manifest|upload|uploaded|public_verify|"
    r"season_verify|publication|registry|completed|usage|journal|ledger|readme)([._-]|$)", re.I)
CODE_SUFFIXES = frozenset({".py", ".pyc", ".pyo"})
CODE_DIRS = frozenset({"__pycache__", ".pytest_cache", "site-packages", ".venv", "venv", "node_modules"})
COMMIT_FILES = frozenset({"DEPLOYED_COMMIT", "SOURCE_COMMIT"})
COMMIT_FIELDS = ("deployed_commit", "source_commit", "code_commit", "readlink_current")
CODE_SOURCE_SCHEMA = "runtime-gc-code-source.v1"
DEFAULT_AUDIT_MIN_BYTES = 64 * 1024**2
HISTORY_FILENAME = "runtime-gc-history.json"
DISABLE_HOST_PROFILES_ENV = "AUTOSLICE_RUNTIME_GC_DISABLE_HOST_PROFILES"
_DEFAULT_PROC: Path = Path("/proc")
RETAINED_REASON_PRIORITY: tuple[str, ...] = (
    "recording",
    "explicit-preserve",
    "evidence-lease",
    "published-input",
    "published-unresolved",
    "registry-hold",
    "profile-configured",
    "process-or-lock",
    "recent-write",
    "in-progress",
    "publication-unverified",
    "retention",
    "review-incomplete-or-corrupt",
    "version-retained",
)
_RETAINED_REASON_RANK = {reason: idx for idx, reason in enumerate(RETAINED_REASON_PRIORITY)}
_CURRENT_MOUNTS: tuple[tuple[str, str], ...] = ()
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LANE_TASK_KNOWN_DIRS = ("state", "auto", "songs", "discover", "listen-queue", "run-logs")
LANE_TASK_CLIP_INDEXED_DIRS = ("clips", "trim-cpa")
_REQUIRED_DAILY_KEYS = frozenset({
    "day_utc",
    "latest_timestamp_epoch",
    "latest_free_bytes",
    "min_free_bytes",
    "latest_pressure",
    "latest_bucket_allocated_bytes",
    "latest_retained_reason_allocated_bytes",
    "max_retained_total_allocated_bytes",
    "latest_uncovered_allocated_bytes",
    "max_uncovered_allocated_bytes",
    "latest_trapped_by_hardlink_bytes",
    "max_trapped_by_hardlink_bytes",
    "cumulative_accounted_freed_bytes",
    "runs_total",
    "runs_applied",
    "runs_partial",
    "runs_refused",
})


def read_json(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def metadata_json(path: Path) -> dict:
    """Historic run summaries are optional; malformed prose cannot veto all GC."""
    try:
        if path.exists() and path.stat().st_size > 16 * 1024**2:
            return {}
        return read_json(path)
    except (ValueError, UnicodeError):
        return {}


def identity(info: os.stat_result) -> dict:
    return {"device": info.st_dev, "inode": info.st_ino, "size": info.st_size,
            "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns, "links": info.st_nlink}


def under(path: Path, parent: Path) -> bool:
    # Path.parents constructs every intermediate Path on each query. This
    # predicate is hot for every media × live-path/publication/group lookup.
    return (not path.is_absolute() if not parent.parts else
            path.parts[:len(parent.parts)] == parent.parts)


def _authority_path(row: dict) -> Path | None:
    proof = row.get("publication_reconciliation")
    authority = proof.get("authority") if isinstance(proof, Mapping) else None
    return Path(str(authority["path"])) if isinstance(authority, Mapping) and authority.get("path") else None


def _published_manifest(row: dict) -> Path:
    """The manifest the row's receipt was written for, from the receipt's content (not where it is stored)."""
    path = _authority_path(row)
    document = metadata_json(path) if path else {}
    bound = document.get("manifest") or (document.get("evidence") or {}).get("manifest")
    return Path(str(bound.get("path") or "/")) if isinstance(bound, Mapping) else Path("/")


def state_rows(base: Path) -> dict[tuple[str, str], dict]:
    rows = {}
    for path in sorted((base / "state").glob("????-??-??.json")):
        state = read_json(path)
        # Current rows outrank historical attempts with the same candidate id.
        for key in ("talk_superseded_attempts", "song_superseded_attempts", "picks", "songs", "pending_talk", "pending_song"):
            for raw in state.get(key, []) if isinstance(state.get(key), list) else []:
                if not isinstance(raw, dict):
                    continue
                cid = str(raw.get("candidate_id") or raw.get("cid") or "")
                if not cid or "/" in cid or cid in {".", ".."}:
                    continue
                row = dict(raw)
                if "superseded" in key:
                    row["status"] = "superseded"
                elif key.startswith("pending"):
                    row["status"] = row.get("status") or "blocked"
                rows[(path.stem, cid)] = row
    return rows


@dataclass
class Publications:
    """Bytes the publication registry still needs; no lifecycle collects them."""
    base: Path
    rows: dict[tuple[str, str], dict] = field(default_factory=dict)
    inputs: set[Path] = field(default_factory=set)
    input_aliases: set[Path] = field(default_factory=set)
    input_inodes: set[tuple[int, int]] = field(default_factory=set)
    input_dentries: set[tuple[int, int, str, int, int]] = field(default_factory=set)
    unresolved_dirs: set[Path] = field(default_factory=set)
    unresolved_dir_aliases: set[Path] = field(default_factory=set)
    unresolved: re.Pattern | None = None
    held: re.Pattern | None = None

    def guard(self, path: Path, info: Any = None) -> str:
        if path in self.inputs or path in self.input_aliases:
            return "published-input"
        if info is not None and self.input_inodes and (info.st_dev, info.st_ino) in self.input_inodes:
            if not self.input_dentries:
                return "published-input"
            try:
                par_st = path.parent.stat()
                if (par_st.st_dev, par_st.st_ino, path.name, info.st_dev, info.st_ino) in self.input_dentries:
                    return "published-input"
            except OSError:
                pass
        if not (self.unresolved or self.unresolved_dirs or self.unresolved_dir_aliases or self.held):
            return ""
        name = str(path.relative_to(self.base)) if under(path, self.base) else str(path)
        if (
            (self.unresolved and self.unresolved.search(name))
            or any(under(path, d) for d in self.unresolved_dirs)
            or any(under(path, d) for d in self.unresolved_dir_aliases)
        ):
            return "published-unresolved"
        return "registry-hold" if self.held and self.held.search(name) else ""

    def guards_group(self, cid: str) -> str:
        if cid and self.unresolved and self.unresolved.fullmatch(cid):
            return "published-unresolved"
        return "registry-hold" if cid and self.held and self.held.fullmatch(cid) else ""


def _id_pattern(ids: set[str]) -> re.Pattern | None:
    ids = {cid for cid in ids if cid}
    return re.compile("|".join(re.escape(cid) for cid in sorted(ids, key=len, reverse=True))) if ids else None


def publications(
    base: Path,
    rows: dict,
    registry_path: Path | None = None,
    *,
    alias_pairs: Sequence[tuple[str, str]] = (),
    canonical_root_map: Mapping[str, str] | None = None,
) -> Publications:
    """Registry plus daily rows; an unreadable registry raises (fail closed)."""
    from src.autoslice.first_publication_boundary import published_recall_inputs
    from src.autoslice.publication_registry import _candidate_ids, load_publication_registry

    registry = load_publication_registry(registry_path, runtime_path=base / RUNTIME_REGISTRY)
    result, published, held, unresolved = Publications(base), [], set(), set()
    has_aliases = bool(alias_pairs or canonical_root_map)
    base_norm = _normalize_key_fast(str(base.absolute()))

    def _map_to_base(p: Path) -> Path:
        if under(p, base) or not has_aliases or not p.is_absolute():
            return p
        if _CURRENT_MOUNTS and is_fuse_or_remote_mount(str(p), _CURRENT_MOUNTS):
            return p
        alts = _expand_path_aliases([str(p)], alias_pairs, canonical_root_map)
        for alt in sorted(alts):
            if _is_under_or_equal_norm(alt, base_norm):
                return Path(alt)
        return p

    for row in registry["entries"]:
        if row.get("status") == "published":
            ids = sorted(_candidate_ids(row) - {""})
            for cid in ids:
                result.rows[(str(row.get("recording_date") or ""), cid)] = {**row, "candidate_id": cid, "_registry": True}
            published.append((row, ids))
        elif row.get("status") == "hold_pending_review":
            held.add(str(row["candidate_id"]))
    published.extend((row, [cid]) for (_, cid), row in rows.items()
                     if row.get("status") in {"published", "covered_by_publication"})
    for row, ids in published:
        path = _authority_path(row)
        if path is None:
            unresolved.update(ids)
            continue
        files, complete = published_recall_inputs(
            path,
            ids,
            within=base,
            normalize_path=_map_to_base if has_aliases else None,
        )
        result.inputs |= files
        for f_path in files:
            if has_aliases:
                for alt in _expand_path_aliases([str(f_path)], alias_pairs, canonical_root_map):
                    result.input_aliases.add(Path(alt))
            f_norm = _normalize_key_fast(str(f_path))
            if not _no_internal_symlink(base_norm, f_norm):
                continue
            try:
                f_st = f_path.lstat()
                if stat.S_ISREG(f_st.st_mode):
                    result.input_inodes.add((f_st.st_dev, f_st.st_ino))
                    par_st = f_path.parent.stat()
                    result.input_dentries.add(
                        (par_st.st_dev, par_st.st_ino, f_path.name, f_st.st_dev, f_st.st_ino)
                    )
            except OSError:
                pass
        if not complete:
            unresolved.update(ids)
            norm_auth = _map_to_base(path)
            if base in norm_auth.parent.parents:  # the package directory, never the whole runtime
                result.unresolved_dirs.add(norm_auth.parent)
                if has_aliases:
                    for alt in _expand_path_aliases([str(norm_auth.parent)], alias_pairs, canonical_root_map):
                        result.unresolved_dir_aliases.add(Path(alt))
    result.unresolved, result.held = _id_pattern(unresolved), _id_pattern(held)
    return result


@dataclass
class Activity:
    paths: set[Path] = field(default_factory=set)
    inodes: set[tuple[int, int]] = field(default_factory=set)
    candidate_ids: set[str] = field(default_factory=set)
    runner_locked: bool = False


_DARWIN_EXTERNAL_MOUNT_PREFIXES = ("/Volumes/", "/Network/", "/net/", "/mnt/")
_DARWIN_LOCAL_SPEC_PREFIXES = ("/tmp/", "/private/tmp/", "/var/", "/private/var/", "/Users/", "/home/")


def _is_safe_local_spec_path(
    norm_val: str,
    base: Path,
    mounts: Sequence[tuple[str, str]],
) -> bool:
    """Pure lexical check: never stat/open `--spec` paths on FUSE or external mounts."""
    if not norm_val.startswith("/"):
        return False
    if mounts and is_fuse_or_remote_mount(norm_val, mounts):
        return False
    base_norm = _normalize_key_fast(str(base.absolute()))
    for ext_prefix in _DARWIN_EXTERNAL_MOUNT_PREFIXES:
        ext_root = ext_prefix.rstrip("/")
        if _is_under_or_equal_norm(norm_val, ext_root) and not _is_under_or_equal_norm(base_norm, ext_root):
            return False
    if _is_under_or_equal_norm(norm_val, base_norm):
        return True
    return any(_is_under_or_equal_norm(norm_val, p.rstrip("/")) for p in _DARWIN_LOCAL_SPEC_PREFIXES)


def _read_json_nofollow(path_str: str) -> dict:
    """Read a small JSON file using O_RDONLY | O_NOFOLLOW; return {} on any error."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path_str, flags)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 2 * 1024 * 1024:
            return {}
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
            fd = -1
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _activity_macos(base: Path) -> Activity:
    """Fail-closed macOS live activity scan via `/bin/ps`, `/usr/sbin/lsof -b -w -nP -F pcfidn`, and `runner.lock` flock.

    Strictly zero VFS stat/lstat/readlink/open calls on FUSE or external mount paths.
    """
    mounts = load_mount_fstypes(None)
    result = Activity()

    try:
        ps_proc = subprocess.run(
            ["/bin/ps", "-axo", "pid=,uid=,command="],
            capture_output=True,
            text=True,
            errors="surrogateescape",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"macos ps activity scan failed: {exc}") from exc
    if ps_proc.returncode != 0:
        raise RuntimeError(f"macos ps activity scan failed (rc={ps_proc.returncode})")

    valid_pids = 0
    for line in ps_proc.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        valid_pids += 1
        cmd_str = parts[2]
        try:
            tokens = shlex.split(cmd_str)
        except ValueError:
            tokens = cmd_str.split()
        for idx, tok in enumerate(tokens):
            if tok.startswith("/"):
                result.paths.add(Path(posixpath.normpath(tok)))
            spec_val: str | None = None
            if tok == "--spec" and idx + 1 < len(tokens):
                spec_val = tokens[idx + 1]
            elif tok.startswith("--spec="):
                spec_val = tok.split("=", 1)[1]
            if spec_val and spec_val.startswith("/"):
                norm_spec = posixpath.normpath(spec_val)
                if _is_safe_local_spec_path(norm_spec, base, mounts):
                    spec_doc = _read_json_nofollow(norm_spec)
                    if cid := str(spec_doc.get("candidate_id") or spec_doc.get("cid") or ""):
                        result.candidate_ids.add(cid)
    if valid_pids == 0:
        raise RuntimeError("macos ps activity scan returned zero valid process records")

    try:
        lsof_proc = subprocess.run(
            ["/usr/sbin/lsof", "-b", "-w", "-nP", "-F", "pcfiDn"],
            capture_output=True,
            text=True,
            errors="surrogateescape",
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"macos lsof activity scan failed: {exc}") from exc

    if lsof_proc.returncode not in (0, 1):
        raise RuntimeError(f"macos lsof activity scan failed (rc={lsof_proc.returncode})")

    lsof_lines = [ln for ln in lsof_proc.stdout.splitlines() if ln]
    if not lsof_lines or not lsof_lines[0].startswith("p"):
        raise RuntimeError(f"macos lsof activity scan returned malformed or empty output (rc={lsof_proc.returncode})")

    cur_dev: int | None = None
    cur_ino: int | None = None
    seen_p = False
    seen_n = False
    for line in lsof_lines:
        tag, val = line[0], line[1:]
        if tag == "p":
            if val.isdigit():
                seen_p = True
            cur_dev = None
            cur_ino = None
        elif tag == "f":
            cur_dev = None
            cur_ino = None
        elif tag == "D":
            try:
                cur_dev = int(val, 0)
            except ValueError:
                cur_dev = None
        elif tag == "i":
            try:
                cur_ino = int(val, 10)
                if cur_dev is not None:
                    result.inodes.add((cur_dev, cur_ino))
            except ValueError:
                cur_ino = None
        elif tag == "n":
            seen_n = True
            if val.startswith("/"):
                result.paths.add(Path(posixpath.normpath(val)))
            if cur_dev is not None and cur_ino is not None:
                result.inodes.add((cur_dev, cur_ino))

    if not seen_p or (lsof_proc.returncode != 0 and not seen_n):
        raise RuntimeError(f"macos lsof activity scan incomplete (rc={lsof_proc.returncode})")

    lock_path = base / "runner.lock"
    try:
        l_st = os.lstat(lock_path)
    except FileNotFoundError:
        l_st = None
    except OSError:
        # Fail closed if runner.lock exists in an unreadable/unstatable state.
        result.runner_locked = True
        l_st = None
    if l_st is not None and stat.S_ISREG(l_st.st_mode):
        fd = -1
        locked_acquired = False
        try:
            fd = os.open(lock_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked_acquired = True
            except BlockingIOError:
                result.runner_locked = True
        except FileNotFoundError:
            pass
        except OSError:
            result.runner_locked = True
        finally:
            if fd >= 0:
                if locked_acquired:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                try:
                    os.close(fd)
                except OSError:
                    pass
    return result


def activity(base: Path, proc: Path | None = None) -> Activity:
    """Read real open descriptors and kernel locks, including cwd/spec ownership."""
    if proc is None and sys.platform == "darwin" and _DEFAULT_PROC == Path("/proc"):
        return _activity_macos(base)
    proc_root = _DEFAULT_PROC if proc is None else proc
    result = Activity()
    if not proc_root.is_dir():
        raise RuntimeError("live /proc inspection is required")
    euid = os.geteuid()
    nonroot_self_owned_base = False
    if euid != 0:
        try:
            b_lst = os.lstat(base)
            b_st = os.stat(base)
            if (
                not stat.S_ISLNK(b_lst.st_mode)
                and stat.S_ISDIR(b_st.st_mode)
                and b_lst.st_uid == euid
                and b_st.st_uid == euid
            ):
                nonroot_self_owned_base = True
        except OSError:
            nonroot_self_owned_base = False
    lock_path = base / "runner.lock"
    lock_inode: tuple[int, int] | None = None
    try:
        l_st = os.lstat(lock_path)
        if stat.S_ISREG(l_st.st_mode):
            lock_inode = (l_st.st_dev, l_st.st_ino)
    except OSError:
        pass
    locked = set()
    for line in (proc_root / "locks").read_text().splitlines():
        for token in line.split():
            if re.fullmatch(r"[0-9a-fA-F]+:[0-9a-fA-F]+:\d+", token):
                major, minor, inode = token.split(":")
                locked.add((os.makedev(int(major, 16), int(minor, 16)), int(inode)))
    if lock_inode is not None and lock_inode in locked:
        result.runner_locked = True
    mounts: tuple[tuple[str, str], ...] | None = None
    for process in proc_root.iterdir():
        if not process.name.isdigit():
            continue
        try:
            proc_st = os.lstat(process)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as exc:
            raise RuntimeError(f"cannot inspect process {process.name}") from exc
        allow_foreign_perm_skip = nonroot_self_owned_base and (proc_st.st_uid != euid)

        # Linux task_dump_owner() sets inner /proc/<pid>/{fd,cwd,cmdline} st_uid=0
        # on privilege-dropped or non-dumpable daemons (e.g. (sd-pam), sshd) whose
        # outer /proc/<pid> directory belongs to euid.
        def _can_skip_perm_error(entry: Path) -> bool:
            if allow_foreign_perm_skip:
                return True
            if not nonroot_self_owned_base:
                return False
            try:
                return os.lstat(entry).st_uid == 0
            except OSError:
                return False

        try:
            args = (process / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as exc:
            if not _can_skip_perm_error(process / "cmdline"):
                raise RuntimeError(f"cannot inspect process {process.name}") from exc
            args = []

        proc_cwd: str | None = None
        cwd_perm_skipped = False
        try:
            proc_cwd = os.readlink(process / "cwd").removesuffix(" (deleted)")
            result.paths.add(Path(proc_cwd))
        except (FileNotFoundError, ProcessLookupError):
            pass
        except PermissionError as exc:
            if not _can_skip_perm_error(process / "cwd"):
                raise RuntimeError(f"cannot inspect process {process.name}") from exc
            cwd_perm_skipped = True

        try:
            descriptors = list((process / "fd").iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as exc:
            if not _can_skip_perm_error(process / "fd"):
                raise RuntimeError(f"cannot inspect process {process.name}") from exc
            descriptors = []

        for descriptor in descriptors:
            try:
                target = Path(os.readlink(descriptor).removesuffix(" (deleted)"))
                info = os.stat(descriptor)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError as exc:
                if not _can_skip_perm_error(descriptor):
                    raise RuntimeError(f"cannot inspect process {process.name}") from exc
                continue
            result.paths.add(target)
            inode = (info.st_dev, info.st_ino)
            result.inodes.add(inode)
            if inode in locked and (target == lock_path or (lock_inode is not None and inode == lock_inode)):
                result.runner_locked = True
        for idx, arg in enumerate(args):
            if arg.startswith("/"):
                result.paths.add(Path(arg))
            spec_val: str | None = None
            if arg == "--spec" and idx + 1 < len(args):
                spec_val = args[idx + 1]
            elif arg.startswith("--spec="):
                spec_val = arg.split("=", 1)[1]
            if not spec_val:
                continue
            if spec_val.startswith("/"):
                norm_spec = posixpath.normpath(spec_val)
            elif proc_cwd and proc_cwd.startswith("/"):
                norm_spec = posixpath.normpath(posixpath.join(proc_cwd, spec_val))
            elif not (allow_foreign_perm_skip or cwd_perm_skipped):
                norm_spec = posixpath.normpath(posixpath.join(os.getcwd(), spec_val))
            else:
                continue
            if mounts is None:
                mounts_src = proc_root if (proc_root / "mounts").is_file() else None
                mounts = load_mount_fstypes(mounts_src)
            if mounts and is_fuse_or_remote_mount(norm_spec, mounts):
                continue
            spec = _read_json_nofollow(norm_spec)
            if cid := str(spec.get("candidate_id") or spec.get("cid") or ""):
                result.candidate_ids.add(cid)
    return result


def self_touch_path(base: Path) -> Path:
    return base / "state" / "runtime-gc-self-touch.json"


def directory_stamp(info: os.stat_result) -> dict[str, int]:
    return {"mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
            "device": info.st_dev, "inode": info.st_ino}


class UnlinkEvents:
    """Observe only this unlink's directory events; no persistent watcher."""

    def __init__(self, path: Path):
        self.fd = None
        self.name = os.fsencode(path.name)
        if sys.platform != "linux":
            return
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            libc.inotify_init1.argtypes = [ctypes.c_int]
            libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
            fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if fd < 0:
                return
            self.fd = fd
            self.wd = libc.inotify_add_watch(fd, os.fsencode(path.parent), 0xFCE)
            if self.wd < 0:
                self.close()
        except (AttributeError, OSError):
            self.close()

    def only_our_delete(self) -> bool | None:
        if self.fd is None:
            return None  # No causal evidence: do not exclude a directory time.
        seen = False
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return seen
            if not data:
                return False
            offset = 0
            while offset < len(data):
                wd, mask, _cookie, length = struct.unpack_from("iIII", data, offset)
                name = data[offset + 16:offset + 16 + length].split(b"\0", 1)[0]
                offset += 16 + length
                # Overflow, an external edit (even with restored mtime), or
                # a temporary create/delete cannot be attributed to our rm.
                if wd != self.wd or mask != 0x200 or name != self.name:
                    return False
                seen = True

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def read_self_touch(base: Path) -> dict[str, dict[str, int]]:
    """Directory mtimes GC itself caused by unlinking; unreadable means no exclusions."""
    try:
        document = read_json(self_touch_path(base))
        dirs = document.get("dirs")
        if document.get("schema_version") != SELF_TOUCH_SCHEMA or not isinstance(dirs, dict):
            return {}
        return {k: v for k, v in dirs.items() if isinstance(k, str) and isinstance(v, dict)
                and set(v) == {"mtime_ns", "ctime_ns", "device", "inode"}
                and all(type(n) is int for n in v.values())}
    except Exception:
        return {}


def _write_json_atomic(target: Path, document: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with temp.open("w", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def write_self_touch(base: Path, touched: dict[str, dict[str, int]]) -> None:
    """Merge, prune stale entries and atomically persist; never raises."""
    try:
        merged = {**read_self_touch(base), **touched}
        kept = {}
        for name, stamp in merged.items():
            try:
                if directory_stamp(os.stat(name)) == stamp:
                    kept[name] = stamp
            except OSError:
                continue
        _write_json_atomic(self_touch_path(base), {"schema_version": SELF_TOUCH_SCHEMA, "dirs": kept})
    except Exception:
        pass


def activity_mtime(path: Path, info: os.stat_result, touched: dict[str, dict[str, int]]) -> float:
    """Entry mtime, except a directory whose mtime is exactly GC's own unlink."""
    if stat.S_ISDIR(info.st_mode) and touched.get(str(path)) == directory_stamp(info):
        return 0
    return info.st_mtime


class _LiteStat:
    """Compact stat snapshot keeping the exact fields used by GC accounting at ~1/5 the RAM of os.stat_result."""

    __slots__ = (
        "st_dev",
        "st_ino",
        "st_mode",
        "st_nlink",
        "st_blocks",
        "st_size",
        "st_mtime",
        "st_mtime_ns",
        "st_ctime_ns",
    )

    def __init__(self, info: os.stat_result) -> None:
        self.st_dev = info.st_dev
        self.st_ino = info.st_ino
        self.st_mode = info.st_mode
        self.st_nlink = info.st_nlink
        self.st_blocks = info.st_blocks
        self.st_size = info.st_size
        self.st_mtime = info.st_mtime
        self.st_mtime_ns = info.st_mtime_ns
        self.st_ctime_ns = info.st_ctime_ns


@dataclass
class Group:
    root: Path
    category: str
    cid: str = ""
    loose: bool = False
    media: list[tuple[Path, Any, bool]] = field(default_factory=list)
    nonmedia: list[tuple[Path, Any, str]] = field(default_factory=list)
    status: str = "idle"
    published: bool = False
    current_state: bool = False
    published_at: float = 0
    last_write: float = 0
    run_scoped: bool = False
    declared: bool = False
    verified: bool = False
    commit_hints: set[str] = field(default_factory=set)
    locked: bool = False
    package: str = ""  # a lane clip's name in the registry
    scanned_files: list[tuple[Path, os.stat_result]] = field(default_factory=list)
    # Compact raw-string scanned entries: (path_str, st_dev, st_ino, st_mode, st_nlink, st_blocks, st_size)
    scanned_entries: list[tuple[str, int, int, int, int, int, int]] = field(default_factory=list)
    # Streaming-folded NO_MEDIA_DIRS single-link stats:
    # nm_dir -> (file_alloc_bytes, file_logical_bytes, file_count, sub_dir_alloc_bytes)
    nm_folded_sl_stats: dict[Path, tuple[int, int, int, int]] = field(default_factory=dict)
    nm_folded_dir_inodes: set[tuple[int, int]] = field(default_factory=set)
    kept_nonmedia_files: set[Path] = field(default_factory=set)
    kept_nonmedia_info: list[tuple[Path, Any]] = field(default_factory=list)
    no_media_dirs: set[Path] = field(default_factory=set)
    recordings_seen: set[Path] = field(default_factory=set)
    recordings_info: list[tuple[Path, Any]] = field(default_factory=list)

    def owns(self, path: Path) -> bool:
        if self.loose:
            return path.parent == self.root and (path.name == self.cid or path.name.startswith(self.cid + ".")
                                                or f"__{self.cid}." in path.name)
        return under(path, self.root)

    def lifecycle_applies(self, path: Path) -> bool:
        """A candidate's lifecycle covers its own subtree unless the run is the candidate's."""
        if self.run_scoped or self.loose:
            return True
        return bool(self.cid) and any(self.cid in part for part in path.relative_to(self.root).parts)


def commit_hints(metadata: dict, path: Path | None = None) -> set[str]:
    values = [str(metadata.get(key) or "") for key in COMMIT_FIELDS]
    if path is not None:
        values.append(path.read_text(encoding="utf-8", errors="replace"))
    return {match for value in values for match in re.findall(r"\b[0-9a-f]{40}\b", value)}


def roots(base: Path, home: Path, issues: ItemBatch | None = None, work_roots: list[Path] = ()) -> list[tuple[Path, str]]:
    issues = issues if issues is not None else ItemBatch()
    found = [(base / name, name) for name in ("out", "private-runs", "reports", "candidates", ".prepared-deliveries")]
    # Existing delivery and the stable root used by versioned deployments.
    found.extend((p, "delivery") for p in (base / "lidousha", base / "repo" / "lidousha"))
    found.extend((p, "old-deployment") for p in base.iterdir()
                 if p.name.startswith((".oci3-shadow-upload-", "repo.rollback-", "repo.stage-")))
    with issues.isolate(str(home)):
        if home.is_dir():
            found.extend((p, "old-clone") for p in home.glob("vtuber*"))
        found.extend((day, "manual-work") for work in work_roots for day in work.glob("????-??-??"))
        found.extend(gc_extras.sandbox_roots(base, home, work_roots))
    result = []
    for path, category in found:
        with issues.isolate(str(path)):
            # Configured roots that never existed are normal, not failures.
            if path.is_dir() and not path.is_symlink():
                result.append((path, category))
    return result


def walk_entries(root: Path):
    guard = prepare_subtree_mount_guard(root, _CURRENT_MOUNTS)
    if guard.root_is_fuse:
        return
    info = root.stat()
    device = info.st_dev
    check_nested = guard.has_nested_fuse
    pending: list[tuple[Path, str]] = [(root, "")]
    while pending:
        directory, rel_dir = pending.pop()
        # Directory activity must be sampled when entered, not cached when
        # its parent was listed: a create/delete in between is real activity.
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
            raise ValueError(f"ITEM_CHANGED_DURING_WALK: {directory}")
        yield directory, info
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if info.st_dev != device:
                    continue
                if check_nested:
                    rel_child = entry.name if not rel_dir else f"{rel_dir}/{entry.name}"
                    if guard.child_is_fuse(rel_child):
                        continue
                else:
                    rel_child = ""
                path = directory / entry.name
                if stat.S_ISDIR(info.st_mode):
                    if entry.name not in SKIP_DIRS:
                        pending.append((path, rel_child))
                else:
                    yield path, info


def groups(base: Path, home: Path, rows: dict, candidate_ids: set[str] | None = None,
           issues: ItemBatch | None = None, work_roots: list[Path] = (),
           *, stream: bool = False,
           now: float | None = None,
           pressure: bool = False,
           can_fold_group_fn: Callable[[Path], bool] | None = None,
           external_reserved_ancestors: AbstractSet[str] = frozenset(),
           state_norm: str = "",
           state_norms: AbstractSet[str] = frozenset(),
           observed_inodes: AbstractSet[tuple[int, int]] = frozenset(),
           alias_pairs: Sequence[tuple[str, str]] = (),
           canonical_root_map: Mapping[str, str] | None = None,
           known_logical_roots: Sequence[str] = ()):
    issues = issues if issues is not None else ItemBatch()
    eff_state_norms: tuple[str, ...] = tuple(dict.fromkeys(s for s in (*state_norms, state_norm) if s))

    def _expand_path_set(raw_p: Path) -> list[Path]:
        if not alias_pairs and not canonical_root_map:
            return [raw_p]
        s = str(raw_p)
        out = [raw_p]
        seen_s = {s}
        for alt in _expand_path_aliases([s], alias_pairs, canonical_root_map):
            if alt not in seen_s:
                seen_s.add(alt)
                out.append(Path(alt))
        return out

    def _under_with_aliases(path: Path, parent: Path) -> bool:
        if under(path, parent):
            return True
        if (not alias_pairs and not canonical_root_map) or not path.is_absolute() or not parent.is_absolute():
            return False
        parent_alts = _expand_path_aliases([str(parent)], alias_pairs, canonical_root_map)
        path_alts = _expand_path_aliases([str(path)], alias_pairs, canonical_root_map)
        return any(_is_under_or_equal_norm(pa, pra) for pa in path_alts for pra in parent_alts)

    clips: dict[Path, ClipState] = {}  # clip workspace -> the lane's own state of the clip (the one reader: ClipState)
    clips_by_inode: dict[tuple[int, int], ClipState] = {}
    clip_states: list[ClipState] = []
    for work in work_roots:
        with issues.isolate(str(work)):
            for s in map(ClipState.load, sorted((work / LANE_DIR / "task" / "state").glob("*.json"))):
                clip_states.append(s)
                raw_rd = Path(str(s.data["clip"].get("remote_dir")))
                for alt_rd in _expand_path_set(raw_rd):
                    clips[alt_rd] = s
                try:
                    rd_st = os.stat(raw_rd)
                    if stat.S_ISDIR(rd_st.st_mode):
                        clips_by_inode[(rd_st.st_dev, rd_st.st_ino)] = s
                except OSError:
                    pass

    def _lookup_clip(root_path: Path) -> ClipState | None:
        found = clips.get(root_path)
        if found is not None:
            return found
        if clips_by_inode:
            try:
                r_st = root_path.lstat()
                if stat.S_ISDIR(r_st.st_mode):
                    return clips_by_inode.get((r_st.st_dev, r_st.st_ino))
            except OSError:
                pass
        return None

    facts = {s.data["clip"]["cid"]: clip_facts(s) for s in clip_states}
    entries = [row for row in rows.values() if row.get("_registry")]
    recordings: set[Path] = set()
    recording_inodes: set[tuple[int, int]] = set()
    for s in clip_states:
        c = s.data["clip"]
        if c.get("source_dir") and c.get("source_name"):
            rec_p = Path(c["source_dir"]) / c["source_name"]
            for alt_p in _expand_path_set(rec_p):
                recordings.add(alt_p)
                if _CURRENT_MOUNTS and is_fuse_or_remote_mount(str(alt_p), _CURRENT_MOUNTS):
                    continue
                try:
                    r_st = os.stat(alt_p)
                    if stat.S_ISREG(r_st.st_mode):
                        recording_inodes.add((r_st.st_dev, r_st.st_ino))
                except OSError:
                    pass
    touched = read_self_touch(base)
    rows_by_cid: dict[str, list[tuple[str, dict]]] = {}
    for (day, cid), row in rows.items():
        rows_by_cid.setdefault(cid, []).append((day, row))
    ids = sorted(rows_by_cid, key=len, reverse=True)
    owned_paths: set[Path] = set()
    for (_, cid), row in rows.items():
        if candidate_ids and cid in candidate_ids:
            for value in row.values():
                if isinstance(value, str) and value.startswith("/"):
                    owned_paths.update(_expand_path_set(Path(value)))
    idle_window = idle_retention_seconds(pressure) if now is not None else 0
    verified_manifest_paths_list: list[Path] = []
    has_unreadable_verified_manifest = False
    for r in rows.values():
        if verified_publication(r):
            try:
                verified_manifest_paths_list.append(_published_manifest(r))
            except OSError:
                has_unreadable_verified_manifest = True
    verified_manifest_paths = tuple(verified_manifest_paths_list)

    def current_row(group, metadata):
        date = str(metadata.get("date") or metadata.get("recording_date") or "")
        if not date:
            date = next((p for p in group.root.parts if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p)), "")
        matches = [row for day, row in rows_by_cid.get(group.cid, ()) if not date or date == day]
        if len(matches) == 1:
            return matches[0], True
        # An ambiguous historical run is subject to idle retention. A current
        # active candidate still wins even if its run omitted a date.
        active = next((row for row in matches if row.get("status") in ACTIVE), None)
        return (active, True) if active else ({"status": "running"}, True) if _lookup_clip(group.root) is not None else (metadata, False)
    def children(path):
        found = []
        with issues.isolate(str(path)):
            found = list(path.iterdir())
        return found

    def containers_for(root, category):
        if category in {"old-clone", "old-deployment", "sandbox"}:
            return [Group(root, category)]
        if category == ".prepared-deliveries":
            def directories(path):
                found = []
                for child in children(path):
                    with issues.isolate(str(child)):
                        if stat.S_ISDIR(child.lstat().st_mode):
                            found.append(child)
                return found
            return [Group(generation, category, cid.name)
                    for lane in directories(root) for cid in directories(lane)
                    for generation in directories(cid)]
        result = []
        parents = children(root) if category in BY_CID - {"manual-work"} else [root]
        for parent in parents:
            with issues.isolate(str(parent)):
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode):
                    continue
                loose, incomplete = {}, set()
                def _loose_cid(child_name: str) -> str:
                    if category not in BY_CID:
                        return child_name
                    return next(
                        (
                            cid
                            for cid in ids
                            if child_name.startswith(cid + ".")
                            or f"__{cid}." in child_name
                            or child_name == f"spec_{cid}.json"
                        ),
                        child_name,
                    )

                for child in children(parent):
                    before = len(issues.failures)
                    with issues.isolate(str(child)):
                        child_info = child.lstat()
                        if stat.S_ISDIR(child_info.st_mode):
                            result.append(Group(child, category, child.name if category in BY_CID else ""))
                        elif stat.S_ISREG(child_info.st_mode):
                            cname = child.name
                            cid = _loose_cid(cname)
                            group = loose.setdefault(cid, Group(parent, category, cid, True))
                            group.last_write = max(group.last_write, activity_mtime(parent, info, touched), child_info.st_mtime)
                            if child.suffix.lower() in MEDIA:
                                group.media.append((child, _LiteStat(child_info), category == "delivery" and child.suffix.lower() == ".mp4"))
                    if len(issues.failures) != before:
                        incomplete.add(_loose_cid(child.name))
                result.extend(group for cid, group in loose.items() if cid not in incomplete)
        return result

    def _suffix_lower(name: str) -> str:
        dot = name.rfind(".")
        if dot <= 0 or dot == len(name) - 1:
            return ""
        # Match pathlib.PurePosixPath.suffix: leading dots only (e.g. ".gitignore", "..foo") have suffix "" if no other dot
        if name[:dot].strip(".") == "":
            return ""
        return name[dot:].lower()

    def _is_maybe_nonmedia(rel_parts: Sequence[str], pname: str, suf: str, size: int) -> bool:
        return suf not in MEDIA and (
            any(seg in CODE_DIRS for seg in rel_parts)
            or suf in CODE_SUFFIXES
            or pname in COMMIT_FILES
            or (suf in {".json", ".jsonl"} and size > DECISION_RECORD_MAX_BYTES)
        )

    def _iter_groups():
        for root, category in roots(base, home, issues, work_roots):
            containers = containers_for(root, category)
            for group in containers:
                emitted = False
                with issues.isolate(str(group.root)):
                    lane_clip = _lookup_clip(group.root)
                    if category == "manual-work" and lane_clip is None:
                        continue  # only a dir the lane keeps state for is a clip workspace (not discover/, not strays)
                    if candidate_ids and group.cid not in candidate_ids and not any(cid in group.root.name for cid in candidate_ids):
                        if not any(group.owns(path) for path in owned_paths):
                            spec = metadata_json(group.root / "SPEC.json") or metadata_json(group.root / "spec.json")
                            if str(spec.get("candidate_id") or spec.get("cid") or "") not in candidate_ids:
                                continue

                    top_names: set[str] = set()
                    root_str = os.fspath(group.root).rstrip("/")
                    root_prefix = "/" if not root_str else root_str + "/"
                    root_prefix_len = len(root_prefix)
                    if not group.loose:
                        try:
                            with os.scandir(group.root) as top_it:
                                for te in top_it:
                                    top_names.add(te.name)
                        except OSError:
                            pass

                    metadata = {}
                    if not group.loose:
                        for name in ("STATE.json", "state.json", "RESULT.json", "result.json", "SPEC.json", "spec.json", "prepared.json"):
                            if name in top_names:
                                metadata.update(metadata_json(group.root / name))
                    declared = metadata_json(group.root / RUN_LIFECYCLE) if (not group.loose and RUN_LIFECYCLE in top_names) else {}
                    run_status = str(declared.get("status") or "").lower() if declared.get("schema_version") == RUN_LIFECYCLE_SCHEMA else ""
                    run_status = run_status if run_status in TERMINAL_DISCARD else ""
                    own_cid = str(metadata.get("candidate_id") or metadata.get("cid") or "")
                    group.cid = group.cid or own_cid
                    group.run_scoped = (category in BY_CID | {".prepared-deliveries", "sandbox"} or bool(run_status)
                                        or bool(group.cid) and group.cid == own_cid)
                    base_commit_hints = commit_hints(metadata)
                    group.commit_hints = set(base_commit_hints)

                    def settle():
                        row, group.current_state = current_row(group, metadata)
                        lane = lane_clip  # a lane clip is published by the lane's one definition (title_history.lane_published), not by a daily row
                        proof = lane_published(entries, facts, lane.data["clip"]["cid"]) if lane else None
                        group.package = package_id(lane.data["clip"]["cid"], str(lane.data["clip"].get("recording_date") or "")) if lane else ""
                        row = proof or row
                        group.status = str(row.get("status") or "idle").lower()
                        if run_status and not group.current_state:
                            group.status = run_status  # the run's own terminal record outranks free-form notes
                        group.declared = bool(run_status)
                        # A publication concludes the run holding its package manifest, not later repair/recall runs.
                        group.verified = bool(proof) if lane else verified_publication(row)
                        group.published = group.verified and (lane is not None or _under_with_aliases(_published_manifest(row), group.root))
                        group.locked = lane is not None and inspect_clip_run_lock(lane.path).state != "FREE"
                        return row
                    row = settle()
                    is_nonmedia_cat = category in NONMEDIA_CATEGORIES
                    can_fold_nm_base = bool(can_fold_group_fn and can_fold_group_fn(group.root))
                    may_become_published = (
                        group.published
                        or (lane_clip is not None)
                        or has_unreadable_verified_manifest
                        or any(_under_with_aliases(mp, group.root) for mp in verified_manifest_paths)
                    )

                    def _scan_non_loose(allow_nm_fold: bool) -> tuple[set[Path], bool]:
                        typed_media: set[Path] = set()
                        finals_local: set[Path] = set()
                        staged_nonmedia: set[Path] = set()
                        last_w = 0.0
                        copies_prefixes: list[str] = []
                        # Compact entries: (p_str, dev, ino, mode, nlink, blocks, size)
                        raw_entries: list[tuple[str, int, int, int, int, int, int]] = []
                        # Media/nonmedia candidates need LiteStat (preserves exact identity for TOCTOU add())
                        reg_candidates: list[tuple[str, _LiteStat]] = []
                        # (prefix_str, nm_path, filter_nonmedia, nm_root_ikey)
                        nm_foldable_roots: list[tuple[str, Path, bool, tuple[int, int]]] = []
                        nm_folded_sl: dict[Path, tuple[int, int, int, int]] = {}
                        nm_folded_dirs: set[tuple[int, int]] = set()
                        local_multi_inodes: set[tuple[int, int]] = set()
                        nm_needs_rescan = False
                        any_entry = False

                        def _subcase_c_terminal_impossible() -> bool:
                            if may_become_published or group.declared:
                                return False
                            if category == "out" and (not group.cid or group.status in TERMINAL_DISCARD):
                                return False
                            if category == "sandbox":
                                if now is None or last_w <= 0.0 or (now - last_w >= idle_window):
                                    return False
                            return True

                        for path, info in walk_entries(group.root):
                            any_entry = True
                            am = activity_mtime(path, info, touched)
                            if am > last_w:
                                last_w = am

                            p_str = os.fspath(path)
                            mode = info.st_mode
                            is_dir = stat.S_ISDIR(mode)
                            is_reg = stat.S_ISREG(mode)
                            e_ikey = (info.st_dev, info.st_ino)
                            if not is_dir and not stat.S_ISLNK(mode):
                                if info.st_nlink != 1 or e_ikey in observed_inodes:
                                    local_multi_inodes.add(e_ikey)
                            rel_str = p_str[root_prefix_len:] if p_str.startswith(root_prefix) else ""
                            rel_parts = rel_str.split("/") if rel_str else ()

                            # Fast path: fold single-link files inside already-known foldable NO_MEDIA_DIRS
                            if allow_nm_fold and nm_foldable_roots and rel_str:
                                matched_nm: Path | None = None
                                filter_nonmedia = False
                                matched_nm_ikey: tuple[int, int] = (-1, -1)
                                for nm_pref, nm_path, nm_filter, nm_ikey in nm_foldable_roots:
                                    if p_str.startswith(nm_pref):
                                        matched_nm = nm_path
                                        filter_nonmedia = nm_filter
                                        matched_nm_ikey = nm_ikey
                                        break
                                if matched_nm is not None:
                                    if is_dir:
                                        if rel_parts:
                                            last_seg_in = rel_parts[-1]
                                            if filter_nonmedia:
                                                if last_seg_in == "autoslice" and len(rel_parts) >= 2 and rel_parts[-2] == "src":
                                                    cp_str = p_str.rsplit("/", 2)[0]
                                                    copies_prefixes.append((cp_str.rstrip("/") or "") + "/")
                                            elif matched_nm.name != ".git" and last_seg_in == ".git":
                                                # Nested .git inside non-.git NO_MEDIA_DIRS alters claimed_nm_dirs
                                                # when terminal=True; trigger an exact unfolded rescan.
                                                nm_needs_rescan = True
                                        if e_ikey != matched_nm_ikey and e_ikey not in nm_folded_dirs:
                                            nm_folded_dirs.add(e_ikey)
                                            fa, fl, fc, sda = nm_folded_sl[matched_nm]
                                            nm_folded_sl[matched_nm] = (fa, fl, fc, sda + info.st_blocks * 512)
                                        continue
                                    bypass_for_nonmedia = False
                                    if filter_nonmedia and is_reg and rel_parts:
                                        pname_in = rel_parts[-1]
                                        suf_in = _suffix_lower(pname_in)
                                        if _is_maybe_nonmedia(rel_parts, pname_in, suf_in, info.st_size):
                                            bypass_for_nonmedia = True
                                    if (
                                        not bypass_for_nonmedia
                                        and not stat.S_ISLNK(mode)
                                        and info.st_nlink == 1
                                        and e_ikey not in observed_inodes
                                        and e_ikey not in local_multi_inodes
                                    ):
                                        fa, fl, fc, sda = nm_folded_sl[matched_nm]
                                        nm_folded_sl[matched_nm] = (
                                            fa + info.st_blocks * 512,
                                            fl + info.st_size,
                                            fc + 1,
                                            sda,
                                        )
                                        continue
                                    # Keep non-single-link hardlinks and filter-bypassed nonmedia candidates for exact accounting
                                    raw_entries.append((p_str, info.st_dev, info.st_ino, mode, info.st_nlink, info.st_blocks, info.st_size))
                                    if is_reg:
                                        reg_candidates.append((p_str, _LiteStat(info)))
                                    continue

                            raw_entries.append((p_str, info.st_dev, info.st_ino, mode, info.st_nlink, info.st_blocks, info.st_size))

                            if is_dir:
                                if rel_parts:
                                    last_seg = rel_parts[-1]
                                    if last_seg in NO_MEDIA_DIRS:
                                        group.no_media_dirs.add(path)
                                        if allow_nm_fold:
                                            fold_mode: bool | None = None
                                            if not is_nonmedia_cat:
                                                # Subcase A: NO_MEDIA_DIRS never enter media/nonmedia/kept/commit_hints
                                                fold_mode = False
                                            elif last_seg == ".git":
                                                # Subcase B: .git is always claimed, but nonmedia candidates inside it must survive
                                                fold_mode = True
                                            elif _subcase_c_terminal_impossible():
                                                # Subcase C: non-.git NO_MEDIA_DIRS in NONMEDIA_CATEGORIES only when terminal is provably False
                                                fold_mode = False
                                            if fold_mode is not None:
                                                p_norm = _normalize_key_fast(p_str)
                                                if (
                                                    not any(_is_under_or_equal_norm(p_norm, sn) for sn in eff_state_norms)
                                                    and p_norm not in external_reserved_ancestors
                                                ):
                                                    nm_foldable_roots.append((p_str.rstrip("/") + "/", path, fold_mode, e_ikey))
                                                    nm_folded_sl.setdefault(path, (0, 0, 0, 0))
                                    if last_seg == "autoslice" and len(rel_parts) >= 2 and rel_parts[-2] == "src":
                                        # path.parent.parent
                                        cp_str = p_str.rsplit("/", 2)[0]
                                        copies_prefixes.append((cp_str.rstrip("/") or "") + "/")
                            elif is_reg:
                                if rel_parts:
                                    pname = rel_parts[-1]
                                    has_no_media = any(seg in NO_MEDIA_DIRS for seg in rel_parts)
                                    if not has_no_media:
                                        if pname == "prepared.json":
                                            for artifact in metadata_json(path).get("artifacts", []):
                                                if not isinstance(artifact, dict):
                                                    continue
                                                staged = Path(str(artifact.get("staged_path") or ""))
                                                source = Path(str(artifact.get("source_path") or ""))
                                                if _under_with_aliases(staged, path.parent):
                                                    staged_alts = _expand_path_set(staged)
                                                    if artifact.get("role") in MEDIA_ROLES or source.suffix.lower() in MEDIA:
                                                        typed_media.update(staged_alts)
                                                        if artifact.get("role") == "video":
                                                            finals_local.update(staged_alts)
                                                    else:
                                                        staged_nonmedia.update(staged_alts)
                                        elif pname.endswith("upload_manifest.json"):
                                            video = metadata_json(path).get("video", {})
                                            if isinstance(video, dict) and video.get("path"):
                                                finals_local.update(_expand_path_set(Path(str(video["path"]))))
                                    # Only keep _LiteStat for regular files that might enter media/nonmedia/kept_nonmedia
                                    suf = _suffix_lower(pname)
                                    maybe_nonmedia = is_nonmedia_cat and _is_maybe_nonmedia(rel_parts, pname, suf, info.st_size)
                                    maybe_media_or_kept = not has_no_media and (
                                        suf in MEDIA
                                        or suf in TEXT
                                        or suf in CODE_SUFFIXES
                                        or pname == RUN_LIFECYCLE
                                        or pname in COMMIT_FILES
                                        or bool(typed_media)
                                        or bool(staged_nonmedia)
                                    )
                                    if maybe_nonmedia or maybe_media_or_kept:
                                        reg_candidates.append((p_str, _LiteStat(info)))

                        if any_entry:
                            group.last_write = last_w
                            group.scanned_entries = raw_entries
                            group.nm_folded_sl_stats = nm_folded_sl
                            group.nm_folded_dir_inodes = nm_folded_dirs
                            copy_pref_tuple = tuple(dict.fromkeys(copies_prefixes))
                            typed_media_strs = {os.fspath(p) for p in typed_media}
                            staged_nonmedia_strs = {os.fspath(p) for p in staged_nonmedia}
                            # If prepared.json was discovered late in DFS, catch any typed_media/staged_nonmedia skipped above
                            if typed_media_strs or staged_nonmedia_strs:
                                seen_reg = {p_s for p_s, _ in reg_candidates}
                                for p_str, dev, ino, mode, nlink, blocks, size in raw_entries:
                                    if stat.S_ISREG(mode) and p_str not in seen_reg and (
                                        p_str in typed_media_strs or p_str in staged_nonmedia_strs
                                    ):
                                        try:
                                            st = os.lstat(p_str)
                                            if stat.S_ISREG(st.st_mode):
                                                reg_candidates.append((p_str, _LiteStat(st)))
                                        except OSError:
                                            pass

                            def _in_repo_copy_str(ps: str) -> bool:
                                if not copy_pref_tuple:
                                    return False
                                for cp in copy_pref_tuple:
                                    if ps.startswith(cp):
                                        return True
                                return False

                            for p_str, lite in reg_candidates:
                                rel_str = p_str[root_prefix_len:] if p_str.startswith(root_prefix) else ""
                                rel_parts = rel_str.split("/") if rel_str else ()
                                pname = rel_parts[-1] if rel_parts else os.path.basename(p_str)
                                suf = _suffix_lower(pname)
                                in_repo: bool | None = None
                                path_obj: Path | None = None

                                if is_nonmedia_cat and suf not in MEDIA:
                                    if pname in COMMIT_FILES and lite.st_size <= 128:
                                        path_obj = Path(p_str)
                                        group.commit_hints |= commit_hints({}, path_obj)
                                    if any(seg in CODE_DIRS for seg in rel_parts):
                                        path_obj = path_obj or Path(p_str)
                                        group.nonmedia.append((path_obj, lite, "code"))
                                    else:
                                        in_repo = _in_repo_copy_str(p_str)
                                        if in_repo and suf in CODE_SUFFIXES:
                                            path_obj = path_obj or Path(p_str)
                                            group.nonmedia.append((path_obj, lite, "code"))
                                        elif (
                                            suf in {".json", ".jsonl"}
                                            and lite.st_size > DECISION_RECORD_MAX_BYTES
                                            and not DECISION_KIND.search(pname)
                                        ):
                                            path_obj = path_obj or Path(p_str)
                                            group.nonmedia.append((path_obj, lite, "cache"))

                                if not any(seg in NO_MEDIA_DIRS for seg in rel_parts):
                                    if suf in MEDIA or p_str in typed_media_strs:
                                        path_obj = path_obj or Path(p_str)
                                        group.media.append(
                                            (path_obj, lite, path_obj in finals_local or pname.endswith(".recut.burned-final-sapphire72.mp4"))
                                        )
                                    else:
                                        if in_repo is None:
                                            in_repo = _in_repo_copy_str(p_str)
                                        if (
                                            p_str in staged_nonmedia_strs
                                            or pname == RUN_LIFECYCLE
                                            or (pname in COMMIT_FILES and lite.st_size <= 128)
                                            or (
                                                suf in TEXT
                                                and (
                                                    suf not in {".json", ".jsonl"}
                                                    or lite.st_size <= DECISION_RECORD_MAX_BYTES
                                                    or bool(DECISION_KIND.search(pname))
                                                )
                                            )
                                            or (not in_repo and suf in CODE_SUFFIXES and lite.st_size <= DECISION_RECORD_MAX_BYTES)
                                        ):
                                            path_obj = path_obj or Path(p_str)
                                            group.kept_nonmedia_files.add(path_obj)
                                            group.kept_nonmedia_info.append((path_obj, lite))
                        return finals_local, nm_needs_rescan

                    finals: set[Path] = set()
                    nm_needs_rescan = False
                    if not group.loose:
                        finals, nm_needs_rescan = _scan_non_loose(can_fold_nm_base)

                    def _is_recording_media(p: Path, info: Any) -> bool:
                        return (p in recordings) or ((info.st_dev, info.st_ino) in recording_inodes)

                    def _finalize_group_metadata(row_in: dict, finals_in: set[Path]) -> dict:
                        finals_eff = set(finals_in)
                        for key in ("video_path", "mp4_path", "delivery_path"):
                            val = row_in.get(key)
                            if isinstance(val, str) and val:
                                finals_eff.update(_expand_path_set(Path(val)))
                        final_inodes: set[tuple[int, int]] = set()
                        final_dentries: set[tuple[int, int, str, int, int]] = set()
                        group_root_norm = _normalize_key_fast(str(group.root.absolute()))
                        for fp in finals_eff:
                            if not fp.is_absolute():
                                continue
                            fp_norm = _normalize_key_fast(str(fp))
                            if _CURRENT_MOUNTS and is_fuse_or_remote_mount(fp_norm, _CURRENT_MOUNTS):
                                continue
                            if _is_under_or_equal_norm(fp_norm, group_root_norm):
                                if not _no_internal_symlink(group_root_norm, fp_norm):
                                    continue
                            elif known_logical_roots:
                                match_kr = max(
                                    (kr for kr in known_logical_roots if _is_under_or_equal_norm(fp_norm, kr)),
                                    key=len,
                                    default=None,
                                )
                                if match_kr is None or not _no_internal_symlink(match_kr, fp_norm):
                                    continue
                            else:
                                continue
                            try:
                                f_st = fp.lstat()
                                if stat.S_ISREG(f_st.st_mode):
                                    final_inodes.add((f_st.st_dev, f_st.st_ino))
                                    par_st = fp.parent.stat()
                                    final_dentries.add(
                                        (par_st.st_dev, par_st.st_ino, fp.name, f_st.st_dev, f_st.st_ino)
                                    )
                            except OSError:
                                pass
                        par_stat_cache: dict[Path, tuple[int, int] | None] = {}

                        def _is_final_media(p: Path, info: Any, already_final: bool) -> bool:
                            if already_final or p in finals_eff:
                                return True
                            if not final_inodes or (info.st_dev, info.st_ino) not in final_inodes:
                                return False
                            parent = p.parent
                            par_id = par_stat_cache.get(parent)
                            if parent not in par_stat_cache:
                                try:
                                    ps = parent.stat()
                                    par_id = (ps.st_dev, ps.st_ino)
                                except OSError:
                                    par_id = None
                                par_stat_cache[parent] = par_id
                            if par_id is None:
                                return False
                            return (par_id[0], par_id[1], p.name, info.st_dev, info.st_ino) in final_dentries

                        group.recordings_info = [(p, info) for p, info, _final in group.media if _is_recording_media(p, info)]
                        group.recordings_seen = {p for p, _info in group.recordings_info}
                        group.media = [
                            (p, info, _is_final_media(p, info, final))
                            for p, info, final in group.media
                            if not _is_recording_media(p, info)
                        ]
                        row_out = row_in
                        if not group.cid:
                            matched = {cid for p, _, _ in group.media for cid in ids if cid in p.name}
                            if len(matched) == 1:
                                group.cid = matched.pop()
                                row_out = settle()
                        return row_out

                    row = _finalize_group_metadata(row, finals)

                    if not group.loose and can_fold_nm_base:
                        real_terminal = (
                            group.published
                            or (category == "out" and group.status in TERMINAL_DISCARD)
                            or (group.declared and not (group.current_state and group.status in ACTIVE))
                            or (
                                category == "sandbox"
                                and not (group.current_state and group.status in ACTIVE)
                                and now is not None
                                and (now - group.last_write >= idle_window)
                            )
                        )
                        folded_non_git_under_terminal = (
                            is_nonmedia_cat
                            and real_terminal
                            and any(d.name != ".git" for d in group.nm_folded_sl_stats)
                        )
                        if nm_needs_rescan or folded_non_git_under_terminal:
                            group.media.clear()
                            group.nonmedia.clear()
                            group.kept_nonmedia_files.clear()
                            group.kept_nonmedia_info.clear()
                            group.no_media_dirs.clear()
                            group.recordings_info.clear()
                            group.recordings_seen.clear()
                            group.scanned_entries.clear()
                            group.nm_folded_sl_stats.clear()
                            group.nm_folded_dir_inodes.clear()
                            group.last_write = 0
                            group.commit_hints = set(base_commit_hints)
                            finals, _ = _scan_non_loose(False)
                            row = _finalize_group_metadata(row, finals)

                    if group.verified:
                        group.published_at = published_at(row) or 0
                    if group.media or group.nonmedia or group.scanned_entries or group.scanned_files:
                        emitted = True
                if emitted:
                    yield group

    return _iter_groups() if stream else list(_iter_groups())


def _retention(group: Group, final: bool, pressure: bool, applies: bool = True) -> tuple[str, int]:
    if not applies:  # another candidate's files in a shared run keep the idle clock
        return "idle", idle_retention_seconds(pressure)
    if group.status in TERMINAL_DISCARD:
        return "terminal-discard", 0
    if group.published or group.verified and final:
        # A verified candidate's final keeps the verification clock in any run;
        # only the publishing run gives up its other intermediates at once.
        return ("published-final", DAY if pressure else 7 * DAY) if final else ("published-intermediate", 0)
    if group.status in {"published", "covered_by_publication"} and not group.verified:
        return "publication-unverified", 7 * DAY
    return ("blocked" if group.status in {"blocked", "failed", "speaker_evidence_insufficient"} else "idle"), idle_retention_seconds(pressure)


def _make_observed_node(path: Path, info: os.stat_result, parent_info: os.stat_result) -> ObservedNode:
    return ObservedNode(
        path=str(path),
        device=info.st_dev,
        inode=info.st_ino,
        parent_device=parent_info.st_dev,
        parent_inode=parent_info.st_ino,
        basename=path.name or "/",
        is_dir=stat.S_ISDIR(info.st_mode),
        nlink=info.st_nlink,
        allocated_bytes=info.st_blocks * 512,
        logical_bytes=info.st_size,
    )


def _resolved_norm(path: Path) -> str:
    try:
        return _normalize_key_fast(str(path.resolve()))
    except OSError:
        return _normalize_key_fast(str(path.absolute()))


def _roots_overlap(a_roots: Sequence[str], b_roots: Sequence[str]) -> bool:
    for a in a_roots:
        for b in b_roots:
            if _is_under_or_equal_norm(a, b) or _is_under_or_equal_norm(b, a):
                return True
    return False


def _make_observed_node_raw(
    path_str: str,
    dev: int,
    ino: int,
    parent_dev: int,
    parent_ino: int,
    is_dir: bool,
    nlink: int,
    blocks: int,
    size: int,
) -> ObservedNode:
    base_name = os.path.basename(path_str) or "/"
    return ObservedNode(
        path=path_str,
        device=dev,
        inode=ino,
        parent_device=parent_dev,
        parent_inode=parent_ino,
        basename=base_name,
        is_dir=is_dir,
        nlink=nlink,
        allocated_bytes=blocks * 512,
        logical_bytes=size,
    )


def _record_group_observations(
    group: Group,
    observed_by_path: dict[str, ObservedNode],
    fully_scanned_dirs: set[str],
    scanned_dir_inodes: set[tuple[int, int]] | None = None,
) -> None:
    if not group.loose and group.scanned_entries:
        root_str = os.fspath(group.root)
        dir_dev_ino: dict[str, tuple[int, int]] = {}
        for p_str, dev, ino, mode, _nl, _blk, _sz in group.scanned_entries:
            if stat.S_ISDIR(mode):
                dir_dev_ino[p_str] = (dev, ino)
        try:
            rp_st = group.root.parent.lstat()
            root_parent_di: tuple[int, int] | None = (rp_st.st_dev, rp_st.st_ino)
        except OSError:
            root_parent_di = None
        for p_str, dev, ino, mode, nlink, blocks, size in group.scanned_entries:
            if stat.S_ISLNK(mode):
                continue
            p_di = root_parent_di if p_str == root_str else dir_dev_ino.get(os.path.dirname(p_str))
            if p_di is None:
                try:
                    p_st = os.lstat(os.path.dirname(p_str))
                    p_di = (p_st.st_dev, p_st.st_ino)
                except OSError:
                    continue
            norm_p = _normalize_key_fast(p_str)
            if norm_p not in observed_by_path:
                observed_by_path[norm_p] = _make_observed_node_raw(
                    p_str, dev, ino, p_di[0], p_di[1], stat.S_ISDIR(mode), nlink, blocks, size
                )
        for d_str, d_di in dir_dev_ino.items():
            fully_scanned_dirs.add(_normalize_key_fast(d_str))
            if scanned_dir_inodes is not None:
                scanned_dir_inodes.add(d_di)
        if scanned_dir_inodes is not None and group.nm_folded_dir_inodes:
            scanned_dir_inodes.update(group.nm_folded_dir_inodes)
    elif not group.loose and group.scanned_files:
        dir_stats: dict[Path, os.stat_result] = {
            p: info for p, info in group.scanned_files if stat.S_ISDIR(info.st_mode)
        }
        try:
            root_parent_info = group.root.parent.lstat()
        except OSError:
            root_parent_info = None
        for p, info in group.scanned_files:
            if stat.S_ISLNK(info.st_mode):
                continue
            p_info = dir_stats.get(p.parent) if p != group.root else root_parent_info
            if p_info is None:
                try:
                    p_info = p.parent.lstat()
                except OSError:
                    continue
            norm_p = _normalize_key_fast(str(p))
            if norm_p not in observed_by_path:
                observed_by_path[norm_p] = _make_observed_node(p, info, p_info)
        for d, d_info in dir_stats.items():
            fully_scanned_dirs.add(_normalize_key_fast(str(d)))
            if scanned_dir_inodes is not None:
                scanned_dir_inodes.add((d_info.st_dev, d_info.st_ino))
    else:
        try:
            parent_info = group.root.lstat()
        except OSError:
            return
        for p, info, _final in group.media:
            if stat.S_ISLNK(info.st_mode):
                continue
            norm_p = _normalize_key_fast(str(p))
            if norm_p not in observed_by_path:
                observed_by_path[norm_p] = _make_observed_node(p, info, parent_info)


def _record_group_observations_folded(
    group: Group,
    g_obs: dict[str, ObservedNode],
    g_dirs: set[str],
    g_dir_inodes: set[tuple[int, int]],
    g_claimed_r: set[str],
    g_claimed_f: set[str],
    g_del_paths: AbstractSet[str],
    g_del_inodes: AbstractSet[tuple[int, int]],
    observed_inodes: AbstractSet[tuple[int, int]],
    state_norm: str,
    *,
    state_norms: AbstractSet[str] = frozenset(),
    can_fold_claimed: bool,
    can_fold_uncovered: bool,
    external_reserved_ancestors: AbstractSet[str],
    external_claimed_roots_norm: AbstractSet[str],
    g_folded_uncovered: dict[str, tuple[int, int, int]],
) -> set[tuple[int, int]]:
    """Record group observations with exact single-link folding for non-overlapping groups.

    Operates on raw string paths and compact tuples (no per-file ``Path`` or ``os.stat_result``).
    Returns the set of non-single-link (or already tracked) inodes encountered in this group.
    When ``can_fold_claimed`` is False (overlapping physical roots), falls back to full
    unfolded ``_record_group_observations`` for exact inode deduplication.
    """
    if group.loose or (not group.scanned_entries and not group.scanned_files) or not can_fold_claimed:
        _record_group_observations(group, g_obs, g_dirs, g_dir_inodes)
        return {(n.device, n.inode) for n in g_obs.values() if not n.is_dir and n.nlink != 1}

    entries = group.scanned_entries
    if not entries and group.scanned_files:
        entries = [
            (os.fspath(p), info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_blocks, info.st_size)
            for p, info in group.scanned_files
        ]

    root_str = os.fspath(group.root)
    # dir_meta[d_str] = (dev, ino, nlink, blocks, size)
    dir_meta: dict[str, tuple[int, int, int, int, int]] = {}
    dir_norms: dict[str, str] = {}
    dir_children_dirs: dict[str, list[str]] = {}
    # dir_children_files[d_str] = [(f_str, dev, ino, nlink, blocks, size)]
    dir_children_files: dict[str, list[tuple[str, int, int, int, int, int]]] = {}
    local_multi_inodes: set[tuple[int, int]] = set()
    for p_str, dev, ino, mode, nlink, blocks, size in entries:
        if stat.S_ISLNK(mode):
            continue
        if stat.S_ISDIR(mode):
            dir_meta[p_str] = (dev, ino, nlink, blocks, size)
            dir_norms[p_str] = _normalize_key_fast(p_str)
            dir_children_dirs.setdefault(p_str, [])
            dir_children_files.setdefault(p_str, [])
            if p_str != root_str:
                dir_children_dirs.setdefault(os.path.dirname(p_str), []).append(p_str)
        else:
            if nlink != 1:
                local_multi_inodes.add((dev, ino))
            dir_children_files.setdefault(os.path.dirname(p_str), []).append((p_str, dev, ino, nlink, blocks, size))

    if group.nm_folded_dir_inodes:
        g_dir_inodes.update(group.nm_folded_dir_inodes)
    nm_folded_by_str: dict[str, tuple[int, int, int, int]] = (
        {os.fspath(p): stats for p, stats in group.nm_folded_sl_stats.items()}
        if group.nm_folded_sl_stats
        else {}
    )

    try:
        rp_st = group.root.parent.lstat()
        root_parent_di: tuple[int, int] | None = (rp_st.st_dev, rp_st.st_ino)
    except OSError:
        root_parent_di = None

    def _parent_di(p_str: str) -> tuple[int, int] | None:
        if p_str == root_str:
            return root_parent_di
        parent_s = os.path.dirname(p_str)
        pm = dir_meta.get(parent_s)
        if pm is not None:
            return (pm[0], pm[1])
        try:
            p_st = os.lstat(parent_s)
            return (p_st.st_dev, p_st.st_ino)
        except OSError:
            return None

    dirs_topdown = sorted(dir_meta.keys(), key=lambda d: d.count("/"))
    g_claimed_r_norm = {_normalize_key_fast(r) for r in g_claimed_r} | set(external_claimed_roots_norm)
    g_claimed_f_norm = {_normalize_key_fast(f) for f in g_claimed_f} if g_claimed_f else set()

    eff_state_norms: tuple[str, ...] = tuple(dict.fromkeys(s for s in (*state_norms, state_norm) if s))
    in_claimed_root: dict[str, bool] = {}
    in_state: dict[str, bool] = {}
    for d in dirs_topdown:
        d_norm = dir_norms[d]
        parent_s = os.path.dirname(d)
        parent_claimed = False if d == root_str else in_claimed_root.get(parent_s, False)
        if d == root_str and not parent_claimed and g_claimed_r_norm:
            parent_claimed = any(anc in g_claimed_r_norm for anc in _ancestor_keys(d_norm))
        in_claimed_root[d] = parent_claimed or (d_norm in g_claimed_r_norm)
        parent_state = False if d == root_str else in_state.get(parent_s, False)
        in_state[d] = parent_state or any(_is_under_or_equal_norm(d_norm, sn) for sn in eff_state_norms)

    has_claimed_desc: dict[str, bool] = {}
    for d in reversed(dirs_topdown):
        d_norm = dir_norms[d]
        if in_claimed_root[d] or d_norm in external_reserved_ancestors:
            has_claimed_desc[d] = True
            continue
        found = any(has_claimed_desc.get(sub, False) for sub in dir_children_dirs.get(d, ()))
        if not found:
            for f_str, _dev, _ino, _nl, _blk, _sz in dir_children_files.get(d, ()):
                if f_str in g_claimed_f or f_str in g_del_paths or _normalize_key_fast(f_str) in g_claimed_f_norm:
                    found = True
                    break
        has_claimed_desc[d] = found

    fold_uncov_roots: set[str] = set()
    in_fold_uncov: dict[str, str] = {}
    if can_fold_uncovered:
        for d in dirs_topdown:
            parent_s = os.path.dirname(d)
            if d != root_str and parent_s in in_fold_uncov:
                in_fold_uncov[d] = in_fold_uncov[parent_s]
                continue
            if not in_claimed_root[d] and not in_state[d] and not has_claimed_desc[d]:
                fold_uncov_roots.add(d)
                in_fold_uncov[d] = d

    claimed_drop: set[str] = set()

    for d in dirs_topdown:
        d_dev, d_ino, d_nl, d_blk, d_sz = dir_meta[d]
        d_norm = dir_norms[d]
        if d in in_fold_uncov:
            if d not in fold_uncov_roots:
                continue
            p_di = _parent_di(d)
            if p_di is not None and d_norm not in g_obs:
                g_obs[d_norm] = _make_observed_node_raw(d, d_dev, d_ino, p_di[0], p_di[1], True, d_nl, d_blk, d_sz)
            g_dirs.add(d_norm)
            g_dir_inodes.add((d_dev, d_ino))

            d_ikey = (d_dev, d_ino)
            sub_dir_inodes: dict[tuple[int, int], int] = {}
            add_alloc = 0
            add_log = 0
            add_files = 0
            sub_stack: list[str] = [d]
            while sub_stack:
                cur_d = sub_stack.pop()
                c_dev, c_ino, _c_nl, c_blk, _c_sz = dir_meta[cur_d]
                g_dir_inodes.add((c_dev, c_ino))
                if cur_d != d:
                    s_ikey = (c_dev, c_ino)
                    if s_ikey != d_ikey:
                        blk_b = c_blk * 512
                        prev_b = sub_dir_inodes.get(s_ikey)
                        sub_dir_inodes[s_ikey] = blk_b if prev_b is None else min(prev_b, blk_b)
                if nm_folded_by_str:
                    nm_st = nm_folded_by_str.get(cur_d)
                    if nm_st is not None:
                        nm_fa, nm_fl, nm_fc, nm_sda = nm_st
                        add_alloc += nm_fa + nm_sda
                        add_log += nm_fl
                        add_files += nm_fc
                for sub_d in dir_children_dirs.get(cur_d, ()):
                    sub_stack.append(sub_d)
                for f_str, f_dev, f_ino, f_nl, f_blk, f_sz in dir_children_files.get(cur_d, ()):
                    f_ikey = (f_dev, f_ino)
                    if (
                        f_nl == 1
                        and f_ikey not in observed_inodes
                        and f_ikey not in g_del_inodes
                        and f_ikey not in local_multi_inodes
                    ):
                        add_alloc += f_blk * 512
                        add_log += f_sz
                        add_files += 1
                    else:
                        f_norm = _normalize_key_fast(f_str)
                        if f_norm not in g_obs:
                            g_obs[f_norm] = _make_observed_node_raw(
                                f_str, f_dev, f_ino, c_dev, c_ino, False, f_nl, f_blk, f_sz
                            )
                        local_multi_inodes.add(f_ikey)
            total_sub_alloc = add_alloc + sum(sub_dir_inodes.values())
            if total_sub_alloc or add_log or add_files:
                g_folded_uncovered[d_norm] = (total_sub_alloc, add_log, add_files)
            continue

        if in_claimed_root[d] and not in_state[d]:
            is_claimed_subroot = d == root_str or not in_claimed_root.get(os.path.dirname(d), False)
            g_dir_inodes.add((d_dev, d_ino))
            if is_claimed_subroot:
                p_di = _parent_di(d)
                if p_di is not None and d_norm not in g_obs:
                    g_obs[d_norm] = _make_observed_node_raw(d, d_dev, d_ino, p_di[0], p_di[1], True, d_nl, d_blk, d_sz)
                g_dirs.add(d_norm)
            for f_str, f_dev, f_ino, f_nl, f_blk, f_sz in dir_children_files.get(d, ()):
                f_ikey = (f_dev, f_ino)
                if (
                    f_nl == 1
                    and f_str not in g_del_paths
                    and f_ikey not in g_del_inodes
                    and f_ikey not in observed_inodes
                    and f_ikey not in local_multi_inodes
                ):
                    if f_str in g_claimed_f:
                        claimed_drop.add(f_str)
                else:
                    f_norm = _normalize_key_fast(f_str)
                    if f_norm not in g_obs:
                        g_obs[f_norm] = _make_observed_node_raw(
                            f_str, f_dev, f_ino, d_dev, d_ino, False, f_nl, f_blk, f_sz
                        )
                    local_multi_inodes.add(f_ikey)
            continue

        # Mixed directory or base/state directory
        p_di = _parent_di(d)
        if p_di is not None and d_norm not in g_obs:
            g_obs[d_norm] = _make_observed_node_raw(d, d_dev, d_ino, p_di[0], p_di[1], True, d_nl, d_blk, d_sz)
        g_dirs.add(d_norm)
        g_dir_inodes.add((d_dev, d_ino))

        kept_claimed_anchor = False
        for f_str, f_dev, f_ino, f_nl, f_blk, f_sz in dir_children_files.get(d, ()):
            f_ikey = (f_dev, f_ino)
            is_claimed_file = f_str in g_claimed_f
            if not is_claimed_file and g_claimed_f_norm:
                is_claimed_file = _normalize_key_fast(f_str) in g_claimed_f_norm
            must_keep = (
                in_state[d]
                or not is_claimed_file
                or f_str in g_del_paths
                or f_nl != 1
                or f_ikey in g_del_inodes
                or f_ikey in observed_inodes
                or f_ikey in local_multi_inodes
                or not kept_claimed_anchor
            )
            if not must_keep and external_reserved_ancestors:
                if _normalize_key_fast(f_str) in external_reserved_ancestors:
                    must_keep = True
            if must_keep:
                f_norm = _normalize_key_fast(f_str)
                if f_norm not in g_obs:
                    g_obs[f_norm] = _make_observed_node_raw(
                        f_str, f_dev, f_ino, d_dev, d_ino, False, f_nl, f_blk, f_sz
                    )
                if f_nl != 1 or f_ikey in g_del_inodes or f_ikey in observed_inodes:
                    local_multi_inodes.add(f_ikey)
                if is_claimed_file:
                    kept_claimed_anchor = True
            else:
                if f_str in g_claimed_f:
                    claimed_drop.add(f_str)

    if claimed_drop:
        g_claimed_f.difference_update(claimed_drop)

    # Emit any non-single-link files preserved under streaming-folded NO_MEDIA_DIRS whose
    # immediate parent directories were skipped to save memory (their ancestor nm_dir is in g_claimed_r).
    for orphan_dir, orphan_files in dir_children_files.items():
        if orphan_dir in dir_meta or not orphan_files:
            continue
        try:
            op_st = os.lstat(orphan_dir)
            op_dev, op_ino = op_st.st_dev, op_st.st_ino
        except OSError:
            continue
        for f_str, f_dev, f_ino, f_nl, f_blk, f_sz in orphan_files:
            f_norm = _normalize_key_fast(f_str)
            if f_norm not in g_obs:
                g_obs[f_norm] = _make_observed_node_raw(
                    f_str, f_dev, f_ino, op_dev, op_ino, False, f_nl, f_blk, f_sz
                )
            local_multi_inodes.add((f_dev, f_ino))

    return local_multi_inodes


def _rebase_norm_prefix(norm_path: str, src_prefix: str, dst_prefix: str) -> str:
    """Rebase ``norm_path`` from ``src_prefix`` onto ``dst_prefix`` on segment boundaries."""
    if norm_path == src_prefix:
        return dst_prefix
    rel = norm_path[1:] if src_prefix == "/" else norm_path[len(src_prefix) + 1:]
    return _normalize_key_fast(f"/{rel}" if dst_prefix == "/" else f"{dst_prefix}/{rel}")


def _project_norm_path(norm_path: str, alias_projections: Sequence[tuple[str, str]]) -> str:
    """Project a normalized path from merged/resolved alias prefixes into the surviving root namespace.

    Always selects the deepest (most specific) matching ``src_prefix`` to avoid nested alias ambiguity.
    """
    if not alias_projections:
        return norm_path
    best_src = ""
    best_dst = ""
    best_depth: tuple[int, int] = (-1, -1)
    for src_p, dst_p in alias_projections:
        if _is_under_or_equal_norm(norm_path, src_p):
            depth = _mount_depth(src_p)
            if depth > best_depth:
                best_depth = depth
                best_src = src_p
                best_dst = dst_p
    if best_depth[0] < 0:
        return norm_path
    return _rebase_norm_prefix(norm_path, best_src, best_dst)


def _audit_root_reachable_from(
    prev_info: os.stat_result,
    prev_norm: str,
    prev_res: str,
    prev_guard: SubtreeMountGuard,
    c_ikey: tuple[int, int],
    r_info: os.stat_result,
    res_c: str,
) -> str | None:
    """Return the path in ``prev_norm``'s namespace where ``prev``'s actual non-symlink, single-dev,
    non-``SKIP_DIRS``, non-FUSE audit walk reaches ``candidate``, or ``None`` if unreachable.
    """
    if c_ikey == (prev_info.st_dev, prev_info.st_ino):
        return prev_norm
    if r_info.st_dev != prev_info.st_dev or not _is_under_or_equal_norm(res_c, prev_res):
        return None
    rel = res_c[len(prev_res):].lstrip("/")
    if not rel:
        return None
    cur = prev_norm
    rel_acc = ""
    st: os.stat_result | None = None
    for seg in rel.split("/"):
        if seg in SKIP_DIRS:
            return None
        rel_acc = seg if not rel_acc else f"{rel_acc}/{seg}"
        if prev_guard.has_nested_fuse and prev_guard.child_is_fuse(rel_acc):
            return None
        cur = _normalize_key_fast(f"/{seg}" if cur == "/" else f"{cur}/{seg}")
        try:
            st = os.lstat(cur)
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_dev != prev_info.st_dev:
            return None
    if st is not None and (st.st_dev, st.st_ino) == c_ikey:
        return cur
    return None


def _audit_scan_roots(
    base: Path,
    home: Path,
    work_roots: Sequence[Path],
    observed_by_path: dict[str, ObservedNode],
    fully_scanned_dirs: set[str],
    claimed_roots: set[str],
    mounts: Sequence[tuple[str, str]],
    *,
    claimed_files: set[str] | None = None,
    delete_inodes: AbstractSet[tuple[int, int]] = frozenset(),
    scanned_dir_inodes: AbstractSet[tuple[int, int]] = frozenset(),
    extra_observed_inodes: AbstractSet[tuple[int, int]] = frozenset(),
) -> tuple[
    list[str],
    dict[str, tuple[int, int, int]],
    int,
    dict[tuple[int, int], int],
    tuple[tuple[str, str], ...],
    str,
]:
    """Single-pass read-only scan of audit roots with physical root dedup, alias projection & drift guards.

    Deduplicates candidate roots by lexical prefix, physical ``(st_dev, st_ino)``, and ``resolve()``
    ancestry (projecting ``claimed_roots`` / ``claimed_files`` / ``fully_scanned_dirs`` / ``state_norm``
    from merged alias roots onto the surviving root namespace via ``_project_norm_path``), tracks
    ``seen_audit_dirs`` by ``(st_dev, st_ino)`` so no physical directory is entered twice, and guards
    all single-link folding against concurrent ``nlink 2->1`` drift via ``observed_inodes``.
    """
    raw_roots: list[Path] = [base, *work_roots]
    unreadable: list[str] = []
    try:
        if home.is_dir() and not home.is_symlink():
            raw_roots.extend(sorted(home.glob("vtuber*")))
            raw_roots.extend(sorted(home.glob("sandbox-*")))
    except OSError:
        unreadable.append(str(home))
    try:
        raw_roots.extend(p for p, _cat in gc_extras.sandbox_roots(base, home, work_roots))
    except OSError:
        unreadable.append(str(home))

    cand_entries: list[tuple[int, Path, os.stat_result, str, str, SubtreeMountGuard]] = []
    for idx, candidate in enumerate(raw_roots):
        try:
            if not os.path.lexists(candidate):
                continue
            r_info = candidate.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(r_info.st_mode) or not stat.S_ISDIR(r_info.st_mode):
            continue
        guard = prepare_subtree_mount_guard(candidate, mounts)
        if guard.root_is_fuse:
            continue
        norm_c = _normalize_key_fast(str(candidate))
        res_c = _resolved_norm(candidate)
        cand_entries.append((idx, candidate, r_info, norm_c, res_c, guard))

    # Shallowest physical resolved path first so physical ancestors always precede descendants
    cand_entries.sort(key=lambda item: (_mount_depth(item[4]), item[0]))

    valid_roots: list[tuple[Path, os.stat_result, str, str, SubtreeMountGuard]] = []
    alias_projections_list: list[tuple[str, str]] = []

    def _add_projection(src_prefix: str, dst_prefix: str) -> None:
        if src_prefix != dst_prefix and (src_prefix, dst_prefix) not in alias_projections_list:
            alias_projections_list.append((src_prefix, dst_prefix))

    for _idx, candidate, r_info, norm_c, res_c, guard in cand_entries:
        c_ikey = (r_info.st_dev, r_info.st_ino)
        merged_dst: str | None = None
        for _prev_p, prev_info, prev_norm, prev_res, prev_guard in valid_roots:
            merged_dst = _audit_root_reachable_from(
                prev_info, prev_norm, prev_res, prev_guard, c_ikey, r_info, res_c
            )
            if merged_dst is not None:
                break
        if merged_dst is not None:
            _add_projection(norm_c, merged_dst)
            _add_projection(res_c, merged_dst)
            continue
        valid_roots.append((candidate, r_info, norm_c, res_c, guard))
        if res_c != norm_c:
            _add_projection(res_c, norm_c)

    alias_projections = tuple(alias_projections_list)

    surviving_root_proper_ancestors: set[str] = set()
    surviving_root_ancestors: set[str] = set()
    for _root_p, _root_info, root_norm, root_res, _root_guard in valid_roots:
        r_keys = {root_norm, root_res}
        if alias_projections:
            r_keys.add(_project_norm_path(root_norm, alias_projections))
            r_keys.add(_project_norm_path(root_res, alias_projections))
        for r_key in r_keys:
            ancs = _ancestor_keys(r_key)
            surviving_root_ancestors.update(ancs)
            if len(ancs) > 1:
                surviving_root_proper_ancestors.update(ancs[:-1])

    # Project claimed_roots, claimed_files, and fully_scanned_dirs from merged/resolved aliases
    # into surviving valid_roots namespaces via the single _project_norm_path rule.
    if alias_projections:
        proj_roots: set[str] = set()
        for raw_r in list(claimed_roots):
            rn = _normalize_key_fast(raw_r)
            pn = _project_norm_path(rn, alias_projections)
            if pn != rn:
                proj_roots.add(pn)
        claimed_roots.update(proj_roots)

        if claimed_files is not None:
            proj_files: set[str] = set()
            for raw_f in list(claimed_files):
                fn = _normalize_key_fast(raw_f)
                pn = _project_norm_path(fn, alias_projections)
                if pn != fn:
                    proj_files.add(pn)
            claimed_files.update(proj_files)

        proj_dirs: set[str] = set()
        for raw_d in list(fully_scanned_dirs):
            dn = _normalize_key_fast(raw_d)
            pn = _project_norm_path(dn, alias_projections)
            if pn != dn:
                proj_dirs.add(pn)
        fully_scanned_dirs.update(proj_dirs)

    eff_claimed_files: AbstractSet[str] = frozenset() if claimed_files is None else claimed_files

    eff_state_norm = _project_norm_path(_normalize_key_fast(str(base / "state")), alias_projections)
    proj_observed_keys: AbstractSet[str] = (
        {_project_norm_path(p_norm, alias_projections) for p_norm in observed_by_path}
        if alias_projections
        else observed_by_path.keys()
    )
    state_had_preexisting = any(
        _is_under_or_equal_norm(p_norm, eff_state_norm) for p_norm in proj_observed_keys
    )
    state_single_link_alloc = 0
    state_extra_inodes: dict[tuple[int, int], int] = {}

    claimed_roots_norm: set[str] = {_normalize_key_fast(r) for r in claimed_roots}
    claimed_or_scanned_ancestors: set[str] = set()
    for p_raw in (*claimed_roots, *eff_claimed_files, *fully_scanned_dirs):
        claimed_or_scanned_ancestors.update(_ancestor_keys(_normalize_key_fast(p_raw)))
    for p_proj in proj_observed_keys:
        claimed_or_scanned_ancestors.update(_ancestor_keys(p_proj))
    claimed_or_scanned_ancestors.update(_ancestor_keys(eff_state_norm))
    claimed_or_scanned_ancestors.update(surviving_root_proper_ancestors)

    observed_inodes: set[tuple[int, int]] = set(delete_inodes) | set(extra_observed_inodes)
    for node in observed_by_path.values():
        observed_inodes.add((node.device, node.inode))

    seen_audit_dirs: set[tuple[int, int]] = set(scanned_dir_inodes)
    for d_norm in fully_scanned_dirs:
        d_node = observed_by_path.get(d_norm)
        if d_node is not None and d_node.is_dir:
            seen_audit_dirs.add((d_node.device, d_node.inode))

    folded_uncovered: dict[str, tuple[int, int, int]] = {}

    def _try_fold_uncovered(
        dir_str: str,
        dir_info: os.stat_result,
        dir_rel: str,
        anchor_dev: int,
        guard: SubtreeMountGuard,
    ) -> tuple[
        bool,
        int,
        int,
        int,
        list[tuple[str, ObservedNode]],
        list[str],
        set[tuple[int, int]],
        set[tuple[int, int]],
    ]:
        check_nested = guard.has_nested_fuse
        d_ikey = (dir_info.st_dev, dir_info.st_ino)
        if d_ikey in seen_audit_dirs:
            return False, 0, 0, 0, [], [], set(), set()
        sl_alloc = 0
        sl_logical = 0
        sl_files = 0
        dir_inodes: dict[tuple[int, int], int] = {}
        local_seen_dirs: set[tuple[int, int]] = {d_ikey}
        local_multi_inodes: set[tuple[int, int]] = set()
        multi_nodes: list[tuple[str, ObservedNode]] = []
        local_unreadable: list[str] = []
        sub_stack: list[tuple[str, os.stat_result, str]] = [(dir_str, dir_info, dir_rel)]
        while sub_stack:
            c_str, c_parent_info, c_rel = sub_stack.pop()
            try:
                with os.scandir(c_str) as it:
                    for entry in it:
                        e_path = entry.path
                        try:
                            e_info = entry.stat(follow_symlinks=False)
                        except OSError:
                            local_unreadable.append(e_path)
                            continue
                        if e_info.st_dev != anchor_dev:
                            continue
                        if check_nested:
                            e_rel = entry.name if not c_rel else f"{c_rel}/{entry.name}"
                            if guard.child_is_fuse(e_rel):
                                continue
                        else:
                            e_rel = ""
                        e_mode = e_info.st_mode
                        if stat.S_ISLNK(e_mode):
                            continue
                        if stat.S_ISDIR(e_mode):
                            if entry.name in SKIP_DIRS:
                                return False, 0, 0, 0, [], [], set(), set()
                            e_norm_check = _normalize_key_fast(e_path)
                            sub_ikey = (e_info.st_dev, e_info.st_ino)
                            if (
                                e_norm_check in fully_scanned_dirs
                                or e_norm_check in observed_by_path
                                or e_norm_check in proj_observed_keys
                                or sub_ikey in seen_audit_dirs
                                or sub_ikey in local_seen_dirs
                            ):
                                return False, 0, 0, 0, [], [], set(), set()
                            local_seen_dirs.add(sub_ikey)
                            if sub_ikey != d_ikey:
                                blk = e_info.st_blocks * 512
                                prev_b = dir_inodes.get(sub_ikey)
                                dir_inodes[sub_ikey] = blk if prev_b is None else min(prev_b, blk)
                            sub_stack.append((e_path, e_info, e_rel))
                        else:
                            e_ikey = (e_info.st_dev, e_info.st_ino)
                            if (
                                e_info.st_nlink == 1
                                and e_ikey not in observed_inodes
                                and e_ikey not in local_multi_inodes
                            ):
                                sl_alloc += e_info.st_blocks * 512
                                sl_logical += e_info.st_size
                                sl_files += 1
                            else:
                                local_multi_inodes.add(e_ikey)
                                e_norm = _normalize_key_fast(e_path)
                                multi_nodes.append(
                                    (
                                        e_norm,
                                        ObservedNode(
                                            path=e_path,
                                            device=e_info.st_dev,
                                            inode=e_info.st_ino,
                                            parent_device=c_parent_info.st_dev,
                                            parent_inode=c_parent_info.st_ino,
                                            basename=entry.name or "/",
                                            is_dir=False,
                                            nlink=e_info.st_nlink,
                                            allocated_bytes=e_info.st_blocks * 512,
                                            logical_bytes=e_info.st_size,
                                        ),
                                    )
                                )
            except OSError:
                local_unreadable.append(c_str)
                continue
        return (
            True,
            sl_alloc + sum(dir_inodes.values()),
            sl_logical,
            sl_files,
            multi_nodes,
            local_unreadable,
            local_seen_dirs,
            local_multi_inodes,
        )

    for root, r_info, norm_r, _res_r, guard in valid_roots:
        anchor_dev = r_info.st_dev
        check_nested = guard.has_nested_fuse
        r_ikey = (r_info.st_dev, r_info.st_ino)
        if r_ikey in seen_audit_dirs:
            continue
        if norm_r not in observed_by_path and norm_r not in proj_observed_keys:
            observed_by_path[norm_r] = _make_observed_node(root, r_info, r_info)
            observed_inodes.add(r_ikey)
        if norm_r in fully_scanned_dirs:
            seen_audit_dirs.add(r_ikey)
            continue
        root_in_claimed = any(anc in claimed_roots_norm for anc in _ancestor_keys(norm_r))
        root_in_state = _is_under_or_equal_norm(norm_r, eff_state_norm)
        if not root_in_claimed and not root_in_state and norm_r not in claimed_or_scanned_ancestors:
            ok, add_alloc, add_log, add_files, multi_nodes, loc_unr, loc_dirs, loc_inodes = _try_fold_uncovered(
                os.fspath(root), r_info, "", anchor_dev, guard
            )
            if ok:
                for m_norm, m_node in multi_nodes:
                    if m_norm not in observed_by_path:
                        observed_by_path[m_norm] = m_node
                observed_inodes.update(loc_inodes)
                seen_audit_dirs.update(loc_dirs)
                if add_alloc or add_log or add_files:
                    folded_uncovered[norm_r] = (add_alloc, add_log, add_files)
                unreadable.extend(loc_unr)
                fully_scanned_dirs.add(norm_r)
                claimed_or_scanned_ancestors.update(_ancestor_keys(norm_r))
                continue

        stack: list[tuple[str, str, os.stat_result, str, bool, bool]] = [
            (os.fspath(root), norm_r, r_info, "", root_in_claimed, root_in_state)
        ]
        while stack:
            cur_str, cur_norm, cur_info, cur_rel, in_claimed, in_state = stack.pop()
            cur_ikey = (cur_info.st_dev, cur_info.st_ino)
            if cur_norm in fully_scanned_dirs or cur_ikey in seen_audit_dirs:
                continue
            seen_audit_dirs.add(cur_ikey)
            try:
                with os.scandir(cur_str) as it:
                    for entry in it:
                        c_str = entry.path
                        try:
                            c_info = entry.stat(follow_symlinks=False)
                        except OSError:
                            unreadable.append(c_str)
                            continue
                        if c_info.st_dev != anchor_dev:
                            continue
                        if check_nested:
                            c_rel = entry.name if not cur_rel else f"{cur_rel}/{entry.name}"
                            if guard.child_is_fuse(c_rel):
                                continue
                        else:
                            c_rel = ""
                        c_mode = c_info.st_mode
                        if stat.S_ISLNK(c_mode):
                            continue
                        is_dir = stat.S_ISDIR(c_mode)
                        c_ikey = (c_info.st_dev, c_info.st_ino)
                        if in_claimed:
                            if is_dir:
                                c_norm = _normalize_key_fast(c_str)
                                if entry.name in SKIP_DIRS and c_norm in surviving_root_ancestors:
                                    continue
                                child_in_state = in_state or c_norm == eff_state_norm
                                if child_in_state and (
                                    not state_had_preexisting
                                    or (c_norm not in observed_by_path and c_norm not in proj_observed_keys)
                                ):
                                    blk = c_info.st_blocks * 512
                                    prev_b = state_extra_inodes.get(c_ikey)
                                    state_extra_inodes[c_ikey] = blk if prev_b is None else min(prev_b, blk)
                                    observed_inodes.add(c_ikey)
                                if entry.name in SKIP_DIRS:
                                    claimed_roots.add(c_str)
                                    claimed_roots_norm.add(c_norm)
                                elif c_norm not in fully_scanned_dirs and c_ikey not in seen_audit_dirs:
                                    stack.append((c_str, c_norm, c_info, c_rel, True, child_in_state))
                            else:
                                if c_info.st_nlink == 1 and c_ikey not in observed_inodes:
                                    if in_state:
                                        c_f_norm = _normalize_key_fast(c_str)
                                        if not state_had_preexisting or (
                                            c_f_norm not in observed_by_path and c_f_norm not in proj_observed_keys
                                        ):
                                            state_single_link_alloc += c_info.st_blocks * 512
                                else:
                                    c_norm = _normalize_key_fast(c_str)
                                    observed_inodes.add(c_ikey)
                                    if c_norm not in observed_by_path and c_norm not in proj_observed_keys:
                                        observed_by_path[c_norm] = ObservedNode(
                                            path=c_str,
                                            device=c_info.st_dev,
                                            inode=c_info.st_ino,
                                            parent_device=cur_info.st_dev,
                                            parent_inode=cur_info.st_ino,
                                            basename=entry.name or "/",
                                            is_dir=False,
                                            nlink=c_info.st_nlink,
                                            allocated_bytes=c_info.st_blocks * 512,
                                            logical_bytes=c_info.st_size,
                                        )
                        else:
                            c_norm = _normalize_key_fast(c_str)
                            if is_dir and c_ikey in seen_audit_dirs and c_norm not in observed_by_path:
                                # Same physical directory was already scanned under another alias path;
                                # never re-enter or double-add it as a separate uncovered directory.
                                continue
                            if is_dir and entry.name in SKIP_DIRS and c_norm in surviving_root_ancestors:
                                # Keep SKIP_DIRS siblings (e.g. recordings/*.flv) untouched and never
                                # claim or record the SKIP_DIRS wrapper so any surviving child root
                                # (e.g. base/recordings/manual-work) scans independently.
                                continue
                            if c_norm not in observed_by_path and c_norm not in proj_observed_keys:
                                observed_by_path[c_norm] = ObservedNode(
                                    path=c_str,
                                    device=c_info.st_dev,
                                    inode=c_info.st_ino,
                                    parent_device=cur_info.st_dev,
                                    parent_inode=cur_info.st_ino,
                                    basename=entry.name or "/",
                                    is_dir=is_dir,
                                    nlink=c_info.st_nlink,
                                    allocated_bytes=c_info.st_blocks * 512,
                                    logical_bytes=c_info.st_size,
                                )
                            observed_inodes.add(c_ikey)
                            if is_dir:
                                if entry.name in SKIP_DIRS:
                                    claimed_roots.add(c_str)
                                    claimed_roots_norm.add(c_norm)
                                elif c_norm not in fully_scanned_dirs and c_ikey not in seen_audit_dirs:
                                    child_in_claimed = c_norm in claimed_roots_norm
                                    child_in_state = in_state or c_norm == eff_state_norm
                                    if (
                                        not child_in_claimed
                                        and not child_in_state
                                        and c_norm not in claimed_or_scanned_ancestors
                                    ):
                                        (
                                            ok,
                                            add_alloc,
                                            add_log,
                                            add_files,
                                            multi_nodes,
                                            loc_unr,
                                            loc_dirs,
                                            loc_inodes,
                                        ) = _try_fold_uncovered(
                                            c_str, c_info, c_rel, anchor_dev, guard
                                        )
                                        if ok:
                                            for m_norm, m_node in multi_nodes:
                                                if m_norm not in observed_by_path:
                                                    observed_by_path[m_norm] = m_node
                                            observed_inodes.update(loc_inodes)
                                            seen_audit_dirs.update(loc_dirs)
                                            if add_alloc or add_log or add_files:
                                                folded_uncovered[c_norm] = (add_alloc, add_log, add_files)
                                            unreadable.extend(loc_unr)
                                            fully_scanned_dirs.add(c_norm)
                                            claimed_or_scanned_ancestors.update(_ancestor_keys(c_norm))
                                            continue
                                    stack.append((c_str, c_norm, c_info, c_rel, child_in_claimed, child_in_state))
            except OSError:
                unreadable.append(cur_str)
                continue
            fully_scanned_dirs.add(cur_norm)
    return (
        sorted(set(unreadable)),
        folded_uncovered,
        state_single_link_alloc,
        state_extra_inodes,
        alias_projections,
        eff_state_norm,
    )


def _record_retained_inode(
    retained_inode_reason: dict[tuple[int, int], tuple[int, str, int]],
    ikey: tuple[int, int],
    reason: str,
    allocated_bytes: int,
) -> None:
    rank = _RETAINED_REASON_RANK.get(reason, len(RETAINED_REASON_PRIORITY))
    prev = retained_inode_reason.get(ikey)
    if prev is None:
        retained_inode_reason[ikey] = (rank, reason, allocated_bytes)
    else:
        prev_rank, prev_reason, prev_alloc = prev
        chosen_rank, chosen_reason = (rank, reason) if rank < prev_rank else (prev_rank, prev_reason)
        retained_inode_reason[ikey] = (chosen_rank, chosen_reason, min(prev_alloc, allocated_bytes))


def _build_hardlink_accounting_report(
    deletes: Sequence[dict],
    observed_by_path: Mapping[str, ObservedNode],
    hl_result: Any,
) -> dict[str, Any]:
    del_norm_set = {_normalize_key_fast(row["path"]) for row in deletes}
    deletes_by_inode: dict[tuple[int, int], list[str]] = {}
    for row in deletes:
        ident = row["identity"]
        deletes_by_inode.setdefault((ident["device"], ident["inode"]), []).append(row["path"])
    obs_by_inode: dict[tuple[int, int], list[ObservedNode]] = {}
    for node in observed_by_path.values():
        if not node.is_dir:
            obs_by_inode.setdefault((node.device, node.inode), []).append(node)

    trapped_groups: list[dict[str, Any]] = []
    for dev, ino in hl_result.trapped_inodes:
        obs_nodes = obs_by_inode.get((dev, ino), [])
        planned_paths = sorted(deletes_by_inode.get((dev, ino), ()))
        planned_dentries = {
            (n.parent_device, n.parent_inode, n.basename)
            for n in obs_nodes
            if _normalize_key_fast(n.path) in del_norm_set
        }
        all_obs_dentries = {(n.parent_device, n.parent_inode, n.basename) for n in obs_nodes}
        retained_in_project = sorted(
            n.path for n in obs_nodes if _normalize_key_fast(n.path) not in del_norm_set
        )
        nlink = max((n.nlink for n in obs_nodes), default=0)
        alloc_b = min((n.allocated_bytes for n in obs_nodes), default=0)
        trapped_groups.append(
            {
                "device": dev,
                "inode": ino,
                "nlink": nlink,
                "planned_links": len(planned_dentries),
                "allocated_bytes": alloc_b,
                "planned_paths": planned_paths,
                "retained_in_project_paths": retained_in_project,
                "external_unscanned_links": max(0, nlink - len(all_obs_dentries)),
            }
        )

    return {
        "reclaimable_allocated_bytes": hl_result.reclaimable_allocated_bytes,
        "reclaimable_hardlink_allocated_bytes": hl_result.reclaimable_hardlink_allocated_bytes,
        "reclaimable_hardlink_inodes": hl_result.reclaimable_hardlink_inodes,
        "trapped_by_hardlink_bytes": hl_result.trapped_by_hardlink_bytes,
        "trapped_hardlink_inodes": hl_result.trapped_hardlink_inodes,
        "drift_uncertain_bytes": hl_result.drift_uncertain_bytes,
        "trapped_groups": trapped_groups,
    }


def _targets_fingerprint(rows: Sequence[Mapping[str, Any]]) -> str:
    """Deterministic SHA-256 over canonical core target 4-tuples for preview consistency checking."""
    canonical_rows = sorted(
        (
            str(row["path"]),
            int((row.get("identity") or {}).get("size", 0)),
            str(row.get("owner") or PurePosixPath(str(row["path"])).parent),
            str(row.get("lifecycle") or ""),
        )
        for row in rows
        if isinstance(row, Mapping) and isinstance(row.get("path"), str)
    )
    payload = json.dumps(canonical_rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _ancestor_keys(norm_path: str) -> tuple[str, ...]:
    """Return normalized segment-prefix ancestors of ``norm_path`` (shallowest to deepest, inclusive)."""
    if norm_path == "/":
        return ("/",)
    if norm_path.startswith("/"):
        acc: list[str] = ["/"]
        cur = ""
        for part in norm_path[1:].split("/"):
            cur = f"{cur}/{part}"
            acc.append(cur)
        return tuple(acc)
    if norm_path == ".":
        return (".",)
    acc = []
    cur = ""
    for idx, part in enumerate(norm_path.split("/")):
        cur = part if idx == 0 else f"{cur}/{part}"
        acc.append(cur)
    return tuple(acc)


def _no_internal_symlink(root_norm: str, target_norm: str) -> bool:
    """True iff ``target_norm`` is under/equal ``root_norm`` and no component from root to target is a symlink."""
    if not target_norm.startswith("/") or not _is_under_or_equal_norm(target_norm, root_norm):
        return False
    if target_norm == root_norm:
        return not os.path.islink(target_norm)
    suffix = target_norm[len(root_norm):].lstrip("/")
    cur = root_norm
    for seg in suffix.split("/"):
        cur = f"/{seg}" if cur == "/" else f"{cur}/{seg}"
        if os.path.islink(cur):
            return False
    return True


def _build_root_alias_context(
    logical_roots: Sequence[Path | None],
) -> tuple[list[tuple[str, str]], dict[str, str], tuple[str, ...]]:
    """Build logical <-> resolved root alias mappings strictly for top-level non-symlink project roots."""
    pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    canonical_root_map: dict[str, str] = {}
    logical_norms: list[str] = []
    seen_logical: set[str] = set()
    for root in logical_roots:
        if root is None:
            continue
        try:
            abs_p = root.absolute()
            log_norm = _normalize_key_fast(str(abs_p))
            res_norm = _normalize_key_fast(str(abs_p.resolve()))
        except OSError:
            continue
        if log_norm not in seen_logical:
            seen_logical.add(log_norm)
            logical_norms.append(log_norm)
        canonical_root_map.setdefault(res_norm, log_norm)
        if log_norm != res_norm and (log_norm, res_norm) not in seen_pairs:
            seen_pairs.add((log_norm, res_norm))
            pairs.append((log_norm, res_norm))
    return pairs, canonical_root_map, tuple(logical_norms)


def _expand_configured_via_top_roots(
    configured: AbstractSet[str],
    top_roots: Sequence[Path | None],
    alias_pairs: Sequence[tuple[str, str]],
    canonical_root_map: Mapping[str, str],
) -> frozenset[str]:
    """Side-effect-free top-root-truncated lexical alias expansion for ``configured`` paths.

    Walks each absolute configured path top-down and stops at the first existing prefix whose
    resolved path matches a top-level project root, splicing the remaining tail purely lexically
    so leaf/multi-level/broken symlinks under ``vtuber-*`` never escape or pollute global aliases.
    """
    top_canonical_to_logical: dict[str, set[str]] = {}
    for root in top_roots:
        if root is None:
            continue
        try:
            abs_r = root.absolute()
            log_r = _normalize_key_fast(str(abs_r))
            res_r = _normalize_key_fast(str(abs_r.resolve()))
        except OSError:
            continue
        targets = top_canonical_to_logical.setdefault(res_r, set())
        targets.add(res_r)
        targets.add(log_r)
    for log_r, res_r in alias_pairs:
        targets = top_canonical_to_logical.setdefault(res_r, set())
        targets.add(res_r)
        targets.add(log_r)
    for res_r, log_r in canonical_root_map.items():
        targets = top_canonical_to_logical.setdefault(res_r, set())
        targets.add(res_r)
        targets.add(log_r)

    expanded: set[str] = _expand_path_aliases(configured, alias_pairs, canonical_root_map)
    newly_projected: set[str] = set()
    for raw_p in configured:
        if not raw_p:
            continue
        canon = _canonical_abs_path(raw_p)
        if canon is None:
            continue
        matched = False
        for anc in _ancestor_keys(canon):
            if anc == "/":
                continue
            if _CURRENT_MOUNTS and is_fuse_or_remote_mount(anc, _CURRENT_MOUNTS):
                break
            try:
                if not os.path.lexists(anc):
                    break
                anc_res = _normalize_key_fast(str(Path(anc).resolve()))
            except OSError:
                break
            if _CURRENT_MOUNTS and is_fuse_or_remote_mount(anc_res, _CURRENT_MOUNTS):
                break
            targets = top_canonical_to_logical.get(anc_res)
            if targets is not None:
                tail = canon[len(anc):]
                for tgt in targets:
                    proj = _normalize_key_fast(tgt + tail)
                    expanded.add(proj)
                    newly_projected.add(proj)
                matched = True
                break
            best_res_r: str | None = None
            for res_r in top_canonical_to_logical:
                if res_r != "/" and _is_under_or_equal_norm(anc_res, res_r):
                    if best_res_r is None or len(res_r) > len(best_res_r):
                        best_res_r = res_r
            if best_res_r is not None:
                tail = canon[len(anc):]
                resolved_full = _normalize_key_fast(anc_res + tail)
                for tgt in top_canonical_to_logical[best_res_r]:
                    proj = _rebase_norm_prefix(resolved_full, best_res_r, tgt)
                    expanded.add(proj)
                    newly_projected.add(proj)
                matched = True
                break
        if not matched and not (_CURRENT_MOUNTS and is_fuse_or_remote_mount(canon, _CURRENT_MOUNTS)):
            try:
                if os.path.lexists(canon):
                    p_res = _normalize_key_fast(str(Path(canon).resolve()))
                    if p_res != "/":
                        for res_r, targets in top_canonical_to_logical.items():
                            if _is_under_or_equal_norm(res_r, p_res):
                                expanded.add(p_res)
                                newly_projected.add(p_res)
                                rel_depth = len(res_r.split("/")) - len(p_res.split("/"))
                                for tgt in targets:
                                    tgt_parts = tgt.split("/")
                                    if rel_depth == 0:
                                        expanded.add(tgt)
                                        newly_projected.add(tgt)
                                    elif len(tgt_parts) > rel_depth:
                                        parent_tgt = "/".join(tgt_parts[:-rel_depth]) or "/"
                                        if parent_tgt != "/":
                                            expanded.add(parent_tgt)
                                            newly_projected.add(parent_tgt)
            except OSError:
                pass
    if newly_projected and alias_pairs:
        for proj in newly_projected:
            for log_r, res_r in alias_pairs:
                if _is_under_or_equal_norm(proj, res_r):
                    expanded.add(_rebase_norm_prefix(proj, res_r, log_r))
    return frozenset(expanded)


def _canonical_abs_path(raw_path: str) -> str | None:
    """Pure lexical ``.``/``..`` canonicalization for absolute paths ONLY; never consults CWD or follows symlinks."""
    if not raw_path:
        return None
    norm = _normalize_key_fast(raw_path)
    if not norm.startswith("/"):
        return None
    collapsed = posixpath.normpath(norm)
    if collapsed.startswith("//"):
        collapsed = "/" + collapsed.lstrip("/")
    return collapsed


def _expand_path_aliases(
    raw_paths: Sequence[str] | AbstractSet[str],
    alias_pairs: Sequence[tuple[str, str]],
    canonical_root_map: Mapping[str, str] | None = None,
) -> set[str]:
    """Expand absolute paths across symlinked parent-volume aliases ONLY (never follow symlinks inside project
    roots and never resolve relative paths against process CWD).
    """
    expanded: set[str] = set()
    known_roots: set[str] = set()
    res_roots: set[str] = set()
    if canonical_root_map:
        res_roots.update(canonical_root_map.keys())
        known_roots.update(canonical_root_map.keys())
        known_roots.update(canonical_root_map.values())
    for log_r, res_r in alias_pairs:
        known_roots.add(log_r)
        known_roots.add(res_r)
        res_roots.add(res_r)

    def _fan_out_from_canonical(p_norm: str) -> None:
        expanded.add(p_norm)
        for log_r, res_r in alias_pairs:
            if _is_under_or_equal_norm(p_norm, res_r):
                expanded.add(_rebase_norm_prefix(p_norm, res_r, log_r))

    for raw in raw_paths:
        if not raw:
            continue
        norm = _normalize_key_fast(raw)
        # Never resolve relative paths against CWD (e.g. "." under cwd="/").
        if not norm.startswith("/"):
            expanded.add(norm)
            continue
        canon = _canonical_abs_path(norm)
        if canon is None:
            continue
        # 1. Pure lexical two-step star expansion across known symlinked project roots:
        #    (a) lift logical alias prefixes -> physical canonical form, then
        #    (b) fan out canonical forms -> all sibling logical aliases (loop-free, O(|pairs|^2)).
        canonical_seeds: set[str] = {canon}
        for log_r, res_r in alias_pairs:
            if _is_under_or_equal_norm(canon, log_r):
                canonical_seeds.add(_rebase_norm_prefix(canon, log_r, res_r))
        for seed in canonical_seeds:
            _fan_out_from_canonical(seed)

        # 2. If the absolute path is not already under any known logical/resolved root prefix
        #    (e.g. base is /real_vol/autoslice while preserve/lease uses /sym_vol/autoslice/...
        #    or the external parent-volume symlink ancestor /sym_vol itself), walk ancestors
        #    top-down: match an external parent-volume alias resolving to a known project root
        #    (appending the remaining tail lexically with zero internal resolve), OR if the whole
        #    external path resolves to a strict non-root ancestor of a known project root, record
        #    that resolved parent-volume ancestor alias as well.
        if canonical_root_map and not any(_is_under_or_equal_norm(canon, kr) for kr in known_roots):
            matched_root = False
            blocked = False
            final_res: str | None = None
            for anc in _ancestor_keys(canon):
                if anc == "/":
                    continue
                if _CURRENT_MOUNTS and is_fuse_or_remote_mount(anc, _CURRENT_MOUNTS):
                    blocked = True
                    break
                try:
                    if not os.path.lexists(anc):
                        blocked = True
                        break
                    anc_res = _normalize_key_fast(str(Path(anc).resolve()))
                except OSError:
                    blocked = True
                    break
                if _CURRENT_MOUNTS and is_fuse_or_remote_mount(anc_res, _CURRENT_MOUNTS):
                    blocked = True
                    break
                final_res = anc_res
                if anc_res in canonical_root_map:
                    log_r = canonical_root_map[anc_res]
                    tail = canon[len(anc):]
                    _fan_out_from_canonical(_normalize_key_fast(anc_res + tail))
                    expanded.add(_normalize_key_fast(log_r + tail))
                    matched_root = True
                    break
                # Stop immediately if an external symlink jumps directly inside a project subtree
                # (never follow symlinks targeting subdirectories inside project roots).
                if os.path.islink(anc) and not any(_is_under_or_equal_norm(rr, anc_res) for rr in res_roots):
                    blocked = True
                    break
            if (
                not matched_root
                and not blocked
                and final_res is not None
                and final_res != "/"
                and final_res != canon
                and any(_is_under_or_equal_norm(rr, final_res) for rr in res_roots)
            ):
                _fan_out_from_canonical(final_res)
    return expanded


def _is_explicitly_preserved(path_str: str, keep_norms: frozenset[str]) -> bool:
    """True iff ``path_str`` or any of its canonical segment-prefix ancestors is in ``keep_norms``."""
    if not keep_norms:
        return False
    norm = _canonical_abs_path(path_str) or _normalize_key_fast(path_str)
    return any(anc in keep_norms for anc in _ancestor_keys(norm))


def collect(base: Path, *, home: Path | None = None, now: float | None = None,
            free_bytes: int | None = None, live: Activity | None = None,
            preserve: set[str] | None = None, candidate_ids: set[str] | None = None,
            registry: Path | None = None, lease_base: Path | None = None,
            configured: frozenset[str] | None = None,
            proc: Path | None = None,
            audit_min_bytes: int = DEFAULT_AUDIT_MIN_BYTES,
            gc_root: Path | None = None) -> dict:
    global _CURRENT_MOUNTS
    base = base.absolute()
    home = (Path.home() if home is None else home).absolute()
    lease_base = lease_base.absolute() if lease_base is not None else None
    gc_root = gc_root.absolute() if gc_root is not None else None
    eff_mount_proc = (
        None
        if (proc is None and sys.platform == "darwin" and _DEFAULT_PROC == Path("/proc"))
        else (_DEFAULT_PROC if proc is None else proc)
    )
    mounts = load_mount_fstypes(eff_mount_proc)
    prev_mounts = _CURRENT_MOUNTS
    _CURRENT_MOUNTS = mounts
    try:
        if configured is None:
            repo_configured = (
                frozenset()
                if os.environ.get(DISABLE_HOST_PROFILES_ENV) == "1"
                else configured_host_paths()
            )
            configured = repo_configured | configured_host_paths(base / "current" / "repo" / "profiles")
        eff_gc_root = gc_extras._effective_gc_root(base, gc_root)
        work_candidates_by_inode: dict[tuple[int, int], list[Path]] = {}
        symlink_work_root_pairs: list[tuple[str, str]] = []
        base_abs_norm = _normalize_key_fast(str(base))
        try:
            base_res_norm = _normalize_key_fast(str(base.resolve()))
        except OSError:
            base_res_norm = base_abs_norm
        for raw_cfg_path in sorted(configured):
            wp = Path(raw_cfg_path)
            if _CURRENT_MOUNTS and is_fuse_or_remote_mount(str(wp), _CURRENT_MOUNTS):
                continue
            if (wp / LANE_DIR / "task" / "state").is_dir():
                if wp.is_symlink():
                    try:
                        wp_cand = wp.resolve()
                    except OSError:
                        continue
                    if not wp_cand.is_dir() or wp_cand.is_symlink():
                        continue
                    wp_norm = _normalize_key_fast(str(wp.absolute()))
                    wp_cand_norm = _normalize_key_fast(str(wp_cand))
                    if (
                        wp_norm != wp_cand_norm
                        and not _is_under_or_equal_norm(wp_norm, base_abs_norm)
                        and not _is_under_or_equal_norm(wp_norm, base_res_norm)
                        and not _is_under_or_equal_norm(wp_cand_norm, base_abs_norm)
                        and not _is_under_or_equal_norm(wp_cand_norm, base_res_norm)
                    ):
                        symlink_work_root_pairs.append((wp_norm, wp_cand_norm))
                else:
                    wp_cand = wp
                try:
                    w_st = wp_cand.stat()
                    w_ikey = (w_st.st_dev, w_st.st_ino)
                except OSError:
                    continue
                work_candidates_by_inode.setdefault(w_ikey, []).append(wp_cand)

        def _work_root_rank(p: Path) -> tuple[int, int, str]:
            try:
                is_canon = p.resolve() == p.absolute()
            except OSError:
                is_canon = False
            s = str(p)
            return (0 if is_canon else 1, len(s), s)

        work_roots: list[Path] = sorted(
            (min(cands, key=_work_root_rank) for cands in work_candidates_by_inode.values()),
            key=str,
        )
        top_roots: list[Path | None] = [base, home, *work_roots, eff_gc_root]
        alias_pairs, canonical_root_map, known_logical_roots = _build_root_alias_context(top_roots)
        if symlink_work_root_pairs:
            seen_ap = set(alias_pairs)
            for sym_w_norm, real_w_norm in symlink_work_root_pairs:
                sym_variants = _expand_path_aliases([sym_w_norm], alias_pairs, canonical_root_map)
                sym_variants.add(sym_w_norm)
                for sv in sorted(sym_variants):
                    if (
                        sv != real_w_norm
                        and not _is_under_or_equal_norm(sv, base_abs_norm)
                        and not _is_under_or_equal_norm(sv, base_res_norm)
                        and (sv, real_w_norm) not in seen_ap
                    ):
                        seen_ap.add((sv, real_w_norm))
                        alias_pairs.append((sv, real_w_norm))
        expanded_configured = _expand_configured_via_top_roots(
            configured, top_roots, alias_pairs, canonical_root_map
        )
        profile_held = profile_guard(base, expanded_configured)
        cfg_norm = tuple(_normalize_key_fast(p) for p in sorted(expanded_configured))
        now = time.time() if now is None else now
        free_bytes = shutil.disk_usage(base).free if free_bytes is None else free_bytes
        live = activity(base, proc) if live is None else live
        live_paths: set[Path] = set(live.paths)
        if live_paths and alias_pairs:
            for alt_lp in _expand_path_aliases(
                [str(lp) for lp in live.paths], alias_pairs, None
            ):
                live_paths.add(Path(alt_lp))
        pressure = free_bytes < 20 * GIB
        keep = set(preserve or ())
        leases = evidence_lease.read_leases(lease_base or base, now=now)
        rows = state_rows(base)
        # The registry is the publication authority; daily state may not exist.
        pubs = publications(
            base,
            rows,
            registry,
            alias_pairs=alias_pairs,
            canonical_root_map=canonical_root_map,
        )
        rows = {**rows, **pubs.rows}
        scoped_mode = bool(candidate_ids)

        deletes: list[dict[str, Any]] = []
        retained, retained_nonmedia = Counter(), Counter()
        retained_inode_reason: dict[tuple[int, int], tuple[int, str, int]] = {}
        core_retained_single_link: Counter[str] = Counter()
        core_bucket_inodes: dict[str, dict[tuple[int, int], int]] = {}
        core_bucket_single_link: Counter[str] = Counter()
        observed_by_path: dict[str, ObservedNode] = {}
        observed_inodes: set[tuple[int, int]] = set()
        fully_scanned_dirs: set[str] = set()
        scanned_dir_inodes: set[tuple[int, int]] = set()
        group_folded_uncovered: dict[str, tuple[int, int, int]] = {}
        claimed_roots: set[str] = set()
        claimed_files: set[str] = set()
        protected_paths: set[str] = set(keep)
        overlap_protected_files: set[str] = set()
        for lease_row in leases.values():
            lp = str(lease_row.get("path") or "")
            if lp:
                protected_paths.add(lp)
        for inp in pubs.inputs:
            protected_paths.add(str(inp))
            claimed_files.add(str(inp))
        for udir in pubs.unresolved_dirs:
            protected_paths.add(str(udir))
            claimed_roots.add(str(udir))

        issues = ItemBatch()
        self_times = read_self_touch(base)
        keep_norms = frozenset(_expand_path_aliases(keep, alias_pairs, canonical_root_map))

        state_norm = _normalize_key_fast(str(base / "state"))
        state_norms = frozenset(
            _normalize_key_fast(p)
            for p in _expand_path_aliases([str(base / "state")], alias_pairs, canonical_root_map)
        )
        rev_root_path = base / "cache" / "completed-reviews"
        agy_root_path = home / ".gemini" / "antigravity-cli"
        ver_root_paths: list[Path] = [base / "versions"]
        if eff_gc_root is not None:
            ver_root_paths.append(eff_gc_root)

        rev_res_roots = [_resolved_norm(rev_root_path)] if os.path.lexists(rev_root_path) else []
        agy_res_roots = [_resolved_norm(agy_root_path)] if os.path.lexists(agy_root_path) else []
        ver_res_roots = [_resolved_norm(vp) for vp in ver_root_paths if os.path.lexists(vp)]
        all_ext_res_roots = [*rev_res_roots, *agy_res_roots, *ver_res_roots]
        base_res = _resolved_norm(base)
        work_res_roots: list[str] = [_resolved_norm(w) for w in work_roots]
        infra_overlap_res_roots: list[str] = [_resolved_norm(base / "state")]
        venv_main_dir = base / "venv-main"
        if os.path.lexists(venv_main_dir):
            infra_overlap_res_roots.append(_resolved_norm(venv_main_dir))
        for work in work_roots:
            w_task_dir = work / LANE_DIR / "task"
            if os.path.lexists(w_task_dir):
                infra_overlap_res_roots.append(_resolved_norm(w_task_dir))

        # Precompute physical root overlap across top-level core roots and extension roots (O(roots), ~1ms)
        preview_core_roots = roots(base, home, ItemBatch(), work_roots)
        preview_core_res: list[str] = [_resolved_norm(p) for p, _cat in preview_core_roots]
        overlapping_core_res_roots: set[str] = set()
        for i, r_i in enumerate(preview_core_res):
            if _roots_overlap([r_i], all_ext_res_roots):
                overlapping_core_res_roots.add(r_i)
            for j in range(i + 1, len(preview_core_res)):
                r_j = preview_core_res[j]
                if _is_under_or_equal_norm(r_i, r_j) or _is_under_or_equal_norm(r_j, r_i):
                    overlapping_core_res_roots.add(r_i)
                    overlapping_core_res_roots.add(r_j)

        # Precompute external claimed roots & reserved ancestors across all parent-volume symlink
        # aliases so group-local folding never folds a directory claimed by keep/leases/infra/lane-task.
        external_claimed_roots_norm: set[str] = set()
        external_reserved_ancestors: set[str] = set()

        def _add_external_reserved(raw_items: Sequence[str] | AbstractSet[str]) -> None:
            if not raw_items:
                return
            for exp_p in _expand_path_aliases(raw_items, alias_pairs, canonical_root_map):
                external_reserved_ancestors.update(_ancestor_keys(_normalize_key_fast(exp_p)))

        def _add_external_claimed_roots(raw_items: Sequence[str] | AbstractSet[str]) -> None:
            if not raw_items:
                return
            for exp_p in _expand_path_aliases(raw_items, alias_pairs, canonical_root_map):
                ep_norm = _normalize_key_fast(exp_p)
                external_claimed_roots_norm.add(ep_norm)
                external_reserved_ancestors.update(_ancestor_keys(ep_norm))

        _add_external_claimed_roots(claimed_roots)
        if not scoped_mode and os.path.lexists(venv_main_dir) and not venv_main_dir.is_symlink() and venv_main_dir.is_dir():
            _add_external_claimed_roots([str(venv_main_dir)])
        _add_external_reserved(
            [
                *claimed_files,
                str(base / "state"),
                str(venv_main_dir),
                str(rev_root_path),
                str(agy_root_path),
                *(str(vp) for vp in ver_root_paths),
                *all_ext_res_roots,
            ]
        )
        for p_str in _expand_path_aliases(
            [*keep, *(str(r.get("path") or "") for r in leases.values())],
            alias_pairs,
            canonical_root_map,
        ):
            if not p_str.startswith("/"):
                continue
            matching_root = max((kr for kr in known_logical_roots if _is_under_or_equal_norm(p_str, kr)), key=len, default=None)
            if matching_root is None or not _no_internal_symlink(matching_root, p_str):
                continue
            p_obj = Path(p_str)
            try:
                if os.path.lexists(p_obj) and not p_obj.is_symlink():
                    if p_obj.is_dir():
                        _add_external_claimed_roots([p_str])
                    else:
                        _add_external_reserved([p_str])
            except OSError:
                pass
        for work in work_roots:
            task_dir = work / LANE_DIR / "task"
            if os.path.lexists(task_dir):
                _add_external_reserved([str(task_dir)])
            for known_sub in LANE_TASK_KNOWN_DIRS:
                sub_dir = task_dir / known_sub
                if os.path.lexists(sub_dir):
                    if not scoped_mode and not sub_dir.is_symlink() and sub_dir.is_dir():
                        _add_external_claimed_roots([str(sub_dir)])
                    else:
                        _add_external_reserved([str(sub_dir)])
            for indexed_parent in LANE_TASK_CLIP_INDEXED_DIRS:
                idx_dir = task_dir / indexed_parent
                if os.path.lexists(idx_dir):
                    _add_external_reserved([str(idx_dir)])
            try:
                with os.scandir(work) as it:
                    for entry in it:
                        if _DATE_DIR_RE.fullmatch(entry.name) and not entry.is_symlink() and entry.is_dir(follow_symlinks=False):
                            disc = work / entry.name / "discover"
                            if os.path.lexists(disc):
                                if not scoped_mode and not disc.is_symlink() and disc.is_dir():
                                    _add_external_claimed_roots([str(disc)])
                                else:
                                    _add_external_reserved([str(disc)])
            except OSError:
                pass

        def _fast_profile_held(root_path: Path) -> str:
            if not cfg_norm:
                return ""
            root_key = _normalize_key_fast(str(root_path))
            root_prefix = "/" if root_key == "/" else root_key + "/"
            if not any(c == root_key or c.startswith(root_prefix) for c in cfg_norm):
                return ""
            return profile_held(root_path)

        lease_ids_by_path: dict[str, set[str]] = {}
        for lid, lease_row in leases.items():
            lp = str(lease_row.get("path") or "")
            lp_canon = _canonical_abs_path(lp)
            if lp_canon is None:
                continue
            lp_aliases = {lp_canon}
            if alias_pairs or canonical_root_map:
                lp_aliases |= _expand_path_aliases([lp_canon], alias_pairs, canonical_root_map)
            for alt in lp_aliases:
                alt_canon = _canonical_abs_path(alt)
                if alt_canon is not None:
                    lease_ids_by_path.setdefault(alt_canon, set()).add(lid)

        def _covering_lease_ids(path_str: str) -> list[str]:
            if not lease_ids_by_path or not path_str:
                return []
            # Canonicalize absolute paths (folding `.`/`..` without CWD or symlink traversal).
            canon_in = _canonical_abs_path(path_str)
            if canon_in is None:
                return []
            candidates = {canon_in}
            if alias_pairs or canonical_root_map:
                candidates |= _expand_path_aliases([canon_in], alias_pairs, canonical_root_map)
            found: set[str] = set()
            for alt in candidates:
                alt_canon = _canonical_abs_path(alt)
                if alt_canon is None:
                    continue
                for anc in _ancestor_keys(alt_canon):
                    matched = lease_ids_by_path.get(anc)
                    if matched:
                        found.update(matched)
            return sorted(found)

        def _lease_covers(path: Path) -> bool:
            return bool(_covering_lease_ids(str(path)))

        core_group_res_roots: list[str] = []
        seen_core_group_res_set: set[str] = set()

        def _can_fold_group_root(root_path: Path) -> bool:
            g_r = _resolved_norm(root_path)
            return not (
                g_r in seen_core_group_res_set
                or _is_under_or_equal_norm(base_res, g_r)
                or any(_is_under_or_equal_norm(w_r, g_r) for w_r in work_res_roots)
                or _roots_overlap([g_r], infra_overlap_res_roots)
                or any(
                    _is_under_or_equal_norm(g_r, o) or _is_under_or_equal_norm(o, g_r)
                    for o in overlapping_core_res_roots
                )
                or _roots_overlap([g_r], all_ext_res_roots)
                or any(
                    _is_under_or_equal_norm(g_r, prev_r) or _is_under_or_equal_norm(prev_r, g_r)
                    for prev_r in core_group_res_roots
                )
            )

        for group in groups(
            base,
            home,
            rows,
            candidate_ids,
            issues,
            work_roots,
            stream=True,
            now=now,
            pressure=pressure,
            can_fold_group_fn=_can_fold_group_root,
            external_reserved_ancestors=external_reserved_ancestors,
            state_norm=state_norm,
            state_norms=state_norms,
            observed_inodes=observed_inodes,
            alias_pairs=alias_pairs,
            canonical_root_map=canonical_root_map,
            known_logical_roots=known_logical_roots,
        ):
            g_deletes: list[dict[str, Any]] = []
            g_del_paths: set[str] = set()
            g_del_inodes: set[tuple[int, int]] = set()
            g_ret: Counter[str] = Counter()
            g_ret_nm: Counter[str] = Counter()
            g_ret_ino: dict[tuple[int, int], tuple[int, str, int]] = {}
            g_ret_nlink: dict[tuple[int, int], int] = {}
            g_cat_inodes: dict[tuple[int, int], tuple[int, int]] = {}
            g_cat_sl_extra = 0
            g_claimed_r: set[str] = set()
            g_claimed_f: set[str] = set()
            g_prot_dirs: set[str] = set()
            g_prot_files: set[str] = set()
            g_obs: dict[str, ObservedNode] = {}
            g_dirs: set[str] = set()
            g_dir_inodes: set[tuple[int, int]] = set()
            g_folded_uncov: dict[str, tuple[int, int, int]] = {}
            g_multi_inodes: set[tuple[int, int]] = set()
            failures_before = len(issues.failures)

            g_res = _resolved_norm(group.root)
            group_has_overlap = not _can_fold_group_root(group.root)
            if not group.loose and g_res not in seen_core_group_res_set:
                seen_core_group_res_set.add(g_res)
                core_group_res_roots.append(g_res)

            def _track_claimed_raw(dev: int, ino: int, mode: int, nlink: int, blocks: int) -> None:
                if stat.S_ISDIR(mode) or stat.S_ISLNK(mode):
                    return
                ikey = (dev, ino)
                blk = blocks * 512
                prev = g_cat_inodes.get(ikey)
                if prev is None:
                    g_cat_inodes[ikey] = (blk, nlink)
                else:
                    g_cat_inodes[ikey] = (min(prev[0], blk), max(prev[1], nlink))

            def _track_claimed_file(info: Any) -> None:
                _track_claimed_raw(info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_blocks)

            def _track_retained_file(info: Any, reason: str) -> None:
                ikey = (info.st_dev, info.st_ino)
                _record_retained_inode(g_ret_ino, ikey, reason, info.st_blocks * 512)
                prev_nl = g_ret_nlink.get(ikey)
                g_ret_nlink[ikey] = info.st_nlink if prev_nl is None else max(prev_nl, info.st_nlink)

            def add(group: Group, path: Path, info: Any, reason: str, kind: str) -> None:
                current = path.lstat()
                if identity(current) != identity(info):
                    raise ValueError(f"ITEM_CHANGED_DURING_PLAN: {path}")
                parent_info = path.parent.stat()
                if activity_mtime(path.parent, parent_info, self_times) > now - DAY:
                    (g_ret if kind == "media" else g_ret_nm)["recent-write"] += info.st_size
                    _track_retained_file(info, "recent-write")
                    p_str = str(path)
                    g_claimed_f.add(p_str)
                    g_prot_files.add(p_str)
                    return
                p_str = str(path)
                norm_p = _normalize_key_fast(p_str)
                g_obs[norm_p] = _make_observed_node(path, info, parent_info)
                entry: dict[str, Any] = {
                    "path": p_str,
                    "category": group.category,
                    "lifecycle": reason,
                    "kind": kind,
                    "owner": str(group.root),
                    "candidate_id": group.cid,
                    "identity": identity(info),
                    "parent_identity": directory_stamp(parent_info),
                    "allocated_bytes": 0,
                }
                if kind == "code":
                    entry["commit_hints"] = sorted(group.commit_hints)
                g_deletes.append(entry)
                g_del_paths.add(p_str)
                g_del_inodes.add((info.st_dev, info.st_ino))
                g_claimed_f.add(p_str)

            try:
                with issues.isolate(str(group.root)):
                    if candidate_ids and group.cid not in candidate_ids and not any(any(cid in p.name for cid in candidate_ids) for p, _, _ in group.media):
                        continue
                    for rec_p, rec_info in group.recordings_info:
                        rec_s = str(rec_p)
                        g_claimed_f.add(rec_s)
                        g_prot_files.add(rec_s)
                        _track_claimed_file(rec_info)
                    if group.kept_nonmedia_info:
                        for kept_nm, kept_info in group.kept_nonmedia_info:
                            g_claimed_f.add(str(kept_nm))
                            _track_claimed_file(kept_info)
                    elif group.kept_nonmedia_files:
                        scanned_info = {p: info for p, info in group.scanned_files} if group.scanned_files else {}
                        for kept_nm in group.kept_nonmedia_files:
                            g_claimed_f.add(str(kept_nm))
                            kept_info = scanned_info.get(kept_nm)
                            if kept_info is not None:
                                _track_claimed_file(kept_info)

                    busy = (group.cid in live.candidate_ids or group.locked or any(group.owns(p) for p in live_paths)
                            or group.category == "out" and live.runner_locked)
                    last_media_write = max((info.st_mtime for _, info, _ in group.media), default=0)
                    recent = max(last_media_write, group.last_write) > now - DAY
                    profile_reason = _fast_profile_held(group.root)
                    added_nm_folded: set[Path] = set()
                    if profile_reason:
                        gr_s = str(group.root)
                        g_claimed_r.add(gr_s)
                        g_prot_dirs.add(gr_s)
                        if group.scanned_entries:
                            for _ps, dev, ino, mode, nlink, blocks, _sz in group.scanned_entries:
                                _track_claimed_raw(dev, ino, mode, nlink, blocks)
                        else:
                            for _p, p_info in group.scanned_files:
                                _track_claimed_file(p_info)
                        for nm_d, (nm_fa, _nm_fl, _nm_fc, _nm_sda) in group.nm_folded_sl_stats.items():
                            g_cat_sl_extra += nm_fa
                            added_nm_folded.add(nm_d)
                    group_guard = pubs.guards_group(group.cid) or pubs.guards_group(group.package) or profile_reason

                    def active(info: Any) -> str:
                        return ("process-or-lock" if busy or (info.st_dev, info.st_ino) in live.inodes else
                                "recent-write" if recent else
                                "in-progress" if group.current_state and group.status in ACTIVE else "")

                    for path, info, final in group.media:
                        _track_claimed_file(info)
                        reason, seconds = _retention(group, final, pressure, group.lifecycle_applies(path))
                        p_str = str(path)
                        protection = ("recording" if RECORDING.fullmatch(path.name) else
                                      "explicit-preserve" if _is_explicitly_preserved(p_str, keep_norms) else
                                      "evidence-lease" if _lease_covers(path) else
                                      group_guard or pubs.guard(path, info))
                        protection = protection or active(info) or (
                            "publication-unverified" if reason == "publication-unverified" else
                            "retention" if now - (max(info.st_mtime, group.published_at) if reason == "published-final" else last_media_write) < seconds else ""
                        )
                        if protection:
                            g_ret[protection] += info.st_size
                            _track_retained_file(info, protection)
                            g_claimed_f.add(p_str)
                            g_prot_files.add(p_str)
                        else:
                            add(group, path, info, reason, "media")
                    terminal = (group.published or group.category == "out" and group.status in TERMINAL_DISCARD
                                or group.declared and not (group.current_state and group.status in ACTIVE)
                                or group.category == "sandbox" and not (group.current_state and group.status in ACTIVE)
                                and now - group.last_write >= idle_retention_seconds(pressure))
                    claimed_nm_dirs: set[Path] = set()
                    if not terminal:
                        for nm_dir in group.no_media_dirs:
                            g_claimed_r.add(str(nm_dir))
                            claimed_nm_dirs.add(nm_dir)
                        for path, info, _kind in group.nonmedia:
                            g_claimed_f.add(str(path))
                            _track_claimed_file(info)
                    else:
                        for nm_dir in group.no_media_dirs:
                            if nm_dir.name == ".git":
                                g_claimed_r.add(str(nm_dir))
                                claimed_nm_dirs.add(nm_dir)
                    if claimed_nm_dirs:
                        for nm_dir in claimed_nm_dirs:
                            if nm_dir not in added_nm_folded and nm_dir in group.nm_folded_sl_stats:
                                g_cat_sl_extra += group.nm_folded_sl_stats[nm_dir][0]
                                added_nm_folded.add(nm_dir)
                        nm_prefixes = tuple(
                            (os.fspath(d).rstrip("/") + "/") for d in claimed_nm_dirs
                        )
                        if group.scanned_entries:
                            for s_str, dev, ino, mode, nlink, blocks, _sz in group.scanned_entries:
                                if not stat.S_ISDIR(mode) and any(s_str.startswith(pref) for pref in nm_prefixes):
                                    _track_claimed_raw(dev, ino, mode, nlink, blocks)
                        elif group.scanned_files:
                            for s_path, s_info in group.scanned_files:
                                if not stat.S_ISDIR(s_info.st_mode):
                                    s_str = os.fspath(s_path)
                                    if any(s_str.startswith(pref) for pref in nm_prefixes):
                                        _track_claimed_file(s_info)
                    for path, info, kind in group.nonmedia if terminal else ():
                        _track_claimed_file(info)
                        p_str = str(path)
                        if not group.lifecycle_applies(path):
                            g_claimed_f.add(p_str)
                            continue
                        protection = ("explicit-preserve" if _is_explicitly_preserved(p_str, keep_norms) else
                                      "evidence-lease" if _lease_covers(path) else group_guard or pubs.guard(path, info)) or active(info)
                        if protection:
                            g_ret_nm[protection] += info.st_size
                            _track_retained_file(info, protection)
                            g_claimed_f.add(p_str)
                            g_prot_files.add(p_str)
                        else:
                            add(group, path, info, "terminal-" + kind, kind)

                    g_multi_inodes = _record_group_observations_folded(
                        group,
                        g_obs,
                        g_dirs,
                        g_dir_inodes,
                        g_claimed_r,
                        g_claimed_f,
                        g_del_paths,
                        g_del_inodes,
                        observed_inodes,
                        state_norm,
                        state_norms=state_norms,
                        can_fold_claimed=not group_has_overlap,
                        can_fold_uncovered=(not group_has_overlap) and (not scoped_mode),
                        external_reserved_ancestors=external_reserved_ancestors,
                        external_claimed_roots_norm=external_claimed_roots_norm,
                        g_folded_uncovered=g_folded_uncov,
                    )
                if len(issues.failures) == failures_before:
                    deletes.extend(g_deletes)
                    retained.update(g_ret)
                    retained_nonmedia.update(g_ret_nm)
                    for ikey, (prio, rsn, blk) in g_ret_ino.items():
                        if (
                            not group_has_overlap
                            and g_ret_nlink.get(ikey, 2) == 1
                            and ikey not in retained_inode_reason
                            and ikey not in observed_inodes
                            and ikey not in g_multi_inodes
                        ):
                            core_retained_single_link[rsn] += blk
                        else:
                            prev = retained_inode_reason.get(ikey)
                            if prev is None or prio < prev[0]:
                                retained_inode_reason[ikey] = (prio, rsn, blk)
                            else:
                                retained_inode_reason[ikey] = (prev[0], prev[1], min(prev[2], blk))
                            observed_inodes.add(ikey)
                    cat_inodes = core_bucket_inodes.setdefault(group.category, {})
                    if g_cat_sl_extra:
                        core_bucket_single_link[group.category] += g_cat_sl_extra
                    for ikey, (blk, max_nl) in g_cat_inodes.items():
                        if (
                            not group_has_overlap
                            and max_nl == 1
                            and ikey not in cat_inodes
                            and ikey not in observed_inodes
                            and ikey not in g_multi_inodes
                        ):
                            core_bucket_single_link[group.category] += blk
                        else:
                            prev_b = cat_inodes.get(ikey)
                            cat_inodes[ikey] = blk if prev_b is None else min(prev_b, blk)
                    claimed_roots.update(g_claimed_r)
                    claimed_files.update(g_claimed_f)
                    protected_paths.update(g_prot_dirs)
                    if group_has_overlap or group.loose:
                        overlap_protected_files.update(g_prot_files)
                    observed_by_path.update(g_obs)
                    for node in g_obs.values():
                        observed_inodes.add((node.device, node.inode))
                    observed_inodes.update(g_multi_inodes)
                    observed_inodes.update(g_del_inodes)
                    fully_scanned_dirs.update(g_dirs)
                    scanned_dir_inodes.update(g_dir_inodes)
                    group_folded_uncovered.update(g_folded_uncov)
            finally:
                group.scanned_files.clear()
                group.scanned_entries.clear()
                group.nm_folded_sl_stats.clear()
                group.nm_folded_dir_inodes.clear()
                group.media.clear()
                group.nonmedia.clear()
                group.kept_nonmedia_files.clear()
                group.kept_nonmedia_info.clear()
                group.recordings_info.clear()

        canon_path_cache: dict[str, bool] = {}

        def _is_canonical_str(p_str: str) -> bool:
            cached = canon_path_cache.get(p_str)
            if cached is not None:
                return cached
            par = os.path.dirname(p_str)
            par_cached = canon_path_cache.get(par)
            if par_cached is None:
                try:
                    pp = Path(par)
                    par_cached = pp.resolve() == pp.absolute()
                except OSError:
                    par_cached = False
                canon_path_cache[par] = par_cached
            canon_path_cache[p_str] = par_cached
            return par_cached

        if deletes:
            delete_basenames = {os.path.basename(row["path"]) for row in deletes}
            protected_dentries: set[tuple[int, int, str]] = set()
            protected_dir_inodes: set[tuple[int, int]] = set()
            dentry_check_sources: set[str] = set(protected_paths)
            if overlap_protected_files:
                for opf in overlap_protected_files:
                    if os.path.basename(opf) in delete_basenames:
                        dentry_check_sources.add(opf)
            dir_symlink_ok_cache: dict[tuple[str, str], bool] = {}
            for p_str in _expand_path_aliases(dentry_check_sources, alias_pairs, canonical_root_map):
                if not p_str or not p_str.startswith("/"):
                    continue
                matching_root = max(
                    (kr for kr in known_logical_roots if _is_under_or_equal_norm(p_str, kr)),
                    key=len,
                    default=None,
                )
                if matching_root is None:
                    continue
                if p_str == matching_root:
                    if os.path.islink(p_str):
                        continue
                else:
                    par_norm = os.path.dirname(p_str)
                    par_key = (matching_root, par_norm)
                    par_ok = dir_symlink_ok_cache.get(par_key)
                    if par_ok is None:
                        par_ok = _no_internal_symlink(matching_root, par_norm)
                        dir_symlink_ok_cache[par_key] = par_ok
                    if not par_ok or os.path.islink(p_str):
                        continue
                try:
                    p_obj = Path(p_str)
                    p_st = p_obj.lstat()
                    if stat.S_ISDIR(p_st.st_mode):
                        protected_dir_inodes.add((p_st.st_dev, p_st.st_ino))
                    elif not stat.S_ISLNK(p_st.st_mode):
                        par_st = p_obj.parent.stat()
                        protected_dentries.add((par_st.st_dev, par_st.st_ino, p_obj.name))
                except OSError:
                    continue

            dir_prot_cache: dict[str, bool] = {}

            def _dir_is_physically_protected(dir_str: str) -> bool:
                cached = dir_prot_cache.get(dir_str)
                if cached is not None:
                    return cached
                if not protected_dir_inodes:
                    dir_prot_cache[dir_str] = False
                    return False
                try:
                    d_st = os.stat(dir_str)
                    if (d_st.st_dev, d_st.st_ino) in protected_dir_inodes:
                        dir_prot_cache[dir_str] = True
                        return True
                except OSError:
                    dir_prot_cache[dir_str] = False
                    return False
                parent_str = os.path.dirname(dir_str)
                if parent_str == dir_str:
                    dir_prot_cache[dir_str] = False
                    return False
                res = _dir_is_physically_protected(parent_str)
                dir_prot_cache[dir_str] = res
                return res

            deletes_by_dentry: dict[tuple[int, int, str], list[dict[str, Any]]] = {}
            for row in deletes:
                p_str = row["path"]
                par_id = row["parent_identity"]
                par_dev = int(par_id["device"])
                par_ino = int(par_id["inode"])
                d_key = (par_dev, par_ino, os.path.basename(p_str))
                if d_key in protected_dentries:
                    continue
                if protected_dir_inodes and (
                    (par_dev, par_ino) in protected_dir_inodes
                    or _dir_is_physically_protected(os.path.dirname(p_str))
                ):
                    continue
                deletes_by_dentry.setdefault(d_key, []).append(row)

            deduped_deletes: list[dict[str, Any]] = []
            for rows_for_dentry in deletes_by_dentry.values():
                if len(rows_for_dentry) == 1:
                    deduped_deletes.append(rows_for_dentry[0])
                    continue

                def _path_rank(r: dict[str, Any]) -> tuple[int, int, int, str]:
                    return (
                        0 if _is_canonical_str(r["path"]) else 1,
                        1 if r.get("category") == "old-clone" else 0,
                        -len(Path(str(r.get("owner") or "")).parts),
                        str(r["path"]),
                    )

                def _meta_rank(r: dict[str, Any]) -> tuple[int, int, int, str]:
                    return (
                        1 if r.get("category") == "old-clone" else 0,
                        -len(Path(str(r.get("owner") or "")).parts),
                        0 if _is_canonical_str(r["path"]) else 1,
                        str(r["path"]),
                    )

                best_path_row = min(rows_for_dentry, key=_path_rank)
                best_meta_row = min(rows_for_dentry, key=_meta_rank)
                if best_path_row is best_meta_row:
                    deduped_deletes.append(best_path_row)
                else:
                    merged = dict(best_meta_row)
                    merged["path"] = best_path_row["path"]
                    merged["identity"] = best_path_row["identity"]
                    merged["parent_identity"] = best_path_row["parent_identity"]
                    if _is_canonical_str(best_path_row["path"]) and best_meta_row.get("owner"):
                        try:
                            merged["owner"] = str(Path(str(best_meta_row["owner"])).resolve())
                        except OSError:
                            pass
                    deduped_deletes.append(merged)

            canonical_core_roots: list[str] = []
            for r_p, _r_cat in preview_core_roots:
                try:
                    if r_p.resolve() == r_p.absolute():
                        canonical_core_roots.append(_normalize_key_fast(str(r_p.absolute())))
                except OSError:
                    pass
            if canonical_core_roots:
                for row in deduped_deletes:
                    if _is_canonical_str(row["path"]):
                        continue
                    try:
                        res_path = Path(row["path"]).resolve()
                        if res_path.resolve() != res_path.absolute():
                            continue
                        res_str = _normalize_key_fast(str(res_path))
                        match_canon_root = next(
                            (cr for cr in canonical_core_roots if _is_under_or_equal_norm(res_str, cr)),
                            None,
                        )
                        if match_canon_root is None or not _no_internal_symlink(match_canon_root, res_str):
                            continue
                        res_st = res_path.lstat()
                        if identity(res_st) != row["identity"]:
                            continue
                        res_par_st = res_path.parent.stat()
                    except OSError:
                        continue
                    row["path"] = str(res_path)
                    row["parent_identity"] = directory_stamp(res_par_st)
                    if row.get("owner"):
                        try:
                            row["owner"] = str(Path(str(row["owner"])).resolve())
                        except OSError:
                            pass
                    observed_by_path.setdefault(res_str, _make_observed_node(res_path, res_st, res_par_st))
                    claimed_files.add(str(res_path))
            deletes = deduped_deletes

        # In full mode, gather extension sub-deleter plans, infrastructure/lane-reclaim claims,
        # and run the single-pass uncovered audit scan BEFORE account_hardlinks so hardlink
        # drift detection observes the complete project tree (including uncovered aliases).
        ext_decl_cands: list[DeclarativeCandidate] = []
        ext_cand_meta: dict[str, dict[str, Any]] = {}
        ext_retained_single_link: Counter[str] = Counter()
        unreadable_paths: list[str] = []
        folded_uncovered: dict[str, tuple[int, int, int]] = dict(group_folded_uncovered)
        state_single_link_alloc = 0
        state_extra_inodes: dict[tuple[int, int], int] = {}
        audit_alias_projections: tuple[tuple[str, str], ...] = ()
        eff_state_norm = state_norm
        rev_total_alloc = 0
        agy_total_alloc = 0
        ver_total_alloc = 0
        managed_state_alloc = 0
        if scoped_mode:
            sub_statuses = {
                "core": "READY",
                "completed_reviews": "SKIPPED_SCOPED_COLLECTION",
                "agy_sessions": "SKIPPED_SCOPED_COLLECTION",
                "retired_versions": "SKIPPED_SCOPED_COLLECTION",
            }
        else:
            rev_overlaps = _roots_overlap(rev_res_roots, [*core_group_res_roots, *agy_res_roots, *ver_res_roots])
            agy_overlaps = _roots_overlap(agy_res_roots, [*core_group_res_roots, *rev_res_roots, *ver_res_roots])
            ver_overlaps = _roots_overlap(ver_res_roots, [*core_group_res_roots, *rev_res_roots, *agy_res_roots])
            ext_tracked_inodes: set[tuple[int, int]] = set(retained_inode_reason.keys()) | set(observed_inodes)

            rev_plan = plan_completed_reviews(
                rev_root_path,
                idle_seconds=idle_retention_seconds(pressure),
                now=now,
                mounts=mounts,
                track_single_link_inodes=rev_overlaps,
                tracked_inodes=ext_tracked_inodes,
            )
            for inodes_map in (rev_plan.get("retained_inodes") or {}).values():
                ext_tracked_inodes.update(inodes_map)

            agy_plan = gc_extras.plan_agy_sessions(
                home,
                pressure,
                proc=proc,
                now=now,
                mounts=mounts,
                track_single_link_inodes=agy_overlaps,
                tracked_inodes=ext_tracked_inodes,
            )
            for inodes_map in (agy_plan.get("retained_inodes") or {}).values():
                ext_tracked_inodes.update(inodes_map)

            ver_plan = gc_extras.plan_retired_versions(
                base,
                proc=proc,
                gc_root=gc_root,
                mounts=mounts,
                track_single_link_inodes=ver_overlaps,
                tracked_inodes=ext_tracked_inodes,
            )
            for inodes_map in (ver_plan.get("retained_inodes") or {}).values():
                ext_tracked_inodes.update(inodes_map)

            rev_total_alloc = int(rev_plan.get("total_allocated_bytes") or 0)
            agy_total_alloc = int(agy_plan.get("total_allocated_bytes") or 0)
            ver_total_alloc = int(ver_plan.get("total_allocated_bytes") or 0)

            sub_statuses = {
                "core": "READY",
                "completed_reviews": str(rev_plan["status"]),
                "agy_sessions": str(agy_plan["status"]),
                "retired_versions": str(ver_plan["status"]),
            }

            for ext_plan in (rev_plan, agy_plan, ver_plan):
                claimed_roots.update(ext_plan.get("claimed_roots", ()))
                claimed_files.update(ext_plan.get("claimed_files", ()))
                for reason, inodes_map in (ext_plan.get("retained_inodes") or {}).items():
                    for ikey, blk in inodes_map.items():
                        _record_retained_inode(retained_inode_reason, ikey, reason, blk)
                for reason, sl_b in (ext_plan.get("retained_single_link_bytes") or {}).items():
                    if sl_b > 0:
                        ext_retained_single_link[reason] += int(sl_b)
                for c_row in ext_plan.get("candidates", ()):
                    ext_decl_cands.append(
                        DeclarativeCandidate(
                            item_id=c_row["item_id"],
                            sub_deleter=c_row["sub_deleter"],
                            priority_rank=c_row["priority_rank"],
                            action_kind=c_row["action_kind"],
                            unit_id=c_row["unit_id"],
                            order_rank=c_row["order_rank"],
                            target_path=c_row["target_path"],
                            cover_roots=tuple(c_row["cover_roots"]),
                            guards=frozenset(c_row["guards"]),
                        )
                    )
                    ext_cand_meta[c_row["item_id"]] = {
                        "category": c_row["category"],
                        "logical_bytes": int(c_row["logical_bytes"]),
                        "allocated_bytes": int(c_row["allocated_bytes"]),
                        "group": c_row["group"],
                        "reason": c_row["reason"],
                    }

            # (C1) Infrastructure & lane-reclaim coordinated domain claims (never over-claim generic containers)
            for infra_dir in (base / "state", base / "venv-main"):
                if os.path.lexists(infra_dir) and not infra_dir.is_symlink() and infra_dir.is_dir():
                    claimed_roots.add(str(infra_dir))
            for infra_file in (
                base / "runtime-gc.json",
                base / ".runtime-version-switch.lock",
                base / "runner.lock",
                base / "current",
                base / "DISABLED",
            ):
                if os.path.lexists(infra_file):
                    claimed_files.add(str(infra_file))
            for up_dir in base.glob(".oci3-shadow-upload-*"):
                st_file = up_dir / "status.json"
                if os.path.lexists(st_file) and not st_file.is_symlink():
                    claimed_files.add(str(st_file))
            for p_str in _expand_path_aliases(
                [*keep, *(str(r.get("path") or "") for r in leases.values())],
                alias_pairs,
                canonical_root_map,
            ):
                if not p_str.startswith("/"):
                    continue
                matching_root = max((kr for kr in known_logical_roots if _is_under_or_equal_norm(p_str, kr)), key=len, default=None)
                if matching_root is None or not _no_internal_symlink(matching_root, p_str):
                    continue
                p_obj = Path(p_str)
                try:
                    if os.path.lexists(p_obj) and not p_obj.is_symlink():
                        if p_obj.is_dir():
                            claimed_roots.add(p_str)
                        else:
                            claimed_files.add(p_str)
                except OSError:
                    pass
            for work in work_roots:
                task_dir = work / LANE_DIR / "task"
                state_dir = task_dir / "state"
                for known_sub in LANE_TASK_KNOWN_DIRS:
                    sub_dir = task_dir / known_sub
                    if os.path.lexists(sub_dir) and not sub_dir.is_symlink() and sub_dir.is_dir():
                        claimed_roots.add(str(sub_dir))
                if os.path.lexists(state_dir) and not state_dir.is_symlink() and state_dir.is_dir():
                    for state_file in sorted(state_dir.glob("*.json")):
                        try:
                            clip_state = ClipState.load(state_file)
                        except Exception:
                            continue
                        cid_val = str((clip_state.data.get("clip") or {}).get("cid") or "")
                        if cid_val and "/" not in cid_val and cid_val not in {".", ".."}:
                            for indexed_parent in LANE_TASK_CLIP_INDEXED_DIRS:
                                clip_task_dir = task_dir / indexed_parent / cid_val
                                if os.path.lexists(clip_task_dir) and not clip_task_dir.is_symlink() and clip_task_dir.is_dir():
                                    claimed_roots.add(str(clip_task_dir))
                if os.path.lexists(task_dir) and not task_dir.is_symlink() and task_dir.is_dir():
                    try:
                        with os.scandir(task_dir) as it:
                            for entry in it:
                                try:
                                    e_info = entry.stat(follow_symlinks=False)
                                except OSError:
                                    continue
                                if stat.S_ISREG(e_info.st_mode):
                                    claimed_files.add(str(task_dir / entry.name))
                    except OSError:
                        pass
                try:
                    with os.scandir(work) as it:
                        for entry in it:
                            if _DATE_DIR_RE.fullmatch(entry.name) and not entry.is_symlink() and entry.is_dir(follow_symlinks=False):
                                disc = work / entry.name / "discover"
                                if os.path.lexists(disc) and not disc.is_symlink() and disc.is_dir():
                                    claimed_roots.add(str(disc))
                except OSError:
                    pass

            delete_inodes = {(int(r["identity"]["device"]), int(r["identity"]["inode"])) for r in deletes}
            (
                unreadable_paths,
                audit_folded_uncov,
                state_single_link_alloc,
                state_extra_inodes,
                audit_alias_projections,
                eff_state_norm,
            ) = _audit_scan_roots(
                base,
                home,
                work_roots,
                observed_by_path,
                fully_scanned_dirs,
                claimed_roots,
                mounts,
                claimed_files=claimed_files,
                delete_inodes=delete_inodes,
                scanned_dir_inodes=scanned_dir_inodes,
                extra_observed_inodes=observed_inodes,
            )
            for k_unc, v_unc in audit_folded_uncov.items():
                prev_u = folded_uncovered.get(k_unc)
                if prev_u is None:
                    folded_uncovered[k_unc] = v_unc
                else:
                    folded_uncovered[k_unc] = (prev_u[0] + v_unc[0], prev_u[1] + v_unc[1], prev_u[2] + v_unc[2])

        # (C4) Honest hardlink group accounting & canonical last-link attribution over complete observations
        def _dedup_observed_for_hardlinks(
            obs_map: Mapping[str, ObservedNode],
            del_norms: AbstractSet[str],
        ) -> list[ObservedNode]:
            best_files: dict[tuple[int, int, str], tuple[str, ObservedNode]] = {}
            best_dirs: dict[tuple[int, int], tuple[str, ObservedNode]] = {}
            for p_norm, node in obs_map.items():
                if node.is_dir:
                    d_ikey = (node.device, node.inode)
                    prev_d = best_dirs.get(d_ikey)
                    if prev_d is None:
                        best_dirs[d_ikey] = (p_norm, node)
                    else:
                        prev_norm, prev_node = prev_d
                        if (0 if _is_canonical_str(node.path) else 1, p_norm) < (
                            0 if _is_canonical_str(prev_node.path) else 1,
                            prev_norm,
                        ):
                            best_dirs[d_ikey] = (p_norm, node)
                else:
                    f_dkey = (node.parent_device, node.parent_inode, node.basename)
                    prev_f = best_files.get(f_dkey)
                    if prev_f is None:
                        best_files[f_dkey] = (p_norm, node)
                    else:
                        prev_norm, prev_node = prev_f
                        if (0 if p_norm in del_norms else 1, 0 if _is_canonical_str(node.path) else 1, p_norm) < (
                            0 if prev_norm in del_norms else 1,
                            0 if _is_canonical_str(prev_node.path) else 1,
                            prev_norm,
                        ):
                            best_files[f_dkey] = (p_norm, node)
            return [n for _, n in best_files.values()] + [n for _, n in best_dirs.values()]

        delete_paths_set = {row["path"] for row in deletes}
        delete_norms_set = {_normalize_key_fast(p) for p in delete_paths_set}
        hl_observed_nodes = _dedup_observed_for_hardlinks(observed_by_path, delete_norms_set)
        hl_result = account_hardlinks(hl_observed_nodes, delete_paths_set)
        summary: dict[str, dict[str, int]] = {}
        by_lifecycle: dict[str, dict[str, int]] = {}
        code_source: Counter[str] = Counter()
        for row in deletes:
            alloc_b = hl_result.per_path_allocated_bytes[_normalize_key_fast(row["path"])]
            row["allocated_bytes"] = alloc_b
            if row["kind"] == "code":
                code_source["recorded_commit" if row.get("commit_hints") else "blob_manifest_only"] += alloc_b
            logical_b = int(row["identity"]["size"])
            for bucket in (
                summary.setdefault(row["category"], {"files": 0, "logical_bytes": 0, "allocated_bytes": 0}),
                by_lifecycle.setdefault(row["lifecycle"], {"files": 0, "logical_bytes": 0, "allocated_bytes": 0}),
            ):
                bucket["files"] += 1
                bucket["logical_bytes"] += logical_b
                bucket["allocated_bytes"] += alloc_b

        # (C3) Unified declarative plan across core + 3 extension sub-deleters (full mode only)
        all_decl_cands: list[DeclarativeCandidate] = []
        cand_meta: dict[str, dict[str, Any]] = {}
        for row in deletes:
            item_id = f"core:{row['path']}"
            guards = (
                frozenset({"toctou_identity", "lease_snapshot", "write_code_sources"})
                if row["kind"] == "code"
                else frozenset({"toctou_identity", "lease_snapshot"})
            )
            all_decl_cands.append(
                DeclarativeCandidate(
                    item_id=item_id,
                    sub_deleter="core",
                    priority_rank=10,
                    action_kind="unlink_file",
                    unit_id=item_id,
                    order_rank=0,
                    target_path=row["path"],
                    cover_roots=(row["path"],),
                    guards=guards,
                )
            )
            cand_meta[item_id] = {
                "category": row["category"],
                "logical_bytes": int(row["identity"]["size"]),
                "allocated_bytes": int(row["allocated_bytes"]),
                "group": row.get("owner") or str(Path(row["path"]).parent),
                "reason": row["lifecycle"],
            }
        all_decl_cands.extend(ext_decl_cands)
        cand_meta.update(ext_cand_meta)

        if scoped_mode:
            uncovered_audit: dict[str, Any] = {
                "status": "SKIPPED_SCOPED_COLLECTION",
                "threshold_bytes": int(audit_min_bytes),
                "total_uncovered_allocated_bytes": 0,
                "total_uncovered_exclusive_bytes": 0,
                "managed_state_allocated_bytes": 0,
                "unreadable_paths": [],
                "entries": [],
            }
        else:
            if audit_alias_projections:
                audit_observed_by_path: dict[str, ObservedNode] = {}
                for p_norm, node in observed_by_path.items():
                    proj_norm = _project_norm_path(p_norm, audit_alias_projections)
                    if proj_norm in audit_observed_by_path:
                        existing = audit_observed_by_path[proj_norm]
                        if node.allocated_bytes < existing.allocated_bytes:
                            audit_observed_by_path[proj_norm] = ObservedNode(
                                path=proj_norm,
                                device=node.device,
                                inode=node.inode,
                                parent_device=node.parent_device,
                                parent_inode=node.parent_inode,
                                basename=node.basename,
                                is_dir=node.is_dir,
                                nlink=node.nlink,
                                allocated_bytes=node.allocated_bytes,
                                logical_bytes=node.logical_bytes,
                            )
                        continue
                    if proj_norm == p_norm:
                        audit_observed_by_path[proj_norm] = node
                    else:
                        audit_observed_by_path[proj_norm] = ObservedNode(
                            path=proj_norm,
                            device=node.device,
                            inode=node.inode,
                            parent_device=node.parent_device,
                            parent_inode=node.parent_inode,
                            basename=node.basename,
                            is_dir=node.is_dir,
                            nlink=node.nlink,
                            allocated_bytes=node.allocated_bytes,
                            logical_bytes=node.logical_bytes,
                        )
                proj_folded_uncovered: dict[str, tuple[int, int, int]] = {}
                for d_norm, (f_alloc, f_log, f_cnt) in folded_uncovered.items():
                    proj_d = _project_norm_path(d_norm, audit_alias_projections)
                    prev_f = proj_folded_uncovered.get(proj_d)
                    if prev_f is None:
                        proj_folded_uncovered[proj_d] = (f_alloc, f_log, f_cnt)
                    else:
                        proj_folded_uncovered[proj_d] = (prev_f[0] + f_alloc, prev_f[1] + f_log, prev_f[2] + f_cnt)
                folded_uncovered = proj_folded_uncovered
            else:
                audit_observed_by_path = observed_by_path

            state_inodes: dict[tuple[int, int], int] = dict(state_extra_inodes)
            for p_norm, node in audit_observed_by_path.items():
                if _is_under_or_equal_norm(p_norm, eff_state_norm):
                    ikey = (node.device, node.inode)
                    prev_b = state_inodes.get(ikey)
                    state_inodes[ikey] = node.allocated_bytes if prev_b is None else min(prev_b, node.allocated_bytes)
            managed_state_alloc = state_single_link_alloc + sum(state_inodes.values())

            audit_res = audit_uncovered_space(
                list(audit_observed_by_path.values()),
                claimed_roots,
                claimed_files,
                0 if folded_uncovered else int(audit_min_bytes),
            )
            total_unc_alloc = audit_res.total_uncovered_allocated_bytes
            total_unc_excl = audit_res.total_uncovered_exclusive_bytes
            if folded_uncovered:
                merged_entries: dict[str, dict[str, Any]] = {
                    e.path: {
                        "path": e.path,
                        "kind": "dir" if e.is_dir else "file",
                        "allocated_bytes": e.allocated_bytes,
                        "exclusive_allocated_bytes": e.exclusive_allocated_bytes,
                        "shared_with_covered_bytes": e.shared_with_covered_bytes,
                        "logical_bytes": e.logical_bytes,
                        "file_count": e.file_count,
                    }
                    for e in audit_res.entries
                }
                for d_norm, (add_alloc, add_log, add_files) in folded_uncovered.items():
                    target_entry: dict[str, Any] | None = None
                    for anc in _ancestor_keys(d_norm):
                        target_entry = merged_entries.get(anc)
                        if target_entry is not None:
                            break
                    if target_entry is not None:
                        total_unc_alloc += add_alloc
                        total_unc_excl += add_alloc
                        target_entry["allocated_bytes"] += add_alloc
                        target_entry["exclusive_allocated_bytes"] += add_alloc
                        target_entry["logical_bytes"] += add_log
                        target_entry["file_count"] += add_files
                audit_entries_out = sorted(
                    (row for row in merged_entries.values() if row["allocated_bytes"] >= int(audit_min_bytes)),
                    key=lambda row: (-row["allocated_bytes"], row["path"]),
                )
            else:
                audit_entries_out = [
                    {
                        "path": e.path,
                        "kind": "dir" if e.is_dir else "file",
                        "allocated_bytes": e.allocated_bytes,
                        "exclusive_allocated_bytes": e.exclusive_allocated_bytes,
                        "shared_with_covered_bytes": e.shared_with_covered_bytes,
                        "logical_bytes": e.logical_bytes,
                        "file_count": e.file_count,
                    }
                    for e in audit_res.entries
                ]
            uncovered_audit = {
                "status": "READY",
                "threshold_bytes": int(audit_min_bytes),
                "total_uncovered_allocated_bytes": total_unc_alloc,
                "total_uncovered_exclusive_bytes": total_unc_excl,
                "managed_state_allocated_bytes": managed_state_alloc,
                "unreadable_paths": unreadable_paths,
                "entries": audit_entries_out,
            }

        expanded_protected_paths = _expand_path_aliases(
            protected_paths | overlap_protected_files if overlap_protected_files else protected_paths,
            alias_pairs,
            canonical_root_map,
        )
        reduced = reduce_declarative_plan(all_decl_cands, expanded_protected_paths, set(observed_by_path.keys()))

        # Defense-in-depth parity invariant: if any core candidate was vetoed by global protection
        # in reduce_declarative_plan, remove it from deletes and recompute core accounting so
        # plan["targets"], apply_plan, and unified_plan can never diverge on protection.
        vetoed_core_ids = {cid for cid in reduced.vetoed_ids if cid.startswith("core:")}
        if vetoed_core_ids:
            vetoed_core_paths = {cid[len("core:"):] for cid in vetoed_core_ids}
            deletes = [row for row in deletes if row["path"] not in vetoed_core_paths]
            delete_paths_set = {row["path"] for row in deletes}
            delete_norms_set = {_normalize_key_fast(p) for p in delete_paths_set}
            hl_observed_nodes = _dedup_observed_for_hardlinks(observed_by_path, delete_norms_set)
            hl_result = account_hardlinks(hl_observed_nodes, delete_paths_set)
            summary = {}
            by_lifecycle = {}
            code_source = Counter()
            for row in deletes:
                alloc_b = hl_result.per_path_allocated_bytes[_normalize_key_fast(row["path"])]
                row["allocated_bytes"] = alloc_b
                cand_meta[f"core:{row['path']}"]["allocated_bytes"] = alloc_b
                if row["kind"] == "code":
                    code_source["recorded_commit" if row.get("commit_hints") else "blob_manifest_only"] += alloc_b
                logical_b = int(row["identity"]["size"])
                for bucket in (
                    summary.setdefault(row["category"], {"files": 0, "logical_bytes": 0, "allocated_bytes": 0}),
                    by_lifecycle.setdefault(row["lifecycle"], {"files": 0, "logical_bytes": 0, "allocated_bytes": 0}),
                ):
                    bucket["files"] += 1
                    bucket["logical_bytes"] += logical_b
                    bucket["allocated_bytes"] += alloc_b

        sub_counts: dict[str, int] = {k: 0 for k in ("core", "completed_reviews", "agy_sessions", "retired_versions")}
        sub_allocs: dict[str, int] = {k: 0 for k in ("core", "completed_reviews", "agy_sessions", "retired_versions")}
        unified_entries: list[dict[str, Any]] = []
        for cand in reduced.selected:
            meta = cand_meta[cand.item_id]
            sub_counts[cand.sub_deleter] = sub_counts.get(cand.sub_deleter, 0) + 1
            sub_allocs[cand.sub_deleter] = sub_allocs.get(cand.sub_deleter, 0) + meta["allocated_bytes"]
            unified_entries.append(
                {
                    "path": cand.target_path,
                    "sub_deleter": cand.sub_deleter,
                    "category": meta["category"],
                    "action_kind": cand.action_kind,
                    "unit_id": cand.unit_id,
                    "order_rank": cand.order_rank,
                    "covers": list(cand.cover_roots),
                    "guards": sorted(cand.guards),
                    "logical_bytes": meta["logical_bytes"],
                    "allocated_bytes": meta["allocated_bytes"],
                    "group": meta["group"],
                    "reason": meta["reason"],
                }
            )

        sub_deleters_summary: dict[str, dict[str, Any]] = {
            name: {
                "status": sub_statuses[name],
                "candidate_count": sub_counts[name],
                "allocated_bytes": sub_allocs[name],
            }
            for name in ("core", "completed_reviews", "agy_sessions", "retired_versions")
        }
        sub_deleters_summary["core"]["targets_sha256"] = _targets_fingerprint(deletes)

        unified_plan = {
            "scope": "scoped_candidates" if scoped_mode else "full",
            "sub_deleters": sub_deleters_summary,
            "vetoed_by_protection_count": len(reduced.vetoed_ids),
            "subsumed_count": len(reduced.subsumed_ids),
            "entries": unified_entries,
        }

        retained_allocated_bytes: Counter[str] = Counter()
        for _rank, reason, alloc_b in retained_inode_reason.values():
            retained_allocated_bytes[reason] += alloc_b
        for reason, sl_b in core_retained_single_link.items():
            retained_allocated_bytes[reason] += sl_b
        for reason, sl_b in ext_retained_single_link.items():
            retained_allocated_bytes[reason] += sl_b

        bucket_total_allocated: dict[str, int] = {}
        all_core_cats = set(core_bucket_inodes) | set(core_bucket_single_link)
        for cat in all_core_cats:
            tot = core_bucket_single_link.get(cat, 0) + sum(core_bucket_inodes.get(cat, {}).values())
            reclaim = int(summary.get(cat, {}).get("allocated_bytes") or 0)
            val = max(tot, reclaim)
            if val > 0 or cat in summary:
                bucket_total_allocated[cat] = val
        for cat, stats in summary.items():
            if cat not in bucket_total_allocated:
                bucket_total_allocated[cat] = max(0, int(stats.get("allocated_bytes") or 0))
        if not scoped_mode:
            if managed_state_alloc > 0 or (os.path.lexists(base / "state") and not (base / "state").is_symlink()):
                bucket_total_allocated["managed_state"] = managed_state_alloc
            for sub_name, ext_tot in (
                ("completed_reviews", rev_total_alloc),
                ("agy_sessions", agy_total_alloc),
                ("retired_versions", ver_total_alloc),
            ):
                reclaim = sub_allocs[sub_name]
                val = max(ext_tot, reclaim)
                if val > 0 or sub_statuses[sub_name] == "READY" or reclaim > 0:
                    bucket_total_allocated[sub_name] = val
        bucket_total_allocated = dict(sorted(bucket_total_allocated.items()))

        hl_observed_by_path = {_normalize_key_fast(n.path): n for n in hl_observed_nodes}
        hardlink_accounting = _build_hardlink_accounting_report(deletes, hl_observed_by_path, hl_result)

        return {
            "schema_version": SCHEMA,
            "base": str(base),
            "home": str(home),
            "created_at_epoch": now,
            "free_bytes_before": free_bytes,
            "pressure": pressure,
            "preserve": sorted(keep),
            "lease_base": str(lease_base) if lease_base else None,
            "evidence_leases": leases,
            "preserve_classification": [
                {
                    "path": path,
                    "classification": "covered-by-lease" if c_ids else "no-inflight-binding",
                    "lease_ids": c_ids,
                }
                for path in sorted(keep)
                for c_ids in (_covering_lease_ids(path),)
            ],
            "candidate_ids": sorted(candidate_ids or ()),
            "registry": str(registry) if registry else None,
            "published_input_files": len(pubs.inputs),
            "summary": summary,
            "summary_by_lifecycle": by_lifecycle,
            "bucket_total_allocated_bytes": bucket_total_allocated,
            "code_source_allocated_bytes": dict(code_source),
            "retained_logical_bytes": dict(retained),
            "retained_nonmedia_logical_bytes": dict(retained_nonmedia),
            "retained_allocated_bytes": dict(sorted(retained_allocated_bytes.items())),
            "hardlink_accounting": hardlink_accounting,
            "unified_plan": unified_plan,
            "uncovered_audit": uncovered_audit,
            "item_failures": issues.as_list(),
            "targets": deletes,
        }
    finally:
        _CURRENT_MOUNTS = prev_mounts


def git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def write_code_sources(base: Path, rows: list[dict]) -> None:
    """Persist where each reclaimed code copy came from before it is unlinked.

    Recorded commits come from the run itself; every file also gets its git
    blob id, so a copy with no recorded commit can still be matched in git.
    """
    by_owner: dict[str, list[dict]] = {}
    for row in rows:
        by_owner.setdefault(row["owner"], []).append(row)
    for owner, owned in by_owner.items():
        target = base / "state" / "runtime-gc-code-sources" / (hashlib.sha256(owner.encode()).hexdigest()[:24] + ".json")
        document = read_json(target)
        files = dict(document.get("files") or {})
        for row in owned:
            path = Path(row["path"])
            data = path.read_bytes()
            if identity(path.lstat()) != row["identity"]:
                raise RuntimeError(f"code copy changed while recording its source: {path}")
            files[str(path.relative_to(owner))] = {"git_blob_sha1": git_blob_sha1(data), "bytes": len(data)}
        commits = sorted(set(document.get("recorded_commits") or []).union(*(row.get("commit_hints", []) for row in owned)))
        _write_json_atomic(target, {"schema_version": CODE_SOURCE_SCHEMA, "run": owner, "recorded_commits": commits, "files": files})


def _verify_target_no_symlink_escape(path: Path, controlled_roots: Sequence[Path]) -> None:
    """Verify ``path`` has no symlink escape relative to its deepest controlled root (allowing macOS `/tmp -> /private/tmp`)."""
    matching = [r for r in controlled_roots if path.is_relative_to(r)]
    if matching:
        root = max(matching, key=lambda r: len(r.parts))
        if root.is_symlink() or not _no_internal_symlink(str(root), str(path)):
            raise RuntimeError(f"target parent became a symlink: {path}")
        if path.resolve(strict=True) != root.resolve(strict=True) / path.relative_to(root):
            raise RuntimeError(f"target parent became a symlink: {path}")
        return
    if path.resolve(strict=True) != path:
        raise RuntimeError(f"target parent became a symlink: {path}")


def apply_plan(plan: dict) -> dict:
    """Apply only reviewed rows; recompute eligibility, then recheck each unlink."""
    if plan.get("schema_version") != SCHEMA:
        raise ValueError("unsupported lifecycle plan")
    base = Path(plan["base"]).absolute()
    home = Path(plan["home"]).absolute()
    controlled_roots = (base, home)
    apply_alias_pairs, _, _ = _build_root_alias_context(controlled_roots)
    fresh = collect(base, home=home, preserve=set(plan["preserve"]),
                    candidate_ids=set(plan.get("candidate_ids", [])),
                    registry=Path(plan["registry"]) if plan.get("registry") else None,
                    lease_base=Path(plan["lease_base"]) if plan.get("lease_base") else None)
    if fresh["evidence_leases"] != plan.get("evidence_leases", {}):
        raise RuntimeError("evidence leases changed since collection; review a new plan")
    eligible = {row["path"]: row for row in fresh["targets"]}
    approved = plan["targets"]
    paths = [row["path"] for row in approved]
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate approved target")
    for row in approved:
        current = eligible.get(row["path"])
        if not current or current["identity"] != row["identity"]:
            raise RuntimeError(f"approved target changed or protected: {row['path']}")
    # Use freshly classified owner information; the reviewed plan supplies
    # only the exact path set and its unchanged file identity.
    approved = [eligible[path] for path in paths]
    approved_nodes: list[ObservedNode] = []
    for row in approved:
        p = Path(row["path"])
        st_info = p.lstat()
        p_ident = row["parent_identity"]
        approved_nodes.append(
            ObservedNode(
                path=row["path"],
                device=st_info.st_dev,
                inode=st_info.st_ino,
                parent_device=int(p_ident["device"]),
                parent_inode=int(p_ident["inode"]),
                basename=p.name or "/",
                is_dir=stat.S_ISDIR(st_info.st_mode),
                nlink=st_info.st_nlink,
                allocated_bytes=st_info.st_blocks * 512,
                logical_bytes=st_info.st_size,
            )
        )
    estimated_reclaimable = account_hardlinks(approved_nodes, {r["path"] for r in approved}).reclaimable_allocated_bytes
    expected_inodes = {(row["identity"]["device"], row["identity"]["inode"]): dict(row["identity"])
                       for row in approved}
    hardlinked_inodes = {inode for inode, info in expected_inodes.items() if info["links"] > 1}
    inode_attributes = {}
    removed, cleanly_removed, last_owner, live, lease_guard, failure = [], set(), None, None, None, None
    self_touched: dict[str, dict[str, int]] = {}
    try:
        lease_guard = evidence_lease.SnapshotGuard(Path(plan.get("lease_base") or base), fresh["evidence_leases"])
        if not lease_guard.unchanged():
            raise RuntimeError("evidence leases changed before apply; review a new plan")
        write_code_sources(base, [row for row in approved if row.get("kind") == "code"])
        live_paths_expanded: set[Path] = set()
        for row in approved:
            # Refresh process/lock protection at each owner, not per media hash.
            if row["owner"] != last_owner:
                live = activity(base)
                live_paths_expanded = set(live.paths)
                if live_paths_expanded and apply_alias_pairs:
                    for alt_lp in _expand_path_aliases([str(lp) for lp in live.paths], apply_alias_pairs, None):
                        live_paths_expanded.add(Path(alt_lp))
                last_owner = row["owner"]
            path = Path(row["path"])
            _verify_target_no_symlink_escape(path, controlled_roots)
            info = path.lstat()
            inode = (row["identity"]["device"], row["identity"]["inode"])
            expected = expected_inodes[inode]
            if identity(info) != expected or path.is_symlink():
                raise RuntimeError(f"target metadata changed: {path}")
            if ((info.st_dev, info.st_ino) in live.inodes or any(under(p, Path(last_owner)) for p in live_paths_expanded)
                    or row["candidate_id"] in live.candidate_ids or row["category"] == "out" and live.runner_locked):
                raise RuntimeError(f"target became active: {path}")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC) if inode in hardlinked_inodes else None
            events = None
            try:
                before = os.fstat(fd) if fd is not None else None
                if before is not None:
                    attributes = tuple(getattr(before, key) for key in ("st_mode", "st_uid", "st_gid"))
                    if identity(before) != expected or inode in inode_attributes and attributes != inode_attributes[inode]:
                        raise RuntimeError(f"target metadata changed before unlink: {path}")
                events = UnlinkEvents(path)
                expected_parent = self_touched.get(str(path.parent), row["parent_identity"])
                if directory_stamp(path.parent.stat()) != expected_parent:
                    raise RuntimeError(f"parent directory changed since collection: {path.parent}")
                if not lease_guard.unchanged():
                    raise RuntimeError("evidence leases changed during apply; review a new plan")
                path.unlink()
                removed.append(str(path))
                parent_info = path.parent.stat()
                own_delete = events.only_our_delete()
                if own_delete is False:
                    raise RuntimeError(f"external directory write observed during unlink: {path.parent}")
                if own_delete is True:
                    self_touched[str(path.parent)] = directory_stamp(parent_info)
                if fd is not None:
                    after = os.fstat(fd)
                    observed = identity(after)
                    # Our unlink changes nlink and ctime on every alias. Bind
                    # the observed ctime only after verifying this exact inode
                    # lost one link and its contents/ownership did not change.
                    if (observed["links"] != expected["links"] - 1
                            or any(observed[key] != expected[key] for key in expected if key not in {"links", "ctime_ns"})
                            or any(getattr(after, key) != getattr(before, key) for key in ("st_mode", "st_uid", "st_gid"))):
                        raise RuntimeError(f"hard-linked inode changed during unlink: {path}")
                    expected_inodes[inode] = observed
                    inode_attributes[inode] = attributes
                cleanly_removed.add(str(path))
            finally:
                if events is not None:
                    events.close()
                if fd is not None:
                    os.close(fd)
    except Exception as exc:
        failure = exc
    finally:
        if lease_guard is not None:
            lease_guard.close()
    write_self_touch(base, self_touched)
    free_after = shutil.disk_usage(base).free
    accounted_freed = account_hardlinks(approved_nodes, cleanly_removed).reclaimable_allocated_bytes
    metrics = {
        "free_bytes_before": fresh["free_bytes_before"],
        "free_bytes_after": free_after,
        "disk_delta_bytes": free_after - fresh["free_bytes_before"],
        "estimated_reclaimable_bytes": estimated_reclaimable,
        "accounted_freed_bytes": accounted_freed,
        "alert_below_10gib": free_after < 10 * GIB,
    }
    if failure is not None:
        return {"status": "PARTIAL" if removed else "REFUSED", "removed": removed, "error": str(failure), **metrics}
    return {"status": "APPLIED", "removed": removed, **metrics}


def _is_valid_history_ledger(doc: object, *, max_journal_entries: int | None = None) -> bool:
    if not isinstance(doc, dict) or doc.get("schema_version") != HISTORY_SCHEMA:
        return False
    updated_at = doc.get("updated_at_epoch", 0.0)
    if (
        not isinstance(updated_at, (int, float))
        or isinstance(updated_at, bool)
        or not math.isfinite(updated_at)
    ):
        return False
    run_ids = doc.get("recorded_run_ids")
    timeline = doc.get("daily_timeline")
    journal = doc.get("journal")
    if not (isinstance(run_ids, list) and all(isinstance(x, str) and bool(x) for x in run_ids)):
        return False
    if not isinstance(timeline, dict) or not isinstance(journal, list):
        return False
    run_id_set = set(run_ids)
    journal_run_ids: list[str] = []
    for entry in journal:
        if not isinstance(entry, dict):
            return False
        eid = entry.get("run_id")
        if not isinstance(eid, str) or not eid or eid not in run_id_set:
            return False
        journal_run_ids.append(eid)
    if max_journal_entries is not None and max_journal_entries > 0 and journal_run_ids:
        window = max(
            max_journal_entries * RECORDED_RUN_IDS_JOURNAL_MULTIPLIER,
            MIN_RECORDED_RUN_IDS_WINDOW,
        )
        kept_journal_ids = journal_run_ids[-(max_journal_entries - 1):] if max_journal_entries > 1 else []
        surviving_ids = set(run_ids[-(window - 1):]) if window > 1 else set()
        if any(jid not in surviving_ids for jid in kept_journal_ids):
            return False
    for day_key, rec in timeline.items():
        if not isinstance(day_key, str) or not isinstance(rec, dict) or not _REQUIRED_DAILY_KEYS.issubset(rec):
            return False
        if rec.get("day_utc") != day_key:
            return False
        ts_val = rec.get("latest_timestamp_epoch")
        if (
            not isinstance(ts_val, (int, float))
            or isinstance(ts_val, bool)
            or not math.isfinite(ts_val)
        ):
            return False
        if not isinstance(rec.get("latest_pressure"), bool):
            return False
        for k in (
            "latest_free_bytes",
            "min_free_bytes",
            "max_retained_total_allocated_bytes",
            "latest_uncovered_allocated_bytes",
            "max_uncovered_allocated_bytes",
            "latest_trapped_by_hardlink_bytes",
            "max_trapped_by_hardlink_bytes",
            "cumulative_accounted_freed_bytes",
            "runs_total",
            "runs_applied",
            "runs_partial",
            "runs_refused",
        ):
            v = rec.get(k)
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                return False
        for map_key in (
            "latest_bucket_allocated_bytes",
            "latest_retained_reason_allocated_bytes",
            "latest_bucket_total_allocated_bytes",
            "max_bucket_total_allocated_bytes",
        ):
            if map_key in rec:
                m_val = rec[map_key]
                if not isinstance(m_val, dict) or not all(
                    isinstance(mk, str) and isinstance(mv, int) and not isinstance(mv, bool) and mv >= 0
                    for mk, mv in m_val.items()
                ):
                    return False
        if rec["runs_total"] < 1:
            return False
        if rec["runs_applied"] + rec["runs_partial"] + rec["runs_refused"] > rec["runs_total"]:
            return False
        if rec["min_free_bytes"] > rec["latest_free_bytes"]:
            return False
        if rec["max_uncovered_allocated_bytes"] < rec["latest_uncovered_allocated_bytes"]:
            return False
        if rec["max_trapped_by_hardlink_bytes"] < rec["latest_trapped_by_hardlink_bytes"]:
            return False
        if rec["max_retained_total_allocated_bytes"] < sum(rec["latest_retained_reason_allocated_bytes"].values()):
            return False
        has_latest_tot = "latest_bucket_total_allocated_bytes" in rec
        has_max_tot = "max_bucket_total_allocated_bytes" in rec
        if has_latest_tot != has_max_tot:
            return False
        if has_latest_tot and has_max_tot:
            latest_tot: dict[str, int] = rec["latest_bucket_total_allocated_bytes"]
            max_tot: dict[str, int] = rec["max_bucket_total_allocated_bytes"]
            latest_alloc: dict[str, int] = rec["latest_bucket_allocated_bytes"]
            if any(max_tot.get(bk, 0) < bv for bk, bv in latest_tot.items()):
                return False
            if latest_tot and any(latest_tot.get(bk, 0) < bv for bk, bv in latest_alloc.items()):
                return False
    return True


def persist_history_ledger(
    history_path: Path,
    observation: GcRunObservation,
    *,
    sub_deleter_statuses: Mapping[str, str] | None = None,
    max_journal_entries: int = 500,
) -> str:
    """Atomically fold and persist ``observation`` into ``history_path`` with corrupt-backup & ENOSPC isolation."""
    # Validate the incoming observation in memory BEFORE touching any existing ledger on disk.
    # An invalid observation must raise without ever quarantining a healthy history file.
    fresh_only = fold_history_ledger(None, observation, max_journal_entries=max_journal_entries)

    prev: dict[str, Any] | None = None
    corrupt = False
    if os.path.lexists(history_path):
        if history_path.is_symlink() or not history_path.is_file():
            corrupt = True
        else:
            try:
                loaded = json.loads(history_path.read_text(encoding="utf-8"))
                if _is_valid_history_ledger(loaded, max_journal_entries=max_journal_entries):
                    prev = loaded
                else:
                    corrupt = True
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
                corrupt = True
            except OSError:
                return "WRITE_FAILED"

    if corrupt:
        backup = history_path.with_name(f"{history_path.name}.corrupt.{int(observation.timestamp_epoch)}.{os.getpid()}")
        try:
            os.replace(history_path, backup)
        except OSError:
            return "WRITE_FAILED"

    if prev is not None:
        try:
            next_doc = fold_history_ledger(prev, observation, max_journal_entries=max_journal_entries)
        except (AssertionError, RuntimeError, TypeError, ValueError, KeyError):
            corrupt = True
            backup = history_path.with_name(
                f"{history_path.name}.corrupt.{int(observation.timestamp_epoch)}.{os.getpid()}"
            )
            try:
                if os.path.lexists(history_path):
                    os.replace(history_path, backup)
            except OSError:
                return "WRITE_FAILED"
            next_doc = fresh_only
    else:
        next_doc = fresh_only
    if sub_deleter_statuses and next_doc["journal"] and next_doc["journal"][-1].get("run_id") == observation.run_id:
        next_doc["journal"][-1]["sub_deleter_statuses"] = dict(sub_deleter_statuses)

    temp = history_path.with_name(f".{history_path.name}.{os.getpid()}.tmp")
    try:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        with temp.open("w", encoding="utf-8") as stream:
            json.dump(next_doc, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, history_path)
        return "RECOVERED_FROM_CORRUPT" if corrupt else "UPDATED"
    except OSError:
        return "WRITE_FAILED"
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _observation_from_plan_and_result(
    plan: Mapping[str, Any],
    *,
    mode: str,
    status: str,
    free_before: int,
    free_after: int | None,
    estimated_reclaimable: int,
    accounted_freed: int,
    now: float,
) -> GcRunObservation:
    day_utc = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")
    run_id = f"gc-{time.time_ns()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    buckets: dict[str, int] = {}
    for cat, stats in (plan.get("summary") or {}).items():
        if isinstance(stats, Mapping):
            buckets[str(cat)] = max(0, int(stats.get("allocated_bytes") or 0))
    uni = plan.get("unified_plan") if isinstance(plan.get("unified_plan"), Mapping) else {}
    for sub_name in ("completed_reviews", "agy_sessions", "retired_versions"):
        sub_info = (uni.get("sub_deleters") or {}).get(sub_name) if isinstance(uni.get("sub_deleters"), Mapping) else None
        if isinstance(sub_info, Mapping):
            buckets[sub_name] = max(0, int(sub_info.get("allocated_bytes") or 0))
    raw_bucket_totals = plan.get("bucket_total_allocated_bytes")
    bucket_totals: dict[str, int] = {}
    if isinstance(raw_bucket_totals, Mapping):
        for k, v in raw_bucket_totals.items():
            bucket_totals[str(k)] = max(0, int(v))
        for k, reclaim_v in buckets.items():
            if k in bucket_totals or reclaim_v > 0:
                bucket_totals[k] = max(bucket_totals.get(k, 0), reclaim_v)
    retained_alloc = {
        str(k): max(0, int(v))
        for k, v in (plan.get("retained_allocated_bytes") or {}).items()
    }
    audit = plan.get("uncovered_audit") if isinstance(plan.get("uncovered_audit"), Mapping) else {}
    hl = plan.get("hardlink_accounting") if isinstance(plan.get("hardlink_accounting"), Mapping) else {}
    unc_alloc = max(0, int(audit.get("total_uncovered_allocated_bytes") or 0))
    trapped_alloc = max(0, int(hl.get("trapped_by_hardlink_bytes") or 0))
    est = max(0, int(estimated_reclaimable))
    freed = 0 if status in {"DRY_RUN", "REFUSED"} else max(0, min(est, int(accounted_freed)))
    return GcRunObservation(
        run_id=run_id,
        timestamp_epoch=float(now),
        day_utc=day_utc,
        mode=mode,
        status=status,
        free_bytes_before=max(0, int(free_before)),
        free_bytes_after=None if free_after is None else max(0, int(free_after)),
        pressure=bool(plan.get("pressure", free_before < 20 * GIB)),
        bucket_allocated_bytes=buckets,
        retained_reason_allocated_bytes=retained_alloc,
        uncovered_allocated_bytes=unc_alloc,
        trapped_by_hardlink_bytes=trapped_alloc,
        estimated_reclaimable_bytes=est,
        accounted_freed_bytes=freed,
        bucket_total_allocated_bytes=bucket_totals,
    )


def _validate_plan_document(plan_doc: Any) -> None:
    """Validate required fields and types of a lifecycle plan before apply or ledger writes."""
    if not isinstance(plan_doc, Mapping):
        raise ValueError("lifecycle plan must be a JSON object")
    if plan_doc.get("schema_version") != SCHEMA:
        raise ValueError("unsupported lifecycle plan")
    for req_str in ("base", "home"):
        val = plan_doc.get(req_str)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"lifecycle plan missing valid {req_str!r}")
    preserve_val = plan_doc.get("preserve")
    if not isinstance(preserve_val, list) or not all(isinstance(p, str) for p in preserve_val):
        raise ValueError("lifecycle plan missing valid 'preserve' list")
    targets_val = plan_doc.get("targets")
    if not isinstance(targets_val, list):
        raise ValueError("lifecycle plan missing valid 'targets' list")
    for row in targets_val:
        if not isinstance(row, Mapping) or not isinstance(row.get("path"), str) or not isinstance(row.get("identity"), Mapping):
            raise ValueError("lifecycle plan contains malformed target entry")
    if "candidate_ids" in plan_doc and plan_doc["candidate_ids"] is not None:
        cids = plan_doc["candidate_ids"]
        if not isinstance(cids, list) or not all(isinstance(c, str) for c in cids):
            raise ValueError("lifecycle plan has invalid 'candidate_ids'")
    if "evidence_leases" in plan_doc and plan_doc["evidence_leases"] is not None:
        if not isinstance(plan_doc["evidence_leases"], Mapping):
            raise ValueError("lifecycle plan has invalid 'evidence_leases'")
    for opt_str in ("registry", "lease_base"):
        if opt_str in plan_doc and plan_doc[opt_str] is not None and not isinstance(plan_doc[opt_str], str):
            raise ValueError(f"lifecycle plan has invalid {opt_str!r}")


def _fmt_bytes(num: int) -> str:
    val = float(num)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(val) < 1024.0 or unit == "TiB":
            return f"{int(val)} {unit}" if unit == "B" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{num} B"


def _resolve_cli_base(args: argparse.Namespace) -> Path | None:
    """Four-tier dual-track base resolver: CLI --base -> AUTOSLICE_DEFAULT_BASE -> real production sentinel -> None."""
    if args.base is not None:
        return args.base.absolute()
    env_base = os.environ.get("AUTOSLICE_DEFAULT_BASE", "").strip()
    if env_base:
        return Path(env_base).absolute()
    prod_base = Path(default_base())
    prod_cfg = prod_base / "runtime-gc.json"
    try:
        if os.path.lexists(prod_cfg) and not os.path.islink(prod_cfg) and prod_cfg.is_file():
            return prod_base.absolute()
    except OSError:
        pass
    return None


def _format_gc_report(plan: Mapping[str, Any], result: Mapping[str, Any]) -> str:
    """Format a human-readable read-only summary of a runtime_gc plan."""
    lines: list[str] = []
    free_b = int(plan.get("free_bytes_before") or 0)
    pressure = bool(plan.get("pressure"))
    lines.append("=== Runtime GC Report (Read-Only) ===")
    lines.append(f"Base: {plan.get('base')}")
    lines.append(f"Status: {result.get('status', 'DRY_RUN')} | Pressure: {'HIGH (<20 GiB)' if pressure else 'NORMAL'} | Free: {_fmt_bytes(free_b)}")
    lines.append("")
    lines.append("[1] Bucket Space Accounting (Buckets)")
    buckets = plan.get("bucket_total_allocated_bytes") or {}
    if buckets:
        for bname, bbytes in sorted(buckets.items()):
            lines.append(f"  - {bname}: {_fmt_bytes(int(bbytes))}")
    else:
        lines.append("  (no managed buckets)")
    lines.append("")
    lines.append("[2] Reclaimable Candidates & Protected")
    targets = plan.get("targets") or []
    hl = plan.get("hardlink_accounting") or {}
    reclaim_alloc = int(hl.get("reclaimable_allocated_bytes") or 0)
    lines.append(f"  Reclaimable files: {len(targets)} | Physical reclaimable: {_fmt_bytes(reclaim_alloc)}")
    for row in targets[:25]:
        lines.append(f"  - {row.get('path')} ({_fmt_bytes(int(row.get('bytes') or 0))}, {row.get('category')}, {row.get('reason')})")
    if len(targets) > 25:
        lines.append(f"  ... ({len(targets) - 25} more)")
    retained_alloc = plan.get("retained_allocated_bytes") or {}
    if retained_alloc:
        lines.append("  Protected / retained reasons:")
        for reason, rbytes in sorted(retained_alloc.items()):
            lines.append(f"    - {reason}: {_fmt_bytes(int(rbytes))}")
    lines.append("")
    lines.append("[3] Hardlinks & Uncovered Space Audit")
    lines.append(f"  Hardlink clusters: {hl.get('shared_inode_clusters', 0)} | Uncovered entries: {len((plan.get('uncovered_audit') or {}).get('entries') or [])}")
    return "\n".join(lines)


def _format_gc_history(ledger: Mapping[str, Any], history_path: Path) -> str:
    """Format a human-readable read-only view of the GC history ledger."""
    lines: list[str] = [f"=== Runtime GC History ({history_path}) ==="]
    daily = ledger.get("daily_timeline") or ledger.get("daily_rollups") or {}
    lines.append("[Daily Summary]")
    if daily:
        for day in sorted(daily.keys())[-14:]:
            row = daily[day]
            runs_n = row.get("runs_total", row.get("run_count", 0))
            freed_b = int(row.get("cumulative_accounted_freed_bytes", row.get("total_accounted_freed_bytes")) or 0)
            refused_n = row.get("runs_refused", row.get("refused_count", 0))
            lines.append(
                f"  - {day}: runs={runs_n} | "
                f"freed={_fmt_bytes(freed_b)} | "
                f"min_free={_fmt_bytes(int(row.get('min_free_bytes') or 0))} | "
                f"refused={refused_n}"
            )
    else:
        lines.append("  (no daily rollups yet)")
    journal = ledger.get("journal") or []
    lines.append("")
    lines.append(f"[Recent Runs (last {min(len(journal), 20)} of {len(journal)})]")
    for entry in journal[-20:]:
        ts = datetime.fromtimestamp(float(entry.get("timestamp_epoch") or 0), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        lines.append(
            f"  - {ts} | mode={entry.get('mode')} | status={entry.get('status')} | "
            f"freed={_fmt_bytes(int(entry.get('accounted_freed_bytes') or 0))}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=None,
                        help="runtime base directory (or set AUTOSLICE_DEFAULT_BASE)")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--preserve-json", type=Path, help="JSON array of explicitly retained paths")
    parser.add_argument("--apply-plan", type=Path, help="apply precisely this user-approved dry-run")
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--report", action="store_true",
                        help="print a human-readable read-only space & candidate summary instead of raw JSON")
    parser.add_argument("--show-history", action="store_true",
                        help="print a human-readable read-only view of the GC history ledger without modifying disk")
    parser.add_argument("--proc", type=Path, default=None,
                        help="live process table for planning; apply always re-reads live activity")
    parser.add_argument("--lease-base", type=Path, help="explicit lease store base (offline comparisons)")
    parser.add_argument("--policy-json", type=Path, help="explicit policy for an offline read-only comparison")
    parser.add_argument("--audit-min-bytes", type=int, default=DEFAULT_AUDIT_MIN_BYTES,
                        help="minimum deduplicated allocated bytes for uncovered space audit entries")
    parser.add_argument("--record-history", action="store_true",
                        help="explicitly authorize persisting this run's timeline observation to state/")
    parser.add_argument("--history-path", type=Path,
                        help="override path for history timeline ledger (default: <base>/state/runtime-gc-history.json)")
    args = parser.parse_args(argv)
    if args.report and args.show_history:
        print("error: --report and --show-history are mutually exclusive", file=sys.stderr)
        return 2
    if (args.report or args.show_history) and (args.apply_plan or args.scheduled):
        print("error: --report/--show-history are read-only and cannot be combined with --apply-plan or --scheduled", file=sys.stderr)
        return 2
    if args.show_history:
        if args.history_path is not None:
            hist_path = args.history_path
        else:
            resolved_base = _resolve_cli_base(args)
            if resolved_base is None:
                print(
                    "missing --base <dir>: pass --base /path/to/autoslice-runtime or --history-path <file> (or set AUTOSLICE_DEFAULT_BASE)",
                    file=sys.stderr,
                )
                return 1
            hist_path = resolved_base / "state" / HISTORY_FILENAME
        if not os.path.lexists(hist_path):
            print(f"暂无 GC 历史记录（账本尚未创建：{hist_path}）；运行带 --record-history 的命令后即可查看。")
            return 0
        if hist_path.is_symlink() or not hist_path.is_file():
            print(f"error: invalid history ledger path: {hist_path}", file=sys.stderr)
            return 1
        try:
            loaded = json.loads(hist_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            print(f"error: corrupt history ledger {hist_path}: {exc}", file=sys.stderr)
            return 1
        if not _is_valid_history_ledger(loaded):
            print(f"error: invalid history ledger schema: {hist_path}", file=sys.stderr)
            return 1
        print(_format_gc_history(loaded, hist_path))
        return 0
    if args.apply_plan:
        if args.policy_json:
            print(
                json.dumps(
                    {
                        "status": "REFUSED",
                        "removed": [],
                        "error": "an offline policy override cannot be combined with --apply-plan",
                        "ledger_status": "SKIPPED_INVALID_PLAN",
                    },
                    ensure_ascii=False,
                )
            )
            return 1
        try:
            if args.apply_plan.is_symlink() or not args.apply_plan.is_file():
                raise FileNotFoundError(f"plan file not found: {args.apply_plan}")
            plan_doc = read_json(args.apply_plan)
            _validate_plan_document(plan_doc)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            print(
                json.dumps(
                    {
                        "status": "REFUSED",
                        "removed": [],
                        "error": str(exc),
                        "ledger_status": "SKIPPED_INVALID_PLAN",
                    },
                    ensure_ascii=False,
                )
            )
            return 1
        try:
            result = apply_plan(plan_doc)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            base_for_df = Path(plan_doc["base"])
            try:
                cur_free = shutil.disk_usage(base_for_df).free
            except OSError:
                cur_free = 0
            result = {
                "status": "REFUSED",
                "removed": [],
                "error": str(exc),
                "free_bytes_before": cur_free,
                "free_bytes_after": cur_free,
                "disk_delta_bytes": 0,
                "estimated_reclaimable_bytes": 0,
                "accounted_freed_bytes": 0,
                "alert_below_10gib": cur_free < 10 * GIB,
            }
        hist_base = Path(plan_doc["base"]).absolute()
        history_path = args.history_path or (hist_base / "state" / HISTORY_FILENAME)
        obs = _observation_from_plan_and_result(
            plan_doc,
            mode="apply_single_plan",
            status=str(result["status"]),
            free_before=int(result.get("free_bytes_before") or 0),
            free_after=int(result["free_bytes_after"]) if "free_bytes_after" in result else None,
            estimated_reclaimable=int(result.get("estimated_reclaimable_bytes") or 0),
            accounted_freed=int(result.get("accounted_freed_bytes") or 0),
            now=time.time(),
        )
        result["ledger_status"] = persist_history_ledger(
            history_path,
            obs,
            sub_deleter_statuses={"core": str(result["status"])},
        )
        print(json.dumps(result, ensure_ascii=False))
        if result.get("alert_below_10gib"):
            print("RUNTIME_GC_LOW_DISK: free space remains below 10 GiB", file=sys.stderr)
        return 0 if result["status"] == "APPLIED" else 1
    base_abs = _resolve_cli_base(args)
    if base_abs is None:
        msg = "missing --base <dir>: pass --base /path/to/autoslice-runtime (or set AUTOSLICE_DEFAULT_BASE)"
        if args.report:
            print(f"REFUSED: {msg}", file=sys.stderr)
        else:
            print(json.dumps({"status": "REFUSED", "reason": "missing_base", "error": msg, "removed": []}, ensure_ascii=False))
        return 1
    lease_base_abs = args.lease_base.absolute() if args.lease_base is not None else None
    proc_arg: Path | None = args.proc.absolute() if args.proc is not None else None
    try:
        if args.audit_min_bytes < 0:
            raise ValueError("--audit-min-bytes must be non-negative")
        policy = read_json(args.policy_json or base_abs / "runtime-gc.json")
        if args.policy_json and (args.scheduled or args.record_history):
            raise ValueError("an offline policy override cannot authorize scheduled apply or history persistence")
        preserve = set(policy.get("preserve", []))
        if args.preserve_json:
            preserve.update(json.loads(args.preserve_json.read_text()))
        home_path = (args.home or Path(policy.get("home") or Path.home())).absolute()
        plan = collect(
            base_abs,
            home=home_path,
            preserve=preserve,
            live=activity(base_abs, proc_arg),
            lease_base=lease_base_abs,
            proc=proc_arg,
            audit_min_bytes=args.audit_min_bytes,
        )
    except (OSError, RuntimeError, ValueError) as exc:  # e.g. unreadable publication registry
        if args.report:
            print(f"=== Runtime GC Report (REFUSED) ===\nBase: {base_abs}\nError: {type(exc).__name__}: {exc}")
        else:
            print(json.dumps({"status": "REFUSED", "removed": [], "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    if args.json:
        args.json.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    scheduled_apply = bool(args.scheduled and policy.get("apply_enabled") is True)
    write_history = bool(
        scheduled_apply
        or args.record_history
        or (args.scheduled and policy.get("history_enabled") is True)
    )
    eff_mount_proc = (
        None
        if (proc_arg is None and sys.platform == "darwin" and _DEFAULT_PROC == Path("/proc"))
        else (_DEFAULT_PROC if proc_arg is None else proc_arg)
    )
    mounts = load_mount_fstypes(eff_mount_proc)
    ext_estimated_alloc = 0
    ext_freed_alloc = 0
    sub_statuses: dict[str, str] = {
        name: str(info.get("status", "UNKNOWN"))
        for name, info in plan["unified_plan"]["sub_deleters"].items()
    }
    if scheduled_apply:
        try:
            result = apply_plan(plan)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            try:
                cur_free = shutil.disk_usage(base_abs).free
            except OSError:
                cur_free = int(plan["free_bytes_before"])
            result = {
                "status": "REFUSED",
                "removed": [],
                "error": str(exc),
                "free_bytes_before": int(plan["free_bytes_before"]),
                "free_bytes_after": cur_free,
                "disk_delta_bytes": cur_free - int(plan["free_bytes_before"]),
                "estimated_reclaimable_bytes": int(plan["hardlink_accounting"]["reclaimable_allocated_bytes"]),
                "accounted_freed_bytes": 0,
                "alert_below_10gib": cur_free < 10 * GIB,
            }
        sub_statuses["core"] = str(result["status"])
        uni_entries = plan["unified_plan"]["entries"]
        est_rev_alloc = int(plan["unified_plan"]["sub_deleters"]["completed_reviews"]["allocated_bytes"])
        est_agy_alloc = int(plan["unified_plan"]["sub_deleters"]["agy_sessions"]["allocated_bytes"])
        est_ver_alloc = int(plan["unified_plan"]["sub_deleters"]["retired_versions"]["allocated_bytes"])
        ext_estimated_alloc = est_rev_alloc + est_agy_alloc + est_ver_alloc

        abort_extensions = result["status"] == "REFUSED" or (
            result["status"] == "PARTIAL" and "evidence leases changed" in str(result.get("error") or "")
        )
        if abort_extensions:
            for ext_name in ("completed_reviews", "agy_sessions", "retired_versions"):
                result[ext_name] = {"status": "SKIPPED_CORE_REFUSED"}
                sub_statuses[ext_name] = "SKIPPED_CORE_REFUSED"
        else:
            apply_mounts = load_mount_fstypes(
                None if (sys.platform == "darwin" and _DEFAULT_PROC == Path("/proc")) else _DEFAULT_PROC
            )
            allowed_rev_paths = {
                _normalize_key_fast(e["path"])
                for e in uni_entries
                if e["sub_deleter"] == "completed_reviews"
            }
            allowed_agy_paths = {
                _normalize_key_fast(e["path"])
                for e in uni_entries
                if e["sub_deleter"] == "agy_sessions"
            }
            allowed_ver_paths = {
                _normalize_key_fast(e["path"])
                for e in uni_entries
                if e["sub_deleter"] == "retired_versions"
            }

            rev_res = recycle_scheduled(
                base_abs,
                plan["pressure"],
                allowed_paths=allowed_rev_paths,
                now=plan["created_at_epoch"],
                mounts=apply_mounts,
            )
            result["completed_reviews"] = rev_res
            sub_statuses["completed_reviews"] = str(rev_res.get("status", "UNKNOWN"))
            ext_freed_alloc += int(rev_res.get("reclaimed_allocated_bytes") or 0)

            agy_res, retired_res, agy_freed = gc_extras.apply_scheduled_extras_accounted(
                base_abs,
                home_path,
                plan["pressure"],
                apply=True,
                allowed_agy_paths=allowed_agy_paths,
                allowed_version_paths=allowed_ver_paths,
                now=plan["created_at_epoch"],
                mounts=apply_mounts,
            )
            result["agy_sessions"] = agy_res
            sub_statuses["agy_sessions"] = str(agy_res.get("status", "UNKNOWN"))
            ext_freed_alloc += agy_freed
            if retired_res is not None:
                result["retired_versions"] = retired_res
                sub_statuses["retired_versions"] = str(retired_res.get("status", "UNKNOWN"))
                eff_gc_root = gc_extras._effective_gc_root(base_abs)
                ver_alias_pairs, ver_canonical_map, _ = _build_root_alias_context([base_abs, eff_gc_root])
                removed_ver_raw: list[str] = [
                    str(base_abs / "versions" / name)
                    for name in retired_res.get("removed", ())
                ]
                if eff_gc_root is not None:
                    removed_ver_raw.extend(
                        str(eff_gc_root / name)
                        for name in retired_res.get("gc_removed", ())
                    )
                removed_ver_paths = _expand_path_aliases(removed_ver_raw, ver_alias_pairs, ver_canonical_map)
                for e in uni_entries:
                    if (
                        e["sub_deleter"] == "retired_versions"
                        and _normalize_key_fast(e["path"]) in removed_ver_paths
                    ):
                        ext_freed_alloc += int(e["allocated_bytes"])

        core_est = int(result.get("estimated_reclaimable_bytes") or 0)
        core_freed = int(result.get("accounted_freed_bytes") or 0)
        total_est = core_est + ext_estimated_alloc
        total_freed = 0 if result["status"] == "REFUSED" else min(total_est, core_freed + ext_freed_alloc)
        result["estimated_reclaimable_bytes"] = total_est
        result["accounted_freed_bytes"] = total_freed

        final_free = shutil.disk_usage(base_abs).free
        result["free_bytes_after"] = final_free
        result["disk_delta_bytes"] = final_free - int(result.get("free_bytes_before", plan["free_bytes_before"]))
        result["alert_below_10gib"] = final_free < 10 * GIB
    else:
        result = {
            "status": "DRY_RUN",
            "target_files": len(plan["targets"]),
            "explicit_preserve_paths": len(plan["preserve"]),
            **{
                key: plan[key]
                for key in (
                    "schema_version",
                    "base",
                    "home",
                    "created_at_epoch",
                    "free_bytes_before",
                    "pressure",
                    "summary",
                    "summary_by_lifecycle",
                    "bucket_total_allocated_bytes",
                    "code_source_allocated_bytes",
                    "retained_logical_bytes",
                    "retained_nonmedia_logical_bytes",
                    "retained_allocated_bytes",
                    "hardlink_accounting",
                    "unified_plan",
                    "uncovered_audit",
                    "item_failures",
                    "preserve_classification",
                )
            },
        }
        if args.scheduled:
            result["agy_sessions"], retired = gc_extras.apply_scheduled_extras(
                base_abs, home_path, plan["pressure"], proc=proc_arg, apply=False, now=plan["created_at_epoch"], mounts=mounts
            )
            if retired is not None:
                result["retired_versions"] = retired

    if write_history:
        history_path = args.history_path or (base_abs / "state" / HISTORY_FILENAME)
        if scheduled_apply:
            obs = _observation_from_plan_and_result(
                plan,
                mode="apply_scheduled",
                status=str(result["status"]),
                free_before=int(result.get("free_bytes_before", plan["free_bytes_before"])),
                free_after=int(result["free_bytes_after"]),
                estimated_reclaimable=int(result.get("estimated_reclaimable_bytes") or 0),
                accounted_freed=int(result.get("accounted_freed_bytes") or 0),
                now=time.time(),
            )
        else:
            est_total = int(plan["hardlink_accounting"]["reclaimable_allocated_bytes"]) + sum(
                int(plan["unified_plan"]["sub_deleters"][k]["allocated_bytes"])
                for k in ("completed_reviews", "agy_sessions", "retired_versions")
            )
            obs = _observation_from_plan_and_result(
                plan,
                mode="persist_history_only",
                status="DRY_RUN",
                free_before=int(plan["free_bytes_before"]),
                free_after=None,
                estimated_reclaimable=est_total,
                accounted_freed=0,
                now=float(plan["created_at_epoch"]),
            )
        result["ledger_status"] = persist_history_ledger(
            history_path, obs, sub_deleter_statuses=sub_statuses
        )
    else:
        result["ledger_status"] = "SKIPPED_READONLY"

    if args.report:
        print(_format_gc_report(plan, result))
    else:
        print(json.dumps(result, ensure_ascii=False))
    if result.get("alert_below_10gib"):
        print("RUNTIME_GC_LOW_DISK: free space remains below 10 GiB", file=sys.stderr)
    return 0 if result["status"] in {"DRY_RUN", "APPLIED"} else 1


