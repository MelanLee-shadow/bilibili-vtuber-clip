"""Lifecycle of the completed-review answer cache (``cache/completed-reviews``).

Every member of the cache is an answer (a 64-hex directory) or a record that
depends on one: the dispatch ledger, the requested-model receipt, the
observation scope and the routing selection each name an answer by its
response digest (the ledger also by its logical request). A member is
therefore never reclaimed alone. Members that share a digest form one unit; a
unit is reclaimable when nothing in it was written or read for the idle window
(``idle_retention``), dependents first and the answers last, so a crash leaves
a dependent-free answer rather than a dependent whose answer is gone (that
state turns a repeated question into a hard refusal instead of a hit).

A read refreshes the clock (``mark_used``). The window is not derived from a
clip's state because no member records which clip asked it. Anything this
module does not recognise, or cannot prove complete, is kept and reported.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence, Set as AbstractSet
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from .idle_retention import idle_retention_seconds
from .review_evidence_store import evidence_store_root, expand
from .runtime_gc_core import _normalize_key_fast
from .runtime_gc_fs import (
    path_is_fuse_or_remote,
    prepare_subtree_mount_guard,
    scan_subtree_single_dev,
)

Token = tuple[str, str]
LOCKS = 'dispatch-locks'
READ_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)


def mark_used(*paths: Path) -> None:
    """Refresh the idle clock of an entry that just answered a question.

    A cache root the reader does not own (a read-only replay) cannot be
    refreshed; the answer is still valid, and the entry then ages as if unread.
    """
    for path in paths:
        try:
            os.utime(path)
        except OSError:
            pass


def _is_key(name: str) -> bool:
    return len(name) == 64 and not set(name) - set('0123456789abcdef')


@dataclass
class Node:
    path: Path
    tokens: set[Token] = field(default_factory=set)
    dependent: bool = True
    locks: list[Path] = field(default_factory=list)
    keep: str | None = None


def _records(directory: Path) -> list[dict]:
    """Records of one answer directory, read the way the checkpoint reads them."""
    paths = sorted([*directory.glob('*.json'), *directory.glob('.*.tmp')])
    if not paths:
        raise ValueError('no record')
    return [expand(json.loads(path.read_bytes()), store_root=evidence_store_root(directory), _shared=True)
            for path in paths]


def _logical_request(binding) -> list[Token]:
    inputs = binding.get('inputs')
    key = inputs.get('logical_request') if isinstance(inputs, dict) else None
    return [('req', key)] if isinstance(key, str) else []


def _answer(root: Path, path: Path) -> Node:
    node = Node(path, dependent=False, locks=[root / LOCKS / (path.name + '.lock')])
    for record in _records(path):
        node.tokens |= {('sha', record['response_sha256']), *_logical_request(record['binding'])}
    return node


def _container(root: Path, path: Path, tokens: Iterable[Token] = ()) -> Node:
    """A receipt or observation scope: its own record plus the answers inside."""
    node = Node(path, set(tokens))
    for child in sorted(path.iterdir()):
        if child.is_symlink():
            node.keep = f'symlink {child.name}'
        elif _is_key(child.name) and child.is_dir():
            inner = _answer(root, child)
            node.tokens |= inner.tokens
        elif child.name not in {'response.json', 'evidence-store', LOCKS}:
            node.keep = f'unrecognized {child.name}'
    return node


def _receipt(root: Path, path: Path) -> Node:
    record = expand(json.loads((path / 'response.json').read_bytes()),
                    store_root=evidence_store_root(path), _shared=True)
    node = _container(root, path, [('sha', record['response_sha256']), *_logical_request(record['requested_binding'])])
    node.locks = [root / LOCKS / (path.name + '.lock')]
    return node


def _observation(root: Path, path: Path) -> Node:
    return _container(root, path, [('id', path.name)])


def _ledger(root: Path, path: Path) -> Node:
    node = Node(path, {('req', path.name.removeprefix('text-'))}, locks=[path / 'lock'])
    if not (path / 'state').is_file():
        if {child.name for child in path.iterdir()} - {'lock'}:
            node.keep = 'ledger directory without state'
        return node
    events = json.loads((path / 'state').read_text())['events']
    node.tokens |= {('id', e['input_identity']) for e in events}
    node.tokens |= {('sha', e['completion_sha256']) for e in events if e['status'] == 'COMPLETED'}
    settled = {(e['attempt'], e['input_identity']) for e in events if e['status'] != 'STARTED'}
    if (not any(e['status'] == 'COMPLETED' for e in events)
            or any(e['status'] == 'STARTED' and (e['attempt'], e['input_identity']) not in settled for e in events)):
        node.keep = 'ledger without a completed answer, or with an attempt still open'
    return node


def _routing(root: Path, path: Path) -> Node:
    winner = json.loads((path / 'winner.json').read_text())
    node = Node(path, {('sha', winner['raw_sha256'])})
    if winner['status'] != 'REPLIED':
        node.keep = 'routed attempt without a reply'
    return node


# top-level name -> how its children are read. Telemetry files are kept silently.
FAMILIES: dict[str, Callable[[Path, Path], Node]] = {
    '.dispatch-claims': _ledger,
    'dispatch-observations': _observation,
    'requested-model-responses': _receipt,
    'finding-closure-routing': _routing,
}
TELEMETRY = frozenset({'time-spans.jsonl'})


def _read(builder: Callable[[Path, Path], Node], root: Path, path: Path) -> Node:
    if path.is_symlink() or not path.is_dir():
        return Node(path, keep='not a directory')
    try:
        return builder(root, path)
    except READ_ERRORS as exc:
        return Node(path, keep=f'unreadable ({type(exc).__name__})')


def members(root: Path) -> tuple[list[Node], list[Path]]:
    nodes, unknown = [], []
    for entry in sorted(root.iterdir()):
        if _is_key(entry.name):
            nodes.append(_read(_answer, root, entry))
        elif entry.name in FAMILIES and entry.is_dir() and not entry.is_symlink():
            nodes += [_read(FAMILIES[entry.name], root, child) for child in sorted(entry.iterdir())
                      if child.name not in TELEMETRY]
        elif entry.name != LOCKS:
            unknown.append(entry)
    return nodes, unknown


def _units(nodes: list[Node]) -> list[list[Node]]:
    parent = list(range(len(nodes)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[Token, int] = {}
    for i, node in enumerate(nodes):
        for token in node.tokens:
            parent[find(i)] = find(seen.setdefault(token, i))
    units = defaultdict(list)
    for i, node in enumerate(nodes):
        units[find(i)].append(node)
    return list(units.values())


def _clock(unit: list[Node], *, mounts: Sequence[tuple[str, str]] = ()) -> float:
    return max(
        scan_subtree_single_dev(
            node.path, mounts=mounts, collect_entries=False, track_single_link_inodes=False
        )[0].latest_mtime
        for node in unit
    )


def _is_lock_free_readonly(path: Path) -> bool:
    """Non-creating, read-only probe of whether an existing lock file is currently unlocked."""
    if not os.path.lexists(path):
        return True
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    except OSError:
        return False
    finally:
        os.close(fd)


def _flock(path: Path, held: ExitStack) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return True
    held.callback(os.close, fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unit_stats(
    unit: list[Node],
    *,
    mounts: Sequence[tuple[str, str]] = (),
    track_single_link_inodes: bool = False,
    tracked_inodes: AbstractSet[tuple[int, int]] = frozenset(),
) -> tuple[float, int, int, dict[tuple[int, int], int], int, dict[Path, tuple[int, int]], bool]:
    latest = 0.0
    logical_total = 0
    single_link_total = 0
    inodes: dict[tuple[int, int], int] = {}
    per_node: dict[Path, tuple[int, int]] = {}
    unsafe_mount = False
    running_tracked = set(tracked_inodes)
    for node in unit:
        st, _entries = scan_subtree_single_dev(
            node.path,
            mounts=mounts,
            collect_entries=False,
            track_single_link_inodes=track_single_link_inodes,
            tracked_inodes=running_tracked,
        )
        if st.has_fuse_mount or st.has_cross_dev:
            unsafe_mount = True
        latest = max(latest, st.latest_mtime)
        logical_total += st.logical_bytes
        single_link_total += st.single_link_allocated_bytes
        per_node[node.path] = (st.allocated_bytes, st.logical_bytes)
        for ikey, blk in st.inode_bytes.items():
            prev = inodes.get(ikey)
            inodes[ikey] = blk if prev is None else min(prev, blk)
            running_tracked.add(ikey)
    return latest, single_link_total + sum(inodes.values()), logical_total, inodes, single_link_total, per_node, unsafe_mount


def plan_completed_reviews(
    root: Path,
    *,
    idle_seconds: float,
    now: float | None = None,
    mounts: Sequence[tuple[str, str]] = (),
    track_single_link_inodes: bool = False,
    tracked_inodes: AbstractSet[tuple[int, int]] = frozenset(),
) -> dict:
    """Pure read-only declarative plan for ``cache/completed-reviews`` (zero lock creation, zero deletions)."""
    root = Path(root)
    empty = {
        'status': 'ABSENT',
        'candidates': [],
        'claimed_roots': [],
        'claimed_files': [],
        'retained_inodes': {},
        'retained_single_link_bytes': {},
        'total_allocated_bytes': 0,
        'unrecognized': [],
    }
    if not os.path.lexists(root):
        return empty
    if root.is_symlink() or not root.is_dir() or path_is_fuse_or_remote(root, mounts):
        return {**empty, 'status': 'REFUSED', 'error': f'invalid completed-review root: {root}'}

    ts = time.time() if now is None else now
    nodes, unknown = members(root)
    claimed_roots: list[str] = [str(node.path) for node in nodes]
    locks_dir = root / LOCKS
    claimed_files: list[str] = []
    total_inodes: dict[tuple[int, int], int] = {}
    total_single_link = 0

    def _merge_total(inodes_map: dict[tuple[int, int], int], sl_alloc: int = 0) -> None:
        nonlocal total_single_link
        total_single_link += sl_alloc
        for ikey, blk in inodes_map.items():
            prev = total_inodes.get(ikey)
            total_inodes[ikey] = blk if prev is None else min(prev, blk)

    # Claim only regular ``*.lock`` files under ``dispatch-locks``; never over-claim
    # the entire container so stray non-lock files remain visible to uncovered-space audit.
    running_tracked = set(tracked_inodes)
    if locks_dir.is_dir() and not locks_dir.is_symlink():
        try:
            for entry in sorted(locks_dir.iterdir()):
                if entry.name.endswith('.lock') and not entry.is_symlink():
                    try:
                        lk_st = entry.lstat()
                        if stat.S_ISREG(lk_st.st_mode):
                            claimed_files.append(str(entry))
                            lk_ikey = (lk_st.st_dev, lk_st.st_ino)
                            if (
                                not track_single_link_inodes
                                and lk_st.st_nlink == 1
                                and lk_ikey not in running_tracked
                            ):
                                _merge_total({}, lk_st.st_blocks * 512)
                            else:
                                _merge_total({lk_ikey: lk_st.st_blocks * 512})
                                running_tracked.add(lk_ikey)
                    except OSError:
                        continue
        except OSError:
            pass
    for family in FAMILIES:
        fdir = root / family
        if fdir.is_dir() and not fdir.is_symlink():
            for telemetry in TELEMETRY:
                tpath = fdir / telemetry
                if os.path.lexists(tpath) and not tpath.is_symlink():
                    claimed_files.append(str(tpath))
                    try:
                        t_st = tpath.lstat()
                        if stat.S_ISREG(t_st.st_mode):
                            t_ikey = (t_st.st_dev, t_st.st_ino)
                            if (
                                not track_single_link_inodes
                                and t_st.st_nlink == 1
                                and t_ikey not in running_tracked
                            ):
                                _merge_total({}, t_st.st_blocks * 512)
                            else:
                                _merge_total({t_ikey: t_st.st_blocks * 512})
                                running_tracked.add(t_ikey)
                    except OSError:
                        pass

    candidates: list[dict] = []
    retained_inodes: dict[str, dict[tuple[int, int], int]] = {}
    retained_single_link: dict[str, int] = {}

    def _record_retained(reason: str, inodes_map: dict[tuple[int, int], int], sl_alloc: int = 0) -> None:
        if sl_alloc > 0:
            retained_single_link[reason] = retained_single_link.get(reason, 0) + sl_alloc
        if inodes_map:
            bucket = retained_inodes.setdefault(reason, {})
            for ikey, blk in inodes_map.items():
                prev = bucket.get(ikey)
                bucket[ikey] = blk if prev is None else min(prev, blk)

    for unit in _units(nodes):
        try:
            unit_clock, _alloc_total, _log_total, inodes_map, sl_alloc, per_node, unsafe_mount = _unit_stats(
                unit,
                mounts=mounts,
                track_single_link_inodes=track_single_link_inodes,
                tracked_inodes=running_tracked,
            )
        except OSError:
            continue
        if inodes_map:
            running_tracked.update(inodes_map)
        _merge_total(inodes_map, sl_alloc)
        if unsafe_mount:
            continue
        if any(node.keep for node in unit):
            _record_retained('review-incomplete-or-corrupt', inodes_map, sl_alloc)
            continue
        if ts - unit_clock < idle_seconds:
            _record_retained('retention', inodes_map, sl_alloc)
            continue
        if not all(_is_lock_free_readonly(lock) for node in unit for lock in node.locks):
            _record_retained('process-or-lock', inodes_map, sl_alloc)
            continue
        unit_key = min(str(n.path.relative_to(root)) for n in unit)
        unit_id = f'completed_reviews:{unit_key}'
        ordered_nodes = sorted(unit, key=lambda n: (not n.dependent, str(n.path)))
        for node in ordered_nodes:
            alloc_b, log_b = per_node[node.path]
            candidates.append({
                'item_id': f'completed_reviews:{node.path}',
                'sub_deleter': 'completed_reviews',
                'category': 'completed-reviews',
                'priority_rank': 20,
                'action_kind': 'rmtree_dir',
                'unit_id': unit_id,
                'order_rank': 0 if node.dependent else 1,
                'target_path': str(node.path),
                'cover_roots': (str(node.path),),
                'guards': frozenset({'review_flock_and_order'}),
                'logical_bytes': log_b,
                'allocated_bytes': alloc_b,
                'group': str(root),
                'reason': 'completed-review-dependent' if node.dependent else 'completed-review-answer',
            })
        seen_locks: set[Path] = set()
        for node in ordered_nodes:
            for lock in node.locks:
                if lock.parent != locks_dir or lock in seen_locks:
                    continue
                seen_locks.add(lock)
                try:
                    lk_info = lock.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(lk_info.st_mode):
                    continue
                candidates.append({
                    'item_id': f'completed_reviews:lock:{lock}',
                    'sub_deleter': 'completed_reviews',
                    'category': 'completed-reviews',
                    'priority_rank': 20,
                    'action_kind': 'unlink_file',
                    'unit_id': unit_id,
                    'order_rank': 2,
                    'target_path': str(lock),
                    'cover_roots': (str(lock),),
                    'guards': frozenset({'review_flock_and_order'}),
                    'logical_bytes': lk_info.st_size,
                    'allocated_bytes': lk_info.st_blocks * 512,
                    'group': str(root),
                    'reason': 'completed-review-lock',
                })

    if locks_dir.is_dir() and not locks_dir.is_symlink():
        locks_guard = prepare_subtree_mount_guard(locks_dir, mounts)
        if not locks_guard.root_is_fuse:
            for lock in sorted(locks_dir.iterdir()):
                if locks_guard.has_nested_fuse and locks_guard.child_is_fuse(lock.name):
                    continue
                name = lock.name.removesuffix('.lock')
                if (root / name).exists() or (root / 'requested-model-responses' / name).exists():
                    continue
                try:
                    info = lock.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode) or lock.name == name:
                    continue
                if ts - info.st_mtime < idle_seconds:
                    lk_ikey = (info.st_dev, info.st_ino)
                    if (
                        not track_single_link_inodes
                        and info.st_nlink == 1
                        and lk_ikey not in running_tracked
                    ):
                        _record_retained('retention', {}, info.st_blocks * 512)
                    else:
                        _record_retained('retention', {lk_ikey: info.st_blocks * 512})
                        running_tracked.add(lk_ikey)
                    continue
                if not _is_lock_free_readonly(lock):
                    lk_ikey = (info.st_dev, info.st_ino)
                    if (
                        not track_single_link_inodes
                        and info.st_nlink == 1
                        and lk_ikey not in running_tracked
                    ):
                        _record_retained('process-or-lock', {}, info.st_blocks * 512)
                    else:
                        _record_retained('process-or-lock', {lk_ikey: info.st_blocks * 512})
                        running_tracked.add(lk_ikey)
                    continue
                candidates.append({
                    'item_id': f'completed_reviews:orphan:{lock}',
                    'sub_deleter': 'completed_reviews',
                    'category': 'completed-reviews',
                    'priority_rank': 20,
                    'action_kind': 'unlink_file',
                    'unit_id': f'completed_reviews:orphan:{lock.name}',
                    'order_rank': 0,
                    'target_path': str(lock),
                    'cover_roots': (str(lock),),
                    'guards': frozenset({'review_flock_and_order'}),
                    'logical_bytes': info.st_size,
                    'allocated_bytes': info.st_blocks * 512,
                    'group': str(root),
                    'reason': 'completed-review-orphan-lock',
                })

    return {
        'status': 'READY',
        'candidates': candidates,
        'claimed_roots': claimed_roots,
        'claimed_files': claimed_files,
        'retained_inodes': retained_inodes,
        'retained_single_link_bytes': retained_single_link,
        'total_allocated_bytes': total_single_link + sum(total_inodes.values()),
        'unrecognized': [entry.name for entry in unknown],
    }


def _reclaim(
    root: Path,
    unit: list[Node],
    idle_seconds: float,
    now: float,
    log,
    report: dict,
    *,
    allowed_paths: AbstractSet[str] | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> None:
    if any(node.keep for node in unit):
        report['kept'] += [(str(n.path.relative_to(root)), n.keep) for n in unit if n.keep]
        return
    if now - _clock(unit, mounts=mounts) < idle_seconds:
        report['active_units'] += 1
        return
    with ExitStack() as held:
        if not all(_flock(lock, held) for node in unit for lock in node.locks):
            report['kept'] += [(str(unit[0].path.relative_to(root)), 'in use')]
            return
        clock = _clock(unit, mounts=mounts)  # a reader may have refreshed it while the locks were taken
        if now - clock < idle_seconds:
            report['active_units'] += 1
            return
        if allowed_paths is not None and not all(
            _normalize_key_fast(str(node.path)) in allowed_paths for node in unit
        ):
            report['kept'] += [(str(unit[0].path.relative_to(root)), 'vetoed-by-plan')]
            return
        _clk, alloc_size, size, _inodes, _sl, _per, unsafe_mount = _unit_stats(unit, mounts=mounts)
        if unsafe_mount:
            report['kept'] += [(str(unit[0].path.relative_to(root)), 'fuse-or-cross-dev')]
            return
        log('COMPLETED_REVIEW_RECYCLE ' + json.dumps({
            'unit': sorted(str(node.path.relative_to(root)) for node in unit), 'bytes': size,
            'last_use_epoch': int(clock), 'idle_seconds': int(idle_seconds)}, ensure_ascii=False))
        for node in sorted(unit, key=lambda node: not node.dependent):
            shutil.rmtree(node.path)
        for node in unit:
            for lock in node.locks:
                if lock.parent == root / LOCKS:
                    lock.unlink(missing_ok=True)
    report['reclaimed_units'] += 1
    report['reclaimed_bytes'] += size
    report['reclaimed_allocated_bytes'] += alloc_size


def _orphan_locks(
    root: Path,
    idle_seconds: float,
    now: float,
    report: dict,
    *,
    allowed_paths: AbstractSet[str] | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> None:
    """Locks of questions that never produced an answer (or whose answer is gone)."""
    folder = root / LOCKS
    if not folder.is_dir() or folder.is_symlink():
        return
    if path_is_fuse_or_remote(root, mounts):
        return
    folder_guard = prepare_subtree_mount_guard(folder, mounts)
    if folder_guard.root_is_fuse:
        return
    for lock in sorted(folder.iterdir()):
        if folder_guard.has_nested_fuse and folder_guard.child_is_fuse(lock.name):
            continue
        name = lock.name.removesuffix('.lock')
        if (root / name).exists() or (root / 'requested-model-responses' / name).exists():
            continue
        info = lock.lstat()
        if not stat.S_ISREG(info.st_mode) or lock.name == name or now - info.st_mtime < idle_seconds:
            continue
        if allowed_paths is not None and _normalize_key_fast(str(lock)) not in allowed_paths:
            continue
        with ExitStack() as held:
            if _flock(lock, held):
                lock.unlink(missing_ok=True)
                report['locks_removed'] += 1
                report['reclaimed_allocated_bytes'] += info.st_blocks * 512


def recycle(
    root: Path,
    *,
    idle_seconds: float,
    now: float | None = None,
    log: Callable[[str], None] = print,
    allowed_paths: AbstractSet[str] | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> dict:
    """Reclaim every idle unit under ``root``; write one record before each removal."""
    root = Path(root)
    report = {'reclaimed_units': 0, 'reclaimed_bytes': 0, 'reclaimed_allocated_bytes': 0,
              'active_units': 0, 'locks_removed': 0, 'kept': [], 'unrecognized': []}
    if not root.is_dir():
        return report
    if root.is_symlink():
        raise ValueError(f'completed-review root is a symlink: {root}')
    if path_is_fuse_or_remote(root, mounts):
        return {**report, 'status': 'REFUSED', 'error': f'FUSE completed-review root refused: {root}'}
    now = time.time() if now is None else now
    nodes, unknown = members(root)
    for unit in _units(nodes):
        _reclaim(root, unit, idle_seconds, now, log, report, allowed_paths=allowed_paths, mounts=mounts)
    _orphan_locks(root, idle_seconds, now, report, allowed_paths=allowed_paths, mounts=mounts)
    report['unrecognized'] = [entry.name for entry in unknown]
    return report


def recycle_scheduled(
    base: Path,
    pressure: bool,
    *,
    allowed_paths: AbstractSet[str] | None = None,
    now: float | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> dict:
    """The runtime GC's entry: one pass over ``<base>/cache/completed-reviews``."""
    try:
        res = recycle(
            Path(base) / 'cache' / 'completed-reviews',
            idle_seconds=idle_retention_seconds(pressure),
            now=now,
            allowed_paths=allowed_paths,
            mounts=mounts,
        )
        return {'status': 'APPLIED', **res}
    except (OSError, ValueError) as exc:
        print(f'RUNTIME_GC_COMPLETED_REVIEWS_FAILED {type(exc).__name__}: {exc}', file=sys.stderr)
        return {'status': 'FAILED', 'error': f'{type(exc).__name__}: {exc}'}
