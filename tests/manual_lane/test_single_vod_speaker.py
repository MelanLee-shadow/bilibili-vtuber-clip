"""Unit, property (Hypothesis), brute-force CRF exactness, and 200-case Haskell diff-oracle tests
for PR-SV1 standalone Single-VOD (N=1) speaker attribution.
"""
from __future__ import annotations

import itertools
import random
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover
    class _StStub:
        def __getattr__(self, _name: str) -> _StStub:
            return self

        def __call__(self, *_a: object, **_k: object) -> _StStub:
            return self

        def __or__(self, _other: object) -> _StStub:
            return self

    st = _StStub()  # type: ignore[assignment]

    def given(*_a, **_k):  # type: ignore[misc]
        return pytest.mark.skip(reason="hypothesis not installed")

    def settings(*_a, **_k):  # type: ignore[misc]
        return lambda fn: fn

from src.autoslice.manual_lane.single_vod_clause_split import (
    decide_clause_cut,
    extract_witness_groups,
    is_substantive_clause,
    norm_key,
    phrase_clauses,
    split_line_clauses_single_vod,
)
from src.autoslice.manual_lane.single_vod_speaker import (
    SoloVoiceAnchor,
    acoustic_lexical_gate,
    attenuate_llr_cone,
    attenuate_llr_cone_zero_bias,
    bind_open_set_entities,
    extract_lexical_mentions,
    hierarchical_open_set_posteriors,
    l2_normalize,
    orthogonal_huber_center,
    run_damped_vmf_em,
    score_zero_label_solo_anchor,
    solve_single_vod_vmf_graph,
    solve_turn_memory_k2_crf,
)
from src.autoslice.manual_lane.step4_single_vod import (
    decide_astra_adopt,
    decide_s3_abstention,
    s3_priority_score,
    select_s3_candidates,
    select_voice_cards,
    verify_and_adopt_astra_reply,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- Hypothesis Property Tests


@settings(max_examples=40)
@given(st.text(max_size=30))
def test_norm_key_idempotent(text: str) -> None:
    k1 = norm_key(text)
    k2 = norm_key(k1)
    assert k1 == k2
    assert k1 == k1.lower()


@settings(max_examples=40)
@given(
    st.text(max_size=12),
    st.booleans(),
    st.booleans(),
)
def test_is_substantive_clause_property(raw: str, hb: bool, qv: bool) -> None:
    res = is_substantive_clause(raw, hard_break_before=hb, qa_or_voc_handoff=qv)
    assert isinstance(res, bool)
    if not norm_key(raw):
        assert res is False
    elif hb or qv:
        assert res is True


@settings(max_examples=40)
@given(
    st.booleans(),
    st.integers(min_value=0, max_value=8),
    st.booleans(),
    st.booleans(),
    st.booleans(),
    st.booleans(),
)
def test_decide_clause_cut_property(
    has_words: bool, char_len: int, hb: bool, qv: bool, right_sub: bool, split_b: bool
) -> None:
    dec = decide_clause_cut(has_words, char_len, hb, qv, right_sub, split_b)
    assert dec in ("CUT_CLAUSE", "MERGE_CLAUSE")
    if not split_b or not right_sub:
        assert dec == "MERGE_CLAUSE"


@settings(max_examples=30)
@given(st.text(max_size=30))
def test_phrase_clauses_property(text: str) -> None:
    out = phrase_clauses(text)
    assert isinstance(out, list)
    if not text.strip():
        assert out == []


@settings(max_examples=30)
@given(
    st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=5000),
            st.integers(min_value=200, max_value=2000),
        ),
        min_size=0,
        max_size=6,
    )
)
def test_extract_witness_groups_property(spans: list[tuple[int, int]]) -> None:
    cues = [{"start_ms": s, "end_ms": s + d} for s, d in spans]
    segs = [{"start_ms": 0, "end_ms": 3000, "speaker": "S1"}, {"start_ms": 3000, "end_ms": 8000, "speaker": "S2"}]
    res = extract_witness_groups(cues, segs)
    assert len(res) == len(cues)


@settings(max_examples=30)
@given(
    st.integers(min_value=0, max_value=5000),
    st.integers(min_value=300, max_value=4000),
    st.sampled_from(["你好！世界", "啊，什么？对", "单独一句", "可以吗？有"]),
)
def test_split_line_clauses_single_vod_property(start_ms: int, dur_ms: int, text: str) -> None:
    end_ms = start_ms + dur_ms
    segs = split_line_clauses_single_vod(0, start_ms, end_ms, text)
    assert len(segs) >= 1
    assert segs[0].start_ms == start_ms
    assert segs[-1].end_ms == end_ms
    for a, b in zip(segs, segs[1:], strict=False):
        assert a.end_ms == b.start_ms


@settings(max_examples=35)
@given(
    st.lists(
        st.lists(st.floats(min_value=-10.0, max_value=10.0, allow_nan=False, allow_infinity=False), min_size=4, max_size=4),
        min_size=1,
        max_size=8,
    )
)
def test_l2_normalize_idempotent(rows: list[list[float]]) -> None:
    x = np.asarray(rows, dtype=np.float64)
    n1 = l2_normalize(x)
    n2 = l2_normalize(n1)
    assert np.allclose(n1, n2, atol=1e-7)


@settings(max_examples=25)
@given(st.integers(min_value=2, max_value=10), st.integers(min_value=1, max_value=3))
def test_orthogonal_huber_center_preserves_speaker_subspace(n: int, r: int) -> None:
    rng = np.random.default_rng(n * 17 + r)
    emb = rng.normal(size=(n, 16))
    basis = rng.normal(size=(16, r))
    out = orthogonal_huber_center(emb, basis, delta=0.20, n_iter=6)
    assert out.shape == emb.shape
    assert np.all(np.isfinite(out))
    # Report C Stage 1A invariant: exact preservation of speaker-subspace projection (no re-normalization)
    q, _ = np.linalg.qr(basis, mode="reduced")
    assert np.allclose(out @ q, l2_normalize(emb) @ q, atol=1e-6)


@settings(max_examples=35)
@given(
    st.floats(min_value=-8.0, max_value=8.0, allow_nan=False, allow_infinity=False),
    st.floats(min_value=0.1, max_value=5.0, allow_nan=False, allow_infinity=False),
    st.floats(min_value=0.5, max_value=4.0, allow_nan=False, allow_infinity=False),
    st.floats(min_value=-2.0, max_value=2.0, allow_nan=False, allow_infinity=False),
)
def test_attenuate_llr_cone_homogeneous_and_bias(llr_v: float, dur_v: float, scale: float, bias: float) -> None:
    from src.autoslice.manual_lane.single_vod_speaker import degradation_cues

    llr = np.array([llr_v])
    dur = np.array([dur_v])
    q_mat = degradation_cues(dur)
    gamma = np.array([0.4, 0.2, 0.2, 0.1])
    z1 = attenuate_llr_cone_zero_bias(llr, q_mat, gamma)
    z_scaled = attenuate_llr_cone_zero_bias(scale * llr, q_mat, gamma)
    assert np.allclose(z_scaled, scale * z1, atol=1e-7)
    with_b = attenuate_llr_cone(llr, q_mat, gamma, bias=bias)
    assert np.allclose(with_b, z1 + bias, atol=1e-7)


@settings(max_examples=30)
@given(
    st.lists(st.floats(min_value=-5.0, max_value=5.0, allow_nan=False, allow_infinity=False), min_size=1, max_size=6),
    st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_hierarchical_open_set_mass_conservation(h_llrs: list[float], eps_s: float) -> None:
    t = len(h_llrs)
    h = np.asarray(h_llrs, dtype=np.float64)
    nh = np.zeros((t, 2), dtype=np.float64)
    oth = np.full(t, 2.5, dtype=np.float64)
    p_all, u_graph = hierarchical_open_set_posteriors(h, nh, oth, epsilon_smooth=eps_s)
    assert p_all.shape == (t, 4)
    assert u_graph.shape == (t, 3)
    assert np.allclose(np.sum(p_all, axis=1), 1.0, atol=1e-6)
    assert np.allclose(np.sum(u_graph, axis=1), 1.0, atol=1e-6)
    expected_ph = 1.0 / (1.0 + np.exp(-h))
    assert np.allclose(p_all[:, 0], np.clip(expected_ph, 1e-7, 1.0 - 1e-7), atol=1e-5)
    # Un-smeared open-set property: high other_logit keeps named guest probabilities low in p_all
    assert np.all(p_all[:, 3] > p_all[:, 1])


@settings(max_examples=20)
@given(st.integers(min_value=2, max_value=8))
def test_solo_anchor_does_not_collapse_on_pure_host_clip(n: int) -> None:
    rng = np.random.default_rng(100 + n)
    u_h = l2_normalize(rng.normal(size=(1, 32)))[0]
    emb = l2_normalize(u_h[None, :] + 0.08 * rng.normal(size=(n, 32)))
    dur = np.full(n, 1.8)
    anchor = SoloVoiceAnchor(host_emb=u_h, mu_coh=0.20, sigma_coh=0.10)
    p_host, llr = score_zero_label_solo_anchor(emb, dur, anchor)
    assert p_host.shape == (n,)
    assert llr.shape == (n,)
    assert np.all(p_host > 0.85)


@settings(max_examples=20)
@given(st.integers(min_value=2, max_value=6), st.integers(min_value=2, max_value=4))
def test_run_damped_vmf_em_and_graph_solver(t_len: int, k_cnt: int) -> None:
    rng = np.random.default_rng(t_len * 31 + k_cnt)
    emb = l2_normalize(rng.normal(size=(t_len, 16)))
    p0 = rng.dirichlet(np.ones(k_cnt), size=t_len)
    dur = np.full(t_len, 1.2)
    post, mu = run_damped_vmf_em(emb, p0, dur)
    assert post.shape == (t_len, k_cnt)
    assert mu.shape == (k_cnt, 16)
    assert np.allclose(np.sum(post, axis=1), 1.0, atol=1e-6)

    starts = [i * 1500 for i in range(t_len)]
    ends = [i * 1500 + 1200 for i in range(t_len)]
    texts = [f"第{i}句测试" for i in range(t_len)]
    classes = [f"S{k}" for k in range(k_cnt)]
    res = solve_single_vod_vmf_graph(emb, p0, starts, ends, texts, classes)
    assert len(res.labels) == t_len
    assert np.allclose(np.sum(res.posteriors, axis=1), 1.0, atol=1e-6)


@settings(max_examples=30)
@given(
    st.booleans(),
    st.integers(min_value=100, max_value=5000),
    st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    st.booleans(),
    st.booleans(),
    st.booleans(),
)
def test_s3_abstention_and_priority_properties(
    already_split: bool, dur_ms: int, margin: float, flip: bool, punct: bool, mixed: bool
) -> None:
    dec = decide_s3_abstention(already_split, dur_ms, margin, flip, punct, mixed)
    if already_split:
        assert dec == "SKIP_ALREADY_SPLIT"
    prio = s3_priority_score(margin, flip, punct or mixed)
    assert prio >= 0.0
    cands = select_s3_candidates(
        [{"already_split": already_split, "dur_ms": dur_ms, "margin": margin,
          "raw_host_sign_flip": flip, "has_internal_hard_punct": punct, "mixed_voice_group": mixed}],
        max_lines=1,
    )
    assert len(cands) <= 1


@settings(max_examples=30)
@given(
    st.booleans(),
    st.booleans(),
    st.booleans(),
    st.booleans(),
    st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    st.booleans(),
    st.booleans(),
    st.booleans(),
)
def test_decide_astra_adopt_property(
    allowed_status: bool,
    unclear: bool,
    agree: bool,
    short_c: bool,
    share: float,
    exact: bool,
    valid: bool,
    veto_blocked: bool,
) -> None:
    v = decide_astra_adopt(allowed_status, unclear, agree, short_c, share, exact, valid, veto_blocked)
    assert v in ("ADOPT_SPEAKER", "REJECT_KEEP_S0")
    if (not allowed_status) or unclear or (not agree) or (not valid) or veto_blocked:
        assert v == "REJECT_KEEP_S0"


@settings(max_examples=25)
@given(st.integers(min_value=1, max_value=5), st.integers(min_value=2, max_value=4))
def test_k2_crf_and_bind_open_set_properties(t_len: int, k_cnt: int) -> None:
    rng = np.random.default_rng(t_len * 53 + k_cnt)
    u = rng.normal(scale=0.6, size=(t_len, k_cnt))
    pair = rng.normal(scale=0.3, size=(max(0, t_len - 1), k_cnt, k_cnt))
    aba = rng.normal(scale=0.2, size=(max(0, t_len - 2), k_cnt, k_cnt, k_cnt)) if t_len >= 3 else None
    post = solve_turn_memory_k2_crf(u, pair, aba)
    assert post.shape == (t_len, k_cnt)
    assert np.allclose(np.sum(post, axis=1), 1.0, atol=1e-6)
    gate = acoustic_lexical_gate(post)
    assert np.all((gate >= 0.0) & (gate <= 1.0))
    t_self, t_voc = extract_lexical_mentions(
        (["我是安晚", "礼墨你好"] * ((t_len + 1) // 2))[:t_len],
        [i * 1000 for i in range(t_len)],
        [i * 1000 + 800 for i in range(t_len)],
        {"安晚": ["安晚"], "礼墨": ["礼墨"]},
    )
    bindings = bind_open_set_entities(["安晚", "礼墨"], post, t_self, t_voc, k_cnt=k_cnt)
    assert len(bindings) == 2
    assert all(len(v) == k_cnt + 1 and abs(float(np.sum(v)) - 1.0) < 1e-6 for v in bindings.values())


@settings(max_examples=25)
@given(st.integers(min_value=0, max_value=3), st.sampled_from(["exact", "not_said_in_audio", "partial"]))
def test_voice_cards_and_verify_astra_property(target_idx: int, status: str) -> None:
    cues_meta = [
        {"dur_ms": 2000, "already_split": False, "mixed_voice_group": False, "gap_prev_s": 0.5, "gap_next_s": 0.5}
        for _ in range(4)
    ]
    post = np.array([[0.9, 0.1], [0.1, 0.9], [0.85, 0.15], [0.15, 0.85]])
    cards = select_voice_cards(cues_meta, post, ["李豆沙", "礼墨Sumi"], target_idx)
    assert all(target_idx not in idxs for idxs in cards.values())
    verdict, spk = verify_and_adopt_astra_reply(
        "今天天气真好",
        [{"actual_heard": "今天天气真好", "match_status": status, "speaker": "李豆沙"}],
        ["李豆沙", "礼墨Sumi"],
    )
    assert verdict in ("ADOPT_SPEAKER", "REJECT_KEEP_S0")
    if status == "not_said_in_audio":
        assert verdict == "REJECT_KEEP_S0" and spk == ""


# --------------------------------------------------------------------------- Brute-Force K^2 CRF Exactness


def test_k2_crf_exact_matches_brute_force() -> None:
    """Exact O(T K^3) Forward-Backward must match 3^5=243 brute-force enumeration to 1e-10."""
    rng = np.random.default_rng(20261225)
    t_len, k_cnt = 5, 3
    u = rng.normal(scale=0.8, size=(t_len, k_cnt))
    pair = rng.normal(scale=0.5, size=(t_len - 1, k_cnt, k_cnt))
    aba = rng.normal(scale=0.4, size=(t_len - 2, k_cnt, k_cnt, k_cnt))

    got = solve_turn_memory_k2_crf(u, pair, aba)

    # Brute-force enumeration over all K^T sequences
    seqs = list(itertools.product(range(k_cnt), repeat=t_len))
    scores = np.zeros(len(seqs), dtype=np.float64)
    for idx, seq in enumerate(seqs):
        s = sum(u[t, seq[t]] for t in range(t_len))
        s += sum(pair[t, seq[t], seq[t + 1]] for t in range(t_len - 1))
        s += sum(aba[t, seq[t], seq[t + 1], seq[t + 2]] for t in range(t_len - 2))
        scores[idx] = s
    scores -= np.max(scores)
    weights = np.exp(scores)
    weights /= np.sum(weights)

    expected = np.zeros((t_len, k_cnt), dtype=np.float64)
    for idx, seq in enumerate(seqs):
        for t in range(t_len):
            expected[t, seq[t]] += weights[idx]

    assert np.allclose(got, expected, atol=1e-10)


def test_bind_open_set_entities_absorbs_absent_entity() -> None:
    """Unmentioned entity absorbs into empty; vocative handoff binds mentioned guest without 3rd-person penalty."""
    p_ac = np.array([
        [0.92, 0.05, 0.03],
        [0.08, 0.85, 0.07],
        [0.90, 0.06, 0.04],
    ])
    texts = ["安晚你觉得呢", "我觉得可以啊", "礼墨今天没来"]
    starts = [0, 1400, 3200]
    ends = [1100, 2600, 4400]
    aliases = {"安晚": ["安晚"], "礼墨": ["礼墨"], "南町": ["南町"]}
    t_self, t_voc = extract_lexical_mentions(texts, starts, ends, aliases)
    bindings = bind_open_set_entities(["安晚", "礼墨", "南町"], p_ac, t_self, t_voc, k_cnt=3)
    assert bindings["安晚"][1] > 0.5  # bound to speaker 1
    assert bindings["南町"][3] >= 0.25  # empty state absorbs unmentioned entity


# --------------------------------------------------------------------------- 200-Case Haskell Differential Oracle


def test_haskell_single_vod_gate_diff_oracle_200_cases(tmp_path: Path) -> None:
    ghc = shutil.which("ghc")
    if not ghc:
        pytest.skip("ghc not available")

    spec_hs = REPO_ROOT / "specs" / "SingleVodGateSpec.hs"
    assert spec_hs.is_file(), f"Missing formal Haskell oracle spec: {spec_hs}"
    bin_path = tmp_path / "single_vod_gate_spec"
    comp = subprocess.run(
        [ghc, "-Wall", "-Werror", "-outputdir", str(tmp_path), "-o", str(bin_path), str(spec_hs)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert comp.returncode == 0, f"ghc failed: {comp.stderr}"

    rng = random.Random(20261225)
    lines: list[str] = []
    expected_py: list[str] = []

    # 80 ABSTAIN cases + 60 CLAUSE cases + 60 ADOPT cases = 200 cases
    for _ in range(80):
        sp = rng.choice([False, True])
        dur = rng.choice([200, 600, 849, 850, 1200, 3000])
        mar_bp = rng.choice([0, 3500, 7499, 7500, 8499, 8500, 9500, 10000])
        flp = rng.choice([False, True])
        pun = rng.choice([False, True])
        mix = rng.choice([False, True])
        lines.append(f"ABSTAIN\t{int(sp)}\t{dur}\t{mar_bp}\t{int(flp)}\t{int(pun)}\t{int(mix)}")
        expected_py.append(decide_s3_abstention(sp, dur, mar_bp / 10000.0, flp, pun, mix))

    for _ in range(60):
        wc = rng.choice([False, True])
        clen = rng.choice([0, 1, 2, 5])
        hb = rng.choice([False, True])
        qv = rng.choice([False, True])
        rs = rng.choice([False, True])
        sb = rng.choice([False, True])
        lines.append(f"CLAUSE\t{int(wc)}\t{clen}\t{int(hb)}\t{int(qv)}\t{int(rs)}\t{int(sb)}")
        expected_py.append(decide_clause_cut(wc, clen, hb, qv, rs, sb))

    for _ in range(60):
        al = rng.choice([False, True])
        he = rng.choice([False, True])
        ra = rng.choice([False, True])
        sc = rng.choice([False, True])
        sh_bp = rng.choice([0, 1, 2500, 3999, 4000, 6500, 10000])
        mh = rng.choice([False, True])
        vs = rng.choice([False, True])
        av = rng.choice([False, True])
        lines.append(f"ADOPT\t{int(al)}\t{int(he)}\t{int(ra)}\t{int(sc)}\t{sh_bp}\t{int(mh)}\t{int(vs)}\t{int(av)}")
        expected_py.append(decide_astra_adopt(al, he, ra, sc, sh_bp / 10000.0, mh, vs, av))

    assert len(lines) == 200
    run = subprocess.run(
        [str(bin_path), "--oracle"],
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    hs_out = [ln.strip() for ln in run.stdout.splitlines() if ln.strip()]
    assert len(hs_out) == 200
    for i, (py_v, hs_v) in enumerate(zip(expected_py, hs_out, strict=True)):
        assert py_v == hs_v, f"Case {i} mismatch: line={lines[i]} py={py_v} hs={hs_v}"


@settings(max_examples=20)
@given(st.integers(min_value=2, max_value=6), st.integers(min_value=2, max_value=3))
def test_multi_engine_witness_and_clause_assignment_properties(n_cues: int, k_cnt: int) -> None:
    from src.autoslice.manual_lane.single_vod_clause_split import (
        assign_clause_speakers_single_vod,
        estimate_voice_group_posteriors,
        extract_multi_engine_witness_groups,
        soft_voice_group_potentials,
    )

    cues_ms = [(i * 1500, i * 1500 + 1200) for i in range(n_cues)]
    w_segs = {
        "mai": [
            {"start_ms": s, "end_ms": e, "speaker": f"S0{i % 2}", "text": f"测试句子{i}"}
            for i, (s, e) in enumerate(cues_ms)
        ]
    }
    wg = extract_multi_engine_witness_groups(cues_ms, w_segs, texts=[f"测试句子{i}" for i in range(n_cues)])
    assert len(wg["mai"]) == n_cues

    post = np.full((n_cues, k_cnt), 1.0 / k_cnt, dtype=np.float64)
    post[:, 0] = 0.7
    post[:, 1:] = 0.3 / (k_cnt - 1)
    durs = np.full(n_cues, 1.2, dtype=np.float64)
    g_models = estimate_voice_group_posteriors(post, durs, wg)
    for em in g_models.values():
        for p_c, pur in em.values():
            assert np.isclose(np.sum(p_c), 1.0, atol=1e-6)
            assert 0.0 <= pur <= 1.0 + 1e-9

    u_grp = soft_voice_group_potentials(post, durs, wg)
    assert u_grp.shape == post.shape and np.all(np.isfinite(u_grp)) and np.all(u_grp <= 1e-9)
    if n_cues >= 4:
        assert float(np.mean(u_grp[:, 0] - u_grp[:, 1])) > 0.1

    parts = [f"SPK{k}" for k in range(k_cnt)]
    assigned = assign_clause_speakers_single_vod(
        text="真的吗？对的。",
        start_ms=0,
        end_ms=2000,
        whole_posterior=post[0],
        participants=parts,
        witness_segments=w_segs,
        group_models=g_models,
    )
    assert len(assigned) >= 1
    assert all(seg.speaker in parts for seg in assigned)


# --------------------------------------------------------------------------- Property Tests (P0-6: zero exemptions)


@settings(max_examples=20)
@given(st.integers(min_value=1, max_value=6), st.integers(min_value=1, max_value=5))
def test_pool_chunks_and_degradation_cues_properties(n_chunks: int, n_cues: int) -> None:
    from src.autoslice.manual_lane.single_vod_features import degradation_cues, pool_chunks_to_cues

    rng = np.random.default_rng(n_chunks * 19 + n_cues)
    chunk_spans = [(i * 600, i * 600 + 800) for i in range(n_chunks)]
    emb = l2_normalize(rng.normal(size=(n_chunks, 8)))
    ok = np.asarray([True if i == 0 else bool(i % 2 == 0) for i in range(n_chunks)], dtype=bool)
    voice = rng.uniform(0.0, 1.0, size=(n_chunks, 6))
    bre = rng.uniform(0.0, 1.0, size=(n_chunks, 3))
    cue_spans = [(j * 900, j * 900 + 1000) for j in range(n_cues)]
    p_emb, p_voice, p_bre, has_obs, subchunks = pool_chunks_to_cues(
        cue_spans, chunk_spans, ok, emb, voice=voice, bre=bre
    )
    assert p_emb.shape == (n_cues, 8)
    assert p_voice is not None and p_voice.shape == (n_cues, 6)
    assert p_bre is not None and p_bre.shape == (n_cues, 3)
    assert has_obs.shape == (n_cues,) and len(subchunks) == n_cues
    q = degradation_cues(np.full(n_cues, 1.0), voice=p_voice, bre=p_bre)
    assert q.shape == (n_cues, 4) and np.all(np.isfinite(q)) and np.all(q >= 0.0)


@settings(max_examples=15)
@given(st.integers(min_value=2, max_value=5), st.integers(min_value=0, max_value=300))
def test_step4_single_vod_public_api_properties(n_cues: int, pad_ms: int) -> None:
    from src.autoslice.manual_lane.step4_single_vod import (
        build_astra_review_body,
        infer_clip,
        named_guest_lines,
        review_s3_wide_astra,
        score_exported_head,
        slice_pcm_wav_b64,
    )

    rng = np.random.default_rng(n_cues * 41 + pad_ms)
    d = 8
    emb = l2_normalize(rng.normal(size=(n_cues, d)))
    voice = rng.uniform(0.0, 1.0, size=(n_cues, 6))
    bre = rng.uniform(0.0, 1.0, size=(n_cues, 3))
    dur = np.full(n_cues, 1.5, dtype=np.float64)
    h_u = l2_normalize(rng.normal(size=(1, d)))[0]
    g_u = l2_normalize(rng.normal(size=(1, d)))[0]
    cfg: dict[str, object] = {
        "schema": "single-vod.v2",
        "host": "李豆沙",
        "guest_classes": ["礼墨Sumi"],
        "speaker_basis": np.stack([h_u, g_u], axis=1).tolist(),
        "emb_bin": {"mean": [0.0] * d, "sd": [1.0] * d, "block_scale": 1.0, "coef": [h_u.tolist()], "intercept": [0.0]},
        "emb_mc": {"mean": [0.0] * d, "sd": [1.0] * d, "block_scale": 1.0, "coef": [g_u.tolist()], "intercept": [0.0]},
        "w_cone": [1.0],
        "gamma_bin": [0.25, 0.1, 0.1, 0.05],
        "gallery_centroids": {"李豆沙": h_u.tolist(), "礼墨Sumi": g_u.tolist()},
        "b_other": 0.5,
        "kappa_os": 6.0,
        "tau_os": 0.35,
        "T_0": 1.0,
        "non_host_priors": [0.5, 0.5],
    }
    scored = score_exported_head(emb, voice, dur, cfg, host="李豆沙", participants=["李豆沙", "礼墨Sumi"], bre=bre)
    assert scored.p_all.shape[0] == n_cues and scored.u_graph.shape == (n_cues, 2)

    pcm = np.zeros(16000, dtype=np.float32)
    b64 = slice_pcm_wav_b64(pcm, 100, 600, pad_ms=pad_ms)
    assert isinstance(b64, str) and len(b64) > 0

    body = build_astra_review_body(
        model="gemini-3-flash-preview",
        effort="low",
        target_text="测试句子",
        target_wav_b64=b64,
        voice_card_clips={"李豆沙": [("李豆沙参考", b64)]},
        valid_speakers=["李豆沙", "礼墨Sumi"],
    )
    assert body["store"] is False and len(body["input"]) == 1

    import tempfile

    cues_in = [{"start_ms": i * 1600, "end_ms": i * 1600 + 1400, "text": f"测试第{i}句"} for i in range(n_cues)]
    with tempfile.TemporaryDirectory() as td:
        out_p = Path(td) / "speaker" / "single_vod_result.json"
        res = infer_clip(
            cues=cues_in, emb=emb, host="李豆沙", participants=["李豆沙", "礼墨Sumi"],
            voice=voice, bre=bre, head_cfg=cfg, out_path=out_p,
        )
        assert res["schema"] == "single-vod-result.v2" and len(res["rows"]) == n_cues
        named = named_guest_lines(Path(td), cues_in, host="李豆沙", guests=["礼墨Sumi"])
        assert all(1 <= k <= n_cues for k in named)

    cues_meta = [
        {"start_ms": c["start_ms"], "end_ms": c["end_ms"], "dur_ms": 1400, "text": c["text"], "margin": 0.4,
         "already_split": False, "raw_host_sign_flip": False, "has_internal_hard_punct": False,
         "mixed_voice_group": False, "ac_max_prob": 0.6, "cpu_speaker": "李豆沙", "clause_count": 1}
        for c in cues_in
    ]
    rev = review_s3_wide_astra(
        cues_meta=cues_meta,
        posteriors=np.full((n_cues, 2), 0.5),
        classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "max_lines": 1, "model": "gemini-3-flash-preview", "effort": "low"},
        audio_slice_fn=lambda _s, _e: b64,
        requester=lambda _b: {"speaker": "礼墨Sumi", "match_status": "exact", "actual_heard": "测试第0句", "hearing": "clear", "role": "guest"},
    )
    assert all(0 <= k < n_cues for k in rev)


# --------------------------------------------------------------------------- Carbon Blind-Review P0 Regression Tests


def test_p0_1_pool_chunks_filters_ok_false_and_error_tolerant_review() -> None:
    from src.autoslice.manual_lane.single_vod_features import pool_chunks_to_cues
    from src.autoslice.manual_lane.step4_single_vod import review_s3_wide_astra

    chunk_spans = [(0, 1000), (500, 1500)]
    emb = np.array([[100.0, 0.0], [0.0, 1.0]], dtype=np.float64)
    ok = np.array([False, True], dtype=bool)
    cue_spans = [(0, 1500)]
    p_emb, _, _, has_obs, subchunks = pool_chunks_to_cues(cue_spans, chunk_spans, ok, emb)
    assert bool(has_obs[0]) is True
    assert np.allclose(p_emb[0], [0.0, 1.0], atol=1e-6)
    assert len(subchunks[0][0]) == 1

    calls = {"n": 0}

    def flaky_requester(_b: object) -> dict[str, object]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("transient timeout")
        return {"speaker": "礼墨Sumi", "match_status": "exact", "actual_heard": "第二句测试", "hearing": "clear", "role": "guest"}

    cues_meta = [
        {"start_ms": 0, "end_ms": 1000, "dur_ms": 1000, "text": "第一句测试", "margin": 0.2, "already_split": False,
         "raw_host_sign_flip": False, "has_internal_hard_punct": False, "mixed_voice_group": False, "ac_max_prob": 0.55, "cpu_speaker": "李豆沙"},
        {"start_ms": 1200, "end_ms": 2200, "dur_ms": 1000, "text": "第二句测试", "margin": 0.3, "already_split": False,
         "raw_host_sign_flip": False, "has_internal_hard_punct": False, "mixed_voice_group": False, "ac_max_prob": 0.55, "cpu_speaker": "李豆沙"},
    ]
    out = review_s3_wide_astra(
        cues_meta=cues_meta,
        posteriors=np.array([[0.55, 0.45], [0.55, 0.45]]),
        classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "max_lines": 2, "model": "gemini-3-flash-preview", "effort": "low"},
        audio_slice_fn=lambda _s, _e: "AAAA",
        requester=flaky_requester,
    )
    assert out[0]["verdict"] == "REJECT_KEEP_S0" and "TimeoutError" in str(out[0].get("error", ""))
    assert out[1]["verdict"] == "ADOPT_SPEAKER" and out[1]["speaker"] == "礼墨Sumi"


def test_p0_2_shift_invariant_centering_beats_max_subtraction_paradox() -> None:
    h_llr = np.array([-4.0, -4.0], dtype=np.float64)
    nh_logits = np.array([[6.6, -6.6], [0.0, 0.0]], dtype=np.float64)
    oth_logit = np.array([1.0, 1.0], dtype=np.float64)
    p_all, _ = hierarchical_open_set_posteriors(h_llr, nh_logits, oth_logit, epsilon_smooth=0.05)
    assert float(p_all[0, 3]) < float(p_all[1, 3]) - 0.3
    assert float(p_all[0, 1]) > 0.90


def test_p0_3_mixed_and_dual_unenrolled_rosters(tmp_path: Path) -> None:
    from src.autoslice.manual_lane.step4_single_vod import infer_clip, named_guest_lines, score_exported_head

    d = 8
    e_h = np.array([1, 0, 0, 0, 0, 0, 0, 0], dtype=np.float64)
    e_g1 = np.array([0, 1, 0, 0, 0, 0, 0, 0], dtype=np.float64)
    e_g2 = np.array([0, 0, 1, 0, 0, 0, 0, 0], dtype=np.float64)
    cfg: dict[str, object] = {
        "schema": "single-vod.v2",
        "host": "李豆沙",
        "guest_classes": ["礼墨Sumi"],
        "speaker_basis": np.stack([e_h, e_g1], axis=1).tolist(),
        "emb_bin": {"mean": [0.0] * d, "sd": [1.0] * d, "block_scale": 1.0, "coef": [(6.0 * e_h - 3.0 * e_g1 - 3.0 * e_g2).tolist()], "intercept": [0.0]},
        "emb_mc": {"mean": [0.0] * d, "sd": [1.0] * d, "block_scale": 1.0, "coef": [(5.0 * e_g1).tolist()], "intercept": [0.0]},
        "w_cone": [1.0],
        "gamma_bin": [0.0, 0.0, 0.0, 0.0],
        "gallery_centroids": {"李豆沙": e_h.tolist(), "礼墨Sumi": e_g1.tolist()},
        "b_other": 0.5,
        "kappa_os": 6.0,
        "tau_os": 0.4,
        "T_0": 1.0,
        "non_host_priors": [0.5, 0.5],
    }
    emb = np.vstack([e_h, e_g1, e_g2, e_g2])
    scored = score_exported_head(emb, None, np.full(4, 2.0), cfg, host="李豆沙", participants=["李豆沙", "礼墨Sumi", "雾深Girimi"])
    assert scored.classes_graph == ["李豆沙", "礼墨Sumi", "雾深Girimi"]
    assert scored.enrolled_centroids[1] is not None and scored.enrolled_centroids[2] is None

    cues_u = [
        {"start_ms": 0, "end_ms": 2000, "text": "大家好我是李豆沙"},
        {"start_ms": 2200, "end_ms": 4200, "text": "哈喽我是新嘉宾甲"},
        {"start_ms": 4400, "end_ms": 6400, "text": "你好我是新嘉宾乙"},
        {"start_ms": 6600, "end_ms": 8600, "text": "新嘉宾乙继续说话"},
    ]
    out_p = tmp_path / "speaker" / "single_vod_result.json"
    infer_clip(
        cues=cues_u,
        emb=emb,
        host="李豆沙",
        participants=["李豆沙", "新嘉宾甲", "新嘉宾乙"],
        head_cfg=cfg,
        entity_aliases={"李豆沙": ["李豆沙"], "新嘉宾甲": ["新嘉宾甲"], "新嘉宾乙": ["新嘉宾乙"]},
        out_path=out_p,
    )
    named = named_guest_lines(tmp_path, cues_u, host="李豆沙", guests=["新嘉宾甲", "新嘉宾乙"])
    assert named.get(2) == "新嘉宾甲"
    assert named.get(3) == "新嘉宾乙"


def test_p0_4_strict_allowlist_acoustic_veto_and_voicecard_pad() -> None:
    from src.autoslice.manual_lane.step4_single_vod import select_voice_cards, verify_and_adopt_astra_reply

    v1, spk1 = verify_and_adopt_astra_reply(
        "一模一样的句子",
        [{"speaker": "礼墨Sumi", "match_status": "not_said_in_any_track", "actual_heard": "一模一样的句子"}],
        ["李豆沙", "礼墨Sumi"],
    )
    assert v1 == "REJECT_KEEP_S0" and spk1 == ""

    v2, spk2 = verify_and_adopt_astra_reply(
        "一模一样的句子",
        [{"speaker": "礼墨Sumi", "match_status": "partial_match", "actual_heard": "一模一样的"}],
        ["李豆沙", "礼墨Sumi"],
        cpu_speaker="李豆沙",
        dur_ms=1500,
        ac_max_prob=0.95,
    )
    assert v2 == "REJECT_KEEP_S0" and spk2 == ""

    cues_meta = [
        {"start_ms": 0, "end_ms": 2000, "dur_ms": 2000, "text": "主播高置信句"},
        {"start_ms": 2160, "end_ms": 4000, "dur_ms": 1840, "text": "嘉宾紧邻句"},
        {"start_ms": 5000, "end_ms": 7000, "dur_ms": 2000, "text": "目标句"},
    ]
    post = np.array([[0.95, 0.05], [0.05, 0.95], [0.55, 0.45]], dtype=np.float64)
    cards = select_voice_cards(cues_meta, post, ["李豆沙", "礼墨Sumi"], target_idx=2, pad_ms=200)
    assert 0 not in cards.get("李豆沙", [])


def test_p0_5_no_bare_third_person_hallucinated_split() -> None:
    from src.autoslice.manual_lane.single_vod_clause_split import assign_clause_speakers_single_vod

    assigned = assign_clause_speakers_single_vod(
        text="因为李豆沙是侄女。所以我要继续努力。",
        start_ms=0,
        end_ms=3000,
        whole_posterior=np.array([0.55, 0.45], dtype=np.float64),
        participants=["李豆沙", "礼墨Sumi"],
        subchunk_spans_ms=[(0, 1500), (1500, 3000)],
        subchunk_posteriors=np.array([[0.51, 0.49], [0.90, 0.10]], dtype=np.float64),
        aliases={"李豆沙": ["李豆沙"], "礼墨Sumi": ["礼墨Sumi"]},
    )
    assert len(assigned) == 1
    assert assigned[0].speaker == "李豆沙"


# --------------------------------------------------------------------------- Carbon R3 Blind-Review P0 Regression Tests


def test_r3_p0_3_solo_anchor_and_vmf_ignore_missing_obs_on_pure_solo_clip(tmp_path: Path) -> None:
    """Carbon R3 P0-3 counterexample: pure host solo clip with ok=False cue stays host (NOT 94% guest)."""
    from src.autoslice.manual_lane.step4_single_vod import infer_clip

    rng = np.random.default_rng(20261226)
    d = 32
    u_host = l2_normalize(rng.normal(size=(1, d)))[0]
    emb = np.vstack([
        l2_normalize(u_host[None, :] + 0.04 * rng.normal(size=(4, d))),
        np.zeros((1, d), dtype=np.float64),
    ])
    has_obs = np.array([True, True, True, True, False], dtype=bool)
    cues = [
        {"start_ms": i * 2000, "end_ms": i * 2000 + 1500, "text": f"纯单人直播测试句第{i}条"}
        for i in range(5)
    ]
    anchor = SoloVoiceAnchor(host_emb=u_host, mu_coh=0.22, sigma_coh=0.10, bias=0.0)
    p_h, llr = score_zero_label_solo_anchor(emb, np.full(5, 1.5), anchor, has_obs=has_obs)
    assert np.all(p_h[:4] > 0.90)
    assert abs(float(llr[4]) - 0.0) < 1e-9
    assert abs(float(p_h[4]) - 0.5) < 1e-9

    res = infer_clip(
        cues=cues,
        emb=emb,
        host="李豆沙",
        participants=["李豆沙", "嘉宾"],
        has_obs=has_obs,
        solo_anchor=anchor,
        out_path=tmp_path / "speaker" / "single_vod_result.json",
    )
    row4 = res["rows"][4]
    assert row4["speaker"] == "李豆沙"
    assert abs(float(row4["host_llr"]) - 0.0) < 1e-5
    assert float(row4["p_all"]["李豆沙"]) >= 0.50

    # run_damped_vmf_em directly excludes ~has_obs rows from farthest-point init & prototype updates
    p0 = np.array([[0.95, 0.05], [0.95, 0.05], [0.95, 0.05], [0.95, 0.05], [0.50, 0.50]], dtype=np.float64)
    post_vmf, protos = run_damped_vmf_em(emb, p0, np.full(5, 1.5), enrolled_centroids=[u_host, None], has_obs=has_obs)
    assert float(np.linalg.norm(protos[1])) > 0.5  # never initialized to zero vector
    assert abs(float(post_vmf[4, 0]) - 0.50) < 1e-6


def test_r3_p0_3_all_four_single_vod_review_thresholds_wired() -> None:
    """Carbon R3 P0-3: margin_long, margin_short, short_threshold_s, sound_share_min are live (not dead config)."""
    from src.autoslice.manual_lane.single_vod_astra import review_s3_wide_astra

    # Cue 0: 1000ms, margin=0.80 -> queried iff margin_long > 0.80 (or short_threshold_s > 1.0 with margin_short > 0.80)
    # Cue 1: 600ms, margin=0.80 -> queried iff margin_short > 0.80
    cues_meta = [
        {"idx": 0, "start_ms": 0, "end_ms": 1000, "dur_ms": 1000, "text": "长句测试阈值", "margin": 0.80,
         "already_split": False, "raw_host_sign_flip": False, "has_internal_hard_punct": False, "mixed_voice_group": False},
        {"idx": 1, "start_ms": 1500, "end_ms": 2100, "dur_ms": 600, "text": "短句测试阈值", "margin": 0.80,
         "already_split": False, "raw_host_sign_flip": False, "has_internal_hard_punct": False, "mixed_voice_group": False},
    ]
    post = np.array([[0.90, 0.10], [0.90, 0.10]], dtype=np.float64)
    # Sound share between "长句测试阈值" and "长句测试不同" is partial (~0.66)
    def _req(_b: object) -> dict[str, object]:
        return {"actual_heard": "长句测试不同", "match_status": "partial_match", "speaker": "礼墨Sumi"}

    # 1) Default thresholds (margin_long=0.75, margin_short=0.85, short_threshold_s=0.85): only cue 1 queried
    r_def = review_s3_wide_astra(
        cues_meta=cues_meta, posteriors=post, classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "runs": 1, "max_lines": 4, "margin_long": 0.75, "margin_short": 0.85, "short_threshold_s": 0.85, "sound_share_min": 0.40},
        audio_slice_fn=lambda _s, _e: "AAAA", requester=_req,
    )
    assert set(r_def.keys()) == {1}

    # 2) Tightening margin_long=0.85 brings cue 0 into query set; sound_share_min=0.95 rejects partial share (~0.66)
    r_ml = review_s3_wide_astra(
        cues_meta=cues_meta, posteriors=post, classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "runs": 1, "max_lines": 4, "margin_long": 0.85, "margin_short": 0.85, "short_threshold_s": 0.85, "sound_share_min": 0.95},
        audio_slice_fn=lambda _s, _e: "AAAA", requester=_req,
    )
    assert set(r_ml.keys()) == {0, 1}
    assert r_ml[0]["verdict"] == "REJECT_KEEP_S0"

    # 3) Loosening sound_share_min=0.40 adopts the same partial share reply
    r_sh = review_s3_wide_astra(
        cues_meta=cues_meta, posteriors=post, classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "runs": 1, "max_lines": 4, "margin_long": 0.85, "margin_short": 0.85, "short_threshold_s": 0.85, "sound_share_min": 0.40},
        audio_slice_fn=lambda _s, _e: "AAAA", requester=_req,
    )
    assert r_sh[0]["verdict"] == "ADOPT_SPEAKER" and r_sh[0]["speaker"] == "礼墨Sumi"

    # 4) Raising short_threshold_s=1.20 classifies 1000ms cue 0 as short -> uses margin_short=0.85 -> queried
    r_st = review_s3_wide_astra(
        cues_meta=cues_meta, posteriors=post, classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "runs": 1, "max_lines": 4, "margin_long": 0.75, "margin_short": 0.85, "short_threshold_s": 1.20, "sound_share_min": 0.40},
        audio_slice_fn=lambda _s, _e: "AAAA", requester=_req,
    )
    assert set(r_st.keys()) == {0, 1}

    # 5) Lowering margin_short=0.70 drops cue 1 from query set
    r_ms = review_s3_wide_astra(
        cues_meta=cues_meta, posteriors=post, classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "runs": 1, "max_lines": 4, "margin_long": 0.75, "margin_short": 0.70, "short_threshold_s": 0.85, "sound_share_min": 0.40},
        audio_slice_fn=lambda _s, _e: "AAAA", requester=_req,
    )
    assert r_ms == {}


def test_clause_split_stage_note_space_breaks_and_three_clause_aba() -> None:
    """Verify norm_key strips stage notes, phrase_clauses splits non-Latin spaces, and A|B|A witness split succeeds."""
    from src.autoslice.manual_lane.single_vod_clause_split import assign_clause_speakers_single_vod

    assert norm_key("对，（笑）这样子啊，对") == "对这样子啊对"
    assert norm_key(norm_key("对，（笑）这样子啊，对")) == "对这样子啊对"
    for tricky in ("C\u00b8", "\u0130", "((笑))", "A\u00a0B"):
        assert norm_key(norm_key(tricky)) == norm_key(tricky)
    assert [c[0] for c in phrase_clauses("没有钱啊 没有钱了 没有钱")] == ["没有钱啊", "没有钱了", "没有钱"]
    assert [c[0] for c in phrase_clauses("0.06也有可能 我这个")] == ["0.06也有可能", "我这个"]
    assert [c[0] for c in phrase_clauses("hello world")] == ["hello world"]
    assert [c[0] for c in phrase_clauses("hello  world")] == ["hello  world"]
    assert phrase_clauses("真的吗？ 是的") == [("真的吗？", False, False), ("是的", True, True)]

    # 3-clause A|B|A turn must NOT be vetoed by 2-piece BIC bug
    w_segs = {
        "mai": [
            {"start_ms": 0, "end_ms": 500, "speaker": "S0", "text": "就是"},
            {"start_ms": 500, "end_ms": 1100, "speaker": "S1", "text": "好像"},
            {"start_ms": 1100, "end_ms": 2500, "speaker": "S0", "text": "最后发现越来越讨厌"},
        ]
    }
    g_models = {"mai": {"S0": (np.array([0.96, 0.04]), 0.85), "S1": (np.array([0.04, 0.96]), 0.85)}}
    assigned = assign_clause_speakers_single_vod(
        text="就是，好像，最后发现越来越讨厌",
        start_ms=0,
        end_ms=2500,
        whole_posterior=np.array([0.75, 0.25]),
        participants=["李豆沙", "雾深Girimi"],
        witness_segments=w_segs,
        group_models=g_models,
    )
    assert [a.speaker for a in assigned] == ["李豆沙", "雾深Girimi", "李豆沙"]


def test_r4_verify_astra_split_no_fallthrough_and_nonfinite_thresholds() -> None:
    """Split replies with 其他/disagreement/mixed-mode NEVER fall through to whole-line ADOPT_SPEAKER; NaN/Inf cfg safe."""
    from src.autoslice.manual_lane.single_vod_astra import (
        _has_internal_hard_punct,
        decide_astra_adopt,
        decide_s3_abstention,
        verify_and_adopt_astra_reply,
    )

    # 1) split=True with clause_speakers containing 其他/听不出 must REJECT (not adopt whole speaker)
    for bad_cls in ("其他", "听不出"):
        v, p = verify_and_adopt_astra_reply(
            "你好，外放NPC声音",
            [{"actual_heard": "你好外放NPC声音", "match_status": "exact", "speaker": "李豆沙", "split": True, "clause_speakers": ["李豆沙", bad_cls]}],
            ["李豆沙", "礼墨Sumi"],
        )
        assert (v, p) == ("REJECT_KEEP_S0", "")

    # 2) Two runs disagree on clause_speakers while carrying same schema-required speaker -> REJECT
    v_dis, p_dis = verify_and_adopt_astra_reply(
        "你好，对的",
        [
            {"actual_heard": "你好对的", "match_status": "exact", "speaker": "李豆沙", "split": True, "clause_speakers": ["李豆沙", "礼墨Sumi"]},
            {"actual_heard": "你好对的", "match_status": "exact", "speaker": "李豆沙", "split": True, "clause_speakers": ["礼墨Sumi", "李豆沙"]},
        ],
        ["李豆沙", "礼墨Sumi"],
    )
    assert (v_dis, p_dis) == ("REJECT_KEEP_S0", "")

    # 3) Run 1 says split=True, Run 2 says split=False -> REJECT
    v_mix, p_mix = verify_and_adopt_astra_reply(
        "你好，对的",
        [
            {"actual_heard": "你好对的", "match_status": "exact", "speaker": "李豆沙", "split": True, "clause_speakers": ["李豆沙", "礼墨Sumi"]},
            {"actual_heard": "你好对的", "match_status": "exact", "speaker": "李豆沙", "split": False, "clause_speakers": []},
        ],
        ["李豆沙", "礼墨Sumi"],
    )
    assert (v_mix, p_mix) == ("REJECT_KEEP_S0", "")

    # 4) Malformed string clause_speakers -> REJECT
    v_str, p_str = verify_and_adopt_astra_reply(
        "你好，对的",
        [{"actual_heard": "你好对的", "match_status": "exact", "speaker": "李豆沙", "split": True, "clause_speakers": "李豆"}],
        ["李豆沙", "礼墨Sumi"],
    )
    assert (v_str, p_str) == ("REJECT_KEEP_S0", "")

    # 5) Non-finite thresholds degrade safely to defaults without OverflowError or NaN distortion
    assert decide_s3_abstention(False, 1000, 0.80, False, False, False, margin_long=float("nan")) == "KEEP_S0"
    assert decide_s3_abstention(False, 1000, 0.80, False, False, False, short_threshold_s=float("inf")) == "KEEP_S0"
    assert decide_astra_adopt(True, False, True, False, 0.50, False, True, sound_share_min=float("nan")) == "ADOPT_SPEAKER"
    assert not _has_internal_hard_punct("有人了没有？（笑）")
    assert _has_internal_hard_punct("真的吗？是的（笑）")


def test_r4_stage_notes_clause_split_spacing_tiny_span_and_cross_clip_vocative() -> None:
    """Nested stage notes, notes with commas/spaces, spacing preservation, 1ms spans, cross-clip vocative & l2 inf."""
    from src.autoslice.manual_lane.single_vod_clause_split import assign_clause_speakers_single_vod

    # Nested stage notes stripped cleanly & idempotently
    assert norm_key("(外(内))你好") == "你好"
    assert norm_key("（笑（大笑））测试") == "测试"
    for s in ("（哈哈，笑死）真的吗？是的", "（哈哈 笑死）你好", "有人了没有？（笑）", "真的吗？（笑）是的", "(外，(内，))你好，世界"):
        clauses = phrase_clauses(s)
        assert "".join(norm_key(c[0]) for c in clauses) == norm_key(s)
    assert [c[0] for c in phrase_clauses("（哈哈，笑死）真的吗？是的")] == ["（哈哈，笑死）真的吗？", "是的"]
    assert [c[0] for c in phrase_clauses("有人了没有？（笑）")] == ["有人了没有？（笑）"]

    g_models = {"mai": {"S0": (np.array([0.96, 0.04]), 0.90), "S1": (np.array([0.04, 0.96]), 0.90)}}
    # Stage note with comma is never torn apart
    res_note = assign_clause_speakers_single_vod(
        text="（哈哈，笑死）真的吗？是的",
        start_ms=0,
        end_ms=1500,
        whole_posterior=np.array([0.70, 0.30]),
        participants=["李豆沙", "礼墨Sumi"],
        witness_segments={"mai": [{"start_ms": 0, "end_ms": 900, "speaker": "S0", "text": "真的吗"}, {"start_ms": 900, "end_ms": 1500, "speaker": "S1", "text": "是的"}]},
        group_models=g_models,
    )
    assert [(a.text, a.speaker) for a in res_note] == [("（哈哈，笑死）真的吗？", "李豆沙"), ("是的", "礼墨Sumi")]

    # Merging space-separated clauses preserves original spacing
    res_sp = assign_clause_speakers_single_vod(
        text="没有钱啊 没有钱了，是的",
        start_ms=0,
        end_ms=2000,
        whole_posterior=np.array([0.70, 0.30]),
        participants=["李豆沙", "礼墨Sumi"],
        witness_segments={"mai": [{"start_ms": 0, "end_ms": 1300, "speaker": "S0", "text": "没有钱啊没有钱了"}, {"start_ms": 1300, "end_ms": 2000, "speaker": "S1", "text": "是的"}]},
        group_models=g_models,
    )
    assert [(a.text, a.speaker) for a in res_sp] == [("没有钱啊 没有钱了，", "李豆沙"), ("是的", "礼墨Sumi")]

    # 1ms cue never produces zero-duration segments
    res_tiny = assign_clause_speakers_single_vod(
        text="就是，好像，最后发现越来越讨厌",
        start_ms=0,
        end_ms=1,
        whole_posterior=np.array([0.75, 0.25]),
        participants=["李豆沙", "雾深Girimi"],
        witness_segments={"mai": [{"start_ms": 0, "end_ms": 1, "speaker": "S0", "text": "就是"}, {"start_ms": 0, "end_ms": 1, "speaker": "S1", "text": "好像"}, {"start_ms": 0, "end_ms": 1, "speaker": "S0", "text": "最后发现越来越讨厌"}]},
        group_models=g_models,
    )
    assert all(a.end_ms > a.start_ms for a in res_tiny)

    # Cross-clip timestamp reset never leaks vocative binding across clips
    d = 8
    u0, u1, u2 = np.eye(d)[0], np.eye(d)[1], np.eye(d)[2]
    g_out = solve_single_vod_vmf_graph(
        emb=np.vstack([u0, u1, u2]),
        u_graph=np.array([[0.95, 0.025, 0.025], [0.05, 0.475, 0.475], [0.05, 0.475, 0.475]]),
        starts_ms=[3000, 0, 2000],
        ends_ms=[5000, 1500, 3500],
        texts=["新嘉宾甲你过来", "普通回答一", "普通回答二"],
        classes=["李豆沙", "新嘉宾甲", "新嘉宾乙"],
        enrolled_centroids=[u0, None, None],
        clip_ids=["clipA", "clipB", "clipB"],
        entity_aliases={"李豆沙": ["李豆沙"], "新嘉宾甲": ["新嘉宾甲"], "新嘉宾乙": ["新嘉宾乙"]},
    )
    assert g_out.anchored_guests == []

    # l2_normalize handles non-finite inputs cleanly
    out_inf = l2_normalize(np.array([[np.inf, 1.0], [np.nan, 2.0], [3.0, 4.0]]))
    assert np.all(np.isfinite(out_inf)) and np.allclose(out_inf[2], [0.6, 0.8])
