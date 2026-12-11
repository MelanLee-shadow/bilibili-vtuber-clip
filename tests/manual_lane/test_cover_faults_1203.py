"""Offline regressions for the 12-03 cover failures."""

import json
import importlib.util
from types import SimpleNamespace

import pytest
import title_skill_pin
from PIL import Image, ImageFilter

from fakes import FakeCpa, FakeRemote, make_ctx, write_title
from test_cover_u608_order import _ctx, _measured, _refused

from src.autoslice.manual_lane import cover_guests, cover_layout_feedback as feedback
from src.autoslice.manual_lane import step6_cover, step6_title


def test_rewrite_unchanged_is_rejected_before_render_and_reason_is_reused(tmp_path):
    original = ["就说一会", "好嘛好嘛"]
    ctx, cpa = _ctx(tmp_path, [json.dumps({"cover_lines": original}, ensure_ascii=False),
                               json.dumps({"cover_lines": ["就说一会", "好嘛"]}, ensure_ascii=False)], "side-right")
    rendered, process = [], []
    cap = _measured(ctx, 662)
    cover, _ = step6_title._shortened_cover(
        ctx, _refused(cap), original,
        lambda lines: (rendered.append(list(lines)) or step6_title.CoverRenderResult(True)), [], process)
    assert cover.ok and rendered == [["就说一会", "好嘛"]]
    assert any("未改" in line for line in process)
    assert "未改" in cpa.prompts[1]


def test_planning_filters_solo_templates_by_people(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text("字幕", encoding="utf-8")
    monkeypatch.setattr(cover_guests, "roster", lambda *_: {"source": "frame", "needed_on_cover": []})
    monkeypatch.setattr(step6_cover, "_lane_covers", lambda _: [])
    intent = feedback.prepare(ctx, ["李豆沙"])
    assert intent["templates"]
    assert all("solo" in item["applies"]["people"] for item in intent["templates"])


@pytest.mark.parametrize("template_id", ["bottom", "diagonal"])
def test_non_side_refusal_has_recrop_candidates(template_id, monkeypatch):
    from test_cover_u608_order import _compose_run

    compose, run, _ = _compose_run(monkeypatch, {})
    template = next(t for t in run.table["templates"] if t["template_id"] == template_id)
    variants = list(compose.recrops("screenshot", template, run.rules))
    assert len(variants) > 1
    assert any(item["framing"] != template["framing"] for item in variants[1:])


@pytest.mark.parametrize("route", ["emote", "cutout", "ai_sticker"])
def test_layered_route_retries_placement_without_new_generation(route, monkeypatch):
    from test_cover_u608_order import _compose_run
    from src.autoslice.manual_lane.step6_cover import COVER_STYLES

    compose, run, _ = _compose_run(monkeypatch, {})
    run.job["layout_target"] = "bottom"
    run.lines = [{"text": "情境"}, {"text": "笑点"}]
    run.renderer.install_table(run.renderer.load_styles(COVER_STYLES))
    attempts = []

    def make():
        attempts.append((run.job.get("layout_reuse_only"), run.job.get("_recrop_cache_only")))
        run.specs.append(({"face": [700, 300, 1100, 700], "keep": []},))

    run.draw = lambda spec: ({"status": "RENDER_FAILED", "spec": spec,
                              "failure": "RENDER_REFUSED: 脸周围放不下文字"} if len(attempts) == 1 else
                             {"status": "RENDERED", "spec": spec, "punch_font_size": 180})
    compose.compose(run, route, make)
    assert attempts == [(None, None), (True, True)]
    assert not run.job.get("layout_reuse_only") and "_recrop_cache_only" not in run.job
    assert run.layouts[route]["recropped"] and not run.failed


def test_layered_bottom_recrop_moves_the_live_background_face(tmp_path, monkeypatch):
    from test_cover_side import T, _run, _spec, side

    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), "#888888").save(frame)
    frame_spec = tmp_path / "spec.json"
    face = [600, 400, 900, 700]
    frame_spec.write_text(json.dumps({"frame": str(frame), "face_src": [face], "keep": []}), encoding="utf-8")
    run = _run(T["bottom"])
    run.frame, run.job = str(frame), {"screenshot_spec": str(frame_spec)}
    run.column.template = {**T["bottom"], "_recrop": True,
                           "framing": {**T["bottom"]["framing"], "face_frac": 0.3225, "face_top_frac": 0.02}}
    run._frame_head = (face, 350)
    spec = _spec(str(frame))
    spec.update(crop=[0, 0, 1920], face=[1200, 100, 1400, 300], keep=[face])
    side.prepare_background(run, "emote", spec, None)
    assert spec["crop"] != [0, 0, 1920]
    assert spec["live_faces"][0][1] < face[1]
    assert spec["live_faces"][0] in spec["keep"] and face not in spec["keep"]


@pytest.mark.parametrize("fallback_cached", [False, True])
def test_layered_recrop_vision_is_strictly_cache_only(tmp_path, monkeypatch, fallback_cached):
    import hashlib
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    from assets.manual_lane.remote import cover_vision

    image = tmp_path / "frame.png"
    Image.new("RGB", (10, 10), "white").save(image)
    job = {"judge_model": "primary", "fallback_model": "fallback", "_recrop_cache_only": True}
    if fallback_cached:
        key = {"question": hashlib.sha256(b"question").hexdigest(),
               "images": [hashlib.sha256(image.read_bytes()).hexdigest()], "model": "fallback"}
        raw = tmp_path / "locate.fallback.response.json"
        raw.write_text(json.dumps({"output_text": "cached"}), encoding="utf-8")
        (tmp_path / (raw.name + ".key.json")).write_text(json.dumps(key), encoding="utf-8")
    monkeypatch.setattr(cover_vision, "_agy_vision", lambda *_a, **_k: pytest.fail("unexpected model call"))
    calls = []
    if fallback_cached:
        assert cover_vision.vision(job, "locate", "question", [(str(image), 10)], str(tmp_path), calls=calls) == ("cached", True)
    else:
        with pytest.raises(ValueError, match="COVER_RECROP_LOCATE_CACHE_MISS"):
            cover_vision.vision(job, "locate", "question", [(str(image), 10)], str(tmp_path), calls=calls)
    assert calls == []


@pytest.mark.parametrize("template_id", ["bottom", "diagonal", "top-two"])
def test_render_refusal_retries_non_side_crop_before_changing_layout(template_id, monkeypatch):
    from test_cover_u608_order import _compose_run
    from src.autoslice.manual_lane.step6_cover import COVER_STYLES

    compose, run, _ = _compose_run(monkeypatch, {})
    run.job["layout_target"] = template_id
    run.lines = [{"text": "情境"}, {"text": "笑点"}]
    run.renderer.install_table(run.renderer.load_styles(COVER_STYLES))
    attempted = []

    def make():
        attempted.append(dict(run.column.template["framing"]))
        run.specs.append(({"face": [700, 300, 1100, 700], "keep": []},))

    def draw(spec):
        if len(attempted) == 1:
            return {"status": "RENDER_FAILED", "spec": spec, "failure": "RENDER_REFUSED: 脸周围放不下文字"}
        return {"status": "RENDERED", "spec": spec, "punch_font_size": 180}

    run.draw = draw
    compose.compose(run, "screenshot", make)
    assert len(attempted) == 2 and attempted[0] != attempted[1]
    assert run.layouts["screenshot"]["recropped"] and not run.failed


@pytest.mark.parametrize(("template_id", "face"), [
    ("bottom", [800, 300, 1100, 450]), ("diagonal", [800, 225, 1100, 375]),
])
def test_non_side_recrop_reaches_real_renderer_and_pixel_audit(tmp_path, monkeypatch, template_id, face):
    from pathlib import Path
    from test_cover_side import T, _Quiet, _run, _spec, side
    from test_cover_u608_order import _module
    from assets.manual_lane.remote import cover_fast_text, cover_pixel_audit
    from src.autoslice.cover_layout_rotation import load_table
    from src.autoslice.manual_lane.step6_cover import COVER_RENDERER, COVER_STYLES, cover_layout_table
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    font = Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf"
    if not font.is_file() or not COVER_RENDERER.is_file():
        pytest.skip("local renderer or authorised font unavailable")
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    compose = _module("real_recrop_compose_" + template_id, REMOTE_TOOLS / "cover_compose.py")
    renderer = cover_fast_text.fast_renderer(_module("real_recrop_renderer_" + template_id, COVER_RENDERER))
    renderer.install_table(renderer.load_styles(COVER_STYLES))
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), "#7799aa").save(frame)
    run = _run(T[template_id])
    run.job["layout_target"] = template_id
    run.pack, run.guest_boxes, run.lines = [], [], [{"text": "情境"}, {"text": "笑点"}]
    run.renderer, run.table = renderer, load_table(cover_layout_table())
    run.specs, run.failed, run.layouts, run.rows = [], [], {}, []
    run.fail = lambda route, failure: run.failed.append({"id": route, "route": route, "failure": failure})
    run.judge_row = lambda row, _spec: row
    crops = []

    def make():
        spec = _spec(str(frame))
        spec["lines"] = run.lines
        side.solo(run, spec, face, 0, SimpleNamespace(phase=lambda _name: _Quiet()))
        spec["face"] = side.crop_mod.frame_face(face, spec["crop"])
        crops.append(spec["crop"])
        run.specs.append((spec,))

    def draw(spec):
        try:
            image, rows, _ = renderer.render(spec, str(font), content_sha256="1" * 64)
            audit = cover_pixel_audit.audit(renderer, spec, rows, str(font), image)[2]
        except (SystemExit, ValueError) as exc:
            return {"status": "RENDER_FAILED", "spec": spec, "failure": f"RENDER_REFUSED: {exc}"}
        return {"status": "RENDERED", "spec": spec, "punch_font_size": max(row["size"] for row in rows),
                "pixel_audit": audit}

    run.draw = draw
    compose.compose(run, "screenshot", make)
    assert not run.failed and len(crops) >= 2 and crops[0] != crops[1]
    assert run.rows[0]["pixel_audit"]["status"] == "PASS"
    assert "重裁参数" in run.rows[0]["cover_layout_note"]


def test_rewrite_still_too_long_reports_the_offending_line_on_retry(tmp_path):
    original = ["就说一会", "原始文字"]
    ctx, cpa = _ctx(tmp_path, [json.dumps({"cover_lines": ["就说一会", "好嘛好嘛好嘛好吗？"]}, ensure_ascii=False),
                               json.dumps({"cover_lines": ["就说一会", "好嘛"]}, ensure_ascii=False)], "side-right")
    cap, process, rendered = _measured(ctx, 662), [], []
    result, _ = step6_title._shortened_cover(
        ctx, _refused(cap), original,
        lambda lines: (rendered.append(list(lines)) or step6_title.CoverRenderResult(True)), [], process)
    assert result.ok and rendered == [["就说一会", "好嘛"]]
    assert "第 2 行 9 字 > 上限 7" in cpa.prompts[1]


def test_exhausted_rewrite_budget_never_calls_provider_on_cache_miss(tmp_path):
    ctx, cpa = _ctx(tmp_path, [], "side-right")
    intent = ctx._cover_layout_intent
    answer, invalid, unavailable = feedback.mend(
        ctx, "cache-only-test", title="标题", base=["原文"], context="字幕", reasons=["渲染拒绝"],
        template=feedback.current(intent), table=intent["table"], cpa_calls=[], cache_only=True)
    assert answer is None and not unavailable and "预算已用完" in invalid[0] and not cpa.calls


def test_initial_rewrite_budget_exhaustion_advances_to_fitting_layout(tmp_path):
    candidate = json.dumps({"cover_lines": ["就说一会", "好嘛"]}, ensure_ascii=False)
    ctx, cpa = _ctx(tmp_path, [candidate, candidate], "column-right", "bottom")
    process, calls = [], []
    result = step6_title._accepted_cover_text(
        ctx, ["李豆沙"], "【李豆沙】半分钟后她破防了", ["就说一会", "原来如此"],
        {"overall": "FAIL", "fail_reasons": ["封面原话不符"]}, calls, process)
    assert not isinstance(result, step6_title.StepOutcome)
    assert result[0] == ["就说一会", "好嘛"]
    assert ctx._cover_layout_intent["no_rewrite_for"] == ["column-right"]
    seen = []
    cover, _ = step6_title._shortened_cover(
        ctx, _refused({"fits": True}), result[0],
        lambda _lines: (seen.append(feedback.current(ctx._cover_layout_intent)["template_id"])
                        or step6_title.CoverRenderResult(True)), [], process)
    assert cover.ok and seen == ["bottom"]
    assert [call for call in cpa.calls if call.startswith("cover-text-fix")] == ["cover-text-fix-1", "cover-text-fix-2"]
    assert any("预算用尽" in line and "bottom" in line for line in process)


def test_cache_only_rewrite_does_not_call_provider_for_bad_cache(tmp_path):
    from src.autoslice.manual_lane import review_cover
    from src.autoslice.manual_lane.step_io import _cpa_cache_path, _cpa_settings_of

    ctx, cpa = _ctx(tmp_path, [], "side-right")
    model, effort, tokens, _ = _cpa_settings_of("cover-text-fix")
    cache = _cpa_cache_path(ctx, "prompt", effort=effort, model=model, max_output_tokens=tokens)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"rc": 1, "response_text": "{}", "reason": "CPA_QUOTA_REFUSED"}))
    answer, invalid, unavailable = review_cover._ask_mend(ctx, "reuse", "prompt", lambda _: "", [], cache_only=True)
    assert answer is None and invalid and not unavailable and not cpa.calls


def test_pixel_audit_refuses_actual_ink_on_registered_background_face(tmp_path):
    from assets.manual_lane.remote import cover_pixel_audit

    renderer = SimpleNamespace(W=1920, H=1080, SAFE_X0=260, SAFE_X1=1660, FACE=title_skill_pin.skill_module("face_zones"))
    background = Image.new("RGBA", (1920, 1080), "white")
    glyph = Image.new("RGBA", (60, 60), "black")
    renderer.background = lambda _: background.copy()
    renderer.line_layer = lambda *_: glyph.copy()
    spec = {"lines": [{"text": "字"}], "face": [900, 50, 1050, 200],
            "live_faces": [[500, 500, 700, 700]]}
    row = {"text": "字", "size": 120, "color": "x", "stroke": "x", "tilt": 0,
           "x": 550, "y": 550, "w": 60, "h": 60}
    final = background.copy()
    shadow = Image.new("RGBA", glyph.size)
    shadow.putalpha(glyph.getchannel("A").point(lambda a: int(a * 0.4)))
    final.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)), (559, 563))
    final.alpha_composite(glyph, (550, 550))
    font = tmp_path / "font"
    font.write_bytes(b"fake font")
    with pytest.raises(ValueError, match="FACE"):
        cover_pixel_audit.audit(renderer, spec, [row], str(font), final)
    tiny = Image.new("RGBA", (20, 20), "black")
    renderer.line_layer = lambda *_: tiny.copy()
    row.update(w=20, h=20)
    final = background.copy()
    shadow = Image.new("RGBA", tiny.size)
    shadow.putalpha(tiny.getchannel("A").point(lambda a: int(a * 0.4)))
    final.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)), (559, 563))
    final.alpha_composite(tiny, (550, 550))
    assert cover_pixel_audit.audit(renderer, spec, [row], str(font), final)[2]["status"] == "PASS"


def test_895910_shape_real_renderer_is_stopped_by_pixel_audit(tmp_path):
    from pathlib import Path
    from PIL import ImageDraw
    from assets.manual_lane.remote import cover_fast_text, cover_pixel_audit
    from src.autoslice.manual_lane.step6_cover import COVER_RENDERER, COVER_STYLES

    font = Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf"
    if not font.is_file() or not COVER_RENDERER.is_file():
        pytest.skip("local renderer or authorised font unavailable")
    loader = importlib.util.spec_from_file_location("renderer_895910_regression", COVER_RENDERER)
    renderer = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(renderer)
    renderer = cover_fast_text.fast_renderer(renderer)
    renderer.install_table(renderer.load_styles(COVER_STYLES))
    frame = tmp_path / "frame.png"
    picture = Image.new("RGB", (1920, 1080), "#888888")
    ImageDraw.Draw(picture).ellipse((600, 340, 1450, 1050), fill="#eeddbb")
    picture.save(frame)
    spec = {"frame": str(frame), "crop": [0, 0, 1920], "face": [860, 173, 1061, 338],
            "live_faces": [[600, 340, 1450, 1050]], "layout": "bottom",
            "lines": [{"text": "你让我现在说一下嘛"}, {"text": "好嘛好嘛好嘛好吗？"}]}
    image, rows, _ = renderer.render(spec, str(font), content_sha256="1" * 64)
    with pytest.raises(ValueError, match="PIXEL_AUDIT_TEXT_ON_FACE"):
        cover_pixel_audit.audit(renderer, spec, rows, str(font), image)
    spec["live_faces"] = [[50, 50, 150, 150]]
    assert cover_pixel_audit.audit(renderer, spec, rows, str(font), image)[2]["status"] == "PASS"


def test_review_forced_repeat_requests_bounded_rewind(tmp_path):
    from src.autoslice.manual_lane import review_cover

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "cover/cand").mkdir(parents=True)
    (ctx.clip_dir / "cover/review-cover-pending.json").write_text(json.dumps({"status": "active"}), encoding="utf-8")
    (ctx.clip_dir / "cover/cand/choose.json").write_text(json.dumps({
        "chosen": "screenshot", "rows": [{"id": "screenshot", "cover_layout": {"template_id": "top-two"}}]}))
    outcome = review_cover._stop(ctx, {"cpa": []}, "RECENT_REPEAT_FORCED：没有可用构图")
    assert outcome.ok and "title_cover" in outcome.rewind and "review" in outcome.rewind


def test_package_forced_repeat_after_review_requests_rewind(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "cover/cand").mkdir(parents=True)
    (ctx.clip_dir / "cover/cand/choose.json").write_text(json.dumps({
        "chosen": "screenshot", "review_render": {"render": {"template_id": "top-two"}},
        "rows": [{"id": "screenshot", "cover_layout": {
            "template_id": "top-two", "fallback": "recent_repeat_forced"}}]}))
    outcome = feedback.forced_guard(ctx)
    assert outcome.ok and "title_cover" in outcome.rewind


def test_unchanged_cover_after_rewind_uses_remaining_budget(tmp_path, monkeypatch):
    import hashlib
    from src.autoslice.manual_lane import package_guards, review_cover

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "cover/cand").mkdir(parents=True)
    (ctx.clip_dir / "cover/cover.png").write_bytes(b"same cover")
    (ctx.clip_dir / "cover/cand/choose.json").write_text(json.dumps({"chosen": "shot", "rows": [
        {"id": "shot", "cover_layout": {"template_id": "bottom"}}]}))
    ctx.state.record("title_cover", ok=True, reason="", products={}, cpa=[], note="")
    ctx.state.data["rewind"] = {"by": "review", "steps": ["title_cover", "package", "review"]}
    ctx.state.data["cover_retry"] = {"used": 1, "rewinds": 1, "active": True, "rejected": ["top-two"]}
    monkeypatch.setattr(review_cover, "_version", lambda: "same-version")
    (ctx.clip_dir / "cover/review-cover-pending.json").write_text(json.dumps({
        "status": "failed", "detail": "RECENT_REPEAT_FORCED", "version": "same-version",
        "title_cover_at": ctx.state.step("title_cover")["at"],
        "image_sha256": hashlib.sha256(b"same cover").hexdigest()}))
    result, _ = package_guards.check(ctx, ctx.clip_dir / "not-yet-published")
    assert result.ok and "title_cover" in result.rewind
    assert ctx.state.data["cover_retry"]["used"] == 2
    assert ctx.state.data["cover_retry"]["rejected"] == ["top-two", "bottom"]


@pytest.mark.parametrize("route", ["ai_sticker", "cutout", "emote"])
def test_live_background_faces_follow_the_actual_crop_in_every_layer_route(tmp_path, monkeypatch, route):
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("test_1203_candidates", REMOTE_TOOLS / "cover_candidates.py")
    candidates = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(candidates)
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"face_src": [[600, 300, 900, 650], [1100, 320, 1300, 600]]}))
    captured = []

    def render(spec, *_args, **_kwargs):
        captured.append(spec.copy())
        raise SystemExit("fixture stops before rendering")

    run = candidates.Run.__new__(candidates.Run)
    run.job = {"screenshot_spec": str(source), "font": "unused"}
    run.frame, run.expected_people, run.guest_layers = str(frame), 1, []
    run.column = SimpleNamespace(template=None)
    run.renderer = SimpleNamespace(render=render)
    run.text_ink = lambda _spec: ({}, None)
    run.plans = {}
    monkeypatch.setattr(candidates.pack, "row_facts", lambda *_args: None)
    spec = {"frame": str(frame), "crop": [240, 0, 1440], "layout": "bottom", "face": [900, 100, 1100, 300],
            "lines": [{"text": "字"}], "keep": []}
    row = run.draw(route, spec, "test", None, None, None)
    assert row["status"] == "RENDER_FAILED" and len(captured) == 1
    assert [480, 400, 880, 867] in captured[0]["live_faces"]
    assert [1147, 427, 1413, 800] in captured[0]["live_faces"]
    assert all(face in captured[0]["keep"] or face == spec["face"] for face in captured[0]["live_faces"])
    if route == "emote":
        assert spec["face"] in captured[0]["live_faces"]


def test_new_precomposed_route_cannot_skip_background_face_coverage(monkeypatch):
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("test_future_candidates", REMOTE_TOOLS / "cover_candidates.py")
    candidates = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(candidates)
    run = candidates.Run.__new__(candidates.Run)
    run.job, run.frame, run.expected_people, run.guest_layers = {}, "original.png", 1, []
    run.column = SimpleNamespace(template=None)
    spec = {"frame": "new-background.png", "face": [800, 300, 1100, 700], "lines": [{"text": "笑点"}]}
    row = run.draw("new_route", spec, "test", None, None, None)
    assert row["status"] == "RENDER_FAILED" and "BACKGROUND_FACE_COVERAGE_MISSING" in row["failure"]


def test_two_person_planning_keeps_applicable_together_layouts(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text("字幕", encoding="utf-8")
    monkeypatch.setattr(cover_guests, "roster", lambda *_: {"source": "frame", "needed_on_cover": ["嘉宾"]})
    monkeypatch.setattr(step6_cover, "_lane_covers", lambda _: [])
    intent = feedback.prepare(ctx, ["李豆沙", "嘉宾"])
    assert {"bottom", "diagonal", "top-two"} <= {item["template_id"] for item in intent["templates"]}
    assert all("together" in item["applies"]["people"] for item in intent["templates"])


def test_pack_planning_keeps_panels_compositions(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text("字幕", encoding="utf-8")
    monkeypatch.setattr(cover_guests, "roster", lambda *_: {"source": "pack", "needed_on_cover": ["嘉宾"]})
    monkeypatch.setattr(step6_cover, "_lane_covers", lambda _: [])
    intent = feedback.prepare(ctx, ["李豆沙", "嘉宾"])
    assert {"panels-top", "panels-bottom", "panels-diagonal"} <= {t["template_id"] for t in intent["templates"]}
    assert all("panels" in item["applies"]["people"] for item in intent["templates"])


def test_tier_two_records_every_actual_attempt(tmp_path):
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx, _ = _ctx(tmp_path, [], "side-right", "top-two", "bottom")
    intent = ctx._cover_layout_intent
    intent.update(fresh_count=1, tiers={"side-right": 1, "top-two": 2, "bottom": 2})
    cap = _measured(ctx, 1226)
    calls, process = [], []

    def render(_lines):
        ident = feedback.current(intent)["template_id"]
        calls.append(ident)
        return CoverRenderResult(True) if ident == "bottom" else _refused(cap)

    result, _ = step6_title._shortened_cover(ctx, _refused(cap), ["情境", "好嘛好嘛"], render, [], process)
    assert result.ok and calls == ["top-two", "bottom"]
    assert any("构图 top-two（第二档）" in line and "放不下" in line for line in process)
    assert any("构图 bottom（第二档）：通过" in line for line in process)


def test_second_tier_reports_the_895910_history_preferences(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text("字幕", encoding="utf-8")
    date = ctx.session["recording_date"]
    covers = [{"template_id": tid, "recording_date": date} for tid in ("top-two", "side-left", "side-right")]
    monkeypatch.setattr(cover_guests, "roster", lambda *_: {"source": "frame", "needed_on_cover": []})
    monkeypatch.setattr(step6_cover, "_lane_covers", lambda _: covers)
    intent = ctx._cover_layout_intent = feedback.prepare(ctx, ["李豆沙"])
    later = intent["templates"][intent["fresh_count"]:]
    assert {item["template_id"] for item in later} == {"top-two", "side-left", "side-right"}
    assert intent["tier2_exclusions"] == {}
    assert intent["tier2_deprioritized"]["top-two"] == "频道近期内的本场构图"
    assert intent["tier2_deprioritized"]["side-right"] == "频道上一张的字位"


def test_split_ground_faces_use_visible_panel_pixels(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("test_split_1203", REMOTE_TOOLS / "cover_split.py")
    split = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(split)
    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    source.write_text(json.dumps({"face_src": [[400, 400, 700, 700]]}))
    people = [{"kind": "layer", "name": "guest"}]
    made = {"shapes": [[(0, 0), (1920, 0), (1920, 1080), (0, 1080)]]}

    def paste(canvas, sticker):
        from PIL import ImageDraw
        ImageDraw.Draw(canvas).rectangle(sticker["box"], fill=(0, 0, 0, 255))

    run = SimpleNamespace(job={"screenshot_spec": str(source)}, frame=str(frame), out=str(tmp_path),
                          renderer=SimpleNamespace(paste_sticker=paste))
    visible = split.visible_ground_faces(run, "a", people, made, {"guest": {"box": (0, 0, 100, 100)}})
    assert len(visible) == 1 and Image.open(visible[0]["path"]).getpixel((500, 500)) == 255
    hidden = split.visible_ground_faces(run, "b", people, made, {"guest": {"box": (350, 350, 750, 750)}})
    assert hidden == []


def test_review_recomposition_treats_face_collision_as_layout_refusal():
    from src.autoslice.manual_lane import review_cover_recompose as recompose

    doc = {"rows": [{"id": "screenshot", "route": "screenshot", "status": "RENDER_FAILED",
                     "failure": "LAYOUT_TEXT_REFUSED: collab-stacked: PIXEL_AUDIT_FAILED: PIXEL_AUDIT_TEXT_ON_FACE"}]}
    with pytest.raises(recompose.LayoutRefused, match="PIXEL_AUDIT_TEXT_ON_FACE"):
        recompose._match_row(doc, {"template_id": "collab-stacked"})


def test_review_recomposition_accepts_a_verified_recrop_receipt():
    from src.autoslice.manual_lane import review_cover_recompose as recompose

    target, framing = "collab-stacked", {"face_frac": 0.25, "face_top_frac": 0.55}
    layout = {"template_id": target, "tried": [target, target], "recropped": True,
              "recrop_attempts": [{"framing": {"face_frac": 0.38}, "result": "RENDER_REFUSED"},
                                  {"framing": framing, "result": "通过"}],
              "framing": framing, "table_sha256": "table", "text": "top", "rows": "lines",
              "punch_px": 180, "punch_floor_px": 140, "fallback": None}
    row = {"id": "screenshot", "route": "screenshot", "status": "RENDERED", "cover_layout": layout,
           "punch_font_size": 180, "crop_plan": {"layout": "stacked"}, "note": "实片",
           "spec": {"frame": "/r/work/screenshot.stacked.png", "composition": "collab_stacked",
                    "lines": [{"text": "笑点"}]},
           "render": {"template_id": target, "composition": "collab_stacked", "layout": "top", "sizes": [180]}}
    request = {"template_id": target, "pack_layout": "stacked", "job": {"work": "/r/work"},
               "tools": {"layouts.json": "table"}, "allow_soft": False, "lines": ["笑点"]}
    assert recompose._match_row({"rows": [row], "layouts": {"screenshot": layout}}, request) == row


def test_review_recomposes_an_existing_collab_into_panels_without_extra_generation(tmp_path, monkeypatch):
    import re
    from test_cover_review_recompose import _case
    from src.autoslice.manual_lane import review_cover_recompose as recompose

    ctx, kwargs, _, _ = _case(tmp_path, monkeypatch)
    template = next(t for t in kwargs["table"]["templates"] if t["template_id"] == "panels-top")
    kwargs["template"] = template
    remote = ctx.adapters.remote
    original = remote.on_script

    def panels_result(name, body, adapter):
        result = original(name, body, adapter)
        root = re.search(r"(/r/clip/cover/review-recompose/[0-9a-f]+)/launcher.py", body).group(1)
        request = json.loads(adapter.files[f"{root}/request.json"])
        result_path, receipt_path = f"{root}/output/result.json", f"{root}/execution.json"
        doc = json.loads(adapter.files[result_path])
        row = doc["rows"][0]
        layout = row["cover_layout"]
        layout.update(template_id="panels-top", tried=["panels-top"], text="top")
        row["spec"].update(composition="split_panels", frame=f"{request['job']['work']}/screenshot.panels.png")
        row["render"].update(template_id="panels-top", composition="split_panels")
        row["crop_plan"]["layout"] = "split"
        doc["layouts"]["screenshot"] = layout
        payload = recompose._json(doc)
        adapter.files[result_path] = payload
        receipt = json.loads(adapter.files[receipt_path])
        receipt["result_sha256"] = recompose._sha(payload)
        adapter.files[receipt_path] = recompose._json(receipt)
        return result

    remote.on_script = panels_result
    result = recompose.render(ctx, **kwargs)
    assert result.rendered["spec"]["composition"] == "split_panels"
    assert all(call["kind"] == "vision" for call in kwargs["cpa_calls"])


def test_review_keeps_existing_panels_background_for_same_family(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import review_cover, review_cover_recompose

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "cover").mkdir(parents=True)
    (ctx.clip_dir / "cover/job.json").write_text(json.dumps({
        "renderer": "fake", "styles": "fake", "font": "fake", "content_sha256": "1" * 64,
        "rules": {"punch_floor_px": 140}}))
    spec = {"composition": "split_panels", "layout": "top", "face": [800, 500, 1000, 800],
            "lines": [{"text": "旧字"}], "keep": []}
    row = {"spec": spec, "render": {"template_id": "panels-top", "layout": "top", "style_id": "style"},
           "pixel_audit": {"background_rgb_sha256": "same"}}
    table = {"punch_floor_px": 140}
    template = {"template_id": "panels-top", "pack_layout": "split", "text": "top", "rows": "lines"}
    monkeypatch.setattr(review_cover, "_chosen_input", lambda _: ({"chosen": "screenshot"}, row))
    monkeypatch.setattr(feedback, "review_template", lambda _: (table, template, spec))
    monkeypatch.setattr(feedback, "capacity", lambda *_args: {"font_min_px": 120})
    monkeypatch.setattr(feedback, "text_problem", lambda *_args: "")
    monkeypatch.setattr(review_cover_recompose, "render", lambda *_a, **_k: pytest.fail("unnecessary recomposition"))

    def reached_existing_renderer(*_args, **_kwargs):
        raise RuntimeError("existing renderer reached")

    monkeypatch.setattr(review_cover, "_run_remote", reached_existing_renderer)
    with pytest.raises(RuntimeError, match="existing renderer reached"):
        review_cover._render(ctx, ["新字"], title="标题", cpa_calls=[])


def test_rewind_keeps_title_excludes_rejected_layout_and_shares_retry_budget(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import cover_rewind
    from src.autoslice.manual_lane.cover_redo import ClipRetryBudget

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    write_title(ctx.clip_dir, "【李豆沙】半分钟后她破防了")
    (ctx.clip_dir / "title/candidates.json").write_text(json.dumps({"cover_lines": ["原封面字"]}))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text("字幕", encoding="utf-8")
    (ctx.clip_dir / "cover/cand").mkdir(parents=True)
    (ctx.clip_dir / "cover/cand/choose.json").write_text(json.dumps({"chosen": "screenshot", "rows": [
        {"id": "screenshot", "cover_layout": {"template_id": "top-two"}}]}))
    monkeypatch.setattr(cover_guests, "roster", lambda *_: {"source": "frame", "needed_on_cover": []})
    monkeypatch.setattr(step6_cover, "_lane_covers", lambda _: [])
    first = cover_rewind.request(ctx, "RECENT_REPEAT_FORCED", by="review")
    assert first.ok and ClipRetryBudget(ctx, 2).left() == 1
    title, lines, _, calls, _ = feedback.rewind_title(ctx)
    assert title == "【李豆沙】半分钟后她破防了" and lines == ["原封面字"] and calls == []
    assert "top-two" not in {t["template_id"] for t in feedback.prepare(ctx, ["李豆沙"])["templates"]}
    # Replaying an interrupted request consumes no additional budget.
    assert cover_rewind.request(ctx, "RECENT_REPEAT_FORCED", by="review").ok
    assert ClipRetryBudget(ctx, 2).left() == 1
    ctx.state.data["cover_retry"].pop("pending_by")
    ClipRetryBudget(ctx, 2).spend()
    stopped = cover_rewind.request(ctx, "RECENT_REPEAT_FORCED", by="review")
    assert not stopped.ok and "已自动回第 6 步 1 次" in stopped.note


def test_review_refusal_runs_step_six_again_then_reaches_package(tmp_path, monkeypatch):
    """Exercise the real review entry and runner with fake media and CPA, including accepted-title reuse."""
    import re

    import test_review_once as review_once
    from test_review_cover_reaches_package import NEW_LINES, _answer, _run

    original_order = feedback.review_order
    original_prepare = feedback.prepare
    count = []

    def prefer_two_line(ctx, names):
        intent = original_prepare(ctx, names)
        intent["templates"].sort(key=lambda item: item["template_id"] != "bottom")
        return intent

    monkeypatch.setattr(feedback, "prepare", prefer_two_line)

    def first_review_has_no_composition(ctx, names):
        table, options = original_order(ctx, names)
        if (ctx.clip_dir / "cover/review-cover-pending.json").exists():
            count.append(True)
            if len(count) == 1:
                return table, []
        return table, options

    monkeypatch.setattr(feedback, "review_order", first_review_has_no_composition)
    original_factory = review_once._remote

    def distinct_compositions():
        remote = original_factory()
        original = remote.on_script

        def script(name, body, adapter):
            result = original(name, body, adapter)
            if name.startswith("s6-cover-job"):
                job_name = re.search(r"cover/(job-[^ ]+\.json)", body).group(1)
                job = json.loads(adapter.files[f"/r/clip/cover/{job_name}"])
                for route in job["routes"]:
                    path = f"/r/clip/cover/cand/{route}.png"
                    if path in adapter.files:
                        adapter.files[path] += (job.get("layout_target") or "").encode()
            return result

        remote.on_script = script
        return remote

    monkeypatch.setattr(review_once, "_remote", distinct_compositions)
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}))
    assert report.stopped_at is None, (report.reason, (ctx.clip_dir / "PROCESS.md").read_text())
    assert "title_cover" in report.rewinds and len(count) >= 2
    assert len([call for call in cpa.calls if call == "title"]) == 1
    assert ctx.state.data["cover_retry"]["rewinds"] == 1
    assert not ctx.state.data["cover_retry"]["active"]
    assert (ctx.clip_dir / "pkg/cover.png").read_bytes() == (ctx.clip_dir / "cover/cover.png").read_bytes()


def test_package_guard_drives_runner_back_to_six_after_review(tmp_path):
    from src.autoslice.manual_lane import package_guards
    from src.autoslice.manual_lane.runner import Step, StepOutcome, run_clip

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    write_title(ctx.clip_dir, "【李豆沙】半分钟后她破防了")
    (ctx.clip_dir / "title/candidates.json").write_text(json.dumps({"cover_lines": ["原封面字"]}))
    (ctx.clip_dir / "cover/cand").mkdir(parents=True)
    chosen = ctx.clip_dir / "cover/cand/choose.json"
    events = []

    def title_cover(ctx):
        events.append("title_cover")
        if len(events) > 1:
            assert feedback.rewind_title(ctx)[0] == "【李豆沙】半分钟后她破防了"
            chosen.write_text(json.dumps({"chosen": "shot", "rows": [{"id": "shot",
                "cover_layout": {"template_id": "bottom", "fallback": None}}]}))
        else:
            chosen.write_text(json.dumps({"chosen": "shot", "rows": [{"id": "shot",
                "cover_layout": {"template_id": "top-two", "fallback": None}}]}))
        return StepOutcome(True)

    def package(ctx):
        events.append("package")
        if len(events) == 4:
            result, _ = package_guards.check(ctx, ctx.clip_dir / "not-yet-published")
            return result or StepOutcome(True)
        return StepOutcome(True)

    def review(ctx):
        events.append("review")
        if events.count("review") == 1:
            choice = json.loads(chosen.read_text())
            choice["review_render"] = {"render": {"template_id": "top-two"}}
            choice["rows"][0]["cover_layout"]["fallback"] = "recent_repeat_forced"
            chosen.write_text(json.dumps(choice))
            return StepOutcome(True, rewind=("package", "review"))
        return StepOutcome(True)

    report = run_clip(ctx, [Step(6, "title_cover", "封面", title_cover), Step(8, "package", "包", package),
                            Step(9, "review", "复审", review)])
    assert report.stopped_at is None and "title_cover" in report.rewinds
    assert events == ["title_cover", "package", "review", "package", "title_cover", "package", "review"]


def test_no_usable_layout_after_review_stops_only_when_shared_budget_exhausted(tmp_path):
    from src.autoslice.manual_lane import cover_rewind
    from src.autoslice.manual_lane.runner import Step, StepOutcome, run_clip

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "cover/cand").mkdir(parents=True)
    (ctx.clip_dir / "cover/cand/choose.json").write_text(json.dumps({"chosen": "shot", "rows": [
        {"id": "shot", "cover_layout": {"template_id": "top-two"}}]}))
    runs = []

    def title_cover(_ctx):
        runs.append("title_cover")
        return StepOutcome(True) if len(runs) == 1 else StepOutcome(False, reason="COVER_LAYOUTS_EXHAUSTED",
                                                                    note="RECENT_REPEAT_FORCED：没有可用构图")

    report = run_clip(ctx, [Step(6, "title_cover", "封面", title_cover),
                            Step(9, "review", "复审", lambda c: cover_rewind.request(c, "RECENT_REPEAT_FORCED", by="review"))])
    assert report.stopped_at == 6 and report.reason == "COVER_LAYOUTS_EXHAUSTED"
    assert len(runs) == 3 and ctx.state.data["cover_retry"]["rewinds"] == 2
    assert "已自动回第 6 步 2 次" in ctx.state.step("title_cover")["note"]


def test_cover_retry_budget_is_not_inherited_by_a_successor_clip(tmp_path):
    from src.autoslice.manual_lane.revise_run import _successor_state

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    ctx.state.data["cover_retry"] = {"used": 2, "paid_attempted": True, "active": True}
    ctx.state.save()
    successor = _successor_state(tmp_path, ctx.state, "clip_r2", "/r/clip_r2", "clip", "修订", taken=())
    assert "cover_retry" not in successor.data
    assert ctx.state.data["cover_retry"]["used"] == 2


def test_explicitly_forgetting_review_clears_rewind_but_keeps_spent_budget(tmp_path):
    from src.autoslice.manual_lane.stage_package import forget_review

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    ctx.state.data["cover_retry"] = {"used": 1, "paid_attempted": True, "active": True,
                                     "pending_by": "review", "rejected": ["top-two"]}
    forget_review(ctx.state, ctx.clip_dir)
    assert ctx.state.data["cover_retry"] == {"used": 1, "paid_attempted": True}


def test_a_step6_run_outside_a_rewind_chain_starts_its_own_cover_budget(tmp_path):
    from types import SimpleNamespace
    from threading import RLock

    from src.autoslice.manual_lane.cover_redo import ClipRetryBudget

    class _State:
        def __init__(self, data):
            self.data, self.lock = data, RLock()

        def save(self):
            pass

    spent = SimpleNamespace(state=_State({"cover_retry": {"used": 2}}))
    assert ClipRetryBudget(spent, 2, fresh=True).left() == 2      # a later ordinary step-6 run is not starved
    chain = SimpleNamespace(state=_State({"cover_retry": {"used": 2, "active": True}}))
    assert ClipRetryBudget(chain, 2, fresh=True).left() == 0      # inside a review rewind chain the spend is shared
    assert ClipRetryBudget(SimpleNamespace(state=_State({"cover_retry": {"used": 1}})), 2).left() == 1
