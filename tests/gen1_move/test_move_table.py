"""scripts/gen1_move/move_table.py：按归包表生成一批的搬迁表草稿，标出要改公开名的下划线名字。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.gen1_move import compare_moved, move_table, structure
from scripts.gen1_move.hermetic import git_env

ASSIGN = {
    "base": "m_a m_b",
    "profile": "m_c",
    "KNOT_x": "m_knot",
}

M_A = '''import os

def _secret():
    return 1


def _local():
    return 2


def _clash():
    return 3


def clash():
    return 4


def _outside():
    return 5


def uses_local():
    return _local()


def where():
    return os.path.dirname(__file__)


def unused_by_anyone():
    return 0
'''
M_B = '''from .m_a import uses_local

def entry():
    return uses_local()
'''
M_C = '''from .m_a import _secret, _clash
from .m_b import entry

def prof():
    return _secret() + _clash() + entry()
'''
M_KNOT = '''def heavy():
    return 1
def small():
    return 2
'''


def _surface(path: Path) -> Path:
    def names(*items: str, site: str = "") -> dict[str, dict[str, list[str]]]:
        return {n: {"calls": [site] if site else [], "refs": [], "imported_at": []} for n in items}

    data = {
        "from_new_packages": {
            "m_c": {"names": names("prof", site="src/autoslice/manual_lane/x.py:3")},
            "m_a": {"names": names("_outside", "where", site="src/autoslice/manual_lane/y.py:9")},
        },
        "from_entry_scripts": {},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def tree(tmp_path: Path) -> tuple[Path, Path]:
    pkg = tmp_path / "src" / "autoslice"
    pkg.mkdir(parents=True)
    for name, text in {"m_a": M_A, "m_b": M_B, "m_c": M_C, "m_knot": M_KNOT}.items():
        (pkg / f"{name}.py").write_text(text, encoding="utf-8")
    return tmp_path, _surface(tmp_path / "surface.json")


def _rows(table: dict) -> dict[tuple[str, str], dict]:
    return {(r["old_module"], r["old_name"]): r for r in table["moves"]}


def test_batch_lists_only_the_selected_package_with_definitions(tree):
    root, surface = tree
    rows = _rows(move_table.build_table(root, surface, ["base"], ASSIGN))
    assert {k[0] for k in rows} == {"m_a", "m_b"}  # m_c 属于 profile，m_knot 是结
    assert ("m_a", "uses_local") in rows and ("m_a", "_local") in rows  # 闭包里顺着追到的也在
    assert ("m_a", "unused_by_anyone") not in rows  # 没人用的名字不搬
    assert ("m_b", "uses_local") not in rows  # m_b 里只是转手 import 的名字没有定义，不进表
    first = rows[("m_a", "_local")]
    assert first["new_file"] == "src/autoslice/base/m_a.py" and first["new_name"] == "_local" and first["kind"] == "function"


def test_private_names_used_by_another_package_or_existing_code_are_marked(tree):
    root, surface = tree
    rows = _rows(move_table.build_table(root, surface, ["base"], ASSIGN))
    secret = rows[("m_a", "_secret")]  # profile 里的 m_c 用它
    assert secret["rename_required"] is True and secret["new_name"] == "secret"
    outside = rows[("m_a", "_outside")]  # 现有包(manual_lane)直接用它
    assert outside["rename_required"] is True and outside["new_name"] == "outside"
    local = rows[("m_a", "_local")]  # 只在本包内被用
    assert "rename_required" not in local and local["new_name"] == "_local"


def test_name_clash_leaves_the_choice_to_the_executor(tree):
    root, surface = tree
    clash = _rows(move_table.build_table(root, surface, ["base"], ASSIGN))[("m_a", "_clash")]
    assert clash["rename_required"] is True and clash["new_name"] == "_clash"  # 不替人选，compare 会报 not-public
    assert any("clashes" in w for w in clash["warn"])


def test_file_dependent_definitions_are_warned(tree):
    root, surface = tree
    where = _rows(move_table.build_table(root, surface, ["base"], ASSIGN))[("m_a", "where")]
    assert where["warn"] == ["uses __file__"]


def test_knot_packages_and_unknown_packages_are_refused(tree):
    root, surface = tree
    with pytest.raises(ValueError):
        move_table.build_table(root, surface, ["KNOT_x"], ASSIGN)
    with pytest.raises(ValueError):
        move_table.build_table(root, surface, ["nonesuch"], ASSIGN)


def test_table_round_trips_into_compare_moved(tree, tmp_path):
    root, surface = tree
    out = tmp_path / "t.json"
    out.write_text(json.dumps(move_table.build_table(root, surface, ["base", "profile"], ASSIGN)), encoding="utf-8")
    moves = compare_moved.load_table(out)
    compare_moved.check_moves(moves)
    assert {m.old_module for m in moves} == {"m_a", "m_b", "m_c"}
    assert all(m.new_file.endswith(".py") for m in moves)


def test_real_assignment_has_no_overlap_and_matches_the_eleven_packages():
    packages = [p for p in structure.ASSIGNMENT if not p.startswith("KNOT_")]
    assert len(packages) == 11
    modules = [m for ms in structure.ASSIGNMENT.values() for m in ms.split()]
    assert len(modules) == len(set(modules))  # 一个模块只归一个包
    from tests.test_import_layers import PACKAGE_LAYERS
    assert sorted(packages) == sorted(PACKAGE_LAYERS)  # 归包表和层号表的包名一致


def _git_tagged(root):
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "src"], ["commit", "-q", "-m", "x"], ["tag", "archive/test"]):
        subprocess.run([*git, *args], check=True, env=git_env(isolate_config=True))


def test_outer_git_dir_cannot_redirect_the_archive_export(tmp_path, tree, monkeypatch):
    root, _ = tree
    _git_tagged(root)
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True, env=git_env(isolate_config=True))
    monkeypatch.setenv("GIT_DIR", str(other))
    exported = move_table.export_archive(root, "archive/test", tmp_path / "exp")  # 读到 other 就找不到标签、抛 RuntimeError
    assert (exported / "src/autoslice/m_a.py").is_file()


def test_archive_ref_without_repo_is_an_argument_error(tree):
    root, surface = tree
    assert move_table.main(["--surface", str(surface), "--package", "base"]) == 2  # 不再默认取 cwd 当仓库


def test_archive_export_and_cli(tmp_path, tree):
    root, surface = tree
    _git_tagged(root)
    out = tmp_path / "out" / "t.json"
    # CLI 用真实归包表；这里的夹具模块不在表里，所以只验证导出和参数错误的退出码
    exported = move_table.export_archive(root, "archive/test", tmp_path / "exp")
    assert sorted(p.name for p in (exported / "src/autoslice").glob("*.py")) == ["m_a.py", "m_b.py", "m_c.py", "m_knot.py"]
    assert move_table.main(["--surface", str(surface), "--package", "KNOT_title_repair", "--root", str(root)]) == 2
    assert move_table.main(["--surface", str(surface), "--package", "base", "--root", str(root), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["schema"] == "gen1-move-table.v1"


# --- d4-batch4: 依赖没搬/没归包/现有包的名字，本批也不搬；额外种子 ------------------------------------------


def test_names_that_depend_on_an_unmoved_name_stay_behind_too(tree):
    root, surface = tree
    table = move_table.build_table(
        root, surface, ["base", "profile"], ASSIGN, not_moved=frozenset({("m_a", "_local")}), batch_scope=True,
    )
    rows = _rows(table)
    assert ("m_a", "_local") not in rows and ("m_a", "uses_local") not in rows  # uses_local 用 _local
    assert ("m_b", "entry") not in rows and ("m_c", "prof") not in rows  # 连锁: entry 用 uses_local，prof 用 entry
    assert ("m_a", "_secret") in rows  # 与 _local 无关的名字照搬
    assert table["_summary"]["dependents_left_behind"] == ["m_a.uses_local", "m_b.entry", "m_c.prof"]


def test_names_that_depend_on_a_module_without_a_package_stay_behind(tree):
    root, surface = tree
    only_a = {"base": "m_a m_b"}  # m_c 没归包: prof 依赖它的话不搬；这里 m_c 里的 prof 本身没归包所以不在范围
    table = move_table.build_table(root, surface, ["base"], {**only_a, "KNOT_x": "m_knot"}, batch_scope=True)
    assert ("m_c", "prof") not in _rows(table)
    (pkg := root / "src" / "autoslice" / "m_d.py").write_text("def leaf():\n    return 1\n", encoding="utf-8")
    (root / "src" / "autoslice" / "m_a.py").write_text(
        (root / "src" / "autoslice" / "m_a.py").read_text(encoding="utf-8") + "\nfrom .m_d import leaf\n\ndef over_d():\n    return leaf()\n",
        encoding="utf-8")
    assert pkg.is_file()
    data = json.loads(surface.read_text(encoding="utf-8"))
    data["from_new_packages"]["m_a"]["names"]["over_d"] = {"calls": ["src/autoslice/manual_lane/z.py:1"], "refs": [], "imported_at": []}
    surface.write_text(json.dumps(data), encoding="utf-8")
    rows = _rows(move_table.build_table(root, surface, ["base"], {**only_a, "KNOT_x": "m_knot"}, batch_scope=True))
    assert ("m_a", "over_d") not in rows  # m_d 没归包


def test_a_definition_that_imports_an_existing_package_stays_behind(tree):
    root, surface = tree
    path = root / "src" / "autoslice" / "m_a.py"
    path.write_text(path.read_text(encoding="utf-8") + "\n\ndef reaches_up():\n    from src.autoslice.manual_lane.x import y\n    return y\n", encoding="utf-8")
    data = json.loads(surface.read_text(encoding="utf-8"))
    data["from_new_packages"]["m_a"]["names"]["reaches_up"] = {"calls": ["src/autoslice/manual_lane/z.py:1"], "refs": [], "imported_at": []}
    surface.write_text(json.dumps(data), encoding="utf-8")
    table = move_table.build_table(root, surface, ["base"], ASSIGN, batch_scope=True)
    assert ("m_a", "reaches_up") not in _rows(table)
    assert "m_a.reaches_up" in table["_summary"]["dependents_left_behind"]


def test_extra_seeds_are_traced_even_when_no_new_code_names_them(tree):
    root, surface = tree
    plain = _rows(move_table.build_table(root, surface, ["base"], ASSIGN, batch_scope=True))
    assert ("m_a", "unused_by_anyone") not in plain
    rows = _rows(move_table.build_table(
        root, surface, ["base"], ASSIGN, batch_scope=True, extra_seeds=frozenset({("m_a", "unused_by_anyone")}),
    ))
    assert ("m_a", "unused_by_anyone") in rows


def test_a_definition_that_imports_a_script_stays_behind(tree):
    root, surface = tree
    path = root / "src" / "autoslice" / "m_a.py"
    path.write_text(path.read_text(encoding="utf-8") + "\n\ndef reads_script():\n    from scripts.glossary import load\n    return load()\n\n\ndef uses_it():\n    return reads_script()\n", encoding="utf-8")
    data = json.loads(surface.read_text(encoding="utf-8"))
    data["from_new_packages"]["m_a"]["names"]["uses_it"] = {"calls": ["src/autoslice/manual_lane/z.py:1"], "refs": [], "imported_at": []}
    surface.write_text(json.dumps(data), encoding="utf-8")
    table = move_table.build_table(root, surface, ["base"], ASSIGN, batch_scope=True)
    assert ("m_a", "reads_script") not in _rows(table) and ("m_a", "uses_it") not in _rows(table)  # 连锁
    assert {"m_a.reads_script", "m_a.uses_it"} <= set(table["_summary"]["dependents_left_behind"])
