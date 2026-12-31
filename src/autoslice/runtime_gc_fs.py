"""Shared single-device, O_NOFOLLOW, non-FUSE filesystem scanning helpers for runtime GC."""

from __future__ import annotations

from collections.abc import Sequence, Set as AbstractSet
from dataclasses import dataclass
import os
from pathlib import Path
import posixpath
import re
import stat
import subprocess
import sys

from src.autoslice.runtime_gc_core import _normalize_key_fast

_FUSE_PREFIXES = (
    "fuse.",
    "fuseblk",
    "fusefs",
    "macfuse",
    "osxfuse",
    "rclone",
    "clouddrive",
    "nfs",
    "cifs",
    "smb",
    "smbfs",
    "afpfs",
    "webdav",
    "cddafs",
    "sshfs",
    "9p",
    "autofs",
    "ftp",
)
_OCTAL_ESCAPE_RE = re.compile(r"\\([0-7]{3})")
_DARWIN_MOUNT_RE = re.compile(r"^(?P<src>.+?) on (?P<mp>/.*) \((?P<fstype>[^,)]+)")


def _is_under_or_equal_norm(child_norm: str, root_norm: str) -> bool:
    """Fast segment-boundary containment for canonical normalized path keys."""
    if child_norm == root_norm:
        return True
    if root_norm == "/":
        return child_norm.startswith("/")
    return child_norm.startswith(root_norm + "/")


def _unescape_mount_path(raw: str) -> str:
    return _OCTAL_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 8)), raw)


def _mount_depth(norm_path: str) -> tuple[int, int]:
    if norm_path == "/":
        return (0, 1)
    return (len(norm_path.strip("/").split("/")), len(norm_path))


def _read_proc_mounts_text(proc: Path) -> str | None:
    """Read ``proc/mounts`` safely, allowing procfs-internal symlinks such as Linux ``/proc/mounts -> self/mounts``."""
    mounts_file = proc / "mounts"
    try:
        if not os.path.lexists(mounts_file):
            return None
        if mounts_file.is_symlink():
            proc_res = proc.resolve(strict=True)
            target_res = mounts_file.resolve(strict=True)
            if not (target_res == proc_res or proc_res in target_res.parents):
                return None
            if not target_res.is_file():
                return None
            return target_res.read_text(encoding="utf-8", errors="replace")
        if not mounts_file.is_file():
            return None
        return mounts_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _load_darwin_mount_fstypes() -> tuple[tuple[str, str], ...] | None:
    """Read macOS mount table via `/sbin/mount` (getfsstat snapshot, zero VFS stat on mounts)."""
    try:
        proc = subprocess.run(
            ["/sbin/mount"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    by_mount: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        m = _DARWIN_MOUNT_RE.match(line)
        if not m:
            continue
        mnt = _normalize_key_fast(m.group("mp"))
        fstype = m.group("fstype").strip().lower()
        if mnt and fstype:
            by_mount[mnt] = fstype
    parsed = sorted(by_mount.items(), key=lambda item: _mount_depth(item[0]), reverse=True)
    return tuple(parsed)


def try_load_mount_fstypes(proc: Path | None = None) -> tuple[tuple[str, str], ...] | None:
    """Load active ``(normalized_mount_point, fstype_lower)`` deepest-first from ``proc/mounts`` or Darwin ``/sbin/mount``.

    Returns ``None`` if ``proc/mounts`` is absent, unreadable, or escapes ``proc``.
    Stacked mounts at the same mount point follow Linux VFS semantics: the last entry wins.
    """
    if proc is None:
        if sys.platform == "darwin":
            return _load_darwin_mount_fstypes()
        proc = Path("/proc")
    text = _read_proc_mounts_text(proc)
    if text is None:
        return None
    by_mount: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        mnt = _normalize_key_fast(_unescape_mount_path(parts[1]))
        fstype = parts[2].strip().lower()
        if mnt and fstype:
            by_mount[mnt] = fstype
    parsed = sorted(by_mount.items(), key=lambda item: _mount_depth(item[0]), reverse=True)
    return tuple(parsed)


def load_mount_fstypes(proc: Path | None = None) -> tuple[tuple[str, str], ...]:
    """Load active ``(normalized_mount_point, fstype_lower)`` sorted deepest-first from ``proc/mounts`` or Darwin ``/sbin/mount``."""
    loaded = try_load_mount_fstypes(proc)
    return () if loaded is None else loaded


def _is_fuse_fstype(fstype: str) -> bool:
    return "fuse" in fstype or fstype.startswith(_FUSE_PREFIXES)


def is_fuse_or_remote_mount(path_str: str, mounts: Sequence[tuple[str, str]]) -> bool:
    """Return True if the deepest active mount covering ``path_str`` is FUSE or a remote/network mount."""
    if not mounts:
        return False
    norm = _normalize_key_fast(path_str)
    best_depth: tuple[int, int] | None = None
    best_fstype: str | None = None
    for mnt_path, fstype in mounts:
        m_norm = _normalize_key_fast(mnt_path)
        if _is_under_or_equal_norm(norm, m_norm):
            depth = _mount_depth(m_norm)
            if best_depth is None or depth > best_depth:
                best_depth = depth
                best_fstype = fstype
    return False if best_fstype is None else _is_fuse_fstype(best_fstype)


def _has_dotdot_segment(norm_path: str) -> bool:
    return norm_path == ".." or "/.." in norm_path or norm_path.startswith("../")


def _collapse_abs_lexical(abs_path_str: str) -> str | None:
    """Pure lexical ``.``/``..`` collapse for absolute paths without consulting CWD or symlinks."""
    norm = _normalize_key_fast(abs_path_str)
    if not norm.startswith("/"):
        return None
    collapsed = posixpath.normpath(norm)
    if collapsed.startswith("//"):
        collapsed = "/" + collapsed.lstrip("/")
    return _normalize_key_fast(collapsed)


def _path_targets_resolved_dir(path: Path | str, p_abs: Path) -> bool:
    """True when POSIX ``lstat`` / VFS lookup MUST resolve the leaf component itself.

    In POSIX/Linux VFS, ``.`` and ``..`` (and any non-root path ending in ``/``, ``/.``,
    or ``/..``) are never leaf symlinks: ``lstat`` resolves through ``..`` across mount
    boundaries and follows a symlink preceding a trailing slash.
    """
    if p_abs.name in ("", ".", ".."):
        return True
    raw = os.fspath(path).replace("\\", "/")
    if raw in (".", ".."):
        return True
    if raw.strip("/") != "" and (raw.endswith("/") or raw.endswith("/.") or raw.endswith("/..")):
        return True
    return False


def _fuse_path_variants(path: Path | str, *, follow_leaf_symlink: bool = False) -> tuple[str, ...]:
    """Return canonical, ``..``-free path variants for FUSE mount matching.

    Never retains unresolved ``..`` segments (which would falsely match deeper stacked mounts)
    and never follows a real leaf symlink unless ``follow_leaf_symlink=True`` or POSIX VFS
    itself resolves the leaf (e.g. ``.``, ``..``, or trailing slash).
    """
    p = Path(path)
    variants: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        norm = _normalize_key_fast(raw)
        if norm and not _has_dotdot_segment(norm) and norm not in seen:
            seen.add(norm)
            variants.append(norm)

    raw_norm = _normalize_key_fast(str(p))
    try:
        p_abs = p.absolute()
    except OSError:
        if not _has_dotdot_segment(raw_norm) and raw_norm != ".":
            _add(raw_norm)
        return tuple(variants)

    leaf_resolves = follow_leaf_symlink or _path_targets_resolved_dir(path, p_abs)
    abs_str = str(p_abs)
    abs_has_dotdot = _has_dotdot_segment(_normalize_key_fast(abs_str))

    if leaf_resolves:
        resolved_str: str | None = None
        try:
            resolved_str = str(p_abs.resolve())
            _add(resolved_str)
        except OSError:
            resolved_str = None
        collapsed = _collapse_abs_lexical(abs_str)
        if collapsed is not None:
            if resolved_str is None:
                _add(collapsed)
            elif not abs_has_dotdot:
                _add(collapsed)
            else:
                try:
                    if _normalize_key_fast(str(Path(collapsed).resolve())) == _normalize_key_fast(resolved_str):
                        _add(collapsed)
                except OSError:
                    pass
    else:
        parent_res_str: str | None = None
        if p_abs.name:
            try:
                parent_res = p_abs.parent.resolve()
                parent_res_str = str(parent_res)
                _add(str(parent_res / p_abs.name))
            except OSError:
                parent_res_str = None
        collapsed = _collapse_abs_lexical(abs_str)
        if collapsed is not None:
            if not abs_has_dotdot:
                _add(collapsed)
            elif parent_res_str is None:
                _add(collapsed)
            else:
                try:
                    col_parent_res = str(Path(collapsed).parent.resolve())
                    if _normalize_key_fast(col_parent_res) == _normalize_key_fast(parent_res_str):
                        _add(collapsed)
                except OSError:
                    pass

    if not variants and not _has_dotdot_segment(raw_norm):
        _add(raw_norm)
    return tuple(variants)


@dataclass(frozen=True)
class SubtreeMountGuard:
    """Precomputed root-level mount context eliminating per-file ``/proc/mounts`` matching."""

    root_is_fuse: bool
    has_nested_fuse: bool
    nested_variant_mounts: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()

    def child_is_fuse(self, rel_path: str) -> bool:
        """True iff a descendant at lexical ``rel_path`` under the guarded non-symlink root lies on FUSE."""
        if self.root_is_fuse:
            return True
        if not self.has_nested_fuse:
            return False
        has_dotdot = ".." in rel_path
        for base_v, sub_mounts in self.nested_variant_mounts:
            if base_v == "/":
                joined = "/" + rel_path
            elif base_v == ".":
                joined = rel_path
            else:
                joined = base_v + "/" + rel_path
            if has_dotdot and joined.startswith("/"):
                cand = _collapse_abs_lexical(joined) or _normalize_key_fast(joined)
            else:
                cand = _normalize_key_fast(joined)
            for m_norm, fstype in sub_mounts:
                if _is_under_or_equal_norm(cand, m_norm):
                    if _is_fuse_fstype(fstype):
                        return True
                    break
        return False


def prepare_subtree_mount_guard(
    root: Path | str,
    mounts: Sequence[tuple[str, str]],
    *,
    follow_leaf_symlink: bool = False,
) -> SubtreeMountGuard:
    """Evaluate root FUSE status and pre-filter any nested FUSE submounts strictly under ``root`` once."""
    if not mounts:
        return SubtreeMountGuard(root_is_fuse=False, has_nested_fuse=False)

    variants = _fuse_path_variants(root, follow_leaf_symlink=follow_leaf_symlink)
    dedup_mounts_raw: list[tuple[str, str]] = []
    seen_mnts: set[str] = set()
    for mnt_path, fstype in mounts:
        m_norm = _normalize_key_fast(mnt_path)
        if m_norm in seen_mnts:
            continue
        seen_mnts.add(m_norm)
        dedup_mounts_raw.append((m_norm, fstype))
    dedup_mounts = sorted(dedup_mounts_raw, key=lambda item: _mount_depth(item[0]), reverse=True)

    for v in variants:
        for m_norm, fstype in dedup_mounts:
            if _is_under_or_equal_norm(v, m_norm):
                if _is_fuse_fstype(fstype):
                    return SubtreeMountGuard(root_is_fuse=True, has_nested_fuse=True)
                break

    nested_variants: list[tuple[str, tuple[tuple[str, str], ...]]] = []
    for v in variants:
        sub_mounts: list[tuple[str, str]] = []
        has_fuse_sub = False
        for m_norm, fstype in dedup_mounts:
            if m_norm == v:
                if _is_fuse_fstype(fstype):
                    return SubtreeMountGuard(root_is_fuse=True, has_nested_fuse=True)
                continue
            if _is_under_or_equal_norm(m_norm, v):
                sub_mounts.append((m_norm, fstype))
                if _is_fuse_fstype(fstype):
                    has_fuse_sub = True
        if has_fuse_sub:
            nested_variants.append((v, tuple(sub_mounts)))

    return SubtreeMountGuard(
        root_is_fuse=False,
        has_nested_fuse=bool(nested_variants),
        nested_variant_mounts=tuple(nested_variants),
    )


def path_is_fuse_or_remote(
    path: Path | str,
    mounts: Sequence[tuple[str, str]],
    *,
    follow_leaf_symlink: bool = False,
) -> bool:
    """True iff ``path`` (or its parent-volume resolved path) lies on a FUSE/remote mount."""
    if not mounts:
        return False
    return any(
        is_fuse_or_remote_mount(variant, mounts)
        for variant in _fuse_path_variants(path, follow_leaf_symlink=follow_leaf_symlink)
    )


def has_fuse_or_remote_mount(
    root: Path | str,
    mounts: Sequence[tuple[str, str]],
    *,
    follow_leaf_symlink: bool = False,
) -> bool:
    """True iff ``root`` lies on a FUSE/remote mount OR contains any nested active FUSE/remote mount point."""
    if not mounts:
        return False
    guard = prepare_subtree_mount_guard(root, mounts, follow_leaf_symlink=follow_leaf_symlink)
    return guard.root_is_fuse or guard.has_nested_fuse


@dataclass(frozen=True)
class SubtreeStats:
    allocated_bytes: int
    logical_bytes: int
    latest_mtime: float
    has_symlink: bool
    inode_bytes: dict[tuple[int, int], int]
    has_fuse_mount: bool = False
    has_cross_dev: bool = False
    single_link_allocated_bytes: int = 0


def scan_subtree_single_dev(
    root: Path,
    *,
    mounts: Sequence[tuple[str, str]] = (),
    reject_symlinks: bool = False,
    collect_entries: bool = True,
    track_single_link_inodes: bool = True,
    tracked_inodes: AbstractSet[tuple[int, int]] = frozenset(),
) -> tuple[SubtreeStats, list[tuple[Path, os.stat_result]]]:
    """Traverse ``root`` strictly within one ``st_dev``, without following symlinks or entering FUSE mounts."""
    r_info = root.lstat()
    if stat.S_ISLNK(r_info.st_mode):
        return (
            SubtreeStats(
                allocated_bytes=0,
                logical_bytes=0,
                latest_mtime=r_info.st_mtime,
                has_symlink=True,
                inode_bytes={},
            ),
            [(root, r_info)] if collect_entries else [],
        )
    guard = prepare_subtree_mount_guard(root, mounts)
    if guard.root_is_fuse:
        return (
            SubtreeStats(
                allocated_bytes=0,
                logical_bytes=0,
                latest_mtime=0.0,
                has_symlink=False,
                inode_bytes={},
                has_fuse_mount=True,
            ),
            [],
        )

    anchor_dev = r_info.st_dev
    r_blk = r_info.st_blocks * 512
    r_ikey = (r_info.st_dev, r_info.st_ino)
    has_tracked = bool(tracked_inodes)
    if not track_single_link_inodes and r_info.st_nlink == 1 and (not has_tracked or r_ikey not in tracked_inodes):
        single_link_alloc = r_blk
        inode_bytes: dict[tuple[int, int], int] = {}
    else:
        single_link_alloc = 0
        inode_bytes = {r_ikey: r_blk}
    logical = r_info.st_size if stat.S_ISREG(r_info.st_mode) else 0
    latest = r_info.st_mtime
    has_symlink = False
    has_fuse_mount = guard.has_nested_fuse
    has_cross_dev = False
    entries: list[tuple[Path, os.stat_result]] = [(root, r_info)] if collect_entries else []

    if not stat.S_ISDIR(r_info.st_mode):
        return (
            SubtreeStats(
                allocated_bytes=single_link_alloc + sum(inode_bytes.values()),
                logical_bytes=logical,
                latest_mtime=latest,
                has_symlink=False,
                inode_bytes=inode_bytes,
                has_fuse_mount=has_fuse_mount,
                has_cross_dev=False,
                single_link_allocated_bytes=single_link_alloc,
            ),
            entries,
        )

    check_nested = guard.has_nested_fuse
    stack: list[tuple[str, Path | None, str]] = [
        (os.fspath(root), root if collect_entries else None, "")
    ]
    while stack:
        cur_str, cur_path, rel_dir = stack.pop()
        with os.scandir(cur_str) as it:
            for entry in it:
                c_info = entry.stat(follow_symlinks=False)
                if c_info.st_dev != anchor_dev:
                    has_cross_dev = True
                    continue
                if check_nested:
                    rel_child = entry.name if not rel_dir else f"{rel_dir}/{entry.name}"
                    if guard.child_is_fuse(rel_child):
                        has_fuse_mount = True
                        continue
                else:
                    rel_child = ""
                c_mode = c_info.st_mode
                if stat.S_ISLNK(c_mode):
                    has_symlink = True
                    if collect_entries and cur_path is not None:
                        entries.append((cur_path / entry.name, c_info))
                    if reject_symlinks:
                        return (
                            SubtreeStats(
                                allocated_bytes=0,
                                logical_bytes=0,
                                latest_mtime=0.0,
                                has_symlink=True,
                                inode_bytes={},
                                has_fuse_mount=has_fuse_mount,
                                has_cross_dev=has_cross_dev,
                                single_link_allocated_bytes=0,
                            ),
                            entries,
                        )
                    continue
                child_path = (cur_path / entry.name) if (collect_entries and cur_path is not None) else None
                if child_path is not None:
                    entries.append((child_path, c_info))
                if c_info.st_mtime > latest:
                    latest = c_info.st_mtime
                blk = c_info.st_blocks * 512
                c_ikey = (c_info.st_dev, c_info.st_ino)
                if (
                    not track_single_link_inodes
                    and c_info.st_nlink == 1
                    and c_ikey not in inode_bytes
                    and (not has_tracked or c_ikey not in tracked_inodes)
                ):
                    single_link_alloc += blk
                else:
                    prev_blk = inode_bytes.get(c_ikey)
                    inode_bytes[c_ikey] = blk if prev_blk is None else min(prev_blk, blk)
                if stat.S_ISDIR(c_mode):
                    stack.append((entry.path, child_path, rel_child))
                elif stat.S_ISREG(c_mode):
                    logical += c_info.st_size

    return (
        SubtreeStats(
            allocated_bytes=single_link_alloc + sum(inode_bytes.values()),
            logical_bytes=logical,
            latest_mtime=latest,
            has_symlink=has_symlink,
            inode_bytes=inode_bytes,
            has_fuse_mount=has_fuse_mount,
            has_cross_dev=has_cross_dev,
            single_link_allocated_bytes=single_link_alloc,
        ),
        entries,
    )
