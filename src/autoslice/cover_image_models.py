"""Cover image selection and accepted receipt model history.

The ordinary fallback chain is defined here once (`DEFAULT_CANDIDATES`); cover_generation takes it from here and names
no model of its own.  REQUIREMENTS §8: low-frequency cover generation uses gpt-image-2.6-sunburst or 2.5 (U171), so
when the primary model is unavailable the second candidate is gpt-image-2.5.  `gpt-image-2` is no longer asked; it stays
in the receipt history below so a cover made while it was the fallback is still accepted."""

from typing import Final

PRIMARY_MODEL: Final = "gpt-image-2.6-sunburst"
FALLBACK_MODEL: Final = "gpt-image-2.5"

DEFAULT_CANDIDATES: Final = (PRIMARY_MODEL, FALLBACK_MODEL)

