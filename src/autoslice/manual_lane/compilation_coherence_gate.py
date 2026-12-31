"""Pure contracted gate kernel for Object 3:
1. P3.1 Single-candidate tightening anchor conservation (`verify_tightened_conservation`)
2. P3.2 Theme-projected compilation sub-piece trim validation (`validate_compilation_trim`)
3. P3.3 Three-dimensional cross-time seam coherence gate (`evaluate_cross_time_coherence`)
4. P3.4 Step 9 fail-closed structural seal gate (`structural_seal_gate`)

7-Line Mathematical Spec Card:
1. 观测 (Observation): Single-day timed `bcut.srt` cue sequences C_s, candidate entries with cue intervals W=[a,b],
   peaks Pi (primary peak p*=Pi[0]), selection_scorecard tier_evidence_cues E_tier, theme-trim specs, seam partitions,
   and Step 9 ReviewRecord dicts.
2. 未知量 (Unknowns): Deterministic pass/reject Verdicts for single-candidate tightening, theme-projected compilation
   sub-piece trims, cross-time hard-cut seam coherence, and Step 9 structural seal admission.
3. 目标 (Objective): Prevent destructive window shrinking, strip unrelated preamble spans from compilation sub-pieces
   while preserving Setup* closure and theta peaks, admit only proposition-advancing self-orienting hard-cut seams with
   bounded extraneous setup, and fail-closed block attest/seal on any structural fault.
4. 约束 (Constraints, integer ms zero-tolerance): Single tighten >=60s & preserves p* & E_tier & forbids grouped/locked;
   compilation sub-pieces disjoint ascending, sum in [60s,600s], single sub-piece unconstrained by 60s; seam partition
   p_r = Setup_not_Theta |_| Engage_Theta with theta_peak_cues <= Engage_Theta & dur(Setup_not_Theta) <= dur(Engage_Theta);
   Step 9 passes iff story_or_compilation_intact is True and structural_fault_kind is None.
5. 可辨识性 (Identifiability): Closed finite ADT predicates matching `specs/CompilationGateSpec.hs`; partition durations
   are derived mechanically from `bcut.srt` timestamps rather than LLM-supplied numbers.
6. 求解方法 (Method): Pure O(L) / O(k(L+|E|)+k^2) / O(1) deterministic checks with `@icontract.require`/`@ensure`.
7. 验收判据 (Acceptance & Failure Boundary): Exact 1:1 agreement with `specs/CompilationGateSpec.hs` (`--oracle`) across
   all 16 rejection codes and PASS; any missing/malformed structural flag fails closed with `REVIEW_STRUCTURAL_HOLD`.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from src.autoslice.base._contracts import ensure, require

from . import gates
from .srt_text import SrtCue


ALLOWED_COHERENCE_RELATIONS: Final[frozenset[str]] = frozenset({
    "PROPOSITION_ADVANCE",
    "REVERSAL_PAYOFF",
    "FLAG_RECOVERY",
    "STANCE_ESCALATION",
})

REJECTED_COHERENCE_RELATIONS: Final[frozenset[str]] = frozenset({
    "PASSING_MENTION",
    "PARALLEL_SIMILAR_EVENT",
    "SHARED_BACKGROUND_ONLY",
    "HOMOPHONE_TRIGGER",
})

STRUCTURAL_FAULT_KINDS: Final[frozenset[str]] = frozenset({
    "MISSING_CORE_PAYOFF",
    "BROKEN_SETUP_CHAIN",
    "OFF_THEME_COMPILATION_PIECE",
    "BROKEN_COMPILATION_SEAM",
})

_TIGHTEN_CODES: Final[frozenset[str]] = frozenset({
    "TIGHTEN_GROUPED_FORBIDDEN",
    "TIGHTEN_BELOW_MIN_DURATION",
    "TIGHTEN_PRIMARY_PEAK_LOST",
    "TIGHTEN_TIER_EVIDENCE_LOST",
})

_TRIM_CODES: Final[frozenset[str]] = frozenset({
    "PIECE_OUTSIDE_MEMBER_WINDOW",
    "PIECE_MISSING_THETA_PEAK",
    "PIECE_BREAKS_SETUP_CLOSURE",
    "PIECE_RETAINS_UNRELATED_SPAN",
    "PIECE_OVERLAP_OR_ORDER_INVALID",
    "COMPILATION_DURATION_OUT_OF_RANGE",
})

_COHERENCE_CODES: Final[frozenset[str]] = frozenset({
    "COHERENCE_SHAPE_INVALID",
    "COHERENCE_PARTITION_INVALID",
    "COHERENCE_C1_NO_PROPOSITION_ADVANCE",
    "COHERENCE_C2_SEAM_NOT_SELF_ORIENTING",
    "COHERENCE_C3_EXTRANEOUS_SETUP_EXCEEDS_ENGAGE",
})


@dataclass(frozen=True)
class PieceTrimSpec:
    recording: str
    member_cues: list[int]
    start_cue: int
    end_cue: int
    theta_peak_cues: list[int]
    setup_deps: list[tuple[int, int]] = field(default_factory=list)
    unrelated_cues: list[int] = field(default_factory=list)

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


@dataclass(frozen=True)
class CoherencePieceSpec:
    cues: list[int]
    theta_peak_cues: list[int]
    dur_ms: int

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


@dataclass(frozen=True)
class SeamCoherenceSpec:
    relation_kind: str
    prev_anchor_cue: int
    curr_anchor_cue: int
    seam_self_orienting: bool
    unresolved_opening_referent: bool
    extraneous_setup_cues: list[int]
    engage_theta_cues: list[int]
    setup_dur_ms: int
    engage_dur_ms: int

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


def _int_of(val: object, default: int = 0) -> int:
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        try:
            return int(val)
        except ValueError:
            return default
    return default


def _cue_int_list(raw: object) -> list[int]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    out: list[int] = []
    for c in raw:
        if isinstance(c, bool):
            return []
        try:
            out.append(int(c))
        except (TypeError, ValueError):
            return []
    return out


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _lookup_cue(cue_map: Mapping[Any, SrtCue], cid: int) -> SrtCue | None:
    hit = cue_map.get(str(cid))
    if hit is not None:
        return hit
    return cue_map.get(cid)


def _peak_sig(peak: Mapping[str, Any]) -> tuple[int, str]:
    return _int_of(peak.get("at_ms"), -1), str(peak.get("quote") or "").strip()


@require(lambda min_seconds: isinstance(min_seconds, (int, float)) and not isinstance(min_seconds, bool) and float(min_seconds) > 0.0)
@ensure(lambda result: isinstance(result, gates.Verdict) and (result.ok or result.reason_code in _TIGHTEN_CODES))
def verify_tightened_conservation(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    cues_by_id: Mapping[str, SrtCue],
    *,
    min_seconds: float = gates.CLIP_MIN_SECONDS,
) -> gates.Verdict:
    """Verify P3.1 conservation invariants between original candidate `before` and tightened candidate `after`."""
    before_ids = _cue_int_list(before.get("cue_ids"))
    after_ids = _cue_int_list(after.get("cue_ids"))
    s0, e0 = _int_of(before.get("start_ms")), _int_of(before.get("end_ms"))
    s1, e1 = _int_of(after.get("start_ms")), _int_of(after.get("end_ms"))
    before_peaks = [p for p in (before.get("peaks") or []) if isinstance(p, Mapping)]
    after_peaks = [p for p in (after.get("peaks") or []) if isinstance(p, Mapping)]

    if after_ids == before_ids and (s1, e1) == (s0, e0) and after_peaks == before_peaks:
        return gates.Verdict.passed(duration_s=round(max(0, e0 - s0) / 1000.0, 3))

    if any(bool(before.get(k)) for k in ("topic", "topic_members", "lead_in", "owner_mark")):
        return gates.Verdict.failed("TIGHTEN_GROUPED_FORBIDDEN", "grouped, lead-in, or owner-marked candidate cannot be tightened")

    min_ms = round(float(min_seconds) * 1000)
    if (
        not before_ids
        or not after_ids
        or not (before_ids[0] <= after_ids[0] <= after_ids[-1] <= before_ids[-1])
        or after_ids != [c for c in before_ids if after_ids[0] <= c <= after_ids[-1]]
        or _lookup_cue(cues_by_id, after_ids[0]) is None
        or _lookup_cue(cues_by_id, after_ids[-1]) is None
        or not (s0 <= s1 < e1 <= e0)
        or (e1 - s1) < min_ms
    ):
        return gates.Verdict.failed(
            "TIGHTEN_BELOW_MIN_DURATION",
            f"duration {(e1 - s1) / 1000.0:.2f}s below {float(min_seconds):.1f}s or invalid sub-interval",
            duration_s=round((e1 - s1) / 1000.0, 3),
        )

    after_id_set = set(after_ids)

    def _in_win(peak: Mapping[str, Any]) -> bool:
        if not (s1 <= _int_of(peak.get("at_ms"), -1) < e1):
            return False
        if peak.get("cue") is not None and _int_of(peak.get("cue"), -1) not in after_id_set:
            return False
        return True

    if before_peaks:
        p_star = before_peaks[0]
        expected_sigs = [_peak_sig(p) for p in before_peaks if _in_win(p)]
        actual_sigs = [_peak_sig(p) for p in after_peaks]
        if not _in_win(p_star) or not actual_sigs or actual_sigs[0] != _peak_sig(p_star) or actual_sigs != expected_sigs:
            return gates.Verdict.failed("TIGHTEN_PRIMARY_PEAK_LOST", "primary peak p* lost or fabricated")
    elif after_peaks:
        return gates.Verdict.failed("TIGHTEN_PRIMARY_PEAK_LOST", "fabricated peaks on candidate with no original peaks")

    before_sc = before.get("selection_scorecard")
    if isinstance(before_sc, Mapping):
        before_id_set = set(before_ids)
        anchored_tier = [c for c in _cue_int_list(before_sc.get("tier_evidence_cues")) if c in before_id_set]
        after_sc = after.get("selection_scorecard")
        if not isinstance(after_sc, Mapping):
            return gates.Verdict.failed("TIGHTEN_TIER_EVIDENCE_LOST", "selection_scorecard missing after tightening")
        after_tier_set = set(_cue_int_list(after_sc.get("tier_evidence_cues")))
        if not all(c in after_id_set and c in after_tier_set for c in anchored_tier):
            return gates.Verdict.failed("TIGHTEN_TIER_EVIDENCE_LOST", "tier_evidence_cues lost during tightening")
        cq_before = before_sc.get("candidate_quality")
        if isinstance(cq_before, Mapping):
            anchored_cq = [c for c in _cue_int_list(cq_before.get("evidence_cues")) if c in before_id_set]
            if anchored_cq:
                if not any(c in after_id_set for c in anchored_cq):
                    return gates.Verdict.failed("TIGHTEN_TIER_EVIDENCE_LOST", "candidate_quality evidence_cues lost during tightening")
                cq_after = after_sc.get("candidate_quality")
                if isinstance(cq_after, Mapping):
                    after_cq_cues = _cue_int_list(cq_after.get("evidence_cues"))
                    if not after_cq_cues or any(c not in after_id_set for c in after_cq_cues):
                        return gates.Verdict.failed("TIGHTEN_TIER_EVIDENCE_LOST", "candidate_quality evidence_cues invalid after tightening")

    return gates.Verdict.passed(duration_s=round((e1 - s1) / 1000.0, 3))


@require(lambda min_total_ms, max_total_ms: isinstance(min_total_ms, int) and not isinstance(min_total_ms, bool) and isinstance(max_total_ms, int) and not isinstance(max_total_ms, bool) and 0 < min_total_ms <= max_total_ms)
@ensure(lambda result: isinstance(result, gates.Verdict) and (result.ok or result.reason_code in _TRIM_CODES))
def validate_compilation_trim(
    pieces: Sequence[PieceTrimSpec | Mapping[str, Any]],
    cues_by_recording: Mapping[str, Mapping[str, SrtCue]],
    *,
    min_total_ms: int = 60_000,
    max_total_ms: int = 600_000,
) -> gates.Verdict:
    """Validate P3.2 theme-projected compilation sub-piece trims without imposing a per-piece 60s floor."""
    ordered_cache: dict[str, list[SrtCue]] = {}
    parsed: list[tuple[str, int, int, int, int, int]] = []

    for idx, spec in enumerate(pieces):
        rec = str(_get(spec, "recording", "") or "")
        rec_map = cues_by_recording.get(rec)
        member_cues = _cue_int_list(_get(spec, "member_cues"))
        s_raw, e_raw = _get(spec, "start_cue"), _get(spec, "end_cue")
        if (
            not rec
            or not isinstance(rec_map, Mapping)
            or not rec_map
            or not member_cues
            or len(set(member_cues)) != len(member_cues)
            or member_cues != sorted(member_cues)
            or not isinstance(s_raw, int)
            or isinstance(s_raw, bool)
            or not isinstance(e_raw, int)
            or isinstance(e_raw, bool)
            or s_raw > e_raw
        ):
            return gates.Verdict.failed("PIECE_OUTSIDE_MEMBER_WINDOW", f"piece {idx}: invalid member cues or start/end bounds")
        if any(_lookup_cue(rec_map, c) is None for c in member_cues):
            return gates.Verdict.failed("PIECE_OUTSIDE_MEMBER_WINDOW", f"piece {idx}: member cue missing in recording")
        member_set = set(member_cues)
        if s_raw not in member_set or e_raw not in member_set:
            return gates.Verdict.failed("PIECE_OUTSIDE_MEMBER_WINDOW", f"piece {idx}: trim [{s_raw}..{e_raw}] outside member window")
        kept = [c for c in member_cues if s_raw <= c <= e_raw]
        if not kept:
            return gates.Verdict.failed("PIECE_OUTSIDE_MEMBER_WINDOW", f"piece {idx}: empty kept span")
        cue_s = _lookup_cue(rec_map, s_raw)
        cue_e = _lookup_cue(rec_map, e_raw)
        assert cue_s is not None and cue_e is not None
        speech_dur_ms = round(float(cue_e["end_s"]) * 1000) - round(float(cue_s["start_s"]) * 1000)
        if speech_dur_ms <= 0:
            return gates.Verdict.failed("PIECE_OUTSIDE_MEMBER_WINDOW", f"piece {idx}: non-positive speech duration")
        ordered = ordered_cache.get(rec)
        if ordered is None:
            ordered = sorted(rec_map.values(), key=lambda c: int(c["id"]))
            ordered_cache[rec] = ordered
        from . import compilation
        cut_s, cut_e = compilation.cut_window_ms(ordered, s_raw, e_raw)
        if cut_s < 0 or cut_s >= cut_e:
            return gates.Verdict.failed("PIECE_OUTSIDE_MEMBER_WINDOW", f"piece {idx}: invalid physical cut window")

        kept_set = set(kept)
        peaks = _cue_int_list(_get(spec, "theta_peak_cues"))
        if not peaks or not set(peaks).issubset(kept_set):
            return gates.Verdict.failed("PIECE_MISSING_THETA_PEAK", f"piece {idx}: missing theta peak cue in [{s_raw}..{e_raw}]")

        deps = _get(spec, "setup_deps") or ()
        for dep in deps:
            if not isinstance(dep, Sequence) or len(dep) != 2:
                return gates.Verdict.failed("PIECE_BREAKS_SETUP_CLOSURE", f"piece {idx}: malformed setup dependency")
            u_prev, u_dep = _int_of(dep[0], -1), _int_of(dep[1], -1)
            if u_dep in kept_set and u_prev not in kept_set:
                return gates.Verdict.failed("PIECE_BREAKS_SETUP_CLOSURE", f"piece {idx}: cue {u_dep} kept without setup {u_prev}")

        unrelated = _cue_int_list(_get(spec, "unrelated_cues"))
        if not kept_set.isdisjoint(unrelated):
            return gates.Verdict.failed("PIECE_RETAINS_UNRELATED_SPAN", f"piece {idx}: retains unrelated cues")

        parsed.append((rec, s_raw, e_raw, speech_dur_ms, cut_s, cut_e))

    if len(parsed) < 2:
        return gates.Verdict.failed("PIECE_OVERLAP_OR_ORDER_INVALID", "compilation requires at least 2 pieces")
    for i in range(len(parsed)):
        rec_i, _si, ei, _di, _csi, cei = parsed[i]
        for j in range(i + 1, len(parsed)):
            rec_j, sj, _ej, _dj, csj, _cej = parsed[j]
            if rec_i == rec_j and not (ei < sj and cei <= csj):
                return gates.Verdict.failed("PIECE_OVERLAP_OR_ORDER_INVALID", f"pieces {i} and {j} overlap or reversed on {rec_i}")

    total_ms = sum(row[3] for row in parsed)
    if not (min_total_ms <= total_ms <= max_total_ms):
        return gates.Verdict.failed(
            "COMPILATION_DURATION_OUT_OF_RANGE",
            f"total compilation duration {total_ms / 1000.0:.2f}s outside [{min_total_ms / 1000.0:.0f}s, {max_total_ms / 1000.0:.0f}s]",
            duration_s=round(total_ms / 1000.0, 3),
        )
    return gates.Verdict.passed(duration_s=round(total_ms / 1000.0, 3), count=len(parsed))


@require(lambda piece_cues: len(piece_cues) >= 1 and len(set(piece_cues)) == len(piece_cues) and list(piece_cues) == sorted(piece_cues))
@ensure(lambda result: isinstance(result, tuple) and len(result) == 3 and result[0] > 0 and result[1] >= 0 and result[2] >= 0 and result[1] + result[2] <= result[0])
def compute_partition_durations_ms(
    piece_cues: Sequence[int],
    setup_cues: Sequence[int],
    engage_cues: Sequence[int],
    cues_by_id: Mapping[str, SrtCue],
) -> tuple[int, int, int]:
    """Compute `(piece_dur_ms, setup_dur_ms, engage_dur_ms)` mechanically from `bcut.srt` maximal contiguous runs."""
    first_c = _lookup_cue(cues_by_id, int(piece_cues[0]))
    last_c = _lookup_cue(cues_by_id, int(piece_cues[-1]))
    if first_c is None or last_c is None:
        raise ValueError("piece cue missing from cues_by_id")
    piece_dur_ms = max(1, round(float(last_c["end_s"]) * 1000) - round(float(first_c["start_s"]) * 1000))
    setup_set = {int(c) for c in setup_cues}
    engage_set = {int(c) for c in engage_cues}

    setup_ms = 0
    engage_ms = 0
    run_kind: str | None = None
    run_start_ms = 0
    run_end_ms = 0

    def _flush() -> None:
        nonlocal setup_ms, engage_ms
        if run_kind is None:
            return
        dur = max(1, run_end_ms - run_start_ms)
        if run_kind == "S":
            setup_ms += dur
        elif run_kind == "E":
            engage_ms += dur

    for cid in piece_cues:
        c = _lookup_cue(cues_by_id, int(cid))
        if c is None:
            raise ValueError(f"cue {cid} missing from cues_by_id")
        cs = round(float(c["start_s"]) * 1000)
        ce = round(float(c["end_s"]) * 1000)
        kind = "S" if int(cid) in setup_set else ("E" if int(cid) in engage_set else None)
        if kind != run_kind:
            _flush()
            run_kind = kind
            run_start_ms, run_end_ms = cs, ce
        else:
            run_end_ms = max(run_end_ms, ce)
    _flush()

    if setup_ms + engage_ms > piece_dur_ms:
        # Clamp only for degenerate overlapping SRT timestamps so total partition never exceeds piece span.
        overflow = (setup_ms + engage_ms) - piece_dur_ms
        if setup_ms >= overflow:
            setup_ms -= overflow
        else:
            engage_ms = max(0, piece_dur_ms - setup_ms)
    return piece_dur_ms, setup_ms, engage_ms


@require(lambda min_total_ms, max_total_ms: isinstance(min_total_ms, int) and not isinstance(min_total_ms, bool) and isinstance(max_total_ms, int) and not isinstance(max_total_ms, bool) and 0 < min_total_ms <= max_total_ms)
@ensure(lambda result: isinstance(result, gates.Verdict) and (result.ok or result.reason_code in _COHERENCE_CODES))
def evaluate_cross_time_coherence(
    pieces: Sequence[CoherencePieceSpec | Mapping[str, Any]],
    transitions: Sequence[SeamCoherenceSpec | Mapping[str, Any]],
    *,
    min_total_ms: int = 60_000,
    max_total_ms: int = 600_000,
) -> gates.Verdict:
    """Evaluate P3.3 3D cross-time hard-cut coherence (partition validity + C1 & C2 & C3)."""
    if len(pieces) < 2 or len(transitions) != len(pieces) - 1:
        return gates.Verdict.failed("COHERENCE_SHAPE_INVALID", "requires >= 2 pieces and len(transitions) == len(pieces) - 1")

    norm_pieces: list[tuple[list[int], set[int], set[int], int]] = []
    for idx, p in enumerate(pieces):
        cues = _cue_int_list(_get(p, "cues"))
        peaks = _cue_int_list(_get(p, "theta_peak_cues"))
        dur_raw = _get(p, "dur_ms")
        if (
            not cues
            or len(set(cues)) != len(cues)
            or not peaks
            or not set(peaks).issubset(set(cues))
            or not isinstance(dur_raw, int)
            or isinstance(dur_raw, bool)
            or dur_raw <= 0
        ):
            return gates.Verdict.failed("COHERENCE_SHAPE_INVALID", f"piece {idx} has invalid cues, peaks, or duration")
        norm_pieces.append((cues, set(cues), set(peaks), dur_raw))

    total_ms = sum(row[3] for row in norm_pieces)
    if not (min_total_ms <= total_ms <= max_total_ms):
        return gates.Verdict.failed("COHERENCE_SHAPE_INVALID", f"total duration {total_ms}ms outside [{min_total_ms}, {max_total_ms}]")

    for idx, seam in enumerate(transitions):
        orient = _get(seam, "seam_self_orienting")
        unres = _get(seam, "unresolved_opening_referent")
        s_dur = _get(seam, "setup_dur_ms")
        e_dur = _get(seam, "engage_dur_ms")
        if (
            type(orient) is not bool
            or type(unres) is not bool
            or not isinstance(s_dur, int)
            or isinstance(s_dur, bool)
            or not isinstance(e_dur, int)
            or isinstance(e_dur, bool)
            or s_dur < 0
            or e_dur < 0
        ):
            return gates.Verdict.failed("COHERENCE_SHAPE_INVALID", f"seam {idx} has invalid boolean or duration fields")

    for idx, seam in enumerate(transitions):
        _prev_cues, prev_set, _prev_peaks, _prev_dur = norm_pieces[idx]
        _curr_cues, curr_set, curr_peaks, curr_dur = norm_pieces[idx + 1]
        s_cues = _cue_int_list(_get(seam, "extraneous_setup_cues"))
        e_cues = _cue_int_list(_get(seam, "engage_theta_cues"))
        s_set, e_set = set(s_cues), set(e_cues)
        s_dur = int(_get(seam, "setup_dur_ms"))
        e_dur = int(_get(seam, "engage_dur_ms"))

        setup_consistent = (len(s_cues) == 0 and s_dur == 0) or (len(s_cues) > 0 and s_dur > 0)
        if (
            len(s_set) != len(s_cues)
            or len(e_set) != len(e_cues)
            or not s_set.isdisjoint(e_set)
            or (s_set | e_set) != curr_set
            or not curr_peaks.issubset(e_set)
            or not setup_consistent
            or e_dur <= 0
            or (s_dur + e_dur) > curr_dur
        ):
            return gates.Verdict.failed("COHERENCE_PARTITION_INVALID", f"seam {idx}: invalid extraneous_setup / engage_theta partition")

        rel = str(_get(seam, "relation_kind", "") or "").strip()
        prev_anchor = _get(seam, "prev_anchor_cue")
        curr_anchor = _get(seam, "curr_anchor_cue")
        if (
            rel not in ALLOWED_COHERENCE_RELATIONS
            or not isinstance(prev_anchor, int)
            or isinstance(prev_anchor, bool)
            or not isinstance(curr_anchor, int)
            or isinstance(curr_anchor, bool)
            or prev_anchor not in prev_set
            or curr_anchor not in e_set
        ):
            return gates.Verdict.failed("COHERENCE_C1_NO_PROPOSITION_ADVANCE", f"seam {idx}: relation={rel!r} or anchor cue invalid")

        if _get(seam, "seam_self_orienting") is not True or _get(seam, "unresolved_opening_referent") is not False:
            return gates.Verdict.failed("COHERENCE_C2_SEAM_NOT_SELF_ORIENTING", f"seam {idx}: hard-cut opening is not self-orienting")

        if not (e_dur > 0 and s_dur <= e_dur):
            return gates.Verdict.failed(
                "COHERENCE_C3_EXTRANEOUS_SETUP_EXCEEDS_ENGAGE",
                f"seam {idx}: setup_dur_ms={s_dur} exceeds engage_dur_ms={e_dur}",
            )

    return gates.Verdict.passed(duration_s=round(total_ms / 1000.0, 3), count=len(norm_pieces))


@ensure(lambda result: isinstance(result, gates.Verdict) and (result.ok or result.reason_code == "REVIEW_STRUCTURAL_HOLD"))
def structural_seal_gate(review_record: Mapping[str, Any] | None) -> gates.Verdict:
    """Fail-closed Step 9 structural seal gate (P3.4): permits attest/seal iff intact is True with no fault."""
    if review_record is None or not isinstance(review_record, Mapping):
        return gates.Verdict.failed("REVIEW_STRUCTURAL_HOLD", "复审记录缺失，fail-closed 阻断封存")
    intact = review_record.get("story_or_compilation_intact")
    fault_kind = review_record.get("structural_fault_kind")
    reason = review_record.get("structural_reason")
    has_fault = isinstance(fault_kind, str) and bool(fault_kind.strip())
    if type(intact) is not bool:
        if "story_or_compilation_intact" not in review_record:
            return gates.Verdict.failed(
                "REVIEW_STRUCTURAL_HOLD",
                "LEGACY_REVIEW_MISSING_STRUCTURAL_INTACT：旧版复审记录缺少 story_or_compilation_intact 布尔字段，fail-closed 阻断封存，请先执行 redo --from 9 重审",
            )
        return gates.Verdict.failed(
            "REVIEW_STRUCTURAL_HOLD",
            f"LEGACY_REVIEW_MISSING_STRUCTURAL_INTACT：story_or_compilation_intact 非布尔值 ({intact!r})，fail-closed 阻断封存，请先执行 redo --from 9 重审",
        )
    if intact is False or has_fault:
        k_str = str(fault_kind).strip() if has_fault else "UNSPECIFIED_STRUCTURAL_FAULT"
        r_str = str(reason).strip() if isinstance(reason, str) and reason.strip() else "复审判定故事区间或合集结构不完整"
        return gates.Verdict.failed("REVIEW_STRUCTURAL_HOLD", f"{k_str}：{r_str}")
    return gates.Verdict.passed(decision="INTACT")


def _normalize_structural_fields(review: Mapping[str, Any], record: MutableMapping[str, Any]) -> None:
    """Persist fail-closed P3.4 structural fields from main `review` into `record` (never overwritten by focused)."""
    keys = ("story_or_compilation_intact", "structural_fault_kind", "structural_reason")
    if any(k in review for k in keys):
        raw_intact = review.get("story_or_compilation_intact")
        raw_kind = review.get("structural_fault_kind")
        raw_reason = review.get("structural_reason")
        norm_kind = raw_kind.strip() if isinstance(raw_kind, str) and raw_kind.strip() else None
        norm_reason = raw_reason.strip()[:400] if isinstance(raw_reason, str) and raw_reason.strip() else None
        if type(raw_intact) is not bool or raw_intact is False or norm_kind is not None:
            record["story_or_compilation_intact"] = False
            record["structural_fault_kind"] = norm_kind or "MISSING_CORE_PAYOFF"
            record["structural_reason"] = norm_reason or "复审判定区间或合集结构残缺"
        else:
            record["story_or_compilation_intact"] = True
            record["structural_fault_kind"] = None
            record["structural_reason"] = None
        return
    legacy_block = next(
        (
            f for f in (review.get("findings") or [])
            if isinstance(f, Mapping) and str(f.get("item") or "").strip() == "3"
            and str(f.get("severity") or "").strip().upper() == "BLOCK"
        ),
        None,
    )
    if legacy_block is not None:
        record["story_or_compilation_intact"] = False
        record["structural_fault_kind"] = "MISSING_CORE_PAYOFF"
        record["structural_reason"] = str(legacy_block.get("text") or "旧格式复审第 3 项 BLOCK")[:400]
    else:
        record["story_or_compilation_intact"] = True
        record["structural_fault_kind"] = None
        record["structural_reason"] = None
