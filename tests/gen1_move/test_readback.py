"""scripts/gen1_move/readback.py：每批读回的三个数。用夹具树和一个最小钩子，不依赖 D2 的目录。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from scripts.gen1_move import hermetic, readback

REPO_ROOT = Path(__file__).resolve().parents[2]

# 与 D2 的 sitecustomize 同一约定：设了 D2_LOAD_DIR 的进程退出时把 sys.modules 里含 autoslice 的名字落盘
HOOK = '''import atexit, json, os, sys
_OUT = os.environ.get("D2_LOAD_DIR")
if _OUT:
    def _dump():
        mods = sorted(m for m in sys.modules if "autoslice" in m)
        with open(os.path.join(_OUT, "%d.json" % os.getpid()), "w") as f:
            json.dump({"pid": os.getpid(), "final": True, "modules": mods}, f)
    atexit.register(_dump)
'''

MANUAL_LANE = '''import os, sys
from pathlib import Path
# 外层环境里能把被量的树指到别处的变量不许进到子进程(见 hermetic.py)
if any(k in os.environ for k in ("AUTOSLICE_BASE", "MANUAL_LANE_RULES", "VTUBER_SLICE_TERM_LEXICON", "GIT_DIR")):
    raise SystemExit(9)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.autoslice import old_a, old_b  # noqa: F401  (old_b 又牵出 old_c)
from src.autoslice import lane_pkg  # noqa: F401
if sys.argv[1:2] != ["status"]:
    raise SystemExit(3)
'''


@pytest.fixture(autouse=True, params=["no-pythonpath", "pythonpath-is-the-tree-under-test"])
def outer_pythonpath(request, monkeypatch):
    """两种外层环境下，读回都得一样: 不设 PYTHONPATH；PYTHONPATH=被测树根(CI 的做法)。"""
    if request.param == "no-pythonpath":
        monkeypatch.delenv("PYTHONPATH", raising=False)
    else:
        monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))


def _root(tmp_path: Path, *, frozen: bool = False, status_rc: int = 0) -> Path:
    pkg = tmp_path / "src" / "autoslice"
    (pkg / "lane_pkg").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "lane_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "old_a.py").write_text("A = 1\nB = 2\n", encoding="utf-8")
    (pkg / "old_b.py").write_text("from . import old_c\nX = 1\n", encoding="utf-8")
    (pkg / "old_c.py").write_text("Y = 1\n", encoding="utf-8")
    (pkg / "old_unloaded.py").write_text("Z = 1\n\n\n", encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    text = MANUAL_LANE + (f"raise SystemExit({status_rc})\n" if status_rc else "")
    (tmp_path / "scripts" / "manual_lane.py").write_text(text, encoding="utf-8")
    if frozen:
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_gen1_no_regrowth.py").write_text("", encoding="utf-8")
        (tmp_path / "config").mkdir()
        config = {"allowed_from_new_code": {"modules": ["autoslice.a", "autoslice.b"], "scripts": ["s"]}}
        (tmp_path / "config" / "gen1_legacy_boundary.v1.json").write_text(json.dumps(config), encoding="utf-8")
    return tmp_path


def _report(tmp_path: Path) -> Path:
    d2 = tmp_path / "d2"
    (d2 / "runtime" / "hook").mkdir(parents=True)
    (d2 / "runtime" / "hook" / "sitecustomize.py").write_text(HOOK, encoding="utf-8")
    (d2 / "REPORT.md").write_text("钩子在 `runtime/hook/sitecustomize.py`，放进 PYTHONPATH。\n", encoding="utf-8")
    return d2 / "REPORT.md"


def test_three_numbers_end_to_end(tmp_path, capsys):
    root = _root(tmp_path / "repo", frozen=True)
    report = _report(tmp_path)
    assert readback.main(["--root", str(root), "--python", sys.executable, "--d2-report", str(report)]) == 0
    out = capsys.readouterr().out
    assert "冻结名单还剩: 3 个(模块 2 + 脚本 1)" in out
    assert "加载的旧模块: 3 个" in out  # old_a、old_b、old_c；old_unloaded 没加载，lane_pkg 是新包不算
    assert "4 个模块 / 8 行" in out  # old_a 2 + old_b 2 + old_c 1 + old_unloaded 3 = 8；__init__ 不算


def test_frozen_list_not_ready_is_not_an_error(tmp_path, capsys):
    root = _root(tmp_path / "repo", frozen=False)
    assert readback.main(["--root", str(root), "--python", sys.executable, "--d2-report", str(_report(tmp_path))]) == 0
    assert "未就绪" in capsys.readouterr().out
    assert readback.frozen_list(root) == readback.Frozen(False, readback.frozen_list(root).reason)


def test_json_output(tmp_path, capsys):
    root = _root(tmp_path / "repo", frozen=True)
    readback.main(["--root", str(root), "--python", sys.executable, "--d2-report", str(_report(tmp_path)), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["frozen_list"]["total"] == 3 and data["status_loaded_old_modules"] == 3
    assert data["old_package"] == {"modules": 4, "lines": 8}


def test_failed_status_is_an_error_not_a_partial_number(tmp_path, capsys):
    root = _root(tmp_path / "repo", status_rc=5)
    assert readback.main(["--root", str(root), "--python", sys.executable, "--d2-report", str(_report(tmp_path))]) == 2
    assert "退出码 5" in capsys.readouterr().err


def test_missing_report_or_hook_is_an_error(tmp_path, capsys):
    root = _root(tmp_path / "repo")
    assert readback.main(["--root", str(root), "--d2-report", str(tmp_path / "nope.md")]) == 2
    report = tmp_path / "REPORT.md"
    report.write_text("没有写钩子的位置\n", encoding="utf-8")
    assert readback.main(["--root", str(root), "--d2-report", str(report)]) == 2
    report.write_text("`runtime/hook/sitecustomize.py`", encoding="utf-8")  # 写了但文件不在
    with pytest.raises(readback.ReadbackError):
        readback.find_hook(report)
    capsys.readouterr()


def test_hook_that_left_nothing_is_an_error(tmp_path):
    (tmp_path / "loads").mkdir()
    with pytest.raises(readback.ReadbackError):
        readback.loaded_old_modules(tmp_path / "loads", {"old_a"})


def test_outer_pythonpath_to_another_tree_cannot_redirect_the_count(tmp_path, capsys, monkeypatch):
    # 另一棵树里有同名模块 old_a/old_b/old_c，内容不同，还多出 old_d/old_e；读回的数必须取自 --root
    other = tmp_path / "other"
    pkg = other / "src" / "autoslice"
    pkg.mkdir(parents=True)
    (other / "src" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "old_a.py").write_text("from . import old_d, old_e\nA = 'other'\n", encoding="utf-8")
    (pkg / "old_b.py").write_text("B = 'other'\n", encoding="utf-8")
    (pkg / "lane_pkg.py").write_text("L = 'other'\n", encoding="utf-8")
    (pkg / "old_c.py").write_text("C = 'other'\n", encoding="utf-8")
    (pkg / "old_d.py").write_text("D = 1\n", encoding="utf-8")
    (pkg / "old_e.py").write_text("E = 1\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(other))
    root = _root(tmp_path / "repo", frozen=True)
    argv = ["--root", str(root), "--python", sys.executable, "--d2-report", str(_report(tmp_path)), "--json"]
    assert readback.main(argv) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status_loaded_old_modules"] == 3  # --root 里的 old_a、old_b、old_c；取自 other 会是 5 或直接报错
    assert data["old_package"] == {"modules": 4, "lines": 8}


def test_outer_environment_variables_that_redirect_the_tree_do_not_reach_the_child(tmp_path, capsys, monkeypatch):
    for name in ("AUTOSLICE_BASE", "MANUAL_LANE_RULES", "VTUBER_SLICE_TERM_LEXICON", "GIT_DIR"):
        monkeypatch.setenv(name, str(tmp_path / "elsewhere"))  # 假 manual_lane.py 见到任何一个就以 9 退出
    root = _root(tmp_path / "repo", frozen=True)
    assert readback.main(["--root", str(root), "--python", sys.executable, "--d2-report", str(_report(tmp_path))]) == 0
    assert "加载的旧模块: 3 个" in capsys.readouterr().out


def test_child_env_is_an_allowlist_not_a_copy(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/elsewhere")
    monkeypatch.setenv("MANUAL_LANE_X", "1")
    monkeypatch.setenv("GIT_WORK_TREE", "/elsewhere")
    monkeypatch.setenv("LC_ALL", "C")
    env = hermetic.child_env({"PYTHONPATH": "/tree"})
    assert env["PYTHONPATH"] == "/tree" and env["LC_ALL"] == "C" and "PATH" in env
    assert "MANUAL_LANE_X" not in env and "GIT_WORK_TREE" not in env
    assert "GIT_DIR" not in hermetic.git_env() and hermetic.git_env(isolate_config=True)["GIT_CONFIG_NOSYSTEM"] == "1"


def test_root_is_required_not_taken_from_cwd(tmp_path):
    with pytest.raises(SystemExit):
        readback.main(["--d2-report", str(tmp_path / "x.md")])


def test_hook_does_not_shadow_the_interpreters_own_sitecustomize(tmp_path, capsys):
    # Homebrew 的 Python 靠自带的 sitecustomize 补 site-packages；D2 的钩子同名，直接放进 PYTHONPATH 会盖住它
    root = _root(tmp_path / "repo")
    (root / "sitecustomize.py").write_text(
        f"open({str(root / 'chained.marker')!r}, 'w').write('ran')\n", encoding="utf-8")  # 排在钩子后面的下一个 sitecustomize
    assert readback.main(["--root", str(root), "--python", sys.executable, "--d2-report", str(_report(tmp_path))]) == 0
    assert (root / "chained.marker").read_text(encoding="utf-8") == "ran"
    assert "加载的旧模块: 3 个" in capsys.readouterr().out  # 钩子本身照常记录
