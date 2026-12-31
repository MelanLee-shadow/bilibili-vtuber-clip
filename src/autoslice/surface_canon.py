"""Final, profile-bound surface invariants.

Ordinary transcript canonicalization is advisory and may be superseded by
better evidence. ``hard-meme-canon`` and ``caption-display-canon`` instead
declare fixed final spellings and run after every mutable text stage.
"""

from __future__ import annotations

from src.autoslice.term_authority import expected_value_surface_rules

from .text.surface_canon import CHANNEL_PROFILE as CHANNEL_PROFILE, _canonicalize_expected_value_surfaces_with_rules as _canonicalize_expected_value_surfaces_with_rules, _canonicalize_surface_rules as _canonicalize_surface_rules, canonicalize_hard_meme_surfaces as canonicalize_hard_meme_surfaces, canonicalize_caption_display_surfaces as canonicalize_caption_display_surfaces  # noqa: F401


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


def canonicalize_expected_value_surfaces(
    text: str,
) -> tuple[str, list[dict[str, str | int]]]:
    """Apply selected high-prior canon unless both spellings are registered."""

    eligible, _conflicts = _partition_expected_value_surface_rules()
    from src.autoslice.term_authority import spelling_equivalence_rules
    return _canonicalize_expected_value_surfaces_with_rules(text, (*spelling_equivalence_rules(), *eligible))


