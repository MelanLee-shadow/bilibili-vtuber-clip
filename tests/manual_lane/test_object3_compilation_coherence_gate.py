"""Contract, Hypothesis property, and Haskell `--oracle` differential tests for Object 3 (`compilation_coherence_gate`)."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

from src.autoslice.manual_lane import (
    compilation,
    compilation_coherence_gate as ccg,
    discover_topics,
)
from src.autoslice.manual_lane.srt_text import SrtCue

try:
    from hypothesis import given, settings, strategies as st
except ImportError:

    class _DummySt:
        @staticmethod
        def integers(min_value: int = 0, **_kw: object) -> int:
            return min_value

        @staticmethod
        def sampled_from(seq: list[Any] | tuple[Any, ...]) -> Any:
            return seq[0]

        @staticmethod
        def booleans() -> bool:
            return False

    st = _DummySt()  # type: ignore[assignment]

    def settings(**_kw: object) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return lambda fn: fn

    def given(**kw: object) -> Callable[[Callable[..., Any]], Callable[[], None]]:
        def deco(fn: Callable[..., Any]) -> Callable[[], None]:
            def run_once() -> None:
                fn(**kw)

            run_once.__name__ = fn.__name__
            return run_once

        return deco


def _uniform_cues(n: int = 40, step_s: float = 4.0) -> tuple[list[SrtCue], dict[str, SrtCue]]:
    cues = [SrtCue(id=i, start_s=round((i - 1) * step_s, 3), end_s=round(i * step_s - 0.1, 3), text=f"台词{i}") for i in range(1, n + 1)]
    return cues, {str(c["id"]): c for c in cues}


@settings(max_examples=40, deadline=None, database=None)
@given(
    start_a=st.integers(min_value=1, max_value=12),
    end_b=st.integers(min_value=15, max_value=30),
    peak_i=st.integers(min_value=1, max_value=30),
    grouped=st.booleans(),
)
def test_property_verify_tightened_conservation(start_a: int, end_b: int, peak_i: int, grouped: bool) -> None:
    _cues, cmap = _uniform_cues(30, step_s=4.0)
    peak_ms = round(float(cmap[str(peak_i)]["start_s"]) * 1000) + 100
    before: dict[str, Any] = {
        "cue_ids": [str(i) for i in range(1, 31)],
        "start_ms": 0,
        "end_ms": round(float(cmap["30"]["end_s"]) * 1000),
        "peaks": [{"quote": cmap[str(peak_i)]["text"], "at_ms": peak_ms}],
        "selection_scorecard": {
            "start_cue": 1,
            "end_cue": 30,
            "tier_evidence_cues": [10, 20],
            "candidate_quality": {"evidence_cues": [10, 20]},
        },
    }
    if grouped:
        before["topic"] = "lead_x"
    assert ccg.verify_tightened_conservation(before, dict(before), cmap, min_seconds=60.0).ok

    s1 = round(float(cmap[str(start_a)]["start_s"]) * 1000)
    e1 = round(float(cmap[str(end_b)]["end_s"]) * 1000)
    kept_peaks = [p for p in before["peaks"] if s1 <= p["at_ms"] < e1]
    after = {
        **before,
        "cue_ids": [str(i) for i in range(start_a, end_b + 1)],
        "start_ms": s1,
        "end_ms": e1,
        "peaks": kept_peaks,
        "selection_scorecard": {
            "start_cue": start_a,
            "end_cue": end_b,
            "tier_evidence_cues": [10, 20],
            "candidate_quality": {"evidence_cues": [c for c in (10, 20) if start_a <= c <= end_b]},
        },
    }
    v = ccg.verify_tightened_conservation(before, after, cmap, min_seconds=60.0)
    unchanged = (start_a, end_b) == (1, 30)
    expected_ok = unchanged or (
        not grouped
        and (e1 - s1) >= 60_000
        and (s1 <= peak_ms < e1)
        and (start_a <= 10 and 20 <= end_b)
    )
    assert v.ok is expected_ok


@settings(max_examples=40, deadline=None, database=None)
@given(
    p0_start=st.integers(min_value=1, max_value=12),
    p0_end=st.integers(min_value=6, max_value=16),
    p1_start=st.integers(min_value=20, max_value=26),
    p1_end=st.integers(min_value=28, max_value=38),
    peak0=st.integers(min_value=5, max_value=16),
)
def test_property_validate_compilation_trim(p0_start: int, p0_end: int, p1_start: int, p1_end: int, peak0: int) -> None:
    _cues, cmap = _uniform_cues(40, step_s=4.0)
    a0, b0 = min(p0_start, p0_end), max(p0_start, p0_end)
    a1, b1 = min(p1_start, p1_end), max(p1_start, p1_end)
    p0 = ccg.PieceTrimSpec("r1", list(range(1, 17)), a0, b0, [peak0], [(8, 12)], [1, 2])
    p1 = ccg.PieceTrimSpec("r1", list(range(20, 39)), a1, b1, [28], [], [])
    v = ccg.validate_compilation_trim([p0, p1], {"r1": cmap}, min_total_ms=60_000, max_total_ms=600_000)
    total_ms = (
        round(float(cmap[str(b0)]["end_s"]) * 1000) - round(float(cmap[str(a0)]["start_s"]) * 1000)
        + round(float(cmap[str(b1)]["end_s"]) * 1000) - round(float(cmap[str(a1)]["start_s"]) * 1000)
    )
    expected = (
        a0 <= peak0 <= b0
        and not (a0 <= 12 <= b0 and not (a0 <= 8 <= b0))
        and a0 > 2
        and 60_000 <= total_ms <= 600_000
    )
    assert v.ok is expected


@settings(max_examples=40, deadline=None, database=None)
@given(
    rel=st.sampled_from(sorted(ccg.ALLOWED_COHERENCE_RELATIONS | ccg.REJECTED_COHERENCE_RELATIONS)),
    orient=st.booleans(),
    unres=st.booleans(),
    n_setup=st.integers(min_value=0, max_value=4),
    n_engage=st.integers(min_value=1, max_value=5),
)
def test_property_coherence_and_partition_durations(
    rel: str,
    orient: bool,
    unres: bool,
    n_setup: int,
    n_engage: int,
) -> None:
    _cues, cmap = _uniform_cues(20, step_s=10.0)
    setup_cues = list(range(11, 11 + n_setup))
    engage_cues = list(range(11 + n_setup, 11 + n_setup + n_engage))
    piece_cues = setup_cues + engage_cues
    p1_dur, s_dur, e_dur = ccg.compute_partition_durations_ms(piece_cues, setup_cues, engage_cues, cmap)
    assert s_dur + e_dur <= p1_dur

    p0 = ccg.CoherencePieceSpec([1, 2, 3, 4], [3], 40_000)
    p1 = ccg.CoherencePieceSpec(piece_cues, [engage_cues[-1]], p1_dur)
    seam = ccg.SeamCoherenceSpec(rel, 3, engage_cues[0], orient, unres, setup_cues, engage_cues, s_dur, e_dur)
    v = ccg.evaluate_cross_time_coherence([p0, p1], [seam], min_total_ms=60_000, max_total_ms=600_000)
    expected = (
        60_000 <= 40_000 + p1_dur <= 600_000
        and rel in ccg.ALLOWED_COHERENCE_RELATIONS
        and orient
        and not unres
        and s_dur <= e_dur
    )
    assert v.ok is expected


@settings(max_examples=40, deadline=None, database=None)
@given(
    present=st.booleans(),
    intact=st.sampled_from([True, False, None, "true"]),
    fault=st.sampled_from([None, "", *sorted(ccg.STRUCTURAL_FAULT_KINDS), "OTHER_FAULT"]),
)
def test_property_structural_seal_gate(present: bool, intact: Any, fault: Any) -> None:
    rec = None if not present else {"story_or_compilation_intact": intact, "structural_fault_kind": fault, "structural_reason": "r"}
    v = ccg.structural_seal_gate(rec)
    expected = present and (intact is True) and not (isinstance(fault, str) and bool(fault.strip()))
    assert v.ok is expected
    if not expected:
        assert v.reason_code == "REVIEW_STRUCTURAL_HOLD"


def test_discover_topics_trim_and_verify_end_to_end(tmp_path: Path) -> None:
    seg1, seg2 = "22966160_20261225-22-04-33", "22966160_20261225-23-17-00"
    for seg, n, step in ((seg1, 20, 4.0), (seg2, 16, 4.0)):
        d = tmp_path / seg
        d.mkdir(parents=True)
        lines = []
        for i in range(1, n + 1):
            s0, e0 = (i - 1) * step, i * step - 0.1
            lines.append(f"{i}\n00:{int(s0 // 60):02d}:{s0 % 60:06.3f}".replace(".", ",") + " --> " + f"00:{int(e0 // 60):02d}:{e0 % 60:06.3f}".replace(".", ",") + f"\n台词{i}\n")
        (d / "bcut.srt").write_text("\n".join(lines), encoding="utf-8")

    m0: dict[str, Any] = {
        "cid": "c0",
        "kind": "talk",
        "start_ms": 0,
        "end_ms": 79_900,
        "cue_ids": [str(i) for i in range(1, 21)],
        "hook": "前段看点",
        "peaks": [{"quote": "台词18", "at_ms": 68_100}],
        "topic": "c0",
        "topic_theme": "共同主题",
        "topic_why": "递进",
        "source": {"name": seg1, "directory": str(tmp_path / seg1)},
    }
    m1: dict[str, Any] = {
        "cid": "c1",
        "kind": "talk",
        "start_ms": 0,
        "end_ms": 63_900,
        "cue_ids": [str(i) for i in range(1, 17)],
        "hook": "后段看点",
        "peaks": [{"quote": "台词14", "at_ms": 52_100}],
        "topic": "c0",
        "topic_theme": "共同主题",
        "topic_why": "递进",
        "source": {"name": seg2, "directory": str(tmp_path / seg2)},
    }
    ans = {
        "groups": [{
            "topic_id": "c0",
            "merge_recommended": True,
            "pieces": [
                {"cid": "c0", "start_cue": 11, "end_cue": 20, "theta_peak_cues": [18], "setup_deps": [[12, 15]], "unrelated_cues": list(range(1, 11)), "why": "裁除前段无关故事"},
                {"cid": "c1", "start_cue": 1, "end_cue": 16, "theta_peak_cues": [14], "setup_deps": [], "unrelated_cues": [], "why": "完整后段"},
            ],
            "transitions": [{
                "relation_kind": "PROPOSITION_ADVANCE",
                "prev_anchor_cue": 18,
                "curr_anchor_cue": 14,
                "seam_self_orienting": True,
                "unresolved_opening_referent": False,
                "extraneous_setup_cues": [1, 2],
                "engage_theta_cues": list(range(3, 17)),
                "why": "直接推进",
            }],
        }]
    }
    res = discover_topics.trim_and_verify_topics([m0, m1], tmp_path, lambda _p: json.dumps(ans, ensure_ascii=False))
    assert res["kept"] == ["c0"] and res["dissolved"] == []
    assert m0["topic_cut"]["start_cue"] == 11 and m0["topic_cut"]["end_cue"] == 20
    assert (m0["cue_ids"][0], m0["cue_ids"][-1]) == ("1", "20")


def test_haskell_compilation_gate_differential_oracle() -> None:
    """Differential check between `specs/CompilationGateSpec.hs --oracle` and Python validators."""
    ghc = shutil.which("ghc")
    spec = Path(__file__).resolve().parents[2] / "specs" / "CompilationGateSpec.hs"
    if not ghc or not spec.is_file():
        return
    with tempfile.TemporaryDirectory() as td:
        bin_path = Path(td) / "CompilationGateSpec"
        comp_res = subprocess.run([ghc, "-Wall", "-Werror", "-O0", "-outputdir", td, "-o", str(bin_path), str(spec)],
                                  capture_output=True, text=True, check=False)
        assert comp_res.returncode == 0, comp_res.stderr

        cues, cmap = _uniform_cues(40, step_s=5.0)
        lines: list[str] = []
        expected: list[str] = []

        # 1. TIGHTEN cases
        for unch, grp, s_a, e_b, p_i in (
            (True, True, 1, 30, 28),
            (False, True, 5, 25, 15),
            (False, False, 5, 12, 8),
            (False, False, 5, 25, 28),
            (False, False, 5, 25, 15),
        ):
            before = {
                "cue_ids": [str(i) for i in range(1, 31)],
                "start_ms": 0,
                "end_ms": round(float(cmap["30"]["end_s"]) * 1000),
                "peaks": [{"quote": cmap[str(p_i)]["text"], "at_ms": round(float(cmap[str(p_i)]["start_s"]) * 1000) + 100}],
                "selection_scorecard": {"start_cue": 1, "end_cue": 30, "tier_evidence_cues": [10, 20], "candidate_quality": {"evidence_cues": [10, 20]}},
                **({"topic": "g"} if grp else {}),
            }
            if unch:
                after = dict(before)
            else:
                s1, e1 = round(float(cmap[str(s_a)]["start_s"]) * 1000), round(float(cmap[str(e_b)]["end_s"]) * 1000)
                after = {
                    **before,
                    "cue_ids": [str(i) for i in range(s_a, e_b + 1)],
                    "start_ms": s1,
                    "end_ms": e1,
                    "peaks": [p for p in before["peaks"] if s1 <= p["at_ms"] < e1],
                    "selection_scorecard": {"start_cue": s_a, "end_cue": e_b, "tier_evidence_cues": [10, 20], "candidate_quality": {"evidence_cues": [c for c in (10, 20) if s_a <= c <= e_b]}},
                }
            v = ccg.verify_tightened_conservation(before, after, cmap, min_seconds=60.0)
            expected.append("PASS" if v.ok else str(v.reason_code))
            s1, e1 = after["start_ms"], after["end_ms"]
            pk_ok = s1 <= before["peaks"][0]["at_ms"] < e1
            te_ok = s_a <= 10 and 20 <= e_b
            lines.append("\t".join(["TIGHTEN", str(int(unch)), str(int(grp)), "1", str(e1 - s1), "60000", "1", str(int(pk_ok)), str(int(te_ok))]))

        # 2. TRIM cases
        for s0, e0, pk0 in ((1, 15, 12), (4, 15, 12), (9, 15, 12), (4, 10, 12), (10, 15, 12)):
            p0 = ccg.PieceTrimSpec("1", list(range(1, 16)), s0, e0, [pk0], [(6, 10)], [1, 2, 3])
            p1 = ccg.PieceTrimSpec("1", list(range(20, 35)), 20, 34, [25], [], [])
            v = ccg.validate_compilation_trim([p0, p1], {"1": cmap}, min_total_ms=60_000, max_total_ms=600_000)
            expected.append("PASS" if v.ok else str(v.reason_code))
            d0 = round(float(cmap[str(e0)]["end_s"]) * 1000) - round(float(cmap[str(s0)]["start_s"]) * 1000)
            d1 = round(float(cmap["34"]["end_s"]) * 1000) - round(float(cmap["20"]["start_s"]) * 1000)
            cs0, ce0 = compilation.cut_window_ms(cues, s0, e0)
            cs1, ce1 = compilation.cut_window_ms(cues, 20, 34)
            t0 = f"1|{','.join(map(str, range(1, 16)))}|{s0}|{e0}|{pk0}|6:10|1,2,3|{d0}|{cs0}|{ce0}"
            t1 = f"1|{','.join(map(str, range(20, 35)))}|20|34|25|-|-|{d1}|{cs1}|{ce1}"
            lines.append(f"TRIM\t60000\t600000\t{t0};{t1}")

        # 3. COHERENCE cases
        for rel, orient, unres, sd, ed in (
            ("PROPOSITION_ADVANCE", True, False, 10_000, 30_000),
            ("PASSING_MENTION", True, False, 10_000, 30_000),
            ("FLAG_RECOVERY", False, False, 10_000, 30_000),
            ("STANCE_ESCALATION", True, True, 10_000, 30_000),
            ("REVERSAL_PAYOFF", True, False, 35_000, 15_000),
        ):
            p0 = ccg.CoherencePieceSpec([1, 2], [2], 40_000)
            p1 = ccg.CoherencePieceSpec([10, 11, 12], [12], 50_000)
            seam = ccg.SeamCoherenceSpec(rel, 2, 12, orient, unres, [10], [11, 12], sd, ed)
            v = ccg.evaluate_cross_time_coherence([p0, p1], [seam], min_total_ms=60_000, max_total_ms=600_000)
            expected.append("PASS" if v.ok else str(v.reason_code))
            lines.append(f"COHERENCE\t60000\t600000\t1,2|2|40000;10,11,12|12|50000\t{rel}|2|12|{int(orient)}|{int(unres)}|10|11,12|{sd}|{ed}")

        # 4. SEAL cases
        for rec_p, bp, iv, fk in (
            (True, True, True, "NONE"),
            (True, True, False, "MISSING_CORE_PAYOFF"),
            (True, True, True, "BROKEN_COMPILATION_SEAM"),
            (True, False, False, "NONE"),
            (False, False, False, "NONE"),
        ):
            rec = None if not rec_p else ({} if not bp else {"story_or_compilation_intact": iv, "structural_fault_kind": None if fk == "NONE" else fk})
            v = ccg.structural_seal_gate(rec)
            expected.append("PASS" if v.ok else str(v.reason_code))
            lines.append(f"SEAL\t{int(rec_p)}\t{int(bp)}\t{int(iv)}\t{fk}")

        run_res = subprocess.run([str(bin_path), "--oracle"], input="\n".join(lines) + "\n",
                                 capture_output=True, text=True, check=True)
        actual = [ln.strip() for ln in run_res.stdout.splitlines() if ln.strip()]
        assert actual == expected
