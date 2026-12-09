"""scripts/gen1_move/apply_moves.py：按搬迁表建新家、旧模块留转手、改新流水线的 import；搬完必须过 compare_moved。"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from scripts.gen1_move import apply_moves, compare_moved

OLD_A = '''"""old a"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .old_b import helper

_RX = re.compile(r"x+")

# keeps its comment
def _private(text):
    return _RX.sub("", text)


def public(text):
    """doc"""
    from src.autoslice.old_b import helper as inner
    return _private(text) + helper() + inner()


def stays(path):
    return os.path.join(path, "x")


def reads_here():
    return Path(__file__).resolve().parents[1]


try:  # an optional dependency: the whole statement moves together
    from fnmatch import fnmatch as _fn
except ImportError:
    _fn = None
'''
OLD_B = '''def helper():
    return "h"


def other():
    return 1
'''
CONSUMER = '''from src.autoslice.old_a import _private, public, stays  # noqa: E402
from src.autoslice import old_b
from ..old_a import stays as s2

value = old_b.helper()
'''
TABLE_B = {"schema": "gen1-move-table.v1", "moves": [
    {"old_module": "old_b", "old_name": "helper", "new_file": "src/autoslice/base/old_b.py", "new_name": "helper"},
]}
TABLE_A = {"schema": "gen1-move-table.v1", "moves": [
    {"old_module": "old_a", "old_name": "_RX", "new_file": "src/autoslice/text/old_a.py", "new_name": "_RX"},
    {"old_module": "old_a", "old_name": "_private", "new_file": "src/autoslice/text/old_a.py", "new_name": "private",
     "rename_required": True},
    {"old_module": "old_a", "old_name": "public", "new_file": "src/autoslice/text/old_a.py", "new_name": "public"},
    {"old_module": "old_a", "old_name": "reads_here", "new_file": "src/autoslice/text/old_a.py", "new_name": "reads_here",
     "parents_delta": 1},
    {"old_module": "old_a", "old_name": "_fn", "new_file": "src/autoslice/text/old_a.py", "new_name": "_fn"},
]}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    pkg = tmp_path / "src" / "autoslice"
    _write(pkg / "old_a.py", OLD_A)
    _write(pkg / "old_b.py", OLD_B)
    _write(pkg / "manual_lane" / "consumer.py", CONSUMER)
    _write(tmp_path / "tables" / "b.json", json.dumps(TABLE_B))
    _write(tmp_path / "tables" / "a.json", json.dumps(TABLE_A))
    return tmp_path


def _archive(root: Path):
    texts = {"old_a": OLD_A, "old_b": OLD_B}
    return lambda module: texts[module]


def _moves(root: Path):
    return apply_moves.load_all(Path("tables"), root)


def _apply_both(root: Path) -> None:
    moves = _moves(root)
    apply_moves.apply_homes(root, root / "tables" / "b.json", moves)
    apply_moves.apply_homes(root, root / "tables" / "a.json", moves)


def test_homes_move_definitions_verbatim_and_leave_forwarders(tree):
    _apply_both(tree)
    assert compare_moved.compare(_moves(tree), _archive(tree), tree) == []  # 逐字核对: 全绿
    new = (tree / "src/autoslice/text/old_a.py").read_text(encoding="utf-8")
    assert "# keeps its comment" in new  # 紧贴定义的注释跟着走
    assert "from ..base.old_b import helper" in new  # 指向旧模块的 import 改指新家(相对写法)
    assert "import os" not in new and "from pathlib import Path" in new  # 只带用到的 import
    old = (tree / "src/autoslice/old_a.py").read_text(encoding="utf-8")
    assert "from .text.old_a import" in old and "private as _private" in old  # 改名的转手 `新名 as 旧名`
    assert "import re" not in old and "from .old_b import helper" not in old  # 只被搬走的定义用过的 import 去掉
    assert "import os" in old and "def stays" in old  # 没搬的照旧
    ast.parse(old)


def test_homes_use_the_renamed_identifier_and_the_deeper_parents_index(tree):
    _apply_both(tree)
    new = (tree / "src/autoslice/text/old_a.py").read_text(encoding="utf-8")
    assert "def private(text):" in new and "return private(text)" in new and "_private" not in new
    assert "Path(__file__).resolve().parents[2]" in new  # 新家深一层: 表里 parents_delta=1


def test_a_top_level_try_that_defines_a_moved_name_moves_as_one_statement(tree):
    _apply_both(tree)
    new = (tree / "src/autoslice/text/old_a.py").read_text(encoding="utf-8")
    assert "from fnmatch import fnmatch as _fn" in new and "    _fn = None" in new
    old = (tree / "src/autoslice/old_a.py").read_text(encoding="utf-8")
    assert "try:" not in old and "_fn as _fn" in old


def test_an_edit_in_the_new_home_is_red(tree):
    _apply_both(tree)
    path = tree / "src/autoslice/text/old_a.py"
    path.write_text(path.read_text(encoding="utf-8").replace('"x+"', '"y+"'), encoding="utf-8")
    kinds = {f.kind for f in compare_moved.compare(_moves(tree), _archive(tree), tree)}
    assert kinds == {"differs"}


def test_homes_refuse_a_dependency_that_is_in_no_table(tree):
    moves = [m for m in _moves(tree) if m.old_module == "old_a"]  # old_b.helper 不在任何表里
    with pytest.raises(apply_moves.ApplyError, match="不在任何搬迁表里"):
        apply_moves.apply_homes(tree, tree / "tables" / "a.json", moves)


def test_consumers_point_moved_names_at_the_new_home_and_keep_the_rest(tree):
    _apply_both(tree)
    notes = apply_moves.apply_consumers(tree, tree / "tables" / "a.json", _moves(tree), ["src/autoslice/manual_lane/consumer.py"])
    text = (tree / "src/autoslice/manual_lane/consumer.py").read_text(encoding="utf-8")
    assert "from src.autoslice.old_a import stays  # noqa: E402" in text  # 没搬的名字留在原句，注释保留
    assert "from src.autoslice.text.old_a import private as _private, public  # noqa: E402" not in text  # 改名: 调用处改用新名
    assert "from src.autoslice.text.old_a import private, public  # noqa: E402" in text
    assert "from ..old_a import stays as s2" in text  # 相对写法里没搬的名字不动
    assert notes == []
    ast.parse(text)


def test_module_form_imports_are_rewritten_only_when_every_used_attribute_moved(tree):
    _apply_both(tree)
    apply_moves.apply_consumers(tree, tree / "tables" / "b.json", _moves(tree), ["src/autoslice/manual_lane/consumer.py"])
    text = (tree / "src/autoslice/manual_lane/consumer.py").read_text(encoding="utf-8")
    assert "from src.autoslice.base import old_b" in text  # old_b.helper 搬了
    (tree / "src/autoslice/manual_lane/consumer.py").write_text(
        "from src.autoslice import old_b\n\nx = old_b.helper()\ny = old_b.other()\n", encoding="utf-8")
    notes = apply_moves.apply_consumers(tree, tree / "tables" / "b.json", _moves(tree), ["src/autoslice/manual_lane/consumer.py"])
    assert "from src.autoslice import old_b" in (tree / "src/autoslice/manual_lane/consumer.py").read_text(encoding="utf-8")
    assert len(notes) == 1 and "没搬的属性 other" in notes[0]
