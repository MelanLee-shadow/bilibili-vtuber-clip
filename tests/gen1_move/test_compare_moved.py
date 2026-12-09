"""scripts/gen1_move/compare_moved.py：只容许 import 写法和登记过的改名，别的差别一律红。"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from scripts.gen1_move import compare_moved as cm
from scripts.gen1_move.hermetic import git_env

ARCHIVE_CFG = '''"""模块说明"""
from .other import helper
import json

LIMIT = 10


def _required_text(value):
    """strip it"""
    return str(value).strip()


def build(a, b=LIMIT):
    from .third import deep
    return _required_text(a) + helper(b) + deep(a)


class Err(Exception):
    pass
'''

ARCHIVE_COVER = '''from .cfg import _required_text


def use(x):
    return _required_text(x) + "!"
'''

NEW_CFG = '''from autoslice.base.other_new import helper


LIMIT = 10


def required_text(value):
    """strip it"""
    return str(value).strip()


def build(a, b=LIMIT):
    from autoslice.base.third_new import deep
    return required_text(a) + helper(b) + deep(a)


class Err(Exception):
    pass
'''

NEW_COVER = '''from .cfg import required_text


def use(x):
    return required_text(x) + "!"
'''

OLD_CFG_FORWARDER = '''from autoslice.base.cfg import LIMIT, build, Err
from autoslice.base.cfg import required_text as _required_text
'''

OLD_COVER_FORWARDER = "from .base.cover import use\n"

ARCHIVE = {"cfg": ARCHIVE_CFG, "cover": ARCHIVE_COVER}


def _moves() -> list[cm.Move]:
    cfg = "src/autoslice/base/cfg.py"
    return [
        cm.Move("cfg", "LIMIT", cfg, "LIMIT"),
        cm.Move("cfg", "_required_text", cfg, "required_text", rename_required=True),
        cm.Move("cfg", "build", cfg, "build"),
        cm.Move("cfg", "Err", cfg, "Err"),
        cm.Move("cover", "use", "src/autoslice/base/cover.py", "use"),
    ]


def _write(root: Path, files: Mapping[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _tree(tmp_path: Path, **overrides: str) -> Path:
    files = {
        "src/autoslice/base/cfg.py": NEW_CFG,
        "src/autoslice/base/cover.py": NEW_COVER,
        "src/autoslice/cfg.py": OLD_CFG_FORWARDER,
        "src/autoslice/cover.py": OLD_COVER_FORWARDER,
    }
    files.update({k.replace("__", "/"): v for k, v in overrides.items()})
    _write(tmp_path, files)
    return tmp_path


def _run(root: Path, moves: list[cm.Move] | None = None, **kw: bool) -> list[cm.Finding]:
    return cm.compare(moves or _moves(), ARCHIVE.__getitem__, root, **kw)


def _kinds(findings: list[cm.Finding]) -> list[str]:
    return sorted(f.kind for f in findings)


def test_faithful_move_with_other_import_spelling_and_registered_rename_is_green(tmp_path):
    assert _run(_tree(tmp_path)) == []


def test_only_import_spelling_changed_is_green(tmp_path):
    # 只换模块路径和绝对/相对写法，导入的名字不变
    new = NEW_CFG.replace("autoslice.base.other_new", "src.autoslice.models.llm").replace("autoslice.base.third_new", "net.third")
    assert _run(_tree(tmp_path, **{"src__autoslice__base__cfg.py": new})) == []


def test_function_body_one_word_changed_is_red(tmp_path):
    new = NEW_CFG.replace('return str(value).strip()', 'return str(value).lstrip()')
    findings = _run(_tree(tmp_path, **{"src__autoslice__base__cfg.py": new}))
    assert _kinds(findings) == ["differs"]
    assert "strip" in findings[0].detail and findings[0].move.old_name == "_required_text"


@pytest.mark.parametrize("old,new", [
    ("LIMIT = 10", "LIMIT = 11"),  # 常量值
    ('"""strip it"""', '"""strip it."""'),  # docstring
    ("def build(a, b=LIMIT):", "def build(a, b=None):"),  # 默认值
    ("class Err(Exception):", "class Err(ValueError):"),  # 基类
    ("def build(a, b=LIMIT):", "@staticmethod\ndef build(a, b=LIMIT):"),  # 装饰器
    ("from autoslice.base.third_new import deep", "from autoslice.base.third_new import deep, extra"),  # import 的名字多了
    ("from autoslice.base.third_new import deep", "from autoslice.base.third_new import deep as d"),  # 别名变了
])
def test_any_non_import_difference_is_red(tmp_path, old, new):
    changed = NEW_CFG.replace(old, new)
    assert changed != NEW_CFG
    findings = _run(_tree(tmp_path, **{"src__autoslice__base__cfg.py": changed}))
    assert "differs" in _kinds(findings), [str(f) for f in findings]


def test_unregistered_rename_of_a_definition_is_red(tmp_path):
    moves = _moves()
    moves[1] = cm.Move("cfg", "_required_text", "src/autoslice/base/cfg.py", "_required_text")  # 表里没登记 -> required_text
    findings = _run(_tree(tmp_path), moves)
    assert "no-new-definition" in _kinds(findings)


def test_unregistered_rename_of_a_reference_inside_a_body_is_red(tmp_path):
    new = NEW_CFG.replace("return required_text(a) + helper(b)", "return required_text_(a) + helper(b)")
    findings = _run(_tree(tmp_path, **{"src__autoslice__base__cfg.py": new}))
    assert _kinds(findings) == ["differs"] and findings[0].move.old_name == "build"


def test_registered_rename_but_body_still_uses_old_name_is_red(tmp_path):
    new = NEW_CFG.replace("return required_text(a) + helper(b)", "return _required_text(a) + helper(b)")
    findings = _run(_tree(tmp_path, **{"src__autoslice__base__cfg.py": new}))
    assert _kinds(findings) == ["differs"] and findings[0].move.old_name == "build"


def test_rename_seen_across_modules_is_green(tmp_path):
    # cover.use 引用了 cfg._required_text，后者登记改成 required_text，新家里跟着改——绿(见 NEW_COVER)
    assert _run(_tree(tmp_path)) == []
    stale = NEW_COVER.replace("required_text(x)", "_required_text(x)").replace("import required_text", "import _required_text")
    findings = _run(_tree(tmp_path, **{"src__autoslice__base__cover.py": stale}))
    assert _kinds(findings) == ["differs"]


def test_rename_required_name_must_be_public(tmp_path):
    moves = _moves()
    moves[1] = cm.Move("cfg", "_required_text", "src/autoslice/base/cfg.py", "_required_text", rename_required=True)
    new = NEW_CFG.replace("required_text", "_required_text")
    old = OLD_CFG_FORWARDER.replace("required_text as _required_text", "_required_text")
    cover = NEW_COVER.replace("required_text", "_required_text")
    files = {"src__autoslice__base__cfg.py": new, "src__autoslice__cfg.py": old, "src__autoslice__base__cover.py": cover}
    assert _kinds(_run(_tree(tmp_path, **files), moves)) == ["not-public"]


def test_definition_still_in_old_module_is_red(tmp_path):
    old = OLD_CFG_FORWARDER + "\nLIMIT = 10\n"
    findings = _run(_tree(tmp_path, **{"src__autoslice__cfg.py": old}))
    assert _kinds(findings) == ["duplicate-definition"] and findings[0].move.old_name == "LIMIT"


def test_old_module_not_importing_from_new_home_is_red(tmp_path):
    old = "from autoslice.base.cfg import LIMIT, build\nfrom autoslice.base.cfg import required_text as _required_text\n"
    findings = _run(_tree(tmp_path, **{"src__autoslice__cfg.py": old}))
    assert _kinds(findings) == ["no-forwarder"] and findings[0].move.old_name == "Err"
    wrong_alias = OLD_CFG_FORWARDER.replace("required_text as _required_text", "required_text")
    findings = _run(_tree(tmp_path / "b", **{"src__autoslice__cfg.py": wrong_alias}))
    assert _kinds(findings) == ["no-forwarder"] and findings[0].move.old_name == "_required_text"
    wrong_home = OLD_CFG_FORWARDER.replace("autoslice.base.cfg import LIMIT", "autoslice.base.elsewhere import LIMIT")
    assert "no-forwarder" in _kinds(_run(_tree(tmp_path / "c", **{"src__autoslice__cfg.py": wrong_home})))


def test_relative_and_src_prefixed_forwarders_are_accepted(tmp_path):
    old = "from .base.cfg import LIMIT, build, Err\nfrom src.autoslice.base.cfg import required_text as _required_text\n"
    assert _run(_tree(tmp_path, **{"src__autoslice__cfg.py": old})) == []


def test_removed_old_module_needs_the_flag(tmp_path):
    root = _tree(tmp_path)
    (root / "src/autoslice/cover.py").unlink()
    findings = _run(root)
    assert _kinds(findings) == ["old-module-missing"]
    assert _run(root, allow_removed_old=True) == []


def test_missing_new_file_and_missing_archive_definition_are_red(tmp_path):
    root = _tree(tmp_path)
    (root / "src/autoslice/base/cover.py").unlink()
    assert _kinds(_run(root)) == ["no-new-file"]
    moves = [*_moves(), cm.Move("cfg", "helper", "src/autoslice/base/cfg.py", "helper")]  # helper 只是 import 来的名字
    assert "no-archive-definition" in _kinds(_run(_tree(tmp_path / "b"), moves))


def test_table_errors(tmp_path):
    table = tmp_path / "t.json"

    def write(obj: object) -> Path:
        table.write_text(json.dumps(obj), encoding="utf-8")
        return table

    good = {"old_module": "a", "old_name": "x", "new_file": "src/autoslice/base/a.py", "new_name": "x"}
    with pytest.raises(cm.TableError):
        cm.load_table(write({"schema": "other", "moves": []}))
    with pytest.raises(cm.TableError):
        cm.load_table(write({"schema": cm.SCHEMA, "moves": [{**good, "typo": 1}]}))
    with pytest.raises(cm.TableError):
        cm.load_table(write({"schema": cm.SCHEMA, "moves": [{k: v for k, v in good.items() if k != "new_name"}]}))
    with pytest.raises(cm.TableError):
        cm.load_table(write({"schema": cm.SCHEMA, "moves": [{**good, "new_file": "elsewhere/a.py"}]}))
    dup = cm.load_table(write({"schema": cm.SCHEMA, "moves": [good, good]}))
    with pytest.raises(cm.TableError):
        cm.check_moves(dup)
    clash = cm.load_table(write({"schema": cm.SCHEMA, "moves": [good, {**good, "old_module": "b"}]}))
    with pytest.raises(cm.TableError):
        cm.check_moves(clash)


def _git_archive_repo(repo):
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "archive"], ["tag", "archive/test"]):
        subprocess.run([*git, *args], check=True, env=git_env(isolate_config=True))


def _cli_args(tmp_path, repo):
    rows = [
        {"old_module": m.old_module, "old_name": m.old_name, "new_file": m.new_file, "new_name": m.new_name,
         "rename_required": m.rename_required}
        for m in _moves()
    ]
    table = tmp_path / "t.json"
    table.write_text(json.dumps({"schema": cm.SCHEMA, "batch": "t", "moves": rows}), encoding="utf-8")
    return ["--table", str(table), "--archive-ref", "archive/test", "--root", str(repo)]


def test_outer_git_dir_cannot_redirect_the_archive_read(tmp_path, monkeypatch):
    # 外层 shell 里的 GIT_DIR 会压过 `git -C`；存档必须只从 --root 这个仓库读(读到别的仓库就找不到标签、报红)
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(repo, {"src/autoslice/cfg.py": ARCHIVE_CFG, "src/autoslice/cover.py": ARCHIVE_COVER})
    _git_archive_repo(repo)
    _tree(repo)
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True, env=git_env(isolate_config=True))
    monkeypatch.setenv("GIT_DIR", str(other))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    assert cm.main(_cli_args(tmp_path, repo)) == 0


def test_cli_against_a_real_git_tag(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(repo, {"src/autoslice/cfg.py": ARCHIVE_CFG, "src/autoslice/cover.py": ARCHIVE_COVER})
    _git_archive_repo(repo)
    _tree(repo)
    args = _cli_args(tmp_path, repo)
    table = Path(args[1])
    assert cm.main(args) == 0
    (repo / "src/autoslice/base/cfg.py").write_text(NEW_CFG.replace("LIMIT = 10", "LIMIT = 9"), encoding="utf-8")
    assert cm.main(args) == 1
    table.write_text(json.dumps({"schema": "nope", "moves": []}), encoding="utf-8")
    assert cm.main(args) == 2


# --- 路径深度: 新家比旧文件深一层目录，只容许 __file__ 链上的 parents 下标加登记的数 -------------------------

FILE_OLD = "from pathlib import Path\n\nROOT = Path(__file__).resolve().parents[2]\nOTHER = [1, 2, 3][2]\n"


def _depth_tree(tmp_path: Path, new_text: str) -> Path:
    _write(tmp_path, {"src/autoslice/base/loc.py": new_text, "src/autoslice/loc.py": "from .base.loc import ROOT, OTHER\n"})
    return tmp_path


def _depth_run(root: Path, delta: int) -> list[cm.Finding]:
    moves = [cm.Move("loc", "ROOT", "src/autoslice/base/loc.py", "ROOT", parents_delta=delta),
             cm.Move("loc", "OTHER", "src/autoslice/base/loc.py", "OTHER")]
    return cm.compare(moves, {"loc": FILE_OLD}.__getitem__, root)


def test_registered_parents_delta_accepts_one_level_deeper_file_chain(tmp_path):
    new = FILE_OLD.replace("parents[2]", "parents[3]")
    assert _depth_run(_depth_tree(tmp_path, new), 1) == []


def test_unadjusted_parents_index_is_red_when_delta_registered(tmp_path):
    findings = _depth_run(_depth_tree(tmp_path, FILE_OLD), 1)  # 登记了加 1，新家却没加(指错目录)
    assert _kinds(findings) == ["differs"] and findings[0].move.old_name == "ROOT"


def test_parents_delta_does_not_license_other_subscripts(tmp_path):
    new = FILE_OLD.replace("parents[2]", "parents[3]").replace("[1, 2, 3][2]", "[1, 2, 3][1]")
    findings = _depth_run(_depth_tree(tmp_path, new), 1)
    assert [f.move.old_name for f in findings] == ["OTHER"]


def test_depth_change_without_registration_is_red(tmp_path):
    new = FILE_OLD.replace("parents[2]", "parents[3]")
    assert _kinds(_depth_run(_depth_tree(tmp_path, new), 0)) == ["differs"]


# --- 旧模块整个删除(死转手): 只有表里登记了 old_removed 且旧文件确实不存在才跳过转手核对 -------------------


def _removed_run(root: Path, removed: bool) -> list[cm.Finding]:
    moves = [cm.Move("cfg", "LIMIT", "src/autoslice/base/cfg.py", "LIMIT", old_removed=removed)]
    return cm.compare(moves, {"cfg": ARCHIVE_CFG}.__getitem__, root)


def test_registered_removed_old_module_skips_the_forwarder_check(tmp_path):
    _write(tmp_path, {"src/autoslice/base/cfg.py": "LIMIT = 10\n"})
    assert _removed_run(tmp_path, True) == []


def test_removed_old_module_without_registration_is_red(tmp_path):
    _write(tmp_path, {"src/autoslice/base/cfg.py": "LIMIT = 10\n"})
    assert _kinds(_removed_run(tmp_path, False)) == ["old-module-missing"]


def test_old_removed_does_not_excuse_an_old_module_that_is_still_there(tmp_path):
    _write(tmp_path, {"src/autoslice/base/cfg.py": "LIMIT = 10\n", "src/autoslice/cfg.py": "LIMIT = 10\n"})
    assert "duplicate-definition" in _kinds(_removed_run(tmp_path, True))
