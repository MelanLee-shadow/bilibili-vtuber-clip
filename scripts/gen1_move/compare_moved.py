#!/usr/bin/env python3
"""逐字比对：搬走的名字在新家里和 archive/autoslice-gen1 里的原定义必须语法树相同(新结构第三节第 3 条)。

用法(在仓库根):
  python3 scripts/gen1_move/compare_moved.py --table scripts/gen1_move/tables/base.json [--table ...]
         [--archive-ref archive/autoslice-gen1] --root <树> [--archive-repo <仓库>] [--allow-removed-old]
退出码: 0 全绿；1 有红(逐条列出)；2 搬迁表本身有误。

搬迁表(JSON，机器可读，随改动一起提交，是搬迁的账；move_table.py 生成草稿，执行者改文件名):
  {"schema": "gen1-move-table.v1",
   "batch": "base",                                  # 可选，只是标签
   "moves": [
     {"old_module": "cpa_gemini_client",              # src/autoslice/<old_module>.py，按存档标签里的原文
      "old_name": "JsonValue",                        # 旧模块里的名字(函数、类或模块级赋值)
      "new_file": "src/autoslice/base/json_types.py", # 新家
      "new_name": "JsonValue",                        # 新家里的名字；与 old_name 不同即登记了一次改名
      "rename_required": false,                       # 可选；true 表示必须改成公开名(new_name 不得以 _ 开头)
      "parents_delta": 1}                             # 可选；定义里 Path(__file__)...parents[N] 的 N 在新家要加这个数
                                                      # (新家比旧文件深一层目录，不加则指到别的目录)；这是第三种、也是唯一
                                                      # 另一种容许的差别，只改 __file__ 链上的 parents 下标，别处照旧报红
      "old_removed": true}                            # 可选；旧模块的名字全搬走后成了没人引用的死转手，整个文件已按
                                                      # 「死模块要删」(test_gen1_no_regrowth)删除：旧文件确实不存在时跳过
                                                      # 转手核对；旧文件还在则照常核对(不能靠这个字段留着旧定义)
   ]}
  可选字段 kind / warn / note 只给人看，不参与比对。多张表可同时传，改名在所有表之间互相可见
  (后一批的函数引用前一批改过名的名字时，需要看到前一批的改名)。

只容许两种差别: ①import 的写法(模块路径、相对/绝对、import 与 from-import 的形式)；import 的名字和
别名必须相同。②表里登记过的改名，及函数体里对这些名字的引用。docstring、注释以外的一切语法树差别都报红。
再核一行转手: 旧模块(工作树里现在的文件)不得再定义这个名字，且必须从新家 import 它。
--allow-removed-old 只在旧模块整个文件已删除时用，跳过这一项。

本脚本随搬迁完成撤掉(旧包删除、标签留着之后没有用)。
"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path

if __package__ in (None, ""):  # 作为脚本直接运行
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.gen1_move.hermetic import git_env

SCHEMA = "gen1-move-table.v1"
_REQUIRED = {"old_module", "old_name", "new_file", "new_name"}
_OPTIONAL = {"rename_required", "parents_delta", "old_removed", "kind", "warn", "note"}
_AUTOSLICE_PREFIX = "src/autoslice/"


class TableError(ValueError):
    """搬迁表本身有误(退出码 2)。"""


@dataclass(frozen=True)
class Move:
    old_module: str
    old_name: str
    new_file: str
    new_name: str
    rename_required: bool = False
    parents_delta: int = 0
    old_removed: bool = False

    @property
    def new_module(self) -> str:
        """新家的点分模块路径，如 autoslice.base.json_types。"""
        stem = self.new_file[len("src/"):-len(".py")]
        parts = stem.split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)


@dataclass(frozen=True)
class Finding:
    move: Move
    kind: str
    detail: str

    def __str__(self) -> str:
        m = self.move
        head = f"RED [{self.kind}] {m.old_module}.{m.old_name} -> {m.new_file}:{m.new_name}"
        return head + "\n    " + self.detail.replace("\n", "\n    ")


# --- 表 ----------------------------------------------------------------------------------------------


def load_table(path: Path) -> list[Move]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TableError(f"{path}: 读不了搬迁表: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("moves"), list):
        raise TableError(f"{path}: 不是 {SCHEMA}(要有 schema 和 moves 数组)")
    moves: list[Move] = []
    for i, row in enumerate(data["moves"]):
        where = f"{path} moves[{i}]"
        if not isinstance(row, dict):
            raise TableError(f"{where}: 不是对象")
        keys = set(row)
        if not _REQUIRED <= keys:
            raise TableError(f"{where}: 缺字段 {sorted(_REQUIRED - keys)}")
        if keys - _REQUIRED - _OPTIONAL:
            raise TableError(f"{where}: 不认识的字段 {sorted(keys - _REQUIRED - _OPTIONAL)}")
        for key in _REQUIRED:
            if not isinstance(row[key], str) or not row[key]:
                raise TableError(f"{where}: {key} 必须是非空字符串")
        if not row["new_file"].startswith(_AUTOSLICE_PREFIX) or not row["new_file"].endswith(".py"):
            raise TableError(f"{where}: new_file 必须是 {_AUTOSLICE_PREFIX}**.py")
        required = row.get("rename_required", False)
        if not isinstance(required, bool):
            raise TableError(f"{where}: rename_required 必须是布尔")
        delta = row.get("parents_delta", 0)
        if isinstance(delta, bool) or not isinstance(delta, int) or delta < 0:
            raise TableError(f"{where}: parents_delta 必须是非负整数")
        removed = row.get("old_removed", False)
        if not isinstance(removed, bool):
            raise TableError(f"{where}: old_removed 必须是布尔")
        moves.append(Move(row["old_module"], row["old_name"], row["new_file"], row["new_name"], required, delta, removed))
    return moves


def check_moves(moves: Sequence[Move]) -> None:
    seen_old: set[tuple[str, str]] = set()
    seen_new: dict[tuple[str, str], Move] = {}
    for m in moves:
        old_key = (m.old_module, m.old_name)
        if old_key in seen_old:
            raise TableError(f"搬迁表里 {m.old_module}.{m.old_name} 出现了两次")
        seen_old.add(old_key)
        new_key = (m.new_file, m.new_name)
        if new_key in seen_new:
            other = seen_new[new_key]
            raise TableError(
                f"{m.new_file}:{m.new_name} 同时是 {other.old_module}.{other.old_name} 和 "
                f"{m.old_module}.{m.old_name} 的新家(同名冲突)"
            )
        seen_new[new_key] = m


# --- 语法树 ------------------------------------------------------------------------------------------


def definitions(tree: ast.Module, name: str) -> list[ast.stmt]:
    """模块里定义 name 的全部语句，按出现顺序；规则与 slice.py 的 Mod.walk 相同
    (函数、类、赋值；穿过 if / try / with)。"""
    found: list[ast.stmt] = []

    def targets(t: ast.expr, node: ast.stmt) -> None:
        if isinstance(t, ast.Name):
            if t.id == name:
                found.append(node)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                targets(e, node)

    def walk(body: Iterable[ast.stmt]) -> None:
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if n.name == name:
                    found.append(n)
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    targets(t, n)
            elif isinstance(n, (ast.AnnAssign, ast.AugAssign)):
                targets(n.target, n)
            elif isinstance(n, ast.If):
                walk(n.body)
                walk(n.orelse)
            elif isinstance(n, ast.Try):
                walk(n.body)
                walk(n.orelse)
                walk(n.finalbody)
                for h in n.handlers:
                    walk(h.body)
            elif isinstance(n, ast.With):
                walk(n.body)

    walk(tree.body)
    return found


def _resolve_old_module(module: str | None, level: int) -> str | None:
    """from 语句指向的旧模块名(src/autoslice 顶层模块)；指向别处返回 None。"""
    parts = module.split(".") if module else []
    if level == 1:
        rest = parts
    elif level == 0 and parts[:1] == ["autoslice"]:
        rest = parts[1:]
    elif level == 0 and parts[:2] == ["src", "autoslice"]:
        rest = parts[2:]
    else:
        return None
    return rest[0] if len(rest) == 1 else None


def _rename_map(old_module: str, tree: ast.Module, renames: Mapping[tuple[str, str], str]) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """(标识符改名表, import 里被导入名的改名表)。标识符改名: 本模块里被登记改名的定义，以及
    从被改名的旧模块名 import 进来、没带 as 的名字。"""
    ident: dict[str, str] = {}
    for (mod, name), new in renames.items():
        if mod == old_module and new != name:
            ident[name] = new
    imported: dict[tuple[str, str], str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            src = _resolve_old_module(node.module, node.level)
            if src is None:
                continue
            for alias in node.names:
                new = renames.get((src, alias.name))
                if new is not None and new != alias.name:
                    imported[(src, alias.name)] = new
                    if alias.asname is None:
                        ident[alias.name] = new
    return ident, imported


class _Normalize(ast.NodeTransformer):
    """import 写法归一，并按改名表改标识符。新旧两侧都过这一道；新侧的改名表为空。"""

    def __init__(self, ident: Mapping[str, str], imported: Mapping[tuple[str, str], str], parents_delta: int = 0) -> None:
        self.ident = ident
        self.imported = imported
        self.parents_delta = parents_delta

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        # 只改 __file__ 链上的 .parents[N]: 新家深一层目录(搬迁表登记的 parents_delta)
        node = self.generic_visit(node)  # type: ignore[assignment]
        value, index = node.value, node.slice
        if (self.parents_delta and isinstance(value, ast.Attribute) and value.attr == "parents"
                and isinstance(index, ast.Constant) and isinstance(index.value, int) and not isinstance(index.value, bool)
                and any(isinstance(x, ast.Name) and x.id == "__file__" for x in ast.walk(value))):
            return ast.copy_location(ast.Subscript(value=value, slice=ast.Constant(index.value + self.parents_delta), ctx=node.ctx), node)
        return node

    def visit_Name(self, node: ast.Name) -> ast.AST:
        return ast.copy_location(ast.Name(id=self.ident.get(node.id, node.id), ctx=node.ctx), node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        node.name = self.ident.get(node.name, node.name)
        return self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        node.name = self.ident.get(node.name, node.name)
        return self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> ast.AST:
        names = [ast.alias(name=a.name.split(".")[-1] if a.asname else a.name, asname=a.asname) for a in node.names]
        return ast.copy_location(ast.ImportFrom(module=None, names=names, level=0), node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST:
        src = _resolve_old_module(node.module, node.level)
        names = []
        for a in node.names:
            name = self.imported.get((src, a.name), a.name) if src else a.name
            names.append(ast.alias(name=name, asname=a.asname))
        return ast.copy_location(ast.ImportFrom(module=None, names=names, level=0), node)


def _canonical(
    nodes: Sequence[ast.stmt], ident: Mapping[str, str], imported: Mapping[tuple[str, str], str], parents_delta: int = 0
) -> list[str]:
    out = []
    for node in nodes:
        clone = ast.fix_missing_locations(_Normalize(ident, imported, parents_delta).visit(copy.deepcopy(node)))
        out.append(ast.unparse(clone))
    return out


def _diff(old: Sequence[str], new: Sequence[str]) -> str:
    text = "\n".join(
        unified_diff(
            "\n".join(old).splitlines(), "\n".join(new).splitlines(),
            "archive(改名/import 归一后)", "new home", lineterm="", n=1,
        )
    )
    lines = text.splitlines()
    return "\n".join(lines[:14] + (["..."] if len(lines) > 14 else []))


# --- 比对 --------------------------------------------------------------------------------------------


def _forwarder_findings(move: Move, old_path: Path) -> list[Finding]:
    if not old_path.is_file():
        return [Finding(move, "old-module-missing", f"{old_path} 不存在(整个文件已删除时加 --allow-removed-old)")]
    tree = ast.parse(old_path.read_text(encoding="utf-8"), filename=str(old_path))
    findings: list[Finding] = []
    if definitions(tree, move.old_name):
        findings.append(Finding(move, "duplicate-definition", "旧模块里还留着这个名字的定义，应改成从新家 import(只能有一份定义)"))
    if not _imports_from_new_home(tree, move):
        findings.append(Finding(
            move, "no-forwarder",
            f"旧模块没有从 {move.new_module} import {move.new_name}"
            + (f" as {move.old_name}" if move.new_name != move.old_name else ""),
        ))
    return findings


def _imports_from_new_home(tree: ast.Module, move: Move) -> bool:
    def module_level(body: Iterable[ast.stmt]) -> Iterable[ast.stmt]:
        for n in body:
            yield n
            if isinstance(n, ast.If):
                yield from module_level(n.body)
                yield from module_level(n.orelse)
            elif isinstance(n, ast.Try):
                yield from module_level(n.body)
                yield from module_level(n.orelse)
                yield from module_level(n.finalbody)
                for h in n.handlers:
                    yield from module_level(h.body)

    here = ["autoslice"]  # 旧模块位于 src/autoslice/ 顶层
    for node in module_level(tree.body):
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level:
            base = here[: len(here) - (node.level - 1)]
            module = ".".join([*base, *([node.module] if node.module else [])])
        else:
            module = node.module or ""
            if module.startswith("src."):
                module = module[4:]
        if module != move.new_module:
            continue
        for alias in node.names:
            if alias.name == move.new_name and (alias.asname or alias.name) == move.old_name:
                return True
    return False


def compare(
    moves: Sequence[Move],
    read_archive: Callable[[str], str],
    root: Path,
    allow_removed_old: bool = False,
) -> list[Finding]:
    """逐条核对；read_archive(旧模块名) 返回存档标签里该模块的源文本。"""
    check_moves(moves)
    renames = {(m.old_module, m.old_name): m.new_name for m in moves}
    archive_trees: dict[str, ast.Module] = {}
    new_trees: dict[str, ast.Module | None] = {}
    findings: list[Finding] = []
    for m in moves:
        if m.rename_required and m.new_name.startswith("_"):
            findings.append(Finding(m, "not-public", "这个名字被别的包用到，新家里必须是公开名(不以 _ 开头)"))
        if m.old_module not in archive_trees:
            try:
                archive_trees[m.old_module] = ast.parse(read_archive(m.old_module))
            except (OSError, SyntaxError, ValueError) as exc:
                findings.append(Finding(m, "archive-unreadable", f"读不了存档里的 {m.old_module}: {exc}"))
                continue
        old_tree = archive_trees[m.old_module]
        old_nodes = definitions(old_tree, m.old_name)
        if not old_nodes:
            findings.append(Finding(m, "no-archive-definition", "存档标签里这个模块没有这个名字的定义(只是转手 import 的名字不该进搬迁表)"))
            continue
        if m.new_file not in new_trees:
            path = root / m.new_file
            new_trees[m.new_file] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path)) if path.is_file() else None
        new_tree = new_trees[m.new_file]
        if new_tree is None:
            findings.append(Finding(m, "no-new-file", f"{m.new_file} 不存在"))
            continue
        new_nodes = definitions(new_tree, m.new_name)
        if not new_nodes:
            findings.append(Finding(m, "no-new-definition", f"{m.new_file} 里没有 {m.new_name} 的定义(改名没登记进搬迁表?)"))
            continue
        ident, imported = _rename_map(m.old_module, old_tree, renames)
        old_canon = _canonical(old_nodes, ident, imported, m.parents_delta)
        new_canon = _canonical(new_nodes, {}, {})
        if old_canon != new_canon:
            findings.append(Finding(m, "differs", _diff(old_canon, new_canon)))
        old_path = root / "src" / "autoslice" / f"{m.old_module}.py"
        if not allow_removed_old and not (m.old_removed and not old_path.is_file()):
            findings.extend(_forwarder_findings(m, old_path))
    return findings


def git_archive_reader(repo: Path, ref: str) -> Callable[[str], str]:
    def read(module: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"{ref}:src/autoslice/{module}.py"],
            capture_output=True, text=True, check=False, env=git_env(),
        )
        if proc.returncode:
            raise OSError(proc.stderr.strip() or f"git show {ref}:{module} 失败")
        return proc.stdout

    return read


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--table", action="append", type=Path, required=True)
    parser.add_argument("--archive-ref", default="archive/autoslice-gen1")
    parser.add_argument("--root", type=Path, required=True, help="含 src/autoslice 的工作树")
    parser.add_argument("--archive-repo", type=Path, help="存档标签所在的仓库，默认同 --root")
    parser.add_argument("--allow-removed-old", action="store_true")
    args = parser.parse_args(argv)
    try:
        moves = [m for table in args.table for m in load_table(table)]
        findings = compare(moves, git_archive_reader(args.archive_repo or args.root, args.archive_ref), args.root, args.allow_removed_old)
    except TableError as exc:
        print(f"搬迁表有误: {exc}", file=sys.stderr)
        return 2
    for finding in findings:
        print(finding)
    verdict = "RED" if findings else "GREEN"
    print(f"{verdict}: {len(moves)} 个名字, {len(findings)} 处红")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
