#!/usr/bin/env python3
"""生成某一批的搬迁表草稿(新结构第三节第 1 条)。

用法(在仓库根):
  python3 scripts/gen1_move/move_table.py --surface <static-surface.json> --package base [--package profile ...]
         [--archive-ref archive/autoslice-gen1 --repo <含存档标签的仓库> | --root <含 src/autoslice 的目录>] [--out scripts/gen1_move/tables/base.json]

做法: 用 slice.py(同一份量具)从 surface 里在用的名字出发追依赖，取闭包里属于所选包的、有定义的名字，
按 structure.py 的归包表归包，每个名字一行: 旧模块:名字 -> 新文件:新名字。草稿里 new_file 沿用旧文件名
(src/autoslice/<包>/<旧模块>.py)，执行者再改文件名、超过 800 行的按函数分组拆开；函数本体不动。

默认读存档标签里的源码(搬走名字之后，工作树里的旧模块已经变成转手，追不到原定义)。surface 是 D2 的
static_surface.py 在 main 上的输出(D3 用的是 static-surface-83830149b.json)，随批次不变。

标记:
  rename_required  以下划线开头、却被别的包(含现有四个包和 scripts)用到的名字，新家必须是公开名；
                   草稿给出去掉下划线的建议名，重名时不给建议，留给执行者选。compare_moved.py 检查它。
  parents_delta    定义里用了 __file__ 时给 1: 新家比旧文件深一层目录，Path(__file__)...parents[N] 的 N 要加 1，
                   compare_moved 只容许这一处差别。
  warn             "uses __file__": 同上，提示人再看一眼路径含义。
输出的表就是 compare_moved.py 的输入格式(见它的头注)。
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

if __package__ in (None, ""):  # 作为脚本直接运行(含 python3 -I)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.gen1_move.hermetic import git_env
from scripts.gen1_move.structure import ASSIGNMENT, EXTRA_SEEDS, KNOT_HEAVY, NAME_ASSIGNMENT, NOT_MOVED, OLD_PACKAGES, load_slice

SCHEMA = "gen1-move-table.v1"
DEFAULT_REF = "archive/autoslice-gen1"


def _is_private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _kind(node: ast.AST) -> str:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return "function"
    if isinstance(node, ast.ClassDef):
        return "class"
    return "const"


def _imports_old_package(node: ast.AST) -> bool:
    """定义里有没有 import 现有四个包或 scripts/(任意深度，含函数体里的 import)。"""
    for x in ast.walk(node):
        if isinstance(x, ast.ImportFrom) and not x.level and (x.module or "").split(".")[0] == "scripts":
            return True  # 新包也不引用 scripts/(冻结名单只减不加)
        if isinstance(x, ast.Import) and any(a.name.split(".")[0] == "scripts" for a in x.names):
            return True
        if isinstance(x, ast.ImportFrom):
            parts = (x.module or "").split(".")
            rest = parts[1:] if parts[:1] == ["autoslice"] else parts[2:] if parts[:2] == ["src", "autoslice"] else None
            if x.level:
                rest = parts if x.level == 1 and x.module else None
            if rest and rest[0] in OLD_PACKAGES:
                return True
            if rest == [] and any(a.name in OLD_PACKAGES for a in x.names):
                return True
        elif isinstance(x, ast.Import):
            for a in x.names:
                parts = a.name.split(".")
                rest = parts[1:] if parts[:1] == ["autoslice"] else parts[2:] if parts[:2] == ["src", "autoslice"] else []
                if rest and rest[0] in OLD_PACKAGES:
                    return True
    return False


def build_table(
    root: Path,
    surface: Path,
    packages: Sequence[str],
    assignment: Mapping[str, str] = ASSIGNMENT,
    knot_heavy: frozenset[tuple[str, str]] = KNOT_HEAVY,
    name_assignment: Mapping[tuple[str, str], str] = NAME_ASSIGNMENT,
    not_moved: frozenset[tuple[str, str]] = NOT_MOVED,
    extra_seeds: frozenset[tuple[str, str]] = EXTRA_SEEDS,
    batch_scope: bool = False,
    emit: Sequence[str] | None = None,
) -> dict[str, object]:
    for name in packages:
        if name not in assignment or name.startswith("KNOT_"):
            raise ValueError(f"{name!r} 不是可搬的包(两个结按新结构第五节另行处理)；可选: "
                             + ", ".join(p for p in assignment if not p.startswith("KNOT_")))
    mod_pkg = {m: p for p, ms in assignment.items() for m in ms.split()}

    def pkg_of(mod: str, name: str) -> str | None:
        return name_assignment.get((mod, name)) or mod_pkg.get(mod)

    emitted = set(emit) if emit else set(packages)
    if not emitted <= set(packages):
        raise ValueError(f"--emit {sorted(emitted - set(packages))} 不在 --package 里")
    g = load_slice(root, surface)
    close, M, deps, d = g["close"], g["M"], g["deps"], g["d"]
    seeds: set[tuple[str, str]] = set()
    external: set[tuple[str, str]] = set()  # 现有四个包和 scripts 直接用到的名字
    for section in ("from_new_packages", "from_entry_scripts"):
        for mod, entry in d[section].items():
            for n, info in entry["names"].items():
                seeds.add((mod, n))
                if info["calls"] or info["refs"] or info["imported_at"]:
                    external.add((mod, n))
    seeds |= extra_seeds
    seeds -= knot_heavy | not_moved
    if batch_scope:
        # 批内范围: 只从本批包里的种子出发，且只顺着本批包里的名字往下追；经过别的包或没归包的旧模块才追到的名字
        # (它们的使用方还没搬)留给用到它们的那一批。
        scope = set(packages)
        seen = set()
        todo = [s for s in seeds if pkg_of(*s) in scope]
        while todo:
            key = todo.pop()
            if key in seen or key in not_moved or pkg_of(*key) not in scope:
                continue
            seen.add(key)
            m = M(key[0])
            for node in m.defs.get(key[1], []):
                todo.extend(deps(m, node))
            if key[1] in m.imp:
                todo.append(m.imp[key[1]])
        # 依赖「没搬」名字或没归包模块名字的名字，本批也不搬(它搬走后新家要 import 旧模块或没归包的模块)，连锁传下去。
        def blocked(dep: tuple[str, str], gone: set[tuple[str, str]]) -> bool:
            return dep in not_moved or dep in gone or pkg_of(*dep) is None

        # 定义里(含函数体)import 了现有四个包或 scripts/ 的名字也不搬: 新包不许引用它们(例: router_search 在函数里才 import
        # manual_lane.work_lookup；term_authority 的几个函数在函数体里 import scripts.profile_glossary_terms)。
        not_moving: set[tuple[str, str]] = {
            key for key in seen
            if any(_imports_old_package(node) for node in M(key[0]).defs.get(key[1], []))
        }
        changed = True
        while changed:
            changed = False
            for key in sorted(seen - not_moving):
                m = M(key[0])
                if any(blocked(dep, not_moving) for node in m.defs.get(key[1], []) for dep in deps(m, node)):
                    not_moving.add(key)
                    changed = True
        seen -= not_moving
    else:
        seen, _unresolved = close(seeds)
        not_moving = set()

    used_by_other_package: set[tuple[str, str]] = set()
    for mod, name in seen:
        m = M(mod)
        for node in m.defs.get(name, []):
            for dep in deps(m, node):
                if dep in seen and pkg_of(*dep) != pkg_of(mod, name):
                    used_by_other_package.add(dep)

    selected = emitted
    rows: list[dict[str, object]] = []
    passthrough = 0
    unassigned = sorted({mod for mod, n in seen if pkg_of(mod, n) is None})
    for mod, name in sorted(seen, key=lambda k: (k[0], getattr(M(k[0]).defs.get(k[1], [None])[0], "lineno", 0), k[1])):
        if pkg_of(mod, name) not in selected:
            continue
        nodes = M(mod).defs.get(name)
        if not nodes:
            passthrough += 1  # 旧模块里只是转手 import 来的名字，没有定义，不进表
            continue
        new_file = f"src/autoslice/{pkg_of(mod, name)}/{mod}.py"
        row: dict[str, object] = {
            "old_module": mod, "old_name": name, "new_file": new_file, "new_name": name, "kind": _kind(nodes[0]),
        }
        warns: list[str] = []
        if any(isinstance(x, ast.Name) and x.id == "__file__" for n in nodes for x in ast.walk(n)):
            warns.append("uses __file__")
            row["parents_delta"] = 1  # 新家 src/autoslice/<包>/ 比旧文件深一层；compare_moved 只容许 parents 下标加这个数
        if _is_private(name) and ((mod, name) in external or (mod, name) in used_by_other_package):
            row["rename_required"] = True
            suggestion = name.lstrip("_")
            if suggestion and suggestion not in M(mod).defs:
                row["new_name"] = suggestion
            else:
                warns.append(f"public name {suggestion!r} clashes: choose one")
        if warns:
            row["warn"] = warns
        rows.append(row)
    return {
        "schema": SCHEMA,
        "batch": "+".join(sorted(emitted)),
        "draft": "new_file 沿用旧文件名，执行者改文件名和拆分后再提交；本文件是搬迁的账",
        "moves": rows,
        "_summary": {
            "names": len(rows), "rename_required": sum(1 for r in rows if r.get("rename_required")),
            "passthrough_skipped": passthrough, "closure_modules_without_package": unassigned,
            "dependents_left_behind": sorted(f"{m}.{n}" for m, n in not_moving if pkg_of(m, n) in selected),
        },
    }


def export_archive(repo: Path, ref: str, dest: Path) -> Path:
    """把 ref 里 src/autoslice/ 顶层 .py 导出到 dest/src/autoslice/，返回 dest。"""
    proc = subprocess.run(["git", "-C", str(repo), "archive", ref, "src/autoslice"], capture_output=True, check=False, env=git_env())
    if proc.returncode:
        raise RuntimeError(f"git archive {ref} 失败: {proc.stderr.decode(errors='replace').strip()}")
    target = dest / "src" / "autoslice"
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
        for member in tar:
            parts = member.name.split("/")
            if member.isfile() and len(parts) == 3 and parts[:2] == ["src", "autoslice"] and parts[2].endswith(".py"):
                handle = tar.extractfile(member)
                if handle is not None:
                    (target / parts[2]).write_bytes(handle.read())
    return dest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--surface", type=Path, required=True)
    parser.add_argument("--package", action="append", required=True)
    parser.add_argument("--emit", action="append", help="只输出这些包的行(须在 --package 里)；范围仍按全部 --package 算")
    parser.add_argument("--batch-scope", action="store_true", help="只在 --package 列的包内顺依赖追(见 build_table)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--archive-ref", default=DEFAULT_REF)
    source.add_argument("--root", type=Path)
    parser.add_argument("--repo", type=Path, help="--archive-ref 所在的仓库(用 --archive-ref 时必给)")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.root:
            table = build_table(args.root, args.surface, args.package, batch_scope=args.batch_scope, emit=args.emit)
        elif not args.repo:
            raise ValueError("用 --archive-ref 时必须给 --repo(存档标签所在的仓库)；或改用 --root")
        else:
            with tempfile.TemporaryDirectory(prefix="gen1-move-table-") as tmp:
                table = build_table(export_archive(args.repo, args.archive_ref, Path(tmp)), args.surface, args.package, batch_scope=args.batch_scope, emit=args.emit)
    except (ValueError, RuntimeError) as exc:
        print(f"move_table: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(table, ensure_ascii=False, indent=1) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    summary = table["_summary"]
    print(f"move_table: {summary}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
