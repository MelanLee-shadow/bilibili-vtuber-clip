"""OSS stub: the private cue diagnostic evidence is unavailable, so a baseline that needs it is refused."""
from __future__ import annotations


class QixiCue21DiagnosticEvidenceError(ValueError):
    """The private diagnostic evidence is unavailable in OSS."""


def validate_qixi_cue21_diagnostic_evidence(*_args: object, **_kwargs: object):
    raise QixiCue21DiagnosticEvidenceError("PRIVATE_DIAGNOSTIC_EVIDENCE_UNAVAILABLE")
