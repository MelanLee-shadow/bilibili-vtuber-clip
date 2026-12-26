"""The display limits a burned-in subtitle cue must fit: lines per cue, width per line, longest static cue.

One definition for the package audit and for the subtitle splitter and renderer that must agree with it;
scripts/audit_review_package re-exports them."""
from __future__ import annotations

DEFAULT_MAX_VISUAL_LINES = 2
DEFAULT_MAX_VISUAL_LINE_CHARS = 18   # display width (display_width), in full-width characters
LONG_STATIC_CUE_SECONDS = 10.0

# The printable ASCII characters that count as a whole full-width character instead of half of one: their advance in
# the burn font (Resource Han Rounded CN Heavy) is over 0.6414 em.  Derivation: the burn style is size 84 at PlayRes
# 1920x1080 with side margins 60, outline 6 and shadow 2, so a line has 1920 - 2*60 - 2*6 - 2 = 1786 px for glyphs; the
# font's em is 84 * 1000/1448 = 58.0 px there (subtitle_visual_ass.ASS_EM_RATIO), i.e. 30.79 em.  The widest limit any
# caller measures against is the renderer's 24 (subtitle_rendering.ASS_SAFE_DISPLAY_CHARS): 30.79/24 = 1.283 em per
# unit, so a character counted as half may be at most 0.6414 em wide.  Every other printable ASCII character measures
# 0.229-0.640 em, every CJK character and full-width punctuation 1 em or less; so no line within a limit of 24 (or the
# lane's 18) overflows the frame.  tests/manual_lane/test_render_shape_contract.py measures the font and holds
# this.
_WIDE_ASCII = frozenset("%&@ABCDGHKMNOPQRUVWXbdhmnpquw")


def display_width(text: str) -> float:
    """How wide `text` shows on one burned line, in full-width characters: the measure of every "does this line fit"
    judgment (the shapers that wrap and split, the renderer, the package audit).  Printable ASCII (letters, digits,
    half-width punctuation, the space) counts half, the wide letters above one; everything else counts one."""
    return sum(0.5 if " " <= ch <= "~" and ch not in _WIDE_ASCII else 1.0 for ch in text)
