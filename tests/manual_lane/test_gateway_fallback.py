"""Gateway fallback tests: any failure of the primary moves to its fallback model (REQUIREMENTS §8; 2010-06-07 1493180),
quota fallback to gemini-4-neon, model-scoped cache isolation,
automatic return to gpt-6.2-sol upon recovery, dual-failure reporting, vision fallback, and status spot-check listing."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import importlib.util
import io
import json
from pathlib import Path
import urllib.error

import pytest

from src.autoslice import cpa_model_ladder as policy, llm_client
from src.autoslice.manual_lane import adapters, cli, stage_package
from src.autoslice.manual_lane.runner import Step, StepOutcome, process_text, write_process
from src.autoslice.manual_lane.state import ClipState
from src.autoslice.manual_lane.step_io import _ask_cpa, _cpa_cache_path, _cpa_ok
from tests.manual_lane.fakes import FakeRemote, make_ctx

REMOTE_DIR = Path(adapters.CPA_TEXT_SCRIPT).parent


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _json_resp(payload: dict) -> io.BytesIO:
    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    return _Resp(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _http_err(status: int, payload: dict | bytes | str) -> urllib.error.HTTPError:
    raw = (
        payload
        if isinstance(payload, bytes)
        else payload.encode("utf-8")
        if isinstance(payload, str)
        else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )
    return urllib.error.HTTPError("https://cpa.invalid/v1/responses", status, "err", {}, io.BytesIO(raw))


@pytest.mark.parametrize(
    ("http", "error", "expected"),
    [
        (403, {"code": "insufficient_user_quota", "type": "permission_error", "message": "余额不足"}, True),
        (403, {"code": "insufficient_user_quota", "type": "new_api_error", "message": "额度用尽"}, True),
        (429, {"type": "usage_limit_reached", "message": "The usage limit has been reached"}, True),
        (200, {"code": "credit_balance_exhausted", "type": "insufficient_quota"}, True),
        (400, {"code": "billing_hard_limit_reached", "type": "invalid_request_error"}, True),
        (429, {"code": "rate_limit_exceeded", "type": "tokens", "message": "Rate limit reached"}, False),
        (401, {"code": "invalid_api_key", "type": "authentication_error"}, False),
        (503, {"code": "auth_unavailable", "type": "server_error"}, False),
        (200, {"code": "server_error", "type": "server_error", "message": "insufficient_quota"}, False),
    ],
)
def test_cpa_text_quota_refusal_matches_only_definite_quota_codes(http: int, error: dict, expected: bool) -> None:
    cpa_text = _load(adapters.CPA_TEXT_SCRIPT, "cpa_text_quota_pred")
    row = {
        "status": "FINISHED",
        "http": http,
        "chars": 0,
        "complete": False,
        "provider_error": {"code": error.get("code"), "type": error.get("type")},
        "body": json.dumps({"error": error}, ensure_ascii=False),
    }
    assert cpa_text.quota_refusal(row) is expected


def test_cpa_text_http_403_insufficient_user_quota_exits_after_one_attempt_as_quota_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cpa_text = _load(adapters.CPA_TEXT_SCRIPT, "cpa_text_403_quota")
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    calls = []

    def fail_403(req, timeout):
        calls.append(json.loads(req.data)["model"])
        raise _http_err(
            403,
            {"error": {"code": "insufficient_user_quota", "type": "permission_error", "message": "用户额度不足"}},
        )

    monkeypatch.setattr(cpa_text.urllib.request, "urlopen", fail_403)
    prompt = tmp_path / "prompt.txt"
    out = tmp_path / "out.json"
    prompt.write_text("测试\n", encoding="utf-8")
    rc = cpa_text.main([str(prompt), str(out), "--stream"])
    assert rc == 1
    assert calls == ["gpt-6.2-sol"]
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["budget_attempts"] == 0
    assert doc["reason"] == "CPA_QUOTA_REFUSED: HTTP 403"


class ScriptedCpa:
    """Fake CPA judge scripted per model to test fallback, cache isolation, and recovery."""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, str, str]] = []

    def ask(self, *, call_id: str, prompt_text: str, model: str, effort: str, remote_dir: str, **_extra):
        self.calls.append((call_id, model, effort))
        return self.handler(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort)


def test_ask_cpa_falls_back_on_quota_isolates_cache_records_process_and_recovers_automatically(
    tmp_path: Path,
) -> None:
    openai_out_of_quota = True

    def handle(*, call_id: str, prompt_text: str, model: str, effort: str):
        if model == "gpt-6.2-sol" and openai_out_of_quota:
            return {
                "call_id": call_id,
                "model": model,
                "effort": effort,
                "stream": True,
                "rc": 1,
                "complete": False,
                "reason": "CPA_QUOTA_REFUSED: HTTP 403",
                "elapsed_s": 0.4,
                "attempts": 1,
                "budget_attempts": 0,
                "response_text": "",
                "stderr_tail": "CPA_NOT_COMPLETE CPA_QUOTA_REFUSED: HTTP 403",
            }
        ans = '{"from": "neon"}' if model == "gemini-4-neon" else '{"from": "sol62"}'
        return {
            "call_id": call_id,
            "model": model,
            "effort": effort,
            "stream": True,
            "rc": 0,
            "complete": True,
            "reason": None,
            "elapsed_s": 1.2,
            "attempts": 1,
            "budget_attempts": 1,
            "response_text": ans,
            "stderr_tail": "",
        }

    cpa = ScriptedCpa(handle)
    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=cpa)
    prompt = "写一个 JSON 对象"

    # 1. Primary lacks quota -> falls back to gemini-4-neon (effort high -> high for boundary)
    rec1 = _ask_cpa(ctx, "boundary", prompt, purpose="boundary")
    assert _cpa_ok(rec1)
    assert rec1["model"] == "gemini-4-neon"
    assert rec1["effort"] == "high"
    assert rec1["fallback_from"] == "gpt-6.2-sol"
    assert "原模型 gpt-6.2-sol 额度不足" in rec1["fallback_note"]
    assert "改用 gemini-4-neon" in rec1["fallback_note"]
    assert rec1["response_text"] == '{"from": "neon"}'
    assert cpa.calls == [("boundary", "gpt-6.2-sol", "high"), ("boundary--fallback", "gemini-4-neon", "high")]

    primary_cache = _cpa_cache_path(ctx, prompt, effort="high", model="gpt-6.2-sol")
    fallback_cache = _cpa_cache_path(ctx, prompt, effort="high", model="gemini-4-neon", max_output_tokens=32768)
    assert rec1["max_output_tokens"] == 32768
    assert not primary_cache.exists(), "fallback answer must never populate primary model's cache key"
    assert fallback_cache.exists()
    assert Path(rec1["cache_path"]) == fallback_cache

    write_process(ctx, Step(1, "boundary", "边界", lambda _c: StepOutcome(True)), StepOutcome(True, cpa=[rec1]))
    process_md = (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")
    assert "模型 gemini-4-neon（原模型 gpt-6.2-sol 额度不足（CPA_QUOTA_REFUSED: HTTP 403；已试 1 次、累计 0.4 s），改用 gemini-4-neon）" in process_md

    # 2. Still out of quota -> primary is probed once, then Neon cache hits without a second paid Neon call
    rec2 = _ask_cpa(ctx, "boundary-2", prompt, purpose="boundary")
    assert _cpa_ok(rec2) and rec2["response_text"] == '{"from": "neon"}'
    assert rec2.get("cached") is True
    assert cpa.calls == [
        ("boundary", "gpt-6.2-sol", "high"),
        ("boundary--fallback", "gemini-4-neon", "high"),
        ("boundary-2", "gpt-6.2-sol", "high"),
    ]

    # 3. Primary quota recovers -> automatically returns to gpt-6.2-sol and does NOT read Neon's cache
    openai_out_of_quota = False
    rec3 = _ask_cpa(ctx, "boundary-3", prompt, purpose="boundary")
    assert _cpa_ok(rec3)
    assert rec3["model"] == "gpt-6.2-sol"
    assert "fallback_from" not in rec3
    assert rec3["response_text"] == '{"from": "sol62"}'
    assert primary_cache.exists()
    assert Path(rec3["cache_path"]) == primary_cache


@pytest.mark.parametrize(
    "non_quota_reason",
    [
        "HTTP 503",
        "ERROR TimeoutError",
        "HTTP 429",
        "HTTP 401",
        'TERMINAL response.incomplete: {"reason": "content_filter"}',
        "NO_TERMINAL_EVENT: the stream ended without response.completed",
    ],
)
def test_ask_cpa_falls_back_on_any_failure_of_the_primary_not_only_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, non_quota_reason: str
) -> None:
    """§8: the primary walked its channels (the adapter's own tries) and did not answer -- whatever the reason -- so
    the call moves to the fallback model instead of stopping the step."""
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "0")
    def handle(*, call_id: str, prompt_text: str, model: str, effort: str):
        if model == "gemini-4-neon":
            return {"call_id": call_id, "model": model, "effort": effort, "stream": True, "rc": 0, "complete": True,
                    "elapsed_s": 0.5, "attempts": 1, "response_text": '{"from": "neon"}'}
        return {
            "call_id": call_id,
            "model": model,
            "effort": effort,
            "stream": True,
            "rc": 1,
            "complete": False,
            "reason": non_quota_reason,
            "elapsed_s": 0.5,
            "attempts": 3,
            "budget_attempts": 3,
            "response_text": "",
            "stderr_tail": f"CPA_NOT_COMPLETE {non_quota_reason}",
        }

    cpa = ScriptedCpa(handle)
    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=cpa)
    rec = _ask_cpa(ctx, "title", "提示词", purpose="title")
    assert _cpa_ok(rec) and rec["response_text"] == '{"from": "neon"}'
    assert cpa.calls == [("title", "gpt-6.2-sol", "medium"), ("title--fallback", "gemini-4-neon", "medium")]
    assert rec["model"] == "gemini-4-neon" and rec["fallback_from"] == "gpt-6.2-sol"
    assert rec["fallback_note"] == f"原模型 gpt-6.2-sol 没答成（{non_quota_reason}；已试 3 次、累计 0.5 s），改用 gemini-4-neon"


def test_a_neon_purpose_that_comes_back_empty_moves_to_hydrogen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Witness 2010-06-07 1493180: cover-brief on Neon (pure Gemini), Antigravity cooling, CPA ten empty or
    content-filtered answers; there was no fallback (quota only, and cpa.fallback_model was Neon itself), so step 6
    stopped.  Now it moves to Hydrogen.  A Hydrogen-primary purpose (not listening) moves to Sol after Hydrogen's own
    channels (the channel's request)."""
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")

    def handle(*, call_id: str, prompt_text: str, model: str, effort: str):
        if model == "gemini-4-hydrogen" and not call_id.startswith("cover-text"):
            return {"call_id": call_id, "model": model, "effort": effort, "stream": True, "rc": 0, "complete": True,
                    "elapsed_s": 0.5, "attempts": 1, "response_text": '{"quotes": []}'}
        if model in ("gemini-4-neon", "gpt-6.2-sol") and call_id.startswith("cover-text"):
            return {"call_id": call_id, "model": model, "effort": effort, "stream": True, "rc": 0, "complete": True,
                    "elapsed_s": 0.5, "attempts": 1, "response_text": '{"cover_lines": []}'}
        return {"call_id": call_id, "model": model, "effort": effort, "stream": True, "rc": 1, "complete": False,
                "reason": "EMPTY_ANSWER", "elapsed_s": 150.0, "attempts": 3, "budget_attempts": 3, "response_text": "",
                "filtered_streak": 3,
                "stderr_tail": "AGY_FALLBACK_TO_CPA: cooldown neon cooling\nCPA_NOT_COMPLETE EMPTY_ANSWER"}

    cpa = ScriptedCpa(handle)
    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=cpa)
    rec = _ask_cpa(ctx, "cover-brief", "封面画面说明", purpose="cover-brief")
    assert _cpa_ok(rec) and rec["model"] == "gemini-4-hydrogen" and rec["fallback_from"] == "gemini-4-neon"
    assert cpa.calls == [("cover-brief", "gemini-4-neon", "medium"), ("cover-brief--fallback", "gemini-4-hydrogen", "medium")]
    assert "原模型 gemini-4-neon 没答成（EMPTY_ANSWER；已试 3 次、累计 150.0 s，连续 3 次被过滤或空答，提前换模型）" in rec["fallback_note"]
    process = process_text(Step(6, "title_cover", "标题与封面", lambda _ctx: StepOutcome(ok=True)),
                           StepOutcome(ok=True, cpa=[rec]))    # the switch is in the clip's PROCESS line
    assert "改用 gemini-4-hydrogen" in process and "连续 3 次被过滤" in process
    light = _ask_cpa(ctx, "cover-text", "封面字", purpose="cover-text")
    assert _cpa_ok(light) and light["model"] == "gpt-6.2-sol" and light["fallback_from"] == "gemini-4-hydrogen"
    assert [c[:2] for c in cpa.calls[2:]] == [("cover-text", "gemini-4-hydrogen"), ("cover-text--fallback", "gpt-6.2-sol")]


def test_every_model_a_purpose_or_a_vision_call_can_be_asked_on_has_another_model_to_move_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guard: a model with no fallback stops its step on the first failure (§8 says the line goes on).  Every model a
    text purpose, the pure-Gemini title chain or a vision call is asked on -- now or when a new purpose is registered
    -- must have a fallback model other than itself, unless it is the cheapest on the price list (never dearer, bar the
    two exceptions in test_fallback_never_dearer); and the remote vision reader resolves the same one."""
    from src.autoslice.manual_lane.cost_summary import list_rate, price_table
    from src.autoslice.manual_lane.lane_rules import rules
    from src.autoslice.manual_lane.step_io import _cpa_fallback_of, _cpa_settings_of, vision_models

    purposes = list((rules("effort").get("purposes") or {}).keys())
    cpa_sec = rules("cpa")
    table = price_table()
    cheapest = min((rate.input, rate.output) for rate in table.routes[table.list_route].values())
    for pure in ("0", "1"):
        monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", pure)
        asked = {(_cpa_settings_of(p)[0], _cpa_settings_of(p)[1]) for p in purposes}
        asked |= {(str(cpa_sec["model"]), "medium"), (vision_models()[0], "low")}
        for model, effort in sorted(asked):
            fb = _cpa_fallback_of(model, effort)
            assert (fb is not None and fb[0] != model) or list_rate(model) == cheapest, (pure, model)
        primary, fallback, _effort = vision_models()
        assert fallback != primary and (fallback or list_rate(primary) == cheapest), (pure, primary)
        pf = _load(REMOTE_DIR / "pick_frame.py", f"pf_guard_{pure}")
        assert (pf.MODEL, pf.FALLBACK_MODEL) == (primary, fallback), pure


def test_ask_cpa_reports_both_routes_clearly_when_fallback_also_fails(tmp_path: Path) -> None:
    def handle(*, call_id: str, prompt_text: str, model: str, effort: str):
        if model == "gpt-6.2-sol":
            reason = "CPA_QUOTA_REFUSED: HTTP 403"
        else:
            reason = "CPA_QUOTA_REFUSED: HTTP 429"
        return {
            "call_id": call_id,
            "model": model,
            "effort": effort,
            "stream": True,
            "rc": 1,
            "complete": False,
            "reason": reason,
            "elapsed_s": 0.5,
            "attempts": 1,
            "budget_attempts": 0,
            "response_text": "",
            "stderr_tail": f"CPA_NOT_COMPLETE {reason}",
        }

    cpa = ScriptedCpa(handle)
    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c1", remote=FakeRemote(), cpa=cpa)
    rec = _ask_cpa(ctx, "review", "复审提示词", purpose="review")
    assert not _cpa_ok(rec)
    assert cpa.calls == [("review", "gpt-6.2-sol", "high"), ("review--fallback", "gemini-4-neon", "high")]
    assert rec["reason"] == "CPA_QUOTA_REFUSED: HTTP 429"          # the last route's own failure kind
    assert rec["stderr_tail"].startswith("CPA_FALLBACK_FAILED: ")
    assert "原模型 gpt-6.2-sol 额度不足（CPA_QUOTA_REFUSED: HTTP 403；已试 1 次、累计 0.5 s）" in rec["stderr_tail"]
    assert "回退模型 gemini-4-neon 也不可用（CPA_QUOTA_REFUSED: HTTP 429）" in rec["stderr_tail"]


def test_pick_frame_and_cover_vision_fall_back_on_any_failure_and_isolate_key_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pf = _load(REMOTE_DIR / "pick_frame.py", "pf_fallback_test")
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    pf.MODEL = "gpt-6.2-sol"
    pf.FALLBACK_MODEL = "gemini-4-neon"

    seen_models: list[str] = []

    def quota_then_neon(req, timeout):
        body = json.loads(req.data)
        seen_models.append(body["model"])
        if body["model"] == "gpt-6.2-sol":
            raise _http_err(403, {"error": {"code": "insufficient_user_quota", "type": "permission_error"}})
        return _json_resp(
            {"status": "completed", "output": [{"type": "message", "status": "completed", "content": [{"text": "CLEAN"}]}]}
        )

    monkeypatch.setattr(pf.urllib.request, "urlopen", quota_then_neon)
    assert pf.ask("https://cpa.invalid/v1", "k", "aW1n", "问题") == "CLEAN"
    assert seen_models == ["gpt-6.2-sol", "gemini-4-neon"]
    assert pf.CALLS[-1]["model"] == "gemini-4-neon"
    assert pf.CALLS[-1]["fallback_from"] == "gpt-6.2-sol"
    assert "改用 gemini-4-neon" in pf.CALLS[-1]["fallback_note"]

    # Any other failure of the primary (a 503, an empty or incomplete answer) moves to the fallback model too (§8); the 403 above closed its channel for a window: a fresh one per case
    for n, failure in enumerate((_http_err(503, {"error": {"code": "auth_unavailable"}}), None)):
        seen_models.clear()
        monkeypatch.setenv("MANUAL_LANE_CHANNEL_WINDOW_DIR", str(tmp_path / f"windows-{n}"))
        def fail_then_neon(req, timeout, failure=failure):
            body = json.loads(req.data)
            seen_models.append(body["model"])
            if body["model"] == "gpt-6.2-sol":
                if failure is not None:
                    raise failure
                return _json_resp({"status": "completed", "output": []})       # an empty answer
            return _json_resp(
                {"status": "completed", "output": [{"type": "message", "status": "completed", "content": [{"text": "CLEAN"}]}]}
            )

        monkeypatch.setattr(pf.urllib.request, "urlopen", fail_then_neon)
        assert pf.ask("https://cpa.invalid/v1", "k", "aW1n", "问题") == "CLEAN"
        assert seen_models == ["gpt-6.2-sol", "gemini-4-neon"]
        assert pf.CALLS[-1]["fallback_note"].startswith("原模型 gpt-6.2-sol 没答成（")

    # with no fallback model the primary's own failure is raised as before
    pf.FALLBACK_MODEL = ""
    monkeypatch.setattr(
        pf.urllib.request,
        "urlopen",
        lambda req, timeout: (_ for _ in ()).throw(_http_err(503, {"error": {"code": "auth_unavailable"}})),
    )
    with pytest.raises(urllib.error.HTTPError):
        pf.ask("https://cpa.invalid/v1", "k", "aW1n", "问题")
    pf.FALLBACK_MODEL = "gemini-4-neon"

    # cover_candidates.vision cache isolation across fallback and recovery
    cc = _load(REMOTE_DIR / "cover_candidates.py", "cc_fallback_test")
    monkeypatch.setattr(cc.cover_vision, "b64_jpeg", lambda path, width=1280: "aW1n")
    monkeypatch.setattr(cc.cover_vision, "sha", lambda path: "f" * 64)
    out_quota = True
    cc_models: list[str] = []

    def cc_urlopen(req, timeout):
        body = json.loads(req.data)
        cc_models.append(body["model"])
        if body["model"] == "gpt-6.2-sol" and out_quota:
            raise _http_err(403, {"error": {"code": "insufficient_user_quota", "type": "permission_error"}})
        tag = "NEON_VERDICT" if body["model"] == "gemini-4-neon" else "SOL_VERDICT"
        return _json_resp(
            {"status": "completed", "output_text": tag, "output": [{"type": "message", "status": "completed", "content": [{"text": tag}]}]}
        )

    monkeypatch.setattr(cc.cover_vision.urllib.request, "urlopen", cc_urlopen)
    job = {"judge_model": "gpt-6.2-sol", "fallback_model": "gemini-4-neon", "fallback_effort": "low"}
    img_path = str(tmp_path / "cand.png")

    ans1, reused1 = cc.vision(job, "c1.judge", "看图判官", [(img_path, 1920)], str(tmp_path))
    assert (ans1, reused1) == ("NEON_VERDICT", False)
    assert cc_models == ["gpt-6.2-sol", "gemini-4-neon"]
    saved_key = json.loads((tmp_path / "c1.judge.response.json.key.json").read_text(encoding="utf-8"))
    assert saved_key["model"] == "gemini-4-neon"

    # Second call while still out of quota reuses Neon cache after primary 403
    ans2, reused2 = cc.vision(job, "c1.judge", "看图判官", [(img_path, 1920)], str(tmp_path))
    assert (ans2, reused2) == ("NEON_VERDICT", True)
    assert cc_models == ["gpt-6.2-sol", "gemini-4-neon", "gpt-6.2-sol"]

    # Recovery: gpt-6.2-sol answers fresh and overwrites key.json with gpt-6.2-sol
    out_quota = False
    ans3, reused3 = cc.vision(job, "c1.judge", "看图判官", [(img_path, 1920)], str(tmp_path))
    assert (ans3, reused3) == ("SOL_VERDICT", False)
    assert json.loads((tmp_path / "c1.judge.response.json.key.json").read_text(encoding="utf-8"))["model"] == "gpt-6.2-sol"
    assert cc.vision(job, "c1.judge", "看图判官", [(img_path, 1920)], str(tmp_path)) == ("SOL_VERDICT", True)
    assert cc_models == ["gpt-6.2-sol", "gemini-4-neon", "gpt-6.2-sol", "gpt-6.2-sol"]


def test_status_lists_fallback_judged_clips_for_spot_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task = tmp_path / "task"
    (task / "state").mkdir(parents=True)

    def write_clip(cid: str, step_cpa: dict[str, list[dict]], *, superseded: bool = False) -> None:
        data = {
            "schema": "manual-lane-clip.v2",
            "clip": {"cid": cid, "recording_date": "2010-05-28", **({"status": "SUPERSEDED", "superseded_by": "999"} if superseded else {})},
            "session": {"recording_date": "2010-05-28"},
            "steps": {key: {"status": "DONE", "cpa": evs} for key, evs in step_cpa.items()},
        }
        ClipState(task / "state" / f"{cid}.json", data).save()

    write_clip(
        "100100",
        {"title_cover": [{"call_id": "title-judge-1", "purpose": "title-judge", "model": "gemini-4-neon", "fallback_from": "gpt-6.2-sol", "rc": 0}]},
    )
    write_clip(
        "100150",
        {"package": [{"call_id": "current-title-judge-writing", "purpose": "title-judge", "model": "gemini-4-neon", "fallback_from": "gpt-6.2-sol", "rc": 0}]},
    )
    write_clip(
        "100180",
        {"upload": [{"call_id": "current-title-judge-facts-1", "purpose": "title-judge", "model": "gemini-4-neon", "fallback_from": "gpt-6.2-sol", "rc": 0}]},
    )
    write_clip(
        "100200",
        {"title_cover": [{"call_id": "title", "purpose": "title", "model": "gemini-4-neon", "fallback_from": "gpt-6.2-sol", "rc": 0}]},
    )
    write_clip(
        "100300",
        {"review": [{"call_id": "review", "purpose": "review", "model": "gemini-4-neon", "fallback_from": "gpt-6.2-sol", "rc": 0}]},
        superseded=True,
    )

    assert cli.cmd_status(argparse.Namespace(task_dir=str(task), cid=None)) == 0
    out = capsys.readouterr().out
    assert "片 100100" in out and "[由回退模型判定：title-judge→gemini-4-neon，待抽查]" in out
    assert "100100（title-judge→gemini-4-neon）" in out
    assert "100150（title-judge→gemini-4-neon）" in out
    assert "100180（title-judge→gemini-4-neon）" in out
    assert "100200（" not in out  # non-judge fallback does not require judge spot-check
    assert "100300" not in out  # superseded clips are omitted

    assert stage_package.reviewer_id() == "cpa-review-gpt-6.2-sol"
    assert stage_package.reviewer_id("gemini-4-neon") == "cpa-review-gemini-4-neon"


def test_core_llm_client_fallback_on_definite_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setenv("TEST_CPA_KEY", "offline-key")

    @contextmanager
    def fake_req(req, *, timeout, model, kind):
        calls.append(json.loads(req.data)["model"])
        if len(calls) == 1:
            raise _http_err(403, {"error": {"code": "insufficient_user_quota", "type": "permission_error"}})
        yield io.BytesIO(json.dumps({"status": "completed", "output_text": "neon ok", "model": "gemini-4-neon"}).encode())

    monkeypatch.setattr(llm_client, "observed_cpa_request", fake_req)
    cfg = llm_client.LlmConfig(
        transport="direct",
        model=policy.TOP_CPA_MODEL,
        api_base="https://cpa.invalid/v1",
        api_key_env="TEST_CPA_KEY",
        api_mode="responses",
        reasoning_effort="medium",
        timeout_seconds=120,
    )
    ans = llm_client._call_direct("prompt", cfg)
    assert ans == "neon ok"
    assert ans.answering_model == "gemini-4-neon"
    assert calls == ["gpt-6.2-sol", "gemini-4-neon"]


def test_llm_via_cpa_bridge_falls_back_to_neon_on_definite_quota(tmp_path: Path) -> None:
    import os
    import subprocess

    repo_root = Path(__file__).resolve().parents[2]
    script = repo_root / "scripts" / "llm_via_cpa.sh"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    capture_file = tmp_path / "calls.jsonl"
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
body_path = next(args[i + 1][1:] for i, a in enumerate(args[:-1]) if a == "-d")
out_path = next(args[i + 1] for i, a in enumerate(args[:-1]) if a == "-o")
body = json.load(open(body_path, encoding="utf-8"))
cap = os.environ["TEST_CURL_LOG"]
rows = [json.loads(x) for x in open(cap).read().splitlines()] if os.path.exists(cap) else []
rows.append(body["model"])
open(cap, "w").write("\\n".join(json.dumps(r) for r in rows) + "\\n")
mode = os.environ.get("TEST_QUOTA_MODE", "ok_on_neon")
if body["model"] == "gpt-6.2-sol":
    open(out_path, "w").write(json.dumps({"error": {"code": "insufficient_user_quota", "type": "permission_error"}}))
    sys.stdout.write("403")
    raise SystemExit(22)
if mode == "both_fail":
    open(out_path, "w").write(json.dumps({"error": {"code": "insufficient_quota", "type": "insufficient_quota"}}))
    sys.stdout.write("403")
    raise SystemExit(22)
open(out_path, "w").write(json.dumps({"status": "completed", "output_text": "bridge neon ok"}))
sys.stdout.write("200")
""",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    prompt = tmp_path / "prompt.txt"
    comp = tmp_path / "comp.txt"
    prompt.write_text("hi", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CPA_BASE_URL": "https://cpa.invalid/v1",
        "CPA_API_KEY": "test-secret",
        "CPA_BACKOFF_BASE_SECONDS": "0",
        "TEST_CURL_LOG": str(capture_file),
    }
    res = subprocess.run(["bash", str(script), str(prompt), str(comp)], capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr
    assert comp.read_text(encoding="utf-8") == "bridge neon ok"
    models = [json.loads(x) for x in capture_file.read_text().splitlines()]
    assert models == ["gpt-6.2-sol", "gemini-4-neon"]
    prov = json.loads(Path(str(comp) + ".provenance.json").read_text(encoding="utf-8"))
    assert prov["answering_model"] == "gemini-4-neon"

    # Both fail -> reports both primary and fallback clearly
    capture_file.unlink()
    comp2 = tmp_path / "comp2.txt"
    res2 = subprocess.run(
        ["bash", str(script), str(prompt), str(comp2)],
        capture_output=True,
        text=True,
        env={**env, "TEST_QUOTA_MODE": "both_fail"},
    )
    assert res2.returncode == 1
    assert "quota fallback failed: primary gpt-6.2-sol http=403 insufficient_user_quota; fallback gemini-4-neon http=403 insufficient_quota" in res2.stderr


def test_cover_text_rejudge_and_focused_review_preserve_fallback_model_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.autoslice.manual_lane import step6_title, step_io, title_acceptance

    assert step_io.merge_judge_fallbacks({"fallback_models": ["gemini-4-neon"]}, {"overall": "PASS"}) == ["gemini-4-neon"]
    assert step_io.merge_judge_fallbacks({"overall": "PASS"}, {"fallback_models": ["gemini-4-neon"]}) == ["gemini-4-neon"]

    # Focused review-held fallback sets FMR reviewer_id to gemini-4-neon and writes REVIEW.md top note
    cpa_calls = [
        {"call_id": "review", "purpose": "review", "model": "gpt-6.2-sol", "rc": 0},
        {
            "call_id": "review-held",
            "purpose": "review",
            "model": "gemini-4-neon",
            "fallback_from": "gpt-6.2-sol",
            "fallback_note": "原模型 gpt-6.2-sol 额度不足（CPA_QUOTA_REFUSED: HTTP 403），改用 gemini-4-neon",
            "rc": 0,
        },
    ]
    assert stage_package.reviewer_id(step_io.review_effective_model(cpa_calls)) == "cpa-review-gemini-4-neon"

    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c_rev", remote=FakeRemote(), cpa=ScriptedCpa(lambda **_k: {}))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    (ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    (ctx.clip_dir / "pkg").mkdir(parents=True, exist_ok=True)
    rec = {
        "call": "review",
        "cpa": cpa_calls,
        "applied": {"subtitles": 0, "speakers": 0, "title": False, "tags": False, "holds": 0, "decisions": 0},
        "skipped": [],
        "notes": [],
        "rebuild": False,
    }
    md_path = stage_package._write_review_md(
        ctx, {"review_md": "主复审正文"}, rec, focused={"review_md": "遗留处置正文"}  # type: ignore[arg-type]
    )
    md_text = md_path.read_text(encoding="utf-8")
    assert md_text.startswith("> 回退模型复审说明（`review-held`）：原模型 gpt-6.2-sol 额度不足")
    proc_lines = stage_package._review_process(
        ctx,
        rec,  # type: ignore[arg-type]
        {"subtitles": 0, "speakers": 0, "title": False, "tags": False, "holds": 0, "decisions": 0, "skipped": [], "cpa": []},  # type: ignore[arg-type]
        recovering=False,
        focused_call=cpa_calls[1],  # type: ignore[arg-type]
        had_focused=False,
    )
    assert any("改用 gemini-4-neon，待人工抽查" in ln for ln in proc_lines)

    # _settled_cover_text merges fallback_models from both initial title judge and cover-line re-judge
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    cands_path = ctx.clip_dir / "title/candidates.json"
    cands_path.write_text(json.dumps({"cover_lines": ["旧梗字"]}), encoding="utf-8")
    monkeypatch.setattr(
        step6_title,
        "_accepted_cover_text",
        lambda *_a, **_kw: (["新梗字"], {"overall": "PASS", "fail_reasons": []}, ["gemini-4-neon"]),
    )
    chosen = {"judge": {"overall": "PASS", "fail_reasons": [], "authorities": [], "runs": [], "cover": {"overall": "FAIL", "fail_reasons": ["x"]}}}
    lines_out = step6_title._title_goes_out(
        ctx, ["李豆沙"], "【李豆沙】测试标题", ["旧梗字"], chosen, {"parsed": {}, "candidates": []},  # type: ignore[arg-type]
        cands_path, [], [], forced=False, online_judge=None, kept=False, objections=[],
    )
    assert lines_out == ["新梗字"]
    accepted = json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert accepted["judge"]["fallback_models"] == ["gemini-4-neon"]


@pytest.mark.parametrize(
    ("http_status", "err_payload"),
    [
        (403, {"error": {"code": "insufficient_user_quota", "type": "permission_error"}}),
        (429, {"error": {"type": "usage_limit_reached", "message": "The usage limit has been reached"}}),
    ],
)
def test_build_llm_call_direct_and_command_isolate_checkpoint_cache_and_recover_to_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, http_status: int, err_payload: dict
) -> None:
    runtime = tmp_path / f"rt_{http_status}"
    runtime.mkdir()
    monkeypatch.setenv("AUTOSLICE_BASE", str(runtime))
    monkeypatch.setenv("CPA_API_KEY", "offline-secret")
    monkeypatch.setenv("CPA_BACKOFF_BASE_SECONDS", "0")

    # --- 1) Direct transport via build_llm_call ---
    out_of_quota = True
    direct_calls: list[tuple[str, int]] = []

    @contextmanager
    def fake_direct(req, *, timeout, model, kind):
        body = json.loads(req.data)
        direct_calls.append((body["model"], body["max_output_tokens"]))
        if body["model"] in policy.CPA_MODEL_LADDER and out_of_quota:
            raise _http_err(http_status, err_payload)
        tag = "neon_direct" if body["model"] == "gemini-4-neon" else "sol_direct"
        yield io.BytesIO(json.dumps({"status": "completed", "output_text": tag, "model": body["model"]}).encode())

    monkeypatch.setattr(llm_client, "observed_cpa_request", fake_direct)
    d_call = llm_client.build_llm_call(
        llm_client.LlmConfig(
            transport="direct",
            model="gpt-6.2-sol",
            api_base="https://cpa.invalid/v1",
            api_key_env="CPA_API_KEY",
            api_mode="responses",
            reasoning_effort="medium",
            max_tokens=1024,
            runtime_root=str(runtime),
            timeout_seconds=120,
        )
    )
    ans1 = d_call("请回复文本")
    assert ans1 == "neon_direct" and ans1.answering_model == "gemini-4-neon"
    assert ("gemini-4-neon", 32768) in direct_calls
    assert not (runtime / "cache/completed-reviews/requested-model-responses").exists()

    # Second call while still out of quota hits Neon checkpoint without calling Neon twice
    neon_before = sum(1 for m, _ in direct_calls if m == "gemini-4-neon")
    ans2 = d_call("请回复文本")
    assert ans2 == "neon_direct"
    assert sum(1 for m, _ in direct_calls if m == "gemini-4-neon") == neon_before

    # Quota recovered -> automatically switches back to gpt-6.2-sol (never stuck on Neon cache)
    out_of_quota = False
    ans3 = d_call("请回复文本")
    assert ans3 == "sol_direct" and ans3.answering_model == "gpt-6.2-sol"

    # --- 2) Command transport via build_llm_call + scripts/llm_via_cpa.sh ---
    import os
    import shlex

    repo_root = Path(__file__).resolve().parents[2]
    script = repo_root / "scripts" / "llm_via_cpa.sh"
    bin_dir = tmp_path / f"bin_{http_status}"
    bin_dir.mkdir()
    cmd_log = tmp_path / f"cmd_{http_status}.jsonl"
    state_flag = tmp_path / f"quota_{http_status}.flag"
    state_flag.write_text("out", encoding="utf-8")
    fake_curl = bin_dir / "curl"
    fake_curl.write_text(
        f"""#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
body_path = next(args[i + 1][1:] for i, a in enumerate(args[:-1]) if a == "-d")
out_path = next(args[i + 1] for i, a in enumerate(args[:-1]) if a == "-o")
body = json.load(open(body_path, encoding="utf-8"))
with open({str(cmd_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps([body["model"], body["max_output_tokens"]]) + "\\n")
if body["model"] != "gemini-4-neon" and pathlib.Path({str(state_flag)!r}).read_text() == "out":
    open(out_path, "w").write(json.dumps({err_payload!r}))
    sys.stdout.write("{http_status}")
    raise SystemExit(22)
txt = "neon_cmd" if body["model"] == "gemini-4-neon" else "sol_cmd"
open(out_path, "w").write(json.dumps({{"status": "completed", "output_text": txt, "model": body["model"]}}))
sys.stdout.write("200")
""",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)
    rt_cmd = tmp_path / f"rt_cmd_{http_status}"
    rt_cmd.mkdir()
    monkeypatch.setenv("AUTOSLICE_BASE", str(rt_cmd))
    child_env = {
        **os.environ,
        "AUTOSLICE_BASE": str(rt_cmd),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CPA_BASE_URL": "https://cpa.invalid/v1",
        "CPA_API_KEY": "offline-secret",
        "CPA_BACKOFF_BASE_SECONDS": "0",
    }
    monkeypatch.setattr(llm_client, "_call_command", getattr(llm_client._call_command, "real", llm_client._call_command))
    c_call = llm_client.build_llm_call(
        llm_client.LlmConfig(
            transport="command",
            command_template=f"bash {shlex.quote(str(script))} {{prompt_file}} {{completion_file}} 'gpt-6.2-sol' medium 1",
            runtime_root=str(rt_cmd),
            command_child_env=child_env,
            timeout_seconds=120,
        )
    )
    c_ans1 = c_call("命令行提示词")
    assert c_ans1 == "neon_cmd" and c_ans1.answering_model == "gemini-4-neon"
    seen_cmd = [json.loads(line) for line in cmd_log.read_text(encoding="utf-8").splitlines()]
    assert ["gemini-4-neon", 32768] in seen_cmd
    assert not (rt_cmd / "cache/completed-reviews/requested-model-responses").exists()

    state_flag.write_text("ok", encoding="utf-8")
    c_ans2 = c_call("命令行提示词")
    assert c_ans2 == "sol_cmd" and c_ans2.answering_model == "gpt-6.2-sol"


def test_vision_dual_failure_never_silently_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.autoslice import provider_failure_class as pfc
    from src.autoslice.manual_lane import cover_thumb, step6_cover, step6_cover_round, step_io
    from src.autoslice.manual_lane.adapters import RemoteResult

    # provider_failure_class classifies 403 insufficient_user_quota and SSE credit_balance_exhausted as QUOTA
    assert pfc.classify_provider_failure('[cpa] http=403 result=failed upstream_code=insufficient_user_quota') == pfc.QUOTA
    assert pfc.classify_provider_failure('TERMINAL error: {"code": "credit_balance_exhausted"}') == pfc.QUOTA

    # step6_cover_round uses vision_models()[0] rather than hardcoded CPA_JUDGE_MODEL
    assert not hasattr(step6_cover_round, "CPA_JUDGE_MODEL")

    # pick_frame raises RuntimeError (not ValueError) with 32768 fallback max_output_tokens and aborts immediately
    pf = _load(REMOTE_DIR / "pick_frame.py", "pf_dual_fail")
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    pf.MODEL, pf.FALLBACK_MODEL, pf.FALLBACK_MIN_TOKENS = "gpt-6.2-sol", "gemini-4-neon", 32768
    seen_tokens: list[tuple[str, int]] = []

    def both_dead(req, timeout):
        body = json.loads(req.data)
        seen_tokens.append((body["model"], body["max_output_tokens"]))
        if body["model"] == "gpt-6.2-sol":
            raise _http_err(403, {"error": {"code": "insufficient_user_quota"}})
        raise _http_err(503, {"error": {"code": "service_unavailable"}})

    monkeypatch.setattr(pf.urllib.request, "urlopen", both_dead)
    monkeypatch.setattr(pf, "find_action", lambda *_a: {"t": None, "why": "skip"})
    monkeypatch.setattr(pf, "extract", lambda *_a: "aW1n")
    with pytest.raises(RuntimeError, match="CPA_FALLBACK_FAILED"):
        pf.main(["pick_frame.py", "cut.mp4", str(tmp_path / "fr"), str(tmp_path / "frames.json"), "1.0,2.0,3.0"])
    assert seen_tokens == [("gpt-6.2-sol", 64), ("gemini-4-neon", 32768)]
    assert not (tmp_path / "frames.json").exists()

    # cover_thumb.check_thumb raises CpaVisionUnavailable on dual-route failure instead of returning UNJUDGED
    class DualFailRemote(FakeRemote):
        def run_script(self, *, name, body, timeout=600):
            return RemoteResult(1, "", "RuntimeError: CPA_FALLBACK_FAILED: 原模型 gpt-6.2-sol 额度不足；回退模型 gemini-4-neon 也不可用\n")

    ctx = make_ctx(tmp_path / "tasks" / "clips" / "c_vis", remote=DualFailRemote(), cpa=ScriptedCpa(lambda **_k: {}))
    with pytest.raises(step_io.CpaVisionUnavailable, match="CPA_FALLBACK_FAILED"):
        cover_thumb.check_thumb(ctx, "screenshot", width=180, lines=["梗字"], identity="李豆沙")
    with pytest.raises(step_io.CpaVisionUnavailable, match="CPA_FALLBACK_FAILED"):
        step6_cover._pick_cover_frame(ctx, [{"id": 1, "start_s": 0.0, "end_s": 2.0, "text": "梗字"}], ["梗字"], 10.0)


def test_oss_export_scrubs_maintainer_quotes_from_json_source_fields() -> None:
    import scripts.export_oss_snapshot as exporter

    repo_root = Path(__file__).resolve().parents[2]
    raw_rules = (repo_root / "assets/manual_lane/lane_rules.json").read_text(encoding="utf-8")
    assert "fallback到gemini的neon模型" not in raw_rules
    assert "把流水线6.2sol了" not in raw_rules

    sample = json.dumps(
        {
            "cpa": {
                "source": "the channel's request",
                "model": "gpt-6.2-sol",
            }
        },
        ensure_ascii=False,
    )
    cleaned, count = exporter._rewrite_json_private_provenance(sample)
    assert count == 1
    parsed = json.loads(cleaned)
    assert parsed["cpa"]["source"] == "公开规则"
    assert "2010-05-28" not in cleaned and "维护者" not in cleaned and "gemini key" not in cleaned
