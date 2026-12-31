"""Standalone Single-VOD (N=1) Speaker Attribution: Module A + Module B.

Pure Python stdlib + numpy (OCI3 ``venv-main`` safe, zero scipy/sklearn/icontract
hard dependency, zero multi-VOD imports).

Implements:
- Module A.1: Speaker-orthogonal Huber centering + heteroscedastic LLR cone attenuation.
- Module A.2: Hierarchical open-set peer cone posteriors (strict mass conservation,
  un-smeared ``other_mass`` for downstream guest discovery).
- Module A.3: Cold-start / zero-label ``SoloVoiceAnchor`` with rank-1 orthogonal Huber
  centering + AS-Norm cohort scoring.
- Module B.1: Semi-enrolled damped spherical vMF EM.
- Module B.2: ``empty``-absorbing unbiased entity binding with empirical speaking prior
  and acoustic-over-lexical gating (zero 3rd-person self-reference penalty).
- Module B.3: Exact ``O(T K^3)`` ``K^2`` turn-memory CRF Forward-Backward (OVL-free,
  deadlock-free) with ABA flank continuity potential.
"""
from __future__ import annotations

import itertools
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from .single_vod_clause_split import (
    estimate_voice_group_posteriors,
    extract_multi_engine_witness_groups,
    icontract,
    norm_key,
    soft_voice_group_potentials,
)
from .single_vod_types import WitnessSegment

from .single_vod_features import (
    SoloVoiceAnchor as SoloVoiceAnchor,
    _expit as _expit,
    _logsumexp as _logsumexp,
    _softmax as _softmax,
    _speaker_basis_orth as _speaker_basis_orth,
    _subspace_orth_ok as _subspace_orth_ok,
    _valid_obs_mask as _valid_obs_mask,
    attenuate_llr_cone as attenuate_llr_cone,
    attenuate_llr_cone_zero_bias as attenuate_llr_cone_zero_bias,
    degradation_cues as degradation_cues,
    l2_normalize as l2_normalize,
    orthogonal_huber_center as orthogonal_huber_center,
    pool_chunks_to_cues as pool_chunks_to_cues,
    score_zero_label_solo_anchor as score_zero_label_solo_anchor,
)

_EPS = 1e-9

# --------------------------------------------------------------------------- Module A.2


@icontract.require(lambda epsilon_smooth: 0.0 <= epsilon_smooth <= 1.0)
@icontract.ensure(
    lambda result: (
        np.all(np.isfinite(result[0]))
        and np.all(np.isfinite(result[1]))
        and np.allclose(np.sum(result[0], axis=1), 1.0, atol=1e-6)
        and np.allclose(np.sum(result[1], axis=1), 1.0, atol=1e-6)
    )
)
def hierarchical_open_set_posteriors(
    host_llr: np.ndarray,
    non_host_logits: np.ndarray,
    other_logit: np.ndarray,
    *,
    non_host_priors: np.ndarray | None = None,
    kappa_mc: np.ndarray | float = 1.0,
    epsilon_smooth: float = 0.15,
) -> tuple[np.ndarray, np.ndarray]:
    """Mass-conserving two-stage open-set posteriors (Module A.2).

    Returns ``(p_all, u_graph)``:
    - ``p_all``: shape ``(T, 1 + G + 1)`` for ``[host, guest_1..G, c_other]``.
      Strictly satisfies ``p_all[:, 0] == expit(host_llr)`` and ``sum == 1.0``.
      ``other_mass`` is NOT smeared back into named guest probabilities.
    - ``u_graph``: shape ``(T, 1 + max(G, 1))`` closed-set unary probabilities
      for the confirmed roster graph, smoothing only ``epsilon_smooth`` of
      ``other_mass`` across enrolled guests (or passing ``1 - p_host`` directly
      when ``G == 0``).
    """
    h_llr = np.asarray(host_llr, dtype=np.float64).reshape(-1)
    t_len = h_llr.shape[0]
    p_host = np.clip(_expit(h_llr), 1e-7, 1.0 - 1e-7)
    p_non_host = 1.0 - p_host

    nh = np.asarray(non_host_logits, dtype=np.float64)
    if nh.ndim == 1:
        nh = nh.reshape(t_len, -1)
    g_cnt = nh.shape[1]
    oth = np.asarray(other_logit, dtype=np.float64).reshape(t_len, 1)

    if g_cnt == 0:
        p_all = np.stack([p_host, p_non_host], axis=1)
        u_graph = p_all.copy()
        return p_all, u_graph

    raw_nh = np.concatenate([nh, oth], axis=1)  # (T, G + 1)
    mean_nh = np.mean(raw_nh, axis=1, keepdims=True)
    kmc = np.asarray(kappa_mc, dtype=np.float64)
    if kmc.ndim == 0:
        kmc_col = np.full((t_len, 1), max(float(kmc), 1e-4), dtype=np.float64)
    else:
        kmc_col = np.maximum(kmc.reshape(t_len, 1), 1e-4)

    if non_host_priors is None:
        pri = np.full((1, g_cnt + 1), 1.0 / (g_cnt + 1), dtype=np.float64)
    else:
        pri = np.asarray(non_host_priors, dtype=np.float64).reshape(1, g_cnt + 1)
        pri = np.maximum(pri, 1e-6)
        pri = pri / np.sum(pri, axis=1, keepdims=True)

    l_nh = np.log(pri) + kmc_col * (raw_nh - mean_nh)
    q_nh = _softmax(l_nh, axis=1)
    p_nh = p_non_host[:, None] * q_nh
    p_all = np.concatenate([p_host[:, None], p_nh], axis=1)
    p_all = p_all / np.maximum(np.sum(p_all, axis=1, keepdims=True), _EPS)

    # Closed-set graph distribution: retain named-guest sharpness, smooth only epsilon_smooth of other_mass.
    p_guests = p_all[:, 1 : 1 + g_cnt]
    p_other = p_all[:, 1 + g_cnt : 2 + g_cnt]
    g_sum = np.sum(p_guests, axis=1, keepdims=True)
    g_rel = np.where(g_sum > 1e-9, p_guests / np.maximum(g_sum, 1e-9), 1.0 / g_cnt)
    u_guests = (1.0 - epsilon_smooth) * (p_guests + p_other * g_rel) + epsilon_smooth * (
        p_guests + p_other / float(g_cnt)
    )
    u_graph = np.concatenate([p_host[:, None], u_guests], axis=1)
    u_graph = u_graph / np.maximum(np.sum(u_graph, axis=1, keepdims=True), _EPS)
    return p_all, u_graph



# --------------------------------------------------------------------------- Module B.1


@icontract.require(lambda kappa, eps_out, n_iter: kappa > 0.0 and 0.0 <= eps_out < 0.5 and n_iter >= 1)
@icontract.ensure(
    lambda emb, result: (
        result[0].shape[0] == np.asarray(emb).shape[0]
        and np.all(np.isfinite(result[0]))
        and np.allclose(np.sum(result[0], axis=1), 1.0, atol=1e-6)
    )
)
def run_damped_vmf_em(
    emb: np.ndarray,
    init_probs: np.ndarray,
    dur_s: np.ndarray,
    *,
    enrolled_centroids: Sequence[np.ndarray | None] | None = None,
    has_obs: np.ndarray | None = None,
    kappa: float = 9.5,
    eps_out: float = 0.05,
    nu_host: float = 6.0,
    nu_enrolled: float = 4.0,
    n_iter: int = 5,
) -> tuple[np.ndarray, np.ndarray]:
    """Semi-enrolled damped spherical vMF EM (Module B.1).

    Returns ``(gamma_post, mu_centroids)``.
    """
    raw_e = np.asarray(emb, dtype=np.float64)
    p0 = np.clip(np.asarray(init_probs, dtype=np.float64), 1e-6, 1.0)
    p0 = p0 / np.sum(p0, axis=1, keepdims=True)
    t_len, k_cnt = p0.shape
    d_dim = raw_e.shape[1]
    if t_len == 0:
        return p0, np.zeros((k_cnt, d_dim), dtype=np.float64)

    obs_mask = _valid_obs_mask(raw_e, has_obs)
    e = np.where(obs_mask[:, None], l2_normalize(raw_e), 0.0)

    d_w = np.maximum(np.asarray(dur_s, dtype=np.float64).reshape(-1), 0.05)
    rel_w = d_w / (d_w + 0.80)

    mu_prior = np.zeros((k_cnt, d_dim), dtype=np.float64)
    nu = np.zeros(k_cnt, dtype=np.float64)
    has_prior = [False] * k_cnt
    if enrolled_centroids is not None:
        for k in range(min(k_cnt, len(enrolled_centroids))):
            c = enrolled_centroids[k]
            if c is not None and np.asarray(c).size == d_dim and float(np.linalg.norm(c)) > _EPS:
                mu_prior[k] = l2_normalize(np.asarray(c, dtype=np.float64).reshape(1, -1))[0]
                nu[k] = nu_host if k == 0 else nu_enrolled
                has_prior[k] = True

    if not np.any(obs_mask):
        return p0, mu_prior

    mu = mu_prior.copy()
    obs_idx = np.where(obs_mask)[0]
    if not has_prior[0]:
        long_i = np.where(obs_mask & (d_w >= 0.9))[0]
        idx0 = long_i if len(long_i) else obs_idx
        v0 = (rel_w[idx0] * p0[idx0, 0]) @ e[idx0]
        mu[0] = v0 / max(float(np.linalg.norm(v0)), _EPS)
    if k_cnt >= 2 and not all(has_prior[1:]):
        cand = np.where(obs_mask & (p0[:, 0] < 0.48) & (d_w >= 0.85))[0]
        if len(cand) < k_cnt - 1:
            cand = obs_idx[np.argsort(p0[obs_idx, 0])[: max(k_cnt - 1, min(len(obs_idx), 6))]]
        chosen = [mu[0]] + [mu[k] for k in range(1, k_cnt) if has_prior[k]]
        for k in range(1, k_cnt):
            if has_prior[k]:
                continue
            if len(cand) > 0:
                max_sim = np.max(np.column_stack([e[cand] @ c for c in chosen]), axis=1)
                mu[k] = e[cand[int(np.argmin(max_sim))]].copy()
                chosen.append(mu[k])
            else:
                mu[k] = -mu[0]

    log_p0 = np.log(np.clip(p0, 1e-6, 1.0))
    log_eps = math.log(max(eps_out, 1e-6))
    w_vmf = 0.55 if all(has_prior[1:]) else 0.75
    gamma = p0.copy()

    for _ in range(n_iter):
        cos = e @ mu.T
        vmf_ll = np.logaddexp(kappa * rel_w[:, None] * cos, log_eps)
        vmf_ll -= _logsumexp(vmf_ll, axis=1, keepdims=True)
        if np.any(~obs_mask):
            vmf_ll = np.where(obs_mask[:, None], vmf_ll, 0.0)
        gamma = _softmax(log_p0 + w_vmf * vmf_ll, axis=1)
        clean_w = np.where(
            obs_mask,
            np.where((d_w >= 0.70) & (np.max(cos, axis=1) > 0.15), rel_w, 0.10 * rel_w),
            0.0,
        )
        for k in range(k_cnt):
            v_k = (gamma[:, k] * clean_w) @ e + nu[k] * mu_prior[k]
            nrm = float(np.linalg.norm(v_k))
            if nrm > _EPS:
                mu[k] = v_k / nrm
    cos = e @ mu.T
    vmf_ll = np.logaddexp(kappa * rel_w[:, None] * cos, log_eps)
    vmf_ll -= _logsumexp(vmf_ll, axis=1, keepdims=True)
    if np.any(~obs_mask):
        vmf_ll = np.where(obs_mask[:, None], vmf_ll, 0.0)
    return _softmax(log_p0 + w_vmf * vmf_ll, axis=1), mu


# --------------------------------------------------------------------------- Module B.2


_SELF_ID_PATTERNS = (
    re.compile(r"(?:我是|我叫|我就是)([^\s，,。！？!?]{1,6})"),
    re.compile(r"([^\s，,。！？!?]{1,6})(?:是我|在此|本人)"),
)


@icontract.ensure(lambda entity_aliases, result: set(result[0].keys()) == set(entity_aliases.keys()) and set(result[1].keys()) == set(entity_aliases.keys()))
def extract_lexical_mentions(
    texts: Sequence[str],
    starts_ms: Sequence[int],
    ends_ms: Sequence[int],
    entity_aliases: Mapping[str, Sequence[str]],
    *,
    voc_gap_s: float = 1.8,
) -> tuple[dict[str, list[int]], dict[str, list[tuple[int, int]]]]:
    """Extract Pass-1 lexical signals ONLY: explicit self-ID and 2nd-person vocative handoff.

    Strictly omits 3rd-person self-reference penalties (``psi_3rd == 0``).
    """
    t_self: dict[str, list[int]] = {e: [] for e in entity_aliases}
    t_voc: dict[str, list[tuple[int, int]]] = {e: [] for e in entity_aliases}

    alias_norm: dict[str, list[str]] = {
        e: sorted({norm_key(a) for a in aliases if len(norm_key(a)) >= 2}, key=len, reverse=True)
        for e, aliases in entity_aliases.items()
    }
    n = len(texts)
    for t in range(n):
        raw = str(texts[t] or "").strip()
        rk = norm_key(raw)
        if not rk:
            continue
        # 1. Explicit self-ID
        self_here: set[str] = set()
        for pat in _SELF_ID_PATTERNS:
            for m in pat.finditer(raw):
                mk = norm_key(m.group(1))
                for ent, als in alias_norm.items():
                    if any(a == mk or (len(a) >= 2 and a in mk) for a in als):
                        t_self[ent].append(t)
                        self_here.add(ent)
        # 2. 2nd-person vocative handoff (t -> t+1 within voc_gap_s), excluding self-ID at t
        if t + 1 < n:
            gap_s = max(0.0, (int(starts_ms[t + 1]) - int(ends_ms[t])) / 1000.0)
            if gap_s <= voc_gap_s:
                for ent, als in alias_norm.items():
                    if ent in self_here:
                        continue
                    if any(rk.startswith(a) or rk.endswith(a) or (a + "你") in rk for a in als):
                        t_voc[ent].append((t, t + 1))
    return t_self, t_voc


@icontract.ensure(lambda entity_names, k_cnt, result: len(result) == len(entity_names) and all(len(v) == k_cnt + 1 for v in result.values()))
def bind_open_set_entities(
    entity_names: Sequence[str],
    p_ac: np.ndarray,
    t_self: Mapping[str, Sequence[int]],
    t_voc: Mapping[str, Sequence[tuple[int, int]]],
    *,
    k_cnt: int,
    w_self: float = 2.2,
    w_voc: float = 1.6,
    max_exact_entities: int = 10,
) -> dict[str, np.ndarray]:
    """``empty``-absorbing entity binding with empirical speaking prior (Module B.2).

    Returns ``{entity: probs_over_[k=0..K-1, empty]}`` summing to 1.0 per entity.
    Uses empirical speaking prior ``clip(mean_t P_ac(t, k), 0.05, 0.90)`` (never uniform ``1/K``),
    and ``W(e, empty) = 0.0`` so unmentioned/absent entities absorb into ``empty``.
    """
    ents = list(entity_names)[:max_exact_entities]
    if not ents:
        return {}
    p = np.clip(np.asarray(p_ac, dtype=np.float64), 1e-6, 1.0)
    if p.shape[0] == 0:
        prior_vec = np.zeros(k_cnt + 1, dtype=np.float64)
        prior_vec[-1] = 1.0
        return {e: prior_vec.copy() for e in ents}

    p_bar = np.clip(np.mean(p, axis=0), 0.05, 0.90)
    score_mat = np.zeros((len(ents), k_cnt + 1), dtype=np.float64)  # last col = empty (score 0)

    for ei, ent in enumerate(ents):
        for k in range(k_cnt):
            s_val = 0.0
            for t in t_self.get(ent, ()):
                if 0 <= t < p.shape[0]:
                    s_val += w_self * math.log(max(float(p[t, k]), 1e-4) / float(p_bar[k]))
            for t0, t1 in t_voc.get(ent, ()):
                if 0 <= t0 < p.shape[0] and 0 <= t1 < p.shape[0]:
                    # Caller at t0 is NOT k, responder at t1 IS k
                    not_k = max(1.0 - float(p[t0, k]), 1e-4)
                    is_k = max(float(p[t1, k]), 1e-4)
                    s_val += w_voc * (
                        0.5 * math.log(not_k / max(1.0 - float(p_bar[k]), 0.05))
                        + math.log(is_k / float(p_bar[k]))
                    )
            score_mat[ei, k] = s_val

    # Exact enumeration over injective assignments (with empty = k_cnt reusable) when small
    m = len(ents)
    if m <= 6 and k_cnt <= 5:
        assigns = [c for c in itertools.product(range(k_cnt + 1), repeat=m) if len([x for x in c if x < k_cnt]) == len({x for x in c if x < k_cnt})]
        w_norm = _softmax(np.asarray([sum(float(score_mat[i, c[i]]) for i in range(m)) for c in assigns], dtype=np.float64), axis=0)
        out: dict[str, np.ndarray] = {}
        for i, ent in enumerate(ents):
            marg = np.zeros(k_cnt + 1, dtype=np.float64)
            for idx_a, comb in enumerate(assigns):
                marg[comb[i]] += float(w_norm[idx_a])
            out[ent] = marg / max(float(np.sum(marg)), _EPS)
        return out
    return {ent: _softmax(score_mat[i], axis=0) for i, ent in enumerate(ents)}


@icontract.ensure(lambda p_ac, result: result.shape == (np.asarray(p_ac).shape[0],) and np.all((result >= 0.0) & (result <= 1.0)))
def acoustic_lexical_gate(p_ac: np.ndarray, low: float = 0.62, high: float = 0.86) -> np.ndarray:
    """Acoustic-over-lexical gate ``g_ac in [0, 1]``: strictly 0 when ``max P_ac >= high``."""
    mx = np.max(np.asarray(p_ac, dtype=np.float64), axis=1)
    return np.clip((high - mx) / max(high - low, 1e-6), 0.0, 1.0)


# --------------------------------------------------------------------------- Module B.3


@icontract.ensure(
    lambda u_unary, result: (
        result.shape == np.asarray(u_unary).shape
        and np.all(np.isfinite(result))
        and (result.shape[0] == 0 or np.allclose(np.sum(result, axis=1), 1.0, atol=1e-6))
    )
)
def solve_turn_memory_k2_crf(
    u_unary: np.ndarray,
    psi_pair: np.ndarray,
    psi_aba: np.ndarray | None = None,
) -> np.ndarray:
    """Exact ``O(T K^3)`` Forward-Backward on a ``K^2`` turn-memory CRF (Module B.3).

    Args:
        u_unary: ``(T, K)`` log-unary potentials.
        psi_pair: ``(T - 1, K, K)`` pairwise log-potentials ``psi_pair[t, z_t, z_{t+1}]``.
        psi_aba: optional ``(T - 2, K, K, K)`` 2nd-order log-potentials
            ``psi_aba[t, z_t, z_{t+1}, z_{t+2}]`` (zero when omitted).

    Returns:
        ``(T, K)`` exact marginal posteriors summing to 1.0 per time step.
    """
    u = np.asarray(u_unary, dtype=np.float64)
    if u.ndim != 2:
        raise ValueError("u_unary must be 2-D (T, K)")
    t_len, k_cnt = u.shape
    if t_len == 0:
        return np.zeros((0, k_cnt), dtype=np.float64)
    if t_len == 1:
        return _softmax(u, axis=1)

    pair = np.asarray(psi_pair, dtype=np.float64)
    if pair.shape != (t_len - 1, k_cnt, k_cnt):
        raise ValueError(f"psi_pair shape {pair.shape} != {(t_len - 1, k_cnt, k_cnt)}")

    if t_len == 2:
        # Exact joint over (z_0, z_1)
        joint = u[0][:, None] + pair[0] + u[1][None, :]
        joint = joint - float(_logsumexp(joint.reshape(-1), axis=0))
        p_joint = np.exp(joint)
        p0 = np.sum(p_joint, axis=1)
        p1 = np.sum(p_joint, axis=0)
        return np.stack([p0 / np.sum(p0), p1 / np.sum(p1)], axis=0)

    aba = (
        np.zeros((t_len - 2, k_cnt, k_cnt, k_cnt), dtype=np.float64)
        if psi_aba is None
        else np.asarray(psi_aba, dtype=np.float64)
    )
    if aba.shape != (t_len - 2, k_cnt, k_cnt, k_cnt):
        raise ValueError(f"psi_aba shape {aba.shape} != {(t_len - 2, k_cnt, k_cnt, k_cnt)}")

    # State at edge s in {0..T-2} is pair (z_s, z_{s+1}) in K x K.
    n_edges = t_len - 1
    alpha = np.full((n_edges, k_cnt, k_cnt), -np.inf, dtype=np.float64)
    beta = np.zeros((n_edges, k_cnt, k_cnt), dtype=np.float64)

    # Edge 0: (z_0, z_1)
    alpha[0] = u[0][:, None] + pair[0] + u[1][None, :]
    for s in range(1, n_edges):
        # Forward message from (i, j) at edge s-1 to (j, l) at edge s
        trans = alpha[s - 1][:, :, None] + aba[s - 1] + pair[s][None, :, :] + u[s + 1][None, None, :]
        alpha[s] = _logsumexp(trans, axis=0)

    # Backward pass
    for s in range(n_edges - 2, -1, -1):
        # Backward message summing over next state l
        rhs = aba[s] + pair[s + 1][None, :, :] + u[s + 2][None, None, :] + beta[s + 1][None, :, :]
        beta[s] = _logsumexp(rhs, axis=2)

    log_z = float(_logsumexp((alpha[0] + beta[0]).reshape(-1), axis=0))
    marginals = np.zeros((t_len, k_cnt), dtype=np.float64)
    # t = 0 from edge 0 summing over z_1
    log_p0 = _logsumexp(alpha[0] + beta[0], axis=1) - log_z
    marginals[0] = np.exp(log_p0)
    # t = 1..T-1 from edge t-1 summing over z_{t-1}
    for t in range(1, t_len):
        log_pt = _logsumexp(alpha[t - 1] + beta[t - 1], axis=0) - log_z
        marginals[t] = np.exp(log_pt)

    marginals = marginals / np.maximum(np.sum(marginals, axis=1, keepdims=True), _EPS)
    return marginals


# --------------------------------------------------------------------------- Unified Solver


@dataclass
class SingleVodGraphOutput:
    """Output of the single-VOD acoustic + vMF EM + K^2 turn-memory CRF solver."""

    posteriors: np.ndarray        # (T, K) closed-set CRF marginals
    vmf_posteriors: np.ndarray    # (T, K) post-EM acoustic posteriors
    labels: list[str]             # argmax speaker name per cue
    margins: np.ndarray           # (T,) top1 - top2 posterior margin
    entity_bindings: dict[str, np.ndarray]
    prototypes: np.ndarray | None = None
    clip_group_models: dict[str, dict[str, dict[str, tuple[np.ndarray, float]]]] = field(default_factory=dict)
    anchored_guests: list[str] = field(default_factory=list)


_QA_Q_RE = re.compile(r"[？?吗呢吧嘛呀啊]$")
_QA_R_RE = re.compile(r"^(?:嗯+|啊+|哦+|噢+|对+|是+|好+|行+|可以|没问题|不是|没有|不+|哈+)")


def _build_pairwise_and_aba_potentials(
    emb: np.ndarray,
    s_arr: np.ndarray,
    e_arr: np.ndarray,
    dur_s: np.ndarray,
    texts: Sequence[str],
    k_cnt: int,
    w_groups: list[str],
    clip_ids: list[str],
    same_turn_bonus: float,
    witness_same_bonus: float,
    aba_strength: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Construct clip-isolated Q&A/same-turn pairwise potentials and 2nd-order ABA flank potentials."""
    t_len = len(dur_s)
    psi_pair = np.zeros((max(0, t_len - 1), k_cnt, k_cnt), dtype=np.float64)
    eye_k = np.eye(k_cnt, dtype=np.float64)
    e_norm = l2_normalize(np.asarray(emb, dtype=np.float64))
    for t in range(t_len - 1):
        if clip_ids[t] != clip_ids[t + 1]:
            continue
        gap_s = max(0.0, (s_arr[t + 1] - e_arr[t]) / 1000.0)
        t1, t2 = str(texts[t] or "").strip(), str(texts[t + 1] or "").strip()
        stay = 0.0
        if gap_s <= 1.5 and _QA_Q_RE.search(t1) and _QA_R_RE.search(t2):
            stay -= 1.15 * math.exp(-gap_s / 1.0)
        elif (
            gap_s <= 0.25
            and not _QA_Q_RE.search(t1)
            and dur_s[t] >= 0.8
            and dur_s[t + 1] >= 0.8
            and float(e_norm[t] @ e_norm[t + 1]) > 0.55
        ):
            stay += same_turn_bonus * math.exp(-gap_s / 0.30)
        if w_groups[t] and w_groups[t + 1]:
            delta = witness_same_bonus if w_groups[t] == w_groups[t + 1] else -0.35 * witness_same_bonus
            stay += delta * math.exp(-gap_s / 1.5)
        psi_pair[t] = stay * eye_k

    psi_aba = np.zeros((max(0, t_len - 2), k_cnt, k_cnt, k_cnt), dtype=np.float64)
    for t in range(1, t_len - 1):
        if clip_ids[t - 1] != clip_ids[t] or clip_ids[t] != clip_ids[t + 1]:
            continue
        if dur_s[t] > 0.75 or dur_s[t - 1] < 0.80 or dur_s[t + 1] < 0.80:
            continue
        gp = max(0.0, (s_arr[t] - e_arr[t - 1]) / 1000.0)
        gn = max(0.0, (s_arr[t + 1] - e_arr[t]) / 1000.0)
        if gp > 0.80 or gn > 0.80:
            continue
        s_flank = float(e_norm[t - 1] @ e_norm[t + 1])
        if s_flank <= 0.50:
            continue
        bv = aba_strength * s_flank * math.exp(-(gp + gn) / 1.0)
        for i in range(k_cnt):
            for j in range(k_cnt):
                if j != i:
                    psi_aba[t - 1, i, j, i] = bv
    return psi_pair, psi_aba


@icontract.ensure(lambda classes, result: len(result.labels) == result.posteriors.shape[0] and result.posteriors.shape[1] == len(classes))
def solve_single_vod_vmf_graph(
    emb: np.ndarray,
    u_graph: np.ndarray,
    starts_ms: Sequence[int],
    ends_ms: Sequence[int],
    texts: Sequence[str],
    classes: Sequence[str],
    *,
    enrolled_centroids: Sequence[np.ndarray | None] | None = None,
    has_obs: np.ndarray | None = None,
    witness_groups: Sequence[str] | None = None,
    clip_ids: Sequence[str] | None = None,
    clip_witness_segments: Mapping[str, Mapping[str, Sequence[WitnessSegment]]] | None = None,
    entity_aliases: Mapping[str, Sequence[str]] | None = None,
    same_turn_bonus: float = 0.55,
    witness_same_bonus: float = 0.45,
    aba_strength: float = 0.85,
) -> SingleVodGraphOutput:
    """Run Module B (vMF EM + unbiased entity binding + dual-witness soft-binding + K^2 CRF)."""
    t_len = len(texts)
    k_cnt = len(classes)
    if t_len == 0:
        empty = np.zeros((0, k_cnt), dtype=np.float64)
        return SingleVodGraphOutput(empty, empty, [], np.zeros((0,), dtype=np.float64), {})

    s_arr = np.asarray(starts_ms, dtype=np.float64)
    e_arr = np.asarray(ends_ms, dtype=np.float64)
    dur_s = np.maximum((e_arr - s_arr) / 1000.0, 0.05)
    c_ids = [str(c) for c in clip_ids] if clip_ids is not None else ["_clip0"] * t_len

    p_vmf, protos = run_damped_vmf_em(
        emb, u_graph, dur_s, enrolled_centroids=enrolled_centroids, has_obs=has_obs
    )
    u_unary = np.log(np.clip(p_vmf, 1e-6, 1.0))

    unenrolled_idxs = [
        k for k in range(1, k_cnt)
        if enrolled_centroids is None or k >= len(enrolled_centroids) or enrolled_centroids[k] is None
    ]
    anchored: set[str] = {str(classes[k]) for k in range(1, k_cnt) if k not in unenrolled_idxs}

    bindings: dict[str, np.ndarray] = {}
    if entity_aliases:
        t_self, t_voc_raw = extract_lexical_mentions(texts, starts_ms, ends_ms, entity_aliases)
        t_voc = {
            ent: [(t0, t1) for t0, t1 in pairs if 0 <= t0 < t_len and 0 <= t1 < t_len and c_ids[t0] == c_ids[t1]]
            for ent, pairs in t_voc_raw.items()
        }
        bindings = bind_open_set_entities(list(entity_aliases.keys()), p_vmf, t_self, t_voc, k_cnt=k_cnt)
        # Align free unenrolled guest vMF clusters to pragmatically bound roster entities
        if len(unenrolled_idxs) >= 2 and len(unenrolled_idxs) <= 5:
            best_perm = tuple(unenrolled_idxs)
            best_sc = sum(
                math.log(max(float(bindings[str(classes[k])][k]), 1e-6))
                for k in unenrolled_idxs
                if str(classes[k]) in bindings and float(bindings[str(classes[k])][-1]) < 0.5
            )
            for perm in itertools.permutations(unenrolled_idxs):
                sc = sum(
                    math.log(max(float(bindings[str(classes[k])][src_k]), 1e-6))
                    for k, src_k in zip(unenrolled_idxs, perm, strict=True)
                    if str(classes[k]) in bindings and float(bindings[str(classes[k])][-1]) < 0.5
                )
                if sc > best_sc + 1e-6:
                    best_sc = sc
                    best_perm = perm
            if best_perm != tuple(unenrolled_idxs):
                col_map = list(range(k_cnt))
                for dst_k, src_k in zip(unenrolled_idxs, best_perm, strict=True):
                    col_map[dst_k] = src_k
                p_vmf = p_vmf[:, col_map]
                u_unary = u_unary[:, col_map]
                protos = protos[col_map]
                inv_map = {src_k: dst_k for dst_k, src_k in enumerate(col_map)}
                for ent, bp in list(bindings.items()):
                    new_bp = np.zeros_like(bp)
                    for old_k, new_k in inv_map.items():
                        new_bp[new_k] = bp[old_k]
                    new_bp[-1] = bp[-1]
                    bindings[ent] = new_bp
        for k in unenrolled_idxs:
            cname = str(classes[k])
            if cname in bindings and float(bindings[cname][-1]) < 0.5 and float(bindings[cname][k]) >= 0.45:
                anchored.add(cname)
        g_ac = acoustic_lexical_gate(p_vmf, low=0.62, high=0.86)
        for ent, bind_p in bindings.items():
            if float(bind_p[-1]) >= 0.5:
                continue
            log_bp = np.log(np.clip(bind_p[:k_cnt], 1e-4, 1.0))
            for t in t_self.get(ent, ()):
                if 0 <= t < t_len and g_ac[t] > 0.0:
                    u_unary[t] += g_ac[t] * 0.9 * log_bp
            for t0, t1 in t_voc.get(ent, ()):
                if 0 <= t0 < t_len and 0 <= t1 < t_len and c_ids[t0] == c_ids[t1] and g_ac[t1] > 0.0:
                    u_unary[t1] += g_ac[t1] * 0.7 * log_bp

    w_groups = list(witness_groups) if witness_groups is not None else [""] * t_len
    raw_pair = np.asarray(emb, dtype=np.float64)
    obs_m = _valid_obs_mask(raw_pair, has_obs)
    emb_pair = np.where(obs_m[:, None], raw_pair, 0.0)
    psi_pair, psi_aba = _build_pairwise_and_aba_potentials(
        emb_pair, s_arr, e_arr, dur_s, texts, k_cnt, w_groups, c_ids, same_turn_bonus, witness_same_bonus, aba_strength
    )
    aba_opt = psi_aba if t_len >= 3 else None
    post = solve_turn_memory_k2_crf(u_unary, psi_pair, aba_opt)

    clip_grp_models: dict[str, dict[str, dict[str, tuple[np.ndarray, float]]]] = {}
    if clip_witness_segments and k_cnt >= 2:
        by_clip: dict[str, list[int]] = defaultdict(list)
        for t, cid in enumerate(c_ids):
            by_clip[cid].append(t)
        wg_by_clip: dict[str, dict[str, list[tuple[str | None, float]]]] = {}
        for cid, idxs in by_clip.items():
            wseg = clip_witness_segments.get(cid)
            if wseg:
                wg = extract_multi_engine_witness_groups(
                    [(int(starts_ms[i]), int(ends_ms[i])) for i in idxs], wseg, texts=[str(texts[i]) for i in idxs]
                )
                if wg:
                    wg_by_clip[cid] = wg
        if wg_by_clip:
            for _ in range(2):
                u_grp = np.zeros((t_len, k_cnt), dtype=np.float64)
                for cid, wg in wg_by_clip.items():
                    ia = np.asarray(by_clip[cid], dtype=int)
                    u_grp[ia] = soft_voice_group_potentials(post[ia], dur_s[ia], wg)
                post = solve_turn_memory_k2_crf(u_unary + u_grp, psi_pair, aba_opt)
            for cid, wg in wg_by_clip.items():
                ia = np.asarray(by_clip[cid], dtype=int)
                clip_grp_models[cid] = estimate_voice_group_posteriors(post[ia], dur_s[ia], wg)

    labels = [str(classes[int(i)]) for i in np.argmax(post, axis=1)]
    margins = (np.sort(post, axis=1)[:, -1] - np.sort(post, axis=1)[:, -2]) if k_cnt >= 2 else np.ones(t_len)
    return SingleVodGraphOutput(post, p_vmf, labels, margins, bindings, protos, clip_grp_models, sorted(anchored))
