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
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from .idle_retention import idle_retention_seconds
from .review_evidence_store import evidence_store_root, expand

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


def _tree(path: Path) -> list[os.stat_result]:
    found = [path.lstat()]
    for directory, names, files in os.walk(path):
        found += [os.lstat(os.path.join(directory, name)) for name in (*names, *files)]
    return found


def _clock(unit: list[Node]) -> float:
    return max(info.st_mtime for node in unit for info in _tree(node.path))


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


def _reclaim(root: Path, unit: list[Node], idle_seconds: float, now: float, log, report: dict) -> None:
    if any(node.keep for node in unit):
        report['kept'] += [(str(n.path.relative_to(root)), n.keep) for n in unit if n.keep]
        return
    if now - _clock(unit) < idle_seconds:
        report['active_units'] += 1
        return
    with ExitStack() as held:
        if not all(_flock(lock, held) for node in unit for lock in node.locks):
            report['kept'] += [(str(unit[0].path.relative_to(root)), 'in use')]
            return
        clock = _clock(unit)  # a reader may have refreshed it while the locks were taken
        if now - clock < idle_seconds:
            report['active_units'] += 1
            return
        size = sum(info.st_size for node in unit for info in _tree(node.path) if stat.S_ISREG(info.st_mode))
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


def _orphan_locks(root: Path, idle_seconds: float, now: float, report: dict) -> None:
    """Locks of questions that never produced an answer (or whose answer is gone)."""
    folder = root / LOCKS
    if not folder.is_dir() or folder.is_symlink():
        return
    for lock in sorted(folder.iterdir()):
        name = lock.name.removesuffix('.lock')
        if (root / name).exists() or (root / 'requested-model-responses' / name).exists():
            continue
        info = lock.lstat()
        if not stat.S_ISREG(info.st_mode) or lock.name == name or now - info.st_mtime < idle_seconds:
            continue
        with ExitStack() as held:
            if _flock(lock, held):
                lock.unlink(missing_ok=True)
                report['locks_removed'] += 1


def recycle(root: Path, *, idle_seconds: float, now: float | None = None,
            log: Callable[[str], None] = print) -> dict:
    """Reclaim every idle unit under ``root``; write one record before each removal."""
    root = Path(root)
    report = {'reclaimed_units': 0, 'reclaimed_bytes': 0, 'active_units': 0, 'locks_removed': 0,
              'kept': [], 'unrecognized': []}
    if not root.is_dir():
        return report
    if root.is_symlink():
        raise ValueError(f'completed-review root is a symlink: {root}')
    now = time.time() if now is None else now
    nodes, unknown = members(root)
    for unit in _units(nodes):
        _reclaim(root, unit, idle_seconds, now, log, report)
    _orphan_locks(root, idle_seconds, now, report)
    report['unrecognized'] = [entry.name for entry in unknown]
    return report


def recycle_scheduled(base: Path, pressure: bool) -> dict:
    """The runtime GC's entry: one pass over ``<base>/cache/completed-reviews``."""
    try:
        return {'status': 'APPLIED', **recycle(Path(base) / 'cache' / 'completed-reviews',
                                               idle_seconds=idle_retention_seconds(pressure))}
    except (OSError, ValueError) as exc:
        print(f'RUNTIME_GC_COMPLETED_REVIEWS_FAILED {type(exc).__name__}: {exc}', file=sys.stderr)
        return {'status': 'FAILED', 'error': f'{type(exc).__name__}: {exc}'}
