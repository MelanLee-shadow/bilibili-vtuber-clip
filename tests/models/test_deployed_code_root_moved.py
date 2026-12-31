"""The deployed-code-root resolver lives only in models/ (table scripts/gen1_move/tables/models_deployed_code_root.json).

The temporary pre-move forwarder `src/autoslice/deployed_code_root.py` and `LEGACY_ENTRY_MODULE` are removed once
task-pinned versions are live and no host or script calls the old path; the new file stays stdlib-only and nothing in
the repo imports the old module.
"""
from __future__ import annotations

import ast
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "scripts" / "gen1_move" / "tables" / "models_deployed_code_root.json"
MOVES = json.loads(TABLE.read_text(encoding="utf-8"))["moves"]
NEW_FILE = ROOT / "src/autoslice/models/deployed_code_root.py"
OLD_FILE = ROOT / "src/autoslice/deployed_code_root.py"
SHA = "c" * 40


def _module(new_file: str) -> str:
    return "src." + new_file[len("src/"):-len(".py")].replace("/", ".")


@pytest.mark.parametrize("row", MOVES, ids=lambda r: r["old_name"])
def test_old_path_and_new_home_are_one_object(row):
    assert not OLD_FILE.exists() and row.get("old_removed") is True
    new_mod = importlib.import_module(_module(row["new_file"]))
    assert hasattr(new_mod, row["new_name"]) and not hasattr(new_mod, "LEGACY_ENTRY_MODULE")


def test_the_table_names_every_top_level_name_of_the_module():
    tree = ast.parse(NEW_FILE.read_text(encoding="utf-8"))
    defined = {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    defined |= {n.target.id for n in tree.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
    defined |= {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    born_here = {"task_code_root_reference", "task_code_root_bootstrap"}
    assert defined - born_here == {row["new_name"] for row in MOVES}


def test_the_new_home_is_stdlib_only():
    tree = ast.parse(NEW_FILE.read_text(encoding="utf-8"))
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and not n.level}
    assert not any(isinstance(n, ast.ImportFrom) and n.level for n in ast.walk(tree))
    assert imported <= set(sys.stdlib_module_names), sorted(imported - set(sys.stdlib_module_names))


def _deployment(tmp_path: Path) -> Path:
    base = tmp_path / "runtime"
    repo = base / "versions" / SHA / "repo"
    repo.mkdir(parents=True)
    (repo / "DEPLOYED_COMMIT").write_text(SHA + "\n")
    (base / "current").symlink_to(f"versions/{SHA}")
    return base


def _run(args: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run([sys.executable, *args], check=True, capture_output=True, text=True, cwd=cwd)
    assert result.stderr == ""
    return result.stdout


@pytest.mark.parametrize("flags", [[], ["--reference"], ["--bootstrap"]])
def test_the_old_file_run_by_path_or_dash_m_prints_what_the_new_home_prints(tmp_path, flags):
    base = _deployment(tmp_path)
    tail = ["--base", str(base), *flags]
    expected = _run(["-I", str(NEW_FILE), *tail])
    assert expected.strip() or flags == ["--bootstrap"]
    assert _run(["-m", "src.autoslice.models.deployed_code_root", *tail], cwd=ROOT) == expected
    gone = subprocess.run([sys.executable, "-m", "src.autoslice.deployed_code_root", *tail],
                          capture_output=True, text=True, cwd=ROOT)
    assert gone.returncode != 0


def test_the_old_file_alone_with_the_new_one_beside_it_runs_on_a_bare_host(tmp_path):
    """A version tree on a bare host: the stdlib-only new home runs in isolated mode without any package marker."""
    base = _deployment(tmp_path)
    tree = tmp_path / "host" / "src" / "autoslice" / "models"
    tree.mkdir(parents=True)
    shutil.copy(NEW_FILE, tree / "deployed_code_root.py")
    out = _run(["-I", str(tree / "deployed_code_root.py"), "--base", str(base)])
    assert out.strip() == str(base / "versions" / SHA / "repo")


def _imported_names(path: Path, tree: ast.AST) -> list[tuple[int, str]]:
    """Absolute dotted names a file imports (relative forms resolved against its place in the repo)."""
    package = list(path.relative_to(ROOT).parent.parts)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(package[: len(package) - (node.level - 1)] + ([node.module] if node.module else [])) if node.level else node.module or ""
            found += [(node.lineno, base)] + [(node.lineno, f"{base}.{a.name}") for a in node.names]
    return found


def test_nothing_in_the_repo_imports_the_old_module():
    """In-repo code reaches only src.autoslice.models.deployed_code_root."""
    offenders = []
    for folder in ("src", "scripts", "tests", "tools", "ops", "assets"):
        for path in (ROOT / folder).rglob("*.py"):
            if path == Path(__file__).resolve() or "__pycache__" in path.parts:
                continue
            for line, name in _imported_names(path, ast.parse(path.read_text(encoding="utf-8"))):
                if name in ("src.autoslice.deployed_code_root", "autoslice.deployed_code_root"):
                    offenders.append(f"{path.relative_to(ROOT)}:{line}")
    assert not offenders, "import src.autoslice.models.deployed_code_root instead: " + ", ".join(offenders)
