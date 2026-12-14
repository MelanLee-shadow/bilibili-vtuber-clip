#!/usr/bin/env python3
"""按搬迁表搬(新结构第三节第 2 条的机械部分)：建新家、旧模块留转手行、把新流水线的 import 改成指向新家。

用法(在仓库根；先出表再跑，之后用 compare_moved.py 逐字核对):
  python3 scripts/gen1_move/apply_moves.py homes --table scripts/gen1_move/tables/net.json --root .
  python3 scripts/gen1_move/apply_moves.py consumers --table scripts/gen1_move/tables/net.json --root . FILE...

  homes      每个旧模块: 表里的名字(只认模块顶层的函数、类、赋值)按原文照搬进新文件(定义前紧贴的注释行一起走)，
             新文件只带这些定义用到的 import(指向旧模块的 import 改指新家)；旧模块里这些定义删掉，换成
             `from .<包>.<文件> import 名字 as 名字`(改名的 `新名 as 旧名`)，并去掉只被搬走的定义用过的 import。
             定义里被登记改名的标识符(含定义处自己的名字)按表改成新名；其他字符一个不动。
  consumers  FILE 里指向旧模块的 `from X import 名字`，已搬的名字改成指向新家，没搬的留在原句；
             `from 包 import 旧模块` 的模块式引用只在该文件用到的属性全搬了、没有改名时才改。
             没改的原因逐条打印，由人看。
  其他表里已搬的名字也认(已搬批次的表放在同一目录，默认读目录里全部 *.json)。
只改 --root 下的文件。搬完即撤(与 compare_moved.py 一起)。
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.gen1_move.compare_moved import Move, TableError, load_table

TABLES_DIR = Path("scripts/gen1_move/tables")


class ApplyError(RuntimeError):
    """表和源码对不上，需要人看。"""


Home = tuple[tuple[str, ...], str]  # (autoslice 之下的点分路径, 新名字)


def homes_of(moves: Iterable[Move]) -> dict[tuple[str, str], Home]:
    out: dict[tuple[str, str], Home] = {}
    for m in moves:
        parts = tuple(m.new_file[len("src/autoslice/"):-len(".py")].split("/"))
        out[(m.old_module, m.old_name)] = (parts, m.new_name)
    return out


def load_all(tables_dir: Path, root: Path) -> list[Move]:
    moves: list[Move] = []
    for path in sorted((root / tables_dir).glob("*.json")):
        moves.extend(load_table(path))
    return moves


# --- 源码定位 ----------------------------------------------------------------------------------------


def _defined_names(node: ast.stmt) -> set[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    out: set[str] = set()
    if isinstance(node, (ast.Try, ast.If, ast.With)):
        # 模块顶层的 try/if/with(如 `try: from x import y as _y / except: _y = None`): 整条语句一起搬，名字取里面定义的全部
        inner: list[ast.stmt] = [*node.body, *getattr(node, "orelse", []), *getattr(node, "finalbody", [])]
        for h in getattr(node, "handlers", []):
            inner.extend(h.body)
        for child in inner:
            out |= _defined_names(child)
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                out |= {_bound(a) for a in child.names}
        return out

    def targets(t: ast.expr) -> None:
        if isinstance(t, ast.Name):
            out.add(t.id)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                targets(e)

    if isinstance(node, ast.Assign):
        for t in node.targets:
            targets(t)
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets(node.target)
    return out


def _span(node: ast.stmt, lines: Sequence[str]) -> tuple[int, int]:
    """语句占的行(0 起，左闭右开)：含装饰器，以及紧贴在上面的注释行。"""
    first = min([node.lineno, *[d.lineno for d in getattr(node, "decorator_list", [])]])
    start = first - 1
    while start > 0 and lines[start - 1].lstrip().startswith("#"):
        start -= 1
    return start, node.end_lineno  # type: ignore[return-value]


def _bound(alias: ast.alias) -> str:
    return alias.asname or alias.name.split(".")[0]


def _used_names(nodes: Iterable[ast.AST]) -> set[str]:
    used: set[str] = set()
    for root in nodes:
        for x in ast.walk(root):
            if isinstance(x, ast.Name):
                used.add(x.id)
            elif isinstance(x, ast.arg) and x.annotation is not None:
                pass
            if isinstance(x, ast.Constant) and isinstance(x.value, str) and re.fullmatch(r"[A-Za-z_][\w.\[\], |]*", x.value):
                used.update(re.findall(r"[A-Za-z_]\w*", x.value))  # 带引号的注解
    return used


def _resolve(node: ast.ImportFrom, package: Sequence[str]) -> list[str] | None:
    """from 语句指向 autoslice 之下的哪里(点分路径分量)；指向别处返回 None。package = 文件所在包相对 autoslice。"""
    mod = node.module.split(".") if node.module else []
    if node.level:
        up = node.level - 1
        if up > len(package):
            return None
        return [*package[: len(package) - up], *mod]
    if mod[:1] == ["autoslice"]:
        return mod[1:]
    if mod[:2] == ["src", "autoslice"]:
        return mod[2:]
    return None


def _prefix_style(node: ast.ImportFrom) -> str:
    """原句的写法: 'rel' 相对，'src' 是 src.autoslice，'bare' 是 autoslice。"""
    if node.level:
        return "rel"
    return "src" if (node.module or "").startswith("src.") else "bare"


def _module_text(style: str, level: int, own_pkg: Sequence[str], target: Sequence[str]) -> str:
    """把指向 autoslice 之下 target 的 import 写成 style 对应的模块文本。own_pkg 是文件所在包。"""
    if style == "rel":
        common = 0
        while common < min(len(own_pkg), len(target) - 1) and own_pkg[common] == target[common]:
            common += 1
        up = len(own_pkg) - common
        return "." * (up + 1) + ".".join(target[common:])
    return ("src." if style == "src" else "") + "autoslice" + ("." + ".".join(target) if target else "")


def _render(module: str, names: Sequence[tuple[str, str | None]], trailing: str = "", indent: str = "") -> str:
    parts = [n if a is None or a == n else f"{n} as {a}" for n, a in names]
    one = f"{indent}from {module} import {', '.join(parts)}"
    if len(one) <= 100:
        return one + trailing
    inner = "".join(f"{indent}    {p},\n" for p in parts)
    return f"{indent}from {module} import ({trailing}\n{inner}{indent})"  # 多行时注释(如 noqa)放在第一行


def _trailing_comment(lines: Sequence[str], node: ast.stmt) -> str:
    tail = lines[node.end_lineno - 1][node.end_col_offset :].rstrip("\n")  # type: ignore[operator, index]
    if tail.strip().startswith("#"):
        return tail
    first = lines[node.lineno - 1].rstrip("\n")  # 多行 import 的注释常写在第一行的 ( 后面
    if first.rstrip().endswith("(") or "(" not in first:
        return ""
    after = first.split("(", 1)[1]
    return "  " + after.strip() if after.strip().startswith("#") else ""


def _rename_spans(nodes: Iterable[ast.AST], ident: Mapping[str, str]) -> list[tuple[int, int, int, str]]:
    """(行, 起列, 止列, 新名): 要改名的标识符位置(含定义处的 def/class 名)。列是字节偏移。"""
    spans = []
    for root in nodes:
        for x in ast.walk(root):
            if isinstance(x, ast.Name) and x.id in ident:
                spans.append((x.lineno, x.col_offset, x.end_col_offset, ident[x.id]))
            elif isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and x.name in ident:
                spans.append((x.lineno, -1, -1, x.name))  # 定义行上的名字，下面按文本找
    return spans


def _parents_spans(stmts: Iterable[ast.stmt], delta: Mapping[str, int]) -> list[tuple[int, int, int, str]]:
    """表里登记了 parents_delta 的定义: `__file__` 链上的 `.parents[N]` 的 N 加 delta(新家深一层目录)。"""
    spans = []
    for st in stmts:
        d = max((delta.get(n, 0) for n in _defined_names(st)), default=0)
        if not d:
            continue
        for x in ast.walk(st):
            if (isinstance(x, ast.Subscript) and isinstance(x.value, ast.Attribute) and x.value.attr == "parents"
                    and isinstance(x.slice, ast.Constant) and isinstance(x.slice.value, int) and not isinstance(x.slice.value, bool)
                    and any(isinstance(y, ast.Name) and y.id == "__file__" for y in ast.walk(x.value))):
                spans.append((x.slice.lineno, x.slice.col_offset, x.slice.end_col_offset, str(x.slice.value + d)))
    return spans


def _apply_edits(lines: list[str], edits: list[tuple[int, int, int, str]], ident: Mapping[str, str]) -> None:
    """lines 里按位置改标识符；同一行的编辑从右往左。"""
    by_line: dict[int, list[tuple[int, int, str]]] = defaultdict(list)
    for ln, a, b, new in edits:
        by_line[ln].append((a, b, new))
    for ln, items in by_line.items():
        raw = lines[ln - 1].encode("utf-8")
        for a, b, new in sorted(items, reverse=True):
            if a < 0:  # def/class 名
                text = raw.decode("utf-8")
                m = re.search(r"\b(def|class)\s+(%s)\b" % re.escape(new), text)
                if m:
                    text = text[: m.start(2)] + ident[new] + text[m.end(2) :]
                    raw = text.encode("utf-8")
                continue
            raw = raw[:a] + new.encode("utf-8") + raw[b:]
        lines[ln - 1] = raw.decode("utf-8")


# --- homes -------------------------------------------------------------------------------------------


def apply_homes(root: Path, table: Path, all_moves: Sequence[Move], table_label: str | None = None) -> dict[str, list[str]]:
    """搬一张表。返回 {新文件: 搬进去的名字}。"""
    mine = load_table(table)
    homes = homes_of(all_moves)
    label = table_label or table.stem
    report: dict[str, list[str]] = {}
    by_module: dict[str, list[Move]] = defaultdict(list)
    for m in mine:
        by_module[m.old_module].append(m)
    for mod, ms in sorted(by_module.items()):
        old_path = root / "src" / "autoslice" / f"{mod}.py"
        src = old_path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        lines = src.splitlines(keepends=True)
        wanted = {m.old_name: m for m in ms}
        found: dict[str, ast.stmt] = {}
        for node in tree.body:
            names = _defined_names(node)
            hit = names & wanted.keys()
            if hit:
                if not names <= wanted.keys():
                    raise ApplyError(f"{mod}: 一条语句同时定义了要搬的 {sorted(hit)} 和不搬的 {sorted(names - hit)}")
                for n in hit:
                    if n in found:
                        raise ApplyError(f"{mod}.{n} 在模块顶层定义了不止一次")
                    found[n] = node
        missing = sorted(set(wanted) - found.keys())
        if missing:
            raise ApplyError(f"{mod}: 这些名字不是模块顶层的函数/类/赋值，没法机械搬: {missing}")
        stmts = sorted({id(n): n for n in found.values()}.values(), key=lambda n: n.lineno)
        ident = {m.old_name: m.new_name for m in ms if m.new_name != m.old_name}
        new_lines = list(lines)
        package: list[str] = []  # 旧模块在 src/autoslice 顶层
        _apply_edits(new_lines, _rename_spans(stmts, ident), ident)
        _apply_edits(new_lines, _parents_spans(stmts, {m.old_name: m.parents_delta for m in ms if m.parents_delta}), {})
        nested_edits: list[tuple[int, int, str]] = []
        for st in stmts:
            for x in ast.walk(st):
                if isinstance(x, ast.ImportFrom):
                    target = _resolve(x, package)
                    if target is None or len(target) != 1:
                        continue
                    moved = [(a, homes.get((target[0], a.name))) for a in x.names]
                    if all(h is None for _, h in moved):
                        continue
                    new_mods = {h[0] for _, h in moved if h is not None}
                    if len(new_mods) != 1 or any(h is None for _, h in moved):
                        raise ApplyError(f"{mod}:{x.lineno}: 函数体里的 import 牵到不止一个新家或有没搬的名字，改了会改语法树: {ast.unparse(x)}")
                    (home,) = new_mods
                    if any(h is not None and h[1] != a.name and a.asname is None for a, h in moved):
                        raise ApplyError(f"{mod}:{x.lineno}: 函数体里 import 了被改名的名字，调用处要跟着改: {ast.unparse(x)}")
                    names = [(h[1] if h else a.name, a.asname) for a, h in moved]
                    own = _new_package_of(ms, homes, wanted, mod)
                    text = _render(_module_text(_prefix_style(x), x.level, own, home), names)
                    nested_edits.append((x.lineno, x.end_lineno or x.lineno, text))
        for first, last, text in sorted(nested_edits, reverse=True):
            indent = re.match(r"\s*", new_lines[first - 1]).group(0)  # type: ignore[union-attr]
            new_lines[first - 1 : last] = [indent + text.replace("\n", "\n" + indent) + "\n"]
        # --- 新文件(按新家文件分组)
        by_file: dict[str, list[ast.stmt]] = defaultdict(list)
        for st in stmts:
            names_here = _defined_names(st)
            files = {wanted[n].new_file for n in names_here}
            if len(files) != 1:
                raise ApplyError(f"{mod}: 同一条语句的名字分到了不同新文件: {sorted(names_here)}")
            by_file[files.pop()].append(st)
        # 记下每个语句改写后的行范围(行数可能因 nested_edits 变化: 只在原范围内改一条的情况下行数不变，多行 import 才变)
        if len(new_lines) != len(lines):
            raise ApplyError(f"{mod}: 函数体里的 import 改写改变了行数，请改成单行可容纳的写法后重试")
        top_imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        for new_file, sts in sorted(by_file.items()):
            own = tuple(new_file[len("src/autoslice/"):].split("/")[:-1])
            used = _used_names(sts)
            header: list[str] = []
            for imp in top_imports:
                keep = [a for a in imp.names if _bound(a) in used or (isinstance(imp, ast.ImportFrom) and imp.module == "__future__")]
                if not keep:
                    continue
                if isinstance(imp, ast.ImportFrom):
                    target = _resolve(imp, [])
                    if target is not None and len(target) == 1:
                        header.extend(_header_for_autoslice(imp, keep, target[0], homes, own, mod))
                        continue
                    if target is not None and not target:  # from autoslice import 模块
                        raise ApplyError(f"{mod}:{imp.lineno}: `from autoslice import 模块` 形式的 import 要人来改: {ast.unparse(imp)}")
                    text = _render(("." * imp.level) + (imp.module or ""), [(a.name, a.asname) for a in keep])
                    header.append(text)
                else:
                    header.append("import " + ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in keep))
            body = "\n\n\n".join("".join(new_lines[slice(*_span(st, lines))]).rstrip("\n") for st in sts)
            future = [h for h in header if h.startswith("from __future__")]
            rest = [h for h in header if not h.startswith("from __future__")]
            head = f'"""搬自旧模块 autoslice.{mod}：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/{label}.json)。"""\n\n'
            text = head + "\n".join([*future, *rest]) + "\n\n\n" + body + "\n"
            (root / new_file).parent.mkdir(parents=True, exist_ok=True)
            init = (root / new_file).parent / "__init__.py"
            if not init.exists():
                init.write_text("", encoding="utf-8")
            target_path = root / new_file
            if target_path.exists():
                raise ApplyError(f"{new_file} 已存在，不覆盖")
            target_path.write_text(text, encoding="utf-8")
            report[new_file] = sorted({n for st in sts for n in _defined_names(st)})
        _rewrite_old(old_path, src, tree, lines, stmts, by_file, wanted)
    return report


def _new_package_of(ms: Sequence[Move], homes: Mapping[tuple[str, str], Home], wanted: Mapping[str, Move], mod: str) -> tuple[str, ...]:
    files = {m.new_file for m in ms}
    (one,) = list(files)[:1]
    return tuple(one[len("src/autoslice/"):].split("/")[:-1])


def _header_for_autoslice(imp: ast.ImportFrom, keep: Sequence[ast.alias], old_mod: str, homes: Mapping[tuple[str, str], Home],
                          own_pkg: Sequence[str], this_mod: str) -> list[str]:
    """新文件里指向旧模块的 import：每个名字改指它的新家；不在表里的名字不能留在新家里引用旧模块(分层不许)，报错。"""
    groups: dict[tuple[str, ...], list[tuple[str, str | None]]] = {}
    for a in keep:
        home = homes.get((old_mod, a.name))
        if home is None:
            raise ApplyError(f"{this_mod}: 新家要 import {old_mod}.{a.name}，它不在任何搬迁表里(依赖没搬的名字)")
        if home[1] != a.name and a.asname is None:
            raise ApplyError(f"{this_mod}: import 了被改名的 {old_mod}.{a.name}，定义里的引用要跟着改")
        groups.setdefault(home[0], []).append((home[1], a.asname))
    style = _prefix_style(imp)
    return [_render(_module_text(style, imp.level, own_pkg, target), names) for target, names in groups.items()]


def _rewrite_old(old_path: Path, src: str, tree: ast.Module, lines: list[str], stmts: Sequence[ast.stmt],
                 by_file: Mapping[str, Sequence[ast.stmt]], wanted: Mapping[str, Move]) -> None:
    drop = set()
    for st in stmts:
        a, b = _span(st, lines)
        drop.update(range(a, b))
    kept_lines = [ln for i, ln in enumerate(lines) if i not in drop]
    # 转手行
    transfer: list[str] = []
    stems: set[str] = set()
    for new_file, sts in sorted(by_file.items()):
        stem = new_file[len("src/autoslice/"):-len(".py")].replace("/", ".")
        stems.add(stem)
        order = [n for st in sts for n in sorted(_defined_names(st))]
        parts = [f"{wanted[n].new_name} as {n}" for n in order]
        renamed = any(wanted[n].new_name != n for n in order)
        transfer.append(f"from .{stem} import {', '.join(parts)}" + ("  # noqa: F401  (renamed in the new home)" if renamed else ""))
    first_moved = min(st.lineno for st in stmts)
    anchors = [n.end_lineno for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and (n.end_lineno or 0) < first_moved]
    insert_after = max(anchors) if anchors else _after_docstring(tree)
    # insert_after 以原行号计；换算成删除后的位置
    shift = sum(1 for i in drop if i < insert_after)
    idx = insert_after - shift
    head = "".join(kept_lines[:idx]).rstrip("\n")
    tail = "".join(kept_lines[idx:]).lstrip("\n")
    gap = "\n\n" if re.match(r"(from|import)\s", tail) else "\n\n\n"
    new_text = head + "\n\n" + "\n".join(transfer) + ("\n" + gap + tail if tail.strip() else "\n")
    new_text = re.sub(r"\n{4,}", "\n\n\n", new_text)
    # 去掉只被搬走的定义用过、现在没人用的 import
    new_tree = ast.parse(new_text)
    moved_used = _used_names(stmts)
    still_used = _used_names([new_tree]) | _dunder_all(new_tree)
    out_lines = new_text.splitlines(keepends=True)
    edits: list[tuple[int, int, list[str]]] = []
    for imp in new_tree.body:
        if not isinstance(imp, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(imp, ast.ImportFrom) and (imp.module == "__future__" or (imp.level == 1 and imp.module in stems)):
            continue
        gone = [a for a in imp.names if _bound(a) in moved_used and _bound(a) not in still_used and not (a.asname and a.asname == a.name)]
        if not gone:
            continue
        keep = [a for a in imp.names if a not in gone]
        if keep:
            comment = _trailing_comment(out_lines, imp)
            if isinstance(imp, ast.ImportFrom):
                text = _render(("." * imp.level) + (imp.module or ""), [(a.name, a.asname) for a in keep], comment)
            else:
                text = "import " + ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in keep) + comment
            edits.append((imp.lineno, imp.end_lineno or imp.lineno, [text + "\n"]))
        else:
            edits.append((imp.lineno, imp.end_lineno or imp.lineno, []))
    for first, last, repl in sorted(edits, reverse=True):
        out_lines[first - 1 : last] = repl
    text = "".join(out_lines)
    for stem in stems:  # 删掉没人用的 import 后，转手行上面可能多出空行
        text = re.sub(rf"\n{{3,}}(from \.{re.escape(stem)} import)", r"\n\n\1", text)
    old_path.write_text(text, encoding="utf-8")


def _after_docstring(tree: ast.Module) -> int:
    last = 0
    for n in tree.body:
        if (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)) or (
            isinstance(n, ast.ImportFrom) and n.module == "__future__"
        ):
            last = n.end_lineno or last
        else:
            break
    return last


def _dunder_all(tree: ast.Module) -> set[str]:
    out: set[str] = set()
    for n in tree.body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets):
            out.update(x.value for x in ast.walk(n.value) if isinstance(x, ast.Constant) and isinstance(x.value, str))
    return out


# --- consumers ---------------------------------------------------------------------------------------


def apply_consumers(root: Path, table: Path, all_moves: Sequence[Move], files: Sequence[str]) -> list[str]:
    """改 files 里指向旧模块的 import。返回给人看的说明(没改的原因)。"""
    mine = {(m.old_module, m.old_name) for m in load_table(table)}
    homes = homes_of(all_moves)
    moved_modules = {mod for mod, _ in mine}
    notes: list[str] = []
    for rel in files:
        path = root / rel
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        lines = src.splitlines(keepends=True)
        pkg = _file_package(rel)
        edits: list[tuple[int, int, list[str]]] = []
        ident: dict[str, str] = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            target = _resolve(node, pkg)
            if target is None:
                continue
            style = _prefix_style(node)
            indent = re.match(r"\s*", lines[node.lineno - 1]).group(0)  # type: ignore[union-attr]
            comment = _trailing_comment(lines, node)
            if len(target) == 1 and target[0] in moved_modules:
                statements: list[str] = []
                stay: list[tuple[str, str | None]] = []
                groups: dict[tuple[str, ...], list[tuple[str, str | None]]] = {}
                for a in node.names:
                    home = homes.get((target[0], a.name)) if (target[0], a.name) in mine else None
                    if home is None:
                        stay.append((a.name, a.asname))
                        continue
                    new_name = home[1]
                    asname = a.asname
                    if new_name != a.name and a.asname is None:
                        ident[a.name] = new_name
                    groups.setdefault(home[0], []).append((new_name, asname))
                if not groups:
                    continue
                if stay:
                    statements.append(_render(_module_text(style, node.level, pkg, target), stay, comment, indent))
                for home_mod, names in groups.items():
                    statements.append(_render(_module_text(style, node.level, pkg, home_mod), names, comment, indent))
                edits.append((node.lineno, node.end_lineno or node.lineno, [s + "\n" for s in statements]))
            elif not target:  # from autoslice import 旧模块 [as x]
                keep: list[ast.alias] = []
                rewritten: dict[tuple[str, ...], list[tuple[str, str | None]]] = {}
                for a in node.names:
                    if a.name in moved_modules:
                        why = _module_form_problem(tree, a, mine, homes)
                        if why is None:
                            dest = {h[0] for (m, _), h in homes.items() if m == a.name and (m, _) in mine}
                            (parts,) = dest
                            rewritten.setdefault(parts[:-1], []).append((parts[-1], a.asname))
                            continue
                        notes.append(f"{rel}:{node.lineno}: `{ast.unparse(node)}` 没改 -- {why}")
                    keep.append(a)
                if not rewritten:
                    continue
                statements = []
                if keep:
                    statements.append(_render(_module_text(style, node.level, pkg, []), [(a.name, a.asname) for a in keep], comment, indent))
                for pkg_target, names in rewritten.items():
                    statements.append(_render(_module_text(style, node.level, pkg, list(pkg_target)), names, comment, indent))
                edits.append((node.lineno, node.end_lineno or node.lineno, [s + "\n" for s in statements]))
        if not edits:
            continue
        for first, last, repl in sorted(edits, reverse=True):
            lines[first - 1 : last] = repl
        text = "".join(lines)
        for old, new in ident.items():
            text = re.sub(rf"(?<![\w.]){re.escape(old)}\b", new, text)
        path.write_text(text, encoding="utf-8")
    return notes


def _file_package(rel: str) -> list[str]:
    parts = Path(rel).parts
    if parts[:2] == ("src", "autoslice"):
        return list(parts[2:-1])
    return []  # scripts/ 等不在 autoslice 包内: 它们只用绝对写法


def _module_form_problem(tree: ast.Module, alias: ast.alias, mine: set[tuple[str, str]], homes: Mapping[tuple[str, str], Home]) -> str | None:
    """`from autoslice import 旧模块` 能不能整体改指新家: 文件里用到的属性必须全搬了、不改名、新家在同一个文件。"""
    bound = alias.asname or alias.name
    attrs: set[str] = set()
    bare = False
    parents = {id(c): p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}
    for x in ast.walk(tree):
        if isinstance(x, ast.Name) and x.id == bound and not isinstance(parents.get(id(x)), ast.alias):
            parent = parents.get(id(x))
            if isinstance(parent, ast.Attribute) and parent.value is x:
                attrs.add(parent.attr)
            else:
                bare = True
    if bare:
        return "模块本身被当对象用(不是 模块.属性)"
    files = set()
    for a in attrs:
        if (alias.name, a) not in mine:
            return f"用到了没搬的属性 {a}"
        parts, new = homes[(alias.name, a)]
        if new != a:
            return f"属性 {a} 在新家改名为 {new}"
        files.add(parts)
    if len(files) > 1:
        return "用到的属性分在不同的新文件"
    dest = {h[0] for (m, _), h in homes.items() if m == alias.name and (m, _) in mine}
    if len(dest) != 1 or next(iter(dest))[-1] != alias.name:
        return "新家文件名和旧模块名不同或不止一个新家"
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("mode", choices=["homes", "consumers"])
    parser.add_argument("--table", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--tables-dir", type=Path, default=TABLES_DIR)
    parser.add_argument("files", nargs="*")
    args = parser.parse_intermixed_args(argv)
    try:
        all_moves = load_all(args.tables_dir, args.root)
        if args.mode == "homes":
            for new_file, names in apply_homes(args.root, args.table, all_moves).items():
                print(f"{new_file}: {len(names)} 个名字")
        else:
            for note in apply_consumers(args.root, args.table, all_moves, args.files):
                print(note)
    except (TableError, ApplyError) as exc:
        print(f"apply_moves: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
