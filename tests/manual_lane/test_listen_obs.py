"""The subtitle agents' listening is one table of observations shared by the runs of a clip (listen_obs).

Hermetic: the listening pass is a stand-in that counts what it is asked; no model, recogniser or network is called."""
import hashlib
import json
import threading
import time

import pytest

from fakes import rules_with
from test_playbook_vote import _clip
from src.autoslice.manual_lane import listen_obs, playbook_listen, playbook_step3 as pb, prelisten_dispatch
from src.autoslice.manual_lane.lane_rules import rules

MARGINS = {'margin_before_s': .75, 'margin_after_s': .7}
TWO_BLOCKS = {'cap_s': 10, 'min_s': 2, 'source': 'a test: cues 1 and 2 are one block, cue 3 another'}
CUES = [{'id': i, 'start_s': a, 'end_s': b, 'text': f'第{i}句'} for i, (a, b) in enumerate([(5., 7.), (8., 10.), (20., 22.)], 1)]
SPOKEN = [{'start_s': 0, 'text': '听到的话'}]


def key_of(cue_ids, cut_len=30., **more):
    window = listen_obs.window_of(cue_ids, CUES, cut_len, MARGINS)
    args = {'clip_audio_sha256': 'clip', 'model': '38m:m', 'sent_audio': window['audio'], 'sent_core': window['core'],
            'tempo': 1., 'listen_prompt_sha256': 'prompt', 'sample': 0, **more}
    return listen_obs.obs_key(**args)


# ---- window_of: the window follows from the cues alone --------------------------------------------------------------

def test_the_same_cues_give_one_window_and_one_key_in_any_order_from_any_run():
    window = listen_obs.window_of([1, 2], CUES, 30., MARGINS)
    assert window == {'audio': [4.25, 10.7], 'core': [5., 10.]}
    for ids in ([2, 1], [1, 2, 2], [2, 2, 1]):
        assert listen_obs.window_of(ids, CUES, 30., MARGINS) == window
        assert key_of(ids) == key_of([1, 2])
    assert key_of([1]) != key_of([1, 2])


def test_the_window_is_clamped_to_the_clip_at_both_ends():
    near_start = [{'id': 1, 'start_s': .2, 'end_s': 1., 'text': 'x'}]
    near_end = [{'id': 1, 'start_s': 28., 'end_s': 29.9, 'text': 'x'}]
    assert listen_obs.window_of([1], near_start, 30., MARGINS) == {'audio': [0., 1.7], 'core': [.2, 1.]}
    assert listen_obs.window_of([1], near_end, 30., MARGINS) == {'audio': [27.25, 30.], 'core': [28., 29.9]}
    past_end = [{'id': 1, 'start_s': 29., 'end_s': 31., 'text': 'x'}]       # a cue longer than the clip: the core stops at it too
    assert listen_obs.window_of([1], past_end, 30., MARGINS) == {'audio': [28.25, 30.], 'core': [29., 30.]}
    with pytest.raises(ValueError, match='no time inside the clip'):
        listen_obs.window_of([1], [{'id': 1, 'start_s': 31., 'end_s': 32., 'text': 'x'}], 30., MARGINS)


def test_the_production_margins_are_the_measured_p75():
    table = rules('listen_obs')
    assert (table['margin_before_s'], table['margin_after_s']) == (.75, .7)
    assert 'p75' in table['_source'] and '3172' in table['_source']


# ---- obs_key: equal or another observation ---------------------------------------------------------------------------

def test_a_key_is_equal_only_when_every_part_is_equal():
    base = dict(clip_audio_sha256='c', model='38m:m', sent_audio=[1., 2.], sent_core=[1.5, 1.8], tempo=1.,
                listen_prompt_sha256='p', sample=0)
    key = listen_obs.obs_key(**base)
    assert listen_obs.obs_key(**base) == key and len(key) == 64
    for field, other in [('clip_audio_sha256', 'd'), ('model', 'argon:m'), ('sent_audio', [1., 2.5]), ('sent_core', [1.5, 1.9]),
                         ('tempo', 1.25), ('listen_prompt_sha256', 'q'), ('sample', 1)]:
        assert listen_obs.obs_key(**{**base, field: other}) != key, field
    assert listen_obs.obs_key(**{**base, 'sent_audio': [1., 2.0000001]}) != key          # no "near enough": not transitive


# ---- the table ------------------------------------------------------------------------------------------------------------

def ok(text='听到'):
    return {'window': {'win': 'AGx', 'audio': [0., 1.], 'core': [0., 1.], 'tempo': 1., 'cue_ids': [1], 'triggers': [{'reason': 'r'}]},
            'record': {'status': 'OK', 'lines': [{'start_s': 0, 'text': text}]}, 'usage': {'totalTokenCount': 9}, 'receipt': 'r'}


def counted(answers):
    calls = []

    def listen():
        calls.append(1)
        return answers[min(len(calls), len(answers)) - 1], ''
    return calls, listen


def test_a_second_request_for_the_same_key_dispatches_nothing(tmp_path):
    calls, listen = counted([ok()])
    lock = threading.Lock()
    path = tmp_path / 'obs' / 'k.json'
    first, _, reused1 = listen_obs.hear(path, lock, listen)
    again, problem, reused2 = listen_obs.hear(path, lock, listen)
    assert len(calls) == 1 and (reused1, reused2, problem) == (False, True, '')
    assert again['record'] == first['record'] and 'cue_ids' not in again['window']       # nothing of the first asker is kept
    own = {'win': 'AGx', 'audio': [0., 1.], 'core': [0., 1.], 'tempo': 1., 'cue_ids': [2], 'triggers': [{'reason': 'mine'}]}
    mine = listen_obs.shared_result(again, own)
    assert mine['window'] == own and 'usage' not in mine and mine['record'] == first['record']


@pytest.mark.parametrize('answer', [
    {'window': ok()['window'], 'record': {'status': 'ERROR', 'lines': [], 'error': 'x'}, 'usage': None},
    {'window': ok()['window'], 'record': {'status': 'OK', 'lines': []}, 'usage': {'totalTokenCount': 9}},
    {'window': ok()['window'], 'record': {'status': 'PENDING', 'lines': []}, 'usage': None},
    {'window': ok()['window'], 'record': {'status': 'QUOTA', 'lines': []}, 'usage': None},
], ids=['failed', 'empty', 'pending', 'quota'])
def test_only_a_successful_result_is_stored_so_the_next_asker_hears_again(tmp_path, answer):
    calls, listen = counted([answer, ok()])
    lock, path = threading.Lock(), tmp_path / 'k.json'
    assert listen_obs.hear(path, lock, listen)[2] is False and not path.exists()
    assert listen_obs.hear(path, lock, listen)[2] is False and path.exists()     # heard again, and this time stored
    assert listen_obs.hear(path, lock, listen)[2] is True and len(calls) == 2


def test_two_runs_asking_for_one_key_at_once_cause_exactly_one_listen(tmp_path):
    calls = []
    lock, path, start = threading.Lock(), tmp_path / 'k.json', threading.Barrier(2)

    def listen():
        calls.append(1)
        time.sleep(.05)
        return ok(), ''

    def ask():
        start.wait()
        return listen_obs.hear(path, lock, listen)

    results = []
    threads = [threading.Thread(target=lambda: results.append(ask())) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1 and sorted(r[2] for r in results) == [False, True]


# ---- second_sample_reason -------------------------------------------------------------------------------------------

RULES = {'second_sample': {'rules': {'sample0_empty': True, 'name_candidate': False}}}


def test_the_rules_the_lane_ships_with_are_empty_first_sample_on_and_names_off():
    assert rules('listen_obs')['second_sample']['rules'] == {'sample0_empty': True, 'name_candidate': False}


@pytest.mark.parametrize('record', [
    {'status': 'OK', 'lines': []},
    {'status': 'OK', 'lines': [{'start_s': 0, 'text': '【哼唱】'}]},
    {'status': 'OK', 'lines': ['(?)', {'text': ' 。 '}]},
])
def test_a_first_sample_without_a_spoken_line_asks_for_a_second(record):
    assert listen_obs.second_sample_reason(record, [1], {}, {}, RULES) == 'sample0_empty'
    off = {'second_sample': {'rules': {'sample0_empty': False, 'name_candidate': False}}}
    assert listen_obs.second_sample_reason(record, [1], {}, {}, off) is None


def test_a_first_sample_with_speech_or_none_at_all_asks_for_nothing():
    assert listen_obs.second_sample_reason({'status': 'OK', 'lines': SPOKEN}, [1], {}, {}, RULES) is None
    assert listen_obs.second_sample_reason({'status': 'OK', 'lines': ['【笑】', '好的']}, [1], {}, {}, RULES) is None
    assert listen_obs.second_sample_reason(None, [1], {}, {}, RULES) is None


def test_drafts_that_disagree_are_no_reason():
    readings = {1: ['今天去买菜', '今天去卖菜'], 2: ['完全', '不一样的写法']}
    assert listen_obs.second_sample_reason({'status': 'OK', 'lines': SPOKEN}, [1, 2], readings, {}, RULES) is None


def test_the_name_rule_needs_a_name_candidate_on_an_asked_cue_and_is_off_by_default():
    sample0 = {'status': 'OK', 'lines': SPOKEN}
    hints = {2: ['某某'], 3: []}
    on = {'second_sample': {'rules': {'sample0_empty': True, 'name_candidate': True}}}
    assert listen_obs.second_sample_reason(sample0, [1, 2], {}, hints, on) == 'name_candidate'
    assert listen_obs.second_sample_reason(sample0, [1, 3], {}, hints, on) is None          # the candidate is on a cue not asked
    assert listen_obs.second_sample_reason(sample0, [1, 2], {}, hints, RULES) is None       # off: the same hints change nothing
    assert listen_obs.second_sample_reason(sample0, [1, 2], {}, hints, rules('listen_obs')) is None


def test_where_two_samples_differ():
    one, two = ({'status': 'OK', 'lines': [{'text': t}]} for t in ('我想看海棠花', '我想看海堂花'))
    assert listen_obs.differences(one, one) == []
    assert listen_obs.differences(one, two) == [{'before': '我想看海', 'sample0': '棠', 'sample1': '堂'}]


# ---- the table inside the agents ---------------------------------------------------------------------------------------

class Hearing:
    """The listening pass: counts what it is asked and answers by script(call number, window, deferred) -> (status, lines)."""

    def __init__(self, ctx, script=lambda n, window, defer: ('OK', SPOKEN), delay=0.):
        self.ctx, self.script, self.delay, self.asked, self.lock = ctx, script, delay, [], threading.Lock()

    def __call__(self, _ctx, windows, model, _label, _on_wait=None, defer=True):
        window, = windows
        with self.lock:
            n = len(self.asked)
            self.asked.append({'win': window['win'], 'audio': window['audio'], 'defer': defer, 'slug': model['slug']})
        time.sleep(self.delay)
        status, lines = self.script(n, window, defer)
        if status == 'OK':
            suffix = hashlib.sha256(model['name'].encode()).hexdigest()[:12]
            path = f"{self.ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json"
            self.ctx.adapters.remote.files[path] = json.dumps({'usage': {'totalTokenCount': 11}}).encode()
        return [{'win': window['win'], 'status': status, 'lines': lines, 'slug': model['slug']}]


@pytest.fixture
def clip(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, None)
    monkeypatch.setattr(pb._Agent, 'other_recognisers', lambda self, window: [])

    def agents(script=lambda n, window, defer: ('OK', SPOKEN), delay=0., tags=('', 'b')):
        hearing = Hearing(ctx, script, delay)
        monkeypatch.setattr(pb, '_listen', hearing)
        runs = [pb._Agent(ctx, CUES, CUES, {'cid': 'case'}, 30., tag=tag) for tag in tags]
        for run in runs:
            run.uploaded = True
        return hearing, runs
    return ctx, agents


def ask(cue_ids, model='38m', reason='核对这几句', **more):
    return {'tool': 'listen', 'cue_ids': cue_ids, 'model': model, 'reason': reason, **more}


def results_of(agent):
    return [e for e in agent.trace['events'] if e['event'] == 'listen_result']


def test_three_runs_share_a_hearing_each_keeps_its_own_trace_and_pays_only_for_what_it_heard(clip):
    ctx, agents = clip
    hearing, runs = agents(tags=('', 'b', 'c'))
    for run in runs:
        assert run.tools([ask([2, 1]), ask([1, 2], reason='另一个问题')]) == ''
    assert [h['audio'] for h in hearing.asked] == [[4.25, 22.7]]       # the clip's one block, whichever cue is asked
    first, *others = runs
    assert [e['reused'] for e in results_of(first)] == [False, True] and all(e['reused'] for r in others for e in results_of(r))
    keys = {e['obs_key'] for r in runs for e in results_of(r)}
    assert len(keys) == 1 and {e['sample'] for r in runs for e in results_of(r)} == {0}
    assert [r.trace['total_tokens'] for r in runs] == [11, 0, 0]
    assert all(r.trace['listening_calls'] == {'38m': 2, 'argon': 0} for r in runs)     # the cap counts requests, as before
    reused = results_of(others[0])[0]['result']
    assert reused['window']['triggers'] == [{'reason': '核对这几句', 'cue_ids': [1, 2]}] and 'usage' not in reused
    assert (ctx.clip_dir / 'listen/obs' / f'{next(iter(keys))}.json').is_file()
    assert hearing.asked[0]['win'] == listen_obs.window_name(keys.pop())


def test_the_request_names_cues_a_start_end_or_core_in_it_is_ignored_and_noted(clip):
    _ctx, agents = clip
    hearing, (run, _) = agents()
    assert run.tools([ask([1], start=0., end=30., core=[1., 2.])]) == ''
    assert hearing.asked[0]['audio'] == [4.25, 22.7]
    dispatch, = [e for e in run.trace['events'] if e['event'] == 'listen_dispatch']
    assert dispatch['ignored_request_fields'] == ['start', 'end', 'core'] and dispatch['window']['core'] == [5., 22.]
    run.tools([ask([2])])
    plain = [e for e in run.trace['events'] if e['event'] == 'listen_dispatch'][1]
    assert 'ignored_request_fields' not in plain and plain['sample'] == 0 and len(plain['obs_key']) == 64


def test_a_reused_observation_counts_as_completed_for_the_argon_precondition_of_the_run_that_asked(clip):
    _ctx, agents = clip
    hearing, (a, b) = agents()
    assert a.tools([ask([1])]) == ''
    b.tools([ask([1], 'argon')])
    refused = next(e for e in b.trace['events'] if e['event'] == 'tool_result')
    assert 'requires an overlapping completed' in refused['result']['error']
    assert b.tools([ask([1]), ask([1], 'argon')]) == ''                 # the 3.8 hearing is taken from the table, then argon
    assert [(h['slug'], h['audio']) for h in hearing.asked] == [('38m', [4.25, 22.7]), ('argon', [4.25, 22.7])]
    assert b.trace['completed_listens'][0] == {'start': 4.25, 'end': 22.7, 'model': '38m'}


def test_an_empty_first_sample_gets_a_second_that_the_result_carries_with_where_they_differ(clip):
    _ctx, agents = clip

    def script(n, window, defer):       # the 1st and 3rd hearings are first samples (run a's, then run b's again), the 2nd a second sample
        return ('OK', []) if n in (0, 2) else ('OK', [{'start_s': 0, 'text': '第二份听到了'}])

    hearing, (a, b) = agents(script)
    assert a.tools([ask([1])]) == ''
    assert len(hearing.asked) == 2 and hearing.asked[0]['win'] != hearing.asked[1]['win']
    result, = next(e['result'] for e in a.trace['events'] if e['event'] == 'tool_result')['blocks']
    second = result['second_sample']
    assert second['reason'] == 'sample0_empty' and second['record']['lines'] == [{'start_s': 0, 'text': '第二份听到了'}]
    assert second['differs'] == [{'before': '', 'sample0': '', 'sample1': '第二份听到了'}]
    assert result['record']['lines'] == [] and second['window']['win'] != result['window']['win']
    assert [(e['sample'], e['reused']) for e in results_of(a)] == [(0, False), (1, False)]
    assert a.trace['listening_calls'] == {'38m': 1, 'argon': 0}       # one request; the second sample is the pipeline's own
    assert 'listen_result' not in sent(a.trace['events']) and 'listen_dispatch' not in sent(a.trace['events'])   # the tool result carries both
    b.tools([ask([1])])                                              # the empty one is not stored: heard again; the second is shared
    assert len(hearing.asked) == 3 and [(e['sample'], e['reused']) for e in results_of(b)] == [(0, False), (1, True)]


def test_the_name_rule_asks_for_a_second_sample_only_once_switched_on(clip, tmp_path, monkeypatch):
    _ctx, agents = clip
    found = {'checked_cues': [1], 'hints': [{'id': 1, 'near_names': [{'name': '某某', 'spellings': ['某某']}]}]}
    monkeypatch.setattr(pb._Agent, 'hints', lambda self, ids=None: found)
    hearing, (a, _) = agents()
    a.tools([ask([1])])
    assert len(hearing.asked) == 1                                       # shipped off: heard once, however name-like the cue
    switched = {'second_sample': {'rules': {'sample0_empty': True, 'name_candidate': True}}, 'blocks': TWO_BLOCKS}
    rules_with(tmp_path, monkeypatch, listen_obs=switched)               # a cap of 10 s: cues 1 and 2 are one block, cue 3 another
    hearing, (b, _) = agents()
    b.tools([ask([3])])
    assert len(hearing.asked) == 1                                       # the candidate is on cue 1, not on the cue asked
    found['hints'].append({'id': 3, 'near_names': [{'name': '某某', 'spellings': ['某某']}]})
    b.tools([ask([1, 3])])
    assert len(hearing.asked) == 4                                       # block 1-2 and its second sample, block 3's second sample
    assert [(e['sample'], e['reused']) for e in results_of(b)[-4:]] == [(0, False), (1, False), (0, True), (1, False)]
    both = next(e for e in b.trace['events'] if e['event'] == 'tool_result' and e['request']['cue_ids'] == [1, 3])['result']['blocks']
    assert [x['second_sample']['reason'] for x in both] == ['name_candidate', 'name_candidate']


# ---- the fixed blocks: what a listen hears is the block that holds the asked cues -----------------------------------------

def blocks_of_ask(agent, cue_ids):
    return [(b['cue_ids'], b['asked'], b['audio']) for b in prelisten_dispatch.window_request(
        ask(cue_ids), agent.cut_len, agent.bcut, False, [])[0]]


def test_different_cues_of_one_block_give_one_key_and_one_listening(clip):
    _ctx, agents = clip
    hearing, (run, _) = agents()
    for ids in ([1], [3], [2, 1], [3, 2]):
        assert run.tools([ask(ids)]) == ''
    assert len(hearing.asked) == 1                                       # the clip is one block of 30 s at the lane's cap
    assert len({e['obs_key'] for e in results_of(run)}) == 1 and [e['reused'] for e in results_of(run)] == [False, True, True, True]
    assert {tuple(e['window']['cue_ids']) for e in run.trace['events'] if e['event'] == 'listen_dispatch'} == {(1, 2, 3)}
    assert [e['window']['triggers'][0]['cue_ids'] for e in run.trace['events'] if e['event'] == 'listen_dispatch'] == [[1], [3], [1, 2], [2, 3]]


def test_an_ask_across_two_blocks_is_two_observations_listed_in_time_order(clip, tmp_path, monkeypatch):
    _ctx, agents = clip
    rules_with(tmp_path, monkeypatch, listen_obs={'blocks': TWO_BLOCKS})
    hearing, (run, _) = agents()
    assert run.tools([ask([3, 1])]) == ''
    assert [h['audio'] for h in hearing.asked] == [[4.25, 10.7], [19.25, 22.7]]
    result, = [e['result'] for e in run.trace['events'] if e['event'] == 'tool_result']
    assert [(b['cue_ids'], b['asked'], b['window']['audio']) for b in result['blocks']] == [
        ([1, 2], [1], [4.25, 10.7]), ([3], [3], [19.25, 22.7])]
    assert [b['record']['status'] for b in result['blocks']] == ['OK', 'OK']
    assert [e['event'] for e in run.trace['events'] if e['event'].startswith('listen_')] == [
        'listen_dispatch', 'listen_dispatch', 'listen_result', 'listen_result']
    assert len({e['obs_key'] for e in results_of(run)}) == 2 and run.trace['listening_calls'] == {'38m': 2, 'argon': 0}
    assert run.trace['total_tokens'] == 22


def test_three_runs_asking_different_sentences_of_one_block_hear_it_once(clip):
    _ctx, agents = clip
    hearing, runs = agents(tags=('', 'b', 'c'))
    for run, ids in zip(runs, ([1], [2], [3]), strict=True):
        assert run.tools([ask(ids)]) == ''
    assert len(hearing.asked) == 1
    assert [[e['reused'] for e in results_of(r)] for r in runs] == [[False], [True], [True]]
    assert [r.trace['total_tokens'] for r in runs] == [11, 0, 0]
    for run in runs[1:]:
        entry, = next(e['result'] for e in run.trace['events'] if e['event'] == 'tool_result')['blocks']
        assert 'usage' not in entry and entry['record']['lines'] == SPOKEN       # the same hearing, nobody pays twice


def test_the_blocks_come_from_the_rule_table_through_the_one_entry_point(clip, tmp_path, monkeypatch):
    _ctx, agents = clip
    _hearing, (run, _) = agents()
    assert blocks_of_ask(run, [1, 3]) == [([1, 2, 3], [1, 3], [4.25, 22.7])]
    rules_with(tmp_path, monkeypatch, listen_obs={'blocks': TWO_BLOCKS})
    assert blocks_of_ask(run, [1, 3]) == [([1, 2], [1], [4.25, 10.7]), ([3], [3], [19.25, 22.7])]
    (tmp_path / 'tight').mkdir()
    rules_with(tmp_path / 'tight', monkeypatch, listen_obs={'blocks': {**TWO_BLOCKS, 'cap_s': 1.5}})
    assert [ids for ids, _a, _w in blocks_of_ask(run, [1, 2, 3])] == [[1], [2], [3]]


def test_one_cue_longer_than_the_cap_is_its_own_block_and_is_heard_whole(clip):
    ctx, agents = clip
    long_cues = [{'id': 1, 'start_s': 2., 'end_s': 3., 'text': 'a'}, {'id': 2, 'start_s': 10., 'end_s': 50., 'text': 'b'}]
    hearing, (run, _) = agents()
    run.bcut, run.cut_len = long_cues, 60.
    assert blocks_of_ask(run, [1, 2]) == [([1], [1], [1.25, 3.7]), ([2], [2], [9.25, 50.7])]
    assert run.tools([ask([2])]) == '' and [h['audio'] for h in hearing.asked] == [[9.25, 50.7]]


# ---- usage: each observation's usage is in exactly one trace, charged when its listen_result is recorded ----------------------

def table_usage(ctx):
    docs = [json.loads(p.read_text()) for p in sorted((ctx.clip_dir / 'listen/obs').glob('*.json'))]
    return sum(d['result']['usage']['totalTokenCount'] for d in docs), [d['usage_recorded'] for d in docs]


def test_the_usage_of_all_runs_together_is_the_usage_of_the_tables_observations(clip, tmp_path, monkeypatch):
    ctx, agents = clip
    rules_with(tmp_path, monkeypatch, listen_obs={'blocks': TWO_BLOCKS})
    _hearing, runs = agents(lambda n, window, defer: ('OK', []) if n == 0 else ('OK', SPOKEN), tags=('', 'b', 'c'))
    for run, ids in zip(runs, ([1, 3], [3, 2], [1]), strict=True):          # block 1-2 and block 3, asked in turn; the first sample empty once
        assert run.tools([ask(ids)]) == ''
    total, recorded = table_usage(ctx)
    assert total == 33 and all(recorded)                                    # the empty first sample is not stored: its usage stays with its own trace
    assert sum(r.trace['total_tokens'] for r in runs) == 44                 # 4 hearings of 11: the empty first sample and the three stored
    paid = [e['result']['usage']['totalTokenCount'] for r in runs for e in results_of(r) if not e['reused']]
    assert sum(paid) == 44 and [e['reused'] for r in runs for e in results_of(r)].count(True) == 2


def test_only_one_claim_of_an_observations_usage_wins_whoever_comes_first(tmp_path):
    calls, listen = counted([ok()])
    lock, path = threading.Lock(), tmp_path / 'k.json'
    listen_obs.hear(path, lock, listen)
    assert json.loads(path.read_text())['usage_recorded'] is False
    start, won = threading.Barrier(4), []

    def claim():
        start.wait()
        won.append(listen_obs.claim(path, lock))

    threads = [threading.Thread(target=claim) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(won) == [False, False, False, True] and json.loads(path.read_text())['usage_recorded'] is True
    assert listen_obs.hear(path, lock, listen)[2] is True and len(calls) == 1      # claiming leaves the observation as it was


def test_an_error_that_is_not_a_suspension_leaves_the_trace_and_the_table_as_they_were(clip, tmp_path, monkeypatch):
    ctx, agents = clip
    rules_with(tmp_path, monkeypatch, listen_obs={'blocks': TWO_BLOCKS})

    class Broken(RuntimeError):
        pass

    def script(n, window, defer):
        if n == 1:                      # the second block
            raise Broken('the host went away')
        return 'OK', SPOKEN

    _hearing, (run, _) = agents(script)
    with pytest.raises(Broken):
        run.tools([ask([3, 1])])
    on_disk = json.loads(run.path.read_text())
    assert run.trace['total_tokens'] == 0 and on_disk['total_tokens'] == 0 and not results_of(run)
    assert [e['event'] for e in on_disk['events']][-3:] == ['tool_request', 'listen_dispatch', 'listen_dispatch']
    assert table_usage(ctx) == (11, [False])         # what the first block heard is the table's, charged to no trace yet


def test_the_token_cap_is_checked_where_the_usage_is_charged(clip, monkeypatch):
    _ctx, agents = clip
    _hearing, (a, b) = agents()
    monkeypatch.setattr(pb, 'MAX_TOTAL_TOKENS', 11)
    assert a.tools([ask([1])]) == 'CPA_AGENT_TOKEN_CAP'                     # recorded, and the charge reaches the cap
    assert [e['reused'] for e in results_of(a)] == [False] and a.trace['total_tokens'] == 11
    assert b.tools([ask([1])]) == '' and b.trace['total_tokens'] == 0       # a reused observation is charged to nobody


def test_a_pending_key_is_settled_once_and_every_run_that_asked_sees_it_settled(clip):
    _ctx, agents = clip

    def script(n, window, defer):
        return ('PENDING', []) if defer else ('OK', SPOKEN)

    hearing, (a, b) = agents(script)
    a.tools([ask([1])])
    b.tools([ask([1])])
    assert [h['defer'] for h in hearing.asked] == [True, True]          # both were told to come back
    pending, = playbook_listen.pending_windows(a.trace['events'])
    assert pending[1:] == ('38m', results_of(a)[0]['obs_key'], 0)
    assert playbook_listen.settle_pending(a) == (True, '')
    assert playbook_listen.settle_pending(b) == (True, '')
    assert [h['defer'] for h in hearing.asked] == [True, True, False]   # one settling hearing, waited for
    for run, reused in ((a, False), (b, True)):
        settled = results_of(run)[-1]
        assert settled['reused'] is reused and settled['result']['record']['status'] == 'OK'
        assert playbook_listen.pending_windows(run.trace['events']) == []
    assert b.trace['total_tokens'] == 0 and a.trace['total_tokens'] == 11


def test_two_runs_asking_at_once_cause_one_listen(clip):
    _ctx, agents = clip
    hearing, runs = agents(delay=.05)
    threads = [threading.Thread(target=run.tools, args=([ask([1, 2])],)) for run in runs]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(hearing.asked) == 1 and sorted(e['reused'] for r in runs for e in results_of(r)) == [False, True]


def test_a_failed_listening_is_not_kept_for_the_next_run(clip):
    ctx, agents = clip
    hearing, (a, b) = agents(lambda n, window, defer: ('ERROR', []) if n == 0 else ('OK', SPOKEN))
    a.tools([ask([1])])
    b.tools([ask([1])])
    assert len(hearing.asked) == 2 and [e['reused'] for e in results_of(b)] == [False]
    assert len(list((ctx.clip_dir / 'listen/obs').glob('*.json'))) == 1


# ---- item 7: what a text call sends only grows -------------------------------------------------------------------------

def sent(events):
    """What `ask` puts in the prompt for a text call sent after `events`."""
    return prelisten_dispatch.prompt_events(events)


def call_points(agent, steps):
    """The events as they are each time a text call is sent: a text call comes after every tool request has its result."""
    points = []
    for step in steps:
        points.append(list(agent.trace['events']))
        agent.event('cpa_dispatch', call_id=f"agent-{len(points):03d}")
        agent.event('cpa_result', call_id=f"agent-{len(points):03d}", response='{}', rc=0)
        step(agent)
    points.append(list(agent.trace['events']))
    return points


SCRIPTS = [lambda n, window, defer: ('OK', SPOKEN),
           lambda n, window, defer: ('OK', []),                                   # every first sample empty: second samples too
           lambda n, window, defer: ('PENDING', []) if defer else ('OK', SPOKEN)]


@pytest.mark.parametrize('script', SCRIPTS, ids=['spoken', 'empty', 'pending'])
def test_what_each_text_call_sends_is_what_the_one_before_sent_plus_more(clip, script):
    _ctx, agents = clip
    hints = {'note': 'n', 'checked_cues': [1, 2], 'hints': [{'id': 1, 'near_names': []}]}

    def hint_lookup(agent):
        agent.event('tool_request', request={'tool': 'hints', 'cue_ids': [1, 2]})
        agent.event('tool_result', request={'tool': 'hints', 'cue_ids': [1, 2]}, result=hints)

    steps = [lambda a: a.tools([ask([1, 2]), {'tool': 'compare', 'cue_ids': [1]}]),
             lambda a: a.tools([ask([2, 1], reason='再问一次'), ask([1, 2], 'argon')]),         # reused, then argon
             hint_lookup,
             lambda a: a.event('draft_recorded', instruction='自查', hints=hints),               # the same hints as the lookup's
             lambda a: a.tools([ask([3], 'argon'), ask([3])]),                                     # refused, then 3.8
             lambda a: a.event('protocol_error', error='x')]
    hearing, (run, *_rest) = agents(script)
    points = call_points(run, steps)
    assert len(hearing.asked) >= 2 and len(points) == len(steps) + 1
    for before, after in zip(points, points[1:]):
        assert sent(after).startswith(sent(before)[:-1])
    assert any(e['event'] == 'listen_dispatch' for e in points[-1]) and 'HINTS_SENT' not in sent(points[-1])
    assert prelisten_dispatch.HINTS_SENT in sent(points[-1])


def test_a_request_still_waiting_for_its_result_is_the_one_case_that_does_not_grow(clip):
    """Why the property holds only where a text call is sent: a request sent before its result is carried by that result."""
    _ctx, agents = clip
    _hearing, (run, *_rest) = agents()
    run.event('tool_request', request=ask([1]))
    pending = list(run.trace['events'])
    run.tools([ask([1])])
    assert not sent(list(run.trace['events'])).startswith(sent(pending)[:-1])


# ---- a trace the code before this change left on disk ---------------------------------------------------------------------

OLD_TOOL_TEXT = '{"tool":"listen","start":0.0,"end":8.0,"core":[1.0,7.0],"cue_ids":[1,2]'


@pytest.mark.parametrize('status', ['RUNNING', 'COMPLETE'])
def test_a_trace_of_the_old_listening_is_put_aside_and_the_step_starts_again(tmp_path, monkeypatch, status):
    """The agent's prompt carries the listen tool's description and the trace's `input_sha256` hashes the prompt: a clip
    stopped halfway by the code before (windows named AG0001, no obs_key, a window still PENDING) is another input, so the
    new code archives its trace as `.stale-1` and begins a new conversation; it never reads the old events."""
    from agent_fakes import AgentCpa, answer_rows
    from src.autoslice.manual_lane import step3_subtitles
    from test_step3_listen_error import context

    rows = answer_rows([{'id': 'd001', 'state': 'ADOPT', 'final_text': '结果', 'confidence': '高', 'affects_meaning': False}])
    cpa = AgentCpa([], answers=[{'action': 'plan', 'doubts': [], 'tools': [ask([1])]},
                                {'action': 'draft', 'rows': rows}, {'action': 'final', 'self_check': '复查', 'rows': rows}])
    ctx = context(tmp_path, monkeypatch, cpa)
    old_window = {'win': 'AG0001', 'audio': [0., 2.], 'core': [0., 2.], 'cue_ids': [1], 'tempo': 1.,
                  'triggers': [{'reason': '核对', 'cue_ids': [1]}]}
    old_request = {'tool': 'listen', 'start': 0, 'end': 2, 'cue_ids': [1], 'reason': '核对', 'model': '38m'}
    events = [{'event': 'tool_request', 'request': old_request},
              {'event': 'listen_dispatch', 'window': old_window, 'model': '38m'},
              {'event': 'listen_result', 'result': {'window': old_window, 'record': {'status': 'PENDING', 'lines': []},
                                                    'usage': None, 'usage_unavailable_on_error': True}},
              {'event': 'tool_result', 'request': old_request, 'result': {'window': old_window, 'record': {'status': 'PENDING'}}}]
    trace = {'input_sha256': 'sha256-of-the-prompt-with-the-old-tool-description', 'events': events, 'text_calls': 1,
             'tool_calls': 1, 'listening_calls': {'38m': 1, 'argon': 0}, 'total_tokens': 10, 'status': status}
    path = ctx.clip_dir / 'subs/agent-trace.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trace), encoding='utf-8')
    hearing = Hearing(ctx)
    monkeypatch.setattr(pb, '_listen', hearing)

    assert step3_subtitles._step3_body(ctx).ok
    assert json.loads((ctx.clip_dir / 'subs/agent-trace.stale-1.json').read_text()) == trace     # kept as it was
    new = json.loads(path.read_text())
    assert new['status'] == 'COMPLETE' and new['input_sha256'] != trace['input_sha256']
    assert not any(e.get('window', {}).get('win') == 'AG0001' for e in new['events'] if e['event'] == 'listen_dispatch')
    assert [h['win'] for h in hearing.asked] == [listen_obs.window_name(next(e['obs_key'] for e in new['events']
                                                                              if e['event'] == 'listen_dispatch'))]


def test_the_prompt_the_trace_is_identified_by_no_longer_describes_the_old_listen_request(clip):
    """What makes the test above true of every trace written before: the tool description is part of the input."""
    _ctx, agents = clip
    _hearing, (run, _) = agents()
    assert '"tool":"listen","cue_ids":[1,2]' in run.base_prompt and OLD_TOOL_TEXT not in run.base_prompt
