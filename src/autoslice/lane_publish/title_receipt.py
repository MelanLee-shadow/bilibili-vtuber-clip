"""Old-format title receipts (``same-bv-title-repair.v1``), recognised by a sealed digest.

Before the lane had ``retitle --published``, a published title was changed by the old title-repair tool, which wrote
a ``VERIFIED_TITLE_ONLY`` receipt.  A later revision of such a clip shows that receipt as the authority of the title
it carries.  That tool and its replay are retired.  The lane accepts exactly the receipt files whose sha256 is in
SEALED_TITLE_RECEIPT_SHA256 and that name this clip, this BV and this title; any other file is refused, so a
hand-written receipt cannot stand in for a verified title edit.  A title that was changed any other way is verified
through the lane's own metadata path (``lane_publish.py metadata-verify-live``), which rebinds the registry row to the
live title and needs no receipt.

No receipt is sealed in this repository, so every old-format receipt is refused; a deployment that has receipts
of that tool adds their digests here.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "same-bv-title-repair.v1"
SEALED_TITLE_RECEIPT_SHA256: frozenset[str] = frozenset()


class TitleReceiptError(ValueError):
    """The file is not a sealed title receipt of this clip and title."""


def validate_sealed_title_receipt(
    receipt_path: Path, *, authority: Mapping[str, Any], candidate_id: str, title: str,
) -> None:
    """Raise TitleReceiptError unless `receipt_path` is a sealed receipt of the edit that gave this clip `title`."""
    try:
        raw = Path(receipt_path).read_bytes()
    except OSError as exc:
        raise TitleReceiptError(f"TITLE_RECEIPT_UNREADABLE: {exc}") from exc
    if hashlib.sha256(raw).hexdigest() not in SEALED_TITLE_RECEIPT_SHA256:
        raise TitleReceiptError(
            "TITLE_RECEIPT_NOT_SEALED: the old title-repair tool is retired and this file is not one of its sealed "
            "receipts; verify the live title with `lane_publish.py metadata-verify-live` instead "
            "(旧改标题工具已退役，这份回执不在封存名单里；现标题请走 metadata-verify-live 核对)")
    try:
        receipt = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise TitleReceiptError("TITLE_RECEIPT_INVALID: not JSON") from exc
    binding = receipt.get("binding") if isinstance(receipt, Mapping) else None
    if not isinstance(binding, Mapping) or receipt.get("schema_version") != SCHEMA_VERSION \
            or receipt.get("status") != "VERIFIED_TITLE_ONLY":
        raise TitleReceiptError("TITLE_RECEIPT_INVALID: not a verified title-only receipt")
    if binding.get("candidate_id") != candidate_id or any(
            binding.get(key) != authority.get(key) for key in ("bvid", "aid", "cid", "candidate_id")):
        raise TitleReceiptError("TITLE_RECEIPT_IDENTITY_DRIFT: the receipt is for another clip or BV")
    if binding.get("final_title") != title or binding.get("final_title") == binding.get("original_title"):
        raise TitleReceiptError("TITLE_RECEIPT_TITLE_CHAIN_INVALID: the receipt's title after the edit is not this title")
