"""Release gate: no unresolved subtitle doubt may ship (维护者 2010-03-27).

Disclosure-and-release is void. A subtitle finding is resolved only when a
completed listening ruling kept the original text, or SUB-18's
exhausted-audio meaning-equivalent keep applies (the union
``is_release_resolved_keep``). Everything else that sits in an
``unresolved_findings_disclosed`` list -- ``noncritical_uncertainty``, a
meaning-equivalence disclosure, a row carrying an unapplied
``proposed_full_cue`` -- is still an open doubt and blocks the package.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any


UNRESOLVED_FINDINGS_CODE = "POSTBURN_UNRESOLVED_FINDINGS"

# Record keys that carry a final-review structure with the disclosed list.
_REVIEW_KEYS = (
    "postburn_subtitle_audio_review",
    "exact_final_review",
    "final_review_audit",
    "final_review",
)


def _review_structures(record: object) -> list[tuple[str, Mapping[str, Any]]]:
    if not isinstance(record, Mapping):
        return []
    found: list[tuple[str, Mapping[str, Any]]] = []
    if "unresolved_findings_disclosed" in record:
        found.append(("record", record))
    for key in _REVIEW_KEYS:
        value = record.get(key)
        if isinstance(value, Mapping):
            found.append((key, value))
            nested = value.get("final_review_audit")
            if isinstance(nested, Mapping):
                found.append((f"{key}.final_review_audit", nested))
    return found


def _open_rows(record: object, settled: Callable[[Mapping[str, Any]], bool]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for source, review in _review_structures(record):
        disclosed = review.get("unresolved_findings_disclosed")
        if disclosed is None:
            continue
        if not isinstance(disclosed, list):
            rows.append({"source": source, "cue_index": None, "suspect": None,
                         "content_risk": "malformed_disclosed_list"})
            continue
        for row in disclosed:
            if isinstance(row, Mapping) and settled(row):
                continue
            item = row if isinstance(row, Mapping) else {}
            key = (item.get("cue_index"), item.get("base_text_sha256"),
                   item.get("suspect"), item.get("proposed_full_cue"))
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "source": source,
                "cue_index": item.get("cue_index"),
                "suspect": item.get("suspect"),
                "content_risk": item.get("content_risk"),
                "proposed_full_cue": item.get("proposed_full_cue"),
                "suggestion": item.get("suggestion"),
            })
    return rows


def unresolved_findings_detail(rows: list[dict[str, Any]]) -> str:
    """Human-readable detail listing cue_index and suspect for each open row."""

    return "; ".join(
        f"cue {row.get('cue_index')}: {row.get('suspect')!r}"
        + (f" -> proposed {row.get('proposed_full_cue')!r} (not applied)"
           if row.get("proposed_full_cue") else "")
        for row in rows
    )


def lane_unresolved_findings_problem(record: object) -> str | None:
    """The same gate for a hand lane package, where every disclosed row is an open doubt.

    A lane package has no listening ruling that could settle a disclosed row (the lane fixes the subtitle or does not
    ship), so this entry never reads the old final-review contract.
    """

    return _problem(_open_rows(record, lambda row: False))


def _problem(rows: list[dict[str, Any]]) -> str | None:
    if not rows:
        return None
    return f"{UNRESOLVED_FINDINGS_CODE}: {len(rows)} unresolved finding(s): " + unresolved_findings_detail(rows)
