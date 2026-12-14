"""The repository knowledge graph plus the news crawler's runtime candidates, validated together.

Split out of news_event_graph so the lane reads the combined graph without loading the news judge;
news_event_graph re-exports `load_combined`."""
from __future__ import annotations

from pathlib import Path

from src.autoslice.knowledge_graph import EDGES_FILE, NODES_FILE

from .knowledge.combined_knowledge_graph import LayeredGraph as LayeredGraph, load_layers as load_layers


def load_combined(repo_root: Path, runtime_root: Path | None) -> LayeredGraph:
    """Repository graph plus the runtime candidates, joined in authority order (a missing runtime graph adds nothing)."""
    repo = Path(repo_root)
    for rel in (NODES_FILE, EDGES_FILE):
        if not (repo / rel).is_file():
            raise FileNotFoundError(repo / rel)
    roots = [repo, Path(runtime_root)] if runtime_root is not None else [repo]
    return load_layers(roots)
