"""Merged-content coverage of a publication row, recognised by a sealed digest.

One upload may have consumed more than one source candidate.  Its reconciliation then carries ``content_coverage``,
which names the parent publication and the candidates it covers.  The proof behind a coverage (the files it binds and
the successor it replays) was replayed in full when the row was written.  A reader does not replay it again: a coverage
object is accepted when the sha256 of its canonical JSON is in SEALED_COVERAGE_SHA256 and it names the publication it
sits on as its parent; any other coverage is refused, so an edited, hand-written or transplanted one is never taken.
A publication without coverage is the ordinary single-candidate case.

No coverage is sealed in this repository, so every declared coverage is refused.  No pipeline step writes a
coverage; a deployment that has one adds its digest here together with the evidence of its replay.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

SCHEMA_VERSION = "publication-content-coverage.v1"
SEALED_COVERAGE_SHA256: frozenset[str] = frozenset()


def coverage_sha256(coverage: Mapping[str, object]) -> str:
    """The digest a coverage object is sealed under: sha256 of its canonical JSON."""
    canonical = json.dumps(coverage, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_publication_content_coverage(publication: Mapping[str, object]) -> list[str]:
    """The candidates `publication`'s coverage covers, [] without coverage.

    ValueError for a coverage that is not sealed, or that names another publication as its parent.
    """
    if not isinstance(publication, Mapping):
        raise ValueError("publication content coverage publication must be an object")
    coverage = publication.get("content_coverage")
    if coverage is None:
        return []
    if not isinstance(coverage, Mapping) or coverage.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("PUBLICATION_CONTENT_COVERAGE_INVALID: not a coverage object")
    if coverage_sha256(coverage) not in SEALED_COVERAGE_SHA256:
        raise ValueError("PUBLICATION_CONTENT_COVERAGE_NOT_SEALED: this coverage was not sealed when its row was written")
    parent = coverage.get("parent")
    if not isinstance(parent, Mapping) or any(
        not parent.get(key) or parent.get(key) != publication.get(key) for key in ("bvid", "candidate_id")
    ):
        raise ValueError("PUBLICATION_CONTENT_COVERAGE_PARENT_MISMATCH: the coverage belongs to another publication")
    covered = coverage.get("covered_candidate_ids")
    if not isinstance(covered, list) or not covered or any(not isinstance(item, str) or not item for item in covered):
        raise ValueError("PUBLICATION_CONTENT_COVERAGE_INVALID: no covered candidate")
    return list(covered)
