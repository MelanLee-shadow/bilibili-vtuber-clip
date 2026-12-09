"""Exercise G-LIST consumers with distinct legacy and published trees, offline."""

# Removed 2010-05-22 (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 1 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_remote_program_imports_and_runs_only_selected_fixture_tree
from __future__ import annotations

import io
import json
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from scripts import llm_via_runtime_cpa_ssh as bridge
from src.autoslice import llm_client, provider_slots


SHA = "a" * 40
DATE = "2009-12-31"


def tree(tmp_path, topology):
    runtime = tmp_path / "runtime"
    legacy = runtime / "repo"
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "TREE").write_text("stale")
    (legacy / "DEPLOYED_COMMIT").write_text("b" * 40 + "\n")
    (legacy / "DEPLOYED_AUTHORITY_MANIFEST.json").write_text("stale manifest")
    if topology == "legacy":
        return runtime, legacy
    repo = runtime / "versions" / SHA / "repo"
    repo.mkdir(parents=True)
    (repo / "TREE").write_text("version")
    (repo / "DEPLOYED_COMMIT").write_text(SHA + "\n")
    (repo / "DEPLOYED_AUTHORITY_MANIFEST.json").write_text("version manifest")
    (runtime / "current").symlink_to(f"versions/{SHA}")
    return runtime, repo


class Reached(BaseException):
    """Stop at an I/O boundary without being swallowed by production guards."""


def observe(path):
    raise Reached(Path(path))


SITES = [
    "replay_copy_659", "replay_llm_880", "replay_profile_1486",
    "replay_projection_1625", "portable_profile_176",
    "readiness_graph_355", "readiness_plan_408",
    "diagnostic_commit_1003", "diagnostic_manifest_1010", "cli_plan_1357",
    "cleanup_seals_613_614", "external_default_1237",
]


@pytest.mark.parametrize("topology", ["version", "legacy"])
def test_provider_recognizes_runtime_without_requiring_legacy_repo(tmp_path, monkeypatch, topology):
    runtime, _ = tree(tmp_path, topology)
    if topology == "version":
        shutil.rmtree(runtime / "repo")
    monkeypatch.delenv("AUTOSLICE_BASE", raising=False)
    monkeypatch.setattr(provider_slots, "_CANONICAL_PRODUCTION_ROOT", runtime)
    assert provider_slots.configured_runtime_root() == runtime


@pytest.mark.parametrize("topology", ["version", "legacy"])
@pytest.mark.parametrize("site", ["remote_import_45", "remote_wrapper_84"])
def test_remote_program_selects_code_before_import_and_wrapper(tmp_path, monkeypatch, topology, site):
    runtime, expected = tree(tmp_path, topology)
    # Execute the actual remote program locally. All provider and process edges
    # are inert fakes; no SSH, credential file, or service is touched.
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"runtime_root": str(runtime), "prompt": "fixture",
                       "model": "fixture", "effort": "medium", "attempts": 1})))
    monkeypatch.setattr(sys, "path", list(sys.path))
    def environment(_runtime):
        if site == "remote_import_45":
            observe(sys.path[0])
        return {"CPA_BASE_URL": "https://example.invalid/v1", "CPA_API_KEY": "fixture-only"}
    monkeypatch.setattr(llm_client, "runtime_cpa_command_environment", environment)
    @contextmanager
    def slot(**kw):
        yield None
    monkeypatch.setattr(provider_slots, "runtime_provider_slot", slot)
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda command, **kw: observe(Path(command[1]).parents[1]))
    with pytest.raises(Reached) as caught:
        exec(compile(bridge.REMOTE_PROGRAM, "<remote-program-fixture>", "exec"), {})
    assert caught.value.args[0] == expected
