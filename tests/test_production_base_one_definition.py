"""The production base (/opt/bilive/autoslice) is spelled in one place: src/autoslice/base/base_default.py.

Requirement 12: an environment fact has one definition.  PRODUCTION_BASE names the production host's own layout;
default_base() is where an unset base falls (tests point it nowhere: tests/test_hermetic_autoslice_base.py).  Kept
apart from that file because this one names scripts the public tree does not carry."""

from __future__ import annotations

from pathlib import Path

from src.autoslice.base import base_default

ROOT = Path(__file__).resolve().parents[1]

# Files that spell the production base themselves, each for a reason that keeps it from importing the definition.
SPELLS_IT_ITSELF = {
    "src/autoslice/base/base_default.py": "the definition",
    "scripts/_export_oss_policy.py": "text patches for the public tree: they quote other files and documents",
    "scripts/export_oss_snapshot.py": "the pattern the public tree is scanned for",
    "src/autoslice/models/deployed_code_root.py": "run by path to find the deployed code, before the package can be imported",
}


def _spelled_in_code(path: Path) -> bool:
    """A string constant of the file, docstrings aside, holds the production base."""
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return any(isinstance(node, ast.Constant) and isinstance(node.value, str)
               and base_default.PRODUCTION_BASE in node.value and id(node) not in docstrings
               for node in ast.walk(tree))


def test_the_production_base_is_spelled_in_one_place():
    """§12: a new file that writes /opt/bilive/autoslice itself fails here; so does a listed file that stopped."""
    spelled = {str(p.relative_to(ROOT)) for folder in ("src", "scripts", "ops", "assets", "tools")
               for p in (ROOT / folder).rglob("*.py") if _spelled_in_code(p)}
    listed = {name for name in SPELLS_IT_ITSELF if (ROOT / name).is_file()}      # a smaller tree holds fewer of them
    assert spelled == listed, (
        "read it from src/autoslice/base/base_default.py (PRODUCTION_BASE for the production host's own layout, "
        f"default_base() for where an unset base falls): {sorted(spelled ^ listed)}")
