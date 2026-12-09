"""GPT-6 migration must not reuse a different model/effort's judgment."""

import json
import os
from pathlib import Path
import subprocess

from src.autoslice import llm_client
from src.autoslice.cpa_runtime import build_cpa_qa_command


def test_qa_factory_uses_sol_without_gpt5_or_astra_fallback():
    cmd = build_cpa_qa_command(
        Path("/unused"),
        load_env_file=lambda _: {"CPA_BASE_URL": "https://example.invalid/v1"},
        environment={},
    )
    assert "--model gpt-6.2-sol" in cmd
    assert "--fallback-model" not in cmd
    assert "gpt-5" not in cmd
    assert "gpt-6-astra" not in cmd


def test_stale_gpt5_and_unsupported_none_fail_before_credentials(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts/llm_via_cpa.sh"
    env = dict(os.environ)
    env.pop("CPA_API_KEY", None)
    for model, effort in [
        ("gpt-5.6-sol", "low"),
        ("gpt-5.5", "medium"),
        ("gpt-6-sol", "none"),
        ("gpt-6.1-sol", "none"),
        ("gpt-6.2-sol", "none"),
    ]:
        result = subprocess.run(
            [
                "bash",
                str(script),
                str(tmp_path / "prompt"),
                str(tmp_path / "output"),
                model,
                effort,
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 2
        assert "missing" not in result.stderr
        assert not (tmp_path / "output").exists()


def test_factory_cache_identity_contains_model_effort_but_not_secret():
    call = llm_client.build_llm_call(
        llm_client.LlmConfig(
            transport="command",
            command_template="bash scripts/llm_via_cpa.sh {prompt_file} {completion_file} 'gpt-6-sol' low 1",
            command_child_env={"CPA_API_KEY": "never-print-this-key"},
        )
    )
    identity = call.cpa_cache_identity
    assert identity["models"] == ["gpt-6-sol"]
    assert identity["effort"] == "low"
    assert "never-print" not in json.dumps(identity)


def test_default_cache_identity_matches_wrapper_default():
    call = llm_client.build_llm_call(
        llm_client.LlmConfig(
            transport="command",
            command_template="bash scripts/llm_via_cpa.sh {prompt_file} {completion_file}",
            command_child_env={},
        )
    )
    assert call.cpa_cache_identity == {
        "transport": "cpa_command",
        "models": ["gpt-6.2-sol"],
        "effort": "medium",
    }


def test_unconfigured_direct_model_has_no_cache_identity():
    call = llm_client.build_llm_call(llm_client.LlmConfig(transport="direct"))
    assert call.cpa_cache_identity is None


def test_production_source_has_no_implicit_astra_route():
    root = Path(__file__).resolve().parents[1]
    allowed_historical_tools = {
        root / "src/autoslice/cpa_model_ladder.py",
        # The exporter removes a literal historical authorization fixture;
        # that recorded model name is not a provider route.
        root / "scripts/_export_oss_policy.py",
    }
    offenders = []
    for base in (root / "src/autoslice", root / "scripts"):
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".sh"}:
                continue
            if path in allowed_historical_tools:
                continue
            if "gpt-6-astra" in path.read_text(encoding="utf-8", errors="replace"):
                offenders.append(str(path.relative_to(root)))
    assert offenders == []


def test_wrapper_and_probe_use_separate_cost_aware_defaults():
    root = Path(__file__).resolve().parents[1]
    wrapper = (root / "scripts/llm_via_cpa.sh").read_text(encoding="utf-8")
    assert 'cpa_model_ladder.py' in wrapper
    assert "automatic Astra escalation" in wrapper
