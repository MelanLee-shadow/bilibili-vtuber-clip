"""The hybrid subtitle models keep audio sources, three samples, and receipts distinct."""
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from tests.manual_lane.fakes import FakeRemote, make_ctx
from src.autoslice import provider_failure_class as pfc
from src.autoslice.manual_lane import playbook_evidence, playbook_step3, playbook_vote, prelisten_screen, step3_evidence, step3_materials
from src.autoslice.manual_lane import parallel, step3_text_classes, step_io, subtitle_models
from src.autoslice.manual_lane.adapters import RemoteResult


class DraftAgent:
    def __init__(self, ctx):
        self.ctx = ctx
        self.cut_len = 2.0
        self.bcut = [{'id': 1, 'start_s': 0., 'end_s': 2., 'text': '你好朋友'}]
        self.jianying = list(self.bcut)
        self.others = {'mai': [], 'moss': []}
        self.work = {}
        self.refs = {'leads': [], 'clues': []}
        self.clip = {'hook': 'one'}
        self.base_prompt = 'original'
        self.trace = {'input_sha256': '', 'events': [{'cpa': []}]}
        self.calls = []
        self.tokens = 0

    def charge(self, usage):
        self.tokens += usage['totalTokenCount']
        return ''


def setup_drafts(tmp_path, monkeypatch, *, failed=None):
    remote = FakeRemote()
    ctx = make_ctx(tmp_path, remote=remote, cpa=SimpleNamespace())
    agents = [DraftAgent(ctx) for _ in range(3)]
    monkeypatch.setattr(playbook_evidence, 'danmaku_evidence', lambda *_: ([{'t_s': 0, 'text': '弹幕原文'}], []))
    monkeypatch.setattr(step3_text_classes, 'spelling_rows', lambda: [{'canonical': '专名'}])
    monkeypatch.setattr(step3_materials.channel_facts, 'for_subtitles', lambda *_: '已确认说法')
    monkeypatch.setattr(step3_materials.work_context, 'agent_view', lambda _: {})
    monkeypatch.setattr(playbook_vote, '_known_names', lambda: set())
    monkeypatch.setattr(step3_evidence, 'upload_listen_tools', lambda *_: None)
    seen = []

    def once(_ctx, label, windows, models, **kwargs):
        seen.append((label, windows, models, kwargs))
        suffix = hashlib.sha256(models[0]['name'].encode()).hexdigest()[:12]
        records = []
        for i, window in enumerate(windows):
            text = '你好朋友' if i == 0 else '你好同学'
            lines = [{'start_s': 0., 'end_s': 2., 'text': text}]
            raw = json.dumps({'lines': lines}, ensure_ascii=False).encode()
            receipt = {'transport': 'cpa_gemini_native', 'wire_model': 'gemini-4-hydrogen',
                       'identity_model': models[0]['name'], 'status': 'RESPONDED', 'http_status': 200,
                       'response_model': 'gemini-4-hydrogen-high',
                       'text_sha256': hashlib.sha256(raw).hexdigest(),
                       'usage': {'totalTokenCount': 10}, 'key_tier': 'UNKNOWN'}
            remote.files[f"{ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json"] = json.dumps(receipt).encode()
            remote.files[f"{ctx.remote_dir}/listen/out/{window['win']}.hybrid.raw.txt"] = raw
            records.append({'win': window['win'], 'status': 'ERROR' if failed == i else 'OK',
                            'lines': lines})
        return records

    monkeypatch.setattr(step3_evidence, '_listen_once', once)
    return agents, seen, ctx


def test_three_audio_drafts_and_majority_reach_each_agent_once(tmp_path, monkeypatch):
    agents, seen, ctx = setup_drafts(tmp_path, monkeypatch)
    assert step3_materials.prepare_hybrid(agents) == ''
    assert len(seen) == 1 and len(seen[0][1]) == 3
    assert seen[0][2][0]['name'] == 'Gemini 4 Hydrogen (High)'
    assert seen[0][3]['one_attempt'] is True
    assert all('弹幕原文' in ctx.adapters.remote.files[f'{ctx.remote_dir}/listen/hybrid_draft.md'].decode()
               for _ in range(1))
    assert all('你好朋友' in agent.base_prompt and '你好同学' in agent.base_prompt for agent in agents)
    assert len({agent.identity for agent in agents}) == 1
    vote = json.loads((ctx.clip_dir / 'subs/hybrid-draft-vote.json').read_text())
    assert vote['vote']['samples'] == 3 and vote['rows'][0]['final_text'] == '你好同学'
    assert agents[0].tokens == 30 and len(agents[0].calls) == 3
    assert all(call['model'] == 'gemini-4-hydrogen' for call in agents[0].calls)


def test_failed_draft_never_becomes_a_two_sample_result(tmp_path, monkeypatch):
    agents, _seen, _ctx = setup_drafts(tmp_path, monkeypatch, failed=1)
    assert 'HYBRID_DRAFT_NOT_OK:HYBRID2:ERROR' == step3_materials.prepare_hybrid(agents)
    assert all(agent.base_prompt == 'original' for agent in agents)


def test_wrong_draft_receipt_is_not_treated_as_hydrogen(tmp_path, monkeypatch):
    agents, _seen, ctx = setup_drafts(tmp_path, monkeypatch)
    original = step3_evidence._listen_once

    def wrong_receipt(*args, **kwargs):
        records = original(*args, **kwargs)
        suffix = hashlib.sha256('Gemini 4 Hydrogen (High)'.encode()).hexdigest()[:12]
        path = f'{ctx.remote_dir}/listen/out/audio/HYBRID1.{suffix}.receipt.json'
        receipt = json.loads(ctx.adapters.remote.files[path])
        receipt['identity_model'] = 'another-model'
        ctx.adapters.remote.files[path] = json.dumps(receipt).encode()
        return records

    monkeypatch.setattr(step3_evidence, '_listen_once', wrong_receipt)
    assert step3_materials.prepare_hybrid(agents) == 'HYBRID_DRAFT_RECEIPT_MISMATCH:HYBRID1'
    assert not agents[0].calls


def test_provider_downgrade_is_not_treated_as_hydrogen(tmp_path, monkeypatch):
    agents, _seen, ctx = setup_drafts(tmp_path, monkeypatch)
    original = step3_evidence._listen_once

    def downgraded(*args, **kwargs):
        records = original(*args, **kwargs)
        suffix = hashlib.sha256('Gemini 4 Hydrogen (High)'.encode()).hexdigest()[:12]
        path = f'{ctx.remote_dir}/listen/out/audio/HYBRID1.{suffix}.receipt.json'
        receipt = json.loads(ctx.adapters.remote.files[path])
        receipt['response_model'] = 'gemini-3.1-flash-lite'
        ctx.adapters.remote.files[path] = json.dumps(receipt).encode()
        return records

    monkeypatch.setattr(step3_evidence, '_listen_once', downgraded)
    assert step3_materials.prepare_hybrid(agents) == 'HYBRID_DRAFT_RECEIPT_MISMATCH:HYBRID1'


def test_window_witnesses_precede_hydrogen_only_for_requested_doubt():
    class Base:
        def listening(self, req):
            return {'stage': 'hydrogen', 'request': req}, ''

        def other_recognisers(self, window):
            return [{'recogniser': 'mai', 'status': 'OK', 'text': '听到'}]

    agent = step3_materials.hybrid_agent(Base)()
    agent.cut_len = 2.
    agent.bcut = [{'id': 1, 'start_s': 0., 'end_s': 2., 'text': '原文'}]
    agent.tag = ''
    agent.trace = {'tool_calls': 1, 'events': []}
    req = {'tool': 'listen', 'start': 0., 'end': 2., 'cue_ids': [1], 'model': '38m', 'reason': '两个读法'}
    first, error = agent.listening(req)
    assert not error and first['stage'] == 'asr_first'
    assert first['blocks'][0]['other_recognisers'][0]['recogniser'] == 'mai'
    agent.trace['events'].append({'event': 'tool_result', 'result': first})
    second, error = agent.listening(req)
    assert not error and second['stage'] == 'hydrogen'
    with pytest.raises(ValueError, match='only supports model=38m'):
        agent.listening({**req, 'model': 'other'})


def test_hybrid_requires_three_samples_before_start(monkeypatch):
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    monkeypatch.setattr(playbook_step3, 'samples', lambda: 2)
    result = playbook_step3.run(None, bcut=[], jianying=[], clip={}, cut_len=2.)
    assert result.reason == 'HYBRID_DRAFT_COUNT'


def test_hybrid_reaches_normal_agent_vote_and_final_subtitles(tmp_path, monkeypatch):
    agents, _seen, ctx = setup_drafts(tmp_path, monkeypatch)
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    ctx.session['participants'] = [['single speaker']]
    monkeypatch.setattr(playbook_step3, 'samples', lambda: 3)
    monkeypatch.setattr(playbook_step3, 'other_recognitions', lambda _: {})
    monkeypatch.setattr(playbook_step3.prelisten_dispatch, 'prepare', lambda *_a, **_k: [])
    monkeypatch.setattr(playbook_step3.references, 'for_subtitles',
                        lambda *_: {'leads': [], 'clues': [], 'line': '', 'cpa': []})
    monkeypatch.setattr(playbook_step3.work_context, 'enabled', lambda: False)
    monkeypatch.setattr(playbook_step3, 'upload_listen_tools', lambda *_: None)
    monkeypatch.setattr(playbook_step3.parallel, 'run', lambda items, fn, **_k: [fn(item) for item in items])
    row = {'id': 'd001', 'state': 'ADOPT', 'final_text': '你好朋友', 'drop': False,
           'confidence': '高', 'affects_meaning': False, 'reason': '依据音频'}

    def ask(_ctx, call_id, _prompt, **_kwargs):
        turn = int(call_id.rsplit('-', 1)[1])
        answer = ({'action': 'plan', 'doubts': [], 'tools': []} if turn == 1 else
                  {'action': 'draft', 'rows': [row]} if turn == 2 else
                  {'action': 'final', 'self_check': '核对完成', 'rows': [row]})
        return {'rc': 0, 'requests': 1, 'attempts': 1, 'model': 'gemini-4-neon',
                'effort': 'high', 'usage': {'total_tokens': 10},
                'response_text': json.dumps(answer, ensure_ascii=False)}

    monkeypatch.setattr(playbook_step3, '_ask_cpa', ask)
    bcut = agents[0].bcut
    outcome = playbook_step3.run(ctx, bcut=bcut, jianying=bcut,
                                 clip=ctx.state.data['clip'], cut_len=2.)
    assert outcome.ok
    assert '你好朋友' in (ctx.clip_dir / 'subs/final.srt').read_text()
    vote = json.loads((ctx.clip_dir / 'subs/agent-vote.json').read_text())
    assert vote['samples'] == 3 and all(run['status'] == 'COMPLETE' for run in vote['runs'])
    assert len([call for call in outcome.cpa if call.get('purpose') == 'hybrid-audio-draft']) == 3
    for tag in ('b', 'c'):
        trace = json.loads((ctx.clip_dir / f'subs/agent-trace.{tag}.json').read_text())
        assert not [call for call in trace['events'][0]['cpa'] if call.get('purpose') == 'hybrid-audio-draft']


def test_hybrid_definite_quota_falls_back_from_neon_to_hydrogen_and_on_to_sol_never_up(tmp_path, monkeypatch):
    class QuotaCpa:
        def __init__(self):
            self.calls = []

        def ask(self, **kwargs):
            self.calls.append(kwargs['model'])
            return {'rc': 1, 'reason': 'CPA_QUOTA_REFUSED: HTTP 403', 'attempts': 1,
                    'response_text': '', 'elapsed_s': .1}

    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    cpa = QuotaCpa()
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    with subtitle_models.running('subtitles'):
        result = step_io._ask_cpa(ctx, 'agent', '{}', purpose='subtitle-agent')
    assert not step_io._cpa_ok(result)
    assert cpa.calls == ['gemini-4-neon', 'gemini-4-hydrogen', 'gpt-6.2-sol']      # Sol is cheaper than Neon; Hydrogen's non-listening move


def test_hybrid_vision_boundary_carries_the_table_model_and_keeps_the_sol_path(monkeypatch):
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '0')
    assert step3_materials.hybrid_vision_command('run-vision', '/r/clip') == 'run-vision'
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    command = step3_materials.hybrid_vision_command('run-vision', '/r/clip')

    assert command.startswith("export MANUAL_LANE_VISION_MODEL=gemini-4-hydrogen MANUAL_LANE_FALLBACK_MODEL=gpt-6.2-sol;")
    assert 'export MANUAL_LANE_SUBTITLE_HYBRID=1 MANUAL_LANE_ROUTE_SALT=clip;' in command and command.endswith('run-vision')
    monkeypatch.setattr(subtitle_models, 'table', lambda: {'vision_model': 'gpt-6.2-sol'})
    with pytest.raises(ValueError, match='HYBRID_VISION_MODEL_MISMATCH'):
        step3_materials.hybrid_vision_command('run-vision', '/r/clip')


def test_parallel_hybrid_vision_calls_keep_their_own_route_receipts(monkeypatch):
    spec = importlib.util.spec_from_file_location('hybrid_pick_frame', step_io.REMOTE_TOOLS / 'pick_frame.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    monkeypatch.setenv('MANUAL_LANE_ROUTE_SALT', 'clip')
    monkeypatch.setattr(module, '_agy_ask', lambda *_: None)
    monkeypatch.setattr(module, 'MODEL', 'gemini-4-hydrogen')
    monkeypatch.setattr(module, 'FALLBACK_MODEL', '')
    barrier = Barrier(2)
    indices = {'first': '0123456789abcdef', 'second': 'fedcba9876543210'}

    def open_response(request, **_kwargs):
        question = json.loads(request.data)['input'][0]['content'][0]['text']
        class Response:
            status = 200
            headers = {'X-CPA-TRACE-ID': 'tr-' + indices[question] + '-end'}
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self):
                barrier.wait(timeout=10)
                return json.dumps({'status': 'completed', 'output_text': '看清',
                                   'model': 'gemini-4-hydrogen', 'usage': {'total_tokens': 3}}).encode()
        return Response()

    monkeypatch.setattr(module.urllib.request, 'urlopen', open_response)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda q: module.ask('https://cpa.invalid/v1', 'test-only', 'image', q, kind=q), indices))
    assert answers == ['看清', '看清']
    routes = {row['kind']: row['route_attempts'][0] for row in module.CALLS}
    assert {name: row['route_tag'] for name, row in routes.items()} == {name: pfc.route_tag('clip', {'X-CPA-TRACE-ID': 'tr-' + raw + '-end'}) for name, raw in indices.items()}
    assert len({row['route_tag'] for row in routes.values()}) == 2          # two upstreams, two tags
    assert all(row['reported_model'] == 'gemini-4-hydrogen' for row in routes.values())


def test_early_screen_worker_receives_hybrid_route_flag(tmp_path, monkeypatch):
    remote = FakeRemote()
    ctx = make_ctx(tmp_path, remote=remote, cpa=SimpleNamespace())
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    monkeypatch.setattr(prelisten_screen.speaker_v8, 'people', lambda _: 1)
    monkeypatch.setattr(prelisten_screen, 'participant_names', lambda *_a, **_kw: [prelisten_screen.channel.HOST])
    monkeypatch.setattr(prelisten_screen, '_windows', lambda *_: [{'start': 0., 'end': 1., 'text': '文字', 'cue_ids': [1], 'times': [.5]}])
    monkeypatch.setattr(prelisten_screen, '_timed_words', lambda *_: [])
    monkeypatch.setattr(prelisten_screen, '_chat', lambda *_: [])
    monkeypatch.setattr(prelisten_screen, 'vision_models', lambda: ('gemini-4-hydrogen', '', 'low'))
    monkeypatch.setattr(step_io, 'vision_models', lambda: ('gemini-4-hydrogen', '', 'low'))
    bodies = []
    def run(_ctx, _name, body, **_kwargs):
        bodies.append(body)
        return RemoteResult(1, '', 'not dispatched in test')
    monkeypatch.setattr(prelisten_screen, '_run_remote', run)
    assert prelisten_screen.prepare(ctx, [], [], ctx.state.data['clip'], 2.) == []
    assert len(bodies) == 1 and 'export MANUAL_LANE_SUBTITLE_HYBRID=1 MANUAL_LANE_ROUTE_SALT=' in bodies[0]


def test_banner_preserves_the_route_receipt(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(step_io.REMOTE_TOOLS))
    spec = importlib.util.spec_from_file_location('hybrid_read_banner', step_io.REMOTE_TOOLS / 'read_banner.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    prompt = tmp_path / 'question.md'
    prompt.write_text('question')
    monkeypatch.setattr(module, 'QUESTION_FILE', str(prompt))
    monkeypatch.setattr(module, 'frame', lambda *_: 'encoded-image')
    monkeypatch.setattr(module, 'local_banner', lambda *_: None)
    monkeypatch.setattr(module.pick_frame, 'CALLS', [])
    route = {'model': 'gemini-4-hydrogen', 'route_tag': '0a1b2c3d', 'http_status': 200}
    def ask(*_args, **_kwargs):
        module.pick_frame.CALLS.append({'model': 'gemini-4-hydrogen', 'rc': 0, 'route_attempts': [route]})
        return '{}'
    monkeypatch.setattr(module.pick_frame, 'ask', ask)
    assert module.main(['read_banner.py', 'cut.mp4', str(tmp_path / 'out'), '1']) == 0
    assert json.loads((tmp_path / 'out/banner.json').read_text())['route_attempts'] == [route]


def test_future_step3_step4_pick_frame_producers_use_the_hybrid_boundary():
    lane = Path(__file__).resolve().parents[2] / 'src/autoslice/manual_lane'
    checked = set()
    for path in lane.glob('*.py'):
        if not path.stem.startswith(('step3', 'step4', 'work_context', 'agent_frame')):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = {call.func.id for call in ast.walk(node) if isinstance(call, ast.Call)
                     and isinstance(call.func, ast.Name)}
            if 'put_pick_frame' in calls:
                checked.add(path.name)
                assert 'hybrid_vision_command' in calls, f'{path.name}:{node.name} does not propagate the hybrid route'
    assert {'step4_other_voices.py', 'work_context.py'} <= checked


def test_hybrid_mode_is_hybrid_only_inside_the_subtitle_steps(monkeypatch):
    """U626: Hydrogen hears and reads the screen, Neon judges at Sol's tier, only in the steps that make subtitles."""
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    sol = step_io._cpa_settings_of('subtitle-agent')
    ordinary_vision = step_io.vision_models()
    assert sol[0] == 'gpt-6.2-sol' and ordinary_vision[0] != 'gemini-4-hydrogen'
    for step in ('subtitles', 'speaker'):
        with subtitle_models.running(step):
            for purpose in ('subtitle-agent', 'adjudicate', 'concat-check', 'name-consistency', 'speaker-review',
                            'writing-canon', 'reference-context'):
                assert step_io._cpa_settings_of(purpose)[0] == 'gemini-4-neon', (step, purpose)
            assert step_io._cpa_settings_of('subtitle-agent')[1] == sol[1]      # same tier as Sol had
            assert step_io.vision_models()[:2] == ('gemini-4-hydrogen', 'gpt-6.2-sol')      # reading the screen is not listening
    with subtitle_models.running('title_cover'):
        assert step_io._cpa_settings_of('writing-canon')[0] == 'gpt-6.2-sol'
        assert step_io.vision_models() == ordinary_vision
    assert subtitle_models.LANE_STEP.get() is None


def test_sol_subtitle_path_stays_available(monkeypatch):
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '0')
    ordinary_vision = step_io.vision_models()
    with subtitle_models.running('subtitles'):
        assert step_io._cpa_settings_of('subtitle-agent')[0] == 'gpt-6.2-sol'
        assert step_io.vision_models() == ordinary_vision
        assert not step3_materials.hybrid_enabled()
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', 'yes')
    with pytest.raises(ValueError):
        subtitle_models.hybrid()


def test_threads_a_subtitle_step_starts_keep_the_subtitle_models(monkeypatch):
    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    with subtitle_models.running('subtitles'):
        models = parallel.run([1, 2, 3], lambda _: step_io._cpa_settings_of('subtitle-agent')[0], provider='cpa')
    assert models == ['gemini-4-neon'] * 3


def test_every_lane_thread_pool_carries_the_running_step():
    """A worker thread starts with an empty context: a pool in a subtitle step that does not copy it would silently
    send that step's calls to the ordinary models.  runner.py names the step inside its own worker; multi_run and
    discover run before any step."""
    lane = Path(__file__).resolve().parents[2] / 'src/autoslice/manual_lane'
    exempt = {'runner.py', 'multi_run.py', 'discover.py'}
    pools = []
    for path in sorted(lane.glob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ('submit', 'map') and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == 'pool'):
                continue
            pools.append(path.name)
            if path.name in exempt:
                continue
            first = node.args[0] if node.args else None
            assert (node.func.attr == 'submit' and isinstance(first, ast.Attribute) and first.attr == 'run'
                    and isinstance(first.value, ast.Call) and getattr(first.value.func, 'attr', '') == 'copy_context'), \
                f'{path.name}:{node.lineno} starts a thread without the running step'
    assert {'parallel.py', 'step3_subtitles.py', 'runner.py'} <= set(pools)


def test_the_runner_names_the_step_its_calls_run_in(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import runner

    monkeypatch.setenv('MANUAL_LANE_SUBTITLE_HYBRID', '1')
    seen = []

    def step(_ctx):
        seen.append((subtitle_models.LANE_STEP.get(), step_io._cpa_settings_of('writing-canon')[0]))
        return runner.StepOutcome(True)

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=SimpleNamespace())
    for number, key in ((3, 'subtitles'), (6, 'title_cover')):
        runner._execute(ctx, runner.Step(number, key, key, step), None)
    assert seen == [('subtitles', 'gemini-4-neon'), ('title_cover', 'gpt-6.2-sol')]


def test_the_shipped_mode_is_read_from_lane_rules(monkeypatch):
    """Without the one-run override the mode is lane_rules' (sol while the hybrid long-clip fix awaits acceptance)."""
    monkeypatch.delenv('MANUAL_LANE_SUBTITLE_HYBRID', raising=False)
    assert subtitle_models.hybrid() is (subtitle_models._section()['mode'] == 'hybrid')
