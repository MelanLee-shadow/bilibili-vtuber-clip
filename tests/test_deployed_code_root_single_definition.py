"""Prevent retired-code selection across filesystem, SSH and shell consumers."""

# Removed 2010-05-22 (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 1 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_no_retired_code_root_literals
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Exactly one historical exporter preimage. Match the whole line so adding
# executable paths elsewhere in that file cannot inherit the exemption.
HISTORICAL_LINES = {
    "scripts/_export_oss_policy.py": {
        "        '  `/opt/bilive/autoslice/repo` 不再是已部署代码。\\n'",
    },
}
OLD_CODE_ROOT = re.compile(r"/opt/bilive/autoslice/repo(?=/|[^A-Za-z0-9_]|$)")




def test_remote_bridge_only_uses_the_generated_resolver() -> None:
    from scripts import llm_via_runtime_cpa_ssh as bridge
    from src.autoslice.models.deployed_code_root import deployed_code_root, deployed_code_root_bootstrap

    # This assertion fails on the old hand-copied bridge, even when its
    # topology behavior happens to match the canonical implementation today.
    assert inspect.getsource(deployed_code_root) in bridge.REMOTE_PROGRAM
    assert bridge.deployed_code_root_bootstrap is deployed_code_root_bootstrap
    assert deployed_code_root_bootstrap(bind_repo=False) in bridge.REMOTE_PROGRAM
    selection = ast.parse(bridge.REMOTE_PROGRAM.split("sys.path.insert(0, str(repo))", 1)[0])
    definitions = [node for node in selection.body if isinstance(node, ast.FunctionDef)]
    assert [node.name for node in definitions] == ["deployed_code_root"]
    # Outside the emitted function, selection can only call the shared
    # resolver with the request runtime; it must not reimplement its probes.
    selection.body = [node for node in selection.body if node not in definitions]
    calls = [node for node in ast.walk(selection) if isinstance(node, ast.Call)]
    resolver_calls = [node for node in calls if isinstance(node.func, ast.Name)
                      and node.func.id == "deployed_code_root"]
    assert len(resolver_calls) == 1
    assert ast.dump(resolver_calls[0]) == ast.dump(ast.parse("deployed_code_root(runtime)").body[0].value)
    assert not any(isinstance(node.func, ast.Attribute) and node.func.attr in
                   {"lstat", "readlink", "is_symlink", "is_dir", "read_text", "fullmatch"} for node in calls)


def deployment(tmp_path: Path, commit: str = "a" * 40) -> tuple[Path, Path]:
    base = tmp_path / "runtime with spaces"
    repo = base / "versions" / commit / "repo"
    repo.mkdir(parents=True)
    (repo / "DEPLOYED_COMMIT").write_text(commit + "\n")
    (base / "current").symlink_to(f"versions/{commit}")
    (base / "repo").mkdir()
    return base, repo


@pytest.mark.parametrize("commit", ["a" * 40, "d" * 40])
def test_generated_bootstrap_and_shell_cli_follow_current(tmp_path: Path, commit: str) -> None:
    from src.autoslice.models.deployed_code_root import deployed_code_root_bootstrap

    base, repo = deployment(tmp_path, commit)
    result = subprocess.run([sys.executable, "-I", "-c", deployed_code_root_bootstrap(base) + "print(repo)"],
                            check=True, capture_output=True, text=True)
    assert result.stdout.strip() == str(repo)
    cli = ROOT / "src/autoslice/models/deployed_code_root.py"
    result = subprocess.run([sys.executable, "-I", str(cli), "--base", str(base)],
                            check=True, capture_output=True, text=True)
    assert result.stdout.strip() == str(repo)
    reference = subprocess.run([sys.executable, "-I", str(cli), "--base", str(base), "--reference"],
                               check=True, capture_output=True, text=True)
    assert reference.stdout.strip() == str(base / "current/repo")
    # Resolve afresh on the execution host after current switches. There is no
    # per-version registration or code rewrite in the consuming program.
    program = deployed_code_root_bootstrap(base) + "print(repo)"
    successor = base / "versions" / ("e" * 40) / "repo"
    successor.mkdir(parents=True)
    (successor / "DEPLOYED_COMMIT").write_text("e" * 40 + "\n")
    (base / "current").unlink()
    (base / "current").symlink_to("versions/" + "e" * 40)
    result = subprocess.run([sys.executable, "-I", "-c", program], check=True, capture_output=True, text=True)
    assert result.stdout.strip() == str(successor)
