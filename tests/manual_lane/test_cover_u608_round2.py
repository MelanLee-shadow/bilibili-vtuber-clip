"""U608 admin review of sandbox batch A : the window shows as little room UI as it can (a big chat column
is cropped out before a small corner panel), keeps clear of people the cover leaves out, keeps the chin both face
readings see, the vision boxes include overlay labels and burned captions, and a face under the 25 % line ranks last
and sends the round to the next composition before it is taken."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src.autoslice import cover_layout_rotation as rotation
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.lane_rules import rules

COVER = {k: v for k, v in rules("cover").items() if not (k.startswith("_") or k.endswith("_source") or k == "source")}


def _load(name):
    sys.path.insert(0, str(si.REMOTE_TOOLS))
    spec = importlib.util.spec_from_file_location(f"tested_r2_{name}", Path(si.REMOTE_TOOLS) / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


side = _load("cover_side")


def _shown(crop, boxes):
    x, y, w = crop
    h = round(w * 9 / 16)
    return sum(max(0, min(x + w, c) - max(x, a)) * max(0, min(y + h, d) - max(y, b)) for a, b, c, d in boxes)


def test_the_big_chat_column_is_cropped_out_before_a_small_corner_panel():
    # 135710 (11-25): chat column on the left, a smaller panel top right, her head at the top of the frame
    chat, panel = [70, 350, 422, 775], [1618, 125, 1908, 470]
    bars = [[44, 15, 607, 79], [0, 1025, 582, 1080]]
    required = [730, 0, 1220, 799]
    x, y, w = rotation.avoid_ui([0, 0, 1920], required, [chat, panel, *bars], bars=bars)
    h = round(w * 9 / 16)
    assert x <= required[0] and x + w >= required[2] and y <= required[1] and y + h >= required[3]   # she stays whole
    assert _shown([x, y, w], [chat]) == 0                       # the chat column is out of the window
    # the old count-based choice showed the whole chat column (blurred into a big grey block)
    assert _shown([0, 0, 1618], [chat]) == (422 - 70) * (775 - 350)


def test_both_face_readings_keep_her_chin(tmp_path):
    # 926880 (12-02): the head locate put the chin at 828, the frame pick's face box at 895
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"face_src": [[1558, 742, 1752, 895]]}), encoding="utf-8")
    job = {"screenshot_spec": str(spec)}
    assert side.both_readings(job, [1565, 690, 1755, 828]) == [1558, 690, 1755, 895]
    assert side.both_readings(job, [100, 100, 200, 200]) == [100, 100, 200, 200]      # another face: not joined
    assert side.both_readings({}, [1565, 690, 1755, 828]) == [1565, 690, 1755, 828]


def test_the_window_keeps_clear_of_people_the_cover_leaves_out(tmp_path):
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080)).save(frame)
    guests = [[96, 365, 635, 968], [624, 545, 1196, 968]]
    spec = {"frame": str(frame), "avoid_src": [[1535, 220, 1885, 598], [0, 940, 302, 1080]]}
    job = {"source_guest_boxes": guests}
    face, head_top = [1558, 742, 1752, 895], 545
    crop = side.frame_window(spec, [0, 0, 1920], face, head_top, COVER, [], avoid_people=side.others(job, []))
    assert _shown(crop, guests) == 0
    x, y, w = crop
    assert y + round(w * 9 / 16) >= 895                         # the chin is in the window
    assert side.others(job, [[100, 400, 600, 900]]) == [guests[1]]     # a guest kept on the cover is not avoided


def test_the_vision_boxes_include_overlay_labels_and_burned_captions():
    source = (Path(si.REMOTE_TOOLS) / "pick_frame.py").read_text(encoding="utf-8")
    assert "SONG LIST" in source and "字幕条" in source


def _row(route, total, face_px):
    return {"id": route, "route": route, "repeat": False, "face_status": "MEASURED", "face_px": face_px,
            "score": {"status": "ELIGIBLE", "total": total, "C": 2}}


class _Cover:
    def __init__(self, rows, intent=None):
        self.log, self.thumbs = SimpleNamespace(rows=rows), {}
        self.ctx = SimpleNamespace(_cover_layout_intent=intent) if intent is not None else SimpleNamespace()
        self.calls, self.process = [], []
        self.plan = {"brief": {}}

    def thumb(self, cid, lines, identity):
        self.thumbs[cid] = {"status": "PASS"}
        return self.thumbs[cid]


def test_a_face_under_the_line_ranks_last_and_sends_the_round_to_the_next_composition():
    from src.autoslice.manual_lane.step6_cover_round import LayoutRetry, pick_free

    floor = round(COVER["face_floor_frac"] * 1080)
    intent = {"templates": [{"template_id": "top-two"}, {"template_id": "side-left"}], "index": 0}
    # a higher score does not lift a face under the line above one at it
    picked = pick_free(_Cover([_row("screenshot", 15, floor - 40), _row("emote", 9, floor + 10)], intent), ["a"], "id")
    assert picked.chosen == "emote"
    # only faces under the line: the composition is sent back, kept as a soft candidate by the loop
    with pytest.raises(LayoutRetry) as caught:
        pick_free(_Cover([_row("screenshot", 15, floor - 40), _row("emote", 9, floor - 60)], intent), ["a"], "id")
    assert caught.value.result.reason == "COVER_LAYOUT_INAPPLICABLE"
    assert f"face_below_floor: {floor - 40}px" in caught.value.result.note
    # A font-size concession alone does not skip the remaining face-size search; third tier tries the AI picture.
    with pytest.raises(LayoutRetry):
        pick_free(_Cover([_row("screenshot", 15, floor - 40)], {**intent, "accept_soft": True}), ["a"], "id")
    assert pick_free(_Cover([_row("screenshot", 15, floor - 40)], {**intent, "allow_paid_after_refusal": True}), ["a"], "id") is None
    assert pick_free(_Cover([_row("screenshot", 15, floor - 40)], {**intent, "accept_small_face": True}), ["a"], "id").chosen == "screenshot"


def test_the_frame_behind_a_drawn_sticker_is_cropped_off_the_chat_like_the_screenshot(tmp_path):
    """895910 (U608 admin 12-03): the AI-sticker cover showed the whole frame behind the sticker, its blurred chat column
    a big grey block.  The frame behind drawn layers takes the screenshot's least-UI window, keeping the measured face."""
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080)).save(frame)
    avoid = [[50, 325, 260, 750], [0, 1025, 550, 1080], [1725, 120, 1920, 185], [1720, 890, 1920, 1080], [44, 15, 607, 79]]
    face = [840, 340, 1330, 785]
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"avoid_src": avoid, "room_bars_src": [avoid[4], avoid[1]], "face_src": [face]}))
    job = {"screenshot_spec": str(spec), "frame": str(frame)}
    window = side.background_window(job, str(frame))
    x, y, w = window
    share = _shown(window, avoid) / (w * round(w * 9 / 16))
    assert share < .01 < _shown([0, 0, 1920], avoid) / (1920 * 1080)      # the chat column is out; a corner sliver at most
    assert x <= face[0] and face[2] <= x + w and y <= face[1] and face[3] <= y + round(w * 9 / 16)
    assert w >= 1400                       # the widest such window, not a zoom onto her face
    spec.write_text(json.dumps({"avoid_src": avoid, "face_src": []}))
    assert side.background_window(job, str(frame)) is None      # no measured face: the whole frame, as before


def test_other_streams_recent_compositions_come_first_but_all_remain_available():
    """895910 (U608 admin 12-03): top-two fitted the free screenshot but was among the last three covers (of other
    streams), so the clip went to an AI sticker.  The second tier takes such compositions with the free pictures before
    any generated one; this stream's recent and adjacent text layouts are ranked after them."""
    from src.autoslice.manual_lane import cover_layout_feedback as feedback
    from src.autoslice.manual_lane.step6_cover import cover_layout_table

    table = rotation.load_table(cover_layout_table())
    history = ["column-left", "collab-pair", "column-right", "side-left", "side-right", "top-two", "diagonal"]
    session = ["column-right", "side-left", "side-right"]
    facts = {"people": "solo", "lines": [], "column_rows": True, "fans_emote": False, "watching": False,
             "small_game_host": True, "guest_line": False, "before_cover_text": True}
    fresh, recent, _ = rotation.order(table, facts, history, session, "0" * 16)
    assert "top-two" not in {t["template_id"] for t in fresh}
    dates = ["11-25", "11-25", "12-02", "12-02", "12-02", "11-25", "11-24"]
    covers = [{"template_id": h, "recording_date": d} for h, d in zip(history, dates)]
    taken = {t["template_id"] for t in fresh}
    second = feedback.cross_stream_recent(table, covers, "12-02", recent, taken)
    assert second[0]["template_id"] == "top-two"
    assert {t["template_id"] for t in second} == {t["template_id"] for t in recent}
    # The same composition three covers back in THIS stream is still available, but ranked later.
    covers[5]["recording_date"] = "12-02"
    session = [c["template_id"] for c in covers if c["recording_date"] == "12-02"]
    fresh, recent, _ = rotation.order(table, facts, history, session, "0" * 16)
    second = feedback.cross_stream_recent(table, covers, "12-02", recent, {t["template_id"] for t in fresh})
    assert "top-two" in [t["template_id"] for t in second]


def test_the_second_tier_is_tried_free_and_the_generated_picture_keeps_to_fresh_compositions(tmp_path):
    from test_cover_u608_order import _ctx, _measured, _refused

    from src.autoslice.manual_lane import cover_layout_feedback as feedback
    from src.autoslice.manual_lane import step6_title
    from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

    for second_fits in (True, False):
        ctx, _ = _ctx(tmp_path / str(second_fits), [], "side-right", "top-two")
        ctx._cover_layout_intent.update(fresh_count=1, tiers={"side-right": 1, "top-two": 2})
        narrow = _measured(ctx, 1226)
        seen = []

        def render(lines):
            intent = ctx._cover_layout_intent
            paid = bool(intent.get("allow_paid_after_refusal"))
            tid = feedback.current(intent)["template_id"]
            seen.append((tid, paid))
            return CoverRenderResult(True) if paid or (second_fits and tid == "top-two") else _refused(narrow)

        process: list[str] = []
        cover, _ = step6_title._shortened_cover(ctx, _refused(narrow), ["你让我现在说一下嘛", "好嘛好嘛好嘛好吗？"],
                                               render, [], process)
        assert cover.ok
        if second_fits:
            assert seen == [("top-two", False)] and any("第二档" in line for line in process)
            assert feedback.tier_record(ctx, "top-two", False)["tier"] == 2
        else:
            assert seen == [("top-two", False), ("side-right", True)]        # the picture is for the fresh one
            assert feedback.tier_record(ctx, "side-right", True)["tier"] == 3
