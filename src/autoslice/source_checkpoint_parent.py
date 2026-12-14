"""Explicit immutable SOURCE parents for a new ordinary producer attempt.

A failed producer has no completed package record. Its native SOURCE checkpoint
and later accounting are independent inputs; neither grants a release verdict.
"""
from __future__ import annotations

from pathlib import Path


# These are delivery contracts, not SOURCE inputs: hardlink the old recut,
# restore the complete old CURRENT, or replay/clamp its reviewed interval.
SOURCE_ENDPOINT_DELIVERY_FIELDS = (
    "existing_final_recut", "retained_current_text", "subtitle_redelivery_baseline",
)
SOURCE_ENDPOINT_BOUNDARY_FIELDS = (
    "given_end_ms", "given_end_mode", "given_end_authority", "semantic_tail_trim_cap_ms",
)


def _need(condition, message):
    if not condition:
        raise ValueError("SOURCE_CHECKPOINT_PARENT_" + message)


def binding(path: Path) -> dict:
    path = Path(path)
    _need(path.is_absolute() and path.is_file()
          and not any(p.is_symlink() for p in (path, *path.parents)), "FILE_INVALID")
    from .evidence_identity import file_sha256
    digest = file_sha256(path)
    return {"path": str(path), "sha256": "sha256:" + digest, "bytes": path.stat().st_size}


def checkpoint_parent_paths(parent: Path, cid: str) -> dict[str, Path]:
    """Native files a producer run leaves in ``output_root/<cid>`` for its SOURCE parent.

    The builder below and runtime GC's published-input closure share this
    one naming; neither keeps its own list.
    """
    return {"source_checkpoint": parent / f"{cid}.source-text-checkpoint.json",
            "live_authority": parent / f"{cid}.chat-authority.json",
            "native_budget": parent / "native-audio-budget.json",
            "cpa_journal": parent / f"{cid}.cpa-usage.jsonl"}
