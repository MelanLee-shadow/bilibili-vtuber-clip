"""SHA-256 spelling belongs to evidence_identity, across real receipt boundaries."""
from __future__ import annotations

from pathlib import Path
import re

import pytest


def test_shared_sha256_value_domain():
    from src.autoslice.evidence_identity import same_sha256, sha256_hex, sha256_ref

    digest = "0123456789abcdef" * 4
    legal = (digest, "sha256:" + digest)
    for left in legal:
        assert sha256_hex(left) == digest
        assert sha256_ref(left) == legal[1]
        for right in legal:
            assert same_sha256(left, right) is True
    assert same_sha256(digest, "f" * 64) is False
    invalid = (
        None, False, 64, b"a" * 64, [], {}, "", "a" * 63, "a" * 65,
        digest.upper(), "sha256:" + digest.upper(), "g" * 64,
        "SHA256:" + digest, "sha512:" + digest, "sha256:sha256:" + digest,
        " " + digest, digest + "\n", "sha256: " + digest,
    )
    for bad in invalid:
        assert same_sha256(bad, digest) is False
        assert same_sha256(digest, bad) is False
        assert same_sha256(bad, bad) is False
        with pytest.raises(ValueError):
            sha256_hex(bad)
        with pytest.raises(ValueError):
            sha256_ref(bad)


# Landing snapshot: lower these ceilings when inline spellings are removed.
# Never increase them; evidence_identity is the sole new spelling definition.
INLINE_SPELLING_CEILINGS = {'concat': 1378, 'fstring': 86}
INLINE_SPELLINGS = {
    "concat": re.compile(r'''["']sha256:["']\s*\+'''),
    "fstring": re.compile(r'''f["']sha256:\{'''),
}


def test_inline_digest_spelling_ratchet():
    root = Path(__file__).resolve().parents[1]
    counts = dict.fromkeys(INLINE_SPELLINGS, 0)
    for folder in ("src", "scripts"):
        for path in (root / folder).rglob("*"):
            if (not path.is_file() or "__pycache__" in path.parts
                    or path in (root / "src/autoslice/evidence_identity.py", root / "src/autoslice/base/evidence_identity.py")):
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except UnicodeError:
                continue
            for name, pattern in INLINE_SPELLINGS.items():
                counts[name] += len(pattern.findall(source))
    assert all(counts[name] <= ceiling for name, ceiling in INLINE_SPELLING_CEILINGS.items()), (
        f"New inline SHA-256 spelling: {counts}; use evidence_identity instead of raising "
        f"the landing ceilings {INLINE_SPELLING_CEILINGS}"
    )
