"""WP-A: ordinary writers, cold consumers, size growth and rollback boundaries."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.autoslice import review_evidence_store as evidence


@pytest.mark.parametrize("damage,code", [
    ("invalid_sha", "REVIEW_EVIDENCE_REFERENCE_INVALID"),
    ("wrong_bytes", "ARTIFACT_SHA_MISMATCH"),
    ("missing_blob", "REVIEW_EVIDENCE_BLOB_MISSING"),
])
def test_reference_failures_are_independent(tmp_path, damage, code):
    packed = evidence.persist_document(tmp_path / "audit.json", {"request": {"raw": "retained"}})
    ref = packed["request"]
    if damage == "invalid_sha":
        ref["sha256"] = "not-a-sha"
    elif damage == "wrong_bytes":
        Path(ref["path"]).write_bytes(b'{}')
    else:
        Path(ref["path"]).unlink()
    with pytest.raises(ValueError, match=code):
        evidence.expand(packed)
