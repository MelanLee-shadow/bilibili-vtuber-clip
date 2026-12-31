"""Retire immutable code versions under ``<root>/versions`` (the missing producer).

Deployment never removes versions, so ``versions/`` only grows.  The relation
decided here: a version ``v`` is deleted only if it is outside the retention
set AND still unused while this process holds ``v``'s exclusive lease.  Every
other version stays.  Retention set:

* ``current``;
* the two latest COMMITTED versions before ``current`` (rollback points), read
  from the ``.oci3-shadow-upload-*/status.json`` deployment records;
* versions with a record newer than ``current`` (STAGED or COMMITTED), an
  unfinished deployment record, or an explicit ``keep`` sha;
* incomplete directories (never retired);
* any version referenced by a flock, a process (cmdline, environ, cwd, exe,
  root, fd, maps), the GC preserve list, the publication registry, overflow
  registrations, systemd units, ``/usr/local/sbin`` or cron.

The lease protocol itself is ``runtime_code_lease.acquire_version_lease``; it is
reused, not re-implemented.  The same relation also governs the standalone GC
tree ``<gc_root>/<40-hex>/`` (``Layout.gc_root``), with its own retention set:
the version(s) the ``<sbin>/oci3-runtime-gc`` wrapper pins, ``current``, every
install not older than those (an install may be in flight), the install just
before them (rollback point; install order = mtime of the installer-written
``SOURCE_COMMIT``), incomplete directories, and anything referenced.  Entries
that are not 40-hex directories are never touched.  Any reference source that
cannot be read refuses the whole run (fail closed).  There is deliberately no switch that skips a
reference check.  Environ bytes are only matched, never stored or printed.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import stat
import sys
from collections import defaultdict
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field as dataclass_field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from src.autoslice import runtime_code_lease as code_lease
from src.autoslice.base_default import PRODUCTION_BASE
from src.autoslice.runtime_gc_core import _normalize_key_fast
from src.autoslice.runtime_gc_fs import (
    has_fuse_or_remote_mount,
    load_mount_fstypes,
    scan_subtree_single_dev,
)

PRODUCTION_ROOT = Path(PRODUCTION_BASE)  # the production host's own layout (one definition)
_DEFAULT_PROC: Path = Path('/proc')
NAME_RE = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
GC_NAME_RE = re.compile(r'[0-9a-f]{40}')
PRODUCTION_GC_ROOT = Path('/opt/bilive/runtime-gc')
GC_WRAPPER = 'oci3-runtime-gc'
GC_ROLLBACK_POINTS = 1  # installs kept just before the pinned one
UPLOAD_RE = re.compile(r'\.oci3-shadow-upload-([0-9a-f]{40})-(\d{8}T\d{6}Z)-\d+')
ROLLBACK_POINTS = 2
SKIPPABLE_LEASE_ERRORS = frozenset({
    'RUNTIME_VERSION_IN_USE', 'RUNTIME_VERSION_CURRENT',
    'RUNTIME_VERSION_INCOMPLETE', 'RUNTIME_VERSION_CHANGED_DURING_LEASE'})
DF_EVERY = 10


class RetirementRefused(RuntimeError):
    """A reference source could not be established: nothing may be deleted."""


@dataclass(frozen=True)
class TextSource:
    label: str
    path: Path
    required: bool = True
    tree: bool = False  # a directory searched recursively; otherwise one regular file


@dataclass(frozen=True)
class Layout:
    root: Path = PRODUCTION_ROOT
    proc: Path = dataclass_field(default_factory=lambda: _DEFAULT_PROC)
    text_sources: tuple[TextSource, ...] | None = None  # None = production set derived from root
    etc: Path = Path('/etc')
    sbin: Path = Path('/usr/local/sbin')
    crontabs: Path = Path('/var/spool/cron/crontabs')
    gc_root: Path | None = None  # standalone runtime-gc version tree; None = not processed

    def sources(self) -> tuple[TextSource, ...]:
        if self.text_sources is not None:
            return self.text_sources
        return (
            TextSource('preserve', self.root / 'runtime-gc.json'),
            TextSource('registry', self.root / 'state' / 'publication_registry.runtime.v1.json'),
            TextSource('overflow-registration', self.root / 'feature-overlays', False, True),
            TextSource('systemd', self.etc / 'systemd' / 'system', tree=True),
            TextSource('usr-local-sbin', self.sbin, tree=True),
            TextSource('cron.d', self.etc / 'cron.d', tree=True),
            TextSource('crontab', self.etc / 'crontab', False),
            TextSource('crontabs', self.crontabs, False, True),
        )


@dataclass(frozen=True)
class Version:
    name: str
    path: Path
    commit: str | None  # DEPLOYED_COMMIT; None when the directory is incomplete
    inode: int
    mtime: float


@dataclass(frozen=True)
class Record:
    commit: str
    status: str | None  # None: upload directory without a terminal status.json
    at: datetime
    source: str


@dataclass(frozen=True)
class Plan:
    keep: dict[str, list[str]]
    candidates: list[str]


# ---------------------------------------------------------------- pure plan

def plan_retention(versions: Sequence[Version], current: str, records: Sequence[Record],
                   references: Mapping[str, Sequence[str]], explicit_keep: Iterable[str] = (),
                   *, allowed_names: AbstractSet[str] | None = None) -> Plan:
    """Compute the retention set (with a reason per entry) and the candidates."""
    keep: dict[str, list[str]] = {v.name: [] for v in versions}
    by_commit: dict[str, list[str]] = defaultdict(list)
    for v in versions:
        if v.commit is None:
            keep[v.name].append('incomplete-directory')
        else:
            by_commit[v.commit].append(v.name)

    def hold(commit: str, reason: str) -> None:
        for name in by_commit.get(commit, ()):
            keep[name].append(reason)

    keep[current].append('current')
    current_commit = next(v.commit for v in versions if v.name == current)
    committed: dict[str, datetime] = {}
    staged: dict[str, datetime] = {}
    terminal: dict[str, datetime] = {}
    for r in records:
        if r.status == 'COMMITTED':
            committed[r.commit] = max(r.at, committed.get(r.commit, r.at))
        elif r.status == 'STAGED':
            staged[r.commit] = max(r.at, staged.get(r.commit, r.at))
        if r.status in ('COMMITTED', 'STAGED', 'ROLLED_BACK'):
            terminal[r.commit] = max(r.at, terminal.get(r.commit, r.at))
    # Rollback points: latest COMMITTED before current that still exist on disk.
    # Without a COMMITTED record for current, nothing is known to precede it, so
    # every other COMMITTED version counts (never fewer retained than asked).
    current_at = committed.get(current_commit)
    ordered = sorted(((at, c) for c, at in committed.items() if c != current_commit and c in by_commit), reverse=True)
    before = [c for at, c in ordered if current_at is None or at < current_at]
    for rank, commit in enumerate(before[:ROLLBACK_POINTS], 1):
        hold(commit, f'rollback-point-{rank}:{commit[:12]}')
    if current_at is not None:
        for at, commit in ordered:
            if at >= current_at:
                hold(commit, f'committed-not-older-than-current:{commit[:12]}')
    for commit, at in staged.items():
        if commit != current_commit and (current_at is None or at > current_at):
            hold(commit, f'staged-newer-than-current:{commit[:12]}')
    for r in records:
        if r.status not in ('COMMITTED', 'STAGED', 'ROLLED_BACK') and r.at > terminal.get(r.commit, datetime.min.replace(tzinfo=timezone.utc)):
            hold(r.commit, f'unfinished-deployment:{r.source}')
    for sha in explicit_keep:  # a commit sha or an overflow release identity
        hold(sha, f'explicit-keep:{sha[:12]}')
        if sha in keep:
            keep[sha].append(f'explicit-keep:{sha[:12]}')
    if allowed_names is not None:
        for v in versions:
            if v.name not in allowed_names:
                keep[v.name].append('vetoed-by-plan')
    return _finish(keep, versions, references)


def _finish(keep: dict[str, list[str]], versions: Sequence[Version], references: Mapping[str, Sequence[str]]) -> Plan:
    for name, reasons in references.items():
        if name in keep:
            keep[name].extend(reasons)
    deduped = {name: list(dict.fromkeys(reasons)) for name, reasons in keep.items()}
    mtime = {v.name: v.mtime for v in versions}
    return Plan(deduped, sorted((n for n, r in deduped.items() if not r), key=lambda n: (mtime[n], n)))


def plan_gc_retention(versions: Sequence[Version], current: str, pins: Sequence[str],
                      references: Mapping[str, Sequence[str]], explicit_keep: Iterable[str] = (),
                      *, allowed_names: AbstractSet[str] | None = None) -> Plan:
    """Retention for the GC tree.  ``Version.mtime`` is the install time; incomplete versions carry none."""
    keep: dict[str, list[str]] = {v.name: ([] if v.commit else ['incomplete-directory']) for v in versions}
    keep[current].append('current')
    for pin in pins:
        keep[pin].append('wrapper-pinned')
    when = {v.name: v.mtime for v in versions if v.commit}
    if any(n not in when for n in (current, *pins)):
        raise _refuse('GC_PIN_INCOMPLETE', 'the pinned/current version has no install record')
    anchor = min(when[n] for n in (current, *pins))  # installs not older than this may still be in flight
    for name, at in when.items():
        if at >= anchor:
            keep[name].append('installed-not-before-pin')
    older = sorted({at for at in when.values() if at < anchor}, reverse=True)[:GC_ROLLBACK_POINTS]
    for name, at in when.items():
        if at in older:
            keep[name].append('previous-install')
    for sha in explicit_keep:
        if sha in keep:
            keep[sha].append(f'explicit-keep:{sha[:12]}')
    if allowed_names is not None:
        for v in versions:
            if v.name not in allowed_names:
                keep[v.name].append('vetoed-by-plan')
    return _finish(keep, versions, references)


# ------------------------------------------------------------------ gathering

def _refuse(code: str, detail: str) -> RetirementRefused:
    return RetirementRefused(f'{code}: {detail}')


def read_versions(root: Path) -> tuple[list[Version], list[str]]:
    directory = root / 'versions'
    versions, ignored = [], []
    try:
        entries = sorted(os.scandir(directory), key=lambda e: e.name)
    except OSError as exc:
        raise _refuse('VERSIONS_UNREADABLE', f'{directory}: {type(exc).__name__}') from exc
    for entry in entries:
        if not NAME_RE.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            ignored.append(entry.name)
            continue
        path = Path(entry.path)
        try:
            info = os.stat(path)
            commit = None
            try:
                if code_lease.immutable_version(path / 'repo'):
                    commit = (path / 'repo' / 'DEPLOYED_COMMIT').read_text().strip()
            except (RuntimeError, FileNotFoundError, NotADirectoryError):
                pass  # incomplete: kept, never retired
        except OSError as exc:
            raise _refuse('VERSION_UNREADABLE', f'{entry.name}: {type(exc).__name__}') from exc
        versions.append(Version(entry.name, path, commit, info.st_ino, info.st_mtime))
    return versions, ignored


def read_current(root: Path, versions: Sequence[Version], directory: Path | None = None) -> str:
    link = root / 'current'
    try:
        target = Path(os.path.realpath(link, strict=True))
    except OSError as exc:
        raise _refuse('CURRENT_UNREADABLE', f'{link}: {type(exc).__name__}') from exc
    if target.parent != (directory or root / 'versions').resolve() or target.name not in {v.name for v in versions}:
        raise _refuse('CURRENT_NOT_A_VERSION', str(target))
    return target.name


def read_records(root: Path) -> list[Record]:
    if any(root.glob('.oci3-shadow-autoslice-*')):
        raise _refuse('DEPLOYMENT_TRANSACTION_ACTIVE', 'a .oci3-shadow-autoslice-* transaction exists')
    try:
        names = sorted(p.name for p in root.iterdir() if p.name.startswith('.oci3-shadow-upload-'))
    except OSError as exc:
        raise _refuse('RECORDS_UNREADABLE', type(exc).__name__) from exc
    records = []
    for name in names:
        match = UPLOAD_RE.fullmatch(name)
        if match is None:
            continue  # same pattern the deployer's own sweep uses; anything else is not a record
        commit, stamp = match.group(1), datetime.strptime(match.group(2), '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
        try:
            body = json.loads((root / name / 'status.json').read_text())
        except FileNotFoundError:
            records.append(Record(commit, None, stamp, name))  # unfinished attempt: no terminal receipt yet
            continue
        except (OSError, ValueError) as exc:
            raise _refuse('RECORD_UNREADABLE', f'{name}/status.json: {type(exc).__name__}') from exc
        try:
            at = datetime.fromisoformat(body['observed_utc'])
            if at.tzinfo is None or body['commit'] != commit or not isinstance(body['status'], str):
                raise ValueError('record does not match its directory')
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _refuse('RECORD_UNREADABLE', f'{name}/status.json: {type(exc).__name__}') from exc
        records.append(Record(commit, body['status'], at, name))
    return records


def _hits(stream, markers: Mapping[str, bytes]) -> set[str]:
    found: set[str] = set()
    overlap = max(len(m) for m in markers.values()) - 1
    gate = os.path.commonprefix(list(markers.values()))
    tail = b''
    while chunk := stream.read(1 << 20):
        buffer = tail + chunk
        if gate in buffer:  # cheap prefilter: most files never mention a version path
            found.update(name for name, marker in markers.items() if marker in buffer)
        tail = buffer[-overlap:]
    return found


def _markers(names: Iterable[str], prefix: str = 'versions/') -> dict[str, bytes]:
    return {name: prefix.encode() + name.encode() for name in names}


def _scan_file(path: Path, markers: Mapping[str, bytes], label: str) -> set[str]:
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return set()
        with open(path, 'rb') as stream:
            return _hits(stream, markers)
    except FileNotFoundError:
        if os.path.islink(path):  # dangling symlink has no content to reference a version
            return set()
        raise _refuse('REFERENCE_SOURCE_UNREADABLE', f'{label}: {path}: FileNotFoundError') from None
    except OSError as exc:
        raise _refuse('REFERENCE_SOURCE_UNREADABLE', f'{label}: {path}: {type(exc).__name__}') from exc


def scan_text_sources(sources: Sequence[TextSource], names: Sequence[str],
                      prefix: str = 'versions/') -> tuple[dict[str, list[str]], list[dict]]:
    markers, found, report = _markers(names, prefix), defaultdict(list), []
    for source in sources:
        if not os.path.lexists(source.path):
            if source.required:
                raise _refuse('REFERENCE_SOURCE_MISSING', f'{source.label}: {source.path}')
            report.append({'source': source.label, 'path': str(source.path), 'status': 'absent'})
            continue
        if os.path.isdir(source.path) != source.tree:
            raise _refuse('REFERENCE_SOURCE_WRONG_KIND', f'{source.label}: {source.path}')
        if source.tree:
            def fail(exc: OSError, label: str = source.label) -> None:
                raise _refuse('REFERENCE_SOURCE_UNREADABLE', f'{label}: {exc.filename}: {type(exc).__name__}') from exc
            files = [Path(d) / f for d, _dirs, fs in os.walk(source.path, onerror=fail) for f in sorted(fs)]
        else:
            files = [source.path]
        for file in files:
            for name in _scan_file(file, markers, source.label):
                found[name].append(f'{source.label}:{file.relative_to(source.path) if file != source.path else file.name}')
        report.append({'source': source.label, 'path': str(source.path), 'status': 'read', 'files': len(files)})
    return dict(found), report


def _read_proc_file(path: Path, markers: Mapping[str, bytes]) -> set[str]:
    try:
        with open(path, 'rb') as stream:
            return _hits(stream, markers)
    except (FileNotFoundError, ProcessLookupError):
        return set()  # the process exited while scanning
    except OSError as exc:
        raise _refuse('PROCESS_SCAN_FAILED', f'{path.parent.name}/{path.name}: {type(exc).__name__}') from exc


def _read_links(directory: Path, markers: Mapping[str, bytes], label: str, pid: str) -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        links = [directory] if directory.name != 'fd' else sorted(directory.iterdir())
    except (FileNotFoundError, ProcessLookupError):
        return found
    except OSError as exc:
        raise _refuse('PROCESS_SCAN_FAILED', f'{pid}/{label}: {type(exc).__name__}') from exc
    for link in links:
        try:
            target = os.fsencode(os.readlink(link))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as exc:
            if getattr(exc, 'errno', None) == 22:  # EINVAL: not a symlink (fake or kernel thread)
                continue
            raise _refuse('PROCESS_SCAN_FAILED', f'{pid}/{label}: {type(exc).__name__}') from exc
        for name, marker in markers.items():
            if marker in target:
                found[name] = label
    return found


def scan_processes(proc: Path, names: Sequence[str], *, self_pid: int | None = None,
                   prefix: str = 'versions/') -> dict[str, list[str]]:
    """Every other process that names a version; this process is left out (it holds the version directory open for
    the lease while it re-checks, as `acquire_version_lease`'s own scan leaves it out too)."""
    markers, found = _markers(names, prefix), defaultdict(list)
    me = str(os.getpid() if self_pid is None else self_pid)
    try:
        pids = sorted((p.name for p in proc.iterdir() if p.name.isdecimal() and p.name != me), key=int)
    except OSError as exc:
        raise _refuse('PROCESS_SCAN_FAILED', f'{proc}: {type(exc).__name__}') from exc
    for pid in pids:
        base = proc / pid
        for field in ('cmdline', 'environ', 'maps'):  # environ is only matched, never kept
            for name in _read_proc_file(base / field, markers):
                found[name].append(f'process:{pid}:{field}')
        for field in ('cwd', 'exe', 'root', 'fd'):
            for name, label in _read_links(base / field, markers, field, pid).items():
                found[name].append(f'process:{pid}:{label}')
    return dict(found)


def scan_flocks(proc: Path, versions: Sequence[Version]) -> dict[str, list[str]]:
    """A version directory inode that appears in /proc/locks is held by someone."""
    try:
        text = (proc / 'locks').read_text()
    except OSError as exc:
        raise _refuse('LOCK_TABLE_UNREADABLE', f'{proc}/locks: {type(exc).__name__}') from exc
    held: dict[int, list[str]] = defaultdict(list)
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.search(r'\bFLOCK\b.*?\s([0-9a-f]+):([0-9a-f]+):(\d+)\s', line + ' ')
        if match is None:
            if 'FLOCK' in line:
                raise _refuse('LOCK_TABLE_UNPARSEABLE', line[:80])
            continue
        held[int(match.group(3))].append(f'flock:inode-{match.group(3)}')
    return {v.name: held[v.inode][:1] for v in versions if v.inode in held}


@dataclass(frozen=True)
class Facts:
    versions: list[Version]
    current: str
    records: list[Record]
    references: dict[str, list[str]]
    ignored: list[str]
    sources: list[dict]


def gather_facts(layout: Layout, *, names: Sequence[str] | None = None, include_flock: bool = True) -> Facts:
    root = layout.root.resolve()
    versions, ignored = read_versions(root)
    current = read_current(root, versions)
    records = read_records(root)
    references, report = collect_references(layout, versions, names, 'versions/', include_flock)
    return Facts(versions, current, records, references, ignored, report)


def collect_references(layout: Layout, versions: Sequence[Version], names: Sequence[str] | None, prefix: str,
                       include_flock: bool = True) -> tuple[dict[str, list[str]], list[dict]]:
    """The one reference scan (text sources, processes, flocks) for any version root; ``prefix`` is how a path
    spells the root before the sha (``versions/`` or ``runtime-gc/``)."""
    scope = [v.name for v in versions if names is None or v.name in names]
    references: dict[str, list[str]] = defaultdict(list)
    text, report = scan_text_sources(layout.sources(), scope, prefix)
    parts = [text, scan_processes(layout.proc, scope, prefix=prefix)]
    if include_flock:  # under our own exclusive lease the lock table would show only ourselves
        parts.append(scan_flocks(layout.proc, [v for v in versions if v.name in scope]))
    for part in parts:
        for name, reasons in part.items():
            references[name].extend(reasons)
    return dict(references), report


# -------------------------------------------------------------- GC version tree

@dataclass(frozen=True)
class GcFacts:
    versions: list[Version]
    current: str
    pins: list[str]
    references: dict[str, list[str]]
    ignored: list[str]
    sources: list[dict]


def read_gc_versions(gc_root: Path) -> tuple[list[Version], list[str]]:
    """40-hex directories only.  Complete = ``SOURCE_COMMIT`` names the directory and the GC entry point exists."""
    try:
        entries = sorted(os.scandir(gc_root), key=lambda e: e.name)
    except OSError as exc:
        raise _refuse('VERSIONS_UNREADABLE', f'{gc_root}: {type(exc).__name__}') from exc
    versions, ignored = [], []
    for entry in entries:
        if not GC_NAME_RE.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            ignored.append(entry.name)
            continue
        path, record = Path(entry.path), Path(entry.path) / 'SOURCE_COMMIT'
        try:
            info, installed_at, complete = os.stat(path), None, False
            try:
                installed_at = os.stat(record).st_mtime  # written by the installer last: the install time
                complete = record.read_text().strip() == entry.name and (path / 'scripts' / 'runtime_gc.py').is_file()
            except (FileNotFoundError, NotADirectoryError):
                pass  # incomplete: kept, never retired
        except OSError as exc:
            raise _refuse('VERSION_UNREADABLE', f'{entry.name}: {type(exc).__name__}') from exc
        versions.append(Version(entry.name, path, entry.name if complete else None, info.st_ino,
                                installed_at if complete else info.st_mtime))
    return versions, ignored


def read_gc_pins(layout: Layout, versions: Sequence[Version]) -> list[str]:
    """The version(s) the scheduled wrapper hard-codes; none readable means nothing may be retired."""
    wrapper = layout.sbin / GC_WRAPPER
    try:
        text = wrapper.read_text()
    except (OSError, ValueError) as exc:
        raise _refuse('GC_WRAPPER_UNREADABLE', f'{wrapper}: {type(exc).__name__}') from exc
    roots = {str(layout.gc_root), str(layout.gc_root.resolve())}
    pins = sorted({m for r in roots for m in re.findall(re.escape(r) + r'/([0-9a-f]{40})/', text)})
    if not pins:
        raise _refuse('GC_WRAPPER_NOT_PINNED', f'{wrapper} names no {layout.gc_root}/<sha>/ path')
    unknown = [pin for pin in pins if pin not in {v.name for v in versions}]
    if unknown:
        raise _refuse('GC_WRAPPER_PINS_MISSING_VERSION', unknown[0])
    return pins


def gather_gc_facts(layout: Layout, *, names: Sequence[str] | None = None, include_flock: bool = True) -> GcFacts:
    gc_root = layout.gc_root.resolve()
    versions, ignored = read_gc_versions(gc_root)
    current = read_current(gc_root, versions, gc_root)
    pins = read_gc_pins(layout, versions)
    references, report = collect_references(layout, versions, names, gc_root.name + '/', include_flock)
    return GcFacts(versions, current, pins, references, ignored, report)


def tree_sizes(path: Path, *, mounts: Sequence[tuple[str, str]] = ()) -> tuple[int, int]:
    """Return ``(allocated_bytes, logical_bytes)`` within one ``st_dev``, without following symlinks or FUSE."""
    stats, _entries = scan_subtree_single_dev(
        path, mounts=mounts, collect_entries=False, track_single_link_inodes=False
    )
    return stats.allocated_bytes, stats.logical_bytes


def tree_bytes(path: Path, *, mounts: Sequence[tuple[str, str]] = ()) -> int:
    allocated, _logical = tree_sizes(path, mounts=mounts)
    return allocated


def _normalize_keep(explicit_keep: Iterable[str]) -> list[str]:
    keep = list(explicit_keep)
    for sha in keep:
        if not NAME_RE.fullmatch(sha):
            raise _refuse('KEEP_NOT_A_FULL_SHA', sha[:20])
    return keep


# ------------------------------------------------------------------- execute

def _report(
    root: Path,
    facts,
    plan: Plan,
    extra: dict,
    *,
    precomputed_sizes: Mapping[str, int] | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> dict:
    sizes: dict[str, int] = {}
    for v in facts.versions:
        if precomputed_sizes is not None:
            key = _normalize_key_fast(str(v.path))
            if key in precomputed_sizes:
                sizes[v.name] = precomputed_sizes[key]
                continue
        sizes[v.name] = tree_bytes(v.path, mounts=mounts)
    paths = {v.name: str(v.path) for v in facts.versions}
    return {
        'root': str(root), 'current': facts.current,
        'keep': {n: {'reasons': r, 'size_bytes': sizes[n]} for n, r in plan.keep.items() if r},
        'candidates': [{'name': n, 'path': paths[n], 'size_bytes': sizes[n]} for n in plan.candidates],
        'candidate_bytes': sum(sizes[n] for n in plan.candidates),
        'ignored_entries': facts.ignored, 'reference_sources': facts.sources, **extra}


def build_report(
    layout: Layout,
    explicit_keep: Iterable[str] = (),
    *,
    allowed_names: AbstractSet[str] | None = None,
    precomputed_sizes: Mapping[str, int] | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> tuple[Plan, Facts, dict]:
    keep_shas = _normalize_keep(explicit_keep)
    facts = gather_facts(layout)
    plan = plan_retention(facts.versions, facts.current, facts.records, facts.references, keep_shas,
                          allowed_names=allowed_names)
    known = {v.name for v in facts.versions} | {v.commit for v in facts.versions}
    return plan, facts, _report(
        layout.root,
        facts,
        plan,
        {'keep_unmatched': [s for s in keep_shas if s not in known]},
        precomputed_sizes=precomputed_sizes,
        mounts=mounts,
    )


def build_gc_report(
    layout: Layout,
    explicit_keep: Iterable[str] = (),
    *,
    allowed_names: AbstractSet[str] | None = None,
    precomputed_sizes: Mapping[str, int] | None = None,
    mounts: Sequence[tuple[str, str]] = (),
) -> tuple[Plan, GcFacts, dict]:
    facts = gather_gc_facts(layout)
    plan = plan_gc_retention(facts.versions, facts.current, facts.pins, facts.references, explicit_keep,
                             allowed_names=allowed_names)
    return plan, facts, _report(
        layout.gc_root,
        facts,
        plan,
        {'wrapper_pins': facts.pins},
        precomputed_sizes=precomputed_sizes,
        mounts=mounts,
    )


def _gc_lease(path: Path) -> int:
    """Exclusive lease on a GC version directory: the one ``lock_directory`` (``acquire_version_lease`` is bound to
    ``versions/<sha>/repo``), plus the same current-is-never-retired wall."""
    fd = code_lease.lock_directory(path, exclusive=True)
    if (path.parent / 'current').resolve() == path.resolve():
        os.close(fd)
        raise RuntimeError('RUNTIME_VERSION_CURRENT')
    return fd


def _delete_candidates(candidates: Sequence[str], paths: Mapping[str, Path], lease: Callable[[Path], int],
                       recheck: Callable[[str], Plan], sample: Callable[[int], None],
                       *, mounts: Sequence[tuple[str, str]] = ()) -> dict:
    """Delete one by one under the exclusive lease, looking again (with the lease held) before touching a byte."""
    removed, skipped, status, error = [], [], 'APPLIED', None
    for name in candidates:
        try:
            fd = lease(paths[name])
        except RuntimeError as exc:
            if str(exc) not in SKIPPABLE_LEASE_ERRORS:
                status, error = 'REFUSED', f'LEASE_FAILED: {name}: {exc}'
                break
            skipped.append({'name': name, 'reason': str(exc)})
            continue
        except OSError as exc:
            status, error = 'REFUSED', f'LEASE_FAILED: {name}: {type(exc).__name__}'
            break
        try:
            again = recheck(name)
            if name not in again.candidates:
                skipped.append({'name': name, 'reason': 'REFERENCED_UNDER_LEASE', 'detail': again.keep.get(name, [])})
                continue
            if has_fuse_or_remote_mount(paths[name], mounts):
                skipped.append({'name': name, 'reason': 'FUSE_OR_CROSS_DEV_MOUNT'})
                continue
            st_sub, _entries = scan_subtree_single_dev(
                paths[name], mounts=mounts, collect_entries=False, track_single_link_inodes=False
            )
            if st_sub.has_fuse_mount or st_sub.has_cross_dev:
                skipped.append({'name': name, 'reason': 'FUSE_OR_CROSS_DEV_MOUNT'})
                continue
            shutil.rmtree(paths[name])
            removed.append(name)
        except RetirementRefused as exc:
            status, error = 'REFUSED', str(exc)
            break
        except OSError as exc:
            status, error = 'ABORTED', f'DELETE_FAILED: {name}: {type(exc).__name__}'
            break
        finally:
            os.close(fd)
        sample(len(removed))
    return {'status': status, **({'error': error} if error else {}), 'removed': removed, 'skipped': skipped}


def retire(layout: Layout, explicit_keep: Iterable[str] = (), *, apply: bool = False,
           disk_usage: Callable[[Path], object] = shutil.disk_usage,
           allowed_app_names: AbstractSet[str] | None = None,
           allowed_gc_names: AbstractSet[str] | None = None,
           precomputed_sizes: Mapping[str, int] | None = None) -> dict:
    """Return the report; with ``apply`` also delete candidates one by one under their exclusive lease.

    The GC tree (``layout.gc_root``, when it exists) is planned before anything is deleted anywhere, so one
    unreadable reference source refuses both roots; its report is under ``runtime_gc``."""
    keep_shas = _normalize_keep(explicit_keep)
    if layout.proc == Path('/proc') and layout.etc == Path('/etc'):
        if sys.platform != 'linux':
            raise _refuse(
                'UNSUPPORTED_PLATFORM',
                f'retire_versions applies only to Linux systemd multi-version deployments (current platform: {sys.platform}); '
                'single-machine git checkouts do not require version retirement',
            )
        if not (layout.root / 'versions').is_dir() or not (layout.etc / 'systemd' / 'system').is_dir():
            raise _refuse(
                'NOT_MULTI_VERSION_SYSTEMD',
                'multi-version deployment root or /etc/systemd/system not present; '
                'single-machine checkouts run directly from the repo without version retirement',
            )
    proc_mounts = load_mount_fstypes(layout.proc)
    eff_precomputed = None if apply else precomputed_sizes
    plan, facts, report = build_report(
        layout,
        keep_shas,
        allowed_names=allowed_app_names,
        precomputed_sizes=eff_precomputed,
        mounts=proc_mounts,
    )
    gc = None
    if layout.gc_root is not None:
        if os.path.lexists(layout.gc_root):
            gc = build_gc_report(
                layout,
                keep_shas,
                allowed_names=allowed_gc_names,
                precomputed_sizes=eff_precomputed,
                mounts=proc_mounts,
            )
            report['runtime_gc'] = gc[2]
        else:
            report['runtime_gc'] = {'root': str(layout.gc_root), 'status': 'ABSENT'}
    if not apply:
        return {'status': 'DRY_RUN', **report}
    paths = {v.name: v.path for v in facts.versions}
    df = [{'after_removed': 0, 'free_bytes': disk_usage(layout.root).free}]
    total = [0]

    def sample(offset: int) -> Callable[[int], None]:
        def at(removed: int) -> None:
            total[0] = offset + removed
            if total[0] % DF_EVERY == 0:
                df.append({'after_removed': total[0], 'free_bytes': disk_usage(layout.root).free})
        return at

    switch_fd = os.open(layout.root / '.runtime-version-switch.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:  # deployers hold this exclusively while switching `current`
            fcntl.flock(switch_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise _refuse('VERSION_SWITCH_IN_PROGRESS', '.runtime-version-switch.lock is held') from None

        def again(name: str) -> Plan:  # lease held: look again before touching a byte
            fresh = gather_facts(layout, names=[name], include_flock=False)
            return plan_retention(fresh.versions, fresh.current, fresh.records, fresh.references, keep_shas,
                                  allowed_names=allowed_app_names)

        done = _delete_candidates(plan.candidates, paths,
                                  lambda p: code_lease.acquire_version_lease(p / 'repo', exclusive=True), again, sample(0),
                                  mounts=proc_mounts)
        if gc is not None and done['status'] != 'APPLIED':
            report['runtime_gc'].update(status='NOT_ATTEMPTED', removed=[], skipped=[])
        if gc is not None and done['status'] == 'APPLIED':
            gc_paths = {v.name: v.path for v in gc[1].versions}

            def gc_again(name: str) -> Plan:
                fresh = gather_gc_facts(layout, names=[name], include_flock=False)
                return plan_gc_retention(fresh.versions, fresh.current, fresh.pins, fresh.references, keep_shas,
                                         allowed_names=allowed_gc_names)

            gc_done = _delete_candidates(gc[0].candidates, gc_paths, _gc_lease, gc_again, sample(len(done['removed'])),
                                         mounts=proc_mounts)
            report['runtime_gc'].update(gc_done)
            done = {**done, 'status': gc_done['status'], **({'error': gc_done['error']} if 'error' in gc_done else {})}
        df.append({'after_removed': total[0], 'free_bytes': disk_usage(layout.root).free})
    finally:
        os.close(switch_fd)
    return {**done, **report, 'df': df}
