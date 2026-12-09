"""Real call points with recorded providers; queued for OCI3, never API inference."""
import json
from pathlib import Path

import pytest

from src.autoslice import finding_closure_shell as shell
from src.autoslice.finding_closure_ports import RetainedObject
from src.autoslice.completed_review_checkpoint import ruling_response
from src.autoslice.cpa_model_ladder import CPA_MODEL_LADDER


def router(tmp_path,monkeypatch,behavior):
    from src.autoslice import producer_final_review_transport as transport
    calls=[]
    def factory(*,runtime,effort,model=CPA_MODEL_LADDER[0],exact_model=False):
        def call(prompt):
            calls.append((model,prompt))
            return behavior(model,prompt)
        call.cpa_cache_identity={'transport':'recorded','models':[model],'effort':effort}
        call.provider_runtime_binding={'provider_transport':'recorded','provider_credential_source':'recorded-owner'}
        call.completed_review_root=tmp_path/'canonical'
        call.pinned_model_route=exact_model  # Recorded routes still consume the actual pin ABI.
        return call
    monkeypatch.setenv('AUTOSLICE_FINAL_REVIEW_MODE','per_finding')
    monkeypatch.setattr(transport,'_local_runtime_call',factory)
    result=transport.build_final_review_llm_call(runtime_root=tmp_path,runtime_ssh_host='localhost')
    assert isinstance(result,shell.FinalReviewCall)
    return result,calls


def ask(call,finding,inputs):
    with shell.ruling_capture(call,finding) as capture:
        raw,hit=ruling_response(stage='proposal-rebuild',prompt='recorded proposal question',
            llm_call=call,inputs=inputs,parser_path=Path(__file__))
    return raw,hit,capture


def drop_case():
    import hashlib
    current = "咳咳"
    base_sha256 = hashlib.sha256(current.encode("utf-8")).hexdigest()
    srt_text = (
        "1\n00:00:00,000 --> 00:00:01,000\n咳咳\n\n"
        "2\n00:00:02,000 --> 00:00:03,000\n保留下一句\n"
    )
    witness_request_sha256 = "a" * 64
    finding = {
        "cue_index": 1,
        "base_text_sha256": base_sha256,
        "proposed_full_cue": "",
        "repair_class": "acoustic_drop_cue",
        "exact_release_adjudication": {
            "schema_version": "subtitle-span-adjudication.v1",
            "status": "OBSERVED",
            "decision_authority": "CPA_JUDGE",
            "witness_authority": "EVIDENCE_ONLY",
            "repaired": True,
            "timing_immutable": True,
            "policy_branch": "CPA_JUDGE_APPLY_INAUDIBLE_DROP_CUE",
            "mutation_authority": {
                "schema_version": (
                    "subtitle-correction-mutation-authority.v1"
                ),
                "status": "PASS",
                "basis": "CPA_EXPLICIT_INAUDIBLE_DROP",
            },
            "request": {
                "schema_version": (
                    "subtitle-span-acoustic-check-request.v1"
                ),
                "request_sha256": "f" * 64,
                "base_text_sha256": base_sha256,
                "current_cue": current,
                "proposed_cue": "",
                "repair_class": "acoustic_drop_cue",
            },
            "verdict": {
                "schema_version": "subtitle-span-acoustic-witness.v1",
                "status": "OBSERVED",
                "request_sha256": witness_request_sha256,
                "target_audible": False,
            },
            "witness_judge": {
                "decision_authority": "CPA_JUDGE",
                "witness_authority": "EVIDENCE_ONLY",
                "selected_action": "DROP_CUE",
                "selected_repair_class": "acoustic_drop_cue",
                "selected_target_cue": "",
                "judge": {
                    "schema_version": "acoustic-witness-adjudication.v1",
                    "status": "JUDGED",
                    "choice": "DROP",
                    "prompt_sha256": "b" * 64,
                    "completion_sha256": "c" * 64,
                    "check_request_sha256": "f" * 64,
                    "decision_contract": (
                        "inaudible-current-proposed-drop.v1"
                    ),
                    "choice_set": ["CURRENT", "DROP", "PROPOSED"],
                }
            },
            "drop_authority": {
                "schema_version": (
                    "subtitle-cpa-inaudible-drop-authority.v1"
                ),
                "status": "PASS",
                "decision_authority": "CPA_JUDGE",
                "choice": "DROP",
                "decision_contract": "inaudible-current-proposed-drop.v1",
                "original_request_sha256": "sha256:" + "f" * 64,
                "effective_drop_request_sha256": "sha256:" + "f" * 64,
                "original_witness_request_sha256": (
                    "sha256:" + witness_request_sha256
                ),
                "effective_witness_request_sha256": (
                    "sha256:" + witness_request_sha256
                ),
                "judge_prompt_sha256": "sha256:" + "b" * 64,
                "judge_completion_sha256": "sha256:" + "c" * 64,
                "target_audible": False,
                "timing_immutable": True,
            },
        },
    }

    return srt_text,finding


def test_real_provider_429_diagnostics_shrink_and_respect_retry_after():
    from src.autoslice.llm_client import LlmCallError
    controller=shell.ProviderController(clock=lambda:100.0)
    selected=shell.Route('recorded','text',RetainedObject.from_value({'models':['recorded']}),'recorded-key')
    controller.acquire(selected)
    failure=LlmCallError('recorded quota signal',provider_diagnostics={
        'provider_http_status':429,'provider_retry_after_seconds':7})
    controller.finish(selected,shell._feedback(failure))
    assert controller.windows[('recorded','text')].limit==10
    assert controller.windows[('recorded','text')].retry_at==107


def test_shared_audio_admission_hook_is_nested_once_and_uses_structured_feedback(monkeypatch):
    controller=shell.ProviderController(clock=lambda:10.0)
    from src.autoslice import provider_admission as admission_owner
    monkeypatch.setattr(admission_owner,'PROVIDER_CONTROLLER',controller)
    with shell.provider_admission('recorded','audio') as report:
        with shell.provider_admission('recorded','audio'):
            assert controller.windows[('recorded','audio')].inflight==1
        report([{'provider_diagnostics':{'provider_http_status':429,'provider_retry_after_seconds':3}}])
    assert controller.windows[('recorded','audio')].limit==10
    assert controller.windows[('recorded','audio')].retry_at==13
    assert controller.windows[('recorded','audio')].inflight==0


@pytest.mark.parametrize('exact',[False,True])
def test_exact_model_bridge_is_opt_in_and_uses_original_ssh_transport(tmp_path,monkeypatch,exact):
    from types import SimpleNamespace
    from scripts import llm_via_runtime_cpa_ssh as bridge
    seen=[]
    prompt=tmp_path/'prompt';prompt.write_text('recorded question')
    def fake_run(command,**kwargs):
        seen.append((command,json.loads(kwargs['input'])))
        return SimpleNamespace(returncode=0,stdout=json.dumps({'status':'PASS','completion':'original',
            'diagnostics':{'provider_transport':'recorded'}}),stderr='')
    monkeypatch.setattr(bridge.subprocess,'run',fake_run)
    bridge.run_bridge(prompt_file=prompt,completion_file=tmp_path/'completion',ssh_host='recorded',
        runtime_root=tmp_path/'runtime',model=CPA_MODEL_LADDER[0],effort='medium',attempts=1,exact_model=exact)
    command,request=seen[0]
    assert command[:len(bridge.SSH_PREFIX)]==bridge.SSH_PREFIX
    assert request.get('exact_model',False) is exact
    if not exact:assert 'exact_model' not in request
    assert (tmp_path/'completion').read_text()=='original'
    # The real remote program forwards only an explicit opt-in argv flag.
    import ast
    tree=ast.parse(bridge.REMOTE_PROGRAM)
    dispatches=[n for n in ast.walk(tree) if isinstance(n,ast.Call)
        and isinstance(n.func,ast.Attribute) and n.func.attr=='run']
    assert any('--exact-model' in ast.unparse(n.args[0]) for n in dispatches)


def test_exact_model_pin_rejects_chains_before_a_bridge_dispatch(tmp_path,monkeypatch):
    from scripts import llm_via_runtime_cpa_ssh as bridge
    from src.autoslice.cpa_model_ladder import resolve_models
    assert resolve_models(CPA_MODEL_LADDER[0])==CPA_MODEL_LADDER
    assert resolve_models(CPA_MODEL_LADDER[0],exact_model=True)==CPA_MODEL_LADDER[:1]
    prompt=tmp_path/'prompt';prompt.write_text('question')
    calls=[]
    monkeypatch.setattr(bridge.subprocess,'run',lambda *_a,**_k:calls.append(1))
    for model in ('', ' '.join(CPA_MODEL_LADDER),'unknown'):
        with pytest.raises(ValueError,match='CPA_EXACT_MODEL_REQUIRES_ONE_CANONICAL_MODEL'):
            bridge.run_bridge(prompt_file=prompt,completion_file=tmp_path/'completion',ssh_host='recorded',
                runtime_root=tmp_path/'runtime',model=model,effort='medium',attempts=1,exact_model=True)
    assert not calls and not (tmp_path/'completion').exists()
