"""Standalone Single-VOD (N=1) Acoustic Feature Pooling, Huber Centering & LLR Cone.

Pure Python stdlib + numpy (OCI3 ``venv-main`` safe, zero multi-VOD imports).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from .single_vod_clause_split import icontract

_EPS = 1e-9

def _expit(x: np.ndarray) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    pos = arr >= 0.0
    out = np.empty_like(arr, dtype=np.float64)
    out[pos] = 1.0 / (1.0 + np.exp(-arr[pos]))
    ex = np.exp(arr[~pos])
    out[~pos] = ex / (1.0 + ex)
    return out


def _logsumexp(a: np.ndarray, axis: int = -1, keepdims: bool = False) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    m = np.max(arr, axis=axis, keepdims=True)
    m_safe = np.where(np.isfinite(m), m, 0.0)
    res = m_safe + np.log(np.maximum(np.sum(np.exp(arr - m_safe), axis=axis, keepdims=True), 1e-300))
    if not keepdims:
        res = np.squeeze(res, axis=axis)
    return res


def _softmax(logits: np.ndarray, axis: int = -1) -> np.ndarray:
    z = np.asarray(logits, dtype=np.float64)
    z = z - np.max(z, axis=axis, keepdims=True)
    e = np.exp(z)
    return e / np.maximum(np.sum(e, axis=axis, keepdims=True), 1e-300)


# --------------------------------------------------------------------------- Module A.1


@icontract.ensure(lambda result: np.all(np.isfinite(result)))
def l2_normalize(x: np.ndarray) -> np.ndarray:
    """Row-wise L2 normalization (idempotent on all vectors, mapping sub-epsilon/non-finite vectors to zero)."""
    raw = np.asarray(x, dtype=np.float64)
    arr = np.where(np.isfinite(raw), raw, 0.0)
    norms = np.linalg.norm(arr, axis=-1, keepdims=True)
    return np.where(np.isfinite(norms) & (norms > _EPS), arr / np.maximum(norms, _EPS), 0.0)


def _speaker_basis_orth(speaker_basis: np.ndarray | None, d: int) -> np.ndarray:
    if speaker_basis is None or np.asarray(speaker_basis).size == 0:
        return np.zeros((d, 0), dtype=np.float64)
    u = np.asarray(speaker_basis, dtype=np.float64)
    u = u[:, None] if u.ndim == 1 else (u.T if u.shape[0] != d and u.shape[1] == d else u)
    return np.linalg.qr(u, mode="reduced")[0] if (u.shape[0] == d and u.shape[1] > 0) else np.zeros((d, 0), dtype=np.float64)


def _valid_obs_mask(emb: np.ndarray, has_obs: np.ndarray | None = None) -> np.ndarray:
    """Boolean mask of rows whose raw embeddings are all-finite, non-zero, and marked observed."""
    raw = np.asarray(emb, dtype=np.float64)
    if raw.ndim != 2 or raw.shape[0] == 0:
        return np.zeros((0,), dtype=bool)
    finite = np.all(np.isfinite(raw), axis=1)
    safe = np.where(finite[:, None], raw, 0.0)
    mask = finite & (np.linalg.norm(safe, axis=1) > _EPS)
    if has_obs is not None and np.asarray(has_obs).reshape(-1).shape[0] == raw.shape[0]:
        mask = mask & np.asarray(has_obs, dtype=bool).reshape(-1)
    return mask


def _subspace_orth_ok(
    emb: np.ndarray,
    speaker_basis: np.ndarray | None,
    result: np.ndarray,
    has_obs: np.ndarray | None = None,
) -> bool:
    raw = np.asarray(emb, dtype=np.float64)
    if raw.ndim != 2 or raw.shape[0] == 0:
        return True
    e = l2_normalize(raw)
    q = _speaker_basis_orth(speaker_basis, e.shape[1])
    if q.shape[1] == 0:
        return True
    mask = _valid_obs_mask(raw, has_obs)
    if not np.any(mask):
        return True
    return bool(float(np.linalg.norm((e[mask] - result[mask]) @ q)) <= 1e-6 * max(1, int(np.sum(mask))))


@icontract.require(lambda delta, n_iter, min_cues: delta > 0.0 and n_iter >= 1 and min_cues >= 1)
@icontract.ensure(
    lambda emb, speaker_basis, has_obs, result: (
        result.shape == np.asarray(emb).shape
        and np.all(np.isfinite(result))
        and _subspace_orth_ok(emb, speaker_basis, result, has_obs)
    )
)
def orthogonal_huber_center(
    emb: np.ndarray,
    speaker_basis: np.ndarray | None = None,
    *,
    dur_s: np.ndarray | None = None,
    has_obs: np.ndarray | None = None,
    delta: float = 0.35,
    n_iter: int = 15,
    min_cues: int = 4,
) -> np.ndarray:
    """Speaker-orthogonal Huber centering on unit-sphere embeddings (exact train/infer parity).

    Estimates robust session channel drift ``c*`` on valid observed rows
    (``has_obs``) using full-space Euclidean distance ``||e - c||_2`` and
    duration-saturation weights ``dur_s / (dur_s + 0.6)``, then projects
    ``c_perp = P_orth c*`` and subtracts it only from observed rows, keeping
    missing-observation rows strictly at ``0.0``.
    """
    raw = np.asarray(emb, dtype=np.float64)
    e = l2_normalize(raw)
    if e.ndim != 2 or e.shape[0] == 0:
        return e
    obs_mask = _valid_obs_mask(raw, has_obs)
    e_out = np.where(obs_mask[:, None], e, 0.0)
    if int(np.sum(obs_mask)) < min_cues:
        return e_out
    q = _speaker_basis_orth(speaker_basis, e.shape[1])
    e_obs = e[obs_mask]
    if dur_s is not None and np.asarray(dur_s).reshape(-1).shape[0] == e.shape[0]:
        d_arr = np.maximum(np.asarray(dur_s, dtype=np.float64).reshape(-1)[obs_mask], 0.05)
        base_w = d_arr / (d_arr + 0.6)
    else:
        base_w = np.ones(e_obs.shape[0], dtype=np.float64)
    base_w = base_w / max(float(np.sum(base_w)), 1e-12)
    c = (base_w[:, None] * e_obs).sum(axis=0)
    for _ in range(n_iter):
        dist = np.linalg.norm(e_obs - c[None, :], axis=1)
        hw = np.where(dist <= delta, 1.0, delta / np.maximum(dist, 1e-12))
        tw = base_w * hw
        tw_sum = float(np.sum(tw))
        if tw_sum < 1e-12:
            break
        c = (tw[:, None] * e_obs).sum(axis=0) / tw_sum
    c_perp = c - (c @ q) @ q.T if q.shape[1] else c
    e_out[obs_mask] = e_obs - c_perp[None, :]
    return e_out


@icontract.ensure(
    lambda cue_spans_ms, emb, result: (
        result[0].shape == (len(cue_spans_ms), np.asarray(emb).shape[1])
        and len(result[3]) == len(cue_spans_ms)
        and len(result[4]) == len(cue_spans_ms)
    )
)
def pool_chunks_to_cues(
    cue_spans_ms: Sequence[tuple[int, int]],
    chunk_spans_ms: Sequence[tuple[int, int]],
    ok: Sequence[bool] | np.ndarray,
    emb: np.ndarray,
    voice: np.ndarray | None = None,
    bre: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None, np.ndarray, list[tuple[list[tuple[int, int]], np.ndarray]]]:
    """Overlap-ms weighted linear pooling of raw chunk/unit features onto ``final.srt`` cues (Module A.1).

    Strictly filters by ``ok[m] == True``. Also returns non-crossing sub-chunks per cue for clause splitting.
    """
    e_arr = np.asarray(emb, dtype=np.float64)
    n_cues = len(cue_spans_ms)
    d_emb = e_arr.shape[1] if e_arr.ndim == 2 else 0
    ok_arr = np.asarray(ok, dtype=bool).reshape(-1)
    v_arr = np.asarray(voice, dtype=np.float64) if (voice is not None and np.asarray(voice).ndim == 2 and np.asarray(voice).shape[1] > 0) else None
    b_arr = np.asarray(bre, dtype=np.float64) if (bre is not None and np.asarray(bre).ndim == 2 and np.asarray(bre).shape[1] > 0) else None

    out_emb = np.zeros((n_cues, d_emb), dtype=np.float64)
    out_voice = np.full((n_cues, v_arr.shape[1]), np.nan, dtype=np.float64) if v_arr is not None else None
    out_bre = np.full((n_cues, b_arr.shape[1]), np.nan, dtype=np.float64) if b_arr is not None else None
    has_obs = np.zeros(n_cues, dtype=bool)
    subchunks: list[tuple[list[tuple[int, int]], np.ndarray]] = []
    n_chunks = min(len(chunk_spans_ms), len(ok_arr), e_arr.shape[0])

    for ti, (cs, ce) in enumerate(cue_spans_ms):
        w_e = 0.0
        acc_e = np.zeros(d_emb, dtype=np.float64)
        w_v = np.zeros(v_arr.shape[1], dtype=np.float64) if v_arr is not None else None
        acc_v = np.zeros(v_arr.shape[1], dtype=np.float64) if v_arr is not None else None
        w_b = np.zeros(b_arr.shape[1], dtype=np.float64) if b_arr is not None else None
        acc_b = np.zeros(b_arr.shape[1], dtype=np.float64) if b_arr is not None else None
        sc_spans: list[tuple[int, int]] = []
        sc_embs: list[np.ndarray] = []
        for m in range(n_chunks):
            if not ok_arr[m]:
                continue
            us, ue = int(chunk_spans_ms[m][0]), int(chunk_spans_ms[m][1])
            ov = min(ce, ue) - max(cs, us)
            if ov <= 0:
                continue
            w = float(ov)
            acc_e += w * e_arr[m]
            w_e += w
            if v_arr is not None and acc_v is not None and w_v is not None:
                fin = np.isfinite(v_arr[m])
                acc_v = np.where(fin, acc_v + w * np.where(fin, v_arr[m], 0.0), acc_v)
                w_v = np.where(fin, w_v + w, w_v)
            if b_arr is not None and acc_b is not None and w_b is not None:
                fin_b = np.isfinite(b_arr[m])
                acc_b = np.where(fin_b, acc_b + w * np.where(fin_b, b_arr[m], 0.0), acc_b)
                w_b = np.where(fin_b, w_b + w, w_b)
            # Keep sub-chunks largely contained inside this cue for intra-line clause splitting
            if ov >= 220 and (ue - us) < max(1, ce - cs) * 0.92:
                sc_spans.append((max(cs, us), min(ce, ue)))
                sc_embs.append(e_arr[m])
        if w_e > 0.0:
            v_pool = acc_e / w_e
            nrm = float(np.linalg.norm(v_pool))
            out_emb[ti] = v_pool / max(nrm, _EPS) if nrm > _EPS else 0.0
            has_obs[ti] = True
        if out_voice is not None and acc_v is not None and w_v is not None:
            out_voice[ti] = np.where(w_v > 0.0, acc_v / np.maximum(w_v, _EPS), np.nan)
        if out_bre is not None and acc_b is not None and w_b is not None:
            out_bre[ti] = np.where(w_b > 0.0, acc_b / np.maximum(w_b, _EPS), np.nan)
        subchunks.append((sc_spans, np.stack(sc_embs, axis=0) if sc_embs else np.zeros((0, d_emb), dtype=np.float64)))
    return out_emb, out_voice, out_bre, has_obs, subchunks


@icontract.ensure(
    lambda dur_s, result: (
        result.shape == (np.asarray(dur_s).reshape(-1).shape[0], 4)
        and np.all(np.isfinite(result))
        and np.all(result >= 0.0)
    )
)
def degradation_cues(
    dur_s: np.ndarray,
    voice: np.ndarray | None = None,
    bre: np.ndarray | None = None,
) -> np.ndarray:
    """Canonical 4-d bounded degradation vector ``q_t >= 0`` (math_spec §3.1 A.2, train & infer parity)."""
    d = np.maximum(np.asarray(dur_s, dtype=np.float64).reshape(-1), 0.05)
    n = d.shape[0]
    q_dur = 1.0 / (1.0 + d / 0.8)
    voiced = np.full(n, 0.75, dtype=np.float64)
    f0_sd = np.zeros(n, dtype=np.float64)
    if voice is not None:
        v = np.asarray(voice, dtype=np.float64)
        if v.ndim == 2 and v.shape[0] == n:
            if v.shape[1] >= 5:
                voiced = np.where(np.isfinite(v[:, 4]), v[:, 4], 0.3)
            if v.shape[1] >= 4:
                f0_sd = np.where(np.isfinite(v[:, 3]), v[:, 3], 0.0)
    q_unv = np.clip(1.0 - voiced, 0.0, 1.0)
    q_f0 = np.clip(f0_sd / 0.35, 0.0, 2.0)
    b_flat = np.zeros(n, dtype=np.float64)
    if bre is not None:
        b = np.asarray(bre, dtype=np.float64)
        if b.ndim == 2 and b.shape[0] == n and b.shape[1] >= 2:
            b_flat = np.where(np.isfinite(b[:, 1]), b[:, 1], 0.0)
    q_flat = np.clip(b_flat, 0.0, 1.0)
    return np.column_stack([q_dur, q_unv, q_f0, q_flat])


@icontract.ensure(lambda raw_llr, result: result.shape == np.asarray(raw_llr).shape and np.all(np.isfinite(result)))
def attenuate_llr_cone_zero_bias(
    raw_llr: np.ndarray,
    q_cues: np.ndarray,
    gamma: np.ndarray,
) -> np.ndarray:
    """Zero-bias heteroscedastic LLR cone attenuation (homogeneous degree 1 in ``raw_llr``)."""
    llr = np.asarray(raw_llr, dtype=np.float64)
    q = np.maximum(np.asarray(q_cues, dtype=np.float64), 0.0)
    g = np.maximum(np.asarray(gamma, dtype=np.float64).reshape(-1), 0.0)
    k = min(q.shape[-1], g.shape[0])
    denom = 1.0 + q[..., :k] @ g[:k]
    return llr / np.maximum(denom, 1.0)


@icontract.ensure(lambda raw_llr, result: result.shape == np.asarray(raw_llr).shape and np.all(np.isfinite(result)))
def attenuate_llr_cone(
    raw_llr: np.ndarray,
    q_cues: np.ndarray,
    gamma: np.ndarray,
    bias: float = 0.0,
) -> np.ndarray:
    """Heteroscedastic LLR cone attenuation: ``raw_llr / (1 + q_t^T gamma) + bias``."""
    return attenuate_llr_cone_zero_bias(raw_llr, q_cues, gamma) + float(bias)



# --------------------------------------------------------------------------- Module A.3


@dataclass(frozen=True)
class SoloVoiceAnchor:
    """Zero-label host anchor for cold-start single-VOD scoring (Module A.3)."""

    host_emb: np.ndarray
    mu_coh: float = 0.22
    sigma_coh: float = 0.10
    cohort_emb: np.ndarray | None = None
    scale: float = 1.45
    bias: float = 0.0
    gamma: tuple[float, float, float, float] = (0.35, 0.15, 0.15, 0.10)


@icontract.ensure(
    lambda emb, result: (
        result[0].shape == (np.asarray(emb).shape[0],)
        and result[1].shape == (np.asarray(emb).shape[0],)
        and np.all((result[0] >= 0.0) & (result[0] <= 1.0))
        and np.all(np.isfinite(result[1]))
    )
)
def score_zero_label_solo_anchor(
    emb: np.ndarray,
    dur_s: np.ndarray,
    anchor: SoloVoiceAnchor,
    *,
    voice: np.ndarray | None = None,
    bre: np.ndarray | None = None,
    has_obs: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Zero-label fallback scorer using rank-1 orthogonal Huber centering + AS-Norm."""
    e = np.asarray(emb, dtype=np.float64)
    n = e.shape[0]
    if n == 0:
        empty = np.zeros((0,), dtype=np.float64)
        return empty, empty

    u_h = l2_normalize(np.asarray(anchor.host_emb, dtype=np.float64).reshape(1, -1))[0]
    obs_mask = _valid_obs_mask(e, has_obs)
    e_u = np.where(obs_mask[:, None], l2_normalize(e), 0.0)
    d = np.maximum(np.asarray(dur_s, dtype=np.float64).reshape(-1), 0.05)

    if not np.any(obs_mask):
        llr = np.full(n, float(anchor.bias), dtype=np.float64)
        return np.clip(_expit(llr), 1e-6, 1.0 - 1e-6), llr

    sims_raw = e_u @ u_h
    long_m = obs_mask & (d >= 0.85)
    host_seed_m = long_m & (sims_raw >= 0.52)
    h_today = u_h
    if int(np.sum(host_seed_m)) >= 3:
        w_h = d[host_seed_m] / (d[host_seed_m] + 0.6)
        h_cand = l2_normalize((w_h[:, None] * e_u[host_seed_m]).sum(axis=0, keepdims=True))[0]
        h_today = h_cand if float(h_cand @ u_h) >= 0.65 else u_h

    sims_today = 0.5 * sims_raw + 0.5 * (e_u @ h_today)
    guest_dur_mask = obs_mask & (sims_today < 0.48)
    guest_mask = long_m & (sims_today < 0.48)
    basis_cols = [u_h] + ([h_today] if float(np.linalg.norm(h_today - u_h)) > 0.05 else [])
    g_proto: np.ndarray | None = None
    if float(np.sum(d[guest_dur_mask])) >= 6.0 and int(np.sum(guest_mask)) >= 2:
        w_g = d[guest_mask] / (d[guest_mask] + 0.6)
        g_proto = l2_normalize((w_g[:, None] * e_u[guest_mask]).sum(axis=0, keepdims=True))[0]
        basis_cols.append(g_proto)

    e_hat_u = l2_normalize(
        orthogonal_huber_center(e_u, np.stack(basis_cols, axis=1), dur_s=d, has_obs=obs_mask, delta=0.35, n_iter=15)
    )
    s_host = 0.5 * (e_hat_u @ u_h) + 0.5 * (e_hat_u @ h_today)
    if g_proto is not None:
        raw_llr = 8.0 * (s_host - (e_hat_u @ g_proto)) + float(anchor.bias)
    elif anchor.cohort_emb is not None and np.asarray(anchor.cohort_emb).size > 0:
        coh_scores = e_hat_u @ l2_normalize(np.asarray(anchor.cohort_emb, dtype=np.float64)).T
        top_part = np.sort(coh_scores, axis=1)[:, -min(20, coh_scores.shape[1]) :]
        raw_llr = float(anchor.scale) * ((s_host - np.mean(top_part, axis=1)) / np.maximum(np.std(top_part, axis=1), 0.06)) + float(anchor.bias)
    else:
        raw_llr = float(anchor.scale) * ((s_host - float(anchor.mu_coh)) / max(float(anchor.sigma_coh), 0.06)) + float(anchor.bias)

    q_cues = degradation_cues(d, voice=voice, bre=bre)
    llr = attenuate_llr_cone(raw_llr, q_cues, np.asarray(anchor.gamma, dtype=np.float64), bias=0.0)
    if np.any(~obs_mask):
        llr = np.where(obs_mask, llr, float(anchor.bias))
    p_host = np.clip(_expit(llr), 1e-6, 1.0 - 1e-6)
    return p_host, llr
