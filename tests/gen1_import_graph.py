"""Import graph of the first-generation (gen-1) autoslice modules.

Gen-1 modules are the top-level ``src/autoslice/*.py`` files.  The new pipeline lives in four
sub-packages, and the code moved out of gen-1 lives in the layered packages listed in
``tests/test_import_layers.py`` (both are "new": not gen-1).  Two questions are answered here, both from the source text only (no imports run):

* which gen-1 modules and ``scripts/`` files do the new packages import (``new_code_references``), and
* which gen-1 modules can no longer be reached from a production entry (``unreachable_gen1``).

An edge is an import statement anywhere in a file (module level or inside a function, ``src.autoslice``
or ``autoslice`` spelling, relative imports, ``from scripts import x`` / ``from scripts.x import``), an
``importlib.import_module("...")`` / ``__import__("...")`` with a literal name, or, for reachability only, a
string constant that names a module (``autoslice.x``) or a script file (``x.py``) outside docstrings.  The
string edges are deliberately generous: a module whose name is written into a command line, a fingerprint
list or a path constant of live code is not unreachable.  A shell script under ``scripts/`` is an entry read as
text: the deploy script runs python it carries in itself, and what that python imports is in use.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from tests.test_import_layers import PACKAGE_LAYERS

CONFIG = Path("config/gen1_legacy_boundary.v1.json")
EXTRA_ENTRY_GLOBS = ("assets/**/*.py", "ops/**/*.py", ".agent/skills/**/*.py")
_STR_MODULE = re.compile(r"(?<![A-Za-z0-9_])autoslice\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)")
_STR_SCRIPT = re.compile(r"(?:^|[/\\\s\"'])([A-Za-z0-9_]+)\.py(?![A-Za-z0-9_])")

Node = tuple[str, str]  # ("mod", "autoslice.x") | ("script", "x") | ("file", "assets/x.py")


def load_config(root: Path) -> dict:
    return json.loads((root / CONFIG).read_text(encoding="utf-8"))


def _module_inventory(root: Path) -> dict[str, Path]:
    package = root / "src" / "autoslice"
    found: dict[str, Path] = {}
    for path in package.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        parts = list(path.relative_to(root / "src").with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        found[".".join(parts)] = path
    return found


def _script_inventory(root: Path) -> dict[str, Path]:
    return {path.stem: path for path in (root / "scripts").glob("*.py")}


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                ids.add(id(body[0].value))
    return ids


class Graph:
    def __init__(self, root: Path):
        self.root = root
        self.modules = _module_inventory(root)
        self.scripts = _script_inventory(root)
        # the four pipeline packages, plus the layered packages of the new structure (tests/test_import_layers.py)
        self.new_packages = (*load_config(root)["new_packages"], *PACKAGE_LAYERS)

    # -- names ------------------------------------------------------------------------------------
    def is_new(self, module: str) -> bool:
        parts = module.split(".")
        return len(parts) >= 2 and parts[1] in self.new_packages

    def gen1(self) -> list[str]:
        return sorted(m for m in self.modules if m.count(".") == 1 and not self.is_new(m))

    def _resolve(self, dotted: str) -> list[str]:
        if dotted.startswith("src."):
            dotted = dotted[4:]
        parts = dotted.split(".")
        return [".".join(parts[:i]) for i in range(1, len(parts) + 1) if ".".join(parts[:i]) in self.modules]

    # -- edges of one file ------------------------------------------------------------------------
    def edges(self, path: Path, self_module: str | None, *, strings: bool) -> set[Node]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        docs = _docstring_ids(tree)
        package_parts: list[str] = []
        if self_module:
            package_parts = (self_module.split(".") if self.modules[self_module].name == "__init__.py"
                             else self_module.split(".")[:-1])
        out: set[Node] = set()

        def add_dotted(dotted: str) -> None:
            for name in self._resolve(dotted):
                out.add(("mod", name))
            head = dotted.split(".")
            if head[0] == "scripts" and len(head) >= 2 and head[1] in self.scripts:
                out.add(("script", head[1]))
            elif len(head) == 1 and head[0] in self.scripts:
                out.add(("script", head[0]))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    add_dotted(alias.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    if not self_module:
                        continue
                    anchor = package_parts[: len(package_parts) - (node.level - 1)]
                    base = ".".join(anchor + ([node.module] if node.module else []))
                if base:
                    add_dotted(base)
                for alias in node.names:
                    candidate = f"{base}.{alias.name}" if base else alias.name
                    add_dotted(candidate)
            elif isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in {"import_module", "__import__", "find_spec"} and node.args:
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        add_dotted(first.value)
            if strings and isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) in docs or len(node.value) > 400:
                    continue
                for match in _STR_MODULE.finditer(node.value):
                    add_dotted("autoslice." + match.group(1))
                for match in _STR_SCRIPT.finditer(node.value):
                    if match.group(1) in self.scripts:
                        out.add(("script", match.group(1)))
        return out

    # -- graphs -----------------------------------------------------------------------------------
    def build(self, *, strings: bool) -> dict[Node, set[Node]]:
        graph: dict[Node, set[Node]] = {}
        for name, path in self.modules.items():
            edges = self.edges(path, name, strings=strings)
            parts = name.split(".")
            edges |= {("mod", ".".join(parts[:i])) for i in range(1, len(parts))}
            graph[("mod", name)] = edges
        for name, path in self.scripts.items():
            graph[("script", name)] = self.edges(path, None, strings=strings and not name.startswith("_export_oss")
                                                 and name != "export_oss_snapshot")
        for pattern in EXTRA_ENTRY_GLOBS:
            for path in self.root.glob(pattern):
                if "__pycache__" not in path.parts:
                    graph[("file", path.relative_to(self.root).as_posix())] = self.edges(path, None, strings=strings)
        for path in sorted((self.root / "scripts").glob("*.sh")) if strings else ():
            text = path.read_text(encoding="utf-8", errors="ignore")
            named: set[Node] = {("mod", name) for match in _STR_MODULE.finditer(text)
                                for name in self._resolve("autoslice." + match.group(1))}
            named |= {("script", match.group(1)) for match in _STR_SCRIPT.finditer(text) if match.group(1) in self.scripts}
            graph[("file", path.relative_to(self.root).as_posix())] = named
        return graph


def new_code_references(root: Path) -> dict[str, list[str]]:
    """Gen-1 modules and scripts the four new packages import, each with the files that import it."""
    graph = Graph(root)
    refs: dict[str, set[str]] = {"modules": set(), "scripts": set()}
    users: dict[str, set[str]] = {}
    for name, path in graph.modules.items():
        if not graph.is_new(name):
            continue
        for kind, target in graph.edges(path, name, strings=False):
            if kind == "mod" and target.count(".") == 1 and not graph.is_new(target) and target != "autoslice":
                refs["modules"].add(target)
                users.setdefault(target, set()).add(path.relative_to(root).as_posix())
            elif kind == "script":
                refs["scripts"].add(target)
                users.setdefault("scripts." + target, set()).add(path.relative_to(root).as_posix())
    return {"modules": sorted(refs["modules"]), "scripts": sorted(refs["scripts"]),
            "_users": {k: sorted(v) for k, v in users.items()}}  # type: ignore[dict-item]


def unreachable_gen1(root: Path) -> list[str]:
    """Gen-1 modules no production entry reaches."""
    graph = Graph(root)
    config = load_config(root)
    full = graph.build(strings=True)
    entries: list[Node] = [("mod", name) for name in graph.modules if graph.is_new(name)]
    entries.append(("mod", "autoslice"))
    entries += [("script", name) for name in config["entry_scripts"] if name in graph.scripts]
    entries += [node for node in full if node[0] == "file"]
    seen: set[Node] = set()
    stack = list(entries)
    while stack:
        node = stack.pop()
        if node in seen or node not in full:
            continue
        seen.add(node)
        stack.extend(full[node])
    return [name for name in graph.gen1() if ("mod", name) not in seen]
