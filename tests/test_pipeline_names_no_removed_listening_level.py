"""No pipeline path names the removed second listening level again (the channel's request).

The level was off in production (it always answered UNAVAILABLE); it was removed with its ladder rungs, its
wide-window round, its off-switch, its escalation contract and its prompt text.  Pipeline paths are the code, the assets
(rules, prompts, profiles), the scripts, the config, the tools and the pipeline docs.  Recorded history (docs/requirements,
docs/handoffs, docs/history, reports, test fixtures) may still carry the word: a record of what happened is not a path.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_PATHS = ("src", "assets", "scripts", "config", "tools", "docs/pipeline", "conftest.py")
# not preceded by a letter, so "jargon" is not the name
NAME = re.compile(rb"(?<![a-z])argon", re.IGNORECASE)

# (file, 1-based line) -> why the line stays: these are rows of an append-only ledger of what review found after the fact; the
# row names the level because the defect it records was caused by it, and a ledger row is not rewritten.
RECORDED_ROWS = {
    ("assets/lidousha/review_findings.jsonl", 36): "ledger row 2026-11-24: why the game-sound check passed (second level silent)",
    ("assets/lidousha/review_findings.jsonl", 47): "ledger row 2026-11-18: why a rewording passed (the agent's request to the level was refused)",
}


def _files():
    for entry in PIPELINE_PATHS:
        base = ROOT / entry
        yield from ([base] if base.is_file() else sorted(
            p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts))   # compiled leftovers are not the tree


def _text(path: Path) -> bytes | None:
    raw = path.read_bytes()
    return None if b"\0" in raw else raw        # binary (images, fonts, archives): git's own test for "not text"


def test_no_pipeline_path_or_file_names_the_removed_level():
    found = []
    for path in _files():
        rel = path.relative_to(ROOT).as_posix()
        if NAME.search(rel.encode()):
            found.append(f"{rel}: the path itself")
        raw = _text(path)
        if raw is None:
            continue
        for number, line in enumerate(raw.split(b"\n"), 1):
            if NAME.search(line) and (rel, number) not in RECORDED_ROWS:
                found.append(f"{rel}:{number}")
    assert not found, "the removed level is named again:\n" + "\n".join(found[:40])


def test_every_recorded_row_still_names_it_so_the_allowance_does_not_outlive_its_row():
    for (rel, number), reason in RECORDED_ROWS.items():
        line = (ROOT / rel).read_bytes().split(b"\n")[number - 1]
        assert NAME.search(line), f"{rel}:{number} no longer names it; drop the allowance ({reason})"
