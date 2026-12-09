"""The manual lane's import closure may not grow back into the old pipeline.

The closure is computed statically from the lane's own files (scripts/manual_lane.py, the lane package and the
media-host tools), following module-level, function-level and TYPE_CHECKING imports.  Everything outside the
lane that it reaches is registered in import_boundary.json with a reason:

* ``leaf``: small modules whose own closure stays under the registered limit;
* ``pending``: modules that still lead into the old pipeline.  They are allowed to stay but not to be added, and the
  walk does not expand them; each entry names what blocks cutting it.

A new external import fails here until it is registered; a registered module the lane no longer imports must be
removed, so the list stays true.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = json.loads((Path(__file__).with_name("import_boundary.json")).read_text(encoding="utf-8"))
STD = set(sys.stdlib_module_names)
INDEXED = ("src", "scripts", "assets", "ops", "tools")


def _is_lane_own(rel: str) -> bool:
    return (rel == "scripts/manual_lane.py" or rel.startswith("src/autoslice/manual_lane/")
            or (rel.startswith("assets/manual_lane/remote/") and rel.endswith(".py")))


class _Graph:
    def __init__(self) -> None:
        self.files = {p.relative_to(ROOT).as_posix() for top in INDEXED if (ROOT / top).is_dir()
                      for p in (ROOT / top).rglob("*.py") if "__pycache__" not in p.parts}
        self.dotted: dict[str, str] = {}
        for rel in sorted(self.files):
            name = self._dotted_of(rel)
            if name:
                self.dotted.setdefault(name, rel)
            if rel.startswith("src/"):
                self.dotted.setdefault(self._dotted_of(rel)[4:], rel)
        self._edges: dict[str, set[str]] = {}

    @staticmethod
    def _dotted_of(rel: str) -> str:
        parts = rel[:-3].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    @staticmethod
    def _package(rel: str) -> list[str]:
        parts = rel[:-3].split("/")
        return parts[:-1]

    def _ancestors(self, rel: str) -> list[str]:
        parts = rel.split("/")[:-1]
        found = ["/".join(parts[:i]) + "/__init__.py" for i in range(1, len(parts) + 1)]
        return [c for c in found if c in self.files and c != rel]

    def _resolve(self, importer: str, module: str, names: list[str], level: int) -> set[str]:
        out: dict[str, str] = {}

        def add(path: str | None, how: str) -> None:
            if path and path != importer:
                out.setdefault(path, how)

        if level:
            pkg = self._package(importer)
            if level > 1:
                pkg = pkg[: len(pkg) - (level - 1)]
            base = ".".join(pkg + ([module] if module else []))
            if base in self.dotted:
                add(self.dotted[base], "rel")
            for name in names:
                candidate = f"{base}.{name}" if base else name
                if candidate in self.dotted:
                    add(self.dotted[candidate], "rel")
        else:
            if module in self.dotted:
                add(self.dotted[module], "abs")
            else:
                parts = module.split(".")
                while len(parts) > 1:
                    parts = parts[:-1]
                    if ".".join(parts) in self.dotted:
                        add(self.dotted[".".join(parts)], "abs")
                        break
            for name in names:
                if f"{module}.{name}" in self.dotted:
                    add(self.dotted[f"{module}.{name}"], "abs")
            top = module.split(".")[0]
            if "abs" not in out.values() and top not in STD:
                # a script run from its own directory imports its siblings by bare name
                here = importer.rsplit("/", 1)[0] if "/" in importer else ""
                if here and not importer.startswith("src/"):
                    sibling = f"{here}/{top}.py"
                    if sibling in self.files:
                        sub = module.split(".")
                        add(sibling if len(sub) == 1 else self.dotted.get(".".join([*here.split("/"), *sub]), sibling), "bare")
                    elif f"{here}/{top}/__init__.py" in self.files:
                        add(f"{here}/{top}/__init__.py", "bare")
                if not out and importer.startswith("scripts/") and f"scripts/{top}.py" in self.files:
                    add(f"scripts/{top}.py", "bare")
        for path in list(out):
            for ancestor in self._ancestors(path):
                add(ancestor, "pkginit")
        return set(out)

    def edges(self, rel: str) -> set[str]:
        if rel not in self._edges:
            found: set[str] = set()
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        found |= self._resolve(rel, alias.name, [], 0)
                elif isinstance(node, ast.ImportFrom) and (node.module is not None or node.level):
                    found |= self._resolve(rel, node.module or "", [a.name for a in node.names], node.level)
                elif isinstance(node, ast.Call):
                    func = node.func
                    name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
                    if (name in ("import_module", "__import__") and node.args
                            and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                            and not node.args[0].value.startswith(".")):
                        found |= self._resolve(rel, node.args[0].value, [], 0)
            self._edges[rel] = found
        return self._edges[rel]

    def reach(self, starts: set[str], stop: frozenset[str] = frozenset()) -> tuple[set[str], set[str]]:
        """(files reached, stop nodes met); a stop node is recorded but not expanded."""
        seen: set[str] = set()
        met: set[str] = set()
        todo = sorted(starts)
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            for target in self.edges(node):
                if target in stop:
                    met.add(target)
                elif target not in seen:
                    todo.append(target)
        return seen, met


GRAPH = _Graph()
LANE_FILES = {rel for rel in GRAPH.files if _is_lane_own(rel)}
LEAF = REGISTRY["leaf"]
PENDING = REGISTRY["pending"]


def test_the_lane_imports_only_registered_modules() -> None:
    reached, met = GRAPH.reach(LANE_FILES, frozenset(PENDING))
    external = reached - LANE_FILES
    unregistered = sorted(external - set(LEAF))
    stale = sorted(set(LEAF) - external)
    assert not unregistered, (
        f"the lane now reaches {len(unregistered)} modules that are not in import_boundary.json 'leaf' (add each with "
        "a one-line reason, or import from a smaller module); first ones:\n" + "\n".join(unregistered[:30]))
    assert not stale, "registered 'leaf' modules the lane no longer reaches; remove them:\n" + "\n".join(stale)
    gone = sorted(set(PENDING) - met)
    assert not gone, "'pending' modules the lane no longer imports; remove them:\n" + "\n".join(gone)


def test_every_registered_module_has_a_reason() -> None:
    for kind in ("leaf", "pending"):
        for path, reason in REGISTRY[kind].items():
            assert (ROOT / path).is_file(), f"{kind}: {path} does not exist"
            assert isinstance(reason, str) and len(reason.strip()) >= 12, f"{kind}: {path} needs a reason"


def test_registered_leaf_modules_stay_small() -> None:
    limit = REGISTRY["leaf_closure_limit_files"]
    too_big = {}
    for path in LEAF:
        files, _ = GRAPH.reach({path})
        if len(files) > limit:
            too_big[path] = len(files)
    assert not too_big, f"leaf modules whose own import closure exceeds {limit} files: {too_big}"
    for path in PENDING:
        assert path not in LEAF, f"{path} is registered both as leaf and pending"
