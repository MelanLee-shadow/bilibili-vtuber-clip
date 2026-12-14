"""The completed-review cache has an idle clock and is reclaimed whole by the runtime GC.

Every case goes through an ordinary entry: ``call_json`` / a reader module / the
physical text dispatch to write, and ``runtime_gc.main --scheduled`` to reclaim.
"""
import fcntl
import json
import os
import time
from pathlib import Path

import pytest

from src.autoslice import completed_review_checkpoint as saved
from src.autoslice import cpa_request_lifecycle as life
from src.autoslice import runtime_gc as gc
from src.autoslice.llm_client import CpaCompletion
from src.autoslice.structured_output import call_json

DAY = 86400
IDLE = 7 * DAY  # runtime_gc's idle window for regenerable state
RECORD = 'COMPLETED_REVIEW_RECYCLE'


def recorded(raw):
    calls = []

    def call(prompt):
        calls.append(prompt)
        return raw
    call.cpa_cache_identity = {'transport': 'recorded', 'models': ['same-model'], 'effort': 'high'}
    call.calls = calls
    return call


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOSLICE_BASE', str(tmp_path / 'autoslice'))
    monkeypatch.setattr(gc, 'activity', lambda *_: gc.Activity())
    (tmp_path / 'autoslice').mkdir()
    (tmp_path / 'proc').mkdir()
    (tmp_path / 'proc' / 'locks').write_bytes(b'')
    return tmp_path / 'autoslice'


def cache(base):
    return base / 'cache' / 'completed-reviews'


def age(path, seconds):
    stamp = time.time() - seconds
    for directory, names, files in os.walk(path, topdown=False):
        for name in (*files, *names):
            os.utime(os.path.join(directory, name), (stamp, stamp), follow_symlinks=False)
    os.utime(path, (stamp, stamp))


def scheduled_gc(base, capsys, *, apply_enabled=True, scheduled=True, free_gib=500):
    (base / 'runtime-gc.json').write_text(json.dumps({'apply_enabled': apply_enabled, 'preserve': []}))
    argv = ['--base', str(base), '--home', str(base / 'absent'), '--proc', str(base.parent / 'proc')]
    capsys.readouterr()
    real = gc.shutil.disk_usage
    gc.shutil.disk_usage = lambda path: type(real(path))(total=1 << 50, used=0, free=free_gib * gc.GIB)
    try:
        assert gc.main([*argv, *(['--scheduled'] if scheduled else [])]) == 0
    finally:
        gc.shutil.disk_usage = real
    out = capsys.readouterr().out.splitlines()
    return json.loads(out[-1]), [line for line in out if line.startswith(RECORD)]


def answers(base):
    return sorted(p for p in cache(base).iterdir() if len(p.name) == 64)


def physical(base, identity, answer, calls):
    root = cache(base)

    def send(prompt):
        calls.append(prompt)
        return answer

    send.cpa_cache_identity = identity
    send.completed_review_root = root

    def transport(prompt):
        return life.physical_text_call(send, prompt, model=identity, root=root)
    transport.cpa_cache_identity = identity
    transport.completed_review_root = root
    return transport


def physical_ask(call):
    return saved.ruling_response(stage='final-review-findings', prompt='Review. Return JSON.',
                                 llm_call=call, inputs={}, parser_path=Path(__file__))


REQUESTED = {'transport': 'recorded', 'models': ['requested'], 'effort': 'medium'}
ANSWERED = {**REQUESTED, 'models': ['answering']}


# ---- guard: an entry past its idle window is gone after an ordinary GC pass -------------------

def test_idle_answer_is_reclaimed_and_the_read_one_survives(base, capsys):
    stale, read = recorded('{"d":"A"}'), recorded('{"d":"B"}')
    call_json(stale, 'question that nobody asks again JSON')
    call_json(read, 'question that is asked again JSON')
    age(cache(base), IDLE + DAY)
    assert call_json(read, 'question that is asked again JSON') == '{"d":"B"}'  # a hit refreshes the clock
    assert read.calls == ['question that is asked again JSON']
    result, records = scheduled_gc(base, capsys)
    assert result['completed_reviews']['reclaimed_units'] == 1
    assert len(records) == 1 and 'bytes' in records[0]
    assert len(answers(base)) == 1
    assert call_json(read, 'question that is asked again JSON') == '{"d":"B"}' and len(read.calls) == 1
    assert call_json(stale, 'question that nobody asks again JSON') == '{"d":"A"}' and len(stale.calls) == 2


def test_gc_pass_that_is_not_scheduled_or_not_enabled_reclaims_nothing(base, capsys):
    call_json(recorded('{"d":"A"}'), 'old question JSON')
    age(cache(base), 30 * DAY)
    for kwargs in ({'scheduled': False}, {'apply_enabled': False}):
        result, records = scheduled_gc(base, capsys, **kwargs)
        assert 'completed_reviews' not in result and not records and len(answers(base)) == 1


def test_capacity_pressure_uses_the_shorter_idle_window(base, capsys):
    from src.autoslice.idle_retention import idle_retention_seconds
    assert idle_retention_seconds(False) == IDLE and idle_retention_seconds(True) == 2 * DAY
    call_json(recorded('{"d":"A"}'), 'three days old JSON')
    age(cache(base), 3 * DAY)
    result, _ = scheduled_gc(base, capsys, free_gib=500)
    assert result['completed_reviews']['reclaimed_units'] == 0 and len(answers(base)) == 1
    result, _ = scheduled_gc(base, capsys, free_gib=5)
    assert result['completed_reviews']['reclaimed_units'] == 1 and not answers(base)


# ---- control: a unit is reclaimed whole; an unfinished or unknown member is kept --------------

def test_dispatch_ledger_and_its_answer_leave_together(base, capsys):
    calls = []
    first = physical_ask(physical(base, REQUESTED, CpaCompletion('{"r":1}', 'answering'), calls))[0]
    assert str(first) == '{"r":1}'
    age(cache(base), IDLE + DAY)
    result, records = scheduled_gc(base, capsys)
    assert result['completed_reviews']['reclaimed_units'] == 1 and len(records) == 1
    leftovers = [p for p in cache(base).rglob('*') if p.is_file()]
    assert leftovers == [] and not list((cache(base) / '.dispatch-claims').iterdir())
    # The ledger left with its answer, so the repeated question is a new request, not a refusal.
    assert str(physical_ask(physical(base, REQUESTED, CpaCompletion('{"r":2}', 'answering'), calls))[0]) == '{"r":2}'
    assert len(calls) == 2


def test_questions_inside_the_window_still_hit_and_are_never_paid_again(base, capsys):
    """Reuse contract, true before and after the lifecycle exists."""
    plain, calls = recorded('{"d":"A"}'), []
    call_json(plain, 'plain question JSON')
    physical_ask(physical(base, REQUESTED, CpaCompletion('{"r":1}', 'answering'), calls))
    age(cache(base), IDLE - DAY)
    scheduled_gc(base, capsys)
    assert call_json(plain, 'plain question JSON') == '{"d":"A"}' and len(plain.calls) == 1
    assert str(physical_ask(physical(base, REQUESTED, 'must not dispatch', calls))[0]) == '{"r":1}'
    assert len(calls) == 1


def test_model_redirect_receipt_observation_and_ledger_leave_together(base, capsys):
    calls = []
    physical_ask(physical(base, REQUESTED, CpaCompletion('{"r":1}', 'answering'), calls))
    root = cache(base)
    assert (root / 'requested-model-responses').is_dir() or (root / 'dispatch-observations').is_dir()
    age(root, IDLE + DAY)
    result, _ = scheduled_gc(base, capsys)
    assert result['completed_reviews']['reclaimed_units'] >= 1 and result['completed_reviews']['kept'] == []
    assert [p for p in root.rglob('*') if p.is_file()] == []


def test_unfinished_ledger_and_unrecognized_members_are_kept_and_reported(base, capsys):
    calls = []
    physical_ask(physical(base, REQUESTED, CpaCompletion('{"r":1}', 'answering'), calls))
    root = cache(base)
    state = next((root / '.dispatch-claims').glob('*/state'))
    document = json.loads(state.read_text())
    document['events'].append({**next(e for e in document['events'] if e['status'] == 'STARTED'), 'attempt': 99})
    state.write_text(json.dumps(document))
    (root / 'stray-kind').mkdir()
    (root / 'stray-kind' / 'x.json').write_text('{}')
    broken = root / ('a' * 64)
    broken.mkdir()
    (broken / 'broken.json').write_text('not json')
    age(root, 40 * DAY)
    result, records = scheduled_gc(base, capsys)
    report = result['completed_reviews']
    assert report['reclaimed_units'] == 0 and not records
    assert report['unrecognized'] == ['stray-kind']
    reasons = {path: why for path, why in report['kept']}
    assert reasons[str(broken.relative_to(root))].startswith('unreadable')
    assert any('attempt still open' in why for why in reasons.values())
    assert (root / 'stray-kind' / 'x.json').exists() and state.exists() and broken.exists()


def test_entry_in_use_is_not_reclaimed(base, capsys):
    call_json(recorded('{"d":"A"}'), 'in use JSON')
    entry, = answers(base)
    lock = cache(base) / 'dispatch-locks' / (entry.name + '.lock')
    age(cache(base), IDLE + DAY)
    with open(lock, 'rb') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result, _ = scheduled_gc(base, capsys)
        assert entry.exists() and result['completed_reviews']['kept'] == [[entry.name, 'in use']]
    result, _ = scheduled_gc(base, capsys)
    assert not entry.exists() and not lock.exists()


def test_routing_selection_follows_its_answer(base, capsys):
    call_json(recorded('{"d":"A"}'), 'routed question JSON')
    entry, = answers(base)
    sha = json.loads(next(entry.glob('*.json')).read_text())['response_sha256']
    root = cache(base)

    def routing(name, **winner):
        folder = root / 'finding-closure-routing' / name
        folder.mkdir(parents=True)
        (folder / 'winner.json').write_text(json.dumps({'status': 'REPLIED', 'raw_sha256': sha, **winner}))
        return folder
    live, dead, failed = routing('1' * 64), routing('2' * 64, raw_sha256='f' * 64), routing('3' * 64, status='FAILED', raw_sha256='e' * 64)
    (root / 'finding-closure-routing' / 'time-spans.jsonl').write_text('{}\n')
    age(root, IDLE + DAY)
    os.utime(entry)  # the answer was read now: its routing record is in the same unit
    result, _ = scheduled_gc(base, capsys)
    assert live.exists() and entry.exists()  # unit active through the answer
    assert not dead.exists()  # its answer is gone: a repeated question would only fail on it
    assert failed.exists()  # a failed transport needs a person, not a clock
    assert (root / 'finding-closure-routing' / 'time-spans.jsonl').exists()
    age(root, IDLE + DAY)
    scheduled_gc(base, capsys)
    assert not live.exists() and not entry.exists() and failed.exists()


def test_never_asked_lock_files_are_reclaimed_when_idle(base, capsys):
    call_json(recorded('{"d":"A"}'), 'kept answer JSON')
    locks = cache(base) / 'dispatch-locks'
    (locks / ('b' * 64 + '.lock')).write_bytes(b'')
    age(locks, 40 * DAY)
    result, _ = scheduled_gc(base, capsys)
    assert result['completed_reviews']['locks_removed'] == 1
    assert sorted(p.name[:-5] for p in locks.iterdir()) == [answers(base)[0].name]


# ---- unseen member: a reader module the design did not use --------------------------------------


# ---- a bag that is only reordered needs no discovery scan: its key is already order-free --------

def test_reordered_evidence_bag_hits_the_entry_under_the_current_key(tmp_path):
    def question(bag):
        material = {'current_support_summary': {'transcript_matches': bag}, 'ordered': [1, 2]}
        return saved.CompletedReviewCheckpoint(tmp_path, {
            'stage': 'bag', 'inputs': material, 'provider': {'routing': {'model': 'm'}}},
            'Judge this question; preserve all evidence.\n' + json.dumps(material))
    items = [{'id': 'a'}, {'id': 'b'}, {'id': 'a'}]
    writer = question(items)
    writer.raw = 'original answer'
    writer.save()
    reader = question([items[1], items[2], items[0]])
    assert reader.directory == writer.directory
    assert reader.response(lambda _: pytest.fail('redispatched')) == 'original answer'


# ---- future member: whatever the ordinary writers create must be reclaimable --------------------

def test_everything_ordinary_writers_create_is_recognised_and_reclaimed(base, capsys):
    """A new kind of entry written by these flows without a place in the lifecycle leaves residue here."""
    call_json(recorded('{"d":"A"}'), 'plain ruling JSON')
    physical_ask(physical(base, REQUESTED, CpaCompletion('{"r":1}', 'answering'), []))
    physical_ask(physical(base, REQUESTED, CpaCompletion('{"r":1}', 'requested'), []))
    root = cache(base)
    from src.autoslice.completed_review_recycle import FAMILIES, LOCKS
    names = {p.name for p in root.iterdir() if len(p.name) != 64}
    assert names <= {*FAMILIES, LOCKS}, 'new top-level kind: give it a FAMILIES reader and a terminal state'
    age(root, IDLE + DAY)
    result, _ = scheduled_gc(base, capsys)
    report = result['completed_reviews']
    assert report['unrecognized'] == [] and report['kept'] == []
    assert [p for p in root.rglob('*') if p.is_file()] == []
