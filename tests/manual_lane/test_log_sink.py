"""A lane process's `logging` lines (INFO and above) reach its stderr, hence the service journal (log_sink.py).

The guard runs the real entry file `scripts/manual_lane.py` as a child process, with `cli.main` replaced by a stub that
logs through three module loggers: the lane's own, one the lane does not log through at design time, and a DEBUG line."""

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "scripts" / "manual_lane.py"
STUB = '''
import logging, runpy, sys
import src.autoslice.manual_lane.cli as cli
def main(argv=None):
    print("stdout kept")
    logging.getLogger("src.autoslice.manual_lane.runner").info("%s", "2026-12-06 UTC 付费合计 ¥1.00")
    logging.getLogger("src.autoslice.review_errors").warning("unseen member warning")   # a logger the lane's own lines never came from
    logging.getLogger("src.autoslice.manual_lane.runner").debug("debug stays out")
    return 0
cli.main = main
sys.argv = [ENTRY]
runpy.run_path(ENTRY, run_name="__main__")
'''


def run_entry(tmp_path):
    return subprocess.run([sys.executable, "-c", STUB.replace("ENTRY", repr(str(ENTRY)))], cwd=ROOT, capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(ROOT)}, timeout=120)


def test_entry_puts_module_info_and_warning_lines_on_stderr_not_debug(tmp_path):
    done = run_entry(tmp_path)
    assert done.returncode == 0, done.stderr
    assert "INFO src.autoslice.manual_lane.runner: 2026-12-06 UTC 付费合计 ¥1.00" in done.stderr
    assert "WARNING src.autoslice.review_errors: unseen member warning" in done.stderr
    assert "debug stays out" not in done.stderr and "debug stays out" not in done.stdout
    assert done.stdout == "stdout kept\n"


def lane_entry_scripts():
    """Every script a lane process starts from: the ones its service units run and the ones that import the lane's cli."""
    units = [m for unit in (ROOT / "config" / "lane-auto").glob("*.service")
             for m in re.findall(r"(scripts/[\w./-]+\.py)", unit.read_text(encoding="utf-8"))]
    importers = [str(p.relative_to(ROOT)) for p in (ROOT / "scripts").glob("*.py")
                 if "manual_lane.cli" in p.read_text(encoding="utf-8")]
    return sorted({*units, *importers})


def calls_configure_under_main_guard(path):
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.If) and "__main__" in ast.dump(node.test):
            return any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "configure_lane_logging" for n in ast.walk(node))
    return False


def test_every_lane_entry_configures_logging_through_the_one_definition():
    entries = lane_entry_scripts()
    assert "scripts/manual_lane.py" in entries
    missing = [e for e in entries if not calls_configure_under_main_guard(ROOT / e)]
    assert not missing, f"a lane entry must call log_sink.configure_lane_logging() under `if __name__ == '__main__'`: {missing}"
