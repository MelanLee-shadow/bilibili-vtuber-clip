"""TypedDict schemas for standalone Single-VOD (N=1) speaker attribution.

Pure standard-library type declarations with zero multi-VOD coupling.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypedDict

from . import responses_audio


class SingleVodReviewRules(TypedDict, total=False):
    enabled: bool
    model: str
    effort: str
    runs: int
    max_lines: int
    margin_long: float
    margin_short: float
    short_threshold_s: float
    sound_share_min: float


class CueInput(TypedDict, total=False):
    start_ms: int
    end_ms: int
    start_s: float
    end_s: float
    text: str
    speaker: str
    already_split: bool


class WitnessSegment(TypedDict, total=False):
    start_ms: int
    end_ms: int
    start_s: float
    end_s: float
    start: float
    end: float
    speaker: str
    group: str
    spk: str
    text: str


class WitnessSpan(TypedDict):
    start_ms: int
    end_ms: int
    group: str
    ov_ms: int


class WitnessCueInfo(TypedDict):
    group: str
    mixed: bool
    spans: list[WitnessSpan]


class ClausePart(TypedDict):
    start_ms: int
    end_ms: int
    text: str
    speaker: str
    by: str


class CueMeta(TypedDict, total=False):
    idx: int
    start_ms: int
    end_ms: int
    dur_ms: int
    text: str
    already_split: bool
    margin: float
    raw_host_sign_flip: bool
    has_internal_hard_punct: bool
    mixed_voice_group: bool
    gap_prev_s: float
    gap_next_s: float
    ac_max_prob: float
    cpu_speaker: str
    clause_count: int


class LinearBlockCfg(TypedDict, total=False):
    mean: Sequence[float]
    sd: Sequence[float]
    block_scale: float
    coef: Sequence[Sequence[float]]
    intercept: Sequence[float]


class SingleVodHeadCfg(TypedDict, total=False):
    schema: str
    host: str
    speaker_basis: Sequence[Sequence[float]] | None
    huber_delta: float
    emb_bin: LinearBlockCfg
    voice_bin: LinearBlockCfg
    w_cone: Sequence[float]
    gamma_bin: Sequence[float]
    b_host: float
    guest_classes: Sequence[str]
    emb_mc: LinearBlockCfg
    voice_mc: LinearBlockCfg
    w_mc: Sequence[float]
    gallery_centroids: Mapping[str, Sequence[float]]
    gallery_centroids_centered: Mapping[str, Sequence[float]]
    b_other: float
    kappa_os: float
    tau_os: float
    T_0: float
    gamma_mc: Sequence[float]
    non_host_priors: Sequence[float] | None
    epsilon_smooth: float


class AstraOutputContent(TypedDict, total=False):
    type: str
    text: str


class AstraOutputItem(TypedDict, total=False):
    content: Sequence[AstraOutputContent]


class AstraUsageDetails(TypedDict, total=False):
    audio_tokens: int
    cached_tokens: int
    text_tokens: int


class AstraUsage(TypedDict, total=False):
    input_tokens: int
    output_tokens: int
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    input_tokens_details: AstraUsageDetails
    prompt_tokens_details: AstraUsageDetails


class AstraReply(TypedDict, total=False):
    actual_heard: str
    match_status: str
    speaker: str
    split: bool
    clause_speakers: Sequence[str]
    output_text: str
    output: Sequence[AstraOutputItem]
    usage: AstraUsage
    id: str
    model: str
    _key_tier: str
    _request_id: str
    _response_model: str
    _route_tag: str


class AstraAudioSpanPart(TypedDict, total=False):
    type: str
    text: str
    label: str
    start_ms: int
    end_ms: int
    pad_ms: int
    role: str


class AstraRemoteJobItem(TypedDict):
    idx: int
    runs: int
    model: str
    effort: str
    instructions: str
    max_output_tokens: int
    content: list[AstraAudioSpanPart]


class AstraRemoteCueResult(TypedDict, total=False):
    replies: list[AstraReply]
    request_record: responses_audio.Record
    error: str


class AstraRemoteOutDoc(TypedDict, total=False):
    schema: str
    ok: bool
    fatal_error: str
    items: Mapping[str, AstraRemoteCueResult]
    cpa_events: list[Mapping[str, str | int | float | bool | AstraUsage]]


class S3WideStatus(TypedDict, total=False):
    enabled: bool
    status: str
    candidate_count: int
    reviewed: int
    error: str


class AstraReviewOutcome(TypedDict, total=False):
    verdict: str
    speaker: str
    clause_speakers: list[str]
    runs: int
    error: str
    request_record: responses_audio.Record


class SingleVodRow(TypedDict, total=False):
    idx: int
    start_ms: int
    end_ms: int
    text: str
    speaker: str
    s0_speaker: str
    host_llr: float
    other_mass: float
    margin: float
    p_all: dict[str, float]
    p_graph: dict[str, float]
    parts: list[ClausePart] | None
    review: AstraReviewOutcome | None


class SingleVodClipResult(TypedDict, total=False):
    schema: str
    host: str
    tier: str
    classes_all: list[str]
    classes_graph: list[str]
    anchored_guests: list[str]
    s3_wide_status: S3WideStatus
    rows: list[SingleVodRow]
