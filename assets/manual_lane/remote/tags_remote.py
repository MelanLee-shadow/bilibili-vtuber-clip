#!/usr/bin/env python3
"""tags_remote.py TITLE_FILE SRT OUT_JSON [READING_JSON] : upload tags through the repo's generate_upload_tags (content layer on CPA).
READING_JSON is the title chain's reading of the clip (step 6's `understanding`, cut down by step7_tags.reading_of).
Run with a credential environment prepared by the media-host wrapper. The repo is read-only."""
import hashlib
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
REPO_ENV = "MANUAL_LANE_REMOTE_REPO"   # the deployed repo, set by the lane (adapters.remote_python)
sys.path.insert(0, os.environ[REPO_ENV])
from scripts.suggest_upload_tags import (
    LlmConfig, build_llm_call, cpa_call_timeout_seconds, cpa_command_template, generate_upload_tags,
)
from src.autoslice import provider_failure_class as pfc


def local_tag_call():
    if os.geteuid() == 0 or os.environ.get("MANUAL_LANE_LOCAL_USER") != "1":
        return None
    # This process receives either same-user private credentials or credentials
    # already loaded by the user who invoked the lane on this host.
    child_env = os.environ.copy()
    child_env.setdefault("AUTOSLICE_PYTHON", sys.executable)
    endpoint, api_key, _cred_src = pfc.resolve_api_credentials(child_env)
    if not endpoint or not api_key:
        raise SystemExit("local tag tool requires CPA_BASE_URL/CPA_API_KEY, GEMINI_API_KEY, or OPENAI_API_KEY")
    call = build_llm_call(LlmConfig(transport="command", command_template=cpa_command_template(),
                                   timeout_seconds=cpa_call_timeout_seconds(),
                                   runtime_root=child_env.get("AUTOSLICE_BASE") or None, command_child_env=child_env))
    call.provider_runtime_binding = {"provider_transport": "cpa_command",  # type: ignore[attr-defined]
                                     "provider_endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest()}
    return call


title = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
reading = json.loads(Path(sys.argv[4]).read_text(encoding="utf-8")) if len(sys.argv) > 4 else None
out = generate_upload_tags(title, Path(sys.argv[2]), reading=reading, llm_call=local_tag_call())
Path(sys.argv[3]).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print("status", out.get("status"), "final_tags", len(out.get("final_tags") or []))
