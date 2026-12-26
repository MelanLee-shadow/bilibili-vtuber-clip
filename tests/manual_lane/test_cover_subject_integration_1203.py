"""The picker, renderer input, scoring and rotation share the live-host identity."""
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops, ImageDraw

from src.autoslice import cover_layout_rotation
from src.autoslice.manual_lane import cover_pick, step6_cover
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step_io import REMOTE_TOOLS


def _candidates(monkeypatch):
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    path = Path(os.environ.get("COVER_CANDIDATES_BASELINE") or REMOTE_TOOLS / "cover_candidates.py")
    loader = importlib.util.spec_from_file_location("subject_candidates_1203", path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module


@pytest.mark.parametrize("host_side, top", [("left", 680), ("right", 680), ("right", None)])
def test_emote_measures_the_live_host_even_when_a_screen_person_is_larger(tmp_path, monkeypatch, host_side, top):
    cc = _candidates(monkeypatch)
    spec = importlib.util.spec_from_file_location("subject_real_renderer", step6_cover.COVER_RENDERER)
    renderer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(renderer)
    frame, layer = tmp_path / "frame.png", tmp_path / "emote.png"
    Image.new("RGB", (1920, 1080), "#759ab3").save(frame)
    Image.new("RGBA", (192, 192), (230, 230, 240, 255)).save(layer)
    face = [1558, 742, 1752, 895] if host_side == "right" else [168, 742, 362, 895]
    screen = [300, 150, 1300, 880] if host_side == "right" else [620, 150, 1620, 880]
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"frame": str(frame), "host_faces_src": [face], "face_src": [face],
                                  "blur_src": [screen], "host_presence": "unknown"}), encoding="utf-8")
    monkeypatch.setattr(cc.emote_layer, "layer_for", lambda *_: (str(layer), None, None))
    monkeypatch.setattr(cc, "host_face", lambda *_a, **_k: [40, 40, 145, 110])
    def frame_window(_s, crop, *_a, **_k):
        assert top is not None, "without a measured head top the live frame must not be enlarged"
        return crop

    monkeypatch.setattr(cc.side_shot, "frame_window", frame_window)
    job = {"frame": str(frame), "screenshot_spec": str(source), "fans_emote": None}
    run = SimpleNamespace(job=job, out=str(tmp_path), frame=str(frame), guest_box=None, guest_boxes=[], renderer=renderer,
                          rules=rules("cover"), floor_px=270, lines=[{"text": "情况"}, {"text": "笑点"}],
                          column=SimpleNamespace(text=lambda _route, lines: {"layout": "left", "lines": lines}),
                          head=lambda: (face, top), specs=[], plans={})
    cc.Run.emote(run, {"id": "01", "label": "开心", "hd": str(layer), "mask": str(layer)})
    route, made, note, _, host_ref, _ = run.specs[0]
    measured, _ = cc.measured_face(job, route, made, host_ref, str(tmp_path), renderer)
    assert measured == face and host_ref["kind"] == "picture" and host_ref["src"] == str(frame)
    assert measured[3] - measured[1] == 153 < run.floor_px
    assert "点缀直播主播" in note


def test_absence_marker_is_only_written_for_explicitly_confirmed_absence():
    base = {"chosen": 1.0, "frame_size": [1920, 1080], "boxes": {"face": [], "person": [], "guest": [], "danmaku": []}}
    _, _, unknown = step6_cover._frame_choice(base, 1.0, [1.0])
    assert step6_cover.frame_ui_spec(unknown, [])['host_presence'] == 'unknown'
    _, _, absent = step6_cover._frame_choice({**base, "host_face_search": {"status": "HOST_ABSENT"}}, 1.0, [1.0])
    assert step6_cover.frame_ui_spec(absent, [])['host_presence'] == 'absent'


@pytest.mark.parametrize("right", [False, True])
def test_host_body_and_side_follow_her_face_not_the_larger_screen(right):
    host = [1500, 300, 1860, 1080] if right else [60, 300, 420, 1080]
    face = [1558, 742, 1752, 895] if right else [168, 742, 362, 895]
    screen = [150, 100, 1400, 900] if right else [520, 100, 1770, 900]
    boxes = {"person": [screen, host], "face": [face], "guest": []}
    assert cover_pick.source_host_box(boxes, [0, 0, 1, 1]) == host
    assert step6_cover.cover_host_side({"rotation": {}, "peers": {}}, boxes)[0] == ("right" if right else "left")


def test_carried_host_measurement_is_bound_to_its_own_frame():
    from test_cover_side import side

    face = [1558, 742, 1752, 895]
    run = SimpleNamespace(frame="frame-b.png", job={"source_host_face": face, "source_host_face_frame": "frame-a.png",
                                                     "source_person_boxes": [], "source_guest_boxes": []})
    assert side.checked_live_host(run, {}, 1920, 1080)[0] == "unknown"
    run.job["source_host_face_frame"] = run.frame
    assert side.checked_live_host(run, {}, 1920, 1080)[:2] == ("present", face)


def test_cutout_face_reading_compares_the_existing_live_frame_without_an_extra_call(tmp_path, monkeypatch):
    cc = _candidates(monkeypatch)
    frame, cutout = tmp_path / "frame.png", tmp_path / "cutout.png"
    Image.new("RGB", (1920, 1080)).save(frame)
    Image.new("RGBA", (1200, 800)).save(cutout)
    seen = []
    def read(_job, name, question, images, _out, _found, strict=False):
        seen.append((name, question, images))
        return [300, 200, 500, 400]
    monkeypatch.setattr(cc, "found_by_most", read)
    assert cc.host_face({"frame": str(frame)}, str(cutout), str(tmp_path)) == [300, 200, 500, 400]
    assert len(seen) == 1 and seen[0][2] == [(str(cutout), 1200), (str(frame), 1920)]
    assert all(word in seen[0][1] for word in ("直播源帧", "屏幕", "立绘", "贴纸"))


@pytest.mark.parametrize(("face", "rerun"), [([782, 415, 1140, 702], False), ([1558, 742, 1752, 895], True)])
def test_legacy_cache_is_reused_for_large_faces_and_rechecked_for_small_faces(tmp_path, face, rerun):
    from test_cover_far_frame import FREE, SESSION, _controller

    ctx, remote = _controller(tmp_path, {**SESSION, "participants": [["李豆沙"]]})
    cues = [{"text": "hook", "start_s": 35.0, "end_s": 37.0}]
    frame_path = ctx.clip_dir / "cover/frames.json"
    frame_path.parent.mkdir(parents=True)
    frame_path.write_text(json.dumps({"chosen": 36.0, "times": step6_cover._frame_times(36.0, 72.0),
        "question": step6_cover._reading_key(True), "avoid": step6_cover.base_avoid(ctx), "checked": [],
        "boxes": {**FREE, "face": [face]}, "calls": []}), encoding="utf-8")
    _, note, _ = step6_cover._pick_cover_frame(ctx, cues, ["hook"], 72.0)
    assert bool(remote.scripts) is rerun
    if not rerun:
        assert "沿用旧协议" in note


@pytest.mark.parametrize("presence", ["absent", "unknown"])
def test_emote_exception_requires_an_explicitly_absent_live_host(tmp_path, monkeypatch, presence):
    cc = _candidates(monkeypatch)
    spec = importlib.util.spec_from_file_location("absence_real_renderer", step6_cover.COVER_RENDERER)
    renderer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(renderer)
    frame, layer = tmp_path / "frame.png", tmp_path / "emote.png"
    Image.new("RGB", (1920, 1080), "#759ab3").save(frame)
    Image.new("RGBA", (192, 192), (230, 230, 240, 255)).save(layer)
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"frame": str(frame), "host_faces_src": [], "host_presence": presence}), encoding="utf-8")
    monkeypatch.setattr(cc.emote_layer, "layer_for", lambda *_: (str(layer), None, None))
    monkeypatch.setattr(cc, "host_face", lambda *_a, **_k: [40, 40, 145, 110])
    failures = []
    run = SimpleNamespace(job={"frame": str(frame), "screenshot_spec": str(source), "fans_emote": None},
                          out=str(tmp_path), frame=str(frame), guest_box=None, guest_boxes=[], renderer=renderer,
                          rules=rules("cover"), floor_px=270, lines=[{"text": "情况"}, {"text": "笑点"}],
                          column=SimpleNamespace(text=lambda _route, lines: {"layout": "left", "lines": lines}),
                          head=lambda: (None, None), specs=[], plans={}, fail=lambda route, code: failures.append((route, code)))
    cc.Run.emote(run, {"id": "01", "label": "开心", "hd": str(layer), "mask": str(layer)})
    if presence == "absent":
        assert run.specs[0][4]["kind"] == "layer" and "确认无主播" in run.specs[0][2]
    else:
        assert not run.specs and failures == [("emote", "HOST_PRESENCE_UNVERIFIED")]


def test_rotation_uses_rendered_family_even_if_requested_template_was_different():
    table = cover_layout_rotation.load_table(step6_cover.cover_layout_table())
    by_id = {t["template_id"]: t for t in table["templates"]}
    assert by_id["top-two"]["family"] == by_id["emote-collage"]["family"] != by_id["panels-top"]["family"]
    assert cover_layout_rotation.text_layout_key(by_id["top-two"]) == cover_layout_rotation.text_layout_key(by_id["panels-top"])
    entry = cover_pick.actual_template({"template_id": "side-left", "cover_layout": {
        "actual_layout": {"text": "top", "rows": "lines"}}})
    assert entry == "top-two"
    facts = {"people": "solo", "lines": [], "column_rows": True, "fans_emote": False, "watching": False,
             "small_game_host": True, "guest_line": False, "before_cover_text": True}
    fresh, recent, _ = cover_layout_rotation.order(table, facts, [entry], [], "0" * 64)
    assert "top-two" not in [t["template_id"] for t in fresh]
    assert "top-two" in [t["template_id"] for t in recent]


def test_old_renderer_with_same_schema_cannot_silently_skip_actual_layout(tmp_path):
    renderer = tmp_path / "render_cover.py"
    renderer.write_text(f"LAYOUT_SCHEMA = '{cover_layout_rotation.SCHEMA}'\n", encoding="utf-8")
    assert "没有实际版式回写能力" in step6_cover.renderer_outdated(renderer)


def test_split_panel_does_not_blur_the_host_when_the_source_mask_crosses_her(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("subject_split_1203", REMOTE_TOOLS / "cover_split.py")
    split = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(split)
    frame = tmp_path / "frame.png"
    image = Image.new("RGB", (1920, 1080), "white")
    draw = ImageDraw.Draw(image)
    for x in range(0, 1920, 8):
        draw.rectangle((x, 0, x + 3, 1079), fill="black")
    image.save(frame)
    host = [1450, 260, 1810, 970]
    person = {"src": str(frame)}
    place = {"scale": 1.0, "dx": 0, "dy": 0}
    renderer = SimpleNamespace(FRAME_SATURATION=1.0)
    reference = split._frame_panel(person, place, renderer, [], host)
    actual = split._frame_panel(person, place, renderer, [[1200, 320, 1900, 750]], host)
    diff = ImageChops.difference(reference, actual)
    assert diff.crop(tuple(host)).getbbox() is None
    assert diff.crop((1210, 400, 1250, 600)).getbbox()
    crop = split.host_free_window(image.size, None, host)
    assert crop and crop[0] + crop[2] <= host[0]


@pytest.mark.parametrize(("dy", "host"), [(100, [1450, 10, 1810, 70]), (-100, [1450, 1010, 1810, 1070])])
def test_split_panel_edge_fade_does_not_blur_the_live_host(tmp_path, monkeypatch, dy, host):
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    loader = importlib.util.spec_from_file_location("subject_split_edge_1203", REMOTE_TOOLS / "cover_split.py")
    split = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(split)
    frame = tmp_path / "frame.png"
    image = Image.new("RGB", (1920, 1080), "white")
    draw = ImageDraw.Draw(image)
    for x in range(0, 1920, 8):
        draw.rectangle((x, 0, x + 3, 1079), fill="black")
    image.save(frame)
    actual = split._frame_panel({"src": str(frame)}, {"scale": 1.0, "dx": 0, "dy": dy},
                                SimpleNamespace(FRAME_SATURATION=1.0), [], host)
    output_box = (host[0], host[1] + dy, host[2], host[3] + dy)
    assert ImageChops.difference(actual.crop(output_box), image.crop(tuple(host))).getbbox() is None


def test_normal_step6_writes_the_rendered_layout_and_reuses_local_readings(tmp_path, monkeypatch):
    import re
    from fakes import FakeCpa
    from test_cover_rotation_peers import LocalRemote, TITLE, _clip_ctx
    from src.autoslice.manual_lane import stage_impl
    from src.autoslice.manual_lane.adapters import RemoteResult

    class LocalCli(LocalRemote):
        def run_script(self, *, name, body, timeout):
            if not name.startswith("s6-cover-job"):
                return super().run_script(name=name, body=body, timeout=timeout)
            self.scripts.append((name, body))
            tool, job_file = re.search(r"(\S+/cover/cover_candidates[.]py) '?([^\s']+)", body).groups()
            loader = importlib.util.spec_from_file_location(f"cli_candidates_{len(self.scripts)}", tool)
            cc = importlib.util.module_from_spec(loader)
            loader.loader.exec_module(cc)
            cc.vision, cc.real_generate = self._vision, cc.generate
            cc.generate = lambda job, kind, prompt, ref, out, canvas=None: self._generate(cc, kind, prompt, ref, out)
            return RemoteResult(cc.main(["cover_candidates.py", job_file], reframe_small_face=True), "", "")

    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    ctx = _clip_ctx(tmp_path, "normal", LocalCli(), FakeCpa([TITLE]), 20)
    result = stage_impl.step6_title_cover(ctx)
    assert result.ok, (result.reason, result.note)
    chosen = json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text(encoding="utf-8"))
    row = next(row for row in chosen["rows"] if row["id"] == chosen["chosen"])
    actual = row["cover_layout"]["actual_layout"]
    assert row["cover_layout"]["family"] == f"{actual['text']}-{actual['rows']}"
    assert row["render"]["layout"] == actual["text"]
    assert any("实际版式" in line for line in result.process)
