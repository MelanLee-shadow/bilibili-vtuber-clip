"""Validated per-channel configuration for the reusable autoslice pipeline.

Channel profiles collect identity, asset, delivery, and compatibility policy
that used to be spread through the production scripts.  Loading a profile does
not itself change behavior: the default ``lidousha`` profile deliberately
resolves to the historical paths and protocol tokens.
"""

from __future__ import annotations

import re


from .profile.channel_profile import DEFAULT_CHANNEL_PROFILE_ID as DEFAULT_CHANNEL_PROFILE_ID, PROFILE_ENV as PROFILE_ENV, PROFILE_MANIFEST_ENV as PROFILE_MANIFEST_ENV, PROFILE_BINDING_ENV as PROFILE_BINDING_ENV, PROFILE_SNAPSHOT_ENV as PROFILE_SNAPSHOT_ENV, PROFILE_BINDING_SCHEMA as PROFILE_BINDING_SCHEMA, ChannelProfileError as ChannelProfileError, normalize_profile_binding as normalize_profile_binding, profile_binding_from_environment as profile_binding_from_environment, CanonicalSurfaceRule as CanonicalSurfaceRule, ChannelProfile as ChannelProfile, resolve_channel_profile_manifest as resolve_channel_profile_manifest, load_channel_profile as load_channel_profile  # noqa: F401


def binding_for_profile(profile: ChannelProfile) -> dict[str, str]:
    """Capture the loaded identity, rejecting a file changed since selection."""
    from .evidence_identity import file_sha256
    try:
        current = file_sha256(profile.manifest_path)
    except OSError as exc:
        raise ChannelProfileError("selected profile manifest is unavailable") from exc
    if current != profile.manifest_sha256:
        raise ChannelProfileError("selected profile manifest bytes drifted since selection")
    if profile.task_binding is not None:
        return normalize_profile_binding(profile.task_binding)
    try:
        locator = profile.manifest_path.relative_to(profile.repo_root).as_posix()
    except ValueError:
        locator = str(profile.manifest_path)
    return normalize_profile_binding({"schema_version": PROFILE_BINDING_SCHEMA,
        "profile_id": profile.profile_id, "manifest_path": locator,
        "manifest_sha256": profile.manifest_sha256})


# Syntax is independent of the configured host_speaker_label/guest_speaker_label.
# Consumers must separately enforce their own allowed-speaker authority.
# Groups: speaker identity (without an optional confidence score), body text.
LABEL_RE = re.compile(r"^\[([^\]\r\n]+?)(?:\s+[+-]?\d+(?:\.\d+)?)?\]\s*(.*)\Z", re.S)
