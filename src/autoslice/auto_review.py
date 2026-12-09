from __future__ import annotations

from dataclasses import dataclass, field
try:
    from enum import StrEnum
except ImportError:  # Python 3.10 on the free/bilive container.
    from enum import Enum

    class StrEnum(str, Enum):
        pass
from typing import Mapping, Sequence


REQUIRED_PUBLISH_ARTIFACT_KEYS: tuple[str, ...] = (
    "video_sha256",
    "draft_subtitle_sha256",
    "jingting_subtitle_sha256",
    "jingting_manifest_sha256",
    "cover_sha256",
    "publish_json_sha256",
)


class DecisionAction(StrEnum):
    AUTO_UPLOAD = "AUTO_UPLOAD"
    AUTO_RECUT = "AUTO_RECUT"
    DROP = "DROP"
    BLOCK = "BLOCK"
    RETRY = "RETRY"


@dataclass(frozen=True)
class ProvenanceCheck:
    code: str
    passed: bool
    severity: str
    reason_code: str | None = None
    evidence: Mapping[str, object] = field(default_factory=dict)

    def to_manifest_check(self) -> dict[str, object]:
        data: dict[str, object] = {
            "code": self.code,
            "pass": self.passed,
            "severity": self.severity,
            "evidence": dict(self.evidence),
        }
        if self.reason_code is not None:
            data["reason_code"] = self.reason_code
        return data


@dataclass(frozen=True)
class ReviewDecision:
    action: DecisionAction
    reason_codes: tuple[str, ...] = ()
    score: float = 0.0


def _provenance_reason_codes(checks: Sequence[ProvenanceCheck]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(check.reason_code for check in checks if not check.passed and check.reason_code))
