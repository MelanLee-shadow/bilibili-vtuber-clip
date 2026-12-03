"""Exercise U608 through the ordinary step-6 entry with fake CPA and fake media host."""

import json
import re

from fakes import FakeCpa, FakeRemote, cover_verdict, fake_cover, make_ctx, srt

from src.autoslice import cover_layout_rotation
from src.autoslice.manual_lane import cover_layout_feedback, step6_title
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.step6_cover import cover_layout_table


def _intent(*ids):
    table = cover_layout_rotation.load_table(cover_layout_table())
    by_id = {row["template_id"]: row for row in table["templates"]}
    return {"table": table, "templates": [by_id[ident] for ident in ids], "index": 0,
            "history": ["top-two"], "session_history": ["top-two"]}


def _title(lines):
    return json.dumps({"candidates": [{"title": "【李豆沙】半分钟后她破防了", "on_stage": ["李豆沙"],
                                      "punchline_person": "她破防了",
                                      "swap_check": {"holds_with_other_host": False, "reason": "测试"}}],
                       "recommended": 0, "cover_lines": lines}, ensure_ascii=False)


def _run(tmp_path, monkeypatch, *, template, initial, answer, refusal, always_refuse=False,
         next_templates=(), extra_answers=()):
    attempts = []
    monkeypatch.setattr(cover_layout_feedback, "prepare", lambda ctx, names: _intent(template, *next_templates))

    def remote_script(name, body, remote):
        if not name.startswith("s6-cover-job"):
            return RemoteResult(0, "", "")
        file = re.search(r"cover/(job-[^ ]+\.json)", body).group(1)
        job = json.loads(remote.files[f"/r/clip/cover/{file}"])
        attempts.append((job["layout_target"], job["lines"], job.get("column_rows")))
        refusal_reason = refusal(job)
        if always_refuse or refusal_reason:
            detail = refusal_reason if isinstance(refusal_reason, str) else "RENDER_REFUSED: 58px < 120px"
            row = {"id": job["routes"][0], "route": job["routes"][0], "status": "RENDER_FAILED",
                   "failure": f"LAYOUT_TEXT_REFUSED: {template}: {detail}"}
            remote.files[f"/r/clip/cover/cand/{job['result']}"] = json.dumps({"rows": [row], "calls": []}).encode()
            return RemoteResult(23, row["failure"], "")
        fake_cover(remote, "/r/clip", rows=[("screenshot", cover_verdict(people=("李豆沙",), face=(1250, 300, 1650, 760)))],
                   body=body)
        return RemoteResult(0, "", "")

    cpa = FakeCpa([_title(initial), *(json.dumps(item, ensure_ascii=False) for item in (answer, *extra_answers))])
    remote = FakeRemote(on_script=remote_script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    out = step6_title.step6_title_cover(ctx)
    return out, ctx, cpa, attempts


def test_side_refusal_returns_capacity_to_writer_and_keeps_side(tmp_path, monkeypatch):
    out, ctx, cpa, attempts = _run(tmp_path, monkeypatch, template="side-left", initial=["小李当小不可以吗"],
                                    answer={"cover_lines": ["小李不行吗"]}, refusal=lambda job: len(job["lines"][-1]) > 5)
    assert out.ok, (out.reason, out.note)
    assert attempts[0][:2] == ("side-left", ["小李当小不可以吗"])
    assert attempts[-1][:2] == ("side-left", ["小李不行吗"])
    prompt = next(text for name, text in cpa._rows if name == "cover-layout-mend-1")
    assert "58px" in prompt and "side-left" in prompt and "120px" in prompt
    assert "可以同时改短两行、增减行数或换行" in prompt
    title_prompt = next(text for name, text in cpa._rows if name == "title")
    assert "side-left" in title_prompt and "最多 9 字" in title_prompt
    saved = json.loads((ctx.clip_dir / "title/candidates.json").read_text())
    assert saved["cover_route"]["chosen"]["template_id"] == "side-left"
    assert saved["cover_lines"] == ["小李不行吗"]
    assert json.loads((ctx.clip_dir / "title/accepted.json").read_text())["cover_lines"] == ["小李不行吗"]
    assert "recent_repeat_forced" not in json.dumps(saved, ensure_ascii=False)


def test_real_58px_refusal_flows_to_rewrite_and_returns_to_the_side(tmp_path, monkeypatch):
    import importlib.util
    import os
    from pathlib import Path

    import pytest
    from PIL import Image

    from assets.manual_lane.remote import cover_fast_text
    from src.autoslice.manual_lane.step6_cover import COVER_RENDERER, COVER_STYLES

    font = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
    if not font.is_file() or not COVER_RENDERER.is_file():
        pytest.skip("local cover font or renderer unavailable")
    loader = importlib.util.spec_from_file_location("u608_flow_renderer", COVER_RENDERER)
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer = cover_fast_text.fast_renderer(renderer)
    renderer.install_table(renderer.load_styles(COVER_STYLES))
    background = Image.new("RGBA", (1920, 1080), "white")

    def real_refusal(job):
        spec = {"face": [800, 300, 1200, 700], "layout": "left",
                "lines": [{"text": line} for line in job["lines"]]}
        try:
            renderer._attempt(spec, spec["lines"], str(font), background, background.convert("RGB"), renderer.STYLES[0])
        except SystemExit as exc:
            return "RENDER_REFUSED: " + str(exc)
        return False

    out, ctx, cpa, attempts = _run(tmp_path, monkeypatch, template="side-left", initial=["小李当小不可以吗"],
                                    answer={"cover_lines": ["不行吗"]}, refusal=real_refusal)
    assert out.ok, (out.reason, out.note)
    assert attempts[0][:2] == ("side-left", ["小李当小不可以吗"])
    assert attempts[-1][:2] == ("side-left", ["不行吗"])
    assert "58px" in next(text for name, text in cpa._rows if name == "cover-layout-mend-1")
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_route"]["chosen"]["template_id"] == "side-left"


def test_diagonal_long_punch_is_rewritten_to_template_limit(tmp_path, monkeypatch):
    out, _, cpa, attempts = _run(tmp_path, monkeypatch, template="diagonal", initial=["情境", "超过七个字笑点哦"],
                                  answer={"cover_lines": ["情境", "这是笑点"]},
                                  refusal=lambda job: len(job["lines"][-1]) > 7)
    assert out.ok, (out.reason, out.note)
    assert attempts[-1][0] == "diagonal" and len(attempts[-1][1][-1]) <= 7
    assert "笑点行最多 7 字" in next(text for name, text in cpa._rows if name == "cover-layout-mend-1")


def test_column_rewrite_supplies_actual_rows(tmp_path, monkeypatch):
    answer = {"cover_lines": ["小李不行吗"], "column_rows": [{"text": "小李", "punch": True},
                                                                 {"text": "不行吗", "punch": True}]}
    out, _, _, attempts = _run(tmp_path, monkeypatch, template="column-left", initial=["小李当小不可以吗"], answer=answer,
                                refusal=lambda job: not job.get("column_rows"))
    assert out.ok, (out.reason, out.note)
    assert attempts[-1][0] == "column-left" and attempts[-1][2] == answer["column_rows"]


def test_all_fresh_layouts_failing_is_recorded_as_failure(tmp_path, monkeypatch):
    out, _, _, _ = _run(tmp_path, monkeypatch, template="side-left", initial=["小李当小不可以吗"],
                          answer={"cover_lines": ["小李不行吗"]}, refusal=lambda job: True, always_refuse=True)
    assert not out.ok and out.reason == "COVER_LAYOUTS_EXHAUSTED"
    assert "RECENT_REPEAT_FORCED" in out.note and any("RECENT_REPEAT_FORCED" in line for line in out.process)


def test_no_fresh_layout_stops_before_asking_the_title_writer(tmp_path, monkeypatch):
    monkeypatch.setattr(cover_layout_feedback, "prepare", lambda ctx, names: _intent())
    cpa = FakeCpa([_title(["小李不行吗"])])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    out = step6_title.step6_title_cover(ctx)
    assert not out.ok and out.reason == "COVER_LAYOUTS_EXHAUSTED"
    assert "RECENT_REPEAT_FORCED" in out.note and not any(name == "title" for name in cpa.calls)


def test_no_fresh_layout_still_allows_published_cover_reuse_to_be_considered(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.runner import StepOutcome

    monkeypatch.setattr(cover_layout_feedback, "prepare", lambda ctx, names: _intent())
    monkeypatch.setattr(step6_title, "pick_title", lambda ctx: StepOutcome(False, reason="TITLE_REACHED"))
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([_title(["小李不行吗"])]))
    ctx.state.data["revised_from"] = {"cid": "previous"}
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    assert step6_title.step6_title_cover(ctx).reason == "TITLE_REACHED"


def test_fitting_cover_does_not_invoke_layout_rewrite(tmp_path, monkeypatch):
    out, _, cpa, attempts = _run(tmp_path, monkeypatch, template="side-left", initial=["小李不行吗"],
                                  answer={"cover_lines": ["unused"]}, refusal=lambda job: False)
    assert out.ok, (out.reason, out.note)
    assert attempts[0][0] == "side-left"
    assert not any(name.startswith("cover-layout-mend") for name in cpa.calls)


def test_two_repairs_stay_on_same_layout_before_trying_the_next(tmp_path, monkeypatch):
    out, ctx, cpa, attempts = _run(
        tmp_path, monkeypatch, template="side-left", next_templates=("diagonal",), initial=["情境", "小李当小不可以吗"],
        answer={"cover_lines": ["情境", "小李不行吗"]}, extra_answers=({"cover_lines": ["情境", "不行吗"]},),
        refusal=lambda job: job["layout_target"] == "side-left")
    assert out.ok, (out.reason, out.note)
    prompts = [prompt for name, prompt in cpa._rows if name.startswith("cover-layout-mend-")]
    assert len(prompts) == 2 and all("side-left" in prompt for prompt in prompts)
    assert attempts[0][0] == "side-left" and attempts[-1][:2] == ("diagonal", ["情境", "不行吗"])
    assert json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_route"]["chosen"]["template_id"] == "diagonal"


def test_image_budget_is_spent_only_when_a_generation_was_attempted():
    from types import SimpleNamespace

    ctx = SimpleNamespace(_cover_layout_intent={})
    first = {}
    cover_layout_feedback.limit_generated_picture(ctx, first)
    cover_layout_feedback.remember_generated_picture(ctx, [])
    next_job = {}
    cover_layout_feedback.limit_generated_picture(ctx, next_job)
    assert not first["layout_reuse_only"] and not next_job["layout_reuse_only"]
    cover_layout_feedback.remember_generated_picture(ctx, [{"kind": "image_edit"}])
    cover_layout_feedback.limit_generated_picture(ctx, next_job)
    assert next_job["layout_reuse_only"]
