"""The one definition of what a provider request lands on, and so how it is paced (维护者,).

the channel's request,
and free endpoints (JianYing, CapCut, lookup) "不要薅太猛".  Which of these a request is depends on where it lands, not on
the gateway name: CPA sends a GPT model to the GPT Plus subscription first (docs/pipeline/44-models.md item 14,
WORKER-PREAMBLE §7), but a Gemini model to free keys, then the paid relay, then the paid official API, and an image edit is
a metered call.  So a request is classified by the provider it names and the model it already carries:

- ``SUBSCRIPTION``: rides a personal subscription (agy; a GPT text model through CPA).  Paced, so the subscription is not burnt.
- ``METERED``: a metered API (a Gemini model, an image model, the Google paid key).  No hand-set count; only the provider's
  own rate-limit signal holds requests back.
- ``FREE``: a free public endpoint (lookup, and anything unknown: the safe side).  Paced.

Both gates read this one function: the in-process one (manual_lane/parallel.py) and the cross-process one (provider_slots.py,
with provider_admission.py).  Standard library only.
"""

from __future__ import annotations

SUBSCRIPTION = "subscription"
METERED = "metered"
FREE = "free"

# Providers that are one class whatever model they are asked for.
_PROVIDER_CLASS = {"agy": SUBSCRIPTION, "gemini": METERED, "gemini_api": METERED, "mai": METERED, "lookup": FREE}


def _is_cpa(provider: str) -> bool:
    return provider == "cpa" or provider.startswith("canonical-runtime-cpa:")


def request_class(provider: str, model: str | None = None, modality: str | None = None) -> str:
    """The class of one request to `provider` for `model` (the model name the call already carries).  Through CPA: an image
    request, a `*image*` model or a Gemini model is metered; a GPT model is subscription-first; an unnamed or unknown model is
    paced (subscription) rather than left unlimited."""
    if provider in _PROVIDER_CLASS:
        return _PROVIDER_CLASS[provider]
    if not _is_cpa(provider):
        return FREE
    name = (model or "").strip().lower()
    if modality == "image" or "image" in name or name.startswith("gemini"):
        return METERED
    return SUBSCRIPTION


def is_metered(provider: str, model: str | None = None, modality: str | None = None) -> bool:
    return request_class(provider, model, modality) == METERED
