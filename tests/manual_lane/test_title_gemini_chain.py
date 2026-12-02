"""Tests for the pure Gemini three-stage title enhancement chain (Phase 3):
- Step 6A: multi-archetype draft (`prompts/title.md`)
- Step 6B: Hemingway de-moisturizing polish (`prompts/title_polish.md`, Neon) with deterministic check revert guard
- Step 6C: zero-context blind read (`prompts/title_blind_read.md`, Hydrogen, strictly no subtitles/context)
  + anti-bias Top-1 ranking (`prompts/title_pick.md`, Neon)
- Pure Gemini (`gemini-4-neon` + `gemini-4-hydrogen`) configuration via `lane_rules.json` and env switch.

Offline fakes only: no network, no SSH, no paid API calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx, pick_answer, srt

from src.autoslice.manual_lane import lane_rules
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step_io
from src.autoslice.manual_lane.runner import StepOutcome

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "assets/manual_lane/prompts"


def _cand(body: str, *, archetype: str = "①关系霸道/吃醋/禁令直出", landing: int = 1, on_stage=("李豆沙",)):
    return {"title_body": body, "archetype": archetype, "on_stage": list(on_stage), "landing": landing}


def _answer(*cands, recommended: int = 0):
    return json.dumps({"candidates": list(cands), "recommended": recommended, "cover_lines": ["破防了", "半分钟"]},
                      ensure_ascii=False)


def _setup_clip(tmp_path: Path, cpa, *, subtitle_text: str | None = None):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(subtitle_text if subtitle_text is not None else srt(3), encoding="utf-8")
    return ctx


def test_prompts_contain_phase3_step6_rules_and_blind_read_has_no_context_slot():
    title_md = (PROMPTS_DIR / "title.md").read_text(encoding="utf-8")
    polish_md = (PROMPTS_DIR / "title_polish.md").read_text(encoding="utf-8")
    blind_md = (PROMPTS_DIR / "title_blind_read.md").read_text(encoding="utf-8")
    pick_md = (PROMPTS_DIR / "title_pick.md").read_text(encoding="utf-8")

    assert "至少覆盖 2 类不同母型" in title_md
    assert "前无引号句 + 尾挂引号引他人话」不默认禁，也不推荐" in title_md   # U586/U587: veto its faults, no template
    assert "不为改而改" in polish_md and "结构本身不算 false" in pick_md
    assert "保留自然的口语“我”" in title_md
    assert "一题一包袱，禁电报省字与无因果硬拼" in title_md

    assert "剃口水连接词" in polish_md
    assert "斩油腻" in polish_md
    assert "保圈内词、禁电报拼装与无因果硬拼" in polish_md

    assert "{candidates}" in blind_md
    assert "V圈常见词" in blind_md and "电报式跳脱句" in blind_md and "前后两句看不出有什么关系" in blind_md
    for forbidden in ("{context}", "{subtitles}", "{main_line}", "{punchline}", "{circle_context}", "{fans_name}"):
        assert forbidden not in blind_md, f"blind-read prompt must never accept {forbidden}"

    assert "严禁选讲道理辩解句" in pick_md
    assert "优先高情绪" in pick_md and "冷面补刀" in pick_md
    assert "小编站在场外概括因果剧情的间接复述腔" in pick_md


def test_step6b_polish_updates_candidates_and_reverts_on_check_regression(tmp_path):
    raw_cands = [
        _cand("但是呢她半分钟后真的急眼了", archetype="②荒诞现场铺垫+当场破防"),
        _cand("这一段她越讲越心虚了", archetype="③嘴硬/嘴瓢两拍自打脸"),
        _cand("她把自己的台词全部拆台了", archetype="④原话/事件+剪辑者冷面补刀"),
    ]
    polish_resp = json.dumps({
        "polished": [
            {"index": 0, "title_body": "她半分钟后真的急眼了！", "changed": True, "notes": "剃掉句首口水词“但是呢”"},
            {"index": 1, "title_body": "这一段她直接破防心虚了", "changed": True, "notes": "误加禁词“直接”应触发回退"},
            {"index": 2, "title_body": "她把自己的台词全部拆台了", "changed": False, "notes": "保留原句"},
        ]
    }, ensure_ascii=False)
    cpa = FakeCpa([_answer(*raw_cands)], polish=[polish_resp], pick=[pick_answer([0, 1, 2])])
    ctx = _setup_clip(tmp_path, cpa)

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】她半分钟后真的急眼了！"
    assert "title-polish-r0" in cpa.calls

    rec = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert rec["polish_calls"] == [{"call_id": "title-polish-r0", "fell_back": False, "reason": "",
                                    "changed": 1, "reverted": 1}]
    c0, c1, c2 = rec["candidates"]
    assert c0["title_body"] == "她半分钟后真的急眼了！" and c0["raw_title_body"] == "但是呢她半分钟后真的急眼了"
    assert c0["polish"]["changed"] is True and c0["polish"]["reverted"] is False
    # Candidate 1's polish introduced banned word "直接" -> automatically reverted to draft
    assert c1["title_body"] == "这一段她越讲越心虚了" and c1["checks"]["ok"] is True
    assert c1["polish"]["reverted"] is True and "直接" in c1["polish"]["revert_reason"]
    assert c2["polish"]["changed"] is False
    assert any("语感除湿润色（Step 6B，第 1 轮）：润色改动 1 条，因引入自检问题回退 1 条" in ln for ln in picked[2])


def test_step6c_blind_read_receives_zero_context_and_eliminates_reject_and_demotes_downrank(tmp_path):
    secret_sub = "1\n00:00:00,000 --> 00:00:02,000\nSENTINEL_SECRET_SUBTITLE_LINE_999\n"
    bodies = [
        "随手掏出那个东西咋了",           # index 0: REJECT (unreadable jargon)
        "因为她怕吵所以提前解释了一下",     # index 1: DOWNRANK (spoiled)
        "跟大猫面面相觑它不动我也不敢动！",  # index 2: PASS
    ]
    blind_resp = json.dumps({
        "readings": [
            {"index": 0, "understandable": False, "spoiled": False, "verdict": "REJECT", "why": "看不懂那个东西指什么"},
            {"index": 1, "understandable": True, "spoiled": True, "verdict": "DOWNRANK", "why": "把前因讲完没悬念"},
            {"index": 2, "understandable": True, "spoiled": False, "verdict": "PASS", "why": "荒诞画面一眼看懂"},
        ]
    }, ensure_ascii=False)
    # Pick ranks surviving candidates [index 1 -> local 0, index 2 -> local 1]; even if pick puts local 0 first,
    # PASS (local 1) must outrank DOWNRANK (local 0), and REJECT (orig 0) must not even enter title-pick!
    cpa = FakeCpa([_answer(*map(_cand, bodies))], blind_read=[blind_resp],
                  pick=[pick_answer([0, 1], {0: "很不错", 1: "还可以"})])
    ctx = _setup_clip(tmp_path, cpa, subtitle_text=secret_sub)

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【李豆沙】{bodies[2]}"

    blind_prompt = cpa.prompts[cpa.calls.index("title-blind-read-r0")]
    assert "SENTINEL_SECRET_SUBTITLE_LINE_999" not in blind_prompt
    assert "李豆沙讲了她的主线" not in blind_prompt
    assert "我才不买呢，顶多买一点" not in blind_prompt
    for b in bodies:
        assert f"【李豆沙】{b}" in blind_prompt

    pick_prompt = cpa.prompts[cpa.calls.index("title-pick-r0")]
    assert bodies[0] not in pick_prompt          # REJECT candidate eliminated before Top-1 picker
    assert bodies[1] in pick_prompt and bodies[2] in pick_prompt
    assert "SENTINEL_SECRET_SUBTITLE_LINE_999" in pick_prompt   # Top-1 picker DOES read full subtitles
    assert "降权·全剧透无悬念" in pick_prompt

    rec = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert rec["blind_read_calls"] == [{"call_id": "title-blind-read-r0", "fell_back": False, "reason": "",
                                        "passed": 1, "downranked": 1, "rejected": 1}]
    assert rec["candidates"][0]["blind_read"]["verdict"] == "REJECT"
    assert rec["candidates"][1]["blind_read"]["verdict"] == "DOWNRANK"
    assert rec["candidates"][2]["blind_read"]["verdict"] == "PASS"
    assert any("零上下文路人盲读（Step 6C，第 1 轮）：通过 1 条、剧透降权 1 条、看不懂淘汰 1 条" in ln for ln in picked[2])


def test_step6c_all_rejected_triggers_rewrite_with_blind_read_feedback(tmp_path):
    r0 = [_cand("随手掏出那个东西咋了"), _cand("那个红黄绿其实不是那样的")]
    r1 = [_cand("半夜在大UP主直播间撞见自己起的羞耻ID！"), _cand("跟大猫面面相觑我也不敢动！")]
    all_reject = json.dumps({
        "readings": [
            {"index": 0, "understandable": False, "spoiled": False, "verdict": "REJECT", "why": "黑话发懵"},
            {"index": 1, "understandable": False, "spoiled": False, "verdict": "REJECT", "why": "指代悬空"},
        ]
    }, ensure_ascii=False)
    all_pass = json.dumps({
        "readings": [
            {"index": 0, "understandable": True, "spoiled": False, "verdict": "PASS", "why": "社死现场直观"},
            {"index": 1, "understandable": True, "spoiled": False, "verdict": "PASS", "why": "画面感强"},
        ]
    }, ensure_ascii=False)
    cpa = FakeCpa([_answer(*r0), _answer(*r1)], blind_read=[all_reject, all_pass],
                  pick=[pick_answer([0, 1]), pick_answer([0, 1])])
    ctx = _setup_clip(tmp_path, cpa)

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert not any(c.startswith("title-judge-r0") for c in cpa.calls)   # round 0 rewritten unjudged
    regen = cpa.title_prompts[1]
    assert "零上下文路人盲读：看不懂（淘汰） — 黑话发懵" in regen
    assert picked[0] == "【李豆沙】半夜在大UP主直播间撞见自己起的羞耻ID！"


def test_step6b_and_step6c_fall_back_gracefully_without_failing_step(tmp_path):
    bodies = ["她半分钟后真的急眼了！", "这一段她越讲越心虚了！"]
    cpa = FakeCpa([_answer(*map(_cand, bodies))], polish=[None], blind_read=[None], pick=[pick_answer([1, 0])])
    ctx = _setup_clip(tmp_path, cpa)

    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == f"【李豆沙】{bodies[1]}"
    rec = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    assert rec["polish_calls"][0]["fell_back"] is True
    assert rec["blind_read_calls"][0]["fell_back"] is True


def test_pure_gemini_title_routing_uses_neon_and_hydrogen(tmp_path, monkeypatch):
    # Default lane_rules (`pure_gemini: true`) routes the full title chain to Neon + Hydrogen without touching non-title purposes
    assert step_io._cpa_settings_of("title")[:3] == ("gemini-4-neon", "high", 32768)
    assert step_io._cpa_settings_of("title-read")[:3] == ("gemini-4-neon", "medium", 32768)
    assert step_io._cpa_settings_of("title-merge")[:3] == ("gemini-4-neon", "high", 32768)
    assert step_io._cpa_settings_of("title-context")[:3] == ("gemini-4-neon", "high", 32768)
    assert step_io._cpa_settings_of("title-polish")[:3] == ("gemini-4-neon", "high", 32768)
    assert step_io._cpa_settings_of("title-blind-read")[:3] == ("gemini-4-hydrogen", "medium", None)
    assert step_io._cpa_settings_of("title-pick")[:3] == ("gemini-4-neon", "high", 32768)
    assert step_io._cpa_settings_of("title-judge")[:3] == ("gemini-4-neon", "high", 32768)
    assert step_io._cpa_settings_of("boundary")[:2] == ("gpt-6.2-sol", "high")

    # MANUAL_LANE_TITLE_PURE_GEMINI=0 cleanly opts out of pure Gemini override
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "0")
    assert step_io._cpa_settings_of("title")[:2] == ("gpt-6.2-sol", "medium")
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")
    assert step_io._cpa_settings_of("title")[:3] == ("gemini-4-neon", "high", 32768)

    # End-to-end pick_title under pure Gemini records Neon for 6A/6B/pick/judge and Hydrogen for 6C blind read
    seen_models: dict[str, tuple[str, str]] = {}

    class RecordingCpa(FakeCpa):
        def ask(self, *, call_id, prompt_text, model, effort, remote_dir, max_output_tokens=None):
            seen_models[call_id] = (model, effort)
            return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort,
                               remote_dir=remote_dir, max_output_tokens=max_output_tokens)

    bodies = ["她半分钟后真的急眼了！", "这一段她越讲越心虚了！"]
    cpa = RecordingCpa([_answer(*map(_cand, bodies))], pick=[pick_answer([0, 1])])
    ctx = _setup_clip(tmp_path / "env_pure", cpa)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert seen_models["title"] == ("gemini-4-neon", "high")
    assert seen_models["title-polish-r0"] == ("gemini-4-neon", "high")
    assert seen_models["title-blind-read-r0"] == ("gemini-4-hydrogen", "medium")
    assert seen_models["title-pick-r0"] == ("gemini-4-neon", "high")
    assert seen_models["title-judge-r0-1"] == ("gemini-4-neon", "high")

    # Also works via lane_rules.json `title_pipeline.pure_gemini: true` (when env is unset)
    monkeypatch.delenv("MANUAL_LANE_TITLE_PURE_GEMINI", raising=False)
    doc = json.loads(lane_rules.RULES_FILE.read_text(encoding="utf-8"))
    doc["title_pipeline"]["pure_gemini"] = True
    rules_path = tmp_path / "pure_gemini_rules.json"
    rules_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("MANUAL_LANE_RULES", str(rules_path))
    assert step_io._cpa_settings_of("title")[:2] == ("gemini-4-neon", "high")
    assert step_io._cpa_settings_of("title-blind-read")[:2] == ("gemini-4-hydrogen", "medium")

def test_pure_gemini_covers_step6_cover_text_and_vision_without_truncation(tmp_path, monkeypatch):
    import importlib.util
    monkeypatch.delenv("MANUAL_LANE_TITLE_PURE_GEMINI", raising=False)
    monkeypatch.delenv("MANUAL_LANE_VISION_MODEL", raising=False)
    assert step_io._cpa_settings_of("cover-brief")[:3] == ("gemini-4-neon", "medium", 32768)
    assert step_io._cpa_settings_of("cover-emote")[:3] == ("gemini-4-neon", "medium", 32768)
    assert step_io._cpa_settings_of("cover-text")[:3] == ("gemini-4-hydrogen", "low", 16384)
    assert step_io._cpa_settings_of("cover-text-fix")[:3] == ("gemini-4-neon", "medium", 32768)
    assert step_io.vision_models() == ("gemini-4-neon", "gemini-4-hydrogen", "low")

    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "0")
    assert step_io._cpa_settings_of("cover-brief")[:2] == ("gpt-6.2-sol", "medium")
    assert step_io.vision_models()[0] == "gpt-6.2-sol"

    remote_dir = Path(step_io.__file__).resolve().parents[3] / "assets/manual_lane/remote"
    monkeypatch.syspath_prepend(str(remote_dir))
    spec = importlib.util.spec_from_file_location("cv_mod_test", remote_dir / "cover_vision.py")
    cv_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cv_mod)
    sent_tokens = []
    from PIL import Image
    img_p = tmp_path / "x.png"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(img_p)
    def fake_send(base, api_key, model, effort, content, max_tokens=1600):
        sent_tokens.append((model, max_tokens))
        return {"status": "completed", "output_text": "{\"ok\": true}", "output": []}
    monkeypatch.setattr(cv_mod, "_send_vision_payload", fake_send)
    calls = []
    ans, reused = cv_mod.vision({"judge_model": "gemini-4-neon", "fallback_model": "gemini-4-hydrogen"},
                                "cand1", "test?", [(str(img_p), 64)], str(tmp_path), calls=calls)
    assert ans == '{"ok": true}' and not reused
    assert sent_tokens == [("gemini-4-neon", 32768)]
