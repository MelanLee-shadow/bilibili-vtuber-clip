"""Only a measured, intact, official emote can take over as the subject of a solo mood cover."""
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from fakes import cover_verdict
from test_cover_guests import COVER, FONT, HOST, REPO, si
from test_cover_subject_integration_1203 import _candidates
from src.autoslice.manual_lane.step6_cover import cover_layout_table, source_guest_state


def test_emote_background_excludes_people_and_room_graphics_and_requires_a_measured_host(monkeypatch):
    cc = _candidates(monkeypatch)
    face = [720, 250, 1080, 590]
    job = {"source_person_boxes": [[500, 0, 1400, 1080]], "source_guest_boxes": []}
    source = {"face_src": [face], "host_faces_src": [face], "avoid_src": [[0, 0, 350, 1080], [1400, 0, 1920, 350]]}
    run = SimpleNamespace(job=job, frame="frame.png", _frame_head=(face, 10), rules=COVER)
    window = cc.side_shot.emote_window
    x, y, w = window(run, source, 1920, 1080)
    assert x == 1400 and y >= 350 and w == 520
    assert window(run, {**source, "avoid_src": [[0, 0, 1920, 1080]]}, 1920, 1080) is None
    assert window(run, {**source, "host_faces_src": None}, 1920, 1080) is None
    job["source_guest_boxes"] = [[1550, 400, 1920, 1080]]
    assert window(run, source, 1920, 1080) is None
    job.update(source_person_boxes=[], source_guest_boxes=[])
    assert window(run, source, 1920, 1080) is None


@pytest.mark.parametrize("template,long", [("side-left", False), ("top-two", False), ("bottom", False), ("side-left", True)])
def test_subject_render_preserves_the_whole_captioned_emote_and_scores_its_face(tmp_path, monkeypatch, template, long):
    emotes = REPO / "assets/lidousha/emote"
    hd = next((emotes / "hd").glob("01_*.png"), None)
    if not hd or not FONT.is_file() or not si.COVER_RENDERER.is_file():
        pytest.skip("private emote, cover renderer or font unavailable")
    cc = _candidates(monkeypatch)
    frame, source = tmp_path / "frame.png", tmp_path / "source.json"
    Image.new("RGB", (1920, 1080), "#263950").save(frame)
    face = [800, 400, 1200, 760]
    person = [530, 0, 1450, 1080]
    source.write_text(json.dumps({"frame": str(frame), "face_src": [face], "host_faces_src": [face],
                                  "avoid_src": [[0, 0, 220, 1080]]}))
    job = {"frame": str(frame), "screenshot_spec": str(source), "out": str(tmp_path / "out"),
           "lines": ["熊会孤单"], "font": str(FONT), "styles": str(si.COVER_STYLES),
           "renderer": str(si.COVER_RENDERER), "redraw": str(si.COVER_REDRAW), "repo": str(REPO), "rules": COVER,
           "host_box": person, **source_guest_state({"person": [person], "guest": []}, None, [HOST]),
           "routes": ["emote"], "brief": {"mood": "舍不得"}, "judge_model": "fake",
           "emote": {"hd": str(hd), "mask": str(emotes / hd.name), "id": "01", "label": hd.stem},
           "judge_question": "{route}（{route_note}）", "layouts": str(cover_layout_table()),
           "host_name": HOST, "layout_target": template}

    if long:
        job["stack"] = {"owner_words": True, "blocks": [{"rows": ["软糯熊猫头：要是", "关掉直播间的话，",
                                                                 "感觉全世界", "都没有人陪我了"], "punch": True}]}

    def vision(_job, name, question, _images, _out):
        if name == "locate-screenshot-head":
            assert "game_screen" in question
            return json.dumps({"host_face": face, "host_head_top": 5, "game_screen": False}), False
        if name == "locate-emote":
            return json.dumps({"host_face": [375, 700, 984, 1039] if long else [365, 570, 1130, 1030]}), False
        assert ("点缀直播主播" if long else "作主体") in question
        return json.dumps(cover_verdict(people=[HOST])), False

    monkeypatch.setattr(cc, "vision", vision)
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job))
    assert cc.main(["cover_candidates.py", str(path)], reframe_small_face=True) == 0
    row, = json.loads((tmp_path / "out/result.json").read_text())["rows"]
    assert row.get("status") == "RENDERED", row.get("failure")
    if long:
        stack = row["render"]["style_selection"]["stack"]
        spec = row["spec"]
        assert stack["punch_px"] >= 120 and stack["status"] == "OK" and stack["pan"]
        assert row["face_measured"] == spec["main_face"] == spec["face"]
        assert spec["fixed_corner"] and spec["emote_box"][1] >= spec["face"][3]
        assert row["pixel_audit"]["status"] == "PASS" and not row["generation"]
        assert not cc.side_shot._meets(spec["emote_box"], row["pixel_audit"]["text_pixel_bbox"])
        return
    assert row["host_face_origin"] == "emote_subject" and row["pixel_audit"]["status"] == "PASS"
    spec = row["spec"]
    assert spec["main_face"] == row["face_measured"] == spec["face"] != face
    assert spec["live_host_blur"]["state"] == "outside" and spec["crop"][0] >= person[2]
    assert not spec["subdue_frame"] and not spec["blur_src"]
    assert spec["keep"]
    assert spec["stickers"][0]["h"] > 1080 * .55 and not row["generation"]
    assert not cc.side_shot._meets(spec["emote_subject"], row["pixel_audit"]["text_pixel_bbox"])

def test_subject_requires_proven_solo_and_reserves_baked_letters(monkeypatch):
    _candidates(monkeypatch)
    import cover_pixel_audit
    one = {"person": [[0, 0, 900, 1080]], "guest": []}
    assert not source_guest_state({**one, "guest": None}, None, [HOST])["solo_host"]
    assert not source_guest_state(one, None, [HOST, "乙"])["solo_host"]
    import pick_frame
    from src.autoslice.manual_lane.step6_cover import _frame_choice
    broken = pick_frame.read_boxes(json.dumps({**one, "danmaku": [[0, 0, 60, 100], [99]]}))
    _, _, parsed = _frame_choice({"chosen": 0, "boxes": broken}, 0, [0])
    assert parsed["danmaku"] == [[0, 0, 60, 100]]
    assert not source_guest_state(parsed, None, [HOST])["solo_host"]
    mask = Image.new("L", (100, 100))
    mask.putpixel((10, 10), 255)
    spec = {"emote_subject": [50, 0, 100, 100]}
    corner = {"fixed_corner": True, "emote_box": spec["emote_subject"]}
    for placement in (spec, corner):
        cover_pixel_audit._check_emote(placement, mask)
    mask.putpixel((75, 8), 255)
    for placement in (spec, corner):
        with pytest.raises(ValueError, match="PIXEL_AUDIT_TEXT_ON_EMOTE"):
            cover_pixel_audit._check_emote(placement, mask)


def test_long_words_can_move_the_frame_under_a_corner_without_a_visible_head_top(tmp_path, monkeypatch):
    cc = _candidates(monkeypatch)
    frame = tmp_path / "live.png"
    Image.new("RGB", (1920, 1080)).save(frame)
    face = [564, 64, 1042, 422]
    run = SimpleNamespace(frame=str(frame), head=lambda: (face, None), floor_px=270, guest_boxes=[],
                          job={"stack": {"owner_words": True}, "solo_host": True})
    spec = {"stickers": [{"x": 0, "y": 486, "h": 594, "crop": [0, 1, 1253, 1254]}]}
    item = ("emote", spec, "", "01", {"kind": "picture"}, None)
    row = {"render": {"style_selection": {"stack": {"status": "AWAITING_OWNER"}}}}
    move = cc.cover_compose.stack_corner
    assert move(run, item, {"status": "RENDERED"}) is None
    _, placed, _, _, ref, _ = move(run, item, row)
    assert placed["crop"] == [0, 0, 1920] and placed["emote_box"] == [0, 486, 594, 1080]
    assert placed["fixed_corner"] and ref["face"] == face
    run.guest_boxes = [[10, 5, 200, 200]]
    assert move(run, item, row) is None
