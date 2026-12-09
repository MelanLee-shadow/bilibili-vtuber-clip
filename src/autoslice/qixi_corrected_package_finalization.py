"""OSS stub: no package here carries a typed corrected same-BV receipt."""
from __future__ import annotations

from collections.abc import Mapping

_FIELDS = {"manual_corrected_same_bv", "manual_corrected_same_bv_receipt", "manual_corrected_same_bv_receipt_sha256"}


class QixiCorrectedPackageError(ValueError):
    """A typed corrected same-BV receipt cannot be replayed in OSS."""


def validate_manifest_bound_applied_receipt(item: Mapping[str, object], **_kwargs: object) -> bool:
    if _FIELDS & set(item):
        raise QixiCorrectedPackageError("a typed corrected same-BV receipt needs the private authority")
    return False


def validate_applied_receipt(*_args: object, **_kwargs: object):
    raise QixiCorrectedPackageError("a typed corrected same-BV receipt needs the private authority")
