"""Step bodies 0-7 of the manual-lane pipeline.  Steps 8-10 are in stage_package.py.

Each function takes a runner.Ctx, does its work through ctx.adapters, and returns a StepOutcome.  Media work
runs on OCI3 through short script bodies; judgements go to CPA through adapters.cpa and are adopted as given.
A step fails only when a tool fails or an input is missing.

TASK-13: the bodies live in one module per step (srt_text, step_io, step_cut, step3_*, step_import, step4_speaker,
step5_burn, step6_cover, step6_title, step7_tags); this module re-exports every name they define, so callers,
variant_c (si.<name>) and the tests keep `stage_impl.<name>`.  New code imports from the step module itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .. import provider_failure_class as pfc

if TYPE_CHECKING:
    from pathlib import Path

if TYPE_CHECKING:
    DANMAKU_XML_ROOT: str
    SPEAKER_V8_ENV: str
    COVER_FONT_REMOTE: str
    COVER_REDRAW: Path
    COVER_RENDERER: Path
    REMOTE_FONTS: str
    REMOTE_LANE_FONTS: str
    ROOM_ID: int
    HOST_LABEL: str

from .srt_text import (
    _TS_RE as _TS_RE,
    _as_int as _as_int,
    _context_lines as _context_lines,
    _json_from_text as _json_from_text,
    _parse_ts as _parse_ts,
    fmt_ts as fmt_ts,
    format_srt as format_srt,
    parse_srt as parse_srt,
    window_cues as window_cues,
)
from .step3_adjudicate import (
    ADJUDICATE_MODES as ADJUDICATE_MODES,
    DEFAULT_ADJUDICATE_MODE as DEFAULT_ADJUDICATE_MODE,
    LONE_DROPPED as LONE_DROPPED,
    MISHEARING_PAIRS as MISHEARING_PAIRS,
    PROPER_NOUNS as PROPER_NOUNS,
    STRICT_RULES as STRICT_RULES,
    WINDOW_ASR_DOC as WINDOW_ASR_DOC,
    _adjudicate_all as _adjudicate_all,
    _attach_work_lookups as _attach_work_lookups,
    _confusion_lines as _confusion_lines,
    _corrected_cues as _corrected_cues,
    _final_cues as _final_cues,
    _lookup_process as _lookup_process,
    _participant_line as _participant_line,
    adjudicate_mode as adjudicate_mode,
    first_pass_view as first_pass_view,
    hold_line as hold_line,
    lone_char_line as lone_char_line,
    record_lone as record_lone,
    resolve_concatenation as resolve_concatenation,
)
from .step3_doubts import (
    EVIDENCE_KEYS as EVIDENCE_KEYS,
    decided_doubt as decided_doubt,
    doubt_entry as doubt_entry,
    evidence_extra as evidence_extra,
    gated_outcome as gated_outcome,
    lone_and_holds as lone_and_holds,
    state_counts as state_counts,
    write_subtitles as write_subtitles,
)
from . import step3_evidence as _step3_evidence, step4_speaker as _step4_speaker, step6_cover as _step6_cover, step_io as _step_io
from .step3_evidence import (
    ADJUDICATE_BATCH as ADJUDICATE_BATCH,
    REVIEWER_SOURCE as REVIEWER_SOURCE,
    LAST_ASR_WINDOW_STATS as LAST_ASR_WINDOW_STATS,
    LAST_LISTEN_STATS as LAST_LISTEN_STATS,
    LISTEN_MARGIN_S as LISTEN_MARGIN_S,
    LISTEN_MODELS as LISTEN_MODELS,
    M38 as M38,
    WHOLE_WITNESS_DEFAULT as WHOLE_WITNESS_DEFAULT,
    WITNESS_ENV as WITNESS_ENV,
    _asr_window_lines as _asr_window_lines,
    _asr_window_pass as _asr_window_pass,
    _asr_witnesses as _asr_witnesses,
    _audio_attach_line as _audio_attach_line,
    _audio_lines as _audio_lines,
    _danmaku_lines as _danmaku_lines,
    _evidence_for_cue as _evidence_for_cue,
    _evidence_process as _evidence_process,
    _reviewer_final as _reviewer_final,
    _listen_pass as _listen_pass,
    _parse_listen_counts as _parse_listen_counts,
    _pass_tag as _pass_tag,
    _readings_for_cue as _readings_for_cue,
    _trimmed_readings as _trimmed_readings,
    _whole_clip_sources as _whole_clip_sources,
    asr_window_billed as asr_window_billed,
    reviewer_label_rows as reviewer_label_rows,
    listen_windows as listen_windows,
    whole_witnesses as whole_witnesses,
    witness_status_line as witness_status_line,
)
from .step3_subtitles import (
    FREE_ASR_PROVIDERS as FREE_ASR_PROVIDERS,
    FREE_ASR_TOOL as FREE_ASR_TOOL,
    _adjudicate_doubts as _adjudicate_doubts,
    _fetch_free_asr as _fetch_free_asr,
    _full_listening as _full_listening,
    _sort_cues as _sort_cues,
    _splice_guard as _splice_guard,
    _step3_body as _step3_body,
    free_asr_body as free_asr_body,
    parallel_line as parallel_line,
    step3_subtitles as step3_subtitles,
)
from .step4_speaker import (
    PERSONA as PERSONA,
    SPEAKER_CLUSTER_SCRIPT as SPEAKER_CLUSTER_SCRIPT,
    SPEAKER_V8_SCRIPT as SPEAKER_V8_SCRIPT,
    _reviewer_speaker_rows as _reviewer_speaker_rows,
    _label_host_lines as _label_host_lines,
    _label_speakers as _label_speakers,
    _mixed_by_cue as _mixed_by_cue,
    _moss_voiceprint_names as _moss_voiceprint_names,
    _speaker_chunks as _speaker_chunks,
    _speaker_clusters as _speaker_clusters,
    _speaker_from_preds as _speaker_from_preds,
    _speaker_import as _speaker_import,
    _speaker_v8 as _speaker_v8,
    plain_text_of as plain_text_of,
    speaker_context_lines as speaker_context_lines,
    step4_speaker as step4_speaker,
)
from .step5_burn import (
    step5_burn as step5_burn,
)
from .step6_cover import (
    COVER_AI_ROUTES as COVER_AI_ROUTES,
    COVER_CANDIDATES_TOOL as COVER_CANDIDATES_TOOL,
    COVER_DANMAKU_FALLBACK as COVER_DANMAKU_FALLBACK,
    COVER_DRAWN_ROUTES as COVER_DRAWN_ROUTES,
    COVER_FACE_BOX as COVER_FACE_BOX,
    COVER_FACE_FLOOR_PX as COVER_FACE_FLOOR_PX,
    COVER_FRAME_H as COVER_FRAME_H,
    COVER_FRAME_W as COVER_FRAME_W,
    COVER_PERSON_FALLBACK as COVER_PERSON_FALLBACK,
    COVER_RECENT_STYLES as COVER_RECENT_STYLES,
    COVER_RETRIES as COVER_RETRIES,
    COVER_STYLES as COVER_STYLES,
    COVER_TEXT_TOO_LONG as COVER_TEXT_TOO_LONG,
    cover_line_limits as cover_line_limits,
    cover_lines_overflow as cover_lines_overflow,
    FRAME_OFFSETS_S as FRAME_OFFSETS_S,
    PEER_FACE_RATIO_MAX as PEER_FACE_RATIO_MAX,
    _reading_key as _reading_key,
    _cover_brief as _cover_brief,
    _cover_frame_time as _cover_frame_time,
    _frame_choice as _frame_choice,
    _lane_covers as _lane_covers,
    _pick_cover_frame as _pick_cover_frame,
    _rect_overlap as _rect_overlap,
    _render_cover as _render_cover,
    _scored_rows as _scored_rows,
    _valid_boxes as _valid_boxes,
    blur_boxes as blur_boxes,
    cover_calls_line as cover_calls_line,
    cover_candidate_calls as cover_candidate_calls,
    cover_composition_key as cover_composition_key,
    cover_host_side as cover_host_side,
    cover_peers as cover_peers,
    cover_plan as cover_plan,
    cover_repeats as cover_repeats,
    cover_stages as cover_stages,
    cover_vision_calls as cover_vision_calls,
    peer_face_vetoes as peer_face_vetoes,
    subtract_rect as subtract_rect,
    utc_now_iso as utc_now_iso,
)
from .step6_title import (
    TITLE_MAX_REGEN as TITLE_MAX_REGEN,
    TITLE_RULES as TITLE_RULES,
    _feedback_text as _feedback_text,
    pick_title as pick_title,
    publish_gate_violations as publish_gate_violations,
    step6_title_cover as step6_title_cover,
    title_checks as title_checks,
    title_judge as title_judge,
)
from .step7_tags import (
    step7_tags as step7_tags,
)
from .step_cut import (
    _boundary_prompt as _boundary_prompt,
    _probe_summary as _probe_summary,
    _snap_cut_points as _snap_cut_points,
    step0_dedupe as step0_dedupe,
    step1_boundary as step1_boundary,
    step2_cut as step2_cut,
)
from .step_import import (
    IMPORT_DIR as IMPORT_DIR,
    IMPORT_FILES as IMPORT_FILES,
    IMPORT_REDO as IMPORT_REDO,
    _import_doubts as _import_doubts,
    _import_meaning as _import_meaning,
    _step3_import as _step3_import,
    imported as imported,
    record_import as record_import,
)
from .step_io import (
    PKG_ROOT as PKG_ROOT,
    PROMPTS as PROMPTS,
    PRONOUN_RULE as PRONOUN_RULE,
    REMOTE_TOOLS as REMOTE_TOOLS,
    TWO_SPEAKER_FIELDS as TWO_SPEAKER_FIELDS,
    TWO_SPEAKER_RULES as TWO_SPEAKER_RULES,
    _ask_cpa as _ask_cpa,
    _clip as _clip,
    _cpa_cache_path as _cpa_cache_path,
    _cpa_ok as _cpa_ok,
    _fail as _fail,
    _local as _local,
    _log as _log,
    _mac_bcut_cues as _mac_bcut_cues,
    _render as _render,
    _run_remote as _run_remote,
    linked_session as linked_session,
    two_speaker_doubts as two_speaker_doubts,
)

pfc.install_dynamic_aliases(
    {
        "DANMAKU_XML_ROOT": (_step3_evidence, "DANMAKU_XML_ROOT"),
        "SPEAKER_V8_ENV": (_step4_speaker, "SPEAKER_V8_ENV"),
        "COVER_FONT_REMOTE": (_step6_cover, "COVER_FONT_REMOTE"),
        "COVER_REDRAW": (_step6_cover, "COVER_REDRAW"),
        "COVER_RENDERER": (_step6_cover, "COVER_RENDERER"),
        "REMOTE_FONTS": (_step_io, "REMOTE_FONTS"),
        "REMOTE_LANE_FONTS": (_step_io, "REMOTE_LANE_FONTS"),
        "ROOM_ID": (_step_io, "ROOM_ID"),
        "HOST_LABEL": (_step_io, "HOST_LABEL"),
    }
)
