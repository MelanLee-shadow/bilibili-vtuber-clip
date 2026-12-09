"""Independent Argon evidence contracts. No credentials, subtitle writes or network.

Geometry uses integer milliseconds on an explicitly declared source clock. A
finite source file may start at a nonzero source time; that origin is caller
provenance, not something inferred from its filename or its transcript.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re


MODEL = "gemini-4-argon"
HEARING_SCHEMA = "argon-blind-hearing.v1"
SHA_PATTERN = re.compile(r"[0-9a-f]{64}")


class ContractError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ContractError(reason)


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def strict_json(raw: bytes | str) -> dict:
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "DUPLICATE_JSON_KEY")
        return result

    try:
        result = json.loads(
            raw,
            object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except (ValueError, UnicodeError):
        raise ContractError("INVALID_JSON") from None
    require(isinstance(result, dict), "JSON_OBJECT_REQUIRED")
    return result


def valid_sha(value: object) -> bool:
    return isinstance(value, str) and SHA_PATTERN.fullmatch(value) is not None


def stat_identity(info) -> tuple:
    # Access time can legitimately change because of this read. Only identity,
    # content size and write/change timestamps belong to the stability check.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def file_sha(path: Path) -> str:
    from .evidence_identity import regular_file_sha256

    require(path.is_file() and not path.is_symlink(), "SOURCE_FILE_UNSAFE")
    before = path.stat()
    value = regular_file_sha256(path)
    require(value is not None, "SOURCE_CHANGED_DURING_READ")
    require(stat_identity(before) == stat_identity(path.stat()), "SOURCE_CHANGED_DURING_READ")
    return value








ROUTE_UNSERVABLE = "ROUTE_UNSERVABLE"
NEVER_ADVANCE = "NEVER_ADVANCE"
AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True)
class Pricing:
    """Explicit reviewed USD rates; never a hardcoded assertion about Argon price."""

    model_version: str
    input_per_million_usd: float
    output_per_million_usd: float
    batch_multiplier: float
    reference: str
