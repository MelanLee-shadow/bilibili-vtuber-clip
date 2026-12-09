"""Version retirement: the retention relation, the exclusive lease, and fail-closed sources.

Everything runs on a fake autoslice root plus a fake /proc (no network, no real
host paths).  The real ``acquire_version_lease`` is used; only its hard-coded
/proc is redirected to the fake one.
"""
import fcntl
import json
import os
from pathlib import Path

import pytest

from scripts import retire_versions
from src.autoslice import runtime_code_lease as code_lease
from src.autoslice import version_retirement as vr


def sha(letter: str, width: int = 40) -> str:
    return letter * width


class World:
    def __init__(self, base: Path):
        self.base = base.resolve()
        self.root, self.etc, self.sbin = self.base / 'autoslice', self.base / 'etc', self.base / 'sbin'
        self.crontabs, self.proc = self.base / 'crontabs', self.base / 'proc'
        for d in (self.root / 'versions', self.root / 'state', self.etc / 'systemd/system', self.etc / 'cron.d',
                  self.sbin, self.proc):
            d.mkdir(parents=True, exist_ok=True)
        (self.root / 'runtime-gc.json').write_text('{"preserve": []}')
        (self.root / 'state/publication_registry.runtime.v1.json').write_text('{}')
        (self.proc / 'locks').write_text('')

    def layout(self, gc: bool = False) -> vr.Layout:
        return vr.Layout(root=self.root, proc=self.proc, etc=self.etc, sbin=self.sbin, crontabs=self.crontabs,
                         gc_root=self.gc if gc else None)

    @property
    def gc(self) -> Path:
        return self.base / 'runtime-gc'

    def gc_version(self, letter: str, installed_at: int, *, complete: bool = True) -> Path:
        """An installed GC tree; its install time is the mtime of SOURCE_COMMIT (written last by the installer)."""
        path = self.gc / sha(letter)
        (path / 'scripts').mkdir(parents=True)
        (path / 'scripts/runtime_gc.py').write_bytes(letter.encode() * 4096)
        if complete:
            record = path / 'SOURCE_COMMIT'
            record.write_text(sha(letter) + '\n')
            os.utime(record, (installed_at, installed_at))
        return path

    def gc_pin(self, letter: str) -> None:
        (self.sbin / 'oci3-runtime-gc').write_text(
            f'#!/bin/sh\nset -eu\nexec /venv/bin/python -B \\\n    {self.gc}/{sha(letter)}/scripts/runtime_gc.py --scheduled\n')

    def gc_current(self, letter: str) -> None:
        link = self.gc / 'current'
        if link.is_symlink():
            link.unlink()
        link.symlink_to(sha(letter))

    def version(self, letter: str, *, width: int = 40, complete: bool = True) -> Path:
        name = sha(letter, width)
        repo = self.root / 'versions' / name / 'repo'
        repo.mkdir(parents=True)
        (repo / 'payload.bin').write_bytes(letter.encode() * 4096)
        if complete:
            (repo / 'DEPLOYED_COMMIT').write_text(sha(letter, 40))
            (repo / 'DEPLOYED_MANIFEST.json').write_text('{}')
            if width == 64:
                (repo / 'OVERFLOW_RELEASE_SHA256').write_text(name)
        return repo.parent

    def record(self, letter: str, status: str | None, hour: int, *, serial: int = 1) -> None:
        stamp = f'20100603T{hour:02d}0000Z'
        directory = self.root / f'.oci3-shadow-upload-{sha(letter)}-{stamp}-{serial}'
        directory.mkdir()
        if status is not None:
            (directory / 'status.json').write_text(json.dumps({
                'commit': sha(letter), 'observed_utc': f'2010-06-03T{hour:02d}:00:30+00:00', 'status': status,
                'deployment_kind': 'versioned', 'owner': directory.name[len('.oci3-shadow-upload-'):]}))

    def set_current(self, letter: str, width: int = 40) -> None:
        link = self.root / 'current'
        if link.is_symlink():
            link.unlink()
        link.symlink_to(f'versions/{sha(letter, width)}')

    def process(self, pid: int, *, cmdline=b'', environ=b'', maps=b'', cwd=None, exe=None, root=None, fds=()) -> None:
        base = self.proc / str(pid)
        (base / 'fd').mkdir(parents=True)
        (base / 'cmdline').write_bytes(cmdline)
        (base / 'environ').write_bytes(environ)
        (base / 'maps').write_bytes(maps)
        for field, target in (('cwd', cwd), ('exe', exe), ('root', root)):
            if target:
                (base / field).symlink_to(target)
        for i, target in enumerate(fds):
            (base / 'fd' / str(i)).symlink_to(target)


@pytest.fixture(autouse=True)
def fake_proc_for_lease(tmp_path, monkeypatch):
    """The lease scans a hard-coded /proc; send exactly that path to the fake table."""
    fake = (tmp_path / 'proc').resolve()
    fake.mkdir(exist_ok=True)
    real = Path
    monkeypatch.setattr(code_lease, 'Path', lambda *a: fake if a == ('/proc',) else real(*a))


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


def standard(world: World) -> None:
    """a,b COMMITTED old; c STAGED never current; d,e COMMITTED; f current; g STAGED newer; h no record."""
    for letter in 'abcdef78':
        world.version(letter)
    for hour, (letter, status) in enumerate(
            [('a', 'COMMITTED'), ('b', 'COMMITTED'), ('c', 'STAGED'), ('d', 'COMMITTED'), ('e', 'COMMITTED'),
             ('f', 'COMMITTED'), ('7', 'STAGED')], 1):
        world.record(letter, status, hour)
    world.set_current('f')


def kept(report: dict) -> dict[str, list[str]]:
    return {n: v['reasons'] for n, v in report['keep'].items()}


def candidate_names(report: dict) -> set[str]:
    return {c['name'] for c in report['candidates']}


def gc_exists(world: World, letter: str) -> bool:
    return (world.gc / sha(letter)).exists()


def exists(world: World, letter: str, width: int = 40) -> bool:
    return (world.root / 'versions' / sha(letter, width)).exists()


# ---------------------------------------------------------------- a, b, f

def test_dry_run_reports_retention_reasons_and_candidates_without_deleting(world):
    standard(world)
    report = vr.retire(world.layout())
    assert report['status'] == 'DRY_RUN'
    assert set(kept(report)) == {sha(c) for c in 'fed7'}
    assert 'current' in kept(report)[sha('f')]
    assert kept(report)[sha('e')][0].startswith('rollback-point-1:')
    assert kept(report)[sha('d')][0].startswith('rollback-point-2:')
    assert kept(report)[sha('7')][0].startswith('staged-newer-than-current:')
    assert candidate_names(report) == {sha(c) for c in 'abc8'}
    assert report['candidate_bytes'] == sum(c['size_bytes'] for c in report['candidates']) > 0
    assert all(exists(world, c) for c in 'abcdef78')


def test_apply_removes_candidates_and_keeps_retention_set(world):
    standard(world)
    dry = vr.retire(world.layout())
    applied = vr.retire(world.layout(), apply=True)
    assert applied['status'] == 'APPLIED'
    assert set(applied['removed']) == candidate_names(dry)
    assert [exists(world, c) for c in 'abcdef78'] == [False, False, False, True, True, True, True, False]
    assert kept(applied) == kept(dry)


def test_current_is_never_deleted_even_when_idle_and_lease_is_the_second_wall(world, monkeypatch):
    for letter in '12':
        world.version(letter)
    world.record('1', 'COMMITTED', 1)
    world.record('2', 'COMMITTED', 2)
    world.set_current('2')
    report = vr.retire(world.layout(), apply=True)
    assert 'current' in kept(report)[sha('2')] and exists(world, '2')
    with pytest.raises(RuntimeError, match='RUNTIME_VERSION_CURRENT'):
        code_lease.acquire_version_lease(world.root / 'versions' / sha('2') / 'repo', exclusive=True)
    # Even if a planner bug named current as a candidate, the lease refuses and the executor only records it.
    monkeypatch.setattr(vr, 'plan_retention', lambda *a, **k: vr.Plan({sha('2'): []}, [sha('2')]))
    forced = vr.retire(world.layout(), apply=True)
    assert forced['skipped'] == [{'name': sha('2'), 'reason': 'RUNTIME_VERSION_CURRENT'}] and exists(world, '2')


def test_rollback_points_follow_the_committed_chain_not_directory_order(world):
    for letter in 'abcdef':
        world.version(letter)
    # Deployment hours are deliberately not alphabetical.
    for letter, hour in (('d', 1), ('a', 2), ('f', 3), ('b', 4), ('c', 5), ('e', 6)):
        world.record(letter, 'COMMITTED', hour)
    world.set_current('b')  # chain before current(b, hour 4): f(3), a(2), d(1); hours 5 and 6 are newer commits
    report = vr.retire(world.layout())
    reasons = kept(report)
    assert reasons[sha('f')][0].startswith('rollback-point-1:')
    assert reasons[sha('a')][0].startswith('rollback-point-2:')
    assert sha('d') in candidate_names(report)
    # A COMMITTED version newer than current might be a roll-forward target: keep.
    assert reasons[sha('c')][0].startswith('committed-not-older-than-current:')
    assert reasons[sha('e')][0].startswith('committed-not-older-than-current:')


def test_staged_only_old_version_is_deletable_but_newer_staged_is_kept_and_keep_flag_works(world):
    standard(world)
    report = vr.retire(world.layout(), [sha('c'), sha('8'), sha('3')])
    assert sha('c') in kept(report) and sha('8') in kept(report)
    assert kept(report)[sha('c')] == [f'explicit-keep:{sha("c")[:12]}']
    assert report['keep_unmatched'] == [sha('3')]  # a staged version not on the host yet is legal
    assert candidate_names(report) == {sha('a'), sha('b')}
    with pytest.raises(vr.RetirementRefused, match='KEEP_NOT_A_FULL_SHA'):
        vr.retire(world.layout(), ['abc123'])


def test_unfinished_deployment_pins_its_commit_only_when_not_superseded(world):
    for letter in 'abcd3':
        world.version(letter)
    world.record('a', 'COMMITTED', 1)
    world.record('b', 'COMMITTED', 2)
    world.record('c', None, 5)  # attempt without a receipt, nothing newer for c: in flight
    world.record('d', None, 3, serial=1)  # an earlier crashed attempt ...
    world.record('d', 'STAGED', 4, serial=2)  # ... superseded by a terminal STAGED receipt
    world.record('3', 'COMMITTED', 6)
    world.set_current('3')
    report = vr.retire(world.layout())
    assert kept(report)[sha('c')][0].startswith('unfinished-deployment:')
    assert sha('d') in candidate_names(report)


def test_incomplete_directory_and_foreign_entries_are_never_candidates(world):
    standard(world)
    world.version('9', complete=False)
    (world.root / 'versions' / 'scratch-dir').mkdir()
    (world.root / 'versions' / sha('6')).symlink_to(world.root / 'versions' / sha('a'))
    report = vr.retire(world.layout(), apply=True)
    assert kept(report)[sha('9')] == ['incomplete-directory'] and exists(world, '9')
    assert set(report['ignored_entries']) == {'scratch-dir', sha('6')}
    assert (world.root / 'versions' / 'scratch-dir').exists() and (world.root / 'versions' / sha('6')).is_symlink()


def test_overflow_identity_version_is_mapped_through_its_deployed_commit(world):
    world.version('a')
    big = world.version('b', width=64)
    (big / 'repo' / 'DEPLOYED_COMMIT').write_text(sha('9'))  # commit differs from the 64-hex identity
    world.version('c')
    world.record('9', 'COMMITTED', 1)
    world.record('c', 'COMMITTED', 2)
    world.set_current('c')
    report = vr.retire(world.layout())
    assert kept(report)[sha('b', 64)][0].startswith('rollback-point-1:')
    assert candidate_names(report) == {sha('a')}


# ------------------------------------------------------------------- c

def test_exclusive_lease_denied_means_skip_and_directory_stays(world):
    standard(world)
    fd = os.open(world.root / 'versions' / sha('b'), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)  # a running reader holds the shared side
        applied = vr.retire(world.layout(), apply=True)
    finally:
        os.close(fd)
    assert applied['skipped'] == [{'name': sha('b'), 'reason': 'RUNTIME_VERSION_IN_USE'}]
    assert exists(world, 'b') and not exists(world, 'a') and not exists(world, 'c')
    assert sorted(applied['removed']) == sorted(sha(c) for c in 'ac8')


def test_apply_waits_for_nothing_when_deployer_holds_the_switch_lock(world):
    standard(world)
    fd = os.open(world.root / '.runtime-version-switch.lock', os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(vr.RetirementRefused, match='VERSION_SWITCH_IN_PROGRESS'):
            vr.retire(world.layout(), apply=True)
    finally:
        os.close(fd)
    assert all(exists(world, c) for c in 'abcdef78')


# ------------------------------------------------------------------- d

TEXT_SOURCES = {
    'preserve': lambda w, ref: (w.root / 'runtime-gc.json').write_text(json.dumps({'preserve': [ref]})),
    'registry': lambda w, ref: (w.root / 'state/publication_registry.runtime.v1.json').write_text(ref),
    'overflow-registration': lambda w, ref: (
        (w.root / 'feature-overlays/overflow-registration-1').mkdir(parents=True),
        (w.root / 'feature-overlays/overflow-registration-1/registration.json').write_text(ref)),
    'systemd': lambda w, ref: (w.etc / 'systemd/system/oci3-x.service').write_text(f'ExecStart={ref}/scripts/x.py'),
    'usr-local-sbin': lambda w, ref: (w.sbin / 'oci3-runtime-gc').write_text(f'#!/bin/sh\nexec {ref}/gc\n'),
    'cron.d': lambda w, ref: (w.etc / 'cron.d/job').write_text(f'* * * * * root {ref}/run'),
    'crontab': lambda w, ref: (w.etc / 'crontab').write_text(f'* * * * * root {ref}/run'),
    'crontabs': lambda w, ref: (w.crontabs.mkdir(), (w.crontabs / 'ubuntu').write_text(f'* * * * * {ref}/run')),
}


@pytest.mark.parametrize('source', sorted(TEXT_SOURCES))
def test_text_reference_keeps_the_version(world, source):
    standard(world)
    TEXT_SOURCES[source](world, f'/opt/bilive/autoslice/versions/{sha("a")}')
    report = vr.retire(world.layout(), apply=True)
    assert any(r.startswith(f'{source}:') for r in kept(report)[sha('a')]) and exists(world, 'a')
    assert not exists(world, 'b')  # an unreferenced neighbour still goes


PROCESS_FIELDS = {
    'cmdline': lambda ref: {'cmdline': f'python\0{ref}/scripts/x.py\0'.encode()},
    'environ': lambda ref: {'environ': f'PATH=/bin\0PYTHONPATH={ref}/repo\0'.encode()},
    'maps': lambda ref: {'maps': f'7f00-7f01 r-xp 0 08:01 9 {ref}/repo/lib.so\n'.encode()},
    'cwd': lambda ref: {'cwd': f'{ref}/repo'},
    'exe': lambda ref: {'exe': f'{ref}/repo/bin/python'},
    'root': lambda ref: {'root': f'{ref}/repo'},
    'fd': lambda ref: {'fds': [f'{ref}/repo/logs/run.log']},
}


@pytest.mark.parametrize('field', sorted(PROCESS_FIELDS))
def test_process_reference_keeps_the_version(world, field):
    standard(world)
    ref = f'/opt/bilive/autoslice/versions/{sha("a")}'
    world.process(4242, **PROCESS_FIELDS[field](ref))
    world.process(4243)  # an unrelated process
    report = vr.retire(world.layout(), apply=True)
    assert kept(report)[sha('a')] == [f'process:4242:{field}'] and exists(world, 'a')
    assert 'PYTHONPATH' not in json.dumps(report)  # environ content is matched, never reported


def test_the_retiring_process_holding_the_lease_fd_is_not_a_reference(world):
    """12-05 OCI3 witness: the apply skipped all 65 candidates as REFERENCED_UNDER_LEASE by its own pid's fd (the
    directory it holds open for the lease).  This process is left out of the scan; any other holder still keeps it."""
    standard(world)
    versions = world.root / 'versions'
    world.process(os.getpid(), cmdline=f'python3\0{versions}/{sha("a")}/x\0'.encode(),
                  fds=[str(versions / sha(c)) for c in 'abcdef78'])
    world.process(4242, fds=[str(versions / sha('b'))])
    applied = vr.retire(world.layout(), apply=True)
    assert applied['status'] == 'APPLIED' and not exists(world, 'a') and exists(world, 'b')
    assert kept(applied)[sha('b')] == ['process:4242:fd']


def test_flock_reference_keeps_the_version(world):
    standard(world)
    inode = os.stat(world.root / 'versions' / sha('a')).st_ino
    (world.proc / 'locks').write_text(f'1: FLOCK  ADVISORY  READ  777 08:01:{inode} 0 EOF\n'
                                      '2: FLOCK  ADVISORY  WRITE 778 08:01:424242 0 EOF\n')
    report = vr.retire(world.layout(), apply=True)
    assert kept(report)[sha('a')] == [f'flock:inode-{inode}'] and exists(world, 'a')


def test_reference_appearing_after_the_lease_is_caught_by_the_recheck(world, monkeypatch):
    standard(world)
    real = code_lease.acquire_version_lease

    def lease_then_new_process(repo, **kwargs):
        fd = real(repo, **kwargs)
        if repo.parent.name == sha('a'):  # a reader starts between planning and the lease
            world.process(9001, cmdline=f'python\0{repo.parent}/x\0'.encode())
        return fd

    monkeypatch.setattr(code_lease, 'acquire_version_lease', lease_then_new_process)
    applied = vr.retire(world.layout(), apply=True)
    assert exists(world, 'a')
    assert {'name': sha('a'), 'reason': 'REFERENCED_UNDER_LEASE', 'detail': ['process:9001:cmdline']} in applied['skipped']
    assert not exists(world, 'b')


# ------------------------------------------------------------------- e

def break_required_source_is_a_directory(w):
    (w.root / 'runtime-gc.json').unlink()
    (w.root / 'runtime-gc.json').mkdir()


def break_required_source_missing(w):
    (w.root / 'state/publication_registry.runtime.v1.json').unlink()


def break_systemd_missing(w):
    (w.etc / 'systemd/system').rmdir()


def break_proc_locks_missing(w):
    (w.proc / 'locks').unlink()


def break_process_field_unreadable(w):
    w.process(55)
    (w.proc / '55' / 'environ').unlink()
    (w.proc / '55' / 'environ').mkdir()  # reading it raises IsADirectoryError, not "process exited"


def break_status_malformed(w):
    (w.root / f'.oci3-shadow-upload-{sha("a")}-20100603T010000Z-1' / 'status.json').write_text('{not json')


def break_status_wrong_commit(w):
    f = w.root / f'.oci3-shadow-upload-{sha("a")}-20100603T010000Z-1' / 'status.json'
    f.write_text(json.dumps({**json.loads(f.read_text()), 'commit': sha('b')}))


def break_status_naive_time(w):
    f = w.root / f'.oci3-shadow-upload-{sha("a")}-20100603T010000Z-1' / 'status.json'
    f.write_text(json.dumps({**json.loads(f.read_text()), 'observed_utc': '2010-06-03T01:00:30'}))


def break_text_file_unreadable(w):
    unit = w.etc / 'systemd/system/locked.service'
    unit.write_text('x')
    unit.chmod(0)


def break_current_missing(w):
    (w.root / 'current').unlink()


def break_transaction_active(w):
    (w.root / f'.oci3-shadow-autoslice-{sha("f")}-20100603T070000Z-1').mkdir()


@pytest.mark.parametrize('breaker', [
    break_required_source_is_a_directory, break_required_source_missing, break_systemd_missing,
    break_proc_locks_missing, break_process_field_unreadable, break_status_malformed, break_status_wrong_commit,
    break_status_naive_time,
    pytest.param(break_text_file_unreadable, marks=pytest.mark.skipif(os.geteuid() == 0, reason='root ignores modes')),
    break_current_missing,
    break_transaction_active], ids=lambda f: f.__name__)
def test_unreadable_reference_source_refuses_everything(world, breaker):
    standard(world)
    breaker(world)
    for apply in (False, True):
        with pytest.raises(vr.RetirementRefused):
            vr.retire(world.layout(), apply=apply)
    assert all(exists(world, c) for c in 'abcdef78')


def test_non_root_apply_is_refused_and_dry_run_prints_json(world, capsys):
    standard(world)
    args = ['--root', str(world.root), '--proc', str(world.proc), '--etc', str(world.etc),
            '--sbin', str(world.sbin), '--crontabs', str(world.crontabs), '--runtime-gc-root', str(world.gc)]
    assert retire_versions.main(args) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'DRY_RUN'
    assert retire_versions.main([*args, '--apply'], geteuid=lambda: 1000) == 2
    assert 'ROOT_REQUIRED' in capsys.readouterr().out and exists(world, 'a')
    assert retire_versions.main([*args, '--apply', '--keep', sha('b')], geteuid=lambda: 0) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'APPLIED' and exists(world, 'b') and not exists(world, 'a')
    assert retire_versions.main([*args, '--keep', 'nothex']) == 2


def test_df_is_read_every_ten_removals(world):
    for letter in '0123456789abcd':  # 14 old versions, then current
        world.version(letter)
    world.version('f')
    for hour, letter in enumerate('0123456789abcdf'):
        world.record(letter, 'COMMITTED', hour)
    world.set_current('f')
    calls = []

    class Usage:
        free = 1

    applied = vr.retire(world.layout(), apply=True, disk_usage=lambda path: calls.append(path) or Usage)
    assert len(applied['removed']) == 12  # 14 old minus the two rollback points
    assert [d['after_removed'] for d in applied['df']] == [0, 10, 12]


def test_unused_candidate_set_is_empty_when_everything_is_retained(world):
    for letter in 'ab':
        world.version(letter)
    world.record('a', 'COMMITTED', 1)
    world.record('b', 'COMMITTED', 2)
    world.set_current('b')
    report = vr.retire(world.layout(), apply=True)
    assert report['removed'] == [] and exists(world, 'a') and exists(world, 'b')


# ------------------------------------------------------- runtime-gc version tree

def gc_standard(world: World) -> None:
    """a..d old installs (t1..t4), e pinned+current (t5), f installed after the pin (t6, maybe in flight)."""
    standard(world)
    for t, letter in enumerate('abcdef', 1):
        world.gc_version(letter, 1_700_000_000 + t * 1000)
    world.gc_pin('e')
    world.gc_current('e')
    for foreign in (sha('9', 64), 'out-retirement-20100313'):
        (world.gc / foreign).mkdir()
        (world.gc / foreign / 'keep.txt').write_text('not a version')
    (world.gc / 'notes.txt').write_text('x')


def gc_kept(report: dict) -> dict[str, list[str]]:
    return {n: v['reasons'] for n, v in report['runtime_gc']['keep'].items()}


def test_gc_tree_keeps_pin_previous_current_inflight_and_referenced_and_retires_the_rest(world):
    gc_standard(world)
    world.process(41, cmdline=f'/venv/python {world.gc}/{sha("b")}/scripts/runtime_gc.py'.encode())
    dry = vr.retire(world.layout(gc=True))
    gc = dry['runtime_gc']
    assert 'wrapper-pinned' in gc_kept(dry)[sha('e')] and 'current' in gc_kept(dry)[sha('e')]
    assert gc_kept(dry)[sha('d')] == ['previous-install']
    assert gc_kept(dry)[sha('f')] == ['installed-not-before-pin']
    assert any(r.startswith('process:41:cmdline') for r in gc_kept(dry)[sha('b')])
    assert {c['name'] for c in gc['candidates']} == {sha('a'), sha('c')}
    assert all(c['size_bytes'] > 0 and c['path'] == str(world.gc / c['name']) for c in gc['candidates'])
    assert gc['candidate_bytes'] == sum(c['size_bytes'] for c in gc['candidates'])
    assert gc['wrapper_pins'] == [sha('e')]
    assert sorted(gc['ignored_entries']) == sorted(['current', 'notes.txt', 'out-retirement-20100313', sha('9', 64)])
    assert candidate_names(dry) == {sha(c) for c in 'abc8'}  # the autoslice root is planned as before
    assert all(gc_exists(world, c) for c in 'abcdef')
    applied = vr.retire(world.layout(gc=True), apply=True)
    assert applied['status'] == 'APPLIED' and applied['runtime_gc']['removed'] == [sha('a'), sha('c')]
    assert [gc_exists(world, c) for c in 'abcdef'] == [False, True, False, True, True, True]
    assert (world.gc / sha('9', 64) / 'keep.txt').exists() and (world.gc / 'out-retirement-20100313').exists()
    assert (world.gc / 'notes.txt').exists() and (world.gc / 'current').is_symlink()
    assert not exists(world, 'a') and exists(world, 'f')  # both roots retired in one run


def test_gc_pinned_and_previous_are_never_deleted_even_when_oldest(world):
    standard(world)  # none of these gc shas is in the autoslice retention set
    world.gc_version('a', 1_700_001_000)  # oldest of all, but it is the install just before the pin
    world.gc_version('b', 1_700_002_000)
    world.gc_pin('b')
    world.gc_current('b')
    report = vr.retire(world.layout(gc=True), apply=True)
    assert report['runtime_gc']['removed'] == [] and gc_exists(world, 'a') and gc_exists(world, 'b')
    assert gc_kept(report)[sha('a')] == ['previous-install']

    pinned_oldest = World(world.base / 'second')
    standard(pinned_oldest)
    pinned_oldest.gc_version('a', 1_700_001_000)  # the pinned one is the oldest install; everything else is newer
    pinned_oldest.gc_version('b', 1_700_002_000)
    pinned_oldest.gc_pin('a')
    pinned_oldest.gc_current('a')
    report = vr.retire(pinned_oldest.layout(gc=True), apply=True)
    assert report['runtime_gc']['removed'] == [] and gc_exists(pinned_oldest, 'a') and gc_exists(pinned_oldest, 'b')

    split = World(world.base / 'third')  # wrapper and current disagree (switch in progress): both stay
    standard(split)
    for t, letter in enumerate('abcd', 1):
        split.gc_version(letter, 1_700_000_000 + t * 1000)
    split.gc_pin('c')
    split.gc_current('d')
    report = vr.retire(split.layout(gc=True), apply=True)
    assert report['runtime_gc']['removed'] == [sha('a')]
    assert [gc_exists(split, c) for c in 'abcd'] == [False, True, True, True]


def test_gc_incomplete_installs_are_kept_and_never_candidates(world):
    gc_standard(world)
    world.gc_version('1', 0, complete=False)  # unpacked, installer died before SOURCE_COMMIT
    world.gc_version('2', 1_700_000_500)
    (world.gc / sha('2') / 'SOURCE_COMMIT').write_text(sha('3'))  # names another commit
    world.gc_version('4', 1_700_000_500)
    (world.gc / sha('4') / 'scripts/runtime_gc.py').unlink()  # entry point missing
    report = vr.retire(world.layout(gc=True), apply=True)
    for letter in '124':
        assert gc_kept(report)[sha(letter)] == ['incomplete-directory'] and gc_exists(world, letter)


def break_gc_wrapper_missing(w):
    (w.sbin / 'oci3-runtime-gc').unlink()


def break_gc_wrapper_unpinned(w):
    (w.sbin / 'oci3-runtime-gc').write_text(f'#!/bin/sh\nexec python {w.gc}/current/scripts/runtime_gc.py\n')


def break_gc_wrapper_pins_unknown(w):
    w.gc_pin('7')


def break_gc_wrapper_is_a_directory(w):
    (w.sbin / 'oci3-runtime-gc').unlink()
    (w.sbin / 'oci3-runtime-gc').mkdir()


def break_gc_current_missing(w):
    (w.gc / 'current').unlink()


def break_gc_current_is_not_a_version(w):
    (w.gc / 'current').unlink()
    (w.gc / 'current').symlink_to('out-retirement-20100313')


def break_gc_pin_incomplete(w):
    (w.gc / sha('e') / 'SOURCE_COMMIT').unlink()


@pytest.mark.parametrize('breaker', [
    break_gc_wrapper_missing, break_gc_wrapper_unpinned, break_gc_wrapper_pins_unknown,
    break_gc_wrapper_is_a_directory, break_gc_current_missing, break_gc_current_is_not_a_version,
    break_gc_pin_incomplete, break_systemd_missing, break_process_field_unreadable], ids=lambda f: f.__name__)
def test_gc_unreadable_pin_or_reference_refuses_both_roots(world, breaker):
    gc_standard(world)
    breaker(world)
    for apply in (False, True):
        with pytest.raises(vr.RetirementRefused):
            vr.retire(world.layout(gc=True), apply=apply)
    assert all(gc_exists(world, c) for c in 'abcdef') and all(exists(world, c) for c in 'abcdef78')


def test_gc_version_held_by_a_reader_is_skipped_and_wrapper_text_references_keep_it(world):
    gc_standard(world)
    fd = os.open(world.gc / sha('a'), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        applied = vr.retire(world.layout(gc=True), apply=True)
    finally:
        os.close(fd)
    assert applied['runtime_gc']['skipped'] == [{'name': sha('a'), 'reason': 'RUNTIME_VERSION_IN_USE'}]
    assert gc_exists(world, 'a') and not gc_exists(world, 'c')
    (world.sbin / 'oci3-runtime-gc').write_text(
        (world.sbin / 'oci3-runtime-gc').read_text() + f'# rollback: {world.gc}/{sha("a")}/scripts/runtime_gc.py\n')
    again = vr.retire(world.layout(gc=True))
    assert any(r.startswith('usr-local-sbin:') for r in gc_kept(again)[sha('a')])


def test_gc_reference_appearing_after_the_lease_is_caught_by_the_recheck(world, monkeypatch):
    gc_standard(world)
    real, calls = vr._gc_lease, []

    def lease_then_start_a_process(path):
        fd = real(path)
        if not calls:
            world.process(77, cmdline=f'{world.gc}/{path.name}/scripts/runtime_gc.py'.encode())
        calls.append(path.name)
        return fd

    monkeypatch.setattr(vr, '_gc_lease', lease_then_start_a_process)
    applied = vr.retire(world.layout(gc=True), apply=True)
    assert applied['runtime_gc']['skipped'][0]['name'] == calls[0] == sha('a')
    assert applied['runtime_gc']['skipped'][0]['reason'] == 'REFERENCED_UNDER_LEASE'
    assert gc_exists(world, 'a') and applied['runtime_gc']['removed'] == [sha('b'), sha('c')]


def test_gc_root_is_optional_and_cli_reports_it(world, capsys):
    bare = World(world.base / 'bare')
    standard(bare)
    assert vr.retire(bare.layout(gc=True))['runtime_gc'] == {'root': str(bare.gc), 'status': 'ABSENT'}
    assert 'runtime_gc' not in vr.retire(bare.layout())
    gc_standard(world)
    args = ['--root', str(world.root), '--proc', str(world.proc), '--etc', str(world.etc),
            '--sbin', str(world.sbin), '--crontabs', str(world.crontabs), '--runtime-gc-root', str(world.gc)]
    assert retire_versions.main(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert [c['name'] for c in out['runtime_gc']['candidates']] == [sha('a'), sha('b'), sha('c'), sha('d')][:3]
    assert retire_versions.main([*args, '--apply'], geteuid=lambda: 1000) == 2 and gc_exists(world, 'a')
    assert retire_versions.main([*args, '--apply'], geteuid=lambda: 0) == 0
    assert [gc_exists(world, c) for c in 'abcdef'] == [False, False, False, True, True, True]


def test_gc_pin_is_read_from_the_wrapper_the_installer_really_writes(world):
    """Unseen member: the shipped wrapper template, rewritten by the installer's own sed, on the production root."""
    template = (Path(__file__).resolve().parents[1] / 'config/runtime-gc/oci3-runtime-gc').read_text()
    assert '/opt/bilive/runtime-gc/current/' in template
    (world.sbin / 'oci3-runtime-gc').write_text(template.replace('/opt/bilive/runtime-gc/current/', f'/opt/bilive/runtime-gc/{sha("c")}/'))
    layout = vr.Layout(sbin=world.sbin, gc_root=vr.PRODUCTION_GC_ROOT)
    versions = [vr.Version(sha(c), Path('/x'), sha(c), 1, 1.0) for c in 'bc']
    assert vr.read_gc_pins(layout, versions) == [sha('c')]
    (world.sbin / 'oci3-runtime-gc').write_text(template)  # a wrapper that still follows `current` pins nothing
    with pytest.raises(vr.RetirementRefused, match='GC_WRAPPER_NOT_PINNED'):
        vr.read_gc_pins(layout, versions)


def test_version_lease_and_gc_retirement_share_one_directory_lock(world, monkeypatch):
    """One definition: replacing lock_directory changes both callers, and each takes it exclusively on its directory."""
    gc_standard(world)
    taken = []

    def held_elsewhere(directory, *, exclusive=False):
        taken.append((Path(directory), exclusive))
        raise RuntimeError('RUNTIME_VERSION_IN_USE')

    monkeypatch.setattr(code_lease, 'lock_directory', held_elsewhere)
    with pytest.raises(RuntimeError, match='RUNTIME_VERSION_IN_USE'):
        code_lease.acquire_version_lease(world.root / 'versions' / sha('a') / 'repo', exclusive=True)
    assert taken == [(world.root / 'versions' / sha('a'), True)]
    applied = vr.retire(world.layout(gc=True), apply=True)
    gc = applied['runtime_gc']
    assert gc['removed'] == [] and [s['reason'] for s in gc['skipped']] == ['RUNTIME_VERSION_IN_USE'] * 3
    assert [d for d, ex in taken[1:] if d.parent == world.gc and ex] == [world.gc / sha(c) for c in 'abc']
    assert all(gc_exists(world, c) for c in 'abcdef')
