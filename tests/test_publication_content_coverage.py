"""A publication row's merged-content coverage is taken only when its digest was sealed (publication_content_coverage)."""

from __future__ import annotations

import copy
import json

import pytest

from src.autoslice import publication_content_coverage as pcc


def _publication() -> dict:
    coverage = {
        "schema_version": pcc.SCHEMA_VERSION,
        "coverage_type": "TWO_PARENT",
        "parent": {"bvid": "BV1parent0000", "candidate_id": "clip_parent"},
        "covered_candidate_ids": ["clip_parent", "clip_absorbed"],
    }
    return {"bvid": "BV1parent0000", "candidate_id": "clip_parent", "status": "VERIFIED_SAME_BV", "content_coverage": coverage}


@pytest.fixture
def sealed(monkeypatch) -> dict:
    publication = _publication()
    monkeypatch.setattr(pcc, "SEALED_COVERAGE_SHA256", frozenset({pcc.coverage_sha256(publication["content_coverage"])}))
    return publication


def test_a_publication_without_coverage_covers_no_other_candidate():
    assert pcc.validate_publication_content_coverage({"bvid": "BV1x", "candidate_id": "clip"}) == []


def test_a_sealed_coverage_on_its_own_publication_gives_the_candidates_it_names(sealed):
    assert pcc.validate_publication_content_coverage(sealed) == ["clip_parent", "clip_absorbed"]


def test_the_digest_is_of_the_content_not_of_how_the_file_happened_to_be_written(sealed):
    coverage = sealed["content_coverage"]
    reordered = json.loads(json.dumps(dict(reversed(list(coverage.items()))), indent=4))
    assert pcc.coverage_sha256(reordered) == pcc.coverage_sha256(coverage)
    assert pcc.validate_publication_content_coverage(dict(sealed, content_coverage=reordered)) == ["clip_parent", "clip_absorbed"]


def test_a_coverage_changed_after_it_was_sealed_is_refused(sealed):
    edited = copy.deepcopy(sealed)
    edited["content_coverage"]["covered_candidate_ids"].append("clip_slipped_in")
    with pytest.raises(ValueError, match="PUBLICATION_CONTENT_COVERAGE_NOT_SEALED"):
        pcc.validate_publication_content_coverage(edited)


def test_a_sealed_coverage_put_on_another_publication_is_refused(sealed):
    for other in ({"bvid": "BV1other00000"}, {"candidate_id": "clip_other"}):
        with pytest.raises(ValueError, match="PUBLICATION_CONTENT_COVERAGE_PARENT_MISMATCH"):
            pcc.validate_publication_content_coverage({**sealed, **other})


def test_a_coverage_nobody_sealed_is_refused_however_well_formed():
    with pytest.raises(ValueError, match="PUBLICATION_CONTENT_COVERAGE_NOT_SEALED"):
        pcc.validate_publication_content_coverage(_publication())


@pytest.mark.parametrize("coverage", [[], "yes", {"schema_version": "something-else.v1"}, {}])
def test_a_coverage_that_is_not_a_coverage_object_is_refused(coverage):
    with pytest.raises(ValueError, match="PUBLICATION_CONTENT_COVERAGE_INVALID"):
        pcc.validate_publication_content_coverage({"bvid": "BV1x", "candidate_id": "clip", "content_coverage": coverage})


def test_a_publication_that_is_not_an_object_is_refused():
    with pytest.raises(ValueError):
        pcc.validate_publication_content_coverage(["not", "a", "row"])  # type: ignore[arg-type]


def test_no_coverage_is_sealed_in_this_repository():
    assert pcc.SEALED_COVERAGE_SHA256 == frozenset()
