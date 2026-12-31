"""The subtitle agent's listening results, and its PENDING (待听) windows settled before its final stands.

A window whose model gave no answer comes back PENDING (listen_windows STALL / PENDING, admin rulings): the
same model is asked again later, never a dearer one.  The agent is not held for it: it gets the other recognisers and
goes on.  When it gives its final, every window it asked for that is still PENDING is heard now (the pass waits as the
tool says, bounded by listen_windows.PENDING_BACKOFF_S / PENDING_TOTAL_S), the new results are handed to it as tool
results, and it gives its final again.  A window the tool ends as 听音缺失 is handed over the same way (its record
says to settle it from the whole clip).

What a window hears is one observation of the clip's table (listen_obs): asked once, shared by every run, and a PENDING
one is settled once for all of them.  The agent's request names the cues and the model; the window follows from them.
A window whose model answered without its audio (provider_failure_class AUDIO_NOT_CONSUMED) is counted in the trace
(`audio_not_consumed`: window -> such tries), which the step's PROCESS.md accounting line shows."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import importlib
import inspect
import json
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict, TypeVar, cast

from src.autoslice import provider_failure_class as pfc
from src.autoslice.base import mai_gate_runtime as _mai_gate_rt
from src.autoslice.base.cpa_gemini_client import JsonMap, JsonObject
from src.autoslice.base.mai_gate import should_short_circuit_window_mai as should_short_circuit_window_mai

from . import listen_obs
from .lane_rules import rules, window_mai_config
from .layout import effective_mai_gate_dir
from .step3_evidence import m38_model
from .step_io import _local, linked_session

_F = TypeVar("_F", bound=Callable[..., object])
require: Callable[..., Callable[[_F], _F]]
ensure: Callable[..., Callable[[_F], _F]]
try:
    _icontract = importlib.import_module("icontract")
    ensure, require = cast("Callable[..., Callable[[_F], _F]]", _icontract.ensure), cast("Callable[..., Callable[[_F], _F]]", _icontract.require)
except ImportError:
    def _mk_contract(pred: Callable[..., bool], check_result: bool) -> Callable[[_F], _F]:
        def _dec(fn: _F) -> _F:
            sig, pnames = inspect.signature(fn), set(inspect.signature(pred).parameters)

            @functools.wraps(fn)
            def _wrap(*a: object, **k: object) -> object:
                bound = sig.bind(*a, **k)
                bound.apply_defaults()
                if not check_result and not pred(**{x: bound.arguments[x] for x in pnames if x in bound.arguments}):
                    raise AssertionError(f"precondition failed in {fn.__name__}")
                res = fn(*a, **k)
                if check_result:
                    env = {**bound.arguments, "result": res}
                    if not pred(**{x: env[x] for x in pnames if x in env}):
                        raise AssertionError(f"postcondition failed in {fn.__name__}")
                return res
            return cast(_F, _wrap)
        return _dec

    def require(pred: Callable[..., bool], *_a: object, **_k: object) -> Callable[[_F], _F]:
        return _mk_contract(pred, False)

    def ensure(pred: Callable[..., bool], *_a: object, **_k: object) -> Callable[[_F], _F]:
        return _mk_contract(pred, True)


class SubWindowItem(TypedDict):
    start_ms: int
    end_ms: int
    weight: int
    cue_ids: list[int]


class SubWindowCandidate(SubWindowItem, total=False):
    _block_key: tuple[int, ...]


class PlannedSubWindow(TypedDict):
    win: str
    audio: list[float]
    core: list[float]
    cue_ids: list[int]
    weight: int

PENDING_SETTLED = ('你此前请求的听音里有「待听」的窗，终审前已用同一模型补听（结果见上面最新的 listen_result）。'
                   '按补听结果核对这些窗涉及的句，必要时修订，再给出 final；补听仍是「听音缺失」的，按全片上下文定字。')


def heard(agent, window, model, slug, records):
    """The tool result of one listening pass of one window, and its problem: (result, problem).  A result may come with a
    problem (the receipt or the raw answer cannot be taken): the caller records it, then refuses by the problem."""
    if records is None or len(records) != 1:
        agent.event('listen_failed', records=records)
        return None, 'CPA_AGENT_USAGE_UNKNOWN'
    record = records[0]
    if unheard := sum(pfc.AUDIO_NOT_CONSUMED in str(t.get('error', '')) for t in record.get('tried') or []):
        agent.trace.setdefault('audio_not_consumed', {})[window['win']] = unheard
    suffix = hashlib.sha256(record.get('model', model['name']).encode()).hexdigest()[:12]
    remote = f"{agent.ctx.remote_dir}/listen/out/audio/{window['win']}.{suffix}.receipt.json"
    local = _local(agent.ctx, f"listen/receipts/{window['win']}.{slug}.json")
    try:
        agent.ctx.adapters.remote.get(remote, local)
        receipt = json.loads(local.read_text(encoding='utf-8'))
    except (OSError, ValueError, RuntimeError) as exc:
        agent.event('listen_receipt_missing', error=str(exc))
        if record.get('status') == 'OK':    # an answer was used but its spend is unknown: a real gap
            return None, 'CPA_AGENT_USAGE_UNKNOWN'
        # A provider failure (empty answer, quota ...) leaves no receipt and no usage figure in the listening
        # layer: hand the failure to CPA as a tool result; CPA decides whether to retry, move or go on.
        result = {'window': window, 'record': record, 'usage': None, 'usage_unavailable_on_error': True}
        if record.get('status') in ('QUOTA', 'UNAVAILABLE', 'STALL', 'PENDING'):   # not heard now: other recognisers
            result['other_recognisers'] = agent.other_recognisers(window)
        return result, ''
    problem = '' if agent.usage_known(receipt.get('usage')) else 'CPA_AGENT_USAGE_UNKNOWN'     # charged where it is recorded
    result = {'window': window, 'record': record, 'usage': receipt.get('usage'), 'receipt': str(local)}
    if record.get('status') != 'OK' and receipt.get('status') == pfc.AUDIO_NOT_CONSUMED:
        # The spend is charged. There is no raw answer for this unheard audio.
        return {**result, 'other_recognisers': agent.other_recognisers(window)}, problem
    earlier = record.get('attempts')
    if type(earlier) is int and earlier > 1:    # the receipt is the last try's; earlier failed tries have none
        result['earlier_failed_attempts_without_receipt'] = earlier - 1
    if record.get('status') == 'OK':
        mai_rows = (agent.window_mai_recogniser(window) if hasattr(agent, 'window_mai_recogniser')
                    else window_mai(agent, window))
        if mai_rows:
            result['other_recognisers'] = mai_rows
    else:
        if record.get('status') in ('PENDING', 'STALL') and receipt.get('status') == 'RESPONDED':
            # The receipt can land before the timed-out worker writes raw text. Keep the usage and retry the window.
            return {**result, 'other_recognisers': agent.other_recognisers(window)}, problem
        raw_remote = f"{agent.ctx.remote_dir}/listen/out/{window['win']}.{slug}.raw.txt"
        raw_local = _local(agent.ctx, f"listen/raw/{window['win']}.{slug}.txt")
        try:
            agent.ctx.adapters.remote.get(raw_remote, raw_local)
            raw = raw_local.read_text(encoding='utf-8')
        except (OSError, ValueError, RuntimeError) as exc:
            agent.event('listen_raw_missing', error=str(exc))
            return result, 'LISTEN_TOOL_FAILED'
        if hashlib.sha256(raw.encode('utf-8')).hexdigest() != receipt.get('text_sha256'):
            agent.event('listen_raw_mismatch', path=str(raw_local))
            return result, 'LISTEN_TOOL_FAILED'
        result['raw_response'] = raw
    return result, problem


def fetch(agent, key, window, model, slug, *, wait=False):
    """One observation, not yet recorded: (result, problem).  The table's, else heard here (listen_obs.hear: once for all
    runs).  A table result is this run's own window over the stored hearing, with the stored usage, which `record` gives
    to one trace only."""
    def listen():
        return heard(agent, window, model, slug, agent.records(window, model, slug, wait))

    result, problem, reused = listen_obs.hear(listen_obs.table_path(agent.ctx, key), listen_obs.clip_lock(agent.ctx, 'listen'), listen)
    return (listen_obs.shared_result(result, window, with_usage=True) if reused else result), problem


def record(agent, key, sample, window, slug, result):
    """Enter an observation in this run's trace: its `listen_result` event, and its window among the completed ones when it was answered.  Its usage is charged here, not where it was heard, and only when
    this trace is the one that records it (listen_obs.claim; one not in the table is this trace's alone); any other
    trace has it as `reused`, without usage.  Returns (the result as recorded, the charge's problem)."""
    if result is None:
        return None, ''
    mine = not listen_obs.success(result) or listen_obs.claim(listen_obs.table_path(agent.ctx, key), listen_obs.clip_lock(agent.ctx, 'listen'))
    if not mine:
        result = listen_obs.shared_result(result, window)
    problem = agent.charge(result['usage']) if mine and result.get('usage') is not None else ''
    agent.event('listen_result', result=result, obs_key=key, sample=sample, reused=not mine)
    return result, problem


def _names(agent, ids, rule):
    """{cue id: names} the hints tool finds near the cue's readings; only looked up when the rule that reads them is on."""
    if not rule['second_sample']['rules'].get('name_candidate'):
        return {}
    return {h['id']: [n['name'] for n in h['near_names']] for h in agent.hints(ids)['hints'] if h.get('near_names')}


def listen(agent, req, slug, blocks, audits):
    """The agent's listening request, once what it hears is settled: (result, problem).  `blocks` are the blocks that
    hold the asked cues (listen_obs.ask_blocks), `audits` the screen's decision on each (prelisten_dispatch.screen_audit).
    A block the screen answered is not heard.  Each other block is one observation: one `listen_dispatch`, all before any
    hearing, then (taken from the table or heard) one `listen_result` for each sample, the first and, when listen_obs
    .second_sample_reason gives a reason, a second.  The tool result lists the blocks in time order: the block's cues
    and which of them were asked, its window and its hearing (with the second sample and where they differ).  Nothing is
    recorded until everything is heard, so a pass suspended for a rate limit leaves only the dispatches behind."""
    model = m38_model()
    rule = rules('listen_obs')
    clip, prompt = listen_obs.clip_audio_sha256(agent.ctx), listen_obs.prompt_sha256(linked=linked_session(agent.ctx.session))
    ignored = [k for k in ('start', 'end', 'core') if k in req]       # what the ask hears follows from the cues alone

    def sample(block, n):
        audio, core = block['audio'], block['core']                   # the whole block, whoever asked and whatever the screen shows
        key = listen_obs.obs_key(clip, listen_obs.model_id(model), audio, core, 1., prompt, n)
        return key, {'win': listen_obs.window_name(key), 'audio': audio, 'core': core, 'cue_ids': block['cue_ids'],
                     'tempo': 1., 'triggers': [{'reason': req['reason'], 'cue_ids': block['asked']}]}

    heard = []
    for block, audit in zip(blocks, audits, strict=True):
        if audit:
            heard.append((block, None, {'cue_ids': block['cue_ids'], 'asked': block['asked'],
                                        'record': {'status': 'SCREEN_TEXT_ALREADY_VERIFIED'}, 'prelisten': audit}))
            continue
        key, window = sample(block, 0)
        agent.trace['listening_calls'][slug] += 1
        agent.event('listen_dispatch', window=window, model=slug, obs_key=key, sample=0,
                    **({'ignored_request_fields': ignored} if ignored else {}))
        heard.append((block, (key, window), None))
    plan, problem = [], ''
    for block, asked, answered in heard:
        if answered is not None:
            plan.append((answered, [], None))
            continue
        key, window = asked
        result, problem = fetch(agent, key, window, model, slug)
        samples, why = [(key, 0, window, result)], None
        first = result['record'] if result is not None and result['record'].get('status') == 'OK' else None
        readings = {c['id']: [c['text'], agent.jy.text(c['id'])] for c in agent.bcut if c['id'] in block['cue_ids']}
        if first is not None and not problem and (why := listen_obs.second_sample_reason(
                first, block['asked'], readings, _names(agent, block['asked'], rule), rule)):
            key1, window1 = sample(block, 1)
            second, problem = fetch(agent, key1, window1, model, slug)
            samples.append((key1, 1, window1, second))
        plan.append(({'cue_ids': block['cue_ids'], 'asked': block['asked']}, samples, why))
        if problem:
            break
    entries = []
    for head, samples, why in plan:
        recorded = []
        for key, n, window, result in samples:
            result, owed = record(agent, key, n, window, slug, result)
            recorded.append(result)
            problem = problem or owed
        if not samples:
            entries.append(head)
        elif recorded[0] is not None:
            result, second = recorded[0], recorded[1] if len(recorded) > 1 else None
            if second is not None:
                differs = {'differs': listen_obs.differences(result['record'], second['record'])} if second['record'].get('status') == 'OK' else {}
                result = {**result, 'second_sample': {**second, 'reason': why, **differs}}
            entries.append({**head, **result})
    return ({'blocks': entries} if not problem else None), problem


def pending_windows(events):
    """(window, slug, observation key, sample) of every window whose latest listening result is PENDING."""
    latest = {}
    for e in events:
        result = e.get('result') if e.get('event') == 'listen_result' else None
        if isinstance(result, dict) and isinstance(result.get('window'), dict) and isinstance(result.get('record'), dict):
            latest[result['window']['win']] = (result, e)
    return [(r['window'], r['record'].get('slug') or '38m', e['obs_key'], e['sample']) for r, e in latest.values()
            if r['record'].get('status') == 'PENDING']


def settle_pending(agent):
    """Before the final stands: hear the agent's PENDING windows (waiting as the tool says).  Returns (asked_again,
    problem): asked_again when results were handed to the agent, which then gives its final again."""
    windows = pending_windows(agent.trace['events'])
    if not windows:
        return False, ''
    for window, slug, key, sample in windows:
        model = m38_model()
        agent.event('listen_pending_settle', window=window['win'], model=slug)
        result, problem = fetch(agent, key, window, model, slug, wait=True)     # a run before this one may have settled it
        _, owed = record(agent, key, sample, window, slug, result)
        problem = problem or owed
        if problem:
            return False, problem
    agent.event('pending_settled', instruction=PENDING_SETTLED, windows=[w['win'] for w, *_ in windows])
    return True, ''



_HAN_RUN = re.compile(r"[\u4e00-\u9fff]+")


def cue_signal_tier(chat_or_cross_lingual: bool, near_or_mishearing: bool, asym_or_latin_unknown: bool) -> int:
    """Mechanical proper-noun signal tier w(i) in {0, 1, 2, 3}."""
    if chat_or_cross_lingual:
        return 3
    if near_or_mishearing:
        return 2
    if asym_or_latin_unknown:
        return 1
    return 0


def merge_sub_windows(
    block_start_ms: int,
    block_end_ms: int,
    cues: Sequence[tuple[int, int, int, int]],
    margin_ms: int,
    merge_gap_ms: int,
) -> list[SubWindowItem]:
    """Expand tier>0 cues by +/-margin_ms inside [block_start_ms, block_end_ms] and merge gaps <= merge_gap_ms."""
    expanded: list[SubWindowItem] = []
    for cid, start_ms, end_ms, tier in cues:
        if tier <= 0:
            continue
        lo = max(block_start_ms, start_ms - margin_ms)
        hi = min(block_end_ms, end_ms + margin_ms)
        if hi > lo:
            expanded.append({"start_ms": lo, "end_ms": hi, "weight": 10 * tier + 1, "cue_ids": [cid]})
    expanded.sort(key=lambda w: (w["start_ms"], w["end_ms"], tuple(w["cue_ids"])))
    merged: list[SubWindowItem] = []
    for item in expanded:
        if merged and item["start_ms"] - merged[-1]["end_ms"] <= merge_gap_ms:
            prev = merged[-1]
            prev["end_ms"] = max(prev["end_ms"], item["end_ms"])
            prev["weight"] += item["weight"]
            prev["cue_ids"] = sorted(set(prev["cue_ids"]) | set(item["cue_ids"]))
        else:
            merged.append({"start_ms": item["start_ms"], "end_ms": item["end_ms"], "weight": item["weight"], "cue_ids": list(item["cue_ids"])})
    return merged


def _better_dp(a: tuple[int, int, tuple[int, ...], tuple[SubWindowCandidate, ...]],
               b: tuple[int, int, tuple[int, ...], tuple[SubWindowCandidate, ...]]) -> bool:
    if a[0] != b[0]:
        return a[0] > b[0]
    if a[1] != b[1]:
        return a[1] < b[1]
    return a[2] < b[2]


def select_window_mai_knapsack(candidates: Sequence[SubWindowCandidate], max_s: float) -> list[SubWindowCandidate]:
    """Exact 0-1 knapsack DP on 0.1s grid maximizing (total_value, -total_duration_ms, -lex_cue_ids)."""
    cap_ds = int(math.floor(float(max_s) * 10.0 + 1e-9))
    if cap_ds <= 0 or not candidates:
        return []
    ordered: list[SubWindowCandidate] = sorted(
        (cast(SubWindowCandidate, dict(c)) for c in candidates if int(c["end_ms"]) > int(c["start_ms"]) and int(c["weight"]) > 0),
        key=lambda w: (int(w["start_ms"]), int(w["end_ms"]), tuple(int(i) for i in w["cue_ids"])),
    )
    dp: list[tuple[int, int, tuple[int, ...], tuple[SubWindowCandidate, ...]] | None] = [None] * (cap_ds + 1)
    dp[0] = (0, 0, (), ())
    for sw in ordered:
        dur_ms = int(sw["end_ms"]) - int(sw["start_ms"])
        cost_ds = max(1, (dur_ms + 99) // 100)
        if cost_ds > cap_ds:
            continue
        weight = int(sw["weight"])
        cids = tuple(int(i) for i in sw["cue_ids"])
        for c in range(cap_ds, cost_ds - 1, -1):
            prev = dp[c - cost_ds]
            if prev is None:
                continue
            cand = (prev[0] + weight, prev[1] + dur_ms, prev[2] + cids, (*prev[3], sw))
            cur = dp[c]
            if cur is None or _better_dp(cand, cur):
                dp[c] = cand
    best: tuple[int, int, tuple[int, ...], tuple[SubWindowCandidate, ...]] | None = None
    for st in dp:
        if st is not None and (best is None or _better_dp(st, best)):
            best = st
    if best is None:
        return []
    return sorted(best[3], key=lambda w: (int(w["start_ms"]), int(w["end_ms"]), tuple(int(i) for i in w["cue_ids"])))


@require(lambda max_s: isinstance(max_s, (int, float)) and not isinstance(max_s, bool) and math.isfinite(max_s) and max_s >= 0.0)
@require(lambda mode: mode in ("all", "proper_noun_only", "off"))
@ensure(lambda max_s, result: sum(w["audio"][1] - w["audio"][0] for ws in result.values() for w in ws) <= float(max_s) + 1e-6)
@ensure(lambda mode, result: mode != "off" or all(len(ws) == 0 for ws in result.values()))
def plan_clip_window_mai(
    blocks: Sequence[Any],
    cues: Sequence[JsonMap],
    max_s: float,
    mode: str = "proper_noun_only",
    *,
    margin_s: float = 1.5,
    merge_gap_s: float = 1.0,
    signals: Mapping[int, int] | None = None,
) -> dict[tuple[int, ...], list[PlannedSubWindow]]:
    """Deterministic clip-level 0-1 knapsack pre-allocation of approved window_mai sub-windows (order-invariant)."""
    by_id = {int(cast(int, c["id"])): c for c in cues}
    norm_blocks: list[tuple[int, int, tuple[int, ...]]] = []
    for blk in blocks:
        if isinstance(blk, Mapping):
            cids = tuple(int(i) for i in blk.get("cue_ids") or ())
            audio = blk.get("audio")
            if isinstance(audio, (list, tuple)) and len(audio) == 2:
                lo_ms, hi_ms = int(round(float(audio[0]) * 1000)), int(round(float(audio[1]) * 1000))
            else:
                present = [by_id[i] for i in cids if i in by_id]
                if not present:
                    continue
                lo_ms = max(0, int(round(min(float(cast(float, c["start_s"])) for c in present) * 1000)))
                hi_ms = int(round(max(float(cast(float, c["end_s"])) for c in present) * 1000))
        else:
            cids = tuple(int(i) for i in blk)
            present = [by_id[i] for i in cids if i in by_id]
            if not present:
                continue
            lo_ms = max(0, int(round(min(float(cast(float, c["start_s"])) for c in present) * 1000)))
            hi_ms = int(round(max(float(cast(float, c["end_s"])) for c in present) * 1000))
        norm_blocks.append((lo_ms, hi_ms, cids))
    norm_blocks.sort(key=lambda b: (b[0], b[1], b[2]))
    plan: dict[tuple[int, ...], list[PlannedSubWindow]] = {b[2]: [] for b in norm_blocks}
    if mode == "off" or float(max_s) <= 0.0:
        return plan

    margin_ms = max(0, int(round(float(margin_s) * 1000)))
    gap_ms = max(0, int(round(float(merge_gap_s) * 1000)))
    candidates: list[SubWindowCandidate] = []
    for lo_ms, hi_ms, cids in norm_blocks:
        if hi_ms <= lo_ms:
            continue
        if mode == "all":
            candidates.append({
                "start_ms": lo_ms, "end_ms": hi_ms, "weight": max(1, len(cids)),
                "cue_ids": sorted(set(cids)), "_block_key": cids,
            })
            continue
        active: list[tuple[int, int, int, int]] = []
        for cid in cids:
            cue = by_id.get(cid)
            if cue is None:
                continue
            tier = int(signals.get(cid, 0)) if signals is not None else int(cast(int, cue.get("tier", 0)))
            if tier > 0:
                s_ms = max(0, int(round(float(cast(float, cue["start_s"])) * 1000)))
                e_ms = int(round(float(cast(float, cue["end_s"])) * 1000))
                active.append((cid, s_ms, e_ms, tier))
        candidates.extend(
            cast(SubWindowCandidate, {**sw, "_block_key": cids})
            for sw in merge_sub_windows(lo_ms, hi_ms, active, margin_ms, gap_ms)
        )

    picked = select_window_mai_knapsack(candidates, float(max_s))
    for sw in picked:
        lo_ms, hi_ms = int(sw["start_ms"]), int(sw["end_ms"])
        entry: PlannedSubWindow = {
            "win": f"AGMAI-{lo_ms:09d}-{hi_ms:09d}",
            "audio": [round(lo_ms / 1000.0, 3), round(hi_ms / 1000.0, 3)],
            "core": [round(lo_ms / 1000.0, 3), round(hi_ms / 1000.0, 3)],
            "cue_ids": list(sw["cue_ids"]),
            "weight": int(sw["weight"]),
        }
        bkey = sw.get("_block_key", ())
        if bkey in plan:
            plan[bkey].append(entry)
    return plan


def _han_hotword_near_hit(readings: Sequence[str], hotword_keys: Sequence[tuple[str, tuple[str, ...]]]) -> bool:
    """True when a >=3-syllable pure-Han hotword is Hamming distance 1 in sound_key space (not both identical)."""
    from . import name_match

    if len(readings) >= 2 and len({"".join(_HAN_RUN.findall(r)) for r in readings}) == 1:
        return False
    for hw, hw_key in hotword_keys:
        if len(readings) >= 2 and all(hw in r for r in readings):
            continue
        klen = len(hw_key)
        for text in readings:
            if hw in text:
                continue
            for run in _HAN_RUN.findall(text):
                if len(run) < klen:
                    continue
                for i in range(len(run) - klen + 1):
                    sub = run[i:i + klen]
                    if sub == hw or name_match._is_common_word_span(sub):
                        continue
                    if len(readings) >= 2 and all(sub in r for r in readings):
                        continue
                    sk = name_match.sound_key(sub)
                    if sk is not None and len(sk) == klen and sum(a != b for a, b in zip(sk, hw_key, strict=True)) == 1:
                        return True
    return False


def _collect_proper_noun_entries(
    ctx: Any, session: JsonMap, work: JsonMap,
) -> tuple[Any, list[tuple[str, tuple[str, ...]]], set[str], list[Any]]:
    from . import candidate_recall, context_hotwords, mishearing, name_match, playbook_evidence as pe

    extra_weak = candidate_recall.step3_graph_entries(ctx) if ctx is not None else ()
    participants = cast("Sequence[Any]", session.get("participants") or ())
    names = name_match.entries(participants, extra_weak=extra_weak)
    known = {n for n, _ in names}
    work_terms = [t for x in cast("Sequence[object]", work.get("names") or ()) if (t := str(x or "").strip())]
    names += [(t, ()) for t in dict.fromkeys(work_terms) if t not in known]

    repo_root = Path(__file__).resolve().parents[3]
    mai_terms: list[str] = []
    with contextlib.suppress(Exception):
        mai_terms.extend(str(x or "").strip() for x in context_hotwords.channel_hotwords(repo_root))
    if ctx is not None and hasattr(ctx, "clip_dir"):
        with contextlib.suppress(Exception):
            mai_terms.extend(str(x or "").strip() for x in context_hotwords.dynamic_mai_hotwords(ctx))
    mai_hotword_list = [t for t in dict.fromkeys(mai_terms) if t]

    strong_spellings: set[str] = {s for n, al in names.primary_rows for s in (n, *al) if len(s) >= 2}
    strong_spellings.update(t for t in work_terms if len(t) >= 2)
    strong_spellings.update(t for t in mai_hotword_list if len(t) >= 2)

    han_hotwords: list[tuple[str, tuple[str, ...]]] = []
    seen_han: set[str] = set()
    for s in (*(s for n, al in names.primary_rows for s in (n, *al)), *mai_hotword_list):
        if s not in seen_han and len(s) >= 3 and _HAN_RUN.fullmatch(s):
            seen_han.add(s)
            sk = name_match.sound_key(s)
            if sk is not None and len(sk) >= 3:
                han_hotwords.append((s, sk))
    task_dir = ctx.clip_dir.parent.parent if (ctx is not None and hasattr(ctx, "clip_dir")) else None
    pairs: list[Any] = list(mishearing.load_pairs())
    if task_dir is not None:
        with contextlib.suppress(Exception):
            pairs.extend(pe.observed_mishearings(task_dir))
    return names, han_hotwords, strong_spellings, pairs


def extract_clip_proper_noun_signals(agent: Any) -> dict[int, int]:
    """Mechanical Tier 1-3 proper-noun signal predicate over frozen pre-Step-3 inputs."""
    from . import mishearing, name_match, playbook_evidence as pe

    bcut = list(getattr(agent, "bcut", None) or ())
    if not bcut:
        return {}
    ctx = getattr(agent, "ctx", None)
    jy = getattr(agent, "jy", None)
    work = getattr(agent, "work", None) or {}
    session = getattr(ctx, "session", None) or {}
    rows: list[Any] = []
    if hasattr(agent, "chat"):
        with contextlib.suppress(Exception):
            rows, _unknown = agent.chat()
    names, han_hotwords, strong_spellings, pairs = _collect_proper_noun_entries(ctx, session, work)
    spellings = {n: [n, *al] for n, al in names}
    heard = {int(c["id"]): [t for t in (str(c.get("text") or ""), str(jy.text(c["id"]) if jy else "")) if t] for c in bcut}
    order = [int(c["id"]) for c in bcut]
    all_hits = {int(c["id"]): pe.readout_matches(c, heard[int(c["id"])], rows) for c in bcut}
    thanked = pe.senders_read_next(bcut, all_hits, heard)
    heads = pe.misheard_heads(pairs)
    begun = pe.begun_mishearings(heard, heads)
    echoes = pe.extra_echo_hints(heard, order, rows, names, heads, cues=bcut)
    ascii_patterns = [
        (s.casefold(), re.compile(rf"(?<![A-Za-z0-9]){re.escape(s)}(?![A-Za-z0-9])", re.IGNORECASE))
        for s in sorted(strong_spellings) if s.isascii()
    ]
    non_ascii_spellings = [s for s in sorted(strong_spellings) if not s.isascii()]

    tiers: dict[int, int] = {}
    for cue in bcut:
        cid = int(cue["id"])
        readings = heard[cid]
        if not readings:
            tiers[cid] = 0
            continue
        near = list(dict.fromkeys(
            n for t in readings for n in (*name_match.near_names(t, names), *name_match.near_full_names(t, names))
        ))
        agreed_near = {n for n in near if len(readings) >= 2 and all(any(sp in r for sp in spellings[n]) for r in readings)}
        open_near = [n for n in near if n not in agreed_near]
        near_in_chat = any(bool(pe.said_in_chat_around(spellings[n], cue, rows)) for n in open_near)
        xl_hits = name_match.cross_lingual_matches(readings, names)
        echo_row = echoes.get(cid) or {}
        echo_strong = bool(echo_row.get("chat_confirmed_noun_echo")) or any(
            bool(row.get("phonetic_candidates")) for row in (echo_row.get("shared_skeleton") or ()) if isinstance(row, Mapping)
        )
        t3 = near_in_chat or bool(xl_hits) or echo_strong or (cid in thanked)
        t2 = (
            bool(open_near)
            or _han_hotword_near_hit(readings, han_hotwords)
            or bool(mishearing.relevant_pairs(pairs, readings))
            or bool(pe.combined_mishearings(readings, pairs))
            or (cid in begun)
        )
        asym_pn = False
        if len(readings) >= 2 and readings[0] != readings[1]:
            in0 = {k for k, pat in ascii_patterns if pat.search(readings[0])} | {
                s for s in non_ascii_spellings if s in readings[0]
            }
            in1 = {k for k, pat in ascii_patterns if pat.search(readings[1])} | {
                s for s in non_ascii_spellings if s in readings[1]
            }
            asym_pn = bool(in0 ^ in1)
        latin_sets = [set(name_match.unknown_latin(t, names)) for t in readings]
        latin_union = latin_sets[0].union(*latin_sets[1:]) if latin_sets else set()
        latin_inter = latin_sets[0].intersection(*latin_sets[1:]) if len(latin_sets) >= 2 else set()
        latin_unk = bool(latin_union - latin_inter)
        t1 = asym_pn or latin_unk
        tiers[cid] = cue_signal_tier(t3, t2, t1)
    return tiers


def build_agent_window_mai_plan(agent: Any) -> dict[tuple[int, ...], list[PlannedSubWindow]]:
    """Compute the frozen clip-level window_mai plan once before any agent requests listening windows."""
    cfg = window_mai_config()
    bcut = list(getattr(agent, "bcut", None) or ())
    cut_len = float(getattr(agent, "cut_len", 0.0) or 0.0)
    if not bcut or cut_len <= 0.0:
        return {}
    obs_rule = cast("Mapping[str, object]", rules("listen_obs"))
    cap = cast("Mapping[str, float]", obs_rule["blocks"])
    block_ids = listen_obs.blocks_of(bcut, cut_len, float(cap["cap_s"]), float(cap["min_s"]))
    blocks = [{"cue_ids": list(b), **listen_obs.window_of(b, bcut, cut_len, cast(Any, obs_rule))} for b in block_ids]
    signals = extract_clip_proper_noun_signals(agent) if cfg.mode == "proper_noun_only" else None
    return plan_clip_window_mai(
        blocks, bcut, cfg.max_s, cfg.mode,
        margin_s=cfg.margin_s, merge_gap_s=cfg.merge_gap_s, signals=signals,
    )


def window_mai(agent: Any, window: Any) -> list[JsonObject]:
    """MAI-2.5 (with channel + session/danmaku dynamic hotwords) as a co-listener on Step 3 re-listen windows when
    whole-clip MAI is not already in `agent.others`.  Executes pure set intersection against the frozen clip plan."""
    if 'mai' in (getattr(agent, 'others', None) or {}):
        return []
    if hasattr(agent, 'window_mai_recogniser'):
        return cast("list[JsonObject]", agent.window_mai_recogniser(window))
    cfg = window_mai_config()
    if cfg.mode == 'off':
        return []
    ctx = getattr(agent, 'ctx', None)
    if ctx is None or not hasattr(agent, 'other_recognisers'):
        return []
    plan = getattr(agent, 'window_mai_plan', None)
    if plan is None and getattr(agent, 'bcut', None) is not None:
        plan = build_agent_window_mai_plan(agent)
    if plan is not None:
        win_lo, win_hi = float(window['audio'][0]), float(window['audio'][1])
        seen: set[str] = set()
        selected: list[PlannedSubWindow] = []
        for ws in plan.values():
            for sw in ws:
                if sw['win'] not in seen and sw['audio'][0] >= win_lo - 1e-6 and sw['audio'][1] <= win_hi + 1e-6:
                    seen.add(sw['win'])
                    selected.append(sw)
        selected.sort(key=lambda w: (w['audio'][0], w['audio'][1], w['win']))
        if not selected:
            return []
        pass_label = f"{window['win']}-mai"
        pass_windows: Any = selected
    else:
        pass_windows, pass_label = [window], window['win']
    whole_mai: Mapping[str, Any] | None = None
    whole_path = ctx.clip_dir / "witness/mai.json"
    if whole_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            parsed = json.loads(whole_path.read_text(encoding="utf-8"))
            if isinstance(parsed, Mapping):
                whole_mai = parsed
    gate_snap = _mai_gate_rt.peek_mai_gate_snapshot(gate_dir=effective_mai_gate_dir())
    if should_short_circuit_window_mai(getattr(agent, 'others', None) or {}, whole_mai, gate_snap, now_utc=time.time()):
        from . import recogniser_witness
        health_path = ctx.clip_dir / "subs/recogniser-health.json"
        existing_req = 0
        if health_path.is_file():
            with contextlib.suppress(OSError, ValueError):
                existing_req = int((json.loads(health_path.read_text(encoding="utf-8")).get("mai") or {}).get("requested", 0))
        if existing_req == 0:
            src = gate_snap if isinstance(gate_snap, Mapping) and gate_snap.get("state") == "QUOTA_EXHAUSTED" else (whole_mai or {})
            detail = {
                "http_status": src.get("last_http_status") or src.get("http_status") or 429,
                "provider_error_code": src.get("provider_error_code"),
                "provider_error_message": src.get("provider_error_message"),
                "cooldown_until_utc": src.get("until_utc") or src.get("cooldown_until_utc"),
            }
            recogniser_witness.note(ctx, [("mai", "UNAVAILABLE", "MAI_QUOTA_COOLDOWN_SKIPPED", detail)])
        return []
    from . import playbook_step3 as pb
    with pb._clip_lock(ctx, 'witness'):
        records = pb._asr_window_pass(ctx, pass_label, pass_windows, ('mai',), stats_out={})
    for r in records:
        if r.get('provider') == 'mai':
            _mai_gate_rt.mirror_quota_snapshot_from_record(r, gate_dir=effective_mai_gate_dir())
    audio_by_win = {w['win']: w.get('audio') for w in pass_windows}
    return [{'recogniser': 'mai', 'status': 'OK',
             **({'audio': audio_by_win[r['win']]} if r.get('win') in audio_by_win and audio_by_win[r['win']] else {}),
             'text': ''.join(str(seg.get('text') or '') for seg in r.get('segments') or [])}
            for r in records if r.get('provider') == 'mai' and r.get('status') == 'OK']


def cue_readings(agent: Any) -> dict[int, dict[str, str]]:
    """Attach `listen/obs`, `listen/out`, and trace blind-listen records to `agent.bcut` via `evidence_attach`."""
    from . import evidence_attach

    extras = [
        ev["result"] for ev in (agent.trace.get("events") or ())
        if isinstance(ev, dict) and ev.get("event") == "listen_result" and isinstance(ev.get("result"), dict)
    ]
    return evidence_attach.attach_observations(
        agent.bcut, evidence_attach.load_clip_observations(agent.ctx.clip_dir, extras)
    )
