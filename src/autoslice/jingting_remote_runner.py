"""Hash-attested chunked jingting refinement over SSH or native local AGY."""

from __future__ import annotations

from src.autoslice.evidence_identity import file_sha256 as _evidence_file_sha256
from pathlib import Path


def _sha256_file(path: Path) -> str:
    digest = _evidence_file_sha256(path)
    return digest


# Keep this predicate in one existing transport module so producer media,
# chunked refinement, and whole-window transcription cannot slowly grow three
# subtly different definitions of "local".  In particular, ``::1`` is a
# genuine loopback address and must not fall through to an SSH self-hop.
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_local_host(host: str) -> bool:
    """Return whether ``host`` names this process's loopback host."""

    return str(host).strip().lower() in LOCAL_HOSTS
