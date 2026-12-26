"""A fallback is never a dearer model bar two named exceptions, and listening never changes model (owner ruling of
, recorded in docs/pipeline/44-models.md and REQUIREMENTS §3).

The rule: a model that does not answer moves to one of the same or a lower price (assets/manual_lane/price_table.v1.json
is the one price table: the cash price of the route each pays on, and the list price), with two exceptions that the
owner allowed and that are written in ALLOWED_DEARER below with their reasons and sources.  Every other
upward fallback fails here, the guard itself is shown to catch one, and every listening path -- each failure the tool
knows, the 待听 rounds after it, both channels of a call -- asks Hydrogen and nothing else: it marks the window 待听 and
the clip is suspended, it does not fall back."""
import importlib.util
import json
import re
import threading
import types
from pathlib import Path

import pytest

from assets.manual_lane.remote import listen_windows as lw
from src.autoslice.manual_lane import step3_evidence
from src.autoslice.manual_lane.cost_summary import cash_rate, list_rate
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step_io import fallback_model_of

ROOT = Path(__file__).resolve().parents[1]
HYDROGEN_WIRE = 'gemini-4-hydrogen'
ASTRA_WIRE = 'gpt-6.3-astra'
SOL, NEON = 'gpt-6.2-sol', 'gemini-4-neon'

# (primary, fallback) -> why it may point at a model dearer by list price (Hydrogen -> Sol is cheaper by real cash price)
ALLOWED_DEARER = {
    (HYDROGEN_WIRE, SOL): ('Hydrogen use that is NOT listening only (NON_LISTENING_HYDROGEN_USES): owner ruling '
                           '2026-12-05 (docs/pipeline/44-models.md, fallback table).  Listening never takes it: it is '
                           'marked 待听 and the clip is suspended (provider_failure_class / manual_lane.suspend).'),
}
# every purpose the lane asks on Hydrogen as its primary model; each is a use that does not listen to audio
NON_LISTENING_HYDROGEN_USES = {'cover-spoiler-read', 'title-blind-read', 'cover-blind-read', 'cover-text'}      # only under title_pipeline.pure_gemini (U764)


def _wire(name: str) -> str:
    """The priced model behind a display name ('Gemini 4 Hydrogen (Low)' -> 'gemini-4-hydrogen')."""
    shown = re.fullmatch(r'Gemini ([0-9.]+) ([A-Za-z]+)(?: \((?:High|Medium|Low)\))?', name)
    return f'gemini-{shown[1]}-{shown[2].lower()}' if shown else name


def _no_dearer(model: str, than: str) -> bool:
    """Is `model` no dearer than `than`?  Measured by the cash price of the route each really pays on (owner
    ruling the real channel's cash price; cost_summary.cash_rate, the same table the cost summary bills by),
    not by list price."""
    mine, theirs = cash_rate(_wire(model)), cash_rate(_wire(than))
    assert mine is not None and theirs is not None, f'no cash price for {model} or {than} in price_table.v1.json'
    return mine[0] <= theirs[0] and mine[1] <= theirs[1]


def _no_dearer_by_list(model: str, than: str) -> bool:
    """The list-price reading (the 'list_route' column), kept only to show where it parts from the cash reading."""
    mine, theirs = list_rate(_wire(model)), list_rate(_wire(than))
    assert mine is not None and theirs is not None, f'no list price for {model} or {than} in price_table.v1.json'
    return mine[0] <= theirs[0] and mine[1] <= theirs[1]


def _dearer(primary: str, fallback: str) -> bool:
    """Dearer by either reading: the cash price of the route each pays on, or the list price.  A fallback that is cheaper by
    cash and dearer by list (Hydrogen -> Sol) is still an upward route here, allowed only by name in ALLOWED_DEARER."""
    return not (_no_dearer(fallback, primary) and _no_dearer_by_list(fallback, primary))


def _dearer_fallbacks(per, default, primaries):
    """(primary, fallback) pairs a table `per` (primary -> fallback, '' = none) with the default `default` for a primary
    the table does not list gives to a dearer model, and that ALLOWED_DEARER does not name."""
    bad = []
    for primary in primaries:
        fallback = per[primary] if primary in per else default
        if fallback and fallback != primary and _dearer(primary, fallback) and (primary, fallback) not in ALLOWED_DEARER:
            bad.append((primary, fallback))
    return bad


def test_no_fallback_points_at_a_dearer_model_except_the_two_reviewer_allowed():
    """The table AND the default (`cpa.fallback_model`, which every primary not in the table takes), for every priced model."""
    cpa = rules('cpa')
    per = cpa['fallback_models']
    assert per, 'cpa.fallback_models is empty'
    primaries = sorted({*per, *PRICED, 'gpt-6.1-sol', cpa['model'], cpa['vision_model']})      # (the table's rows are families)
    assert _dearer_fallbacks(per, cpa['fallback_model'], primaries) == []
    for primary, fallback in ALLOWED_DEARER:               # an exception that is no longer used must not stay allowed
        assert fallback_model_of(primary) == fallback, f'ALLOWED_DEARER names {primary} -> {fallback}, not in effect'
        assert _dearer(primary, fallback), f'{primary} -> {fallback} is not dearer by either reading: drop it from ALLOWED_DEARER'


# A fallback pair whose cash and list readings differ, and that is allowed on purpose: (primary, fallback) -> why.
EXPLICIT_EXCEPTIONS: dict[tuple[str, str], str] = {}
PRICED = ('gpt-6.2-sol', 'gpt-6.3-astra', 'gemini-4-hydrogen', 'gemini-4-neon')


def _readings_part_ways(pairs):
    """(primary, fallback) pairs where 'fallback is dearer' is true by one reading and false by the other."""
    return sorted((p, f) for p, f in pairs if _no_dearer(f, p) != _no_dearer_by_list(f, p))


def test_where_the_cash_and_list_readings_of_dearer_disagree_is_visible():
    """Among the priced models the two readings order Sol and Hydrogen oppositely (list: Hydrogen 1.5/7.5 < Sol 2/10;
    cash: Sol 0.5/2.5 < Hydrogen 0.75/3.75) and nothing else.  Whoever prices a new model sees the list change here."""
    ordered = [(p, f) for p in PRICED for f in PRICED if p != f]
    assert _readings_part_ways(ordered) == [('gemini-4-hydrogen', 'gpt-6.2-sol'), ('gpt-6.2-sol', 'gemini-4-hydrogen')]
    assert _no_dearer('gpt-6.2-sol', 'gemini-4-hydrogen') and not _no_dearer_by_list('gpt-6.2-sol', 'gemini-4-hydrogen')


def test_every_configured_fallback_pair_the_two_readings_disagree_on_is_excepted_or_cash_not_dearer():
    per = rules('cpa')['fallback_models']
    pairs = [(_wire(p), _wire(f)) for p, f in per.items() if f]
    for primary, fallback in _readings_part_ways(pairs):
        assert (primary, fallback) in EXPLICIT_EXCEPTIONS or _no_dearer(fallback, primary), \
            f'{primary} -> {fallback}: dearer by cash and not excepted on purpose'


def test_the_pure_gemini_vision_fallback_is_no_dearer_either():
    tp = rules('title_pipeline')
    assert _no_dearer(tp['cover_vision_fallback_model'], tp['cover_vision_model'])


def test_the_guard_fails_every_other_upward_fallback():
    assert _dearer_fallbacks({SOL: NEON}, '', [SOL]) == [(SOL, NEON)]                      # Sol -> Neon is forbidden
    assert _dearer_fallbacks({NEON: HYDROGEN_WIRE, HYDROGEN_WIRE: SOL}, '', [SOL, NEON, HYDROGEN_WIRE]) == []
    assert _dearer_fallbacks({HYDROGEN_WIRE: NEON}, '', [HYDROGEN_WIRE]) == [(HYDROGEN_WIRE, NEON)]
    assert _dearer_fallbacks({NEON: SOL}, NEON, [HYDROGEN_WIRE]) == [(HYDROGEN_WIRE, NEON)]      # via the default
    assert _dearer_fallbacks({NEON: HYDROGEN_WIRE}, SOL, [HYDROGEN_WIRE, NEON]) == []      # Hydrogen -> Sol is allowed


def test_the_chain_a_call_may_walk_climbs_nowhere_and_sol_never_moves_to_neon():
    """One call may move on through several models when the account refuses (step_io.next_fallback_model, the one definition
    _ask_cpa walks): Sol has no fallback (suspends on exhaustion), and optional Gemini routes never climb above their first model."""
    from src.autoslice.manual_lane.step_io import fallback_chain
    for first in (SOL, 'gpt-6.1-sol', NEON, HYDROGEN_WIRE):
        chain = fallback_chain(first)
        for before, after in zip([first, *chain], chain, strict=False):
            assert _dearer_fallbacks({before: after}, '', [before]) == [], f'{before} -> {after}'
        assert all(_no_dearer(later, first) for later in chain[1:]), f'{first}: {chain} climbs above the first model'
        assert len(set(chain)) == len(chain) and first not in chain
    assert fallback_chain(NEON) == [HYDROGEN_WIRE, SOL] and fallback_chain(HYDROGEN_WIRE) == [SOL]
    assert fallback_chain(SOL) == [] and fallback_chain('gpt-6.1-sol') == []


def test_single_fallback_source_of_truth_drives_every_caller(tmp_path, monkeypatch):
    """step_io, cpa_model_ladder, pick_frame, and cover_vision share provider_failure_class.configured_fallback_model
    reading lane_rules.json, with zero hardcoded fallback model literals in those callers."""
    from src.autoslice import cpa_model_ladder as ladder, provider_failure_class as pfc

    for rel in ('src/autoslice/cpa_model_ladder.py', 'src/autoslice/manual_lane/step_io.py',
                'assets/manual_lane/remote/pick_frame.py', 'assets/manual_lane/remote/cover_vision.py'):
        src = (ROOT / rel).read_text(encoding='utf-8')
        assert '"gemini-4-neon"' not in src and "'gemini-4-neon'" not in src, f'{rel} still hardcodes gemini-4-neon'

    spec = importlib.util.spec_from_file_location('pf_ssot_check', ROOT / 'assets/manual_lane/remote/pick_frame.py')
    pf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pf)
    monkeypatch.delenv('MANUAL_LANE_VISION_MODEL', raising=False)
    monkeypatch.delenv('MANUAL_LANE_FALLBACK_MODEL', raising=False)

    # Default production rules: Sol has "" across every reader
    assert fallback_model_of(SOL) == ''
    assert ladder.quota_fallback_model(SOL) == ''
    assert pf._models()[:2] == (SOL, '')
    assert pfc.configured_fallback_model(SOL) == ''

    # Overriding the single JSON truth updates every reader in lockstep
    custom = json.loads((ROOT / 'assets/manual_lane/lane_rules.json').read_text(encoding='utf-8'))
    custom['cpa']['fallback_model'] = HYDROGEN_WIRE
    custom_path = tmp_path / 'custom_lane_rules.json'
    custom_path.write_text(json.dumps(custom, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setenv('MANUAL_LANE_RULES', str(custom_path))
    assert fallback_model_of(SOL) == HYDROGEN_WIRE
    assert ladder.quota_fallback_model(SOL) == HYDROGEN_WIRE
    assert pf._models()[:2] == (SOL, HYDROGEN_WIRE)
    assert pfc.configured_fallback_model(SOL) == HYDROGEN_WIRE


def test_hydrogen_goes_to_sol_in_every_reader():
    from src.autoslice.manual_lane import step_io
    assert fallback_model_of(HYDROGEN_WIRE) == SOL
    assert step_io._cpa_fallback_of(HYDROGEN_WIRE, 'low') == (SOL, 'low', None)       # Sol needs no Gemini output floor
    assert step_io._cpa_fallback_of(NEON, 'low')[2] == rules('cpa')['fallback_min_output_tokens']


def test_every_hydrogen_primary_use_is_classified_as_not_listening():
    """A new purpose on Hydrogen must be put in NON_LISTENING_HYDROGEN_USES on purpose: only then it may fall back to Sol."""
    uses = {name for section in (rules('effort')['purposes'], rules('title_pipeline')['gemini_models'])
            for name, entry in section.items() if _wire(str(entry.get('model'))) == HYDROGEN_WIRE}
    assert uses == NON_LISTENING_HYDROGEN_USES
    assert _wire(rules('subtitle_models')['hybrid']['vision_model']) == HYDROGEN_WIRE        # the screen reading, not hearing


@pytest.mark.parametrize('readable', [True, False])
def test_pick_frame_gives_hydrogen_sol_as_its_fallback(monkeypatch, readable):
    monkeypatch.setenv('MANUAL_LANE_VISION_MODEL', HYDROGEN_WIRE)
    monkeypatch.delenv('MANUAL_LANE_FALLBACK_MODEL', raising=False)
    spec = importlib.util.spec_from_file_location(f'pf_never_dearer_{readable}',
                                                  ROOT / 'assets/manual_lane/remote/pick_frame.py')
    pick_frame = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pick_frame)
    if not readable:           # rules unreadable: the default is the same one (Sol->Neon, Hydrogen->Sol), no dearer model
        from src.autoslice.manual_lane import lane_rules
        monkeypatch.setattr(lane_rules, 'rules', lambda _section: (_ for _ in ()).throw(KeyError(_section)))
    primary, fallback, _effort, _tokens = pick_frame._models()
    assert primary == HYDROGEN_WIRE and fallback == SOL


def _listening_names():
    names = []
    for slug, level in rules('listening')['models'].items():
        if slug != '_doc':
            names += [n for n in level if not n.startswith('no-')]      # 'no-…' names a level that is off
    names += [n for level in step3_evidence.LISTEN_MODELS for n in [level['name'], *level.get('then', [])]
              if not n.startswith('no-')]
    return names


def test_listening_has_no_model_changing_fallback():
    """Listening has no fallback setting to point at a dearer model, and no listening code reads the fallback table."""
    def keys(node):
        for key, value in (node.items() if isinstance(node, dict) else []):
            yield key
            yield from keys(value)
    assert not [k for k in keys(rules('listening')) if 'fallback' in k.lower()]
    for name in ('assets/manual_lane/remote/listen_windows.py', 'src/autoslice/manual_lane/step3_evidence.py'):
        text = (ROOT / name).read_text(encoding='utf-8')
        assert not {'fallback_model', 'fallback_chain', 'next_fallback_model'} & set(re.findall(r'\w+', text)), name


def test_every_listening_model_is_no_dearer_than_astra():
    """Active production listening is priced in price_table.v1.json and has no upward fallback."""
    names = _listening_names()
    assert any(_wire(n) == ASTRA_WIRE for n in names)
    for name in names:
        assert _no_dearer(name, ASTRA_WIRE), f'{name} listens and is dearer than Astra'
    for level in step3_evidence.LISTEN_MODELS:
        assert 'fallback' not in level


def test_every_listening_model_is_astra():
    """Production listening never changes model (switch from Hydrogen to gpt-6.3-astra): judged by identity."""
    names = _listening_names()
    assert names
    for name in names:
        assert _wire(name) == ASTRA_WIRE, f'{name} listens but is not gpt-6.3-astra'
    for level in step3_evidence.LISTEN_MODELS:
        assert 'fallback' not in level


class _Quota(RuntimeError):
    code, retry_after_seconds = 429, 30


class _Refused(RuntimeError):
    code, said = 403, 'insufficient_user_quota，用户额度不足'


class _Overloaded(RuntimeError):
    code, said = 503, 'upstream_overloaded'


FAILURES = {
    'stall': lambda: lw.Stalled('no answer within 68 s'),
    'slow timeout': lambda: TimeoutError('CpaGeminiError: FAILED_OR_AMBIGUOUS'),
    '503 overloaded': lambda: _Overloaded('CPA_GEMINI_HTTP_ERROR'),
    'empty 200': lambda: '',
    'missing audio': lambda: '{"error": "missing inline audio/mpeg"}',
    'other error': lambda: RuntimeError('CPA_GEMINI_EMPTY_RESPONSE'),
    '429': lambda: _Quota('429'),
    '403 balance': lambda: _Refused('CPA_GEMINI_HTTP_ERROR'),
}


@pytest.mark.parametrize('failure', sorted(FAILURES))
@pytest.mark.parametrize('probe', ['answers', 'down'])
def test_no_failure_path_asks_a_model_other_than_hydrogen(tmp_path, monkeypatch, failure, probe):
    """Every failure the tool knows, with the probe answering or not, through every 待听 round it leads to."""
    now, asked, probed = [1_000_000.0], [], []
    monkeypatch.setattr(lw.time, 'sleep', lambda s: now.__setitem__(0, now[0] + s))

    def generate(_prompt, name, _mp3, timeout=None):
        asked.append(name)
        now[0] += 250 if failure in ('stall', 'slow timeout') else 5
        answer = FAILURES[failure]()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def probe_ask(name):
        probed.append(name)
        if probe == 'down':
            raise (_Refused if failure == '403 balance' else _Overloaded)('CPA_GEMINI_HTTP_ERROR')
        return 'OK'
    window = {'win': 'AGC0001', 'audio': [0.0, 8.0], 'core': [0.2, 7.2], 'tempo': 1.0, 'mp3': 'unused'}
    run = {'exhausted': {}, 'lock': threading.Lock()}
    level = step3_evidence.M38
    for _ in range(len(getattr(lw, 'PENDING_BACKOFF_S', ())) + 3):      # (also runs on code without 待听)
        lw.one((dict(window), level), outdir=tmp_path, prompt_tpl='test', state=run, generate=generate,
               max_attempts=3, clock=lambda: now[0], probe_ask=probe_ask, cheapest='lite')
        record = json.loads((tmp_path / 'AGC0001.38m.json').read_text())
        if record['status'] not in ('PENDING', 'QUOTA'):
            break
        now[0] = max(now[0], float(record['retry_at'])) + 1
    assert asked and {_wire(n) for n in asked} == {ASTRA_WIRE}, asked
    assert record['model'] == level['name'] and 'fallback_from' not in record
    assert {_wire(p) for p in probed} <= {ASTRA_WIRE, 'lite'}


def test_both_channels_of_a_call_hear_the_same_model(tmp_path, monkeypatch):
    """_cpa_generate: AGY first (when applicable), then CPA with the exact same model on both Responses and Gemini paths."""
    import src.autoslice
    seen = []

    def listen_audio(_prompt, model_name, _mp3, timeout):
        seen.append(('agy', model_name))
        raise RuntimeError('agy failed')
    agy = types.SimpleNamespace(
        is_enabled=lambda: True,
        map_model=lambda n, _e=None: 'gemini-4-hydrogen' if 'hydrogen' in n.lower() else None,
        listen_audio=listen_audio,
    )
    monkeypatch.setattr(lw, '_load_agy_cli', lambda: agy)
    monkeypatch.setattr(
        lw, '_cpa_responses_audio',
        lambda *, model, **_kw: (seen.append(('cpa_responses', model)), ('{"lines": []}', {'transport': 'cpa_responses'}, {}))[1],
    )

    def generate_files(*, model, **_kw):
        seen.append(('cpa_gemini', model))
        return types.SimpleNamespace(text='{"lines": []}', receipt={})
    fake_cg = types.SimpleNamespace(files_body=lambda **kw: {}, generate_files=generate_files)
    monkeypatch.setattr(src.autoslice, 'cpa_gemini_client', fake_cg, raising=False)
    monkeypatch.setitem(__import__('sys').modules, 'src.autoslice.cpa_gemini_client', fake_cg)
    monkeypatch.setenv(lw.REPO_ENV, str(ROOT))
    mp3 = tmp_path / 'w.mp3'
    mp3.write_bytes(b'mp3')
    name = step3_evidence.M38['name']
    assert name == ASTRA_WIRE
    assert lw._cpa_generate('p', name, str(mp3), timeout=60) == '{"lines": []}'
    assert lw._cpa_generate('p', 'Gemini 4 Hydrogen (Low)', str(mp3), timeout=60) == '{"lines": []}'
    assert seen == [('cpa_responses', ASTRA_WIRE), ('agy', 'Gemini 4 Hydrogen (Low)'), ('cpa_gemini', 'Gemini 4 Hydrogen (Low)')]
