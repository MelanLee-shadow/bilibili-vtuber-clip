from __future__ import annotations

import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autoslice.auto_review import DecisionAction, ReviewDecision  # noqa: F401
from src.autoslice.boundary_resolver import BoundaryResolution  # noqa: F401
from src.autoslice.review_evidence import SourceCue  # noqa: F401
from src.autoslice.source_context_executor import SourceContextExecutionResult  # noqa: F401
from src.autoslice.subtitle_rendering import _format_ass_time, _write_sapphire_ass_from_srt  # noqa: F401


from src.autoslice.shadow_review import _sha256  # noqa: F401


from src.autoslice.recut_materialization import MATERIALIZED_RECUT_SCHEMA_VERSION, _burn_preview_subtitles, _song_stream_contract  # noqa: F401


# Title policy applies only to LLM-generated titles. Manual titles still pass
# through untouched in ``_stage_publish_draft``.  Keep these imports explicit
# because tests and older callers also import the compatibility names here.
from src.autoslice.title_policy import _ensure_title_prefix, _title_policy_violations  # noqa: F401


from src.autoslice.cover_generation import _COVER_BASE_FILL, _COVER_BG_BUSY, _COVER_BG_CALM, _COVER_CANVAS, _COVER_CLOSING_PUNCT, _COVER_HOOK_COLORS, _COVER_LAYOUT_RENDER, _COVER_MIN_EMPH, _COVER_OPENING_PUNCT, _COVER_REQUEST_SIZE, _COVER_SONG_LAYOUT, _COVER_TALK_LAYOUTS, _CoverFontChoice, _cover_fallback_font_path, _normalize_cover_canvas  # noqa: F401
