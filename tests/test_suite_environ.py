"""A test that replaces or empties os.environ keeps the suite's own isolation (root conftest: `suite_environ`).

Witness (2010-06-10): tests/test_no_dead_imports.py replaced os.environ with {"HOME": ...}; the lane's MANUAL_LANE_* host
paths the root conftest pins went with it, the first import of a lane module in that process resolved layout() to the
profile's production paths, and the test was red whenever no earlier file had imported the module (alone, or in a shard).
The relation: every place that swaps the process environment starts from `suite_environ`, or says why it need not."""
import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent

# swaps of os.environ that do not start from suite_environ, each with why the isolation does not matter there
NOT_NEEDED = {
    "test_final_media_review_gemini_api_adapter.py": "runs the Gemini adapter script on a sandbox environment it builds; the script imports no lane module",
    "test_final_media_dispatch_evidence.py": "same adapter, same sandbox environment",
    "test_overflow_worker.py": "a copy of os.environ (keeps everything the suite pinned)",
}


def _swaps_environ(node: ast.AST) -> bool:
    """monkeypatch.setattr(<..os>, "environ", ...), `os.environ = ...`, os.environ.clear(), patch.dict(os.environ, ..., clear=True)."""
    def is_os_environ(n):
        return isinstance(n, ast.Attribute) and n.attr == "environ" and isinstance(n.value, (ast.Name, ast.Attribute))
    if isinstance(node, ast.Assign):
        return any(is_os_environ(t) for t in node.targets)
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    if node.func.attr == "setattr" and len(node.args) >= 2:
        return isinstance(node.args[1], ast.Constant) and node.args[1].value == "environ"
    if node.func.attr == "clear":
        return is_os_environ(node.func.value)
    if node.func.attr == "dict" and node.args and is_os_environ(node.args[0]):
        return any(k.arg == "clear" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords)
    return False


def test_every_swap_of_os_environ_starts_from_the_suites_isolation_or_says_why_not():
    unhandled = []
    for path in sorted(TESTS.rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        if "environ" in text and any(_swaps_environ(n) for n in ast.walk(ast.parse(text))):
            if "suite_environ" not in text and path.name not in NOT_NEEDED:
                unhandled.append(path.relative_to(TESTS).as_posix())
    assert not unhandled, (
        f"these tests replace or empty os.environ without suite_environ (conftest.py), so the lane's host paths fall back to "
        f"production: {unhandled}; start from the fixture, or list the file in NOT_NEEDED with the reason")


def test_the_suites_isolation_is_what_the_conftests_set_and_not_the_shells(suite_environ):
    assert "MANUAL_LANE_WORK_ROOT" in suite_environ and "AUTOSLICE_DEFAULT_BASE" in suite_environ
    assert "PATH" not in suite_environ and "AUTOSLICE_BASE" not in suite_environ        # the shell's own stays out


@pytest.fixture
def _env_pinned_later(monkeypatch):
    monkeypatch.setenv("AN_ISOLATION_PINNED_TOMORROW", "1")


def test_a_variable_a_conftest_fixture_pins_later_is_kept_without_a_second_edit(_env_pinned_later, suite_environ):
    assert suite_environ["AN_ISOLATION_PINNED_TOMORROW"] == "1"
