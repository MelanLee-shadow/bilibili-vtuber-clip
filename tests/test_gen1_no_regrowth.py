"""Two guards that keep the first-generation (gen-1) autoslice code from growing back.

维护者 2010-06-10 (cleanup order, section D): the new pipeline may only reference the gen-1 modules it
references today, and that list can only shrink; a gen-1 module no production entry reaches is dead code
and the suite goes red until it is deleted (with the tests that only test it).

Both checks read the source text only (``tests/gen1_import_graph.py``); the list and the entries are in
``config/gen1_legacy_boundary.v1.json``.
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.gen1_import_graph import CONFIG, new_code_references, unreachable_gen1

ROOT = Path(__file__).resolve().parents[1]


def _config(root: Path = ROOT) -> dict:
    return json.loads((root / CONFIG).read_text(encoding="utf-8"))


def _diff_frozen(root: Path) -> tuple[list[str], list[str]]:
    actual = new_code_references(root)
    allowed = _config(root)["allowed_from_new_code"]
    added, stale = [], []
    for kind in ("modules", "scripts"):
        for name in sorted(set(actual[kind]) - set(allowed[kind])):
            key = name if kind == "modules" else "scripts." + name
            users = ", ".join(actual["_users"].get(key, []))  # type: ignore[attr-defined]
            added.append(f"{kind[:-1]} {name} (imported by {users})")
        stale += [f"{kind[:-1]} {name}" for name in sorted(set(allowed[kind]) - set(actual[kind]))]
    return added, stale


def _diff_pending(root: Path) -> tuple[list[str], list[str]]:
    """Dead modules not on the frozen pending list, and pending entries that are no longer dead."""
    pending = set(_config(root)["pending_removal"])
    dead = set(unreachable_gen1(root))
    return sorted(dead - pending), sorted(pending - dead)


def _stale_entries(root: Path) -> list[str]:
    scripts = {path.stem for path in (root / "scripts").glob("*.py")}
    return sorted(name for name in _config(root)["entry_scripts"] if name not in scripts)


def test_new_code_only_references_the_frozen_gen1_list():
    added, stale = _diff_frozen(ROOT)
    assert not added, (
        "The new packages (manual_lane, lane_publish, finished_media_review, who_said) import first-generation "
        "code that is not on the frozen list.  Write the capability in the new package instead of importing the "
        "old module; do not add to config/gen1_legacy_boundary.v1.json (it only shrinks):\n  " + "\n  ".join(added))
    assert not stale, (
        "These gen-1 references are no longer imported by the new packages: remove them from "
        "allowed_from_new_code in config/gen1_legacy_boundary.v1.json so the list stays tight:\n  "
        + "\n  ".join(stale))


def test_every_gen1_module_is_reachable_from_a_production_entry():
    stale = _stale_entries(ROOT)
    assert not stale, ("entry_scripts names scripts that no longer exist; remove them from "
                       "config/gen1_legacy_boundary.v1.json:\n  " + "\n  ".join(stale))
    added, healed = _diff_pending(ROOT)
    assert not added, (
        f"{len(added)} gen-1 module(s) under src/autoslice/ are not reachable from the new packages, the "
        "entry scripts in config/gen1_legacy_boundary.v1.json, assets/, ops/ or .agent/skills/.  They are dead: "
        "delete them with the tests that only test them (a module named in a string of live code, such as a "
        "command line or a path constant, counts as reachable):\n  " + "\n  ".join(added))
    assert not healed, (
        "These modules on pending_removal in config/gen1_legacy_boundary.v1.json are gone or reachable again; "
        "remove them from the list so it only shrinks:\n  " + "\n  ".join(healed))


# --- the checks themselves, on a tiny synthetic tree -------------------------------------------------------

def _write(root: Path, rel: str, text: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _tree(tmp_path: Path, *, allowed_modules=(), allowed_scripts=(), entry_scripts=(), pending=()) -> Path:
    _write(tmp_path, "src/autoslice/__init__.py")
    _write(tmp_path, "src/autoslice/manual_lane/__init__.py")
    _write(tmp_path, "scripts/__init__.py")
    config = {
        "schema_version": "gen1-legacy-boundary.v1",
        "new_packages": ["manual_lane", "lane_publish", "finished_media_review", "who_said"],
        "allowed_from_new_code": {"modules": list(allowed_modules), "scripts": list(allowed_scripts)},
        "entry_scripts": list(entry_scripts),
        "pending_removal": list(pending),
    }
    _write(tmp_path, str(CONFIG), json.dumps(config))
    return tmp_path


def test_new_import_of_gen1_module_is_reported_in_every_import_form(tmp_path):
    root = _tree(tmp_path)
    for name in ("old_a", "old_b", "old_c", "old_d", "old_e"):
        _write(root, f"src/autoslice/{name}.py")
    _write(root, "scripts/old_tool.py")
    _write(root, "src/autoslice/manual_lane/step.py", (
        "from ..old_a import x\n"
        "from src.autoslice import old_b\n"
        "def late():\n"
        "    import autoslice.old_c\n"
        "    from scripts.old_tool import run\n"
        "    import importlib\n"
        "    importlib.import_module('autoslice.old_d')\n"
        "'''old_e is only named in prose'''\n"))
    added, stale = _diff_frozen(root)
    named = {entry.split()[1] for entry in added}
    assert named == {"autoslice.old_a", "autoslice.old_b", "autoslice.old_c", "autoslice.old_d", "old_tool"}
    assert stale == []


def test_frozen_list_must_shrink_when_a_reference_goes(tmp_path):
    root = _tree(tmp_path, allowed_modules=["autoslice.old_a", "autoslice.old_gone"], allowed_scripts=["old_tool"])
    _write(root, "src/autoslice/old_a.py")
    _write(root, "scripts/old_tool.py")
    _write(root, "src/autoslice/manual_lane/step.py", "from ..old_a import x\n")
    added, stale = _diff_frozen(root)
    assert added == []
    assert stale == ["module autoslice.old_gone", "script old_tool"]


def test_gen1_module_nothing_reaches_is_reported_but_reachable_ones_are_not(tmp_path):
    root = _tree(tmp_path, entry_scripts=["tool"])
    for name in ("used_by_new", "used_by_script", "used_through_chain", "named_in_command", "dead", "dead_chain"):
        _write(root, f"src/autoslice/{name}.py")
    _write(root, "src/autoslice/manual_lane/step.py", "from ..used_by_new import x\n")
    _write(root, "src/autoslice/used_by_script.py", "from autoslice import used_through_chain\n")
    _write(root, "src/autoslice/dead.py", "from autoslice import dead_chain\n")
    _write(root, "scripts/tool.py", (
        "from src.autoslice import used_by_script\n"
        "CMD = ['python', '-m', 'autoslice.named_in_command']\n"))
    _write(root, "scripts/not_an_entry.py", "from src.autoslice import dead\n")
    assert unreachable_gen1(root) == ["autoslice.dead", "autoslice.dead_chain"]


def test_gen1_module_reached_only_through_a_script_import_is_reachable(tmp_path):
    root = _tree(tmp_path, entry_scripts=["tool"])
    _write(root, "src/autoslice/lazy_user.py", "def f():\n    from scripts.helper import go\n")
    _write(root, "scripts/helper.py", "from src.autoslice import helper_module\n")
    _write(root, "src/autoslice/helper_module.py")
    _write(root, "scripts/tool.py", "from src.autoslice import lazy_user\n")
    assert unreachable_gen1(root) == []


def test_assets_ops_and_skill_files_are_entries(tmp_path):
    root = _tree(tmp_path)
    _write(root, "src/autoslice/for_remote.py")
    _write(root, "assets/manual_lane/remote/tool.py", "from src.autoslice import for_remote\n")
    assert unreachable_gen1(root) == []


def test_missing_entry_script_is_reported(tmp_path):
    root = _tree(tmp_path, entry_scripts=["tool", "gone"])
    _write(root, "scripts/tool.py")
    assert _stale_entries(root) == ["gone"]


def test_pending_list_holds_a_dead_module_and_must_shrink_when_it_is_gone_or_alive_again(tmp_path):
    root = _tree(tmp_path, entry_scripts=["tool"],
                 pending=["autoslice.dead_but_tested", "autoslice.deleted_already", "autoslice.alive"])
    for name in ("dead_but_tested", "alive", "new_dead"):
        _write(root, f"src/autoslice/{name}.py")
    _write(root, "scripts/tool.py", "from src.autoslice import alive\n")
    added, healed = _diff_pending(root)
    assert added == ["autoslice.new_dead"]
    assert healed == ["autoslice.alive", "autoslice.deleted_already"]
