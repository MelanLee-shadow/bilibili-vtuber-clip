"""分层测试：新结构的 11 个包只许引用更低层(新结构文件第二节「引用规则」)。

规则:
  1. 只许引用层数更小的包；第 0 层不引用任何 autoslice 代码(自己包内除外)。
  2. 同层之间默认不许互相引用；例外只有 SAME_LAYER_EXCEPTIONS 里登记的，每条带原因，且必须无环。
  3. 第 0 到 3 层不许引用现有的包(manual_lane 等)，也不许引用旧模块(src/autoslice/ 顶层的 .py)。

层号表和例外表只在本文件写一处(scripts/gen1_move/assign.py 也读这里)。包还不存在时对该包显式通过：
check_import_layers() 返回的 Report.absent 会列出不存在的包，测试逐个核对而不是静默跳过。
只读源码文本，不 import 任何被检查的代码。
"""
from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 包 -> 层号。改动这张表等于改新结构(第七节：只有 Fable 能定)。
PACKAGE_LAYERS: Mapping[str, int] = {
    "base": 0,
    "profile": 1,
    "net": 1,
    "models": 2,
    "text": 2,
    "knowledge": 2,
    "selection": 3,
    "subtitles": 3,
    "title_cover": 3,
    "publication": 3,
    "crawl": 3,
}

# (引用方, 被引用方) -> 原因。只许同层；加一条要写原因，整张表必须无环。
SAME_LAYER_EXCEPTIONS: Mapping[tuple[str, str], str] = {
    ("selection", "subtitles"): "选片候选里带字幕条目的类型",
    ("selection", "publication"): "选片判断重要内容时读标签规则",
}

MAX_RULE_LAYER = 3  # 第 0 到 3 层受「不许引用现有包和旧模块」约束


@dataclass(frozen=True)
class Violation:
    kind: str
    file: str
    line: int
    detail: str

    def __str__(self) -> str:
        return f"[{self.kind}] {self.file}:{self.line} {self.detail}"


@dataclass
class Report:
    violations: list[Violation] = field(default_factory=list)
    present: list[str] = field(default_factory=list)
    absent: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Import:
    line: int
    target: str  # 去掉 autoslice 前缀后的点分路径，如 "profile.channel"；"" 表示 autoslice 本身


_DOTTED = re.compile(r"^(?:src\.)?autoslice(?:\.([A-Za-z0-9_.]+))?$")


def _absolute(module: str) -> str | None:
    """absolute 模块名 -> autoslice 之下的点分路径；不是 autoslice 的返回 None。"""
    found = _DOTTED.match(module)
    if not found:
        return None
    return found.group(1) or ""


def _file_package(path: Path, autoslice_root: Path) -> list[str]:
    """文件所在包相对 autoslice 的路径分量，如 profile/channel.py -> ["profile"]。"""
    return list(path.relative_to(autoslice_root).parent.parts)


def _imports_of(tree: ast.AST, package: list[str]) -> list[_Import]:
    """文件里每一处引用(任意嵌套深度，含字面量 import_module/__import__)指向 autoslice 的哪里。"""
    out: list[_Import] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _absolute(alias.name)
                if target is not None:
                    out.append(_Import(node.lineno, target))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                # 相对引用：level 1 = 当前包，每多一级上一层；越过 autoslice 之上的不是我们的代码
                up = node.level - 1
                if up > len(package):
                    continue
                base = package[: len(package) - up]
                target = ".".join([*base, *( [node.module] if node.module else [])])
            else:
                resolved = _absolute(node.module or "")
                if resolved is None:
                    continue
                target = resolved
            if target == "" or node.module is None:
                # from autoslice import x / from . import x：x 可能是包或模块，逐个名字看
                for alias in node.names:
                    out.append(_Import(node.lineno, ".".join(p for p in (target, alias.name) if p)))
            else:
                out.append(_Import(node.lineno, target))
        elif isinstance(node, ast.Call):
            callee = node.func
            name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
            if name in {"import_module", "__import__"} and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    target = _absolute(first.value)
                    if target is not None:
                        out.append(_Import(node.lineno, target))
    return out


def _exception_cycle(exceptions: Mapping[tuple[str, str], str]) -> list[str] | None:
    graph: dict[str, list[str]] = {}
    for src, dst in exceptions:
        graph.setdefault(src, []).append(dst)
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if state.get(nxt) == 1:
                return [*stack[stack.index(nxt):], nxt]
            if state.get(nxt) is None:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for start in list(graph):
        if state.get(start) is None:
            found = visit(start)
            if found:
                return found
    return None


def _table_violations(
    layers: Mapping[str, int], exceptions: Mapping[tuple[str, str], str]
) -> list[Violation]:
    out: list[Violation] = []
    for (src, dst), reason in exceptions.items():
        label = f"{src} -> {dst}"
        if src not in layers or dst not in layers:
            out.append(Violation("exception-table", "SAME_LAYER_EXCEPTIONS", 0, f"{label}: 包不在层号表里"))
        elif layers[src] != layers[dst]:
            out.append(Violation("exception-table", "SAME_LAYER_EXCEPTIONS", 0, f"{label}: 不是同层"))
        if not reason.strip():
            out.append(Violation("exception-table", "SAME_LAYER_EXCEPTIONS", 0, f"{label}: 没写原因"))
    cycle = _exception_cycle(exceptions)
    if cycle:
        out.append(Violation("exception-cycle", "SAME_LAYER_EXCEPTIONS", 0, " -> ".join(cycle)))
    return out


def check_import_layers(
    autoslice_root: Path,
    layers: Mapping[str, int] = PACKAGE_LAYERS,
    exceptions: Mapping[tuple[str, str], str] = SAME_LAYER_EXCEPTIONS,
) -> Report:
    """扫 autoslice_root(= src/autoslice) 下各新包的全部 .py，返回违规和包的存在情况。"""
    report = Report()
    report.violations.extend(_table_violations(layers, exceptions))
    old_modules = {p.stem for p in autoslice_root.glob("*.py") if p.stem != "__init__"}
    other_packages = {
        p.name for p in autoslice_root.iterdir()
        if p.is_dir() and p.name != "__pycache__" and p.name not in layers
    }
    for name in layers:
        (report.present if (autoslice_root / name).is_dir() else report.absent).append(name)
    for name in report.present:
        for path in sorted((autoslice_root / name).rglob("*.py")):
            rel = path.relative_to(autoslice_root.parent.parent).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for imp in _imports_of(tree, _file_package(path, autoslice_root)):
                report.violations.extend(
                    _judge(name, rel, imp, layers, exceptions, old_modules, other_packages)
                )
    return report


def _judge(
    owner: str,
    rel: str,
    imp: _Import,
    layers: Mapping[str, int],
    exceptions: Mapping[tuple[str, str], str],
    old_modules: set[str],
    other_packages: set[str],
) -> list[Violation]:
    top = imp.target.split(".")[0] if imp.target else ""
    here = layers[owner]

    def bad(kind: str, detail: str) -> list[Violation]:
        return [Violation(kind, rel, imp.line, detail)]

    if top == owner:
        return []
    if top in layers:
        there = layers[top]
        if there < here:
            return []
        if there > here:
            return bad("upward", f"{owner}(层{here}) 引用了更高层的 {top}(层{there})")
        if (owner, top) in exceptions:
            return []
        return bad("same-layer", f"{owner} -> {top} 同层且未在 SAME_LAYER_EXCEPTIONS 登记")
    if here > MAX_RULE_LAYER:
        return []
    if here == 0:
        return bad("layer0-autoslice", f"第 0 层 {owner} 引用了 autoslice 代码 {imp.target or 'autoslice'}")
    if top in other_packages:
        return bad("existing-package", f"{owner}(层{here}) 引用了现有包 {top}")
    if top in old_modules:
        return bad("old-module", f"{owner}(层{here}) 引用了旧模块 {top}")
    return bad("unknown-target", f"{owner}(层{here}) 引用了无法归类的 autoslice 目标 {imp.target or 'autoslice'}")


# --- 真实代码 ----------------------------------------------------------------------------------------


def test_layer_tables_are_consistent():
    assert len(PACKAGE_LAYERS) == 11 and PACKAGE_LAYERS["base"] == 0
    assert len(SAME_LAYER_EXCEPTIONS) == 2
    assert not _table_violations(PACKAGE_LAYERS, SAME_LAYER_EXCEPTIONS)


def test_real_tree_respects_the_layers():
    report = check_import_layers(ROOT / "src" / "autoslice")
    assert sorted(report.present + report.absent) == sorted(PACKAGE_LAYERS), "每个包要么存在要么明确缺席"
    assert not report.violations, "分层被破坏:\n  " + "\n  ".join(map(str, report.violations))


# --- 检查本身：夹具包，改坏即红 -----------------------------------------------------------------------


def _tree(tmp_path: Path, files: Mapping[str, str]) -> Path:
    root = tmp_path / "src" / "autoslice"
    root.mkdir(parents=True)
    (root / "__init__.py").write_text("", encoding="utf-8")
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _kinds(report: Report) -> list[str]:
    return sorted(v.kind for v in report.violations)


def test_absent_packages_pass_explicitly(tmp_path):
    report = check_import_layers(_tree(tmp_path, {}))
    assert not report.violations
    assert report.present == []
    assert sorted(report.absent) == sorted(PACKAGE_LAYERS)


def test_clean_fixture_passes(tmp_path):
    root = _tree(tmp_path, {
        "base/__init__.py": "",
        "base/types.py": "from .other import X\nfrom autoslice.base.other import Y\n",
        "profile/__init__.py": "",
        "profile/channel.py": "from ..base.types import T\nfrom autoslice.base import types\nimport json\n",
        "selection/__init__.py": "",
        "selection/pick.py": (
            "from ..profile.channel import C\n"
            "from ..subtitles.cues import Cue\n"
            "from src.autoslice.publication.tags import Tag\n"
        ),
        "subtitles/__init__.py": "",
        "subtitles/cues.py": "from ..text import x\n",
        "publication/__init__.py": "",
        "publication/tags.py": "from ..models.llm import m\n",
        "text/__init__.py": "",
        "models/__init__.py": "",
        "models/llm.py": "from ..base.types import T\n",
    })
    report = check_import_layers(root)
    assert not report.violations, [str(v) for v in report.violations]
    assert "selection" in report.present and "crawl" in report.absent


def test_upper_layer_imported_by_lower_is_red(tmp_path):
    root = _tree(tmp_path, {
        "profile/a.py": "from ..models.llm import M\n",  # 层1 引用 层2
        "base/b.py": "from ..profile.a import A\n",  # 层0 引用 层1
    })
    assert _kinds(check_import_layers(root)) == ["upward", "upward"]


def test_unregistered_same_layer_edge_is_red(tmp_path):
    root = _tree(tmp_path, {
        "net/a.py": "from ..profile.x import P\nfrom ..models.m import M\n",  # 同层未登记 + 引用更高层
        "crawl/c.py": "from ..selection.s import S\n",  # 同层未登记
        "selection/s.py": "from ..crawl.c import C\n",  # 同层未登记(反向)
    })
    report = check_import_layers(root)
    assert _kinds(report) == ["same-layer"] * 3 + ["upward"], [str(v) for v in report.violations]


def test_registered_exception_is_one_way(tmp_path):
    root = _tree(tmp_path, {
        "selection/s.py": "from ..subtitles.x import X\n",
        "subtitles/x.py": "from ..selection.s import S\n",  # 反方向没登记
    })
    kinds = _kinds(check_import_layers(root))
    assert kinds == ["same-layer"]


def test_exception_table_cycle_is_red(tmp_path):
    cyclic = {
        ("selection", "subtitles"): "原因甲",
        ("subtitles", "selection"): "原因乙",
    }
    report = check_import_layers(_tree(tmp_path, {}), exceptions=cyclic)
    assert _kinds(report) == ["exception-cycle"]
    cyclic3 = {("selection", "subtitles"): "a", ("subtitles", "publication"): "b", ("publication", "selection"): "c"}
    assert _kinds(check_import_layers(_tree(tmp_path / "x", {}), exceptions=cyclic3)) == ["exception-cycle"]


def test_bad_exception_entries_are_red(tmp_path):
    root = _tree(tmp_path, {})
    cross = {("selection", "profile"): "跨层"}
    assert _kinds(check_import_layers(root, exceptions=cross)) == ["exception-table"]
    no_reason = {("selection", "subtitles"): "  "}
    assert _kinds(check_import_layers(root, exceptions=no_reason)) == ["exception-table"]
    unknown = {("selection", "nonesuch"): "x"}
    assert _kinds(check_import_layers(root, exceptions=unknown)) == ["exception-table"]


def test_old_module_reference_is_red_in_every_spelling(tmp_path):
    root = _tree(tmp_path, {
        "channel_profile.py": "X = 1\n",  # 旧模块
        "profile/a.py": "from ..channel_profile import X\n",
        "net/b.py": "from autoslice.channel_profile import X\n",
        "models/c.py": "from src.autoslice import channel_profile\n",
        "text/d.py": "import autoslice.channel_profile\n",
        "knowledge/e.py": "def f():\n    from .. import channel_profile\n",
        "crawl/f.py": "import importlib\nimportlib.import_module('autoslice.channel_profile')\n",
    })
    report = check_import_layers(root)
    assert _kinds(report) == ["old-module"] * 6, [str(v) for v in report.violations]


def test_existing_package_reference_is_red_but_layer4_is_free(tmp_path):
    root = _tree(tmp_path, {
        "manual_lane/__init__.py": "",
        "models/a.py": "from ..manual_lane import x\n",
        "manual_lane/uses.py": "from ..models.a import y\nfrom ..channel_profile import z\n",
        "channel_profile.py": "",
    })
    report = check_import_layers(root)
    assert _kinds(report) == ["existing-package"]  # 现有包可以引用新包和旧模块，不被本测试管


def test_layer0_may_not_touch_any_autoslice_code(tmp_path):
    root = _tree(tmp_path, {
        "base/__init__.py": "",
        "base/a.py": "from .b import X\nfrom ..unknown_thing import Y\n",
        "base/b.py": "X = 1\n",
    })
    assert _kinds(check_import_layers(root)) == ["layer0-autoslice"]


def test_unknown_autoslice_target_is_red(tmp_path):
    root = _tree(tmp_path, {"profile/a.py": "from ..not_anywhere import Y\n"})
    assert _kinds(check_import_layers(root)) == ["unknown-target"]


def test_third_party_and_stdlib_imports_are_ignored(tmp_path):
    root = _tree(tmp_path, {"base/a.py": "import json\nfrom pathlib import Path\nimport numpy\nfrom a.autoslice import x\n"})
    assert not check_import_layers(root).violations
