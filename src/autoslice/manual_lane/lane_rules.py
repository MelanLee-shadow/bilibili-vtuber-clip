"""The lane's rule switches and numbers (assets/manual_lane/lane_rules.json, TASK-28: the e05 coach advice written into
the generator).  One reader: rules(section) returns that section as a dict; MANUAL_LANE_RULES=<path> reads another file
(an experiment, a test).  The file is read once per path."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias, TypedDict, cast, overload

if TYPE_CHECKING:
    from src.autoslice.cpa_gemini_client import JsonValue

RULES_FILE = Path(__file__).resolve().parents[3] / "assets" / "manual_lane" / "lane_rules.json"
SCHEMA = "manual-lane.rules.v1"


class _RuleMetadata(TypedDict, total=False):
    _doc: str
    source: str


class DetectionRules(_RuleMetadata, total=False):
    content_key: bool
    small_words: str
    pronouns_one_class: str
    one_side_empty: bool
    near_name: bool
    latin_unknown: bool
    latin_min_letters: int
    latin_common_words: list[str]
    latin_source: str


class ListeningRules(_RuleMetadata, total=False):
    models: dict[str, list[str]]
    ladder: str
    whole_witness: str
    escalate_without_reading: bool
    change_needs_listening: bool
    change_source: str


class CandidateRules(_RuleMetadata, total=False):
    gemini_min_overlap: float
    single_source_min_chars: int
    repeat_variants_join_current: bool


class OrphanRules(_RuleMetadata, total=False):
    enabled: bool
    min_content_chars: int
    neighbour_s: float
    repeat_coverage: float


class SplitRules(_RuleMetadata, total=False):
    enabled: bool
    min_content_chars: int


class SpeakerRules(_RuleMetadata, total=False):
    two_person_host_min: float
    multi_person_host_min: float
    multi_person_known_host_min: float
    multi_person_from: int
    two_person_mid: list[float]
    review_mid: bool


class SpeakerInclipRules(_RuleMetadata):
    enabled: bool
    min_anchor_chars: int
    max_short_chars: int
    score_midpoint: float
    margin: float
    host_margin_v8_threshold: float
    host_margin_v8: float
    baseline_min_coverage: float
    opposite_split_max_ms: int
    opposite_split_fraction: float
    anchor_min_cluster_coverage: float
    anchor_max_competing_coverage: float
    min_anchors: int
    purity: float
    cross_cluster_max_ms: int
    cross_cluster_min_fraction: float
    min_named_coverage: float
    min_word_coverage: float
    clock_tolerance_ms: int


class OtherVoicesRules(_RuleMetadata, total=False):
    screen_frames: int
    screen_min_hits: int
    cue_frame_every_s: float
    cue_frames_max: int
    own_subtitles_share: float
    screen_window_s: float
    on_screen_min: float
    static_text_share: float
    unshown_min_letters: int
    own_time_reach_s: float
    unshown_max_shown: float
    whole_witness_only_with_others: bool
    voice_min_share: float
    voice_min_run: int
    voice_source: str


class EffortPurpose(TypedDict, total=False):
    model: str
    effort: str
    max_output_tokens: int
    reason: str
    source: str


class EffortRules(_RuleMetadata, total=False):
    default: str
    purposes: dict[str, EffortPurpose]


class CpaRules(_RuleMetadata, total=False):
    model: str
    vision_model: str
    fallback_model: str
    fallback_efforts: dict[str, str]
    fallback_min_output_tokens: int
    judge_purposes: list[str]


class TitlePipelineRules(_RuleMetadata, total=False):
    polish_enabled: bool
    polish_min_candidates: int
    blind_read_enabled: bool
    pure_gemini: bool
    gemini_models: dict[str, EffortPurpose]


class NameConsistencyRules(_RuleMetadata, total=False):
    enabled: bool
    min_syllables: int
    max_syllables: int


class ProviderLimit(TypedDict, total=False):
    limit: int
    source: str


class ConcurrencyRules(_RuleMetadata, total=False):
    cpa: ProviderLimit
    lookup: ProviderLimit
    host_encode: ProviderLimit
    subtitle_agent: ProviderLimit


class SubtitleAgentRules(_RuleMetadata, total=False):
    samples: int


class TrimThanksWordsRules(_RuleMetadata, total=False):
    words: list[str]


class ScreenWorkRules(_RuleMetadata, total=False):
    enabled: bool


class GraphContextRules(_RuleMetadata, total=False):
    neighbours_per_entity: int
    lines_per_clip: int
    neighbour_kinds: list[str]
    limits_source: str


class CoverRules(_RuleMetadata, total=False):
    face_target_frac: float
    face_floor_frac: float
    panel_slant_px: int
    panel_rule_px: int
    punch_floor_px: int
    face_center_x_frac: float
    frame_chin_margin_frac: float
    chin_margin_frac: float
    text_zone_top_px: int
    text_zone_gap_px: int
    text_line_share: list[float]
    text_safe_width_px: int
    text_stagger_px: int
    first_line_max_px: int
    first_line_min_px: int
    column_rows_max: int
    column_punch_row_max_chars: int
    column_context_row_max_chars: int
    punch_start_px: int
    punch_line_max_chars: int
    first_line_max_chars: int
    thumb_width_px: int
    layout_order: list[str]
    face_top_min_px: int
    face_top_default_px: int
    layer_top_min_px: int
    sticker_face_center_x_frac: float
    fans_main_center_x_frac: float
    fans_x_px: int
    fans_h_px: int
    fans_bottom_bleed_px: int


class AudioUnderSubtitleRules(_RuleMetadata, total=False):
    noise_db: float
    min_subtitle_s: float
    edge_tolerance_s: float


class AutoRules(_RuleMetadata, total=False):
    media_min_bytes: int
    final_keep_days: int


class DiscoverRules(_RuleMetadata, total=False):
    stub_max_bytes: int
    settle_minutes: int
    lone_danmaku_hours: int
    broadcast_day_start_hour: int
    stream_gap_minutes: int
    recording_cut_minutes: int
    direct_keep_days: int
    recording_gap_min_seconds: float
    auto_not_before: str
    auto_recent_dates: int
    beat_window_ms: int
    beat_overlap_ms: int
    beat_merge_gap_ms: int
    beat_recall_limit: int
    recall_max_candidates: int
    min_confidence: float
    per_segment_soft_cap: int
    base_talk_seats: int


if TYPE_CHECKING:
    RuleSection: TypeAlias = (DetectionRules | ListeningRules | CandidateRules | OrphanRules | SplitRules
                              | SpeakerRules | SpeakerInclipRules | OtherVoicesRules | CpaRules
                              | EffortRules | TitlePipelineRules | NameConsistencyRules | ConcurrencyRules
                              | TrimThanksWordsRules | ScreenWorkRules | SubtitleAgentRules | GraphContextRules | CoverRules | AudioUnderSubtitleRules | DiscoverRules | AutoRules | dict[str, JsonValue])


@lru_cache(maxsize=4)
def _load(path: str) -> dict[str, JsonValue]:
    doc = cast("dict[str, JsonValue]", json.loads(Path(path).read_text(encoding="utf-8")))
    if doc.get("schema") != SCHEMA:
        raise ValueError(f"{path}: schema must be {SCHEMA!r}")
    return doc


@overload
def rules(section: Literal["detection"]) -> DetectionRules: ...
@overload
def rules(section: Literal["listening"]) -> ListeningRules: ...
@overload
def rules(section: Literal["candidates"]) -> CandidateRules: ...
@overload
def rules(section: Literal["orphans"]) -> OrphanRules: ...
@overload
def rules(section: Literal["split"]) -> SplitRules: ...
@overload
def rules(section: Literal["speaker"]) -> SpeakerRules: ...
@overload
def rules(section: Literal["speaker_inclip"]) -> SpeakerInclipRules: ...
@overload
def rules(section: Literal["other_voices"]) -> OtherVoicesRules: ...
@overload
def rules(section: Literal["cpa"]) -> CpaRules: ...
@overload
def rules(section: Literal["effort"]) -> EffortRules: ...
@overload
def rules(section: Literal["title_pipeline"]) -> TitlePipelineRules: ...
@overload
def rules(section: Literal["name_consistency"]) -> NameConsistencyRules: ...
@overload
def rules(section: Literal["concurrency"]) -> ConcurrencyRules: ...
@overload
def rules(section: Literal["trim_thanks_words"]) -> TrimThanksWordsRules: ...
@overload
def rules(section: Literal["screen_work"]) -> ScreenWorkRules: ...
@overload
def rules(section: Literal["subtitle_agent"]) -> SubtitleAgentRules: ...
@overload
def rules(section: Literal["graph_context"]) -> GraphContextRules: ...
@overload
def rules(section: Literal["cover"]) -> CoverRules: ...
@overload
def rules(section: Literal["audio_under_subtitle"]) -> AudioUnderSubtitleRules: ...
@overload
def rules(section: Literal["discover"]) -> DiscoverRules: ...
@overload
def rules(section: str) -> RuleSection: ...


def rules(section: str) -> RuleSection:
    raw = _load(os.environ.get("MANUAL_LANE_RULES") or str(RULES_FILE))[section]
    return cast("RuleSection", dict(cast("Mapping[str, JsonValue]", raw)))


def speaker_inclip_rules() -> SpeakerInclipRules | None:
    """The in-clip speaker layer's rules, or None when the layer is off.  It is an optional layer: the switch off, or a
    rules file (MANUAL_LANE_RULES) without the section, means off, never an error.  The one definition of "is it on"."""
    try:
        config = rules("speaker_inclip")
    except KeyError:
        return None
    return config if config["enabled"] else None


def title_pipeline_rules() -> TitlePipelineRules:
    """Step 6 title enhancement chain config (6B polish, 6C blind read, pure Gemini mode)."""
    try:
        return rules("title_pipeline")
    except KeyError:
        return {}
