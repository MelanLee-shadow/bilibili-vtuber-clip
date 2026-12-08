"""Shared script distribution for the existing subtitle text protocols.

These are the protocols' existing bounded ranges, not language detection:
ASCII Latin, hiragana/katakana U+3040–30FF, Hangul syllables U+AC00–D7AF,
and Han U+3400–9FFF. Other code points are retained as ``other``. Consumers
choose their own script scope; a script is never evidence of what was said.
"""
from __future__ import annotations

from .text.text_scripts import character_script as character_script


def script_profile(text: str) -> dict[str, int]:
    """Count each supported script (and other) without normalizing the input."""
    counts = dict.fromkeys(("latin", "kana", "hangul", "han", "other"), 0)
    for char in text:
        counts[character_script(char)] += 1
    return counts
