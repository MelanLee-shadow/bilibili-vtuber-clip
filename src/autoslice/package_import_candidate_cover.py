"""Project only the current candidate-cover schema's package file locators."""

from __future__ import annotations
import json
from pathlib import Path
from collections.abc import Mapping

from .title_cover_candidates import strict_file, sha
from .title_cover_package import package_choice_problems


def candidate_item(package_root: Path, candidate_id: str) -> dict:
    review = json.loads(strict_file(package_root, "review_manifest.json").read_text())
    items = [
        item
        for item in review.get("items", [])
        if isinstance(item, Mapping)
        and (item.get("candidate_id") or item.get("id")) == candidate_id
    ]
    if len(items) != 1:
        raise ValueError("COVER_CHOICE_PACKAGE_CANDIDATE_AMBIGUOUS")
    return dict(items[0])


def package_candidate_cover(package_root: Path, generation: Mapping) -> Path:
    binding = generation["candidate_selection"]
    item = candidate_item(package_root, binding["candidate_id"])
    final = strict_file(package_root, item["cover"])
    if sha(final) != generation["final_cover_sha256"]:
        raise ValueError("COVER_CHOICE_IMPORTED_FINAL_HASH_DRIFT")
    problems = package_choice_problems(package_root, item, generation)
    if problems:
        raise ValueError("; ".join(problems))
    return final
