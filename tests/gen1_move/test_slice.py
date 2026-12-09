"""scripts/gen1_move/slice.py：依赖图要收函数体里才 import 的旧模块(原件只收模块顶层，漏了它们)。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.gen1_move import structure

M_A = '''def entry():
    from .m_b import helper  # 只在函数体里 import

    return helper()


class Holder:
    def run(self):
        from autoslice.m_c import other

        return other()
'''
M_B = '''def helper():
    return 1
'''
M_C = '''def other():
    return 2
'''


@pytest.fixture
def tree(tmp_path: Path) -> tuple[Path, Path]:
    pkg = tmp_path / "src" / "autoslice"
    pkg.mkdir(parents=True)
    for name, text in {"m_a": M_A, "m_b": M_B, "m_c": M_C}.items():
        (pkg / f"{name}.py").write_text(text, encoding="utf-8")
    surface = tmp_path / "surface.json"
    names = {n: {"calls": [], "refs": [], "imported_at": []} for n in ("entry", "Holder")}
    surface.write_text(json.dumps({"from_new_packages": {"m_a": {"names": names}}, "from_entry_scripts": {}}), encoding="utf-8")
    return tmp_path, surface


def _closure(tree: tuple[Path, Path], *, deep: bool) -> set[tuple[str, str]]:
    g = structure.load_slice(*tree)
    g["OPTIONS"]["deep_imports"] = deep
    g["mods"].clear()  # 模块缓存里是上一种设置下解析的，清掉重来
    seen, _ = g["close"]({("m_a", "entry"), ("m_a", "Holder")})
    return seen


def test_function_and_class_body_imports_are_followed(tree):
    seen = _closure(tree, deep=True)
    assert ("m_b", "helper") in seen and ("m_c", "other") in seen


def test_top_level_only_measure_misses_them(tree):
    """改坏即红: 关掉 deep_imports(即原件行为)，函数体里的依赖就漏了。"""
    seen = _closure(tree, deep=False)
    assert ("m_b", "helper") not in seen and ("m_c", "other") not in seen
