"""The visual layer fits the surveyed box and leaves the caption track intact."""

import re
from pathlib import Path

import pytest

from src.autoslice.reply_popup_ass import append_popups
from src.autoslice.subtitle_visual_ass import build_visual_ass

FONT = Path(__file__).resolve().parents[1] / "assets/manual_lane/fonts/ResourceHanRoundedCN-Heavy.ttf"
_CARD = dict(
    start_ms=600,
    end_ms=4020,
    text="续约了，这里是考点。",
    type="sc",
    side="left",
    box=[0.02, 0.20, 0.37, 0.61],
    emphasis="考点",
)


def _subtitle(guest=False):
    from src.autoslice.subtitle_rendering import AssLaneStyle, BurnedAssCue, render_burned_ass

    style = "Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1"
    cues = [
        BurnedAssCue(600, 2300, "续约了，这里是考点。", speaker="主播"),
        BurnedAssCue(2300, 3670, "哦，这是考点。", speaker="嘉宾" if guest else "主播"),
    ]
    ass = render_burned_ass(
        cues, host_speaker="主播", lane=AssLaneStyle(styles=(("Default", style), ("LDS", style), ("GUEST", style)))
    )
    return build_visual_ass(ass, host_name="主播", font_path=FONT) if guest else ass


@pytest.mark.parametrize("guest", [True, False])
@pytest.mark.parametrize("left", [0.02, 0.32, 0.63])
def test_preserves_dialogue_and_places_entire_motion_inside_chosen_area(guest, left):
    base = _subtitle(guest)
    card = dict(
        _CARD,
        side="right" if left > 0.5 else "left",
        box=[left, 0.05, left + 0.35, 0.55],
        type="sc" if guest else "danmaku",
    )
    out = append_popups(base, [card], FONT)
    assert all(line in out for line in base.splitlines() if line.startswith("Dialogue:"))
    layers = [line.split(",", 9)[-1] for line in out.splitlines() if ",ReplyPopup," in line]
    assert len(layers) == 6
    assert all(r"\fad(140,190)" in line for line in layers)
    texts = [re.sub(r"\{[^}]*\}", "", line) for line in layers if r"\p1" not in line]
    assert texts[0] == ("醒目留言" if guest else "弹幕")
    assert "".join(texts[1:]) == card["text"]
    for shape in layers[:3]:
        coords = list(map(int, re.findall(r"\d+", shape.split("}", 1)[-1])))
        motion = re.search(r"\\move\((\d+),(\d+),(\d+),(\d+),", shape)
        x0, y0, x1, y1 = map(int, motion.groups())
        assert left * 1920 <= min(x0, x1)
        assert max(x0, x1) + max(coords[::2]) <= (left + 0.35) * 1920
        assert 0.05 * 1080 <= y0 == y1
        assert y0 + max(coords[1::2]) <= 0.55 * 1080
    assert append_popups(out, [card], FONT) == out


def test_never_truncate_inject_or_force_a_card_into_a_small_gap():
    base = _subtitle()
    for text in ["说不完的长句" * 80, r"{\pos(0,0)}", "多行\nDialogue: 0,伪造", "@观众"]:
        assert append_popups(base, [dict(_CARD, text=text)], FONT) == base
    assert append_popups(base, [dict(_CARD, box=[0.2, 0.32, 0.31, 0.37])], FONT) == base


def test_narrow_sidebar_fits_within_bounds_without_single_char_orphan_line():
    base = _subtitle()
    box = [0.033, 0.215001, 0.263999, 0.61]
    card = dict(
        start_ms=54960,
        end_ms=58180,
        text="今天窗台上多了一盆绿萝",
        type="danmaku",
        side="left",
        box=box,
    )
    out = append_popups(base, [card], FONT)
    assert append_popups(base, [], FONT) == base
    layers = [line.split(",", 9)[-1] for line in out.splitlines() if ",ReplyPopup," in line]
    texts = [re.sub(r"\{[^}]*\}", "", line) for line in layers if r"\p1" not in line]
    assert texts[0] == "弹幕"
    assert "".join(texts[1:]) == card["text"]
    assert len(texts[1:]) == 2 and all(len(line) >= 2 for line in texts[1:])
    x0_px, y0_px, x1_px, y1_px = round(box[0] * 1920), round(box[1] * 1080), round(box[2] * 1920), round(box[3] * 1080)
    for shape in layers[:3]:
        coords = list(map(int, re.findall(r"\d+", shape.split("}", 1)[-1])))
        motion = re.search(r"\\move\((\d+),(\d+),(\d+),(\d+),", shape)
        mx0, my0, mx1, my1 = map(int, motion.groups())
        assert x0_px <= min(mx0, mx1)
        assert max(mx0, mx1) + max(coords[::2]) <= x1_px
        assert y0_px <= my0 == my1
        assert my0 + max(coords[1::2]) <= y1_px


@pytest.mark.parametrize(
    "box,text",
    [
        ([0.095, 0.146, 0.432, 0.516], "就要团子" * 10),
        ([0.095, 0.146, 0.432, 0.516], "清晨窗台上的风铃响了整整一上午，大家都在等今天的新曲预告和茶话会开场呢！"),
        ([0.033, 0.215, 0.264, 0.61], "就要团子" * 10),
        ([0.05, 0.10, 0.38, 0.355], "就要团子" * 8),
    ],
)
def test_forty_plus_char_sc_fits_completely_inside_safe_zone_without_covering_face_or_captions(box, text):
    base = _subtitle()
    card = dict(start_ms=59090, end_ms=65590, text=text, type="sc", side="left", box=box)
    out = append_popups(base, [card], FONT)
    assert out != base
    layers = [line.split(",", 9)[-1] for line in out.splitlines() if ",ReplyPopup," in line]
    texts = [re.sub(r"\{[^}]*\}", "", line) for line in layers if r"\p1" not in line]
    assert texts[0] == "醒目留言"
    assert "".join(texts[1:]) == text
    x0_px, y0_px, x1_px, y1_px = round(box[0] * 1920), round(box[1] * 1080), round(box[2] * 1920), min(round(box[3] * 1080), round(0.61 * 1080))
    person_x0_px = round(0.443 * 1920)
    for shape in layers[:3]:
        coords = list(map(int, re.findall(r"\d+", shape.split("}", 1)[-1])))
        motion = re.search(r"\\move\((\d+),(\d+),(\d+),(\d+),", shape)
        mx0, my0, mx1, my1 = map(int, motion.groups())
        assert x0_px <= min(mx0, mx1)
        assert max(mx0, mx1) + max(coords[::2]) <= x1_px < person_x0_px
        assert y0_px <= my0 == my1
        assert my0 + max(coords[1::2]) <= y1_px <= round(0.61 * 1080)


def test_compact_cropped_box_and_narrow_sidebar_sc_fit_without_silent_drop():
    base = _subtitle()
    # B09 real failure box: height cropped to 0.236 (255px) with a 36-char opening SC
    b09_card = dict(
        start_ms=0,
        end_ms=7000,
        text="是好感度upup日～是李豆沙对kmx的好感度，还是kmx对李豆沙的呢？",
        type="sc",
        side="left",
        box=[0.02, 0.14, 0.25, 0.375999],
    )
    out_b09 = append_popups(base, [b09_card], FONT)
    assert out_b09 != base
    b09_texts = [re.sub(r"\{[^}]*\}", "", ln.split(",", 9)[-1]) for ln in out_b09.splitlines() if ",ReplyPopup," in ln and r"\p1" not in ln]
    assert b09_texts[0] == "醒目留言" and "".join(b09_texts[1:]) == b09_card["text"]

    # B03 narrow box: width 0.2035 (< old 0.2235 SC heading threshold)
    b03_card = dict(
        start_ms=1000,
        end_ms=5000,
        text="这件外套帅得很专业",
        type="sc",
        side="left",
        box=[0.02, 0.14, 0.223539, 0.401999],
    )
    out_b03 = append_popups(base, [b03_card], FONT)
    assert out_b03 != base
    b03_texts = [re.sub(r"\{[^}]*\}", "", ln.split(",", 9)[-1]) for ln in out_b03.splitlines() if ",ReplyPopup," in ln and r"\p1" not in ln]
    assert b03_texts[0] == "醒目留言" and "".join(b03_texts[1:]) == b03_card["text"]
