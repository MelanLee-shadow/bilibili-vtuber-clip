"""Compatibility facade for structured chat evidence and finalization.

Implementation lives in the single-direction dependency chain
``chat_evidence -> chat_repair -> chat_proposals``.
"""

from __future__ import annotations

from src.autoslice.jingting_chunker import parse_srt_cues as parse_srt_cues
from src.autoslice.chat_evidence import canonicalize_hard_surfaces as canonicalize_hard_surfaces, canonicalize_hard_meme_surfaces as canonicalize_hard_meme_surfaces, ChatEvidence as ChatEvidence, ReferentEntity as ReferentEntity, ReferentGroup as ReferentGroup, normalize_chat_text as normalize_chat_text, canonicalize_japanese_native_script_surfaces as canonicalize_japanese_native_script_surfaces, load_referent_groups as load_referent_groups, recording_start_epoch_ms as recording_start_epoch_ms  # noqa: F401
