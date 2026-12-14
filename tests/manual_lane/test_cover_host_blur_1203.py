"""Exercise live-source blur protection through background preparation and the renderer."""

import importlib.util
import json

from PIL import Image, ImageChops, ImageDraw
import pytest

from src.autoslice.manual_lane import stage_impl
from test_cover_side import T, _run, side


@pytest.fixture
def renderer():
    path = stage_impl.COVER_RENDERER
    if not path.is_file():
        pytest.skip("shared cover renderer not installed")
    loader = importlib.util.spec_from_file_location("host_blur_renderer", path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module


def _frame(tmp_path):
    path = tmp_path / "frame.png"
    image = Image.new("RGB", (1920, 1080), (55, 55, 55))
    draw = ImageDraw.Draw(image)
    for x in range(0, image.width, 8):
        draw.rectangle((x, 0, x + 3, image.height - 1), fill=(230, 230, 230))
    draw.point((20, 20), fill="white")
    draw.point((21, 20), fill="black")
    image.save(path)
    return str(path)


def _run_with_source(tmp_path, renderer, frame, source, persons, guests):
    path = tmp_path / "source.json"
    path.write_text(json.dumps(source), encoding="utf-8")
    run = _run(T["bottom"])
    run.renderer, run.frame = renderer, frame
    run.job.update(frame=frame, screenshot_spec=str(path), source_person_boxes=persons, source_guest_boxes=guests)
    return run


def _sticker(tmp_path):
    path = tmp_path / "sticker.png"
    Image.new("RGBA", (70, 70), "#ff4477").save(path)
    return {"src": str(path), "x": 32, "y": 940, "h": 68, "outline": 0, "cutout": "alpha"}


@pytest.mark.parametrize("route, host_on_right", [("screenshot", True), ("emote", True), ("cutout", False)])
def test_live_host_pixels_are_sharp_while_ui_stays_blurred(tmp_path, renderer, route, host_on_right):
    frame = _frame(tmp_path)
    host = [1410, 360, 1710, 860] if host_on_right else [255, 360, 555, 860]
    face = [1540, 522, 1570, 555] if host_on_right else [360, 522, 390, 555]
    screen = [700, 250, 1370, 910] if host_on_right else [720, 260, 1400, 910]
    guest = [700, 140, 940, 435]
    guest_face = [775, 185, 860, 300]
    # This recognized room bar crosses the host's face and torso. The large screen person is a false body reading.
    bar = [1160, 535, 1720, 720] if host_on_right else [210, 535, 800, 720]
    source = {"frame": frame, "host_faces_src": [face], "face_src": [guest_face, face],
              "guest_face_coverage": True, "room_layout": {
                  "size": [1920, 1080], "header_strokes": [[20, 20, 21, 20]], "bars": [bar],
              }}
    run = _run_with_source(tmp_path, renderer, frame, source, [screen, host], [guest])
    if route != "cutout":
        run._frame_head = face, host[1]
    crop = [120, 70, 1600]
    spec = {**side.read_frame_spec(run.job), "crop": crop}
    assert spec["blur_src"] == [bar]
    if route != "screenshot":
        spec["stickers"] = [_sticker(tmp_path)]
        spec["face"] = [45, 950, 91, 990]
    if route == "cutout":
        # A prepared canvas-space mask also encroaches on the host before refitting.
        spec["blur"] = [[120, 350, 760, 640]]

    side.prepare_background(run, route, spec, None)
    assert side.background_face_error(frame, spec) == ""
    visible_host = side.crop_mod.frame_face(host, crop)
    reference = renderer.background({"frame": frame, "crop": crop})
    output = renderer.background(spec)
    changed = ImageChops.difference(reference.convert("RGB"), output.convert("RGB"))
    assert changed.crop(visible_host).getbbox() is None
    ui = [1240, 575, 1280, 640] if host_on_right else [735, 575, 775, 640]
    assert changed.crop(side.crop_mod.frame_face(ui, crop)).getbbox()
    assert spec["live_host_blur"]["region"] == visible_host
    assert side.crop_mod.frame_face(guest_face, crop) in spec["keep"]


def test_a_real_feathered_mask_and_blanket_subdue_are_hard_refusals(tmp_path, renderer):
    frame = _frame(tmp_path)
    face = [300, 420, 350, 475]
    run = _run_with_source(tmp_path, renderer, frame, {"host_faces_src": [face]}, [[260, 350, 590, 930]], [])
    spec = {"frame": frame, "stickers": [_sticker(tmp_path)], "blur_src": [[260, 380, 480, 580], [700, 200, 830, 400]]}
    side.prepare_background(run, "emote", spec, None)
    assert side.background_face_error(frame, spec) == ""
    spec["subdue_frame"] = True
    assert side.background_face_error(frame, spec).endswith("LIVE_HOST_BACKGROUND_SUBDUED")
    spec["subdue_frame"] = False
    # The raw mask ends three pixels before the body. Its feather still reaches the protected pixels.
    spec["blur"] = [[245, 450, 257, 550]]
    assert side.background_face_error(frame, spec).endswith("LIVE_HOST_BLUR_OVERLAP")


@pytest.mark.parametrize("presence", ["absent", "unknown"])
def test_emote_distinguishes_explicitly_empty_and_unmeasured_source(tmp_path, renderer, presence):
    frame = _frame(tmp_path)
    source = {"host_faces_src": [], "host_presence": "absent"} if presence == "absent" else {}
    run = _run_with_source(tmp_path, renderer, frame, source, [], [])
    spec = {"frame": frame, "stickers": [_sticker(tmp_path)], "blur_src": [[60, 50, 360, 500]]}
    side.prepare_background(run, "emote", spec, None)
    assert spec["live_host_blur"]["state"] == presence
    if presence == "absent":
        assert side.background_face_error(frame, spec) == ""
        assert spec["blur_src"] == [[60, 50, 360, 500]]
    else:
        assert spec["subdue_frame"] is False
        assert spec["live_host_blur"]["unverified_masks"] == 1
        assert spec["blur_src"] == [[60, 50, 360, 500]]  # do not expose the source UI
        assert side.background_face_error(frame, spec).endswith("LIVE_HOST_BLUR_COVERAGE_UNVERIFIED")


def test_unknown_host_does_not_discard_ui_masks_in_precomposed_collages(tmp_path):
    import cover_collab_layouts
    from types import SimpleNamespace

    run = SimpleNamespace(frame=_frame(tmp_path), job={})
    with pytest.raises(ValueError, match="LIVE_HOST_BLUR_COVERAGE_UNVERIFIED"):
        cover_collab_layouts.build(run, "emote", {"kind": "layer"}, "portraits", [[60, 50, 360, 500]])


def test_unknown_host_does_not_discard_ui_masks_in_split_panels(tmp_path, monkeypatch):
    import cover_split
    from types import SimpleNamespace

    monkeypatch.setattr(cover_split, "room", lambda *_: (0, None))
    monkeypatch.setattr(cover_split, "plan", lambda *_: {"places": {"host": {}, "guest": {}}})
    monkeypatch.setattr(cover_split, "sticker", lambda *_: {})
    failures = []
    run = SimpleNamespace(frame=_frame(tmp_path), job={}, column=SimpleNamespace(template={"framing": {}}),
                          pack=[{"name": "guest"}], row=["host", "guest"], host_name="host", rules={},
                          renderer=SimpleNamespace(), out=str(tmp_path), fail=lambda route, code: failures.append((route, code)))
    cover_split.cover(run, "screenshot", {"kind": "frame", "src": run.frame}, "", None, [[60, 50, 360, 500]])
    assert failures == [("screenshot", "PIXEL_AUDIT_FAILED: LIVE_HOST_BLUR_COVERAGE_UNVERIFIED")]




@pytest.mark.parametrize("face_visible", [False, True])
def test_solo_emote_uses_the_available_host_measurement(tmp_path, renderer, face_visible):
    frame = _frame(tmp_path)
    body = [260, 350, 590, 930]
    face = [300, 420, 350, 475]
    source = {"host_faces_src": [face] if face_visible else []}
    run = _run_with_source(tmp_path, renderer, frame, source, [] if face_visible else [body], [])
    spec = {"frame": frame, "stickers": [_sticker(tmp_path)], "blur_src": [[60, 50, 460, 500]]}
    side.prepare_background(run, "emote", spec, None)
    assert side.background_face_error(frame, spec) == ""
    assert spec["live_host_blur"]["region"] == (face if face_visible else body)
    assert spec["subdue_frame"] is False and spec["blur"]
