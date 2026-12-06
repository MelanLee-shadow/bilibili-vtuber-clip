"""The cover pipeline's repo root, its loaded channel profile and the profile asset text reader.

Split out of cover_generation so the lane reads the same cover identity and ledger assets without loading the
cover generator; cover_generation imports the names back."""
from __future__ import annotations


from .profile.cover_profile_assets import ROOT as ROOT, CHANNEL_PROFILE as CHANNEL_PROFILE  # noqa: F401
