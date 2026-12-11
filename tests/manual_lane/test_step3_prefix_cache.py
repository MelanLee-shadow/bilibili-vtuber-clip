"""Prefix-cache routing through the ordinary CPA client without a provider request."""

import hashlib
import json
import shlex

import pytest

from assets.manual_lane.remote import cpa_text
from fakes import FakeRemote, make_ctx
from src.autoslice.manual_lane import adapters, step_io
from test_cpa_completeness import _Resp, _stream


@pytest.mark.parametrize("model", ["gpt-6.2-sol", "gemini-4-neon"])
def test_only_wire_routing_metadata_changes_and_terminal_remains_replayable(tmp_path, monkeypatch, model):
    sent = []

    def respond(request, timeout):
        sent.append(request)
        return _Resp(_stream("complete"))

    monkeypatch.setenv("CPA_BASE_URL", "https://relay.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", respond)
    prompt = tmp_path / "prompt"
    prompt.write_bytes("合成问题\n保留  空格\n".encode())
    route = "vtuber-s3-fixture"
    for name, routing in (("baseline", []), ("routed", ["--cache-key", route])):
        root = tmp_path / name
        root.mkdir()
        out = root / "answer.json"
        args = [str(prompt), str(out), "--model", model, "--effort", "high", "--max-tokens", "32768",
                "--stream", "--journal-dir", str(root / "journal")]
        assert cpa_text.main(args + routing) == 0
        out.unlink()  # Only the journal's terminal answer remains. It is valid even across a route change.
        assert cpa_text.main(args + ["--cache-key", "other-route"]) == 0

    baseline, routed = sent
    before, after = json.loads(baseline.data), json.loads(routed.data)
    assert after.pop("prompt_cache_key", None) == (route if model.startswith("gpt-") else None)
    assert before == after == {"model": model, "input": prompt.read_text(), "reasoning": {"effort": "high"},
                               "max_output_tokens": 32768, "stream": True}
    before_headers, after_headers = dict(baseline.header_items()), dict(routed.header_items())
    assert after_headers.pop("Session-id") == route
    assert before_headers == after_headers and baseline.full_url == routed.full_url
    assert baseline.full_url.endswith("/responses") and baseline.get_method() == routed.get_method() == "POST"


def test_ssh_adapter_preserves_prompt_bytes_and_logical_id():
    prompt, model, route = "合成问题\r\n两格  留着", "gpt-6.2-sol", "route space's value"
    wire = (prompt + "\n").replace("\r\n", "\n")

    def run(name, _body, _remote):
        if name == "cpa-read-agentb-004":
            answer = {"complete": True, "text": "{}", "model": model, "effort": "high", "stream": True,
                      "prompt_sha256": hashlib.sha256(wire.encode()).hexdigest()}
            return adapters.RemoteResult(0, json.dumps(answer), "")
        return adapters.RemoteResult(0, "", "")

    remote = FakeRemote(on_script=run)
    judge = adapters.SshCpaJudge(remote)
    scripts = []
    for key in (None, route):
        record = judge.ask(call_id="agentb-004", prompt_text=prompt, model=model, effort="high",
                           remote_dir="/r/clip", cache_key=key)
        assert record["rc"] == 0
        scripts.append(remote.scripts[-2][1])

    def command(script):
        wrapper = next(line for line in script.splitlines() if " --logical-id " in line)
        return shlex.split(shlex.split(wrapper)[-1])

    before, after = (command(script) for script in scripts)
    cache_flag = after.index("--cache-key")
    assert after[cache_flag:cache_flag + 2] == ["--cache-key", route]
    del after[cache_flag:cache_flag + 2]
    assert before == after
    for script in scripts:
        assert script.split("<<'MANUAL_LANE_PROMPT_EOF'\n", 1)[1].split("\nMANUAL_LANE_PROMPT_EOF", 1)[0] == prompt


def test_legacy_adapter_and_existing_whole_answer_cache(tmp_path):
    prompts = []

    class LegacyJudge:
        def ask(self, *, call_id, prompt_text, model, effort, remote_dir):
            prompts.append(prompt_text)
            return {"rc": 0, "response_text": "{}"}

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=LegacyJudge())
    assert step_io._ask_cpa(ctx, "older", "same", purpose="subtitle-agent")["rc"] == 0
    assert step_io._ask_cpa(ctx, "replay", "same", purpose="subtitle-agent", cache_key="route")["cached"]
    assert step_io._ask_cpa(ctx, "fresh", "changed", purpose="subtitle-agent", cache_key="other")["rc"] == 0
    assert prompts == ["same", "changed"]
