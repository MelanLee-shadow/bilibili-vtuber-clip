"""Cover image selection and accepted receipt model history.

The ordinary fallback chain is defined here once (`DEFAULT_CANDIDATES`); cover_generation takes it from here and names
no model of its own.  REQUIREMENTS §8: low-frequency cover generation uses gpt-image-2.6-sunburst or 2.5 (U171), so
when the primary model is unavailable the second candidate is gpt-image-2.5.  `gpt-image-2` is no longer asked; it stays
in the receipt history below so a cover made while it was the fallback is still accepted."""

from typing import Final

PRIMARY_MODEL: Final = "gpt-image-2.6-sunburst"
FALLBACK_MODEL: Final = "gpt-image-2.5"
RETIRED_FALLBACK_MODEL: Final = "gpt-image-2"   # receipts only: never asked any more

DEFAULT_CANDIDATES: Final = (PRIMARY_MODEL, FALLBACK_MODEL)

REDRAW_MODELS: Final = frozenset({
    PRIMARY_MODEL, "gpt-image-2.6-flare", FALLBACK_MODEL, RETIRED_FALLBACK_MODEL,
})
FALLBACK_CHAINS: Final = frozenset({
    DEFAULT_CANDIDATES,
    (PRIMARY_MODEL, RETIRED_FALLBACK_MODEL),          # receipts from before the fallback became 2.5
    (FALLBACK_MODEL, RETIRED_FALLBACK_MODEL),
    (RETIRED_FALLBACK_MODEL, "gpt-image-1.5"),
})
