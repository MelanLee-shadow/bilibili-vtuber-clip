#!/usr/bin/env python3
"""Apply reviewed speaker turns to a labelled SRT.

The important invariant is that an ASR cue is not a speaker boundary.  A single
source cue may therefore be replaced by two or more contiguous speaker turns.
Overrides are fail-closed against the source hash and the expected cue text and
timestamps so that a decision cannot silently drift onto another transcript.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.autoslice import provider_failure_class as pfc
from src.autoslice.channel_profile import ChannelProfile, load_channel_profile


SUBTITLE_BURN_STYLE_SCHEMA = "channel-subtitle-burn-style.v1"


if TYPE_CHECKING:
    CHANNEL_PROFILE: ChannelProfile
    HOST_SPEAKER: str
    GUEST_SPEAKER: str
    SPEAKER_LABELS: tuple[str, str]
    SPEAKERS: set[str]
    SPEAKER_SUBTITLE_STYLE_ID: str
    LDS_SAPPHIRE_STYLE: str
    GUEST_WHITE_STYLE: str


def _current_profile() -> ChannelProfile:
    prof = _DYN_SLOTS["CHANNEL_PROFILE"].get()
    assert isinstance(prof, ChannelProfile)
    return prof


def _current_host_speaker() -> str:
    return str(_DYN_SLOTS["HOST_SPEAKER"].get())


def _current_guest_speaker() -> str:
    return str(_DYN_SLOTS["GUEST_SPEAKER"].get())


def channel_burn_styles(profile=None) -> dict[str, str]:
    """{"host": ASS style value, "guest": ASS style value} of the channel; raises when the profile declares none."""
    profile = profile or _current_profile()
    path = profile.asset_file("subtitle_burn_style")
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema_version") != SUBTITLE_BURN_STYLE_SCHEMA:
        raise ValueError(f"{path}: schema_version is not {SUBTITLE_BURN_STYLE_SCHEMA}")
    styles = {}
    for key in ("host", "guest"):
        value = document.get(key)
        if not isinstance(value, str) or len(value.split(",")) != 22 or "\n" in value:
            raise ValueError(f"{path}: {key} is not one ASS style value (22 comma-separated fields after the name)")
        styles[key] = value
    return styles


_DYN_SLOTS: dict[str, pfc.DynamicAttrSlot] = {}
_DYN_SLOTS.update(
    pfc.install_dynamic_attrs(
        {
            "CHANNEL_PROFILE": lambda: load_channel_profile(ROOT),
            "HOST_SPEAKER": lambda: _current_profile().host_speaker_label,
            "GUEST_SPEAKER": lambda: _current_profile().guest_speaker_label,
            "SPEAKER_LABELS": lambda: (_current_host_speaker(), _current_guest_speaker()),
            "SPEAKERS": lambda: set(_DYN_SLOTS["SPEAKER_LABELS"].get()),  # type: ignore[arg-type]
            "SPEAKER_SUBTITLE_STYLE_ID": lambda: f"{_current_profile().profile_id}-speaker-sapphire-host-white-guest-v2",
            "LDS_SAPPHIRE_STYLE": lambda: channel_burn_styles()["host"],
            "GUEST_WHITE_STYLE": lambda: channel_burn_styles()["guest"],
        }
    )
)


