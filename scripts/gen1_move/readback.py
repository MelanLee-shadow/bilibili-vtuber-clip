#!/usr/bin/env python3
"""每批搬迁结束读回三个数(新结构第三节第 5 条)；三个数都该一路往下走。

用法(在仓库根，要用装了项目依赖的 Python 才能启动 manual_lane.py):
  python3 scripts/gen1_move/readback.py --root <树> [--python <解释器>] --d2-report <REPORT.md> [--json]

  1. 冻结名单还剩几个: 读 D1 的冻结名单(config/gen1_legacy_boundary.v1.json 的 allowed_from_new_code，
     也就是 tests/test_gen1_no_regrowth.py 检查的那份)。D1 还没合入时报「未就绪」，不报错。
  2. 只启动 `manual_lane.py status` 时加载了多少个旧模块: 用 D2 留下的 sitecustomize 钩子。钩子的位置从
     D2 的 REPORT.md 里读(`runtime/hook/sitecustomize.py`)；钩子只在进程退出时把 sys.modules 里含 autoslice
     的名字落盘，不改任何模块；不调模型。status 没跑成功(退出码非 0)就报错，不给一个残缺的数。
  3. 旧包还剩多少行: src/autoslice/ 顶层 *.py(不含 __init__.py)的模块数和行数。
只读，除了往系统临时目录写钩子的落盘文件，不写任何东西。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

if __package__ in (None, ""):  # 作为脚本直接运行
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.gen1_move.hermetic import child_env

FROZEN_CONFIG = Path("config/gen1_legacy_boundary.v1.json")
FROZEN_TEST = Path("tests/test_gen1_no_regrowth.py")
# D2 的钩子放进 PYTHONPATH 会盖住解释器自带的 sitecustomize(Homebrew 的 Python 靠它把 /opt/homebrew/lib/.../site-packages
# 加进 sys.path，被盖住后 PIL 等依赖找不到、status 起不来)。所以不直接把钩子目录放进 PYTHONPATH，而是在临时目录里
# 放一个外壳: 先原样执行 D2 的钩子，再接着执行 sys.path 上排在它后面的下一个 sitecustomize。
SHIM = """import importlib.machinery, importlib.util, os, sys
_HOOK = {hook!r}
exec(compile(open(_HOOK, encoding="utf-8").read(), _HOOK, "exec"), {{"__name__": "d2_hook"}})
_here = os.path.dirname(os.path.abspath(__file__))
_rest = [p for p in sys.path if os.path.abspath(p or ".") != _here]
_spec = importlib.machinery.PathFinder.find_spec("sitecustomize", _rest)
if _spec is not None and _spec.loader is not None:
    _spec.loader.exec_module(importlib.util.module_from_spec(_spec))
"""
HOOK_RE = re.compile(r"`([^`\s]*runtime/hook/sitecustomize\.py)`")
STATUS_TIMEOUT_SECONDS = 300


class ReadbackError(RuntimeError):
    """读回不了(退出码 2)。"""


@dataclass(frozen=True)
class Frozen:
    ready: bool
    reason: str = ""
    modules: int = 0
    scripts: int = 0

    @property
    def total(self) -> int:
        return self.modules + self.scripts


@dataclass(frozen=True)
class OldPackage:
    modules: int
    lines: int


def frozen_list(root: Path) -> Frozen:
    config, test = root / FROZEN_CONFIG, root / FROZEN_TEST
    if not config.is_file() or not test.is_file():
        return Frozen(False, f"D1 的冻结名单({FROZEN_TEST}、{FROZEN_CONFIG})还没合入这个版本")
    try:
        allowed = json.loads(config.read_text(encoding="utf-8"))["allowed_from_new_code"]
        return Frozen(True, modules=len(allowed["modules"]), scripts=len(allowed["scripts"]))
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ReadbackError(f"{config} 读不懂: {exc!r}") from exc


def old_package(root: Path) -> OldPackage:
    files = [p for p in sorted((root / "src" / "autoslice").glob("*.py")) if p.name != "__init__.py"]
    lines = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in files)
    return OldPackage(len(files), lines)


def find_hook(report: Path) -> Path:
    if not report.is_file():
        raise ReadbackError(f"D2 的报告不存在: {report}")
    found = HOOK_RE.search(report.read_text(encoding="utf-8"))
    if not found:
        raise ReadbackError(f"{report} 里找不到 runtime/hook/sitecustomize.py 的位置")
    hook = Path(found.group(1))
    hook = hook if hook.is_absolute() else report.parent / hook
    if not hook.is_file():
        raise ReadbackError(f"报告指向的钩子不存在: {hook}")
    return hook


def loaded_old_modules(load_dir: Path, old: set[str]) -> int:
    """汇总钩子落盘的各进程 sys.modules，数其中属于旧模块(autoslice 顶层 .py)的个数。"""
    records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(load_dir.glob("*.json"))]
    if not any(r.get("final") for r in records):
        raise ReadbackError(f"钩子没有留下任何收尾记录({load_dir})，数不出来")
    names: set[str] = set()
    for record in records:
        for module in record["modules"]:
            parts = module.split(".")
            if parts[0] == "src":
                parts = parts[1:]
            if len(parts) > 1 and parts[0] == "autoslice" and parts[1] in old:
                names.add(parts[1])
    return len(names)


def status_load_count(root: Path, python: str, hook: Path) -> int:
    old = {p.stem for p in (root / "src" / "autoslice").glob("*.py") if p.name != "__init__.py"}
    with tempfile.TemporaryDirectory(prefix="gen1-readback-") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "loads").mkdir()
        (tmp_path / "task").mkdir()
        (tmp_path / "shim").mkdir()
        (tmp_path / "shim" / "sitecustomize.py").write_text(SHIM.format(hook=str(hook)), encoding="utf-8")
        # 被量的树只来自 --root: 不继承外层环境(外层 PYTHONPATH 指向别的树时，`from src.autoslice import ...`
        # 会从那棵树导入)；PYTHONPATH 只放钩子外壳目录和 --root。见 hermetic.py。
        env = child_env({
            "D2_LOAD_DIR": str(tmp_path / "loads"),
            "D2_LABEL": "readback-status",
            "PYTHONPATH": os.pathsep.join((str(tmp_path / "shim"), str(root))),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        try:
            proc = subprocess.run(
                [python, str(root / "scripts" / "manual_lane.py"), "status", "--task-dir", str(tmp_path / "task")],
                cwd=tmp_path, env=env, capture_output=True, text=True, timeout=STATUS_TIMEOUT_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ReadbackError(f"manual_lane.py status 超过 {STATUS_TIMEOUT_SECONDS} 秒") from exc
        if proc.returncode:
            tail = "\n".join(proc.stderr.strip().splitlines()[-4:])
            raise ReadbackError(
                f"manual_lane.py status 退出码 {proc.returncode}(用 --python 指一个装了项目依赖的解释器):\n{tail}"
            )
        return loaded_old_modules(tmp_path / "loads", old)


def render(frozen: Frozen, loaded: int, package: OldPackage) -> str:
    if frozen.ready:
        first = f"冻结名单还剩: {frozen.total} 个(模块 {frozen.modules} + 脚本 {frozen.scripts})"
    else:
        first = f"冻结名单还剩: 未就绪 — {frozen.reason}"
    return "\n".join([
        first,
        f"只启动 manual_lane.py status 时加载的旧模块: {loaded} 个",
        f"旧包还剩: {package.modules} 个模块 / {package.lines:,} 行",
    ])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--root", type=Path, required=True, help="含 src/autoslice 的工作树(被量的树只来自这个参数)")
    parser.add_argument("--python", default=sys.executable, help="启动 manual_lane.py 用的解释器")
    parser.add_argument("--d2-report", type=Path, required=True, help="D2 用量清单的 REPORT.md，从中读钩子的位置")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        frozen = frozen_list(root)
        loaded = status_load_count(root, args.python, find_hook(args.d2_report))
        package = old_package(root)
    except ReadbackError as exc:
        print(f"readback: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({
            "frozen_list": {**asdict(frozen), "total": frozen.total if frozen.ready else None},
            "status_loaded_old_modules": loaded, "old_package": asdict(package),
        }, ensure_ascii=False, indent=1))
    else:
        print(render(frozen, loaded, package))
    return 0


if __name__ == "__main__":
    sys.exit(main())
