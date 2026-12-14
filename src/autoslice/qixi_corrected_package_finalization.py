"""Create-only finalization for Qixi's approved Z2 correction package.

This is deliberately not another production run.  Its input is a pair of
already-materialized, hash-bound sources:

* the operator-approved Z2 burn (and its correction/branding receipt); and
* a separately run, text-identical recovery package which supplies the fresh
  semantic, boundary, clip-context and publish evidence.

The module only projects those bytes into a new portable package.  It never
invokes ffmpeg, a title provider, a cover provider, or the selection pipeline.
"""

from __future__ import annotations


class QixiCorrectedPackageError(ValueError):
    """A Z2/manual-evidence finalization cannot be proved safely."""
