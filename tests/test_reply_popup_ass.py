"""The visual layer fits the surveyed box and leaves the caption track intact."""

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
import pytest

from src.autoslice.manual_lane.reply_popup_ass import _TIERS, append_popups
from src.autoslice.manual_lane.subtitle_visual_ass import ASS_EM_RATIO, build_visual_ass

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
    for text in ["说不完的长句" * 80, r"{\pos(0,0)}", "@观众"]:
        assert append_popups(base, [dict(_CARD, text=text)], FONT) == base
    # A line break is white space, not a new event: the forged event line is plain text inside the card's own events.
    out = append_popups(base, [dict(_CARD, text="多行\nDialogue: 0,伪造")], FONT)
    added = [line for line in out.splitlines() if line not in base.splitlines()]
    assert added and all(",ReplyPopup,," in line or line.startswith("Style: ReplyPopup,") for line in added)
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


def _rasterize_star_mask(star_draw: str, px: int, py: int) -> Image.Image:
    tokens = star_draw.split()
    pts: list[tuple[float, float]] = []
    i = 0
    cx = cy = 0.0
    while i < len(tokens):
        cmd = tokens[i]
        if cmd == "m":
            cx, cy = float(tokens[i + 1]), float(tokens[i + 2])
            pts.append((px + cx, py + cy))
            i += 3
        elif cmd == "b":
            x1, y1, x2, y2, x3, y3 = map(float, tokens[i + 1 : i + 7])
            for step_k in range(1, 17):
                t = step_k / 16.0
                mt = 1.0 - t
                bx = mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3
                by = mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3
                pts.append((px + bx, py + by))
            cx, cy = x3, y3
            i += 7
        else:
            i += 1
    mask = Image.new("L", (1920, 1080), 0)
    if len(pts) >= 3:
        ImageDraw.Draw(mask).polygon(pts, fill=255)
    return mask


def _render_text_mask(text: str, px: int, py: int, ass_fs: int) -> Image.Image:
    pil_px = max(8, int(round(ass_fs * ASS_EM_RATIO)))
    pil_font = ImageFont.truetype(str(FONT), pil_px)
    mask = Image.new("L", (1920, 1080), 0)
    ImageDraw.Draw(mask).text((px, py), text, fill=255, font=pil_font)
    return mask


def _ink_row_bounds(mask: Image.Image) -> tuple[int, int]:
    bbox = mask.getbbox()
    assert bbox is not None, "rendered item produced zero ink pixels"
    # PIL getbbox() returns (left, upper, right, lower) with lower exclusive -> inclusive last row is lower - 1
    return bbox[1], bbox[3] - 1


def _assert_zero_pixel_overlap(mask_a: Image.Image, mask_b: Image.Image) -> None:
    overlap = Image.composite(mask_a, Image.new("L", mask_a.size, 0), mask_b)
    assert overlap.getbbox() is None, f"pixel overlap detected at {overlap.getbbox()}"


_ALL_TIER_CASES = [
    (85, "left", "sc", [0.02, 0.20, 0.37, 0.61], "续约了，这里是考点。"),
    (74, "left", "sc", [0.02, 0.05, 0.28, 0.370], "今天窗台上的，多了一盆"),
    (64, "left", "sc", [0.02, 0.05, 0.28, 0.343], "今天窗台上的，多了一盆"),
    (54, "left", "sc", [0.02, 0.05, 0.28, 0.314], "今天窗台上的，多了一盆"),
    (54, "left", "danmaku", [0.02, 0.14, 0.223539, 0.401999], "这件外套帅得很专业"),
    (44, "left", "sc", [0.033, 0.215, 0.264, 0.61], "就要团子" * 10),
    (40, "left", "sc", [0.05, 0.10, 0.38, 0.355], "就要团子" * 8),
    # #3 real 255px-tall left-sidebar box with 36-char SC -> selects size=34
    (34, "left", "sc", [0.02, 0.145, 0.25, 0.381], "是好感度upup日～是李豆沙对kmx的好感度，还是kmx对李豆沙的呢？"),
    # #5 real 284px-tall right-sidebar box with 41-char SC -> selects size=29
    (29, "right", "sc", [0.768001, 0.245001, 0.98, 0.507999], "人鱼的尾巴不知道，瓜咪和142的尾巴是可以啃的，屋里吃饭墙上也有，该对瓜咪下嘴了"),
]


def test_all_tiers_cover_full_tier_table():
    assert {case[0] for case in _ALL_TIER_CASES} == {tier[0] for tier in _TIERS}


@pytest.mark.parametrize("expected_size,side,kind,box,text", _ALL_TIER_CASES)
def test_every_tier_enforces_header_gap_and_zero_pil_ink_overlap(expected_size, side, kind, box, text):
    base = _subtitle()
    card = dict(start_ms=1000, end_ms=6000, text=text, type=kind, side=side, box=box)
    out = append_popups(base, [card], FONT)
    assert out != base

    layers = [line.split(",", 9)[-1] for line in out.splitlines() if ",ReplyPopup," in line]
    assert len(layers) >= 6  # shadow, bubble, star, header, and >=2 body lines

    # Layer 2: star vector path (\p1)
    star_layer = layers[2]
    star_move = re.search(r"\\move\((\d+),(\d+),(\d+),(\d+),", star_layer)
    assert star_move is not None
    _, _, star_x, star_y = map(int, star_move.groups())
    star_draw = star_layer.split("}", 1)[-1]
    star_coords = list(map(int, re.findall(r"\d+", star_draw)))
    star_h = max(star_coords[1::2])

    # Layer 3 (first text): header label
    head_layer = layers[3]
    head_move = re.search(r"\\move\((\d+),(\d+),(\d+),(\d+),", head_layer)
    head_fs_match = re.search(r"\\fs(\d+)", head_layer)
    assert head_move is not None and head_fs_match is not None
    _, _, head_x, head_y = map(int, head_move.groups())
    head_fs = int(head_fs_match.group(1))
    head_text = re.sub(r"\{[^}]*\}", "", head_layer)
    assert head_text == ("醒目留言" if kind == "sc" else "弹幕")

    # Remaining layers: body lines
    body_items: list[tuple[int, int, int, str]] = []
    for body_layer in layers[4:]:
        b_move = re.search(r"\\move\((\d+),(\d+),(\d+),(\d+),", body_layer)
        b_fs = re.search(r"\\fs(\d+)", body_layer)
        assert b_move is not None and b_fs is not None
        _, _, lx, ly = map(int, b_move.groups())
        body_items.append((lx, ly, int(b_fs.group(1)), re.sub(r"\{[^}]*\}", "", body_layer)))

    assert all(fs == expected_size for _, _, fs, _ in body_items)
    assert "".join(seg for _, _, _, seg in body_items) == text
    assert len(body_items) >= 2

    # (a) Hard ASS bounding-box clearance invariant (>= 10px)
    line0_y = body_items[0][1]
    assert line0_y - max(head_y + head_fs, star_y + star_h) >= 10

    # (b) Exact PIL pixel rendering of header (star + label) and all body lines:
    #     zero pixel overlap AND >= 8px blank horizontal row gap everywhere.
    star_mask = _rasterize_star_mask(star_draw, star_x, star_y)
    head_text_mask = _render_text_mask(head_text, head_x, head_y, head_fs)
    _assert_zero_pixel_overlap(star_mask, head_text_mask)
    header_mask = Image.composite(Image.new("L", (1920, 1080), 255), head_text_mask, star_mask)
    _, header_max_y = _ink_row_bounds(header_mask)

    body_masks = [_render_text_mask(seg, lx, ly, fs) for lx, ly, fs, seg in body_items]
    _assert_zero_pixel_overlap(header_mask, body_masks[0])
    line0_min_y, line0_max_y = _ink_row_bounds(body_masks[0])
    assert line0_min_y - header_max_y - 1 >= 8

    prev_max_y = line0_max_y
    combined = header_mask
    for idx, b_mask in enumerate(body_masks):
        _assert_zero_pixel_overlap(combined, b_mask)
        cur_min_y, cur_max_y = _ink_row_bounds(b_mask)
        if idx > 0:
            assert cur_min_y - prev_max_y - 1 >= 8
            prev_max_y = cur_max_y
        combined = Image.composite(Image.new("L", (1920, 1080), 255), combined, b_mask)


def test_compact_card_width_is_not_inflated_by_unused_large_header():
    base = _subtitle()
    # Short vertical box forces compact tier (size=34) inside a wide horizontal region (width=465px)
    card = dict(
        start_ms=500,
        end_ms=3500,
        text="简短好感测试",
        type="sc",
        side="left",
        box=[0.05, 0.12, 0.335, 0.255],
    )
    out = append_popups(base, [card], FONT)
    assert out != base
    layers = [line.split(",", 9)[-1] for line in out.splitlines() if ",ReplyPopup," in line]
    bubble_coords = list(map(int, re.findall(r"\d+", layers[1].split("}", 1)[-1])))
    bubble_w = max(bubble_coords[::2]) - 30  # subtract right-pointing tail width (_TAIL=30)
    # Old head_fs=50 header forced bubble_w >= 287 (and old min_w bug forced full width=465)
    assert bubble_w < 260
