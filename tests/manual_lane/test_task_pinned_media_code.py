"""One task reads one version of the code, the media-side tools included (admin 12-06).

Relation: every code path a task names on the media host (layout.remote_repo and what derives from it: preflight's repo
checks, the tools' MANUAL_LANE_REMOTE_REPO, the cover font shipped in the repo, the generated remote bootstrap) is the
versions/<sha>/repo the task itself runs from, not `current/repo`.  Witness (D2 sandbox, 12-06): a lane pinned to
versions/<A> started a media-side tool through current/repo after a deployment moved `current` to <B>; the tool
re-pinned and stopped with RUNTIME_VERSION_CHANGED_WITHIN_TASK.
"""
from __future__ import annotations

import ast
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from fakes import FakeRemote

from src.autoslice.models import deployed_code_root as dcr
from src.autoslice import runtime_code_lease
from src.autoslice.manual_lane import layout as layout_mod
from src.autoslice.manual_lane import preflight as pf
from src.autoslice.manual_lane.adapters import RemoteResult

ROOT = Path(__file__).resolve().parents[2]
SHA_A, SHA_B = "a" * 40, "b" * 40


def _version(base: Path, sha: str) -> Path:
    repo = base / "versions" / sha / "repo"
    repo.mkdir(parents=True)
    (repo / "DEPLOYED_COMMIT").write_text(sha + "\n", encoding="utf-8")
    (repo / "DEPLOYED_MANIFEST.json").write_text("{}", encoding="utf-8")
    return repo


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A media host with versions A and B, `current` -> A (the lane starts), this process not (yet) running from either."""
    base = tmp_path / "autoslice"
    repos = {"A": _version(base, SHA_A), "B": _version(base, SHA_B)}
    (base / "current").symlink_to(f"versions/{SHA_A}")
    monkeypatch.setenv("MANUAL_LANE_AUTOSLICE_BASE", str(base))
    monkeypatch.delenv(runtime_code_lease.VERSION_ENV, raising=False)
    monkeypatch.setattr(dcr, "_EXECUTING_REPO", ROOT)            # a development checkout until a test starts a task
    layout_mod.layout.cache_clear()
    yield base, repos
    layout_mod.layout.cache_clear()


def start_task_from(monkeypatch, repo: Path) -> None:
    """The lane process starts from `repo` (Path(__file__).resolve() is the physical version even through current/)."""
    monkeypatch.setattr(dcr, "_EXECUTING_REPO", repo.resolve())
    layout_mod.layout.cache_clear()


def deploy_switches_current(base: Path) -> None:
    (base / "current").unlink()
    (base / "current").symlink_to(f"versions/{SHA_B}")


def test_witness_media_tools_follow_the_pinned_version_not_current(host, monkeypatch):
    base, repos = host
    start_task_from(monkeypatch, repos["A"])
    monkeypatch.setenv(runtime_code_lease.VERSION_ENV, str(repos["A"]))     # what pin_version set at the lane's start
    deploy_switches_current(base)
    lay = layout_mod.load_layout()
    assert lay.remote_repo == str(repos["A"])
    # the old definition, f"{autoslice_base}/current/repo", is now version B: the tool would re-pin and stop
    old = base / "current" / "repo"
    assert old.resolve() == repos["B"].resolve()
    with pytest.raises(RuntimeError, match="RUNTIME_VERSION_CHANGED_WITHIN_TASK"):
        runtime_code_lease.pin_version(old)
    assert Path(lay.remote_repo).resolve() == Path(runtime_code_lease.os.environ[runtime_code_lease.VERSION_ENV]).resolve()


def test_unseen_member_preflight_checks_the_pinned_repo(host, monkeypatch):
    base, repos = host
    start_task_from(monkeypatch, repos["A"])
    deploy_switches_current(base)
    bodies: list[str] = []

    def script(name, body, remote):
        bodies.append(body)
        keys = [line.split("echo PF ")[1].split()[0] for line in body.splitlines() if "echo PF " in line]
        return RemoteResult(0, "".join(f"PF {k} OK\n" for k in keys), "")

    pf.preflight(FakeRemote(on_script=script))
    text = "\n".join(bodies)
    assert shlex.quote(str(repos["A"])) in text
    assert "current/repo" not in text


def test_unseen_member_cover_font_shipped_in_the_repo(host, monkeypatch):
    base, repos = host
    start_task_from(monkeypatch, repos["A"])
    monkeypatch.setenv("MANUAL_LANE_COVER_FONT", "assets/fonts/x.ttf")
    deploy_switches_current(base)
    assert layout_mod.load_layout().cover_font == f"{repos['A']}/assets/fonts/x.ttf"


def test_unseen_member_generated_remote_bootstrap_resolves_the_pinned_version(host, monkeypatch):
    base, repos = host
    start_task_from(monkeypatch, repos["A"])
    deploy_switches_current(base)
    run = lambda text: subprocess.run([sys.executable, "-I", "-c", text + "print(repo)"], capture_output=True, text=True)
    assert run(dcr.deployed_code_root_bootstrap(base)).stdout.strip() == str(repos["B"])      # the published pointer: deployment/admin
    assert run(dcr.task_code_root_bootstrap(base)).stdout.strip() == str(repos["A"])         # a task's own tools


def test_control_a_production_task_started_from_current_keeps_what_current_named_then(host, monkeypatch):
    base, repos = host
    start_task_from(monkeypatch, base / "current" / "repo")             # resolves to version A at start
    assert layout_mod.load_layout().remote_repo == str(repos["A"])
    deploy_switches_current(base)
    assert layout_mod.load_layout().remote_repo == str(repos["A"])      # a new production task would take B
    start_task_from(monkeypatch, base / "current" / "repo")
    assert layout_mod.load_layout().remote_repo == str(repos["B"])


def test_control_a_development_checkout_or_controller_is_unchanged(host):
    base, _ = host
    assert layout_mod.load_layout().remote_repo == f"{base}/current/repo"
    assert dcr.task_code_root_reference(base) == dcr.deployed_code_root_reference(base)
    assert dcr.task_code_root_bootstrap(base) == dcr.deployed_code_root_bootstrap(base)


def test_control_a_version_of_another_base_is_not_this_hosts_tree(host, monkeypatch, tmp_path):
    base, _ = host
    other = _version(tmp_path / "elsewhere", SHA_A)
    start_task_from(monkeypatch, other)
    assert layout_mod.load_layout().remote_repo == f"{base}/current/repo"


# ----- guard: a code path on the media host is never spelled through `current` in task code ------------------------------
# (file, matches): the places where `current` is the point.  Deployment, installation and the scheduled jobs publish and
# follow the pointer on purpose; they are not part of a task.
CURRENT_ALLOWED = {
    "src/autoslice/models/deployed_code_root.py": 1,            # the pointer's own definition (deployed_code_root_reference)
    "src/autoslice/scheduled_crawlers.py": 1,            # systemd unit text: a timer job follows the published pointer
    "src/autoslice/runtime_gc.py": 1,                    # GC protection reads the profiles of the deployed pointer
    "src/autoslice/manual_lane/layout.py": 1,            # profile_guard: the same GC protection
    "scripts/_export_oss_policy_blocks.py": 1,           # text of the deploy script the public snapshot exports (DEFAULT_HOLD_RELEASE_CLI)
    "scripts/install_oci3_crawler_timers.py": 1,         # installer: the timers it installs follow the published pointer
    "scripts/lib/deleter_preview_remote.py": 1,          # deploy preview probe: inspects the published pointer before switching current
    #                                                      from the published pointer; the code root itself comes from deployed_code_root
}
_CURRENT_TEXT = re.compile(r"(?<![A-Za-z0-9_])current/(?:repo|runtime-code-lease)")


def _current_spellings(path: Path) -> int:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
                  and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    found = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            found += len(_CURRENT_TEXT.findall(node.value))
        elif (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)                  # <base> / "current" / "repo"
              and isinstance(node.right, ast.Constant) and node.right.value == "repo"
              and isinstance(node.left, ast.BinOp) and isinstance(node.left.right, ast.Constant)
              and node.left.right.value == "current"):
            found += 1
    return found


def test_no_task_code_names_a_media_code_path_through_current():
    files = [*(ROOT / "src").rglob("*.py"), *(ROOT / "assets/manual_lane/remote").rglob("*.py"),
             *(ROOT / "scripts").rglob("*.py")]
    found = {str(p.relative_to(ROOT)): n for p in files if (n := _current_spellings(p))}
    assert found == CURRENT_ALLOWED, (
        "a media-side code path must come from layout.remote_repo / deployed_code_root.task_code_root_reference, "
        f"not be spelled through `current`: {found}")


# deployed_code_root_bootstrap( (the published pointer) belongs to the definition itself and to the callers below.
BOOTSTRAP_ALLOWED = {
    "src/autoslice/models/deployed_code_root.py": "the definition (task_code_root_bootstrap builds on it)",
    "scripts/llm_via_runtime_cpa_ssh.py": "resolves the runtime named in the request, which is already pinned",
    "scripts/_export_oss_policy.py": "exporter policy table holding test source text to strip from the snapshot, not a call",
}


def test_remote_bootstraps_in_task_code_are_the_task_pinned_one():
    """src/ and scripts/ code that runs a task's program on the host uses task_code_root_bootstrap; the published-pointer
    deployed_code_root_bootstrap stays with the callers listed (administration, request-driven bridges, measurements)."""
    users = {str(p.relative_to(ROOT)) for top in ("src", "scripts") for p in (ROOT / top).rglob("*.py")
             if "deployed_code_root_bootstrap(" in p.read_text(encoding="utf-8")}
    assert users == set(BOOTSTRAP_ALLOWED), users
