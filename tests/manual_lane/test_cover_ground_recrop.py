"""Offline checks for the live-frame ground of precomposed split covers."""

import json
import hashlib
from types import SimpleNamespace

from PIL import Image, ImageDraw
from fakes import cover_verdict
import pytest

from test_cover_side import T, _run


def _split(monkeypatch):
    import importlib.util
    from src.autoslice.manual_lane.step_io import REMOTE_TOOLS

    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("test_ground_recrop_split", REMOTE_TOOLS / "cover_split.py")
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module


def test_split_ground_recrop_moves_pixels_and_face_mask_together(tmp_path, monkeypatch):
    split = _split(monkeypatch)
    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    picture = Image.new("RGB", (1920, 1080), "#303030")
    ImageDraw.Draw(picture).rectangle((400, 400, 700, 700), fill="#ff0000")
    picture.save(frame)
    source.write_text(json.dumps({"face_src": [[400, 400, 700, 700]]}), encoding="utf-8")
    crop = [200, 100, 1600]
    ground = split.ground(str(frame), [], crop)
    red, green, _ = ground.getpixel((300, 500))
    assert red > green + 30

    people = [{"kind": "layer", "name": "guest"}]
    made = {"shapes": [[(0, 0), (1920, 0), (1920, 1080), (0, 1080)]]}
    run = SimpleNamespace(job={"screenshot_spec": str(source)}, frame=str(frame), out=str(tmp_path),
                          renderer=SimpleNamespace(paste_sticker=lambda *_: None))
    visible = split.visible_ground_faces(run, "split", people, made, {"guest": {}}, crop)
    assert visible[0]["face"] == [240, 360, 600, 720]
    assert Image.open(visible[0]["path"]).getpixel((300, 500)) == 255
    unknown = split.visible_ground_faces(run, "split", people, made, {"guest": {}}, crop,
                                         boxes=[[400, 400, 700, 700]], suffix="unverified-guest")
    assert unknown[0]["face"] == visible[0]["face"] and Image.open(unknown[0]["path"]).getpixel((300, 500)) == 255


def test_split_bottom_retry_plans_a_different_ground_crop(tmp_path, monkeypatch):
    split = _split(monkeypatch)
    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "#303030").save(frame)
    face = [600, 400, 900, 700]
    source.write_text(json.dumps({"frame": str(frame), "face_src": [face], "keep": []}), encoding="utf-8")
    run = _run(T["panels-bottom"])
    run.frame, run.job, run._frame_head = str(frame), {"screenshot_spec": str(source)}, (face, 350)
    template = {**T["panels-bottom"], "_recrop": True,
                "framing": {**T["panels-bottom"]["framing"], "face_frac": 0.3225, "face_top_frac": 0.02}}
    crop = split.background_recrop(run, template)
    assert crop is not None and crop != [0, 0, 1920]


def test_split_bottom_retry_reaches_real_renderer_with_matching_ground(tmp_path, monkeypatch):
    from test_cover_guests import AWA, COVER, FONT, HOST, NAMES, REPO, SUMI, _load, _person
    from src.autoslice.manual_lane import stage_impl as si
    from src.autoslice.manual_lane.step6_cover import cover_layout_table

    if not FONT.is_file() or not si.COVER_RENDERER.is_file():
        pytest.skip("local cover renderer or font unavailable")
    monkeypatch.syspath_prepend(str(si.REMOTE_TOOLS))
    cc = _load(si.COVER_CANDIDATES_TOOL, "split_retry_real_renderer")
    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "#456789").save(frame)
    face = [810, 340, 1020, 540]
    source.write_text(json.dumps({"frame": str(frame), "face_src": [face], "keep": [], "blur": []}), encoding="utf-8")
    assets = []
    for index, name in enumerate((SUMI, AWA)):
        path = tmp_path / f"guest-{index}.png"
        digest = _person(path, (80 + index * 80, 50, 80), (700, 350, 860, 480))
        assets.append({"name": name, "asset_id": "body", "kind": "body", "src": str(path), "sha256": digest,
                       "fig": [300, 100, 1200, 1000], "face": [700, 350, 860, 480], "source_url": "https://example.invalid/x"})
    table = json.loads(cover_layout_table().read_text(encoding="utf-8"))
    table["templates"] = [t for t in table["templates"] if t["template_id"] == "panels-bottom"]
    layouts = tmp_path / "layouts.json"
    layouts.write_text(json.dumps(table), encoding="utf-8")
    job = {"frame": str(frame), "screenshot_spec": str(source), "out": str(tmp_path / "out"),
           "lines": ["我们是团队", "真的很好笑"], "font": str(FONT), "styles": str(si.COVER_STYLES),
           "renderer": str(si.COVER_RENDERER), "redraw": str(si.COVER_REDRAW), "repo": str(REPO), "rules": COVER,
           "host_box": [300, 0, 1600, 1080], "guest_box": None, "guest_boxes": [],
           "source_person_boxes": [[300, 0, 1600, 1080]], "source_guest_boxes": [], "source_guest_boxes_unknown": False,
           "routes": ["screenshot"], "brief": {}, "emote": None, "fans_emote": None, "judge_model": "fake",
           "content_sha256": hashlib.sha256(b"split-recrop").hexdigest(), "peers": True, "peer_names": NAMES,
           "host_side": "right", "identity": "熊猫耳", "judge_question": "{route}（{route_note}）",
           "column_rows": [], "layouts": str(layouts), "guest_assets": assets, "host_name": HOST,
           "line_speakers": [HOST, HOST], "needed_on_cover": [SUMI, AWA], "layout_target": "panels-bottom"}
    calls = []

    def vision(_job, name, _question, _images, _out):
        calls.append(name)
        answer = ({"host_face": face, "host_head_top": 100, "game_screen": False}
                  if name.startswith("locate-screenshot-head") else cover_verdict(people=NAMES))
        return json.dumps(answer, ensure_ascii=False), False

    monkeypatch.setattr(cc, "vision", vision)
    monkeypatch.setattr(cc, "generate", lambda *_a, **_k: pytest.fail("unexpected image generation"))
    draw = cc.Run.draw
    attempts = []

    def refuse_once(run, route, spec, *args):
        attempts.append(run.column.template["framing"].copy())
        if len(attempts) == 1:
            return {"status": "RENDER_FAILED", "spec": spec, "failure": "RENDER_REFUSED: 脸周围放不下文字"}
        return draw(run, route, spec, *args)

    monkeypatch.setattr(cc.Run, "draw", refuse_once)
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    assert cc.main(["cover_candidates.py", str(path)]) == 0
    row, = json.loads((tmp_path / "out/result.json").read_text(encoding="utf-8"))["rows"]
    assert row["status"] == "RENDERED" and row["pixel_audit"]["status"] == "PASS"
    assert len(attempts) >= 2 and row["crop_plan"]["background_recrop"] != [0, 0, 1920]
    assert row["cover_layout"]["recropped"] and len([name for name in calls if name.startswith("locate-screenshot-head")]) == 1
