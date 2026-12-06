"""Validated per-channel configuration for the reusable autoslice pipeline.

Channel profiles collect identity, asset, delivery, and compatibility policy
that used to be spread through the production scripts.  Loading a profile does
not itself change behavior: the default ``lidousha`` profile deliberately
resolves to the historical paths and protocol tokens.
"""

from __future__ import annotations

import re


from .profile.channel_profile import DEFAULT_CHANNEL_PROFILE_ID as DEFAULT_CHANNEL_PROFILE_ID, ChannelProfileError as ChannelProfileError, CanonicalSurfaceRule as CanonicalSurfaceRule, ChannelProfile as ChannelProfile, resolve_channel_profile_manifest as resolve_channel_profile_manifest, load_channel_profile as load_channel_profile  # noqa: F401


# Syntax is independent of the configured host_speaker_label/guest_speaker_label.
# Consumers must separately enforce their own allowed-speaker authority.
# Groups: speaker identity (without an optional confidence score), body text.
LABEL_RE = re.compile(r"^\[([^\]\r\n]+?)(?:\s+[+-]?\d+(?:\.\d+)?)?\]\s*(.*)\Z", re.S)
