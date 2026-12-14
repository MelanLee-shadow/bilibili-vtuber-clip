"""Final, profile-bound surface invariants.

Ordinary transcript canonicalization is advisory and may be superseded by
better evidence. ``hard-meme-canon`` and ``caption-display-canon`` instead
declare fixed final spellings and run after every mutable text stage.
"""

from __future__ import annotations

import re

from src.autoslice.term_authority import expected_value_surface_rules

from .text.surface_canon import CHANNEL_PROFILE as CHANNEL_PROFILE, _HARD_MEME_SURFACE_RULES as _HARD_MEME_SURFACE_RULES, _CAPTION_DISPLAY_SURFACE_RULES as _CAPTION_DISPLAY_SURFACE_RULES, _canonicalize_expected_value_surfaces_with_rules as _canonicalize_expected_value_surfaces_with_rules, canonicalize_hard_meme_surfaces as canonicalize_hard_meme_surfaces, canonicalize_caption_display_surfaces as canonicalize_caption_display_surfaces  # noqa: F401


_JAPANESE_NATIVE_SCRIPT_RULES = tuple(
    rule
    for rule in CHANNEL_PROFILE.canonical_surface_rules
    if rule.authority.endswith("-japanese-native-script-canon.v1")
)


def _partition_expected_value_surface_rules():
    """Disable a statistical canon as soon as its source becomes a peer term."""

    # Delayed import avoids the term-authority/chat-authority import cycle at
    # module load time.  registered_terms() is the shared glossary/roster
    # authority; a profile typo surface is deliberately absent from it until
    # that surface is independently registered as a real name/term.
    from src.autoslice.term_authority import registered_terms

    registered = registered_terms()
    eligible = []
    conflicts = []
    for rule in expected_value_surface_rules():
        if rule.surface in registered and rule.canonical in registered:
            conflicts.append(rule)
        else:
            eligible.append(rule)
    return tuple(eligible), tuple(conflicts)


def hard_meme_surface_rules():
    """Expose the unbypassable meme-canon rules to downstream judges.

    Text gates that reason over evidence (e.g. source-fact review) must be
    taught these rules explicitly: the canonical spelling carries the banned
    surface's full semantics, so a literal-evidence judge may neither treat
    the canonical form as unsupported nor repair it back to the banned form.
    """

    return _HARD_MEME_SURFACE_RULES


def canonicalize_expected_value_surfaces(
    text: str,
) -> tuple[str, list[dict[str, str | int]]]:
    """Apply selected high-prior canon unless both spellings are registered."""

    eligible, _conflicts = _partition_expected_value_surface_rules()
    from src.autoslice.term_authority import spelling_equivalence_rules
    return _canonicalize_expected_value_surfaces_with_rules(text, (*spelling_equivalence_rules(), *eligible))


def canonicalize_japanese_native_script_surfaces(
    text: str,
) -> tuple[str, list[dict[str, str | int]]]:
    """Write known ordinary Japanese lexemes in native script, never romaji.

    ASCII spellings use case-insensitive token boundaries so ``ore`` cannot
    corrupt an English word such as ``more``. Registered official Latin proper
    names and genuine English speech are outside this narrow rule table.
    """

    normalized = text
    replacements: list[dict[str, str | int]] = []
    for rule in _JAPANESE_NATIVE_SCRIPT_RULES:
        if rule.surface.isascii():
            pattern = re.compile(
                rf"(?<![A-Za-z0-9_]){re.escape(rule.surface)}(?![A-Za-z0-9_])",
                flags=re.IGNORECASE,
            )
            normalized, count = pattern.subn(rule.canonical, normalized)
        else:
            count = normalized.count(rule.surface)
            if count:
                normalized = normalized.replace(rule.surface, rule.canonical)
        if count:
            replacements.append(
                {
                    "surface": rule.surface,
                    "canonical": rule.canonical,
                    "authority": rule.authority,
                    "count": count,
                }
            )
    return normalized, replacements




