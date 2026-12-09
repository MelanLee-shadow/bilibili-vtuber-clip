"""Build and validate normal full-media successor references.

The legacy lane binds a prepared handle to same-BV publication authority.  The
fresh lane binds an unpublished private package to current prepared bytes;
private cover reuse separately replays its immutable source generation.
"""

from __future__ import annotations


class NormalFirstPublicationMediaSuccessorError(ValueError):
    """A prepared full-media successor is not bound to the current package."""


__all__ = [
    "NormalFirstPublicationMediaSuccessorError",
]
