"""The lane's rule switches and numbers (assets/manual_lane/lane_rules.json, TASK-28: the e05 coach advice written into
the generator).  One reader: rules(section) returns that section as a dict; MANUAL_LANE_RULES=<path> reads another file
(an experiment, a test).  The file is read once per path."""

from __future__ import annotations

import functools
import importlib
import inspect
import json
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeAlias, TypedDict, TypeVar, cast, overload

if TYPE_CHECKING:
    from src.autoslice.cpa_gemini_client import JsonValue

_F = TypeVar("_F", bound=Callable[..., Any])


def _mk_contract(pred: Callable[..., bool], check_result: bool) -> Callable[[_F], _F]:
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

        return cast(_F, _wrap)
    return _dec


def require(pred: Callable[..., bool], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
    return _mk_contract(pred, False)


def ensure(pred: Callable[..., bool], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
    return _mk_contract(pred, True)


if not TYPE_CHECKING:
    try:
        _icontract = importlib.import_module("icontract")
        ensure, require = _icontract.ensure, _icontract.require
    except ImportError:
        pass

RULES_FILE = Path(__file__).resolve().parents[3] / "assets" / "manual_lane" / "lane_rules.json"
SCHEMA = "manual-lane.rules.v1"


class _RuleMetadata(TypedDict, total=False):
    _doc: str
    source: str


class LocalXasrRules(TypedDict, total=False):
    model_dir: str
    encoder: str
    decoder: str
    joiner: str
    tokens: str
    bpe_vocab: str
    modeling_unit: str
    decoding_method: str
    num_threads: int
    hotwords_score: float
    chunk_min_s: float
    chunk_max_s: float
    chunk_hard_max_s: float
    valley_window_ms: int
    valley_stride_ms: int
    overlap_s: float
    silence_dbfs: float
    lag_ms: int
    max_token_char_ms: int
    min_token_cap_ms: int


class AsrRules(_RuleMetadata, total=False):
    bcut_enabled: bool
    discover_chain: list[str]
    discover_chain_with_bcut: list[str]
    step3_primary: str
    step3_secondary: str
    step3_primary_with_bcut: str
    step3_secondary_with_bcut: str
    silence_dropping_only_providers: list[str]
    word_time_preference: list[str]
    local_xasr: LocalXasrRules


@dataclass(frozen=True)
class AsrPlan:
    bcut_enabled: bool
    discover_chain: tuple[str, ...]
    step3_primary: str
    step3_secondary: str
    silence_dropping_only: frozenset[str]
    word_time_preference: tuple[str, ...]

    @property
    def step3_pair(self) -> tuple[str, str]:
        return (self.step3_primary, self.step3_secondary)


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
    window_mai_mode: Literal["all", "proper_noun_only", "off"]
    window_mai_max_s: float
    window_mai_margin_s: float
    window_mai_merge_gap_s: float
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
    display_slack_s: float
    on_screen_min: float
    static_text_share: float
    unshown_min_letters: int
    own_time_reach_s: float
    unshown_max_shown: float
    measured_on: dict[str, list[str]]     # per threshold, the clips it was measured on (see thinly_measured)
    whole_witness_only_with_others: bool
    voice_min_share: float
    voice_min_run: int
    voice_source: str


class EffortPurpose(TypedDict, total=False):
    same_as: str            # the purpose whose model, effort and output cap this one takes (resolve_purposes)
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
    fallback_models: dict[str, str]
    fallback_efforts: dict[str, str]
    fallback_min_output_tokens: int
    judge_purposes: list[str]


class TitlePipelineRules(_RuleMetadata, total=False):
    pure_gemini: bool
    gemini_models: dict[str, EffortPurpose]


class SplitVoteRules(_RuleMetadata, total=False):
    enabled: bool
    overruled: bool
    particles: str


class CurseRuleRules(_RuleMetadata, total=False):
    enabled: bool
    listening_model: str | None     # the one neutral-listening model (curse_rule); None: no heavy curse is written automatically
    listening_answers: int
    drafts: int
    min_soft_lines: int


class NameConsistencyRules(_RuleMetadata, total=False):
    enabled: bool
    min_syllables: int
    max_syllables: int
    near_sound_doc: str
    near_sound_source: str
    near_sound_enabled: bool
    near_sound_min_cues: int
    near_sound_initial_families: list[str]
    near_sound_classifier_chars: str
    sibling_doc: str
    sibling_source: str
    sibling_enabled: bool
    sibling_min_chars: int
    sibling_max_chars: int


class ProviderLimit(TypedDict, total=False):
    limit: int      # a resource's fixed places (host_encode only); an API provider has none
    start: int      # where an API provider's adaptive gate starts; not a ceiling
    source: str


class ConcurrencyRules(_RuleMetadata, total=False):
    cpa: ProviderLimit
    lookup: ProviderLimit
    host_encode: ProviderLimit


class SubtitleAgentRules(_RuleMetadata, total=False):
    samples: int
    linked_sessions: bool


class SubtitleModelsRules(_RuleMetadata, total=False):
    mode: Literal["hybrid", "sol"]
    steps: list[str]
    hybrid: dict[str, str]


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
    stale_days: int


class DiscoverRules(_RuleMetadata, total=False):
    stub_max_bytes: int
    settle_minutes: int
    lone_danmaku_hours: int
    broadcast_day_start_hour: int
    stream_gap_minutes: int
    recording_cut_minutes: int
    kept_day_report_days: int
    spool_fed_days: int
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


if TYPE_CHECKING:
    RuleSection: TypeAlias = (DetectionRules | ListeningRules | CandidateRules | OrphanRules | SplitRules
                              | SpeakerRules | SpeakerInclipRules | OtherVoicesRules | CpaRules
                              | EffortRules | TitlePipelineRules | NameConsistencyRules | SplitVoteRules | CurseRuleRules | ConcurrencyRules
                              | TrimThanksWordsRules | ScreenWorkRules | SubtitleAgentRules | SubtitleModelsRules | GraphContextRules | CoverRules | AudioUnderSubtitleRules | DiscoverRules | AutoRules | dict[str, JsonValue])


@lru_cache(maxsize=8)
def _load_cached(path: str, ov_path: str, _ov_mtime_ns: int) -> dict[str, JsonValue]:
    from src.autoslice import provider_failure_class as pfc

    raw = cast("dict[str, JsonValue]", json.loads(Path(path).read_text(encoding="utf-8")))
    if raw.get("schema") != SCHEMA:
        raise ValueError(f"{path}: schema must be {SCHEMA!r}")
    env = {pfc.MODELS_ENV: ov_path} if ov_path else {}
    return cast("dict[str, JsonValue]", pfc.apply_models_override(cast("dict[str, object]", raw), Path(path), env))


def _load(path: str) -> dict[str, JsonValue]:
    from src.autoslice import provider_failure_class as pfc

    ov = pfc.models_override_path(Path(path))
    mtime_ns = ov.stat().st_mtime_ns if ov is not None and ov.is_file() else -1
    return _load_cached(path, str(ov) if ov is not None else "", mtime_ns)


PURPOSE_SETTINGS = ("model", "effort", "max_output_tokens")


def resolve_purposes(purposes: Mapping[str, EffortPurpose]) -> dict[str, EffortPurpose]:
    """`effort.purposes` with every `same_as` entry taking the settings (model, effort, max_output_tokens) of the purpose it
    names, and keeping its own reason and source (the resolved entry is a plain one: no `same_as`, so a resolved section written back
    to a rules file is still valid and resolves to itself).  A purpose that does the same job as another is written as that reference,
    so the job's model and tier have one definition.  A reference to an entry that is not there, a loop of references, or an
    entry that also writes settings of its own is an error, raised here, whoever reads the section."""
    resolved: dict[str, EffortPurpose] = {}

    def settle(name: str, trail: tuple[str, ...]) -> EffortPurpose:
        if name in trail:
            raise ValueError("effort.purposes same_as loops: " + " -> ".join((*trail[trail.index(name):], name)))
        if name not in resolved:
            entry = purposes[name] or {}
            target = entry.get("same_as")
            if target is None:
                resolved[name] = entry
            else:
                if target not in purposes:
                    raise ValueError(f"effort.purposes.{name}.same_as names {target!r}, which is not a purpose")
                own = [key for key in PURPOSE_SETTINGS if key in entry]
                if own:
                    raise ValueError(f"effort.purposes.{name} has same_as and its own {own}: the settings are {target}'s alone")
                base = settle(target, (*trail, name))
                resolved[name] = cast(EffortPurpose, {**{key: base[key] for key in PURPOSE_SETTINGS if key in base},
                                                      **{key: value for key, value in entry.items() if key != "same_as"}})
        return resolved[name]

    return {name: settle(name, ()) for name in purposes}


@overload
def rules(section: Literal["asr"]) -> AsrRules: ...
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
def rules(section: Literal["split_vote"]) -> SplitVoteRules: ...
@overload
def rules(section: Literal["curse_rule"]) -> CurseRuleRules: ...
@overload
def rules(section: Literal["concurrency"]) -> ConcurrencyRules: ...
@overload
def rules(section: Literal["trim_thanks_words"]) -> TrimThanksWordsRules: ...
@overload
def rules(section: Literal["screen_work"]) -> ScreenWorkRules: ...
@overload
def rules(section: Literal["subtitle_agent"]) -> SubtitleAgentRules: ...
@overload
def rules(section: Literal["subtitle_models"]) -> SubtitleModelsRules: ...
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
    raw = dict(cast("Mapping[str, JsonValue]", _load(os.environ.get("MANUAL_LANE_RULES") or str(RULES_FILE))[section]))
    if section == "effort" and isinstance(raw.get("purposes"), dict):     # the one place `same_as` is read: every reader sees values
        raw["purposes"] = cast("JsonValue", resolve_purposes(cast("Mapping[str, EffortPurpose]", raw["purposes"])))
    return cast("RuleSection", raw)


def thinly_measured(section: str, at_least: int = 2) -> dict[str, list[str]]:
    """The numbers of a rules section that its `measured_on` records on fewer than `at_least` clips: a number set on
    one clip is a starting value, not a measured one (other_voices: 851360 only).  The deployment preflight lists them."""
    measured = rules(section).get("measured_on") or {}
    return {key: list(clips) for key, clips in measured.items() if len(clips) < at_least}


def speaker_inclip_rules() -> SpeakerInclipRules | None:
    """The in-clip speaker layer's rules, or None when the layer is off.  It is an optional layer: the switch off, or a
    rules file (MANUAL_LANE_RULES) without the section, means off, never an error.  The one definition of "is it on"."""
    try:
        config = rules("speaker_inclip")
    except KeyError:
        return None
    return config if config["enabled"] else None


class SingleVodReviewRules(_RuleMetadata, total=False):
    enabled: bool
    model: str
    effort: str
    runs: int
    max_lines: int
    margin_long: float
    margin_short: float
    short_threshold_s: float
    sound_share_min: float


def single_vod_review_rules() -> SingleVodReviewRules:
    """Single-VOD (N=1) S3-Wide selective Astra review settings with safe defaults."""
    defaults: SingleVodReviewRules = {
        "enabled": False,
        "model": "gpt-6.3-astra",
        "effort": "medium",
        "runs": 2,
        "max_lines": 24,
        "margin_long": 0.75,
        "margin_short": 0.85,
        "short_threshold_s": 0.85,
        "sound_share_min": 0.40,
    }
    try:
        raw = rules("single_vod_review")
    except KeyError:
        return defaults
    merged = dict(defaults)
    merged.update(dict(raw))
    return cast(SingleVodReviewRules, merged)


WindowMaiMode = Literal["all", "proper_noun_only", "off"]
VALID_WINDOW_MAI_MODES: frozenset[str] = frozenset({"all", "proper_noun_only", "off"})


@dataclass(frozen=True)
class WindowMaiConfig:
    mode: WindowMaiMode
    max_s: float
    margin_s: float
    merge_gap_s: float


def window_mai_config() -> WindowMaiConfig:
    """Resolve Step 3 window_mai gate parameters from lane_rules.listening + env overrides."""
    try:
        cfg = rules("listening")
    except KeyError:
        cfg = {}
    raw_mode = os.environ.get("MANUAL_LANE_WINDOW_MAI_MODE")
    mode_s = (raw_mode if raw_mode is not None and raw_mode.strip() else str(cfg.get("window_mai_mode") or "proper_noun_only")).strip().lower()
    if mode_s not in VALID_WINDOW_MAI_MODES:
        raise ValueError(f"window_mai_mode must be one of {sorted(VALID_WINDOW_MAI_MODES)}, got {mode_s!r}")
    raw_max = os.environ.get("MANUAL_LANE_WINDOW_MAI_MAX_S")
    max_val = float(raw_max.strip()) if (raw_max is not None and raw_max.strip()) else float(cfg.get("window_mai_max_s", 25.0))
    margin_val = float(cfg.get("window_mai_margin_s", 1.5))
    gap_val = float(cfg.get("window_mai_merge_gap_s", 1.0))
    if not (math.isfinite(max_val) and max_val >= 0.0):
        raise ValueError(f"window_mai_max_s must be finite and >= 0, got {max_val!r}")
    if not (math.isfinite(margin_val) and margin_val >= 0.0 and math.isfinite(gap_val) and gap_val >= 0.0):
        raise ValueError("window_mai_margin_s and window_mai_merge_gap_s must be finite and >= 0")
    return WindowMaiConfig(cast(WindowMaiMode, mode_s), max_val, margin_val, gap_val)


_DEFAULT_ASR_RULES: AsrRules = {
    "bcut_enabled": False,
    "discover_chain": ["jianying", "local_xasr"],
    "discover_chain_with_bcut": ["bcut", "jianying", "local_xasr"],
    "step3_primary": "jianying",
    "step3_secondary": "local_xasr",
    "step3_primary_with_bcut": "bcut",
    "step3_secondary_with_bcut": "jianying",
    "silence_dropping_only_providers": ["volc2"],
    "word_time_preference": ["jianying", "bcut", "local_xasr"],
}


def _dedup_providers(items: str | list[str] | tuple[str, ...] | None) -> list[str]:
    out: list[str] = []
    if isinstance(items, str):
        raw_items: list[str] = [p.strip() for p in items.split(",")]
    elif isinstance(items, (list, tuple)):
        raw_items = [str(x) for x in items]
    else:
        return out
    for item in raw_items:
        name = item.strip()
        if name and name not in out:
            out.append(name)
    return out


def _parse_bool_env(val: str | None) -> bool | None:
    if val is None:
        return None
    low = val.strip().lower()
    if low in {"1", "true", "yes", "on"}:
        return True
    if low in {"0", "false", "no", "off"}:
        return False
    return None


@ensure(lambda result: result.step3_primary != result.step3_secondary)
@ensure(lambda result: result.step3_primary not in result.silence_dropping_only)
@ensure(lambda result: result.bcut_enabled or (
    "bcut" not in result.discover_chain and "bcut" not in (result.step3_primary, result.step3_secondary)
))
def resolve_asr_plan(
    asr_rules: AsrRules | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> AsrPlan:
    """Single source of truth for discover/compilation and Step 3 rough ASR provider routing."""
    if asr_rules is not None:
        cfg: AsrRules = asr_rules
    else:
        try:
            cfg = rules("asr")
        except KeyError:
            cfg = _DEFAULT_ASR_RULES
    env = os.environ if environ is None else environ

    bcut_override = _parse_bool_env(env.get("MANUAL_LANE_BCUT_ENABLED"))
    bcut_enabled = bool(cfg.get("bcut_enabled", False)) if bcut_override is None else bcut_override

    silence_dropping = frozenset(
        _dedup_providers(cfg.get("silence_dropping_only_providers") or ("volc2",))
    )

    def _allowed(p: str) -> bool:
        return bool(p) and (bcut_enabled or p != "bcut")

    def_chain = ("bcut", "jianying", "local_xasr") if bcut_enabled else ("jianying", "local_xasr")
    env_chain = (env.get("MANUAL_LANE_DISCOVER_ASR_CHAIN") or "").strip()
    if env_chain:
        raw_chain = _dedup_providers(env_chain)
    elif bcut_enabled and cfg.get("discover_chain_with_bcut"):
        raw_chain = _dedup_providers(cfg.get("discover_chain_with_bcut"))
    elif cfg.get("discover_chain"):
        raw_chain = _dedup_providers(cfg.get("discover_chain"))
    else:
        raw_chain = list(def_chain)
    chain = tuple(p for p in raw_chain if _allowed(p)) or def_chain

    def_prim = "bcut" if bcut_enabled else "jianying"
    env_prim = (env.get("MANUAL_LANE_STEP3_PRIMARY_ASR") or "").strip()
    if env_prim:
        raw_prim = env_prim
    elif bcut_enabled and cfg.get("step3_primary_with_bcut"):
        raw_prim = str(cfg.get("step3_primary_with_bcut") or "").strip()
    else:
        raw_prim = str(cfg.get("step3_primary") or "").strip()
    if raw_prim and _allowed(raw_prim) and raw_prim not in silence_dropping:
        prim = raw_prim
    else:
        prim = def_prim if def_prim not in silence_dropping else "jianying"

    def_sec = "local_xasr" if prim == "jianying" else "jianying"
    env_sec = (env.get("MANUAL_LANE_STEP3_SECONDARY_ASR") or "").strip()
    if env_sec:
        raw_sec = env_sec
    elif bcut_enabled and cfg.get("step3_secondary_with_bcut"):
        raw_sec = str(cfg.get("step3_secondary_with_bcut") or "").strip()
    else:
        raw_sec = str(cfg.get("step3_secondary") or "").strip()
    sec = raw_sec if (raw_sec and _allowed(raw_sec) and raw_sec != prim) else def_sec

    word_pref = tuple(_dedup_providers(cfg.get("word_time_preference") or ("jianying", "bcut", "local_xasr")))
    if not word_pref:
        word_pref = ("jianying", "bcut", "local_xasr")

    return AsrPlan(
        bcut_enabled=bcut_enabled,
        discover_chain=chain,
        step3_primary=prim,
        step3_secondary=sec,
        silence_dropping_only=silence_dropping,
        word_time_preference=word_pref,
    )


def asr_roles(clip_dir: Path | None = None) -> tuple[str, str]:
    """Resolve the (primary, secondary) rough ASR provider pair for `clip_dir`.

    1. Reads locked `clip_dir/asr/roles.json` when present and valid.
    2. Checks configured `resolve_asr_plan().step3_pair` on disk.
    3. Falls back to legacy `("bcut", "jianying")` when legacy `.srt` files exist without `roles.json`.
    """
    if clip_dir is not None:
        roles_path = clip_dir / "asr" / "roles.json"
        if roles_path.is_file():
            try:
                doc = json.loads(roles_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = None
            if isinstance(doc, dict):
                p1 = str(doc.get("primary") or "").strip()
                p2 = str(doc.get("secondary") or "").strip()
                if p1 and p2 and p1 != p2:
                    return (p1, p2)
    p1_cfg, p2_cfg = resolve_asr_plan().step3_pair
    if clip_dir is not None:
        asr_dir = clip_dir / "asr"
        if (asr_dir / f"{p1_cfg}.srt").is_file() and (asr_dir / f"{p2_cfg}.srt").is_file():
            return (p1_cfg, p2_cfg)
        has_bcut = (asr_dir / "bcut.srt").is_file()
        has_jy = (asr_dir / "jianying.srt").is_file()
        if has_bcut and has_jy:
            return ("bcut", "jianying")
        if has_bcut and not (asr_dir / f"{p1_cfg}.srt").is_file():
            return ("bcut", "jianying")
    return (p1_cfg, p2_cfg)


def primary_asr_srt_path(clip_dir: Path) -> Path:
    """Return the primary rough-ASR `.srt` path for `clip_dir` (roles.json / legacy-aware, always returns a Path)."""
    p1, p2 = asr_roles(clip_dir)
    candidates = tuple(dict.fromkeys((p1, "bcut", "jianying", "local_xasr", p2)))
    for name in candidates:
        path = clip_dir / "asr" / f"{name}.srt"
        if path.is_file() and path.stat().st_size > 0:
            return path
    for name in candidates:
        path = clip_dir / "asr" / f"{name}.srt"
        if path.is_file():
            return path
    return clip_dir / "asr" / f"{p1}.srt"
