"""Step-4 Single-VOD (N=1) Inference, S3-Wide Selective Astra Review & Guest Naming.

Strictly decoupled from multi-VOD separation modules. Pure Python stdlib + numpy
(OCI3 ``venv-main`` safe).
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import numpy as np

from . import responses_audio
from .single_vod_astra import (
    _ALLOWED_MATCH_STATUSES as _ALLOWED_MATCH_STATUSES,
    _default_cpa_post as _default_cpa_post,
    _extract_wav_b64 as _extract_wav_b64,
    _has_internal_hard_punct as _has_internal_hard_punct,
    _parse_astra_json as _parse_astra_json,
    build_astra_review_body as build_astra_review_body,
    decide_astra_adopt as decide_astra_adopt,
    decide_s3_abstention as decide_s3_abstention,
    review_s3_wide_astra as review_s3_wide_astra,
    s3_priority_score as s3_priority_score,
    select_s3_candidates as select_s3_candidates,
    select_voice_cards as select_voice_cards,
    slice_pcm_wav_b64 as slice_pcm_wav_b64,
    verify_and_adopt_astra_reply as verify_and_adopt_astra_reply,
)
from .single_vod_clause_split import (
    assign_clause_speakers_single_vod,
    extract_witness_groups,
    icontract,
    phrase_clauses,
)
from .single_vod_speaker import (
    SoloVoiceAnchor,
    _valid_obs_mask,
    attenuate_llr_cone,
    degradation_cues,
    hierarchical_open_set_posteriors,
    l2_normalize,
    orthogonal_huber_center,
    score_zero_label_solo_anchor,
    solve_single_vod_vmf_graph,
)
from .single_vod_types import (
    AstraRemoteCueResult,
    AstraRemoteJobItem,
    AstraReply,
    AstraReviewOutcome,
    ClausePart,
    CueInput,
    CueMeta,
    LinearBlockCfg,
    S3WideStatus,
    SingleVodClipResult,
    SingleVodHeadCfg,
    SingleVodReviewRules,
    SingleVodRow,
    WitnessSegment,
)

RESULT_FILENAME = "single_vod_result.json"
CHUNKS_FEATURES = "speaker/chunks-raw_features.npz"
UNIT_FEATURES = "speaker/raw_features.npz"

# --------------------------------------------------------------------------- Exported Head Scoring


def _linear_logits(x: np.ndarray, block_cfg: LinearBlockCfg) -> np.ndarray:
    mu = np.asarray(block_cfg["mean"], dtype=np.float64)
    sd = np.maximum(np.asarray(block_cfg["sd"], dtype=np.float64), 1e-6)
    scale = float(block_cfg.get("block_scale", 1.0))
    z = np.where(np.isfinite(x), (x - mu) / sd, 0.0) * scale
    coef = np.asarray(block_cfg["coef"], dtype=np.float64)
    icp = np.asarray(block_cfg["intercept"], dtype=np.float64)
    return z @ coef.T + icp


@dataclass
class ScoredAcousticUnits:
    """Per-unit acoustic scoring result before Module B graph inference."""

    p_all: np.ndarray              # (T, 1 + G + 1) un-smeared [host, guests..., other]
    u_graph: np.ndarray            # (T, K_graph) full-K roster unary
    host_llr: np.ndarray           # (T,) calibrated binary host LLR
    other_mass: np.ndarray         # (T,) open-set c_other probability mass
    emb_centered: np.ndarray       # (T, D) speaker-orthogonal Huber-centered embeddings
    classes_all: list[str]
    classes_graph: list[str]
    enrolled_centroids: list[np.ndarray | None]
    tier: str


@icontract.ensure(
    lambda emb, result: (
        result.p_all.shape[0] == np.asarray(emb).shape[0]
        and result.u_graph.shape == (np.asarray(emb).shape[0], len(result.classes_graph))
        and np.all(np.isfinite(result.p_all))
        and np.all(np.isfinite(result.u_graph))
    )
)
def score_exported_head(
    emb: np.ndarray,
    voice: np.ndarray | None,
    dur_s: np.ndarray,
    head_cfg: SingleVodHeadCfg,
    *,
    host: str,
    participants: Sequence[str] | None = None,
    bre: np.ndarray | None = None,
    has_obs: np.ndarray | None = None,
) -> ScoredAcousticUnits:
    """Score units using exported ``classifier.json['single_vod']`` (Module A.1 + A.2)."""
    e_raw = np.asarray(emb, dtype=np.float64)
    n = e_raw.shape[0]
    d = np.maximum(np.asarray(dur_s, dtype=np.float64).reshape(-1), 0.05)
    v_arr = np.asarray(voice, dtype=np.float64) if voice is not None else None
    q_cues = degradation_cues(d, voice=v_arr, bre=bre)
    obs_mask = _valid_obs_mask(e_raw, has_obs)

    basis_raw = head_cfg.get("speaker_basis")
    basis = np.asarray(basis_raw, dtype=np.float64) if basis_raw is not None else None
    e_hat = orthogonal_huber_center(
        e_raw,
        basis,
        dur_s=d,
        has_obs=obs_mask,
        delta=float(head_cfg.get("huber_delta", 0.35)),
        n_iter=15,
    )

    # Stage 1: Binary host cone (unified 4-d degradation_cues)
    z_bin_emb = _linear_logits(e_hat, head_cfg["emb_bin"]).reshape(-1)
    w_cone = [float(x) for x in head_cfg.get("w_cone", [1.0, 0.0])]
    if (
        v_arr is not None
        and "voice_bin" in head_cfg
        and len(w_cone) >= 2
        and v_arr.ndim == 2
        and v_arr.shape == (n, len(head_cfg["voice_bin"]["mean"]))
    ):
        z_bin_voice = _linear_logits(v_arr, head_cfg["voice_bin"]).reshape(-1)
        raw_host_llr = w_cone[0] * z_bin_emb + w_cone[1] * z_bin_voice
    else:
        raw_host_llr = w_cone[0] * z_bin_emb

    gamma_bin = np.asarray(head_cfg.get("gamma_bin", [0.35, 0.15, 0.15, 0.10]), dtype=np.float64)
    b_host = float(head_cfg.get("b_host", 0.0))
    host_llr = attenuate_llr_cone(raw_host_llr, q_cues, gamma_bin, bias=b_host)
    if np.any(~obs_mask):
        host_llr = np.where(obs_mask, host_llr, b_host)

    # Stage 2: Shift-invariant open-set non-host peer cone (mean-centered across G_h U {c_other})
    enrolled_guests: list[str] = [str(g) for g in head_cfg.get("guest_classes", ())]
    gallery_cfg: Mapping[str, Sequence[float]] = head_cfg.get("gallery_centroids") or {}

    if enrolled_guests:
        gal_c_cfg: Mapping[str, Sequence[float]] = head_cfg.get("gallery_centroids_centered") or {}
        use_centered = bool(gal_c_cfg and "mean" in head_cfg["emb_bin"])
        if use_centered:
            mu_g = np.asarray(head_cfg["emb_bin"]["mean"], dtype=np.float64)
            e_os = l2_normalize(e_hat - mu_g[None, :])
            src_gal = gal_c_cfg
        else:
            e_os = l2_normalize(e_hat)
            src_gal = gallery_cfg

        cos_mat = np.zeros((n, len(enrolled_guests)), dtype=np.float64)
        has_gal_col = np.zeros(len(enrolled_guests), dtype=bool)
        for gj, gname in enumerate(enrolled_guests):
            if gname in src_gal:
                gv = l2_normalize(np.asarray(src_gal[gname], dtype=np.float64).reshape(1, -1))[0]
                cos_mat[:, gj] = e_os @ gv
                has_gal_col[gj] = True
        max_cos = np.max(cos_mat[:, has_gal_col], axis=1) if np.any(has_gal_col) else np.zeros(n, dtype=np.float64)

        b_other = float(head_cfg.get("b_other", 0.0))
        kappa_os = max(float(head_cfg.get("kappa_os", 12.0)), 0.1)
        tau_os = float(head_cfg.get("tau_os", 0.55))
        other_logit = b_other + kappa_os * (tau_os - max_cos)

        if "emb_mc" in head_cfg:
            z_mc_emb = _linear_logits(e_hat, head_cfg["emb_mc"])
            if (
                v_arr is not None
                and "voice_mc" in head_cfg
                and v_arr.ndim == 2
                and v_arr.shape == (n, len(head_cfg["voice_mc"]["mean"]))
            ):
                z_mc_voice = _linear_logits(v_arr, head_cfg["voice_mc"])
                w_mc = [float(x) for x in head_cfg.get("w_mc", [1.0, 0.30])]
                z_mc = w_mc[0] * z_mc_emb + w_mc[1] * z_mc_voice
            else:
                z_mc = z_mc_emb
            non_host_logits = z_mc[:, : len(enrolled_guests)].copy()
            if z_mc.shape[1] == len(enrolled_guests) + 1:
                other_logit = other_logit + z_mc[:, -1]
        else:
            non_host_logits = np.where(has_gal_col[None, :], kappa_os * (cos_mat - tau_os), 0.0)

        if np.any(~obs_mask):
            non_host_logits[~obs_mask] = 0.0
            other_logit = np.where(obs_mask, other_logit, 0.0)

        t0 = float(head_cfg.get("T_0", 1.0))
        gamma_mc = np.asarray(head_cfg.get("gamma_mc", [0.25, 0.10, 0.10, 0.05]), dtype=np.float64)
        kappa_mc = attenuate_llr_cone(np.full(n, t0), q_cues, gamma_mc, bias=0.0)
        priors_raw = head_cfg.get("non_host_priors")
        priors = np.asarray(priors_raw, dtype=np.float64) if priors_raw is not None else None
        p_all, _ = hierarchical_open_set_posteriors(
            host_llr,
            non_host_logits,
            other_logit,
            non_host_priors=priors,
            kappa_mc=kappa_mc,
            epsilon_smooth=float(head_cfg.get("epsilon_smooth", 0.05)),
        )
        classes_all = [host, *enrolled_guests, "__other__"]
        other_mass = p_all[:, -1]
    else:
        p_all, _ = hierarchical_open_set_posteriors(
            host_llr,
            np.zeros((n, 0), dtype=np.float64),
            np.zeros((n,), dtype=np.float64),
        )
        classes_all = [host, "__other__"]
        other_mass = p_all[:, -1]

    # Preserve FULL K-speaker graph space for all rosters (enrolled, mixed, or fully unenrolled)
    roster_guests = [str(p) for p in (participants or ()) if str(p) != host]
    if roster_guests and all(g in enrolled_guests for g in roster_guests):
        g_idxs = [1 + enrolled_guests.index(g) for g in roster_guests]
        g_mass = p_all[:, g_idxs]
        other_m = np.maximum(0.0, 1.0 - p_all[:, 0] - np.sum(g_mass, axis=1))
        eps_s = float(head_cfg.get("epsilon_smooth", 0.05))
        g_sum = np.sum(g_mass, axis=1, keepdims=True)
        g_rel = np.where(g_sum > 1e-9, g_mass / np.maximum(g_sum, 1e-9), 1.0 / len(roster_guests))
        u_g = (1.0 - eps_s) * (g_mass + other_m[:, None] * g_rel) + eps_s * (
            g_mass + other_m[:, None] / float(len(roster_guests))
        )
        u_g = u_g / np.maximum(np.sum(u_g, axis=1, keepdims=True), 1e-9)
        u_graph = np.concatenate([p_all[:, 0:1], (1.0 - p_all[:, 0:1]) * u_g], axis=1)
        u_graph = u_graph / np.maximum(np.sum(u_graph, axis=1, keepdims=True), 1e-9)
        classes_graph = [host, *roster_guests]
    elif roster_guests:
        classes_graph = [host, *roster_guests]
        u_graph = np.zeros((n, len(classes_graph)), dtype=np.float64)
        u_graph[:, 0] = p_all[:, 0]
        unenrolled_pos: list[int] = []
        enrolled_mass = np.zeros(n, dtype=np.float64)
        for pos, g in enumerate(roster_guests, 1):
            if g in enrolled_guests:
                col = p_all[:, 1 + enrolled_guests.index(g)]
                u_graph[:, pos] = col
                enrolled_mass += col
            else:
                unenrolled_pos.append(pos)
        residual = np.maximum(1.0 - p_all[:, 0] - enrolled_mass, 1e-6)
        if unenrolled_pos:
            share = residual / float(len(unenrolled_pos))
            for pos in unenrolled_pos:
                u_graph[:, pos] = share
        u_graph = u_graph / np.maximum(np.sum(u_graph, axis=1, keepdims=True), 1e-9)
    else:
        p_h = p_all[:, 0:1]
        u_graph = np.concatenate([p_h, 1.0 - p_h], axis=1)
        classes_graph = [host, "嘉宾"]

    if np.any(~obs_mask):
        u_graph = u_graph.copy()
        u_graph[~obs_mask, 0] = p_all[~obs_mask, 0]
        n_ng = max(1, len(classes_graph) - 1)
        u_graph[~obs_mask, 1:] = (1.0 - p_all[~obs_mask, 0:1]) / float(n_ng)

    centroids: list[np.ndarray | None] = [
        l2_normalize(np.asarray(gallery_cfg[c], dtype=np.float64).reshape(1, -1))[0] if c in gallery_cfg else None
        for c in classes_graph
    ]

    return ScoredAcousticUnits(
        p_all=p_all,
        u_graph=u_graph,
        host_llr=host_llr,
        other_mass=other_mass,
        emb_centered=e_hat,
        classes_all=classes_all,
        classes_graph=classes_graph,
        enrolled_centroids=centroids,
        tier="single_vod_head",
    )



# --------------------------------------------------------------------------- Clip Entrypoint & Guest Naming


def _build_split_parts(text: str, start_ms: int, end_ms: int, clause_speakers: Sequence[str], by: str) -> list[ClausePart]:
    cls_raw = phrase_clauses(text)
    if len(cls_raw) != len(clause_speakers) or len(cls_raw) < 2:
        return []
    total_c = max(1, sum(len(c[0]) for c in cls_raw))
    span = max(1, end_ms - start_ms)
    cur_ms = start_ms
    parts: list[ClausePart] = []
    for ci, ((ctxt, _, _), spk) in enumerate(zip(cls_raw, clause_speakers, strict=True)):
        nxt_ms = end_ms if ci == len(cls_raw) - 1 else cur_ms + int(round(span * len(ctxt) / total_c))
        parts.append({"start_ms": cur_ms, "end_ms": max(cur_ms + 1, nxt_ms), "text": ctxt, "speaker": str(spk), "by": by})
        cur_ms = nxt_ms
    return parts


def _summarize_s3_status(
    review_cfg: SingleVodReviewRules | None,
    outcomes: Mapping[int, AstraReviewOutcome],
) -> S3WideStatus:
    if not (review_cfg and bool(review_cfg.get("enabled", False))):
        return {"enabled": False, "status": "disabled", "candidate_count": 0, "reviewed": 0}
    if not outcomes:
        return {"enabled": True, "status": "no_candidates", "candidate_count": 0, "reviewed": 0}
    required_runs = max(1, int(review_cfg.get("runs", 2)))
    reviewed = sum(1 for o in outcomes.values() if int(o.get("runs", 0)) >= required_runs)
    first_err = next((str(o.get("error") or "") for o in outcomes.values() if o.get("error")), "")
    if reviewed == 0:
        return {
            "enabled": True,
            "status": "degraded_unavailable",
            "candidate_count": len(outcomes),
            "reviewed": 0,
            "error": first_err or "S3_WIDE_NO_VALID_REPLIES",
        }
    if reviewed < len(outcomes):
        return {
            "enabled": True,
            "status": "degraded_partial",
            "candidate_count": len(outcomes),
            "reviewed": reviewed,
            "error": first_err or "S3_WIDE_PARTIAL_INCOMPLETE",
        }
    status: S3WideStatus = {
        "enabled": True,
        "status": "ok",
        "candidate_count": len(outcomes),
        "reviewed": reviewed,
    }
    if first_err:
        status["error"] = first_err
    return status


@icontract.ensure(lambda cues, result: result["schema"] == "single-vod-result.v2" and len(result["rows"]) == len(cues))
def infer_clip(
    *,
    cues: Sequence[CueInput],
    emb: np.ndarray,
    host: str,
    participants: Sequence[str] | None = None,
    voice: np.ndarray | None = None,
    bre: np.ndarray | None = None,
    has_obs: np.ndarray | None = None,
    head_cfg: SingleVodHeadCfg | None = None,
    solo_anchor: SoloVoiceAnchor | None = None,
    witness_segments: Sequence[WitnessSegment] | None = None,
    clip_witness_segments: Mapping[str, Sequence[WitnessSegment]] | None = None,
    subchunks_by_cue: Sequence[tuple[Sequence[tuple[int, int]], np.ndarray]] | None = None,
    letter_times_by_cue: Sequence[Sequence[tuple[int, int] | None] | None] | None = None,
    entity_aliases: Mapping[str, Sequence[str]] | None = None,
    review_cfg: SingleVodReviewRules | None = None,
    audio_slice_fn: Callable[[int, int], str] | None = None,
    requester: Callable[[responses_audio.Body], AstraReply] | None = None,
    remote_batch_fn: Callable[[Sequence[AstraRemoteJobItem]], Mapping[int, AstraRemoteCueResult]] | None = None,
    review_unavailable_error: str = "",
    out_path: Path | None = None,
) -> SingleVodClipResult:
    """Run full standalone Single-VOD (N=1) inference + clause splitting + S3-Wide review on one clip."""
    n = len(cues)
    starts = [int(c["start_ms"]) if "start_ms" in c else int(round(float(c.get("start_s", 0.0)) * 1000)) for c in cues]
    ends = [
        max(s + 1, int(c["end_ms"]) if "end_ms" in c else int(round(float(c.get("end_s", 0.0)) * 1000)))
        for s, c in zip(starts, cues, strict=True)
    ]
    texts = [str(c.get("text") or "") for c in cues]
    dur_s = np.asarray([(e - s) / 1000.0 for s, e in zip(starts, ends, strict=True)], dtype=np.float64)

    multi_wit: dict[str, Sequence[WitnessSegment]] = dict(clip_witness_segments or {})
    if witness_segments and "moss" not in multi_wit:
        multi_wit["moss"] = witness_segments
    primary_wit = multi_wit.get("mai") or multi_wit.get("moss") or witness_segments
    witness_info = extract_witness_groups(cues, primary_wit)
    w_groups = [str(w.get("group") or "") for w in witness_info]

    if head_cfg is not None:
        scored = score_exported_head(
            emb, voice, dur_s, head_cfg, host=host, participants=participants, bre=bre, has_obs=has_obs
        )
    elif solo_anchor is not None:
        p_h, h_llr = score_zero_label_solo_anchor(emb, dur_s, solo_anchor, voice=voice, bre=bre, has_obs=has_obs)
        p_all = np.stack([p_h, 1.0 - p_h], axis=1)
        e_hat = orthogonal_huber_center(
            emb, l2_normalize(solo_anchor.host_emb.reshape(1, -1)).T, dur_s=dur_s, has_obs=has_obs
        )
        roster_g = [str(p) for p in (participants or ()) if str(p) != host]
        classes_g = [host, *roster_g] if roster_g else [host, "嘉宾"]
        u_g = np.zeros((n, len(classes_g)), dtype=np.float64)
        u_g[:, 0] = p_h
        for pos in range(1, len(classes_g)):
            u_g[:, pos] = (1.0 - p_h) / float(len(classes_g) - 1)
        scored = ScoredAcousticUnits(
            p_all=p_all,
            u_graph=u_g,
            host_llr=h_llr,
            other_mass=1.0 - p_h,
            emb_centered=e_hat,
            classes_all=[host, "__other__"],
            classes_graph=classes_g,
            enrolled_centroids=[l2_normalize(solo_anchor.host_emb.reshape(1, -1))[0]] + [None] * (len(classes_g) - 1),
            tier="solo_anchor",
        )
    else:
        raise ValueError("infer_clip requires either head_cfg or solo_anchor")

    aliases_use = dict(entity_aliases) if entity_aliases is not None else {p: [p] for p in scored.classes_graph}
    graph_out = solve_single_vod_vmf_graph(
        scored.emb_centered,
        scored.u_graph,
        starts,
        ends,
        texts,
        scored.classes_graph,
        enrolled_centroids=scored.enrolled_centroids,
        has_obs=has_obs,
        witness_groups=w_groups,
        clip_witness_segments={"_clip0": multi_wit} if multi_wit else None,
        entity_aliases=aliases_use,
    )

    # Module C.1: Production-wired intra-line clause splitting
    parts_by_cue: list[list[ClausePart] | None] = [None] * n
    grp_models = graph_out.clip_group_models.get("_clip0")
    for i in range(n):
        sc_spans: Sequence[tuple[int, int]] | None = None
        sc_post: np.ndarray | None = None
        if subchunks_by_cue is not None and i < len(subchunks_by_cue) and graph_out.prototypes is not None:
            sp_i, emb_i = subchunks_by_cue[i]
            if len(sp_i) > 0 and emb_i.shape[0] == len(sp_i):
                sc_spans = sp_i
                sc_lp = 6.5 * (l2_normalize(emb_i) @ graph_out.prototypes.T)
                sc_lp -= np.max(sc_lp, axis=1, keepdims=True)
                sc_e = np.exp(sc_lp)
                sc_post = sc_e / np.maximum(np.sum(sc_e, axis=1, keepdims=True), 1e-9)
        lt_i = letter_times_by_cue[i] if (letter_times_by_cue is not None and i < len(letter_times_by_cue)) else None
        assigned = assign_clause_speakers_single_vod(
            text=texts[i],
            start_ms=starts[i],
            end_ms=ends[i],
            whole_posterior=graph_out.posteriors[i],
            participants=scored.classes_graph,
            witness_segments=multi_wit or None,
            group_models=grp_models,
            letter_times_ms=lt_i,
            subchunk_spans_ms=sc_spans,
            subchunk_posteriors=sc_post,
            aliases=aliases_use,
        )
        if len(assigned) >= 2:
            parts_by_cue[i] = [
                {"start_ms": a.start_ms, "end_ms": a.end_ms, "text": a.text, "speaker": a.speaker, "by": a.by}
                for a in assigned
            ]

    cues_meta: list[CueMeta] = []
    for i in range(n):
        gap_prev = (starts[i] - ends[i - 1]) / 1000.0 if i > 0 else 1.0
        gap_next = (starts[i + 1] - ends[i]) / 1000.0 if i + 1 < n else 1.0
        raw_host = float(scored.host_llr[i]) >= 0.0
        crf_host = float(graph_out.posteriors[i, 0]) >= 0.5
        cues_meta.append(
            {
                "idx": i,
                "start_ms": starts[i],
                "end_ms": ends[i],
                "dur_ms": ends[i] - starts[i],
                "text": texts[i],
                "already_split": bool(cues[i].get("already_split", False)) or (parts_by_cue[i] is not None),
                "margin": float(graph_out.margins[i]),
                "raw_host_sign_flip": raw_host != crf_host,
                "has_internal_hard_punct": _has_internal_hard_punct(texts[i]),
                "mixed_voice_group": bool(witness_info[i].get("mixed", False)),
                "gap_prev_s": gap_prev,
                "gap_next_s": gap_next,
                "ac_max_prob": float(np.max(graph_out.vmf_posteriors[i])),
                "cpu_speaker": graph_out.labels[i],
                "clause_count": len(phrase_clauses(texts[i])),
            }
        )

    enrolled_card_set = {str(c) for c in scored.classes_all if str(c) not in (host, "__other__")}
    allowed_card_speakers = sorted({host} | enrolled_card_set | set(graph_out.anchored_guests))
    review_outcomes = (
        review_s3_wide_astra(
            cues_meta=cues_meta,
            posteriors=graph_out.posteriors,
            classes=scored.classes_graph,
            review_cfg=review_cfg,
            audio_slice_fn=audio_slice_fn,
            requester=requester,
            allowed_card_speakers=allowed_card_speakers,
            remote_batch_fn=remote_batch_fn,
            unavailable_error=review_unavailable_error,
        )
        if (review_cfg and bool(review_cfg.get("enabled", False)))
        else {}
    )
    s3_wide_status = _summarize_s3_status(review_cfg, review_outcomes)

    final_labels = list(graph_out.labels)
    for idx, outcome in review_outcomes.items():
        if outcome.get("verdict") == "ADOPT_SPEAKER" and outcome.get("speaker"):
            final_labels[idx] = str(outcome["speaker"])
            parts_by_cue[idx] = None
        elif outcome.get("verdict") == "ADOPT_SPLIT" and outcome.get("clause_speakers"):
            sp_parts = _build_split_parts(texts[idx], starts[idx], ends[idx], outcome["clause_speakers"], "s3_astra_split")
            if sp_parts:
                parts_by_cue[idx] = sp_parts
                final_labels[idx] = sp_parts[0]["speaker"]

    rows: list[SingleVodRow] = [
        {
            "idx": i,
            "start_ms": starts[i],
            "end_ms": ends[i],
            "text": texts[i],
            "speaker": final_labels[i],
            "s0_speaker": graph_out.labels[i],
            "host_llr": round(float(scored.host_llr[i]), 5),
            "other_mass": round(float(scored.other_mass[i]), 5),
            "margin": round(float(graph_out.margins[i]), 5),
            "p_all": {scored.classes_all[j]: round(float(scored.p_all[i, j]), 5) for j in range(len(scored.classes_all))},
            "p_graph": {scored.classes_graph[j]: round(float(graph_out.posteriors[i, j]), 5) for j in range(len(scored.classes_graph))},
            "parts": parts_by_cue[i],
            "review": review_outcomes.get(i),
        }
        for i in range(n)
    ]

    payload: SingleVodClipResult = {
        "schema": "single-vod-result.v2",
        "host": host,
        "tier": scored.tier,
        "classes_all": scored.classes_all,
        "classes_graph": scored.classes_graph,
        "anchored_guests": graph_out.anchored_guests,
        "s3_wide_status": s3_wide_status,
        "rows": rows,
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, out_path)
        finally:
            tmp.unlink(missing_ok=True)
    return payload


@icontract.ensure(lambda cues, result: all(1 <= k <= len(cues) for k in result))
def named_guest_lines(
    clip_dir: Path,
    cues: Sequence[CueInput],
    *,
    host: str,
    guests: Sequence[str],
    guest_label: str = "",
    among: Mapping[int, Sequence[str]] | None = None,
    min_prob: float = 0.72,
    max_other_mass: float = 0.35,
    min_duration_s: float = 0.75,
) -> dict[int, str]:
    """Return ``{1-based cue_number: guest_name}`` from ``single_vod_result.json`` (Module B ``p_graph`` + S3-Wide)."""
    res_path = clip_dir / "speaker" / RESULT_FILENAME
    if not res_path.is_file():
        return {}
    try:
        doc = json.loads(res_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    rows = doc.get("rows")
    if not isinstance(rows, list):
        return {}
    guest_set = {str(g).strip() for g in guests if str(g).strip() and str(g).strip() != host}
    if not guest_set:
        return {}
    enrolled_set = {str(c) for c in (doc.get("classes_all") or ()) if str(c) not in (host, "__other__")}
    anchored_set = {str(c) for c in (doc.get("anchored_guests") or ())} | enrolled_set

    out: dict[int, str] = {}
    for cue_num, cue in enumerate(cues, 1):
        cue_spk = str(cue.get("speaker") or "").strip()
        if guest_label and cue_spk != guest_label:
            continue
        if cue_spk == host:
            continue
        allowed_guests = guest_set
        if among is not None and cue_num in among:
            allowed_guests = guest_set & {str(g).strip() for g in among[cue_num] if str(g).strip()}
            if not allowed_guests:
                continue
        cs = int(cue["start_ms"]) if "start_ms" in cue else int(round(float(cue.get("start_s", 0.0)) * 1000))
        ce = int(cue["end_ms"]) if "end_ms" in cue else int(round(float(cue.get("end_s", 0.0)) * 1000))
        if (ce - cs) / 1000.0 < min_duration_s:
            continue
        best_row: SingleVodRow | None = None
        best_ov = 0
        for row in rows:
            rs, re_ = int(row.get("start_ms", 0)), int(row.get("end_ms", 0))
            ov = max(0, min(ce, re_) - max(cs, rs))
            if ov > best_ov:
                best_ov = ov
                best_row = cast(SingleVodRow, row)
        if best_row is None or best_ov < 200:
            continue
        row_parts = best_row.get("parts")
        if row_parts:
            best_part: ClausePart | None = None
            best_pov = 0
            for part in row_parts:
                ps, pe = int(part.get("start_ms", 0)), int(part.get("end_ms", 0))
                pov = max(0, min(ce, pe) - max(cs, ps))
                if pov > best_pov:
                    best_pov = pov
                    best_part = part
            if best_part is not None and best_pov >= 200:
                p_spk = str(best_part.get("speaker") or "").strip()
                if p_spk in allowed_guests:
                    if p_spk in enrolled_set:
                        if float(best_row.get("other_mass", 1.0)) <= max_other_mass:
                            out[cue_num] = p_spk
                    elif p_spk in anchored_set:
                        out[cue_num] = p_spk
            continue
        rev = best_row.get("review") or {}
        rev_spk = str(best_row.get("speaker") or "")
        if rev.get("verdict") == "ADOPT_SPEAKER":
            if rev_spk in allowed_guests:
                if rev_spk in enrolled_set:
                    if float(best_row.get("other_mass", 1.0)) <= max_other_mass:
                        out[cue_num] = rev_spk
                elif rev_spk in anchored_set:
                    out[cue_num] = rev_spk
            continue
        p_graph = best_row.get("p_graph") or best_row.get("p_all") or {}
        if float(p_graph.get(host, 0.0)) > 0.15:
            continue
        best_g = ""
        best_p = 0.0
        for g in allowed_guests:
            pg = float(p_graph.get(g, 0.0))
            if pg > best_p:
                best_p = pg
                best_g = g
        if not best_g or best_p < min_prob:
            continue
        # Enrolled guests must pass open-set guard; unenrolled roster guests must be pragmatically anchored
        if best_g in enrolled_set:
            if float(best_row.get("other_mass", 1.0)) > max_other_mass:
                continue
        elif best_g not in anchored_set:
            continue
        out[cue_num] = best_g
    return out
