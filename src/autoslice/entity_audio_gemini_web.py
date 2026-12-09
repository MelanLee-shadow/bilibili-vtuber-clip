"""Gemini consumer-web provider behind the shared audio-witness interface."""

from __future__ import annotations

from pathlib import Path
from dataclasses import dataclass
from typing import Any, Mapping


ENTITY_AUDIO_GEMINI_WEB_ENABLED_ENV = "ENTITY_AUDIO_GEMINI_WEB_ENABLED"
ENTITY_AUDIO_GEMINI_WEB_MODEL_ENV = "ENTITY_AUDIO_GEMINI_WEB_MODEL"
ENTITY_AUDIO_GEMINI_WEB_COMMAND_ENV = "ENTITY_AUDIO_GEMINI_WEB_COMMAND"
ENTITY_AUDIO_GEMINI_WEB_PYTHON_ENV = "ENTITY_AUDIO_GEMINI_WEB_PYTHON"
ENTITY_AUDIO_GEMINI_WEB_PROFILE_ENV = "ENTITY_AUDIO_GEMINI_WEB_PROFILE"
ENTITY_AUDIO_GEMINI_WEB_BROWSER_ENV = "ENTITY_AUDIO_GEMINI_WEB_BROWSER"
ENTITY_AUDIO_GEMINI_WEB_USER_ENV = "ENTITY_AUDIO_GEMINI_WEB_USER"


@dataclass(frozen=True)
class _EntityProviderOutcome:
    observed: Any
    provider: str
    model: str
    prompt_path: Path
    response_path: Path
    accepted_key_tier: str | None
    paid_policy_stamp: Mapping[str, Any] | None
    provider_failures: list[dict[str, Any]]
    accepted_key_ordinal: int | None = None
    configured_key_count: int = 0
    served_from_cache: bool = False
    provider_receipt_sha256: str | None = None
    provider_model_label: str | None = None
    provider_model_status: str | None = None
    provider_input_sha256: str | None = None
