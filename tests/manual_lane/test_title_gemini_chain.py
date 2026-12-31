"""Tests for the title chain's model routing and its blind read: the zero-context blind read
(`prompts/title_blind_read.md`, strictly no subtitles/context) and the pure Gemini (`gemini-4-neon` + `gemini-4-hydrogen`)
configuration via `lane_rules.json` and env switch.  The writer's own polish and ranking calls are gone : one
writer answer in references/writer-prompt.md's shape.

Offline fakes only: no network, no SSH, no paid API calls."""

from __future__ import annotations

import json
from pathlib import Path


from fakes import FakeCpa, FakeRemote, make_ctx, ranked, srt

from src.autoslice.manual_lane import lane_rules
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import step_io
from src.autoslice.manual_lane.runner import StepOutcome

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "assets/manual_lane/prompts"


def _cand(body: str, *, landing: int = 1, on_stage=("李豆沙",)):
    return {"sells": "事", "landing": landing, "pairing": "x", "title_body": body, "cover_lines": ["破防了", "半分钟就崩"],
            "on_stage": list(on_stage), "involved": [], "support": "", "why": "x"}


def _answer(*cands):
    return json.dumps({"candidates": list(cands), "order": list(range(len(cands)))}, ensure_ascii=False)


def _setup_clip(tmp_path: Path, cpa, *, subtitle_text: str | None = None):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(subtitle_text if subtitle_text is not None else srt(3), encoding="utf-8")
    return ctx


def test_blind_read_prompt_has_no_context_slot():
    blind_md = (PROMPTS_DIR / "title_blind_read.md").read_text(encoding="utf-8")
    assert "{candidates}" in blind_md
    assert (
        "V圈常见词" in blind_md
        and "省掉关键过桥动作或抽空脑洞假设前提的跳脱句" in blind_md
        and "前后两句看不出有什么关系" in blind_md
    )
    for forbidden in ("{context}", "{subtitles}", "{main_line}", "{punchline}", "{circle_context}", "{fans_name}"):
        assert forbidden not in blind_md, f"blind-read prompt must never accept {forbidden}"
    for gone in ("title.md", "title_polish.md", "title_pick.md", "title_lean_writer.md"):
        assert not (PROMPTS_DIR / gone).exists(), gone


ASTRA_PURPOSES = ("title-merge", "title", "cover-blind-read")
STEP6_PURPOSES = ("title-context", "title-judge",
                  "cover-brief", "cover-emote", "cover-text", "cover-text-fix", "cover-blocks",
                  "title-blind-read", "cover-spoiler-read", "session-work")


def test_step6_text_goes_to_the_default_model_on_the_ordinary_path(tmp_path, monkeypatch):



    monkeypatch.delenv("MANUAL_LANE_TITLE_PURE_GEMINI", raising=False)
    monkeypatch.delenv("MANUAL_LANE_VISION_MODEL", raising=False)
    assert lane_rules.rules("title_pipeline")["pure_gemini"] is False
    default = lane_rules.rules("cpa")["model"]
    assert default == "gpt-6.2-sol"
    for purpose in STEP6_PURPOSES:
        assert step_io._cpa_settings_of(purpose)[0] == default, purpose
    for purpose in ASTRA_PURPOSES:
        assert step_io._cpa_settings_of(purpose)[0] == "gpt-6.3-astra", purpose
    assert step_io.vision_models()[0] == lane_rules.rules("cpa")["vision_model"] == default

    seen: dict[str, str] = {}

    class RecordingCpa(FakeCpa):
        def ask(self, *, call_id, prompt_text, model, effort, remote_dir, max_output_tokens=None):
            seen[call_id] = model
            return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort,
                               remote_dir=remote_dir, max_output_tokens=max_output_tokens)

    bodies = ["她半分钟后真的急眼了！", "这一段她越讲越心虚了！"]
    ctx = _setup_clip(tmp_path, RecordingCpa([ranked(_answer(*map(_cand, bodies)), [0, 1])]))
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert seen["title"] == "gpt-6.3-astra" and seen["title-judge-r0-1"] == default
    assert seen["title-blind-read-r0"] == default
    assert seen["cover-blind-read-r0"] == "gpt-6.3-astra"
    assert "gemini-4-neon" not in seen.values() and "gemini-4-hydrogen" not in seen.values()


def test_no_text_purpose_outside_the_pure_gemini_table_names_a_gemini_model():
    # U764: every text or image-reading call is Sol.  A purpose in `effort.purposes` names no Gemini model; only
    # `title_pipeline.gemini_models` (the opt-in pure_gemini switch) and the listening levels may name Gemini.
    purposes = lane_rules.resolve_purposes(lane_rules.rules("effort")["purposes"])
    pinned = {name: entry["model"] for name, entry in purposes.items() if entry.get("model")}
    assert not {name: model for name, model in pinned.items() if "gemini" in model.lower()}, pinned
    cpa = lane_rules.rules("cpa")
    assert "gemini" not in f"{cpa['model']}{cpa['vision_model']}".lower()
    assert lane_rules.rules("title_pipeline")["pure_gemini"] is False
    assert lane_rules.rules("subtitle_models")["mode"] == "sol"


def test_pure_gemini_title_routing_uses_neon_and_hydrogen(tmp_path, monkeypatch):
    # The opt-in switch (`pure_gemini: true` or the env) routes the full title chain to Neon + Hydrogen without touching non-title purposes
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")
    assert step_io._cpa_settings_of("title")[:3] == ("gemini-4-neon", "medium", 32768)
    assert step_io._cpa_settings_of("title-merge")[:3] == ("gemini-4-neon", "medium", 16384)
    assert step_io._cpa_settings_of("title-context")[:3] == ("gemini-4-neon", "low", 16384)
    assert step_io._cpa_settings_of("title-blind-read")[:3] == ("gemini-4-hydrogen", "low", None)
    assert step_io._cpa_settings_of("title-judge")[:3] == ("gemini-4-neon", "medium", 16384)
    assert step_io._cpa_settings_of("boundary")[:2] == ("gpt-6.2-sol", "high")

    # MANUAL_LANE_TITLE_PURE_GEMINI=0 cleanly opts out of pure Gemini override
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "0")
    assert step_io._cpa_settings_of("title")[:2] == ("gpt-6.3-astra", "medium")
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")
    assert step_io._cpa_settings_of("title")[:3] == ("gemini-4-neon", "medium", 32768)

    # End-to-end pick_title under pure Gemini records Neon for the writer and the judge and Hydrogen for the blind read
    seen_models: dict[str, tuple[str, str]] = {}

    class RecordingCpa(FakeCpa):
        def ask(self, *, call_id, prompt_text, model, effort, remote_dir, max_output_tokens=None):
            seen_models[call_id] = (model, effort)
            return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort,
                               remote_dir=remote_dir, max_output_tokens=max_output_tokens)

    bodies = ["她半分钟后真的急眼了！", "这一段她越讲越心虚了！"]
    cpa = RecordingCpa([ranked(_answer(*map(_cand, bodies)), [0, 1])])
    ctx = _setup_clip(tmp_path / "env_pure", cpa)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert seen_models["title"] == ("gemini-4-neon", "medium")
    assert seen_models["title-blind-read-r0"] == seen_models["cover-blind-read-r0"] == ("gemini-4-hydrogen", "low")
    assert seen_models["title-judge-r0-1"] == ("gemini-4-neon", "medium")

    # Also works via lane_rules.json `title_pipeline.pure_gemini: true` (when env is unset)
    monkeypatch.delenv("MANUAL_LANE_TITLE_PURE_GEMINI", raising=False)
    doc = json.loads(lane_rules.RULES_FILE.read_text(encoding="utf-8"))
    doc["title_pipeline"]["pure_gemini"] = True
    rules_path = tmp_path / "pure_gemini_rules.json"
    rules_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("MANUAL_LANE_RULES", str(rules_path))
    assert step_io._cpa_settings_of("title")[:2] == ("gemini-4-neon", "medium")
    assert step_io._cpa_settings_of("title-blind-read")[:2] == ("gemini-4-hydrogen", "low")

def test_pure_gemini_covers_step6_cover_text_and_vision_without_truncation(tmp_path, monkeypatch):
    import importlib.util
    monkeypatch.setenv("MANUAL_LANE_TITLE_PURE_GEMINI", "1")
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



def test_rejected_card_skips_judging_and_explains_the_rewrite(tmp_path):
    reject = json.dumps({"readings": [{"index": 0, "understandable": False, "spoiled": False,
                                       "verdict": "REJECT", "why": "黑话发懵"}]})
    cpa = FakeCpa([_answer(_cand("她半分钟后真的破防了")), _answer(_cand("这一段她越讲越心虚了"))],
                  blind_read=[reject])
    picked = si.pick_title(_setup_clip(tmp_path, cpa))
    assert not isinstance(picked, StepOutcome), picked
    assert not any(c.startswith("title-judge-r0") for c in cpa.calls)
    assert "黑话发懵" in cpa.title_prompts[1]
    assert picked[0] == "【李豆沙】这一段她越讲越心虚了"


def test_blind_reads_isolate_the_pair_and_a_spoiler_flag_keeps_the_writers_order(tmp_path):
    first, second = "她半分钟后真的破防了", "这一段她越讲越心虚了"
    downrank = json.dumps({"readings": [{"index": 0, "understandable": True, "spoiled": True,
                                         "verdict": "DOWNRANK", "why": "能猜到结局"}]})
    cpa = FakeCpa([_answer(_cand(first), _cand(second))], blind_read=[downrank])
    marker = "字幕里独有的那句话"
    ctx = _setup_clip(tmp_path, cpa, subtitle_text=f"1\n00:00:00,000 --> 00:00:01,000\n{marker}\n")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】" + first
    assert marker in cpa.title_prompts[0]
    prompts = {c: p for c, p in zip(cpa.calls, cpa.prompts) if "-blind-read-" in c}
    assert set(prompts) == {"title-blind-read-r0", "cover-blind-read-r0"}
    for call, prompt in prompts.items():
        assert "半分钟就崩" in prompt and (first in prompt) == call.startswith("title-")
        assert all(x not in prompt for x in (second, marker, "李豆沙讲了她的主线", "我才不买呢，顶多买一点"))


def test_unavailable_card_read_warns_and_preserves_the_candidate(tmp_path):
    cpa = FakeCpa([_answer(_cand("她半分钟后真的破防了"))], blind_read=["{}"] * 10)
    picked = si.pick_title(_setup_clip(tmp_path, cpa))
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】她半分钟后真的破防了"
    assert any("卡片零上下文盲读未做成" in line for line in picked[2])
    assert any(c.startswith("title-judge-r0") for c in cpa.calls)
