"""Single-VOD (N=1) unified clause splitting and witness voice-group extraction.

Splits a single-VOD subtitle cue into clause-level segments using:
1. Witness ASR (MOSS / MAI / Jianying) segment boundaries and speaker tags
2. Punctuation breaks (hard breaks ``。！？!?`` / ``--`` / ``…`` and soft breaks)
3. Structural substantive-clause predicates via ``sound_match.no_words`` and
   discourse handoff signals (hard break or Q&A/vocative handoff) — ZERO
   hardcoded single-character Chinese whitelists.

Pure Python stdlib + numpy only (OCI3 ``venv-main`` safe).
"""
from __future__ import annotations

import functools
import importlib
import inspect
import math
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np

_F = TypeVar("_F", bound=Callable[..., Any])

try:
    from . import sound_match
    from .single_vod_types import CueInput, WitnessCueInfo, WitnessSegment, WitnessSpan
except ImportError:  # pragma: no cover - direct file load by contract-gate law verifier
    import sys as _sys
    from pathlib import Path as _Path

    _repo_root = str(_Path(__file__).resolve().parents[3])
    if _repo_root not in _sys.path:
        _sys.path.insert(0, _repo_root)
    from src.autoslice.manual_lane import sound_match
    from src.autoslice.manual_lane.single_vod_types import CueInput, WitnessCueInfo, WitnessSegment, WitnessSpan

if TYPE_CHECKING:
    class _IcontractNS:
        @staticmethod
        def require(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]: ...
        @staticmethod
        def ensure(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]: ...

    icontract = _IcontractNS
else:
    try:  # pragma: no cover - optional in OCI3 venv-main
        _ic = importlib.import_module("icontract")
        ensure, require = _ic.ensure, _ic.require
    except ImportError:  # pragma: no cover - executable stdlib fallback shim
        def _mk_contract(pred: Callable[..., Any], check_result: bool) -> Callable[[_F], _F]:
            def _dec(fn: _F) -> _F:
                sig = inspect.signature(fn)
                pnames = set(inspect.signature(pred).parameters)

                @functools.wraps(fn)
                def _wrap(*a: Any, **k: Any) -> Any:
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

                return _wrap  # type: ignore[return-value]
            return _dec

        def require(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
            return _mk_contract(pred, False)

        def ensure(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
            return _mk_contract(pred, True)

    class _IcontractNS:
        require = staticmethod(require)
        ensure = staticmethod(ensure)

    icontract = _IcontractNS

_NOTE_RE = re.compile(r"[（(][^（）()]*[）)]")
_PUNCT_STRIP_RE = re.compile(r"[\s，,。\.！？!\?、；;：:\"“”'‘’（）()【】\[\]—\-…·~～《》<>「」『』]+")
_HARD_PUNCT_RE = re.compile(r"[。！？!?…]|--")
_SPLIT_PUNCT_RE = re.compile(r"([。！？!?，,；;…]+|--|(?<![A-Za-z0-9\s])\s+|\s+(?![A-Za-z0-9\s]))")
_QA_END_RE = re.compile(r"[？?]\s*$")


@dataclass(frozen=True)
class ClauseSegment:
    """One clause-level segment inside a cue (or an unsplit cue)."""

    parent_idx: int
    start_ms: int
    end_ms: int
    text: str
    split_reason: str = ""
    witness_group: str = ""
    hard_break_before: bool = False
    qa_or_voc_handoff: bool = False


def _strip_stage_notes(text: str) -> str:
    s = text
    while True:
        nxt = _NOTE_RE.sub("", s)
        if nxt == s:
            return s
        s = nxt


def _paren_note_ranges(text: str) -> list[tuple[int, int]]:
    stack: list[int] = []
    ranges: list[tuple[int, int]] = []
    for idx, ch in enumerate(text):
        if ch in ("(", "（"):
            stack.append(idx)
        elif ch in (")", "）") and stack:
            start = stack.pop()
            if not stack:
                ranges.append((start, idx + 1))
    return ranges


@icontract.ensure(lambda result: isinstance(result, str) and result == result.lower() and " " not in result)
def norm_key(text: str) -> str:
    """Normalize text to punctuation/whitespace/note-free lowercase key (idempotent)."""
    cleaned = _strip_stage_notes(unicodedata.normalize("NFKC", str(text or "")))
    cleaned = _PUNCT_STRIP_RE.sub("", cleaned)
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", cleaned).lower()
        if unicodedata.category(ch)[0] in ("L", "N")
    )


@icontract.ensure(lambda result: isinstance(result, bool))
def is_substantive_clause(
    raw_clause: str,
    *,
    hard_break_before: bool = False,
    qa_or_voc_handoff: bool = False,
) -> bool:
    """Structural substantive-clause predicate (Module C.1, zero char whitelist).

    A clause is substantive iff it carries content words (``not sound_match.no_words``)
    OR is at least 1 normalized character following a hard break or Q&A/vocative handoff.
    """
    ck = norm_key(raw_clause)
    if not ck:
        return False
    return (not sound_match.no_words(raw_clause)) or (
        len(ck) >= 1 and (hard_break_before or qa_or_voc_handoff)
    )


@icontract.ensure(lambda result: result in ("CUT_CLAUSE", "MERGE_CLAUSE"))
def decide_clause_cut(
    has_content_words: bool,
    char_len: int,
    hard_break_before: bool,
    qa_or_voc_handoff: bool,
    right_substantive: bool,
    split_boundary: bool,
) -> str:
    """Discrete clause-cut decision mirroring ``specs/SingleVodGateSpec.hs``."""
    left_ok = has_content_words or (char_len >= 1 and (hard_break_before or qa_or_voc_handoff))
    if split_boundary and left_ok and right_substantive:
        return "CUT_CLAUSE"
    return "MERGE_CLAUSE"


def _phrase_clauses_with_spans(text: str) -> list[tuple[str, bool, bool, int, int]]:
    """Split text into ``(clause_text, hard_break_before, qa_handoff_before, raw_start, raw_end)`` outside stage notes."""
    raw = str(text or "").strip()
    if not raw:
        return []
    note_ranges = _paren_note_ranges(raw)
    merged: list[tuple[str, bool, bool, int, int]] = []
    seg_start = 0
    hard_before = False
    qa_before = False
    for m in _SPLIT_PUNCT_RE.finditer(raw):
        ms, me = m.start(), m.end()
        if any(ns < me and ms < ne for ns, ne in note_ranges):
            continue
        tok = m.group(0)
        is_hard = bool(_HARD_PUNCT_RE.search(tok))
        is_qa = bool(_QA_END_RE.search(tok))
        piece = raw[seg_start:me].strip()
        if piece:
            ps = seg_start + (len(raw[seg_start:me]) - len(raw[seg_start:me].lstrip()))
            pe = me - (len(raw[seg_start:me]) - len(raw[seg_start:me].rstrip()))
            if not norm_key(piece) and merged:
                _, phb, pqa, pps, _ = merged[-1]
                merged[-1] = (raw[pps:pe].strip(), phb, pqa, pps, pe)
                hard_before = hard_before or is_hard
                qa_before = qa_before or is_qa
            else:
                merged.append((piece, hard_before, qa_before, ps, pe))
                hard_before = is_hard
                qa_before = is_qa
        else:
            hard_before = hard_before or is_hard
            qa_before = qa_before or is_qa
        seg_start = me
    tail = raw[seg_start:].strip()
    if tail:
        ps = seg_start + (len(raw[seg_start:]) - len(raw[seg_start:].lstrip()))
        pe = len(raw)
        if not norm_key(tail) and merged:
            _, phb, pqa, pps, _ = merged[-1]
            merged[-1] = (raw[pps:pe].strip(), phb, pqa, pps, pe)
        else:
            merged.append((tail, hard_before, qa_before, ps, pe))
    return merged


@icontract.ensure(lambda result: isinstance(result, list))
def phrase_clauses(text: str) -> list[tuple[str, bool, bool]]:
    """Split text into ``(clause_text, hard_break_before, qa_handoff_before)`` tuples."""
    return [(c, hb, qa) for c, hb, qa, _, _ in _phrase_clauses_with_spans(text)]


def _overlap_ms(a0: int, a1: int, b0: int, b1: int) -> int:
    return max(0, min(a1, b1) - max(a0, b0))


@icontract.ensure(lambda cues, result: len(result) == len(cues))
def extract_witness_groups(
    cues: Sequence[CueInput],
    witness_segments: Sequence[WitnessSegment] | None,
    *,
    min_mixed_ms: int = 240,
    min_mixed_share: float = 0.22,
) -> list[WitnessCueInfo]:
    """Map witness diarization segments (e.g. MOSS) onto each cue.

    Returns one dict per cue: ``{"group": str, "mixed": bool, "spans": list[dict]}``.
    """
    segs: list[tuple[int, int, str, str]] = []
    for seg in witness_segments or ():
        s_ms = int(seg["start_ms"]) if "start_ms" in seg else int(round(float(seg.get("start_s", 0.0)) * 1000))
        e_ms = int(seg["end_ms"]) if "end_ms" in seg else int(round(float(seg.get("end_s", 0.0)) * 1000))
        grp = str(seg.get("speaker") or seg.get("group") or seg.get("spk") or "").strip()
        if e_ms > s_ms and grp:
            segs.append((s_ms, e_ms, grp, str(seg.get("text") or "")))

    out: list[WitnessCueInfo] = []
    for cue in cues:
        cs = int(cue["start_ms"]) if "start_ms" in cue else int(round(float(cue.get("start_s", 0.0)) * 1000))
        ce = int(cue["end_ms"]) if "end_ms" in cue else int(round(float(cue.get("end_s", 0.0)) * 1000))
        by_grp: dict[str, int] = {}
        spans: list[WitnessSpan] = []
        for s_ms, e_ms, grp, _ in segs:
            ov = _overlap_ms(cs, ce, s_ms, e_ms)
            if ov <= 0:
                continue
            by_grp[grp] = by_grp.get(grp, 0) + ov
            spans.append(
                {
                    "start_ms": max(cs, s_ms),
                    "end_ms": min(ce, e_ms),
                    "group": grp,
                    "ov_ms": ov,
                }
            )
        if not by_grp:
            out.append({"group": "", "mixed": False, "spans": []})
            continue
        ranked = sorted(by_grp.items(), key=lambda kv: (-kv[1], kv[0]))
        total_ov = sum(v for _, v in ranked)
        top_grp = ranked[0][0]
        mixed = False
        if len(ranked) >= 2:
            second_ov = ranked[1][1]
            if second_ov >= min_mixed_ms and (second_ov / max(total_ov, 1)) >= min_mixed_share:
                mixed = True
        out.append({"group": top_grp, "mixed": mixed, "spans": spans})
    return out


def _allocate_clause_times(
    start_ms: int,
    end_ms: int,
    clauses: Sequence[str],
    witness_spans: Sequence[WitnessSpan] = (),
    min_clause_ms: int = 220,
) -> list[tuple[int, int]]:
    """Allocate monotonic, non-overlapping ``[start_ms, end_ms]`` spans to clauses."""
    n = len(clauses)
    total = max(1, end_ms - start_ms)
    if n <= 1:
        return [(start_ms, max(start_ms + 1, end_ms))]

    # Prefer witness group-switch timestamps when count matches n-1 switches.
    switches: list[int] = []
    prev_g = ""
    for sp in sorted(witness_spans, key=lambda x: (x["start_ms"], x["end_ms"])):
        g = str(sp.get("group") or "")
        if prev_g and g and g != prev_g:
            t_sw = int(sp["start_ms"])
            if start_ms + min_clause_ms <= t_sw <= end_ms - min_clause_ms:
                switches.append(t_sw)
        if g:
            prev_g = g
    if len(switches) == n - 1:
        pts = [start_ms, *switches, end_ms]
        return [(pts[i], pts[i + 1]) for i in range(n)]

    weights = [max(1, len(norm_key(c))) for c in clauses]
    w_sum = sum(weights)
    spans: list[tuple[int, int]] = []
    cur = start_ms
    acc = 0
    for i, w in enumerate(weights):
        acc += w
        if i == n - 1:
            nxt = end_ms
        else:
            nxt = start_ms + int(round(total * acc / w_sum))
            nxt = max(cur + 1, min(end_ms - (n - 1 - i), nxt))
        spans.append((cur, nxt))
        cur = nxt
    return spans


@icontract.ensure(lambda start_ms, end_ms, result: len(result) >= 1 and result[0].start_ms == start_ms and result[-1].end_ms == max(start_ms + 1, end_ms))
def split_line_clauses_single_vod(
    parent_idx: int,
    start_ms: int,
    end_ms: int,
    text: str,
    *,
    witness_info: WitnessCueInfo | None = None,
    vocative_names: Sequence[str] = (),
    min_clause_ms: int = 240,
) -> list[ClauseSegment]:
    """Split one cue into clause segments when justified by hard break, witness mix, or vocative handoff."""
    end_ms = max(start_ms + 1, end_ms)
    raw = str(text or "").strip()
    w_group = str(witness_info["group"]) if witness_info is not None else ""
    w_mixed = bool(witness_info["mixed"]) if witness_info is not None else False
    w_spans: list[WitnessSpan] = list(witness_info["spans"]) if witness_info is not None else []
    whole = [ClauseSegment(parent_idx, start_ms, end_ms, raw, "", w_group)]

    clauses = _phrase_clauses_with_spans(raw)
    if len(clauses) <= 1:
        return whole

    # Check whether each boundary should cut via decide_clause_cut (matches Haskell spec).
    names_norm = [norm_key(nm) for nm in vocative_names if len(norm_key(nm)) >= 2]
    kept: list[tuple[str, bool, bool, int, int]] = [clauses[0]]
    reasons: list[str] = []

    for idx in range(1, len(clauses)):
        left_txt, left_hb, left_qa, left_s, _ = kept[-1]
        right_txt, right_hb, right_qa, _, right_e = clauses[idx]
        left_k = norm_key(left_txt)
        voc_handoff = any(nm in left_k for nm in names_norm)
        qa_or_voc = right_qa or voc_handoff
        split_boundary = bool(right_hb or w_mixed or qa_or_voc)
        right_sub = is_substantive_clause(right_txt, hard_break_before=right_hb, qa_or_voc_handoff=qa_or_voc)
        decision = decide_clause_cut(
            has_content_words=not sound_match.no_words(left_txt),
            char_len=len(left_k),
            hard_break_before=left_hb,
            qa_or_voc_handoff=left_qa or voc_handoff,
            right_substantive=right_sub,
            split_boundary=split_boundary,
        )
        if decision == "CUT_CLAUSE":
            kept.append((right_txt, right_hb, qa_or_voc, clauses[idx][3], right_e))
            reasons.append("witness_mixed" if w_mixed else ("qa_voc" if qa_or_voc else "hard_punct"))
        else:
            kept[-1] = (raw[left_s:right_e].strip(), left_hb, left_qa, left_s, right_e)

    if len(kept) <= 1:
        return whole

    # Ensure each split piece meets minimum duration; otherwise keep unsplit.
    spans = _allocate_clause_times(start_ms, end_ms, [c[0] for c in kept], w_spans, min_clause_ms=min_clause_ms)
    if any((e - s) < min_clause_ms for s, e in spans):
        return whole

    # Assign per-clause dominant witness group when available.
    out: list[ClauseSegment] = []
    for i, ((ctxt, hb, qv, _, _), (cs, ce)) in enumerate(zip(kept, spans, strict=True)):
        cg = w_group
        if w_spans:
            ov_by_g: dict[str, int] = {}
            for sp in w_spans:
                ov = _overlap_ms(cs, ce, int(sp["start_ms"]), int(sp["end_ms"]))
                if ov > 0 and (g := str(sp.get("group") or "")):
                    ov_by_g[g] = ov_by_g.get(g, 0) + ov
            if ov_by_g:
                cg = max(ov_by_g.items(), key=lambda kv: (kv[1], kv[0]))[0]
        rsn = reasons[min(i, len(reasons) - 1)] if reasons else "clause_split"
        out.append(ClauseSegment(parent_idx, cs, ce, ctxt, rsn, cg, hb, qv))
    return out


# --------------------------------------------------------------------------- Multi-Engine Witness & Clause Attribution

MIXED_VOICE_GROUP = "__mixed__"
_SELF_ID_CLAUSE_RE = re.compile(r"(?:我是|我叫|我就是|本人)")
_QUESTION_END_CLAUSE_RE = re.compile(r"[？?吗呢吧嘛呀啊]$")
_SHORT_REPLY_CLAUSE_RE = re.compile(r"^(?:嗯+|啊+|哦+|噢+|对+|是+|好+|行+|可以|没问题|不是|没有|不+|哈+)")


def _logsumexp_rows(x: np.ndarray) -> np.ndarray:
    m = np.max(x, axis=1, keepdims=True)
    return m + np.log(np.maximum(np.sum(np.exp(x - m), axis=1, keepdims=True), 1e-12))


def _parse_witness_segs(segs: Sequence[WitnessSegment], lo_ms: int | None = None, hi_ms: int | None = None) -> list[tuple[int, int, str, str]]:
    parsed: list[tuple[int, int, str, str]] = []
    for sg in segs:
        spk = sg.get("speaker")
        if spk is None or not str(spk).strip():
            continue
        st = int(sg["start_ms"]) if "start_ms" in sg else round(float(sg.get("start", 0.0)) * 1000)
        en = int(sg["end_ms"]) if "end_ms" in sg else round(float(sg.get("end", 0.0)) * 1000)
        if en > st and (lo_ms is None or en > lo_ms) and (hi_ms is None or st < hi_ms):
            parsed.append((st, en, str(spk).strip(), norm_key(str(sg.get("text") or ""))))
    return parsed


@icontract.ensure(lambda cues_ms, result: all(len(v) == len(cues_ms) for v in result.values()))
def extract_multi_engine_witness_groups(
    cues_ms: Sequence[tuple[int, int]],
    witness_segments: Mapping[str, Sequence[WitnessSegment]],
    *,
    texts: Sequence[str] | None = None,
) -> dict[str, list[tuple[str | None, float]]]:
    """Align multi-engine (e.g. MAI + MOSS) witness speaker groups to cue spans."""
    out: dict[str, list[tuple[str | None, float]]] = {}
    for eng, segs in witness_segments.items():
        if not segs:
            continue
        parsed = _parse_witness_segs(segs)
        if not parsed:
            continue
        rows: list[tuple[str | None, float]] = []
        for idx, (cs, ce) in enumerate(cues_ms):
            dur = max(1, ce - cs)
            ov_c: Counter[str] = Counter()
            near: list[tuple[str, str]] = []
            for st, en, spk, sk in parsed:
                ov = min(ce, en) - max(cs, st)
                if ov > 0:
                    ov_c[spk] += ov
                if en > cs - 1800 and st < ce + 1800 and sk:
                    near.append((spk, sk))
            let_c: Counter[str] = Counter()
            cue_k = norm_key(str(texts[idx])) if texts is not None and idx < len(texts) else ""
            if cue_k and near:
                w_str = "".join(sk for _, sk in near)
                w_who = [spk for spk, sk in near for _ in sk]
                for m in SequenceMatcher(None, cue_k, w_str, autojunk=False).get_matching_blocks():
                    for d in range(m.size):
                        let_c[w_who[m.b + d]] += 1
            if len(let_c) >= 2:
                rk_l = let_c.most_common(2)
                if rk_l[1][1] >= 2 and rk_l[1][1] / max(1, sum(let_c.values())) >= 0.25:
                    rows.append((MIXED_VOICE_GROUP, 0.0))
                    continue
            if not ov_c and not let_c:
                rows.append((None, 0.0))
            elif ov_c:
                rk = ov_c.most_common(2)
                top_g, top_ms = rk[0]
                if len(rk) > 1 and rk[1][1] >= 250 and rk[1][1] / dur >= 0.25:
                    rows.append((MIXED_VOICE_GROUP, 0.0))
                else:
                    cov = min(1.0, top_ms / dur)
                    if let_c:
                        tl, cl = let_c.most_common(1)[0]
                        if cl >= max(2, round(0.6 * len(cue_k))):
                            top_g, cov = tl, max(cov, min(1.0, cl / max(1, len(cue_k))))
                    rows.append((top_g, cov))
            else:
                tl, cl = let_c.most_common(1)[0]
                rows.append((tl, min(1.0, cl / max(1, len(cue_k)))))
        out[str(eng)] = rows
    return out


@icontract.ensure(lambda result: all(0.0 <= pur <= 1.0 + 1e-9 for em in result.values() for _, pur in em.values()))
def estimate_voice_group_posteriors(
    post_current: np.ndarray,
    durations_s: np.ndarray,
    witness_groups: Mapping[str, Sequence[tuple[str | None, float]]],
) -> dict[str, dict[str, tuple[np.ndarray, float]]]:
    """Estimate ``{engine: {group_id: (P(speaker | group), purity)}}`` for one clip."""
    k_cnt = post_current.shape[1]
    out: dict[str, dict[str, tuple[np.ndarray, float]]] = {}
    if k_cnt < 2 or not witness_groups:
        return out
    max_ent = math.log(k_cnt)
    for eng, rgs in witness_groups.items():
        c_mass: dict[str, np.ndarray] = defaultdict(lambda: np.full(k_cnt, 0.35, dtype=np.float64))
        c_cnt: Counter[str] = Counter()
        for t, (gid, cov) in enumerate(rgs):
            if gid is None or gid == MIXED_VOICE_GROUP or cov < 0.35:
                continue
            aw = cov * (durations_s[t] / (durations_s[t] + 0.8)) * (1.0 if durations_s[t] >= 0.85 else 0.25)
            c_mass[gid] += aw * post_current[t]
            c_cnt[gid] += 1
        emap: dict[str, tuple[np.ndarray, float]] = {}
        for gid, mass in c_mass.items():
            if c_cnt[gid] < 2:
                continue
            p_c = mass / float(np.sum(mass))
            ent = -float(np.sum(p_c * np.log(np.clip(p_c, 1e-9, 1.0))))
            emap[gid] = (p_c, max(0.0, 1.0 - ent / max(max_ent, 1e-6)))
        if emap:
            out[str(eng)] = emap
    return out


@icontract.ensure(lambda post_current, result: result.shape == post_current.shape and np.all(np.isfinite(result)) and np.all(result <= 1e-9))
def soft_voice_group_potentials(
    post_current: np.ndarray,
    durations_s: np.ndarray,
    witness_groups: Mapping[str, Sequence[tuple[str | None, float]]],
) -> np.ndarray:
    """Entropy-damped soft voice-group unary log-potentials."""
    u_grp = np.zeros_like(post_current, dtype=np.float64)
    g_models = estimate_voice_group_posteriors(post_current, durations_s, witness_groups)
    for eng, emap in g_models.items():
        for t, (gid, cov) in enumerate(witness_groups[eng]):
            if gid in emap and cov >= 0.30:
                p_c, purity = emap[gid]
                trust = 0.55 if durations_s[t] < 0.45 else 1.0
                u_grp[t] += (1.35 * cov * trust * (0.5 + 0.5 * purity)) * np.log(np.clip(p_c, 1e-6, 1.0))
    return u_grp


@dataclass(frozen=True)
class AssignedClause:
    """Clause segment with resolved speaker name and attribution reason."""

    text: str
    start_ms: int
    end_ms: int
    speaker: str
    by: str


@icontract.ensure(lambda participants, result: len(result) >= 1 and all(seg.speaker in participants for seg in result))
def assign_clause_speakers_single_vod(
    *,
    text: str,
    start_ms: int,
    end_ms: int,
    whole_posterior: np.ndarray,
    participants: Sequence[str],
    witness_segments: Mapping[str, Sequence[WitnessSegment]] | None = None,
    group_models: Mapping[str, Mapping[str, tuple[np.ndarray, float]]] | None = None,
    letter_times_ms: Sequence[tuple[int, int] | None] | None = None,
    subchunk_spans_ms: Sequence[tuple[int, int]] | None = None,
    subchunk_posteriors: np.ndarray | None = None,
    aliases: Mapping[str, Sequence[str]] | None = None,
) -> list[AssignedClause]:
    """Conservative single-VOD intra-line two-speaker clause attribution."""
    k_cnt = len(participants)
    whole_spk = str(participants[int(np.argmax(whole_posterior))])
    raw_stripped = str(text or "").strip()
    raw_clauses = _phrase_clauses_with_spans(raw_stripped)
    if len(raw_clauses) <= 1 or k_cnt < 2:
        return [AssignedClause(text, start_ms, end_ms, whole_spk, "whole")]

    full_key = norm_key(raw_stripped)
    n_tot = max(1, len(full_key))
    lt = list(letter_times_ms) if letter_times_ms is not None and len(letter_times_ms) == len(full_key) else None
    clauses: list[tuple[str, str, int, int, bool]] = []
    raw_spans: list[tuple[int, int]] = []
    at = 0
    for ctxt, hb, _, rs, re_ in raw_clauses:
        ck = norm_key(ctxt)
        a, b = at, min(n_tot, at + len(ck))
        at = b
        timed = [t for t in lt[a:b] if t is not None] if lt is not None else []
        if timed:
            sc = max(start_ms, min(t[0] for t in timed))
            ec = min(end_ms, max(t[1] for t in timed))
            if ec <= sc:
                ec = min(end_ms, sc + 80)
        else:
            sc = round(start_ms + (end_ms - start_ms) * a / n_tot)
            ec = round(start_ms + (end_ms - start_ms) * b / n_tot)
        clauses.append((ctxt, ck, sc, max(sc + 1, ec), hb))
        raw_spans.append((rs, re_))

    eng_cgrps: dict[str, list[str | None]] = {}
    if witness_segments and group_models:
        for eng, segs in witness_segments.items():
            if eng not in group_models or not segs:
                continue
            near_s = _parse_witness_segs(segs, start_ms - 2500, end_ms + 2500)
            if not near_s:
                continue
            w_str = "".join(sk for _, _, _, sk in near_s)
            w_who = [spk for _, _, spk, sk in near_s for _ in sk]
            let_g: list[str | None] = [None] * len(full_key)
            if full_key and w_str:
                for m in SequenceMatcher(None, full_key, w_str, autojunk=False).get_matching_blocks():
                    for d in range(m.size):
                        let_g[m.a + d] = w_who[m.b + d]
            cgrps: list[str | None] = []
            pos = 0
            for _, ck, cs, ce, _ in clauses:
                votes: Counter[str] = Counter()
                for pi in range(pos, pos + len(ck)):
                    if pi < len(let_g) and let_g[pi] is not None:
                        votes[let_g[pi]] += 2  # type: ignore[index]
                pos += len(ck)
                if not votes and ce - cs >= 250:
                    for st, en, spk, _ in near_s:
                        if min(ce, en) - max(cs, st) >= 160:
                            votes[spk] += 1
                top = votes.most_common(2)
                cgrps.append(top[0][0] if top and (len(top) == 1 or top[0][1] > top[1][1]) else None)
            eng_cgrps[str(eng)] = cgrps

    n_c = len(clauses)
    c_logp = np.tile(np.log(np.clip(whole_posterior, 1e-4, 1.0)) * 0.25, (n_c, 1))
    has_sub = [False] * n_c
    al_map = aliases or {str(p): [str(p)] for p in participants}
    g_ac = max(0.0, min(1.0, (0.86 - float(np.max(whole_posterior))) / (0.86 - 0.62)))

    def _is_vocative_clause(raw_c: str, ck_c: str, alias_norm_list: Sequence[str]) -> bool:
        s_trim = raw_c.strip()
        for a in alias_norm_list:
            if not a:
                continue
            if (a + "你") in ck_c or (a + "呢") in ck_c:
                return True
            if ck_c == a and s_trim.endswith(("？", "?", "！", "!", "，", ",")):
                return True
            if ck_c.startswith(a) and s_trim.endswith(("？", "?")):
                return True
        return False

    al_norm: dict[int, list[str]] = {
        k: sorted({norm_key(a) for a in al_map.get(str(pname), (str(pname),)) if len(norm_key(a)) >= 2}, key=len, reverse=True)
        for k, pname in enumerate(participants)
    }

    for ci, (rc, ck, cs, ce, _) in enumerate(clauses):
        if not ck:
            continue
        if group_models:
            for eng, cgrps in eng_cgrps.items():
                gid = cgrps[ci]
                if gid is not None and gid in group_models[eng]:
                    p_g, pur = group_models[eng][gid]
                    if pur >= 0.38:
                        c_logp[ci] += (1.8 * (0.5 + 0.5 * pur)) * np.log(np.clip(p_g, 1e-5, 1.0))
        if subchunk_spans_ms is not None and subchunk_posteriors is not None and len(subchunk_spans_ms) > 0:
            ldur, cdur = max(1, end_ms - start_ms), max(1, ce - cs)
            if cdur < 0.85 * ldur:
                w_sum, acc = 0.0, np.zeros(k_cnt, dtype=np.float64)
                for (u0, u1), upost in zip(subchunk_spans_ms, subchunk_posteriors, strict=True):
                    ov = min(ce, u1) - max(cs, u0)
                    if ov >= 220 and (ov / max(1, u1 - u0) >= 0.55 or ov / cdur >= 0.65):
                        wu = float(ov) / 1000.0
                        acc += wu * np.log(np.clip(upost, 1e-5, 1.0))
                        w_sum += wu
                if w_sum >= 0.22:
                    c_logp[ci] += (1.35 / max(w_sum, 0.5)) * acc
                    has_sub[ci] = True
        # Acoustic-gated lexical bias ONLY for explicit self-ID or true 2nd-person vocative;
        # bare 3rd-person mention penalty is strictly zero (psi_3rd === 0, Theorem B.3).
        if g_ac > 0.0:
            is_self = bool(_SELF_ID_CLAUSE_RE.search(rc))
            for k in range(k_cnt):
                als = al_norm[k]
                if not als:
                    continue
                if is_self and any(a in ck for a in als):
                    c_logp[ci, k] += g_ac * 1.10
                elif not is_self and _is_vocative_clause(rc, ck, als):
                    c_logp[ci, k] -= g_ac * 1.00
                    if ci + 1 < n_c:
                        c_logp[ci + 1, k] += g_ac * 0.90

    c_post = np.exp(c_logp - _logsumexp_rows(c_logp))
    substantive = [i for i, (rc, ck, _, _, hb) in enumerate(clauses) if is_substantive_clause(rc, hard_break_before=hb) or len(ck) >= 2]
    if len(substantive) <= 1:
        return [AssignedClause(text, start_ms, end_ms, whole_spk, "whole")]

    c_who = [int(np.argmax(c_post[i])) for i in range(n_c)]
    c_conf = [float(c_post[i, c_who[i]]) for i in range(n_c)]
    bic_penalty = math.log(max(1, n_c - 1))
    valid_cuts: list[tuple[int, str]] = []
    for pos_i in range(1, len(substantive)):
        ip, ic = substantive[pos_i - 1], substantive[pos_i]
        kp, kc = c_who[ip], c_who[ic]
        if kp == kc:
            continue
        # BIC multiple-comparison log-likelihood ratio check on adjacent pair (Module C.1; supports A|B|A)
        ll_pair_split = math.log(max(float(c_post[ip, kp]), 1e-6)) + math.log(max(float(c_post[ic, kc]), 1e-6))
        ll_pair_same = max(
            math.log(max(float(c_post[ip, k]), 1e-6)) + math.log(max(float(c_post[ic, k]), 1e-6))
            for k in range(k_cnt)
        )
        if (ll_pair_split - ll_pair_same) <= bic_penalty:
            continue
        any_hb = any(clauses[m][4] for m in range(ip + 1, ic + 1))
        qa = bool(_QUESTION_END_CLAUSE_RE.search(clauses[ip][0].strip()) and _SHORT_REPLY_CLAUSE_RE.search(clauses[ic][0].strip()))
        voc = _is_vocative_clause(clauses[ip][0], clauses[ip][1], al_norm[kc])
        d_sw = qa or voc or ("--" in text)
        w_sw, w_same = False, False
        if group_models:
            for eng, cgrps in eng_cgrps.items():
                g1, g2 = cgrps[ip], cgrps[ic]
                if g1 is not None and g2 is not None:
                    if g1 != g2 and g1 in group_models[eng] and g2 in group_models[eng]:
                        p1, pur1 = group_models[eng][g1]
                        p2, pur2 = group_models[eng][g2]
                        if int(np.argmax(p1)) != int(np.argmax(p2)) and min(pur1, pur2) >= 0.42:
                            w_sw = True
                    elif g1 == g2 and g1 in group_models[eng] and group_models[eng][g1][1] >= 0.60:
                        w_same = True
        if w_sw and not w_same and min(c_conf[ip], c_conf[ic]) >= 0.64:
            valid_cuts.append((ic, "witness_split"))
        elif not w_same and (has_sub[ip] or has_sub[ic]) and (any_hb or d_sw) and min(c_conf[ip], c_conf[ic]) >= 0.74:
            valid_cuts.append((ic, "subchunk_lexical_split"))

    if not valid_cuts:
        return [AssignedClause(text, start_ms, end_ms, whole_spk, "whole")]

    cut_idx = [0, *(c[0] for c in valid_cuts), n_c]
    n_segs = len(cut_idx) - 1
    if end_ms - start_ms < n_segs:
        return [AssignedClause(text, start_ms, end_ms, whole_spk, "whole")]
    cut_rsn = [c[1] for c in valid_cuts]
    out_segs: list[tuple[AssignedClause, int, int]] = []
    cur_s = start_ms
    for si in range(n_segs):
        ca, cb = cut_idx[si], cut_idx[si + 1]
        rs0, re1 = raw_spans[ca][0], raw_spans[cb - 1][1]
        ptxt = raw_stripped[rs0:re1].strip()
        max_pe = end_ms - (n_segs - 1 - si)
        pe = min(max(clauses[cb][2], cur_s + 1), max_pe) if si + 1 < n_segs else end_ms
        mass = sum(max(1, len(clauses[m][1])) * c_post[m] for m in range(ca, cb))
        out_segs.append(
            (AssignedClause(ptxt, cur_s, pe, str(participants[int(np.argmax(mass))]), cut_rsn[min(si, len(cut_rsn) - 1)]), rs0, re1)
        )
        cur_s = pe

    merged: list[tuple[AssignedClause, int, int]] = []
    for sg_c, rs0, re1 in out_segs:
        if merged and merged[-1][0].speaker == sg_c.speaker:
            p, prs0, _ = merged[-1]
            merged[-1] = (AssignedClause(raw_stripped[prs0:re1].strip(), p.start_ms, sg_c.end_ms, p.speaker, p.by), prs0, re1)
        else:
            merged.append((sg_c, rs0, re1))
    return [AssignedClause(text, start_ms, end_ms, merged[0][0].speaker, "whole")] if len(merged) == 1 else [m[0] for m in merged]
