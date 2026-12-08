"""搬自旧模块 autoslice.surface_canon：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/text.json)。"""

from __future__ import annotations
import re
from pathlib import Path
from src.autoslice.profile.channel_profile import load_channel_profile


REPO_ROOT = Path(__file__).resolve().parents[3]


CHANNEL_PROFILE = load_channel_profile(REPO_ROOT)


_CAPTION_DISPLAY_CANON_AUTHORITY = "lidousha-caption-display-canon.v1"


_HARD_MEME_SURFACE_RULES = tuple(
    rule
    for rule in CHANNEL_PROFILE.canonical_surface_rules
    if rule.authority.endswith(("-hard-meme-canon.v1", "-caption-display-canon.v1"))
)


_CAPTION_DISPLAY_SURFACE_RULES = tuple(
    rule
    for rule in CHANNEL_PROFILE.canonical_surface_rules
    if rule.authority == _CAPTION_DISPLAY_CANON_AUTHORITY
)


def _canonicalize_expected_value_surfaces_with_rules(
    text: str,
    rules,
) -> tuple[str, list[dict[str, str | int]]]:
    normalized = text
    replacements: list[dict[str, str | int]] = []
    for rule in rules:
        count = normalized.count(rule.surface)
        if not count:
            continue
        normalized = normalized.replace(rule.surface, rule.canonical)
        replacements.append(
            {
                "surface": rule.surface,
                "canonical": rule.canonical,
                "authority": rule.authority,
                "count": count,
            }
        )
    return normalized, replacements


def _canonicalize_surface_rules(
    text: str,
    rules,
) -> tuple[str, list[dict[str, str | int]]]:
    normalized = text
    replacements: list[dict[str, str | int]] = []
    for rule in rules:
        if rule.authority.endswith("-caption-display-canon.v1") and rule.surface.isascii():
            pattern = re.compile(
                rf"(?<![A-Za-z0-9_]){re.escape(rule.surface)}(?![A-Za-z0-9_])",
                flags=re.IGNORECASE,
            )
            normalized, count = pattern.subn(rule.canonical, normalized)
        elif (rule.authority.endswith("-caption-display-canon.v1")
              and rule.surface[-1:].isascii() and rule.surface[-1:].isdigit()):
            # A mixed-script role spelling is not a numeric/identifier prefix.
            # For example an explicitly registered X0 does not rewrite X01.
            pattern = re.compile(re.escape(rule.surface) + r"(?![A-Za-z0-9_])")
            normalized, count = pattern.subn(rule.canonical, normalized)
        else:
            count = normalized.count(rule.surface)
            if count:
                normalized = normalized.replace(rule.surface, rule.canonical)
        if not count:
            continue
        replacements.append(
            {
                "surface": rule.surface,
                "canonical": rule.canonical,
                "authority": rule.authority,
                "count": count,
            }
        )
    return normalized, replacements


def canonicalize_hard_meme_surfaces(
    text: str,
) -> tuple[str, list[dict[str, str | int]]]:
    return _canonicalize_surface_rules(text, _HARD_MEME_SURFACE_RULES)


def canonicalize_caption_display_surfaces(
    text: str,
) -> tuple[str, list[dict[str, str | int]]]:
    """Apply only the profile's exact caption-display canon rules."""

    return _canonicalize_surface_rules(text, _CAPTION_DISPLAY_SURFACE_RULES)
