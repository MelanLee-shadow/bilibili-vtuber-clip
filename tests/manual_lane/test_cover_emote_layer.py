"""The official emote as a clean layer (assets/manual_lane/remote/cover_emote_layer.py): the HD picture's own edge instead
of the small original's alpha stretched over it, and no straight edge where the original is cut by its frame.
19 of 34 emote covers were vetoed for backdrop left inside the mask or a flat cut inside the canvas."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest

from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.lane_rules import rules

pytest.importorskip("PIL")
from PIL import Image, ImageDraw, ImageFilter

RULES = rules("cover")
SIZE = 400


def _tool():
    spec = importlib.util.spec_from_file_location("cover_emote_layer_test", Path(si.REMOTE_TOOLS) / "cover_emote_layer.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _layout():
    spec = importlib.util.spec_from_file_location("cover_layout_emote_test", Path(si.REMOTE_TOOLS) / "cover_layout.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pair(tmp_path, figure, mask, *, backdrop=(0, 0, 0), paint=None):
    """An HD picture (flat backdrop, a white-outlined grey figure in box `figure`) and its small original whose opaque
    box is `mask` (both in HD pixels).  `paint(draw)` adds to the HD picture."""
    hd = Image.new("RGB", (SIZE, SIZE), backdrop)
    draw = ImageDraw.Draw(hd)
    draw.rectangle(figure, fill=(255, 255, 255))
    draw.rectangle([figure[0] + 8, figure[1] + 8, figure[2] - 8, figure[3] - 8], fill=(150, 160, 200))
    if paint:
        paint(draw)
    small = Image.new("RGBA", (SIZE // 4, SIZE // 4), (0, 0, 0, 0))
    ImageDraw.Draw(small).rectangle([v // 4 for v in mask], fill=(150, 160, 200, 255))
    hd.save(tmp_path / "hd.png")
    small.save(tmp_path / "small.png")
    return str(tmp_path / "hd.png"), str(tmp_path / "small.png")


def _alpha(path):
    return Image.open(path).getchannel("A")


def test_backdrop_the_original_mask_would_have_kept_is_removed_at_the_redraws_own_edge(tmp_path):
    tool = _tool()
    # the redraw's figure is smaller than the original: the stretched mask kept a band of backdrop around it
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[100, 100, 340, 399])
    path, side, facts = tool.layer_for(hd, small, str(tmp_path), RULES, True)
    alpha = _alpha(path)
    assert alpha.getpixel((104, 250)) == 0 and alpha.getpixel((336, 250)) == 0       # the band is gone
    assert alpha.getpixel((220, 250)) == 255 and facts["cut_sides"] == {} and side is None   # whole; nothing is cut
    assert tool.layer_for(hd, small, str(tmp_path), RULES)[2]["reused"] is True      # worked out once for the same pictures


def test_a_figure_cut_by_its_own_frame_fades_out_when_it_cannot_go_to_the_canvas_edge(tmp_path):
    tool = _tool()
    hd, small = _pair(tmp_path, figure=[160, 120, 399, 399], mask=[160, 120, 399, 399])      # runs into the right frame
    path, side, facts = tool.layer_for(hd, small, str(tmp_path), RULES)          # another layer stands beside it
    alpha = _alpha(path)
    assert set(facts["cut_sides"]) == {"R"} and side is None
    assert alpha.getpixel((SIZE - 1, 250)) == 0                                       # nothing at the frame itself
    inside = round(SIZE * RULES["emote_fade_frac"])
    assert 0 < alpha.getpixel((SIZE - 1 - inside // 2, 250)) < 255                    # a ramp, not a line
    assert alpha.getpixel((SIZE - 1 - inside - 4, 250)) == 255 and alpha.getpixel((200, 398)) == 255   # the bottom is left


def test_a_flood_that_eats_into_the_figure_is_dropped_for_a_stricter_one(tmp_path):
    tool = _tool()
    # the figure's own colour also lies outside the original (the redraw spills past it): counted as backdrop it would
    # flood the figure away through the gap in its outline
    def spill(draw):
        draw.rectangle([20, 20, 80, 380], fill=(150, 160, 200))                      # > 4 % of the outside, < 15 %
        draw.rectangle([80, 200, 150, 215], fill=(150, 160, 200))                    # joins it to the figure's inside
    hd, small = _pair(tmp_path, figure=[140, 140, 300, 399], mask=[130, 130, 310, 399], paint=spill)
    path, _, facts = tool.layer_for(hd, small, str(tmp_path), RULES)
    assert len(facts["tried"]) > 1 and facts["tried"][0]["figure_frac"] < facts["tried"][-1]["figure_frac"]
    assert _alpha(path).getpixel((220, 250)) == 255                                   # the figure is whole


def test_a_picture_with_no_flat_backdrop_keeps_the_originals_alpha(tmp_path):
    tool = _tool()
    def noise(draw):
        for i in range(SIZE):                                                         # no colour holds a share of the outside
            draw.line([(0, i), (SIZE, i)], fill=((i * 37) % 256, (i * 91) % 256, (i * 151) % 256))
        draw.rectangle([140, 140, 300, 399], fill=(150, 160, 200))
    hd, small = _pair(tmp_path, figure=[140, 140, 300, 399], mask=[140, 140, 300, 399], paint=noise)
    path, _, facts = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert "backdrop" in facts and alpha.getpixel((220, 250)) == 255 and alpha.getpixel((40, 40)) == 0


def test_a_real_side_cut_goes_to_the_canvas_edge_and_is_not_faded(tmp_path):
    # emote 05 : the ear the frame cuts off, faded inside the canvas, was vetoed by three readings of three
    tool = _tool()
    hd, small = _pair(tmp_path, figure=[160, 120, 399, 399], mask=[160, 120, 399, 399])
    path, side, _ = tool.layer_for(hd, small, str(tmp_path), RULES, True)         # alone on the cover
    assert side == "R" and _alpha(path).getpixel((SIZE - 1, 250)) == 255          # the cut stays sharp: the canvas hides it
    assert tool.flush_side({"L": 0.9, "R": 0.5, "T": 0.95}, RULES) == "L"         # the most cut lateral side; never the top
    assert tool.flush_side({"L": RULES["emote_flush_min_frac"] - 0.01}, RULES) is None      # a strand is faded, not moved

    layout = _layout()
    renderer = type("R", (), {"cutout": staticmethod(lambda raw, mode: raw.convert("RGBA"))})
    face = [220, 200, 330, 300]
    for flush, edge in (("R", 1920), ("L", 0)):
        sticker, box, plan = layout.place_solo({"src": path, "cutout": "alpha", "flush": flush}, face, renderer, RULES, None, "right")
        left = sticker["x"]
        right = left + plan["width"]
        assert (right if flush == "R" else left) == edge and sticker["outline"] == 0     # no outline band between cut and edge
        assert plan["side_cut"] == {"side": flush, "at": "CANVAS_EDGE"} and 0 <= box[0] < box[2] <= 1920


NAVY = (20, 40, 80)       # a second shade of backdrop, too small a share of it to count as a main colour


def test_an_island_of_another_backdrop_shade_is_removed_with_the_backdrop(tmp_path):
    # emote 20 : a navy block of the redraw's backdrop stayed opaque beside the ear
    tool = _tool()
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[110, 108, 330, 399],
                      paint=lambda draw: draw.rectangle([8, 180, 58, 230], fill=NAVY))
    path, _, facts = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((33, 205)) == 0 and alpha.getpixel((60, 205)) == 0         # the island and the backdrop beside it
    assert alpha.getpixel((220, 250)) == 255 and "backdrop" not in facts             # the figure is whole, a flood was accepted


def test_backdrop_of_another_shade_touching_the_outline_is_removed(tmp_path):
    tool = _tool()
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[110, 108, 330, 399],
                      paint=lambda draw: draw.rectangle([331, 200, 352, 260], fill=NAVY))
    path, _, _ = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((342, 230)) == 0                                            # the patch against the outline is gone
    assert alpha.getpixel((326, 230)) == 255 and alpha.getpixel((220, 250)) == 255    # the outline (white) and the figure stay


def test_backdrop_shut_in_between_the_outline_and_a_wall_is_removed(tmp_path):
    tool = _tool()

    def paint(draw):
        draw.rectangle([84, 300, 92, 399], fill=(255, 255, 255))                      # a second outlined piece closes a pocket
        draw.rectangle([84, 300, 110, 308], fill=(255, 255, 255))                     # of backdrop between it and the figure
        draw.rectangle([87, 300, 89, 399], fill=(0, 0, 0))                            # (a drawn part, white outline round dark)
        draw.rectangle([84, 303, 110, 305], fill=(0, 0, 0))
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[110, 108, 330, 399], paint=paint)
    path, _, _ = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((100, 360)) == 0 and alpha.getpixel((88, 360)) == 255       # no flood reaches it; the wall stays


def test_a_detached_figure_part_the_original_does_not_cover_is_kept(tmp_path):
    tool = _tool()

    def paint(draw):
        draw.ellipse([350, 30, 392, 72], fill=(255, 255, 255))                        # a heart with its own outline
        draw.ellipse([356, 36, 386, 66], fill=(240, 90, 140))                         # that the small original does not have
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[110, 108, 330, 399], paint=paint)
    path, _, _ = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((371, 51)) == 255 and alpha.getpixel((352, 51)) == 255      # the heart and its outline are the figure's
    assert alpha.getpixel((220, 250)) == 255 and alpha.getpixel((380, 120)) == 0      # and the backdrop beside it is not


def test_light_ground_far_from_the_figure_is_backdrop_and_only_a_narrow_rim_round_the_lettering_stays(tmp_path):
    # emote 07: the redraw's backdrop has a big white patch behind the lettering; the original only outlines the letters
    tool = _tool()

    def paint(draw):
        draw.rectangle([10, 150, 90, 330], fill=(255, 255, 255))                     # the patch, against the backdrop
        draw.rectangle([30, 200, 60, 300], fill=(0, 0, 0))                           # the lettering
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[110, 108, 330, 399], paint=paint)
    original = Image.open(small)
    ImageDraw.Draw(original).rectangle([30 // 4, 200 // 4, 60 // 4, 300 // 4], fill=(0, 0, 0, 255))
    original.save(small)
    path, _, _ = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((15, 160)) == 0 and alpha.getpixel((80, 320)) == 0         # light ground far from the letters: gone
    assert alpha.getpixel((45, 250)) == 255 and alpha.getpixel((26, 250)) == 255     # the letters and their rim stay
    assert alpha.getpixel((220, 250)) == 255


def test_a_thin_light_stripe_of_the_redraws_backdrop_against_the_frame_is_removed_but_the_figures_own_light_hair_stays(tmp_path):
    # emote 18: a grey-white stripe of the backdrop runs from the picture's white frame up to the figure's outline
    tool = _tool()

    def paint(draw):
        draw.rectangle([395, 0, 399, 399], fill=(255, 255, 255))                     # the frame
        draw.rectangle([345, 60, 394, 67], fill=(205, 208, 222))                      # the stripe, 8 px thick
        draw.rectangle([140, 140, 300, 200], fill=(235, 236, 240))                    # light hair inside the figure
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[110, 108, 330, 399], paint=paint)
    path, _, _ = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((370, 63)) == 0 and alpha.getpixel((350, 64)) == 0         # the stripe: gone
    assert alpha.getpixel((220, 170)) == 255 and alpha.getpixel((220, 300)) == 255    # the figure: stays


def _round_sticker(tmp_path, size=1000):
    """A figure with a curved white outline on a navy backdrop with a dark-red corner, drawn at 4x and blurred as a redraw
    is, and its small original; the HD picture is larger than the tool's working size."""
    k, q = 4, size / 400
    big = Image.new("RGB", (size * k, size * k), (22, 38, 84))
    draw = ImageDraw.Draw(big)
    draw.polygon([(250 * q * k, size * k), (size * k, 250 * q * k), (size * k, size * k)], fill=(92, 22, 16))
    for box, fill in (([90, 60, 320, 340], (255, 255, 255)), ([104, 74, 306, 326], (22, 38, 84)),
                      ([116, 86, 294, 314], (60, 60, 70))):
        draw.ellipse([v * q * k for v in box], fill=fill)
    hd = big.resize((size, size), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2.0))
    small = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    ImageDraw.Draw(small).ellipse([96 * q / 10, 66 * q / 10, 314 * q / 10, 334 * q / 10], fill=(60, 60, 70, 255))
    hd.save(tmp_path / "hd.png")
    small.save(tmp_path / "small.png")
    return str(tmp_path / "hd.png"), str(tmp_path / "small.png")


def _disk_grow(mask, radius):
    h, w = mask.shape
    padded = np.pad(mask, radius, mode="edge")                  # a cut by the picture frame is not an edge
    out = np.zeros_like(mask)
    for dx in range(-radius, radius + 1):
        for dy in range(-radius, radius + 1):
            if dx * dx + dy * dy <= radius * radius:
                out |= padded[radius + dy:radius + dy + h, radius + dx:radius + dx + w]
    return out


def edge_defects(alpha, radius):
    """Pixels a round closing then opening of the alpha (and opening then closing) changes, per 1000 edge pixels: the bites,
    notches, specks and square steps along its edge.  A smooth outline of any curvature much wider than `radius` scores 0."""
    mask = np.asarray(alpha) >= 128
    closed = ~_disk_grow(~_disk_grow(mask, radius), radius)
    opened = _disk_grow(~_disk_grow(~mask, radius), radius)
    both = _disk_grow(~_disk_grow(~closed, radius), radius)                  # opening of the closing
    other = ~_disk_grow(~_disk_grow(opened, radius), radius)                 # closing of the opening
    edge = (mask ^ ~_disk_grow(~mask, 1)).sum()
    return 1000.0 * ((mask ^ both).sum() + (mask ^ other).sum()) / (2 * max(int(edge), 1))


def test_the_cut_out_edge_of_a_curved_outline_is_smooth_at_the_pictures_own_size(tmp_path):
    # emote 20 at 1254 px had about ten square notches along the outline, cut at the 512-px working size
    tool = _tool()
    hd, small = _round_sticker(tmp_path)
    path, facts = tool.read(hd, small, str(tmp_path), RULES)
    assert "backdrop" not in facts
    alpha = Image.open(path).convert("L")
    assert alpha.getpixel((500, 500)) == 255 and alpha.getpixel((20, 20)) == 0 and alpha.getpixel((960, 960)) == 0
    assert edge_defects(alpha, 4) < 5


def test_the_edge_measure_counts_a_bite_and_a_speck():
    clean = Image.new("L", (300, 300), 0)
    ImageDraw.Draw(clean).ellipse([40, 40, 260, 260], fill=255)
    bitten = clean.copy()
    ImageDraw.Draw(bitten).rectangle([140, 35, 150, 48], fill=0)                      # a notch in the outline
    ImageDraw.Draw(bitten).rectangle([150, 10, 153, 28], fill=255)                    # a sliver outside it
    assert edge_defects(clean, 4) < 5 and edge_defects(bitten, 4) > 20


def test_a_code_only_change_is_not_served_from_the_cache(tmp_path):
    tool = _tool()
    hd, small = _pair(tmp_path, figure=[110, 108, 330, 399], mask=[110, 108, 330, 399])
    copy = tmp_path / "cover_emote_layer.py"
    copy.write_text(Path(tool.__file__).read_text(encoding="utf-8") + "\n# a later edit\n", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("cover_emote_layer_edited", copy)
    edited = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(edited)
    first, _ = tool.read(hd, small, str(tmp_path), RULES)
    second, _ = edited.read(hd, small, str(tmp_path), RULES)
    assert first != second


def test_a_flat_backdrop_patch_walled_in_by_the_outline_and_the_frame_is_removed_but_the_figures_own_ink_stays(tmp_path):
    # emote 01 : a black strip under the lettering, shut in by the lettering's outline, a white sheet and the
    # frame, covered by the original's mask (the original drew the sheet there), stayed opaque behind the lettering and
    # made the left side fade; the figure's own pure-black ink (an ear's outline against the frame) must not go with it
    tool = _tool()

    def paint(draw):
        draw.rectangle([0, 290, 96, 299], fill=(255, 255, 255))                      # the outline above the strip
        draw.rectangle([85, 300, 96, 399], fill=(255, 255, 255))                     # the sheet beside it
        draw.rectangle([2, 150, 70, 285], fill=(255, 255, 255))                      # the lettering's outline
        draw.rectangle([20, 170, 50, 260], fill=(0, 0, 0))                           # the lettering
        draw.rectangle([300, 140, 391, 230], fill=(24, 20, 32))                      # an ear with a pure-black outline
        draw.rectangle([300, 140, 399, 150], fill=(0, 0, 0))                         # that runs into the right frame
    hd, small = _pair(tmp_path, figure=[110, 108, 399, 399], mask=[110, 108, 399, 399], paint=paint)
    original = Image.open(small)
    for box in ([0, 290, 96, 399], [2, 150, 70, 285]):                              # the original covers the strip and the lettering
        ImageDraw.Draw(original).rectangle([v // 4 for v in box], fill=(150, 160, 200, 255))
    original.save(small)
    path, _, facts = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((40, 350)) == 0 and alpha.getpixel((10, 395)) == 0          # the strip, to the frame and its corner
    assert alpha.getpixel((90, 350)) == 255 and alpha.getpixel((40, 294)) == 255      # the sheet and the outline against it stay
    assert alpha.getpixel((35, 200)) == 255 and alpha.getpixel((10, 200)) == 255      # the lettering and its outline stay
    assert alpha.getpixel((350, 145)) == 255 and alpha.getpixel((350, 200)) == 255    # the ear's ink and fill stay
    assert "L" not in facts["cut_sides"]                                              # nothing is cut on the left: no fade there


def test_a_gradient_backdrop_gives_no_flat_colour_to_take_patches_by(tmp_path):
    tool = _tool()
    spread = Image.new("RGB", (SIZE, SIZE))
    px = spread.load()
    for y in range(SIZE):
        for x in range(SIZE):
            px[x, y] = (0, 0, (x + y) * 40 // SIZE)                                   # a smooth ramp: no colour has half of the backdrop
    removed = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(removed).rectangle([0, 0, SIZE - 1, 150], fill=255)
    assert tool._islands(spread, removed, Image.new("RGBA", (SIZE // 4, SIZE // 4), (255, 255, 255, 255)), RULES).getbbox() is None


def _skirt_picture(tmp_path, original_skirt):
    """A pure-black skirt that runs into the bottom frame, ringed by pale skin above and white outline at its sides: the same
    shape as a backdrop patch walled in by light.  `original_skirt` is the colour the small original has there."""
    def paint(draw):
        draw.rectangle([150, 300, 330, 330], fill=(245, 228, 215))                   # pale skin
        draw.rectangle([150, 331, 330, 399], fill=(0, 0, 0))                         # the skirt, down to the frame
        draw.rectangle([140, 300, 149, 399], fill=(255, 255, 255))                   # outline left of it
        draw.rectangle([331, 300, 340, 399], fill=(255, 255, 255))                   # outline right of it
    hd, small = _pair(tmp_path, figure=[110, 108, 399, 399], mask=[110, 108, 399, 399], paint=paint)
    original = Image.open(small)
    ImageDraw.Draw(original).rectangle([150 // 4, 331 // 4, 330 // 4, 399 // 4], fill=original_skirt)
    original.save(small)
    return hd, small


def test_the_figures_own_pure_black_part_that_the_original_draws_black_too_is_not_taken_for_backdrop(tmp_path):
    # review a black skirt touching the frame, ringed by skin and white outline, passes the colour, frame and
    # light-ring tests; only the original (black there too) says it is the figure
    tool = _tool()
    hd, small = _skirt_picture(tmp_path, (0, 0, 0, 255))
    path, _, _ = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((240, 370)) == 255 and alpha.getpixel((240, 396)) == 255     # the skirt, down to the frame
    assert alpha.getpixel((240, 315)) == 255                                            # the skin above it


def test_the_same_black_patch_where_the_original_drew_something_else_is_backdrop(tmp_path):
    # the redraw painted the backdrop's colour where the original has picture (a white sheet): not the figure's colour
    tool = _tool()
    hd, small = _skirt_picture(tmp_path, (255, 255, 255, 255))
    path, _, _ = tool.layer_for(hd, small, str(tmp_path), RULES)
    alpha = _alpha(path)
    assert alpha.getpixel((240, 370)) == 0 and alpha.getpixel((240, 396)) == 0
    assert alpha.getpixel((240, 315)) == 255
