"""No module finishes another module's data at its own import.

2010-06-11: when the romaji table moved to `text/romaji_kana.py`, the loop that adds the contracted sounds stayed in
the old-location module, which imported the table and filled it.  The table was complete only in a process that had
also imported the old module; the pipeline imports only the new one and ran with the short table.  The general form:
a module imports an object from another module of the repository and changes it while being imported.  Such a
statement belongs in the module that owns the object.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUTATORS = {"update", "setdefault", "append", "extend", "add", "insert", "pop", "popitem", "remove", "discard", "clear", "sort"}


def import_time_mutations(source: str) -> list[tuple[int, str]]:
    """(line, what) for each import-time statement of `source` that changes an object imported from the repository."""
    tree = ast.parse(source)
    imported = {a.asname or a.name: n.module or "." * n.level for n in tree.body if isinstance(n, ast.ImportFrom)
                and (n.level or (n.module or "").startswith(("src.", "scripts."))) for a in n.names}
    found = set()
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue                                      # a body runs when called, not at import
        for n in ast.walk(statement):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            target = None
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in MUTATORS:
                target = n.func.value
            elif isinstance(n, (ast.Subscript, ast.Attribute)) and isinstance(n.ctx, (ast.Store, ast.Del)):
                target = n.value
            elif isinstance(n, ast.AugAssign):
                target = n.target
            if isinstance(target, ast.Name) and target.id in imported:
                found.add((n.lineno, f"{target.id} (from {imported[target.id]})"))
    return sorted(found)


def test_the_scan_sees_each_form_and_leaves_a_modules_own_objects_alone():
    theirs = "from .text.table import ROWS, NAMES\n"
    assert import_time_mutations(theirs + "for k in 'ab':\n    ROWS.setdefault(k, 1)\n") == [(3, "ROWS (from text.table)")]
    assert import_time_mutations(theirs + "ROWS['x'] = 1\nNAMES += ['y']\ndel ROWS['z']\n") == [
        (2, "ROWS (from text.table)"), (3, "NAMES (from text.table)"), (4, "ROWS (from text.table)")]
    assert import_time_mutations(theirs + "def later():\n    ROWS.update(a=1)\n") == []
    assert import_time_mutations("import sys\nMINE = {}\nMINE.update(a=1)\nsys.path.insert(0, '.')\n") == []
    assert import_time_mutations(theirs + "MINE = dict(ROWS)\nMINE.update(a=1)\n") == []


def test_no_module_changes_at_import_an_object_it_imported_from_the_repository():
    found = [f"{path.relative_to(ROOT)}:{line}: changes {what} while being imported"
             for folder in ("src", "scripts") for path in sorted((ROOT / folder).rglob("*.py"))
             for line, what in import_time_mutations(path.read_text(encoding="utf-8"))]
    assert not found, "Move each statement into the module that owns the object:\n" + "\n".join(found)
