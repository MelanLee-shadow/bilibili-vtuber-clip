"""Validation of recording-scoped, non-rotating intro bindings."""

from typing import TypedDict

from .profile.branding_intro_one_shot import BrandingIntroError as BrandingIntroError, clip_identity as clip_identity, one_shot_bindings as one_shot_bindings


class IntroClipIdentity(TypedDict):
    recording_date: str
    candidate_id: str
