"""Package projection of the sealed title/cover candidate evidence."""

from __future__ import annotations

import json
from pathlib import Path
from collections.abc import Mapping

from .title_cover_candidates import strict_file, sha, validate_choice_bundle

ITEM_KEY = "cover_choice"


def package_choice_problems(root: Path, item: Mapping, generation: Mapping) -> list[str]:
    try:
        path = strict_file(root, item[ITEM_KEY])
        if path.name != "choose.json" or sha(path) != item[ITEM_KEY + "_sha256"]:
            raise ValueError("COVER_CHOICE_PACKAGE_BINDING_INVALID")
        if item[ITEM_KEY + "_sha256"] != generation["candidate_selection"]["choose_sha256"]:
            raise ValueError("COVER_CHOICE_PACKAGE_BINDING_DRIFT")
        final_path = strict_file(root, item["cover"])
        problems = validate_choice_bundle(generation, root=path.parent, final_cover=final_path)
        payload = json.loads(path.read_text())
        subtitle = item.get("subtitle_srt") or item.get("subtitle")
        if not subtitle or sha(strict_file(root, subtitle)) != payload["final_srt_sha256"]:
            problems.append("COVER_CHOICE_PACKAGE_FINAL_SRT_DRIFT")
        if (item.get("candidate_id") or item.get("id")) != payload["candidate_id"]:
            problems.append("COVER_CHOICE_PACKAGE_CANDIDATE_DRIFT")
        return problems
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [str(exc)]
