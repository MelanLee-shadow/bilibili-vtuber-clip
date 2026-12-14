"""Face coverage for multiple people, including pre-existing frame readings."""

import importlib.util
import json
from types import SimpleNamespace

import pytest
import title_skill_pin
from PIL import Image, ImageDraw, ImageFilter

from src.autoslice.manual_lane import step6_cover
from src.autoslice.manual_lane.step_io import REMOTE_TOOLS
from test_cover_side import side


def test_existing_frame_question_collects_every_guest_face_without_another_call(tmp_path):
    loader = importlib.util.spec_from_file_location("test_all_faces_picker", REMOTE_TOOLS / "pick_frame.py")
    picker = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(picker)
    payload = {"danmaku": [], "person": [[100, 100, 700, 900]], "face": [[200, 200, 400, 400]],
               "guest": [[800, 100, 1200, 900], [1300, 100, 1800, 900]],
               "guest_faces": [[850, 200, 1050, 400], [1400, 220, 1600, 420]]}
    boxes = picker.read_boxes(json.dumps(payload))
    assert boxes["guest_faces"] == payload["guest_faces"]
    _, _, accepted = step6_cover._frame_choice({"chosen": 1.0, "boxes": boxes}, 1.0, [1.0])
    spec = step6_cover.frame_ui_spec(accepted, [])
    assert spec["face_src"] == payload["face"] + payload["guest_faces"]
    assert spec["guest_face_coverage"] is True
    assert "guest_faces" in picker.BOX_QUESTION
    assert picker.READING_KEY.startswith(picker.LEGACY_BOX_QUESTION)
    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    source.write_text(json.dumps(spec), encoding="utf-8")
    cover = {"frame": str(frame), "crop": [0, 0, 1920], "face": payload["face"][0], "keep": []}
    side.register_background_faces({"frame": str(frame), "screenshot_spec": str(source), "source_guest_boxes": payload["guest"]},
                                   str(frame), cover)
    assert cover["live_faces"] == payload["face"] + payload["guest_faces"]
    assert cover.get("unverified_face_regions", []) == []


def test_old_frame_guest_coverage_is_guarded_until_measured(tmp_path):
    from assets.manual_lane.remote import cover_pixel_audit

    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    source.write_text(json.dumps({"frame": str(frame), "face_src": [[900, 50, 1050, 200]]}), encoding="utf-8")
    guest_body, guest_face = [400, 400, 800, 900], [500, 500, 700, 700]
    job = {"screenshot_spec": str(source), "source_guest_boxes": [guest_body]}
    spec = {"frame": str(frame), "crop": [0, 0, 1920], "face": [900, 50, 1050, 200],
            "lines": [{"text": "字"}], "keep": []}
    side.register_background_faces(job, str(frame), spec)
    assert spec["unverified_face_regions"] == [guest_body]

    renderer = SimpleNamespace(W=1920, H=1080, SAFE_X0=260, SAFE_X1=1660, FACE=title_skill_pin.skill_module("face_zones"))
    background, glyph = Image.new("RGBA", (1920, 1080), "white"), Image.new("RGBA", (60, 60), "black")
    renderer.background = lambda _: background.copy()
    renderer.line_layer = lambda *_: glyph.copy()
    row = {"text": "字", "size": 120, "color": "x", "stroke": "x", "tilt": 0,
           "x": 550, "y": 550, "w": 60, "h": 60}
    final = background.copy()
    shadow = Image.new("RGBA", glyph.size)
    shadow.putalpha(glyph.getchannel("A").point(lambda a: int(a * 0.4)))
    final.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)), (559, 563))
    final.alpha_composite(glyph, (550, 550))
    font = tmp_path / "font"
    font.write_bytes(b"fake font")
    with pytest.raises(ValueError, match="GUEST_FACE_UNVERIFIED"):
        cover_pixel_audit.audit(renderer, spec, [row], str(font), final)
    safe = {**spec, "unverified_face_regions": [[50, 50, 200, 200]]}
    assert cover_pixel_audit.audit(renderer, safe, [row], str(font), final)[2]["status"] == "PASS"

    measured = {"frame": str(frame), "crop": [0, 0, 1920], "face": spec["face"], "keep": []}
    side.register_background_faces(job, str(frame), measured, guests=guest_face, source_guests=[guest_face])
    assert measured.get("unverified_face_regions", []) == [] and guest_face in measured["live_faces"]

    mask = Image.new("L", (1920, 1080))
    ImageDraw.Draw(mask).rectangle(tuple(guest_body), fill=255)
    path = tmp_path / "visible-guest.png"
    mask.save(path)
    split = {**spec, "unverified_face_regions": [], "unverified_face_masks": [{"path": str(path)}]}
    with pytest.raises(ValueError, match="GUEST_FACE_UNVERIFIED"):
        cover_pixel_audit.audit(renderer, split, [row], str(font), final)
    Image.new("L", (1920, 1080)).save(path)
    assert cover_pixel_audit.audit(renderer, split, [row], str(font), final)[2]["status"] == "PASS"


def test_guest_face_boxes_follow_source_frame_scaling():
    loader = importlib.util.spec_from_file_location("test_scaled_faces_picker", REMOTE_TOOLS / "pick_frame.py")
    picker = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(picker)
    payload = {"person": [], "guest": [], "danmaku": [], "face": [], "guest_faces": [[900, 300, 1200, 600]]}
    boxes = picker.read_boxes(json.dumps(payload), frame_size=(1280, 720))
    assert boxes["guest_faces"] == [[600, 200, 800, 400]]
    assert picker.read_boxes(json.dumps({**payload, "guest_faces": None}))["guest_faces"] is None


def test_unknown_guest_face_uses_existing_retry_before_any_rewrite(tmp_path):
    from test_cover_u608_order import _ctx, _measured
    from src.autoslice.manual_lane import cover_layout_feedback as feedback
    from src.autoslice.manual_lane.cover_redo import RetryBudget
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    ctx, cpa = _ctx(tmp_path, [], "bottom")
    original = ["就说一会", "好嘛"]
    failed = CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23",
                               note="LAYOUT_TEXT_REFUSED: GUEST_FACE_UNVERIFIED", capacity=_measured(ctx, 900))
    budget, seen, process = RetryBudget(2), [], []

    def render(lines):
        seen.append((list(lines), ctx._cover_layout_intent.get("locate_missing_guest_faces")))
        return CoverRenderResult(True)

    result, lines = feedback.settle(ctx, failed, original, render, [], process, budget, title="标题")
    assert result.ok and lines == original and seen == [(original, True)]
    assert budget.used == 1 and cpa.calls == []
    assert any("嘉宾脸" in line and "重试" in line for line in process)


def test_existing_retry_flag_reaches_the_screenshot_job(tmp_path):
    from test_cover_guests import CUES, HOST, SUMI, _clip

    ctx = _clip(tmp_path, CUES)
    ctx.remote_dir = "/fake/clip"
    plan = {"roster": {"source": "frame", "layers": [], "line_speakers": [HOST]}, "brief": {},
            "rotation": {}, "locate_missing_guest_faces": True}
    boxes = {"person": [[1000, 100, 1600, 900]], "guest": [[100, 100, 700, 900]]}
    job = step6_cover._cover_job(ctx, ["情境", "笑点"], plan, boxes, "标题", [HOST, SUMI], "主播", ["screenshot"])
    assert job["locate_missing_guest_faces"] is True and job["source_guest_boxes"] == boxes["guest"]


@pytest.mark.parametrize("fractional", [False, True])
def test_legacy_guest_lookup_is_budgeted_and_reused_by_other_routes(tmp_path, fractional):
    from test_cover_side import T, _run

    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    host, guest, body = [900, 50, 1050, 200], [500, 500, 700, 700], [400, 400, 800, 900]
    source.write_text(json.dumps({"frame": str(frame), "face_src": [host]}), encoding="utf-8")
    run = _run(T["bottom"])
    run.frame, run.out = str(frame), str(tmp_path)
    run.job = {"frame": str(frame), "screenshot_spec": str(source), "source_guest_boxes": [body],
               "locate_missing_guest_faces": True}
    calls = []

    def vision(_job, name, question, images, _out):
        calls.append((name, question, images))
        return json.dumps({"guest_faces": [[value + 0.1 for value in guest] if fractional else guest]}), False

    spec = {"frame": str(frame), "crop": [0, 0, 1920], "face": host, "keep": []}
    side.prepare_background(run, "screenshot", spec, None, vision=vision)
    assert guest in spec["live_faces"] and not spec.get("unverified_face_regions") and len(calls) == 1
    run.job["locate_missing_guest_faces"] = False
    another = {"frame": str(frame), "crop": [0, 0, 1920], "face": host, "keep": []}
    side.prepare_background(run, "emote", another, None, vision=vision)
    assert guest in another["live_faces"] and not another.get("unverified_face_regions") and len(calls) == 1
    Image.new("RGB", (1920, 1080), "black").save(frame)
    changed = {"frame": str(frame), "crop": [0, 0, 1920], "face": host, "keep": []}
    side.prepare_background(run, "emote", changed, None, vision=vision)
    assert changed["unverified_face_regions"] == [body] and len(calls) == 1


def test_guest_lookup_never_starts_without_a_refusal_or_budget(tmp_path):
    from test_cover_side import T, _run
    from test_cover_u608_order import _ctx, _measured
    from src.autoslice.manual_lane import cover_layout_feedback as feedback
    from src.autoslice.manual_lane.cover_redo import RetryBudget
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    source.write_text(json.dumps({"frame": str(frame), "face_src": []}), encoding="utf-8")
    run = _run(T["bottom"])
    run.frame, run.out = str(frame), str(tmp_path)
    run.job = {"frame": str(frame), "screenshot_spec": str(source), "source_guest_boxes": [[400, 400, 800, 900]]}
    spec = {"frame": str(frame), "crop": [0, 0, 1920], "face": [900, 50, 1050, 200], "keep": []}
    side.prepare_background(run, "screenshot", spec, None, vision=lambda *_: pytest.fail("unexpected model call"))
    assert spec["unverified_face_regions"] == [[400, 400, 800, 900]]

    ctx, cpa = _ctx(tmp_path / "task", [], "bottom", "top-two")
    failed = CoverRenderResult(False, reason="COVER_RENDER_FAILED_RC23",
                               note="LAYOUT_TEXT_REFUSED: GUEST_FACE_UNVERIFIED", capacity=_measured(ctx, 900))
    seen, budget = [], RetryBudget(2, used=2)
    result, _ = feedback.settle(ctx, failed, ["情境", "笑点"],
                                lambda _lines: seen.append(ctx._cover_layout_intent.get("locate_missing_guest_faces"))
                                or CoverRenderResult(True), [], [], budget, title="标题")
    assert result.ok and seen == [None] and budget.used == 2 and cpa.calls == []


def test_invalid_guest_lookup_is_not_cached(tmp_path):
    from test_cover_side import T, _run

    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    source.write_text(json.dumps({"frame": str(frame), "face_src": []}), encoding="utf-8")
    run = _run(T["bottom"])
    run.frame, run.out = str(frame), str(tmp_path)
    run.job = {"frame": str(frame), "screenshot_spec": str(source), "source_guest_boxes": [[400, 400, 800, 900]],
               "locate_missing_guest_faces": True}
    with pytest.raises(ValueError, match="GUEST_FACE_LOOKUP_FAILED"):
        side.collect_guest_faces(run, lambda *_: ('{"guest_faces": [[1, 2, 3]]}', False))
    assert not (tmp_path / "guest-faces.auto.json").exists()


def test_invalid_guest_face_cache_is_not_treated_as_evidence(tmp_path):
    import hashlib

    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "white").save(frame)
    source.write_text(json.dumps({"frame": str(frame), "face_src": []}), encoding="utf-8")
    boxes = [[400, 400, 800, 900]]
    (tmp_path / "guest-faces.auto.json").write_text(json.dumps({
        "frame_sha256": hashlib.sha256(frame.read_bytes()).hexdigest(), "guest_boxes": boxes,
        "guest_faces": [[1, 2, 3, 4]]}))
    with pytest.raises(ValueError, match="GUEST_FACE_LOOKUP_FAILED"):
        side.read_frame_spec({"frame": str(frame), "screenshot_spec": str(source), "source_guest_boxes": boxes})


def test_failed_guest_lookup_does_not_fall_through_to_paid_generation():
    from src.autoslice.manual_lane import cover_layout_feedback as feedback

    cover = SimpleNamespace(calls=[], process=[], runs=[])
    failed = feedback.free_failure(cover, [{"status": "FAILED", "failure": "GUEST_FACE_LOOKUP_FAILED: provider unavailable"}])
    assert failed is not None and not failed.ok and failed.reason == "CPA_CALL_FAILED"
    assert "GUEST_FACE_LOOKUP_FAILED" in failed.note
