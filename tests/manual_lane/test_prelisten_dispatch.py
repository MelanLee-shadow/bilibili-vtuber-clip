"""Exercise subtraction before Gemini with normal step 3 and fake external providers."""

import hashlib
import json

import pytest

from fakes import rules_with
from test_playbook_vote import _TaggedCpa, _clip
from src.autoslice.manual_lane import playbook_step3 as pb, prelisten_dispatch as plan, prelisten_screen, step3_subtitles
from src.autoslice.manual_lane.srt_text import format_srt


def cue(i, start, end, text):
    return {'id': i, 'start_s': start, 'end_s': end, 'text': text}


def sight(i, start, end, text):
    return {'cue_ids': [i], 'start': start, 'end': end, 'text': text}


def request(audio, core, ids, reason='精听这几句具体说了什么', **more):
    return {'tool': 'listen', 'start': audio[0], 'end': audio[1], 'core': core, 'cue_ids': ids,
            'model': '38m', 'reason': reason, **more}


def _resolve(req, raw, a, j=None):
    jy = j if j is not None else a
    screen = [r for w in raw if (r := plan._validate(w, a, jy, 20)) is not None]
    return plan.resolve(req, [req['start'], req['end']], req['core'], screen, a, jy)


def test_legacy_words_use_only_matching_time_and_both_independent_texts():
    a = [cue(3, 1., 3., '请进燕台。'), cue(4, 5., 7., '请进燕台。')]
    raw = [sight(3, 1.2, 2.8, '请进燕台')]
    req = request([1.1, 2.9], [1.3, 2.7], [3])
    decision = _resolve(req, raw, a)
    assert decision['reason'] == 'same_time_screen_words'
    assert decision['requested_audio_s'] == 1.8 and decision['requested_core'] == [1.3, 2.7]
    assert decision['screen'][0]['text'] == '请进燕台'
    assert _resolve(request([5., 7.], [5.2, 6.8], [4]), raw, a) is None
    assert _resolve(request([5., 7.], [5.2, 6.8], [3]), raw, a) is None
    assert _resolve(req, raw, a, [cue(3, 1., 3., '请进烟台。')]) is None
    assert _resolve(req, raw, a, [cue(3, 5., 7., '请进燕台。')]) is None


@pytest.mark.parametrize('reason', [
    '听清是否有主播在跟读', '听清台词，以及有没有叠声', '听清字词和发音', '听清句末有几次重复',
    '核对字幕停顿和边界', '字幕是不是一直念了两遍', '核对是谁在说字幕中的词', '核对字幕是否念弹幕',
    '听一下背景声', '听清字幕以外那句有没有漏听', f'听清{plan.channel.profile().short_name}说的原文',
    '核对人名音节', '复听口播与录音的分离情况', '听清分开对白后能否听到两句', '核听留删',
    '核对是否漏掉一句字幕', '核对背景歌词', '听清背景音乐', '歌词核听删留',
])
def test_sound_questions_stay_unchanged_even_with_covered_text(reason):
    a = [cue(1, 1., 3., '开门见山')]
    raw = [sight(1, 1., 3., '开门见山')]
    req = request([1., 3.], [1.2, 2.8], [1], reason)
    assert _resolve(req, raw, a) is None
    assert _resolve(dict(req, purpose='words'), raw, a) is None


@pytest.mark.parametrize('reason', ['核对「海棠」的人名写法', '核对这句歌词的原文', '核对口播字词'])
def test_unqualified_lyric_or_dialogue_wording_still_uses_screen_evidence(reason):
    a = [cue(1, 1., 3., '我想看海棠')]
    raw = [sight(1, 1., 3., '我想看海棠')]
    req = request([1., 3.], [1.2, 2.8], [1], reason)
    assert _resolve(req, raw, a) is not None


def test_optional_intent_does_not_override_protection_and_legacy_format_remains_valid():
    a = [cue(1, 1., 3., '开门见山')]
    raw = [sight(1, 1., 3., '开门见山')]
    req = request([1., 3.], [1.2, 2.8], [1], '核对这句', purpose='words')
    assert _resolve(req, raw, a) is not None
    assert _resolve(dict(req, force_audio=True), raw, a) is None
    assert _resolve(dict(req, model='argon'), raw, a) is None
    assert _resolve(dict(req, reason='核对这句和旁边的接话'), raw, a) is None
    assert _resolve(dict(req, reason='看一下这里', purpose=None), raw, a) is None
    req.pop('core')
    assert plan.window_request(req, 20, a, False, [])[0][0]['core'] == [1., 3.]


def test_words_on_screen_for_only_part_of_the_asked_cues_or_with_a_gap_do_not_answer_them():
    a = [cue(1, 0., 1., '先开场'), cue(2, 1., 3., '明天再来'), cue(3, 3., 4., '还有一句')]
    assert _resolve(request([0., 4.], [0., 4.], [1, 2, 3]), [sight(2, 1., 3., a[1]['text'])], a) is None
    two_shots = [sight(2, 1., 1.8, a[1]['text']), sight(2, 2.2, 3., a[1]['text'])]
    assert _resolve(request([1., 3.], [1., 3.], [2]), two_shots, a) is None


def test_same_mixed_cue_only_answers_one_matching_spelling_question():
    a = [cue(1, 1., 4., '走过长安街，欸这里好看')]
    j = [cue(8, 1., 2.5, '走过长安街'), cue(9, 2.5, 4., '欸这里好看')]
    raw = [sight(1, 1.2, 2.4, '走过长安街')]
    spelling = request([1.3, 2.3], [1.4, 2.1], [1], '核对「长安」的写法')
    assert _resolve(spelling, raw, a, j) is not None
    assert _resolve(dict(spelling, reason='核对「常安」的写法'), raw, a, j) is None
    assert _resolve(dict(spelling, reason='精听这几句具体说了什么'), raw, a, j) is None
    assert _resolve(request([1., 4.], [1., 4.], [1]), raw, a, j) is None


def test_column_scope_only_answers_one_spelling_target_and_never_claims_full_audio():
    a = [cue(1, 0., 3., '这是长安街'), cue(2, 3.1, 5., '还有下半句')]
    raw = [dict(sight(1, .1, 2.9, a[0]['text']), scope='column')]
    validated = plan._validate(raw[0], a, a, 5)
    assert validated['scope'] == 'column' and not validated['full']
    assert plan.prompt_addendum([validated], 'prompt') == ''
    exact = request([.4, 1.2], [.5, 1.1], [1], '只核对「长安」的写法。')
    got = _resolve(exact, raw, a)
    assert got['column_spelling'] == '长安' and got['reason'] == 'same_time_column_spelling'
    assert got['screen'][0]['scope'] == 'column' and got['screen'][0]['text'] == '这是长安街'
    event = {'event': 'tool_result', 'request': exact,
             'result': {'blocks': [{'cue_ids': [1, 2], 'asked': [1], 'record': {'status': 'SCREEN_TEXT_ALREADY_VERIFIED'},
                                    'prelisten': got}]}}
    compact = json.loads(plan.prompt_events([event]))[0]['result']['blocks'][0]['screen_words']
    assert compact == {'字词': '长安', '范围': '仅单栏写法'}
    assert _resolve(dict(exact, reason='听清这句具体说了什么'), raw, a) is None
    assert _resolve(dict(exact, reason='核对「长安」的写法和下一句'), raw, a) is None
    assert _resolve(dict(exact, reason='核对「长安」的写法及是否跟读'), raw, a) is None
    assert _resolve(dict(exact, reason='核对「长安」或「常安」的写法'), raw, a) is None
    assert _resolve(dict(exact, end=3.), raw, a) is None
    assert _resolve(request([0., 5.], [.2, 4.8], [1, 2]), raw, a) is None
    assert _resolve(request([3.2, 4.8], [3.3, 4.7], [2], exact['reason']), raw, a) is None


def test_actual_851_before_listening_keeps_timed_moss_interjection(tmp_path, monkeypatch):
    # Preserved source inputs: same cut's bcut.srt, jianying.srt, witness/out and frame receipt.
    # `other_recognitions` expresses the two witness clocks to two decimal places.
    visible = '有请我们的调解员入场'
    bcut = [cue(53, 132.37, 133.33, '请坐请坐'), cue(54, 133.33, 135.33, visible)]
    jianying = [cue(54, 132.28, 133.36, '请坐请坐'), cue(55, 133.36, 134.96, visible)]
    others = {'mai': [cue(1, 132.42, 135., '请坐，请坐。有请我们的调解员入场。')],
              'moss': [cue(1, 132.45, 133.25, '请坐'), cue(2, 132.62, 133.22, '这个'),
                       cue(3, 133.25, 134.82, visible), cue(4, 134.02, 135.02, '这个歌')]}
    ctx = _clip(tmp_path, monkeypatch, None)
    ctx.session['participants'] = [[plan.channel.HOST]]
    monkeypatch.setattr(prelisten_screen, 'prepare', lambda *_: [sight(54, 133.627, 134.693, visible)])
    screen = plan.prepare(ctx, bcut, jianying, {}, 220.24, [], others=others)
    observed, = screen
    assert observed['text'] == visible and not observed['full']
    assert observed['extra_asr'] == {'provider': 'moss', 'start_s': 134.02, 'end_s': 135.02, 'text': '这个歌'}
    prompt = plan.prompt_addendum(screen, '方法')
    assert '整句片段：无' in prompt and '其他转写疑有额外说话，照常听：54' in prompt
    audio, core = [133.7, 134.65], [133.8, 134.6]
    assert plan.resolve(request(audio, core, [54]), audio, core, screen, bcut, jianying) is None
    assert plan.resolve(request(audio, core, [54], '只核对「调解员」的写法'), audio, core, screen, bcut, jianying) is None
    no_extra = plan.prepare(ctx, bcut, jianying, {}, 220.24, [], others={'mai': others['mai']})
    assert no_extra[0]['full'] and 'extra_asr' not in no_extra[0]
    assert plan.resolve(request(audio, core, [54]), audio, core, no_extra, bcut, jianying) is not None


def test_extra_asr_distinguishes_new_words_from_alternate_writing_and_adjacent_lines():
    a = [cue(1, 1., 3., '门口可以登记'), cue(2, 3.1, 4., '左边请排队')]
    screen = plan._validate(sight(1, 1.15, 2.85, '门口可以登记'), a, a, 5)
    anchor = cue(1, 1., 3., '门口可以登记')
    alt_wording = cue(2, 1.15, 2.85, '入口可以注册')
    typo = cue(3, 1.15, 2.85, '门囗可以登记')
    joined = cue(4, 1.15, 2.85, '门口可以登记等我一下')
    close_neighbor = cue(5, 2.78, 4., '左边请排队')
    assert plan._extra_asr(screen, a, a, {'moss': [alt_wording], 'mai': [anchor]}) is None
    assert plan._extra_asr(screen, a, a, {'moss': [anchor, typo]}) is None
    assert plan._extra_asr(screen, a, a, {'moss': [anchor, close_neighbor]}) is None
    assert plan._extra_asr(screen, a, a, {'moss': [], 'mai': None}) is None
    assert plan._extra_asr(screen, a, a, {'moss': [joined]})['text'] == joined['text']


@pytest.mark.parametrize('extra_asr', [False, True])
def test_three_ordinary_agents_reuse_evidence_and_only_send_actual_audio(tmp_path, monkeypatch, extra_asr):
    # The screen skips a hearing only where the audio stays within 0.35 s of the on-screen words; the production margins
    # (0.75 s / 0.70 s around the asked cues) are wider, so this test narrows them.
    rules_with(tmp_path, monkeypatch, listen_obs={'margin_before_s': .3, 'margin_after_s': .3})
    source = [cue(1, 0., 2., '确证了这一句')]
    requests = [request([.2, 1.8], [.3, 1.7], [1]), request([0., 2.], [.3, 1.7], [1], '听清有无插话')]
    cpa = _TaggedCpa({'': source[0]['text'], 'b': source[0]['text'], 'c': source[0]['text']}, tools=requests)
    ctx = _clip(tmp_path, monkeypatch, cpa)
    ctx.session['participants'] = [[plan.channel.HOST]]
    for name in ('bcut', 'jianying'):
        (ctx.clip_dir / f'asr/{name}.srt').write_text(format_srt(source), encoding='utf-8')
    prepared, sent = [], []

    def prepare(*args):
        prepared.append(args)
        receipt = ctx.clip_dir / 'subs/prelisten-screen/receipt.json'
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps({'stamp': 'case', 'status': 'complete',
                                       'calls': [{'kind': 'screen', 'model': 'fixture', 'usage': {'total_tokens': 2}}]}))
        return [sight(1, 0., 2., source[0]['text'])]

    def hear(ctx, windows, model, _label, _on_quota_wait=None):
        window, = windows
        sent.append(window)
        suffix = hashlib.sha256(model['name'].encode()).hexdigest()[:12]
        path = f"{ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json"
        ctx.adapters.remote.files[path] = json.dumps({'usage': {'totalTokenCount': 11}}).encode()
        return [{'win': window['win'], 'status': 'OK', 'lines': [{'start_s': 0, 'text': '听到的话'}]}]

    monkeypatch.setattr(prelisten_screen, 'prepare', prepare)
    monkeypatch.setattr(pb, '_listen', hear)
    if extra_asr:
        monkeypatch.setattr(pb, 'other_recognitions', lambda _ctx: {'moss': [*source, cue(2, .6, 1.2, '画面真美')]})
    outcome = step3_subtitles._step3_body(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    assert len(prepared) == 1
    asked = 2 if extra_asr else 1       # the first request is answered from the screen unless another recogniser heard more
    assert [w['audio'] for w in sent] == [[0., 2.3]]    # both requests ask for cue 1: one hearing, shared by the three runs
    assert sent[0]['win'].startswith('AG') and len(sent[0]['win']) == 66
    assert {tag: len(calls) for tag, calls in cpa.calls_by_tag.items()} == {'': 3, 'b': 3, 'c': 3}
    assert len(set(cpa.routes)) == 1
    assert [c['call_id'] for c in outcome.cpa if c.get('purpose') == 'prelisten-screen'] == ['prelisten-screen-case-1']
    for tag in ('', '.b', '.c'):
        trace = json.loads((ctx.clip_dir / f'subs/agent-trace{tag}.json').read_text())
        assert trace['status'] == 'COMPLETE' and trace['listening_calls'] == {'38m': asked, 'argon': 0}
        assert trace['prelisten_prompt_chars'] < 230
        first, = next(e['result'] for e in trace['events'] if e['event'] == 'tool_result')['blocks']
        if extra_asr:
            assert trace['prelisten'][0]['extra_asr']['text'] == '画面真美' and first['record']['status'] == 'OK'
        else:
            assert first['record']['status'] == 'SCREEN_TEXT_ALREADY_VERIFIED' and 'usage' not in first
        assert trace['completed_listens'] == [{'start': 0., 'end': 2.3, 'model': '38m'}] * asked
    assert step3_subtitles._step3_body(ctx).ok
    assert len(prepared) == 1 and len(sent) == 1 and len(cpa.routes) == 9
    assert '确证了这一句' in (ctx.clip_dir / 'subs/final.srt').read_text()


def test_resume_fails_safe_and_confirmed_single_person_is_required(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, None)
    a = [cue(1, 0, 2, '开门见山')]

    def do_not_run(*_args):
        pytest.fail('screen prep must not run for this clip')

    monkeypatch.setattr(prelisten_screen, 'prepare', do_not_run)
    path = ctx.clip_dir / 'legacy.json'
    assert plan.prepare(ctx, a, a, {}, 2, [path]) == []
    ctx.session['participants'] = [[plan.channel.HOST], ['嘉宾']]
    assert plan.prepare(ctx, a, a, {}, 2, [path]) == []
    ctx.session['participants'] = [[plan.channel.HOST]]
    path.write_text('{"status":"RUNNING"}')
    assert plan.prepare(ctx, a, a, {}, 2, [path]) == []
    path.write_text('{broken')
    assert plan.prepare(ctx, a, a, {}, 2, [path]) == []


def _screened_agent(tmp_path, monkeypatch, rough, seen, *, margin=.3):
    """An agent over `rough` whose screen has read the words of the cues in `seen` ((cue index, start, end) of the screen),
    and the list of the audio its listening pass was asked for."""
    rules_with(tmp_path, monkeypatch, listen_obs={'margin_before_s': margin, 'margin_after_s': margin})   # see the test above
    ctx = _clip(tmp_path, monkeypatch, None)
    screen = [plan._validate(sight(i, a, b, rough[i - 1]['text']), rough, rough, rough[-1]['end_s']) for i, a, b in seen]
    agent = pb._Agent(ctx, rough, rough, {'cid': 'case'}, rough[-1]['end_s'], screen=screen,
                      screen_prompt=plan.prompt_addendum(screen, 'test'))
    paid = []

    def hear(window, model, slug, wait=False):
        paid.append(window['audio'])
        suffix = hashlib.sha256(model['name'].encode()).hexdigest()[:12]
        path = f"{ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json"
        ctx.adapters.remote.files[path] = b'{"usage":{"totalTokenCount":13}}'
        return [{'win': window['win'], 'status': 'OK', 'lines': [{'start_s': 0, 'text': '听到的话'}]}]

    monkeypatch.setattr(agent, 'records', hear)
    return ctx, agent, screen, paid


def test_a_block_is_heard_whole_or_not_at_all_and_a_skip_is_free_quota_accounting_and_resume(tmp_path, monkeypatch):
    rough = [cue(1, 0., 2., '早上我们去买菜'), cue(2, 2.5, 5., '现在说另一件事')]          # one block of the clip
    ctx, agent, screen, paid = _screened_agent(tmp_path, monkeypatch, rough, [(1, 0., 2.)])
    skip = request([.2, 1.8], [.3, 1.7], [1])        # the screen has cue 1 whole: asked alone, it is answered, though the block holds cue 2
    whole = request([.0, 5.], [.1, 4.9], [1, 2])     # cue 2 is not on the screen: the block is heard, all of it
    assert agent.tools([skip, whole]) == ''
    assert paid == [[0., 5.]] and agent.trace['total_tokens'] == 13 and agent.trace['listening_calls'] == {'38m': 1, 'argon': 0}
    assert agent.trace['completed_listens'] == [{'start': 0., 'end': 5., 'model': '38m'}]
    dispatch, = [e for e in agent.trace['events'] if e['event'] == 'listen_dispatch']
    assert dispatch['window']['audio'] == [0., 5.] and 'prelisten' not in dispatch      # nothing of the screen is in what is heard
    first, second = [e['result']['blocks'] for e in agent.trace['events'] if e['event'] == 'tool_result']
    assert [(b['cue_ids'], b['asked'], b['record']['status']) for b in first] == [([1, 2], [1], 'SCREEN_TEXT_ALREADY_VERIFIED')]
    assert first[0]['prelisten']['requested_audio'] == [0., 2.3] and 'usage' not in first[0] and 'window' not in first[0]
    assert [(b['cue_ids'], b['asked'], b['record']['status']) for b in second] == [([1, 2], [1, 2], 'OK')]
    assert 'screen_words' in plan.prompt_events(agent.trace['events']) and 'requested_audio' not in plan.prompt_events(agent.trace['events'])
    old = json.loads(agent.path.read_text())
    resumed = pb._Agent(ctx, rough, rough, {'cid': 'case'}, 5., screen=screen, screen_prompt=plan.prompt_addendum(screen, 'test'))
    assert resumed.resume(old) and resumed.trace['total_tokens'] == 13 and paid == [[0., 5.]]
    resumed.trace['completed_listens'] = []
    with pytest.raises(ValueError, match='overlapping completed'):
        resumed.listening(dict(skip, model='argon'))
    stored = next(e for e in old['events'] if e['event'] == 'tool_result')['result']['blocks'][0]
    stored['prelisten']['requested_audio'][0] = 1.
    assert not resumed.resume(old)                      # an edited screen decision cannot stand in for a hearing


def test_one_block_asked_by_different_sentences_on_a_clip_with_screen_words_is_one_key_and_one_hearing(tmp_path, monkeypatch):
    rough = [cue(1, 0., 2., '早上我们去买菜'), cue(2, 2.5, 5., '现在说另一件事'), cue(3, 5.5, 8., '最后一句话')]
    _ctx, agent, _screen, paid = _screened_agent(tmp_path, monkeypatch, rough, [(1, 0., 2.)])
    assert agent.tools([request([2.2, 5.3], [2.5, 5.], [2]), request([2.2, 8.], [2.5, 8.], [2, 3]),
                        request([0., 8.], [0., 8.], [1, 2, 3])]) == ''
    assert paid == [[0., 8.]]                           # three asks, three sets of cues, one window: the block
    keys = {e['obs_key'] for e in agent.trace['events'] if e['event'] == 'listen_dispatch'}
    assert len(keys) == 1 and agent.trace['total_tokens'] == 13


def test_dialogue_the_screen_confirmed_only_at_the_edge_of_a_block_does_not_shorten_what_is_heard(tmp_path, monkeypatch):
    rough = [cue(1, 0., 2.8, '原来你已经在这里了'), cue(2, 3., 5., '还有一句'), cue(3, 5.1, 8., '我们下次见吧')]
    _ctx, agent, _screen, paid = _screened_agent(tmp_path, monkeypatch, rough, [(1, .2, 2.6), (3, 5.3, 7.8)], margin=.2)
    assert agent.tools([request([0., 8.], [.1, 7.9], [1, 2, 3])]) == ''
    assert paid == [[0., 8.]]                           # the edges are on the screen, the middle is not: heard whole, no crop
    assert 'prelisten' not in next(e for e in agent.trace['events'] if e['event'] == 'listen_dispatch')


def test_a_block_the_screen_covers_is_skipped_and_the_one_beside_it_is_heard_in_time_order(tmp_path, monkeypatch):
    rules_with(tmp_path, monkeypatch, listen_obs={'margin_before_s': .3, 'margin_after_s': .3,
                                                  'blocks': {'cap_s': 3, 'min_s': 1, 'source': 'a test: one cue a block'}})
    ctx = _clip(tmp_path, monkeypatch, None)
    rough = [cue(1, 0., 2., '早上我们去买菜'), cue(2, 2.5, 5., '现在说另一件事')]
    screen = [plan._validate(sight(1, 0., 2., '早上我们去买菜'), rough, rough, 5)]
    agent = pb._Agent(ctx, rough, rough, {'cid': 'case'}, 5, screen=screen, screen_prompt=plan.prompt_addendum(screen, 'test'))
    paid = []

    def hear(window, model, slug, wait=False):
        paid.append(window['audio'])
        suffix = hashlib.sha256(model['name'].encode()).hexdigest()[:12]
        path = f"{ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json"
        ctx.adapters.remote.files[path] = b'{"usage":{"totalTokenCount":13}}'
        return [{'win': window['win'], 'status': 'OK', 'lines': [{'start_s': 0, 'text': '听到的话'}]}]

    monkeypatch.setattr(agent, 'records', hear)
    assert agent.tools([request([.2, 1.8], [.3, 1.7], [1]), request([0., 5.], [.1, 4.9], [2, 1])]) == ''
    first, both = [e['result'] for e in agent.trace['events'] if e['event'] == 'tool_result']
    assert [b['cue_ids'] for b in first['blocks']] == [[1]] and first['blocks'][0]['record']['status'] == 'SCREEN_TEXT_ALREADY_VERIFIED'
    assert [(b['cue_ids'], b['asked']) for b in both['blocks']] == [([1], [1]), ([2], [2])]      # time order, not the order asked
    assert [b['record']['status'] for b in both['blocks']] == ['SCREEN_TEXT_ALREADY_VERIFIED', 'OK']
    assert 'screen_words' in plan.prompt_events(agent.trace['events']) and 'requested_audio' not in plan.prompt_events(agent.trace['events'])
    assert paid == [[2.2, 5.]] and agent.trace['listening_calls'] == {'38m': 1, 'argon': 0}      # skipped blocks are not listening calls
    assert [e['window']['cue_ids'] for e in agent.trace['events'] if e['event'] == 'listen_dispatch'] == [[2]]
    assert pb._Agent(ctx, rough, rough, {'cid': 'case'}, 5, screen=screen, screen_prompt=plan.prompt_addendum(screen, 'test')
                     ).resume(json.loads(agent.path.read_text()))


def _listen_pair(win, lines):
    window = {'win': win, 'audio': [0., 4.], 'core': [.1, 3.9], 'cue_ids': [1]}
    result = {'window': window, 'record': {'win': win, 'status': 'OK', 'lines': lines}, 'usage': {'totalTokenCount': 9},
              'receipt': None}
    return ({'event': 'listen_result', 'result': result},
            {'event': 'tool_result', 'request': {'tool': 'listen', 'start': 0., 'end': 4.},
             'result': {'blocks': [{'cue_ids': [1], 'asked': [1], **result}]}})


def test_one_thing_is_sent_once_and_every_piece_of_it_is_still_sent():
    """Input-size diagnosis 2010-06-09: a tool request its result repeats, a listening dispatch and listening result
    their listen tool result repeats in full, and self-check hints identical to an earlier hints tool result, were sent
    twice every round.  Each is sent once now; what nothing later carries is sent as it is."""
    heard, told = _listen_pair('W1', ['她说长安'])
    request = {'event': 'tool_request', 'request': told['request']}
    dispatch = {'event': 'listen_dispatch', 'window': told['result']['blocks'][0]['window'], 'model': '38m'}
    failed = {'event': 'listen_dispatch', 'window': {**told['result']['blocks'][0]['window'], 'win': 'W9'}, 'model': '38m'}
    pending = {'event': 'tool_request', 'request': {'tool': 'work', 'query': '长安'}}   # not answered yet
    settled = _listen_pair('W2', ['补听'])[0]           # a 待听 window settled before the final: no tool result follows
    hints = {'note': 'n', 'hints': [{'cue': 3, 'why': '近音'}], 'checked_cues': [3]}
    asked = {'event': 'tool_result', 'request': {'tool': 'hints'}, 'result': hints}
    draft = {'event': 'draft_recorded', 'instruction': '自查', 'hints': hints}
    changed = {'event': 'draft_recorded', 'instruction': '自查', 'hints': {**hints, 'checked_cues': [3, 4]}}
    sent = json.loads(plan.prompt_events([request, failed, dispatch, heard, told, asked, draft, settled, changed, pending]))
    assert told in sent
    assert request not in sent and dispatch not in sent and heard not in sent   # the tool result carries every item
    assert failed in sent and pending in sent and settled in sent  # nothing later carries them: kept
    assert {**draft, 'hints': plan.HINTS_SENT} in sent and asked in sent
    assert changed in sent                                        # different hints are sent in full
    assert len(sent) == 7


def _screen_said(ctx):
    """What is kept and told about the screen: the clip state's field and step 3's PROCESS lines (step 9: test_review_names)."""
    from src.autoslice.manual_lane.runner import StepOutcome

    out = plan.account(StepOutcome(True), ctx)
    return ctx.state.data.get('prelisten_absent'), [p for p in out.process if '预听筛查缺席' in p]


def _receipt(ctx, **row):
    path = ctx.clip_dir / prelisten_screen.RECEIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'evidence': [], 'calls': [], **row}), encoding='utf-8')


def test_a_screen_that_applied_and_did_not_run_is_said_not_silently_absent(tmp_path, monkeypatch):
    """行政 12-06: the remote screen failing, or a resumed vote it cannot reuse, left the clip with no screen and no word
    of it.  The clip goes on; the absence and its cause are in PROCESS, in the clip state and in step 9's material."""
    ctx = _clip(tmp_path, monkeypatch, None)
    ctx.session['participants'] = [[plan.channel.HOST]]
    a = [cue(1, 0, 2, '开门见山')]

    def remote_failed(ctx, *_args):
        _receipt(ctx, status='unavailable', diagnostic='RuntimeError', remote_rc=1)
        return []
    monkeypatch.setattr(prelisten_screen, 'prepare', remote_failed)
    assert plan.prepare(ctx, a, a, {}, 2, []) == []                          # the step is not stopped
    field, lines = _screen_said(ctx)
    assert field == {'why': '筛查未完成：unavailable（RuntimeError，远端返回 1）'}
    assert lines == ['预听筛查缺席（筛查未完成：unavailable（RuntimeError，远端返回 1））。']

    def raised(*_args):
        raise RuntimeError('screen host unreachable')
    monkeypatch.setattr(prelisten_screen, 'prepare', raised)
    (ctx.clip_dir / prelisten_screen.RECEIPT).unlink()
    assert plan.prepare(ctx, a, a, {}, 2, []) == []
    assert _screen_said(ctx)[0] == {'why': 'RuntimeError: screen host unreachable'}

    def ocr_down(ctx, *_args):                                               # the worker's own failures too
        _receipt(ctx, status='ocr_unavailable')
        return []
    monkeypatch.setattr(prelisten_screen, 'prepare', ocr_down)
    assert plan.prepare(ctx, a, a, {}, 2, []) == [] and _screen_said(ctx)[0] == {'why': '筛查未完成：ocr_unavailable'}

    traces = [ctx.clip_dir / 'one.json', ctx.clip_dir / 'two.json']           # a mixed resumed set: compatibility
    traces[0].write_text(json.dumps({'prelisten': []}))
    traces[1].write_text(json.dumps({'prelisten': [sight(1, 0, 2, '开门见山')]}))
    assert plan.prepare(ctx, a, a, {}, 2, traces) == []
    assert '旧格式或几份不一致' in _screen_said(ctx)[0]['why']
    def ran(ctx, *_args):
        _receipt(ctx, status='complete', evidence=[sight(1, .2, 1.8, '开门见山')])
        return [sight(1, .2, 1.8, '开门见山')]
    monkeypatch.setattr(prelisten_screen, 'prepare', ran)
    assert len(plan.prepare(ctx, a, a, {}, 2, [])) == 1 and _screen_said(ctx) == (None, [])     # a new run says its own


def test_a_screen_that_ran_or_did_not_apply_says_no_absence(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, None)
    ctx.session['participants'] = [[plan.channel.HOST]]
    a = [cue(1, 0, 2, '开门见山')]
    seen = sight(1, .2, 1.8, '开门见山')

    def ran(ctx, *_args):
        _receipt(ctx, status='complete', evidence=[seen])
        return [seen]
    monkeypatch.setattr(prelisten_screen, 'prepare', ran)
    assert len(plan.prepare(ctx, a, a, {}, 2, [])) == 1
    assert _screen_said(ctx) == (None, [])
    def looked(ctx, *_args):                                                  # it looked and found no player
        _receipt(ctx, status='player_not_confirmed')
        return []
    monkeypatch.setattr(prelisten_screen, 'prepare', looked)
    assert plan.prepare(ctx, a, a, {}, 2, []) == [] and _screen_said(ctx) == (None, [])
    ctx.session['participants'] = [[plan.channel.HOST], ['嘉宾']]               # a collab: the screen does not apply
    assert plan.prepare(ctx, a, a, {}, 2, []) == [] and _screen_said(ctx) == (None, [])
