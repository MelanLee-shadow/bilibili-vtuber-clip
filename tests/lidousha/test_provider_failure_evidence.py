"""2009-12-24 provider 失败保真与归类。

事故实况：8/7 四条复活件同批 ``provider_transient`` 全灭，盘上只留一个
``"detail": "LlmCallError"``——既看不出是 429 配额、503/408 服务故障还是 400
请求被拒，也就无从判断"该等"还是"该换 key"。取证靠去上游 nginx/CLIProxyAPI
的日志与 usage 库反查（三把 ChatGPT OAuth 凭据同时 usage_limit_reached，流量
落到次级 leg 后 400/408/5xx 混着来）。这些用例把"回执自带诊断"变成契约。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.autoslice import provider_failure as pf
from src.autoslice.llm_client import LlmCallError

_auditor_unavailable_discovery = pf.auditor_unavailable_discovery


BRIDGE_CASCADE = (
    "llm command failed rc=1: "
    "[cpa] model=gpt-5.6-sol attempt=1 http=503 curl_exit=22 "
    "empty_completion=0 result=failed\n"
    "[cpa] model=gpt-5.5 attempt=1 http=408 curl_exit=22 "
    "empty_completion=0 result=failed\n"
    "CPA /responses failed on all models: gpt-5.6-sol gpt-5.5 gpt-5.4"
)


def test_detail_keeps_the_bridge_cascade_bounded():
    exc = LlmCallError(BRIDGE_CASCADE)
    detail = pf.provider_failure_detail(exc)

    assert "http=503" in detail
    assert "http=408" in detail
    assert "failed on all models" in detail


def test_detail_truncation_keeps_the_decisive_tail():
    exc = LlmCallError("x" * 5000 + "failed on all models: a b c")
    detail = pf.provider_failure_detail(exc, limit=200)

    assert len(detail) == 201  # ellipsis + limit
    assert detail.startswith("…")
    assert detail.endswith("failed on all models: a b c")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("[cpa] http=503", pf.SERVICE),
        ("[cpa] http=408", pf.SERVICE),
        ("[cpa] http=500", pf.SERVICE),
        ("llm command timed out after 600s", pf.SERVICE),
        ("llm command wrote an empty completion", pf.SERVICE),
        ("[cpa] http=429", pf.QUOTA),
        ('{"type":"usage_limit_reached"}', pf.QUOTA),
        ("RESOURCE_EXHAUSTED", pf.QUOTA),



        ("[cpa] http=400 upstream_code=group_capability_unavailable", pf.SERVICE),
        ("[cpa] http=400 当前分组不支持本次请求所需能力", pf.SERVICE),
        ("[cpa] http=400 The current group does not support the capability", pf.SERVICE),
        # 不带分组字样的 400/403 照旧是确定性拒绝。
        ("[cpa] http=400", pf.REJECTED),
        ("[cpa] http=403", pf.REJECTED),
        ("[cpa] http=422", pf.REJECTED),
        ("", pf.UNKNOWN),
        ("something entirely unclassifiable", pf.UNKNOWN),
    ],
)
def test_provider_class_is_derived_from_the_preserved_text(text, expected):
    assert pf.classify_provider_failure(text) == expected


def test_quota_outranks_a_rejection_in_the_same_cascade():
    """8/10 的真实形状：主 leg 配额耗尽 → 次级 leg 用 400 拒掉。

    这条级联的正确读法是"等配额窗口/换 key"，不是"请求本身写错了"。
    """

    cascade = (
        "[cpa] model=gpt-5.6-sol attempt=1 http=429 curl_exit=22\n"
        "[cpa] model=gpt-5.5 attempt=1 http=400 curl_exit=22"
    )

    assert pf.classify_provider_failure(cascade) == pf.QUOTA
    assert pf.provider_failure_status_codes(cascade) == [400, 429]


def test_group_capability_cascade_reads_as_service_not_rejected():
    """桥接层真实 stderr 形状：分组抽签 400 归 service（该等/会自己好）。

 2009-12-24 free 直打 CPA 实测：单次失败率 ~15–17%，与 payload 大小无关
 （0B 失败而 2000B 成功，非单调）、与模型无关（sol 5/6、gpt-5.5 5/6、
 gpt-5.4 6/6）。归成 ``rejected`` 会让上层把一次抽签失败误读成"请求本身写
 错了"而停止重试。根治是 公开规则裁定 #8 的 oracle 侧分组修复。
 """

    cascade = (
        "[cpa] model=gpt-5.6-sol attempt=1 http=400 curl_exit=22 "
        "empty_completion=0 body_bytes=2317 result=failed "
        "upstream_code=group_capability_unavailable\n"
        "CPA /responses failed 1x on gpt-5.6-sol, trying next model"
    )

    assert pf.classify_provider_failure(cascade) == pf.SERVICE
    assert pf.provider_failure_status_codes(cascade) == [400]
    assert pf.describe_provider_failure(cascade) == {
        "provider_class": pf.SERVICE,
        "provider_status_codes": [400],
    }


def test_quota_still_outranks_a_group_capability_cascade():
    """precedence 不变：quota > service > rejected。

    8/10 的级联形状是"主 leg 配额耗尽 → 流量落到次级 leg → 分组抽签 400"。
    分组 400 现在归 service，但只要级联里出现过配额信号，正确读法仍然是
    "等窗口/换 key"，不能被 service 顶掉。
    """

    cascade = (
        "[cpa] model=gpt-5.6-sol attempt=1 http=429 curl_exit=22 result=failed\n"
        "[cpa] model=gpt-5.5 attempt=1 http=400 curl_exit=22 result=failed "
        "upstream_code=group_capability_unavailable"
    )

    assert pf.classify_provider_failure(cascade) == pf.QUOTA
    assert pf.provider_failure_status_codes(cascade) == [400, 429]


def test_group_capability_label_survives_the_failure_evidence_roundtrip():
    """一路走到 state 上的 ``failure_provider_class`` 也必须是 service。"""

    detail = (
        "[cpa] model=gpt-5.6-sol attempt=3 http=400 curl_exit=22 result=failed "
        "upstream_code=group_capability_unavailable"
    )
    evidence = {"discovery": {"provider_detail": detail}}

    assert pf.provider_failure_label(evidence) == {
        "failure_provider_class": pf.SERVICE,
        "failure_provider_status_codes": [400],
    }


def test_legacy_curl_surface_is_still_parsed():
    legacy = "curl: (22) The requested URL returned error: 503"

    assert pf.provider_failure_status_codes(legacy) == [503]
    assert pf.classify_provider_failure(legacy) == pf.SERVICE


def test_auditor_unavailable_discovery_keeps_closed_transport_reason():
    assert _auditor_unavailable_discovery("LLM_COMMAND_TIMEOUT") == {
        "status": "AUDITOR_UNAVAILABLE",
        "detail": "LLM_COMMAND_TIMEOUT",
        "provider_error_code": "LLM_COMMAND_TIMEOUT",
    }


def test_auditor_unavailable_discovery_labels_the_provider_failure():
    discovery = _auditor_unavailable_discovery("LlmCallError", BRIDGE_CASCADE)

    assert discovery["status"] == "AUDITOR_UNAVAILABLE"
    assert discovery["detail"] == "LlmCallError"
    assert discovery["provider_class"] == pf.SERVICE
    assert discovery["provider_status_codes"] == [408, 503]
    assert "http=503" in discovery["provider_detail"]


def test_auditor_unavailable_discovery_shape_is_unchanged_without_provider_text():
    assert _auditor_unavailable_discovery("LlmCallError") == {
        "status": "AUDITOR_UNAVAILABLE",
        "detail": "LlmCallError",
    }


def _authority_with_discovery(
    tmp_path: Path, candidate_id: str, discovery: dict
) -> str:
    audit = {
        "schema_version": "final-review-audit.v2",
        "status": "AUDITOR_UNAVAILABLE",
        "release_gate": "BLOCK",
        "reason_codes": ["FINAL_REVIEW_PROVIDER_OR_JSON_UNAVAILABLE"],
        "reviewed_srt_sha256": "sha256:" + "c" * 64,
        "discovery": discovery,
        "findings": [],
        "validated_finding_count": 0,
        "boundary_semantic_review": {
            "schema_version": "talk-boundary-semantic-review.v1",
            "status": "PASS",
        },
    }
    directory = tmp_path / candidate_id
    directory.mkdir(parents=True, exist_ok=True)
    authority = directory / f"{candidate_id}.chat-authority.json"
    authority.write_text(
        json.dumps({"final_review_audit": audit}, ensure_ascii=False),
        encoding="utf-8",
    )
    (directory / f"{candidate_id}.review-flags.json").write_text(
        json.dumps(audit, ensure_ascii=False), encoding="utf-8"
    )
    return str(authority)


# ---------------------------------------------------------------------------
# 2009-12-24 频道的要求（9 第二半）
# ---------------------------------------------------------------------------


def _authority_with_boundary_review(
    tmp_path: Path, candidate_id: str, boundary_review: dict
) -> str:
    """终审面通过、只有边界语义复核 BLOCK 的最小 audit 对。"""

    audit = {
        "schema_version": "final-review-audit.v2",
        "status": "FLAGGED",
        "release_gate": "BLOCK",
        "reason_codes": ["FINAL_REVIEW_BOUNDARY_SEMANTIC_BLOCKED"],
        "reviewed_srt_sha256": "sha256:" + "e" * 64,
        "discovery": {"status": "COMPLETE"},
        "findings": [],
        "validated_finding_count": 0,
        "boundary_semantic_review": boundary_review,
    }
    directory = tmp_path / candidate_id
    directory.mkdir(parents=True, exist_ok=True)
    authority = directory / f"{candidate_id}.chat-authority.json"
    authority.write_text(
        json.dumps({"final_review_audit": audit}, ensure_ascii=False),
        encoding="utf-8",
    )
    (directory / f"{candidate_id}.review-flags.json").write_text(
        json.dumps(audit, ensure_ascii=False), encoding="utf-8"
    )
    return str(authority)


def test_transport_unavailable_reason_allowlist_is_closed():
    """未知异常名一律不算 transport——allowlist 是白名单不是黑名单。"""

    assert (
        pf.transport_unavailable_reason(
            ["BOUNDARY_SEMANTIC_REVIEW_UNAVAILABLE:LlmCallError"]
        )
        == "BOUNDARY_SEMANTIC_REVIEW_UNAVAILABLE:LlmCallError"
    )
    assert (
        pf.transport_unavailable_reason(
            ["AUDITOR_UNAVAILABLE:TimeoutExpired"]
        )
        == "AUDITOR_UNAVAILABLE:TimeoutExpired"
    )
    for hostile in (
        ["BOUNDARY_SEMANTIC_REVIEW_UNAVAILABLE:KeyError"],
        ["BOUNDARY_SEMANTIC_REVIEW_UNAVAILABLE:AssertionError"],
        ["BOUNDARY_SEMANTIC_REVIEW_UNAVAILABLE"],  # 无异常名
        ["BOUNDARY_SEMANTIC_REVIEW_REQUIRED"],
        [],
        None,
        {"status": "BLOCK"},
    ):
        assert pf.transport_unavailable_reason(hostile) is None
